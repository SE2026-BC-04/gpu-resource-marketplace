"""Native conformance of the unit-of-work reporter with the Manager admission owner.

The real ``ManagerResourceAdmission`` runs the real unit of work on a ``gpm_manager_app``
login: its one-shot capability is the report sink, and what it releases or retains follows
only from the report. The probe table of the unit-of-work tests stands in for business data;
nothing here proves a port, runtime composition or engine disposal.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceAdmissionState,
    ManagerResourceBudget,
    ManagerResourceLane,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from test_unit_of_work_postgres import (
    _INSERT,
    _fail,
    _rows,
    _terminate,
    _unit,
    native,
    probe_database,
)

__all__ = ["native", "probe_database"]

_VECTOR = ManagerResourceVector(1, 1, 1)
_LANE = ManagerResourceLane.SCHEDULER
_OTHER_LANE = ManagerResourceLane.OUTBOX
_PID = text("SELECT pg_backend_pid()")


def _drive(scenario: Callable[[ManagerResourceAdmission], Awaitable[None]]) -> None:
    async def run() -> None:
        budget = ManagerResourceBudget(
            ManagerResourceVector(8, 8, 8), {lane: _VECTOR for lane in ManagerResourceLane}
        )
        executors = {
            lane: BoundedExecutor(max_workers=2, max_pending=0) for lane in ManagerResourceLane
        }
        admission = ManagerResourceAdmission(budget, lane_executors=executors)
        try:
            await scenario(admission)
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in executors.values():
                await executor.shutdown()

    asyncio.run(run())


def _start(
    admission: ManagerResourceAdmission,
    call: Callable[[Callable[[UowCleanupReport], None]], Any],
    reports: list[UowCleanupReport],
    lane: ManagerResourceLane = _LANE,
    on_outcome: Callable[[Any], None] = lambda completion: None,
) -> Any:
    """Admit one unit of work; what it publishes is copied, then given to the capability."""

    def operation(capability: Callable[[UowCleanupReport], None]) -> Any:
        def publish(report: UowCleanupReport) -> None:
            reports.append(report)
            capability(report)

        return call(publish)

    return admission.submit_db(lane, _VECTOR, operation, on_outcome=on_outcome)


async def _finish(admission: ManagerResourceAdmission, handle: Any) -> tuple[Any, Any]:
    try:
        outcome = await handle.wait(), None
    except Exception as error:  # noqa: BLE001 - the primary outcome is what is asserted
        outcome = None, error
    await admission.wait_for_workers_idle()
    return outcome


def _assert_released(admission: ManagerResourceAdmission) -> None:
    snapshot = admission.snapshot()
    assert snapshot.used.database_connections == 0
    assert snapshot.db_ownership_complete
    assert not snapshot.db_admissions_closed
    assert snapshot.unresolved_db_ownership == ()


def _assert_retained(admission: ManagerResourceAdmission) -> None:
    snapshot = admission.snapshot()
    assert snapshot.used.executor_slots == 0
    assert snapshot.used.database_connections == 1
    assert snapshot.db_admissions_closed
    assert not snapshot.db_ownership_complete
    [unresolved] = snapshot.unresolved_db_ownership
    assert unresolved.disposition is CleanupDisposition.UNRESOLVED
    assert not unresolved.conflicting_reports
    with pytest.raises(ManagerResourceAdmissionClosedError):
        _start(admission, lambda publish: None, [], _OTHER_LANE)


def _dispositions(reports: list[UowCleanupReport]) -> list[CleanupDisposition]:
    return [report.disposition for report in reports]


def test_each_proven_outcome_releases_its_reservation(
    native: dict[str, Any], probe_database: Engine
) -> None:
    unit = _unit(native["gpm_manager_app"])

    def insert_twice(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 61})
        tx.execute(_INSERT, {"id": 61})
        return "intended"

    def lose_the_backend(tx: Transaction) -> None:
        _terminate(probe_database, tx.execute(_PID).scalar_one())
        tx.execute(text("SELECT 1"))

    def commit(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 60})
        return "ok"

    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        async def run(call: Any) -> tuple[Any, Any]:
            outcome = await _finish(admission, _start(admission, call, reports))
            _assert_released(admission)
            return outcome

        assert await run(lambda publish: unit.write(commit, report=publish)) == (
            Committed("ok"),
            None,
        )
        assert await run(lambda publish: unit.write(insert_twice, report=publish)) == (
            CommitRolledBack("23505", "intended"),
            None,
        )
        value, error = await run(
            lambda publish: unit.write(lambda tx: Abandon("noop"), report=publish)
        )
        assert value == Abandoned("noop") and error is None
        _, error = await run(lambda publish: unit.write(lose_the_backend, report=publish))
        assert type(error) is DependencyUnavailable
        _, error = await run(lambda publish: unit.read(None, report=publish))
        assert type(error) is TypeError

    _drive(scenario)
    assert _dispositions(reports) == [
        CleanupDisposition.CLEAN,
        CleanupDisposition.CLEAN,
        CleanupDisposition.CLEAN,
        CleanupDisposition.INVALIDATED,
        CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
    ]
    assert _rows(probe_database) == [60]


def test_a_reused_pool_record_is_attested_once_per_operation(native: dict[str, Any]) -> None:
    url = native["gpm_manager_app"].kw["bind"].url.render_as_string(hide_password=False)
    engine = create_engine(url, pool_size=1, max_overflow=0)
    unit = _unit(sessionmaker(engine))
    reports: list[UowCleanupReport] = []
    pids: list[int] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        for _ in range(3):
            handle = _start(
                admission,
                lambda publish: unit.read(
                    lambda tx: tx.execute(_PID).scalar_one(), report=publish
                ),
                reports,
            )
            pid, error = await _finish(admission, handle)
            assert error is None
            pids.append(pid)
            _assert_released(admission)
            assert unit.read(lambda tx: 1) == 1  # an unmanaged checkout of the same record

    try:
        _drive(scenario)
    finally:
        engine.dispose()
    assert len(set(pids)) == 1
    assert _dispositions(reports) == [CleanupDisposition.CLEAN] * 3


def test_interleaved_checkouts_release_only_their_own_reservation(
    native: dict[str, Any],
) -> None:
    unit = _unit(native["gpm_manager_app"])
    both_hold = threading.Barrier(2, timeout=10)
    let_second_finish = threading.Event()
    reports: list[UowCleanupReport] = []

    def first(tx: Transaction) -> int:
        tx.execute(text("SELECT 1"))
        both_hold.wait()
        return 1

    def second(tx: Transaction) -> int:
        tx.execute(text("SELECT 1"))
        both_hold.wait()
        assert let_second_finish.wait(10)
        return 2

    async def scenario(admission: ManagerResourceAdmission) -> None:
        early = _start(admission, lambda publish: unit.read(first, report=publish), reports)
        late = _start(
            admission, lambda publish: unit.read(second, report=publish), reports, _OTHER_LANE
        )
        try:
            assert await early.wait() == 1
            while admission.snapshot().used.database_connections != 1:
                await asyncio.sleep(0.01)
            assert _dispositions(reports) == [CleanupDisposition.CLEAN]
        finally:
            let_second_finish.set()
        assert await late.wait() == 2
        await admission.wait_for_workers_idle()
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN] * 2


def test_a_durable_commit_with_a_failed_check_in_is_retained(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    unit = _unit(sessions)
    engine = sessions.kw["bind"]
    reports: list[UowCleanupReport] = []

    def commit(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 62})
        return "ok"

    async def scenario(admission: ManagerResourceAdmission) -> None:
        event.listen(engine, "checkin", _fail)
        try:
            handle = _start(admission, lambda publish: unit.write(commit, report=publish), reports)
            value, error = await _finish(admission, handle)
        finally:
            event.remove(engine, "checkin", _fail)
        assert isinstance(value, CommitUnknown) and error is None
        _assert_retained(admission)
        assert unit.read(lambda tx: 1) == 1  # later pool use does not release the retained one
        _assert_retained(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]
    assert _rows(probe_database) == [62]


def test_a_refused_connection_keeps_its_error_and_is_retained(
    native: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    url = make_url(native["gpm_manager_app"].kw["bind"].url).set(password="not-the-password")
    engine = create_engine(url.render_as_string(hide_password=False))
    unit: PostgresUnitOfWork = _unit(sessionmaker(engine))
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        handle = _start(admission, lambda publish: unit.read(lambda tx: 1, report=publish), reports)
        _, error = await _finish(admission, handle)
        assert type(error) is DependencyUnavailable
        _assert_retained(admission)

    try:
        _drive(scenario)
    finally:
        engine.dispose()
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]
    [record] = [
        item for item in caplog.records
        if item.getMessage().startswith("manager_db_ownership_unresolved ")
    ]
    assert record.operation_id == 1
    assert record.manager_lane == "scheduler"
    assert record.cleanup_disposition == CleanupDisposition.UNRESOLVED.value
    assert record.cleanup_evidence == ()
    assert record.conflicting_reports is False
    assert record.exception_type == "DependencyUnavailable"


async def _interrupted(admission: ManagerResourceAdmission, handle: Any) -> BaseException:
    try:
        await handle.wait()
    except (KeyboardInterrupt, SystemExit) as interrupt:
        await admission.wait_for_workers_idle()
        return interrupt
    raise AssertionError("the interrupt did not propagate")


@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit])
def test_a_process_control_exception_in_the_body_propagates_and_releases(
    native: dict[str, Any], probe_database: Engine, kind: type[BaseException]
) -> None:
    unit = _unit(native["gpm_manager_app"])
    raised = kind()
    reports: list[UowCleanupReport] = []

    def interrupt(tx: Transaction) -> None:
        tx.execute(_INSERT, {"id": 63})
        raise raised

    async def scenario(admission: ManagerResourceAdmission) -> None:
        handle = _start(admission, lambda publish: unit.write(interrupt, report=publish), reports)
        assert await _interrupted(admission, handle) is raised
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
    assert _rows(probe_database) == []


def test_an_interrupted_check_in_after_a_durable_commit_is_retained(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    unit = _unit(sessions)
    engine = sessions.kw["bind"]
    raised = KeyboardInterrupt()
    reports: list[UowCleanupReport] = []

    def commit(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 64})
        return "ok"

    def interrupt(*_args: object) -> None:
        raise raised

    async def scenario(admission: ManagerResourceAdmission) -> None:
        event.listen(engine, "checkin", interrupt)
        try:
            handle = _start(admission, lambda publish: unit.write(commit, report=publish), reports)
            caught = await _interrupted(admission, handle)
        finally:
            event.remove(engine, "checkin", interrupt)
        assert caught is raised
        assert isinstance(caught.uow_commit, CommitUnknown | Committed)  # type: ignore[attr-defined]
        _assert_retained(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]
    assert _rows(probe_database) == [64]


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("check_in_fails", [False, True])
def test_a_failed_outcome_delivery_keeps_the_outcome_and_only_the_report_frees_the_connection(
    native: dict[str, Any],
    probe_database: Engine,
    failure: type[BaseException],
    check_in_fails: bool,
) -> None:
    sessions: sessionmaker[Session] = native["gpm_manager_app"]
    unit = _unit(sessions)
    engine = sessions.kw["bind"]
    reports: list[UowCleanupReport] = []
    delivered: list[Any] = []

    def commit(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 65})
        return "ok"

    def reject(completion: Any) -> None:
        delivered.append(completion)
        raise failure()

    async def scenario(admission: ManagerResourceAdmission) -> None:
        if check_in_fails:
            event.listen(engine, "checkin", _fail)
        try:
            handle = _start(
                admission,
                lambda publish: unit.write(commit, report=publish),
                reports,
                on_outcome=reject,
            )
            value, error = await _finish(admission, handle)
        finally:
            if check_in_fails:
                event.remove(engine, "checkin", _fail)
        assert error is None
        assert isinstance(value, CommitUnknown if check_in_fails else Committed)
        [completion] = admission.unresolved_outcome_completions()
        assert completion.outcome.value is value and delivered == [completion]
        snapshot = admission.snapshot()
        assert snapshot.outcome_delivery_failures == 1
        assert not snapshot.outcome_delivery_complete
        assert snapshot.used.database_connections == int(check_in_fails)
        assert snapshot.db_ownership_complete is not check_in_fails
        with pytest.raises(ManagerResourceAdmissionClosedError):
            _start(admission, lambda publish: None, [], _OTHER_LANE)
        drained = await admission.drain()
        assert drained.lifecycle is (
            ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OWNERSHIP
            if check_in_fails
            else ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OUTCOMES
        )

    _drive(scenario)
    assert _dispositions(reports) == [
        CleanupDisposition.UNRESOLVED if check_in_fails else CleanupDisposition.CLEAN
    ]
    assert _rows(probe_database) == [65]
