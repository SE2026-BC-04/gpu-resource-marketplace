"""Per-UoW Manager admission over the real unit of work and the native ``gpm_manager_app`` login.

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.manager.threaded_unit_of_work import ManagerUnitOfWorkNotRun
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    Committed,
    CommitUnknown,
    PostgresUnitOfWork,
)
from test_manager_phase3_chain_index_resource_adapter import _owned_resources, _shutdown
from test_manager_threaded_unit_of_work import _bridge, _in_operation, _until
from test_rollout_readiness_postgres import MANAGER_LOGIN, Logins, logins, owner  # noqa: F401 - fixtures


def _select_pid(tx) -> int:
    return tx.execute(text("SELECT pg_backend_pid()")).scalar_one()


@pytest.fixture
def engine(logins: Logins):  # noqa: F811
    return logins.track(create_engine(logins.url(MANAGER_LOGIN)))


def _unit(engine) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=10_000, statement_timeout_ms=15_000
    )


def _scenario(body) -> None:
    async def run() -> None:
        owner_resources, admission, executors = _owned_resources(lambda _completion: None)
        try:
            await body(owner_resources, admission)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_native_read_and_write_are_two_released_admissions(engine) -> None:
    async def body(resources, admission):
        bridge = _bridge(resources, _unit(engine))

        def work():
            bridge.read(_select_pid)
            return bridge.write(lambda tx: _select_pid(tx) > 0)

        assert await _in_operation(resources, work) == Committed(True)
        snapshot = admission.snapshot()
        assert snapshot.completed_operations == 2 and snapshot.db_ownership_complete
        assert engine.pool.checkedout() == 0

    _scenario(body)


def test_native_connection_lost_at_commit_is_unknown_and_a_new_admission_reads(owner, engine) -> None:  # noqa: F811
    async def body(resources, admission):
        bridge = _bridge(resources, _unit(engine))
        backend = []

        def kill_before_commit(_connection) -> None:
            with owner.connect() as admin:
                assert admin.execute(
                    text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": backend[0]}
                ).scalar_one()

        def write(tx):
            backend.append(_select_pid(tx))
            event.listen(engine, "commit", kill_before_commit, once=True)

        def work():
            return bridge.write(write), bridge.read(_select_pid)

        outcome, pid = await _in_operation(resources, work)
        assert isinstance(outcome, CommitUnknown)
        assert pid != backend[0]
        assert admission.snapshot().db_ownership_complete

    _scenario(body)


def test_native_busy_lane_and_closed_admission_start_no_statement(engine) -> None:
    async def body(resources, admission):
        entered, go = threading.Event(), threading.Event()
        bridge, ran = _bridge(resources, _unit(engine)), []

        def slow(tx):
            _select_pid(tx)
            entered.set()
            return go.wait(10)

        first = asyncio.create_task(_in_operation(resources, lambda: bridge.read(slow), "first"))
        await _until(entered.is_set)
        with pytest.raises(ManagerUnitOfWorkNotRun) as busy:
            await _in_operation(resources, lambda: bridge.read(ran.append), "second")
        go.set()
        assert await first is True
        admission.close_admission()
        with pytest.raises(ManagerUnitOfWorkNotRun) as closed:
            await _in_operation(resources, lambda: bridge.read(ran.append), "third")
        assert (busy.value.reason, closed.value.reason, ran) == ("busy", "closed", [])

    _scenario(body)


def test_native_nested_call_is_refused_and_rolls_the_outer_one_back(engine) -> None:
    async def body(resources, admission):
        bridge = _bridge(resources, _unit(engine))

        def outer(tx):
            _select_pid(tx)
            return bridge.read(_select_pid)

        with pytest.raises(RuntimeError, match="nested"):
            await _in_operation(resources, lambda: bridge.write(outer))
        assert admission.snapshot().db_ownership_complete
        assert engine.pool.checkedout() == 0

    _scenario(body)


def test_native_cancellation_between_two_units_of_work_refuses_the_second(engine) -> None:
    async def body(resources, admission):
        bridge, entered, go, ran = _bridge(resources, _unit(engine)), threading.Event(), threading.Event(), []

        def work(_operation):
            bridge.read(_select_pid)
            entered.set()
            assert go.wait(10)
            return bridge.write(ran.append)

        task = asyncio.create_task(resources.run_threaded_operation("dispute", work))
        await _until(entered.is_set)
        task.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ran == [] and admission.snapshot().completed_operations == 1

    _scenario(body)
