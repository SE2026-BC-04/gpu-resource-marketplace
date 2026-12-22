"""Per-UoW Manager admission for synchronous multi-UoW consumers. No database: the UoW methods are replaced."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.manager.resource_admission import ManagerResourceOwnershipError, ManagerResourceVector
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.unit_of_work import (
    INDEXER_IDENTITY,
    MANAGER_IDENTITY,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
)
from test_manager_phase3_chain_index_resource_adapter import (
    CLEAN_REPORT,
    DB_RESOURCES,
    UNRESOLVED_REPORT,
    _owned_resources,
    _shutdown,
)


def _unit(identity=MANAGER_IDENTITY) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(lambda: None, identity=identity, lock_timeout_ms=1000, statement_timeout_ms=1000)


def _fake(unit, sinks, *, read=None, write=None, disposition=CLEAN_REPORT):
    def call(result):
        def run(_work, *, report=None):
            assert report is not None
            sinks.append(report)
            report(disposition)
            if isinstance(result, BaseException):
                raise result
            return result

        return run

    unit.read = call(read)
    unit.write = call(write)
    return unit


def _bridge(owner, unit, **overrides):
    options = {
        "group": Phase3ManagerGroup.RELAYER,
        "resource_vector": DB_RESOURCES,
        "owner_identity": ("threaded-uow", "test"),
    } | overrides
    return owner.create_threaded_unit_of_work(unit, **options)


def _scenario(body) -> None:
    async def run() -> None:
        completions = []
        owner, admission, executors = _owned_resources(completions.append)
        try:
            await body(owner, admission, completions)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_each_call_is_its_own_admission_and_releases_it() -> None:
    async def body(owner, admission, completions):
        sinks = []
        bridge = _bridge(owner, _fake(_unit(), sinks, read="row", write=Committed("done")))

        def work():
            first = bridge.read(lambda _tx: None)
            assert bridge.write(lambda _tx: None) == Committed("done")
            return first

        assert await asyncio.to_thread(work) == "row"
        assert len(sinks) == 2 and sinks[0] is not sinks[1]
        assert len({item.operation.operation_id for item in completions}) == 2
        assert admission.snapshot().used == ManagerResourceVector(0, 0, 0)

    _scenario(body)


def test_dependency_errors_and_unknown_commit_reach_the_caller_unchanged() -> None:
    async def body(owner, admission, _completions):
        unknown = CommitUnknown(sqlstate="08006", intended=None)
        bridge = _bridge(
            owner, _fake(_unit(), [], read=DependencyUnavailable(sqlstate="40P01"), write=unknown)
        )
        with pytest.raises(DependencyUnavailable) as failure:
            await asyncio.to_thread(bridge.read, lambda _tx: None)
        assert failure.value.sqlstate == "40P01"
        assert await asyncio.to_thread(bridge.write, lambda _tx: None) is unknown
        assert admission.snapshot().used.database_connections == 0

    _scenario(body)


def test_unresolved_cleanup_raises_and_later_calls_never_run() -> None:
    async def body(owner, _admission, _completions):
        sinks = []
        bridge = _bridge(owner, _fake(_unit(), sinks, write=Committed(1), disposition=UNRESOLVED_REPORT))
        with pytest.raises(ManagerResourceOwnershipError):
            await asyncio.to_thread(bridge.write, lambda _tx: None)
        with pytest.raises(DependencyUnavailable):
            await asyncio.to_thread(bridge.write, lambda _tx: None)
        assert len(sinks) == 1

    _scenario(body)


def test_the_loop_thread_and_a_caller_report_are_refused_before_admission() -> None:
    async def body(owner, _admission, completions):
        sinks = []
        bridge = _bridge(owner, _fake(_unit(), sinks))
        with pytest.raises(RuntimeError, match="event loop thread"):
            bridge.read(lambda _tx: None)
        with pytest.raises(ValueError, match="cannot be replaced"):
            await asyncio.to_thread(lambda: bridge.read(lambda _tx: None, report=lambda _report: None))
        assert sinks == [] and completions == []

    _scenario(body)


def test_the_factory_refuses_another_identity_or_vector() -> None:
    async def body(owner, _admission, _completions):
        with pytest.raises(ValueError, match="gpm_manager_app"):
            _bridge(owner, _unit(INDEXER_IDENTITY))
        with pytest.raises(ValueError, match="one executor"):
            _bridge(owner, _unit(), resource_vector=ManagerResourceVector(1, 2, 1))

    _scenario(body)


def test_the_resolver_uses_two_admissions_with_no_reservation_during_the_verdict() -> None:
    async def body(owner, admission, completions):
        subject = DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())
        scheduled = Resolution(ResolutionState.RETRY_SCHEDULED, subject.dispute_id)
        sinks, loop, held = [], asyncio.get_running_loop(), []

        async def used():
            return admission.snapshot().used

        class Verdicts:
            def verdict(self, asked):
                held.append(asyncio.run_coroutine_threadsafe(used(), loop).result())
                return Refused(asked, next(iter(Refusal)))

        resolver = PostgresDisputeResolution(
            lambda: None,
            Verdicts(),
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
            wrap_unit_of_work=lambda unit: _bridge(
                owner, _fake(unit, sinks, read=subject, write=Committed(scheduled))
            ),
        )

        assert await asyncio.to_thread(resolver.resolve, subject.dispute_id) == scheduled
        assert held == [ManagerResourceVector(0, 0, 0)]
        assert len(sinks) == 2 and len(completions) == 2

    _scenario(body)
