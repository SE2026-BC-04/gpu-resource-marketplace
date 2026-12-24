"""Per-UoW Manager admission for synchronous multi-UoW consumers. No database: the UoW methods are replaced."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from uuid import uuid4

import pytest

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.manager.threaded_unit_of_work import ManagerUnitOfWorkNotRun, ManagerUnitOfWorkUnresolved
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.unit_of_work import (
    INDEXER_IDENTITY,
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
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

INVALIDATED_REPORT = UowCleanupReport(
    CleanupDisposition.INVALIDATED,
    frozenset(
        {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED, CleanupEvidence.PHYSICAL_DISCARD}
    ),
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


async def _in_operation(owner, call, key="operation"):
    return await owner.run_threaded_operation(key, lambda _operation: call())


async def _until(condition) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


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

        assert await _in_operation(owner, work) == "row"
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
            await _in_operation(owner, lambda: bridge.read(lambda _tx: None))
        assert failure.value.sqlstate == "40P01"
        assert await _in_operation(owner, lambda: bridge.write(lambda _tx: None)) is unknown
        assert admission.snapshot().used.database_connections == 0

    _scenario(body)


def test_an_unresolved_cleanup_keeps_the_unknown_commit_and_is_not_a_refusal() -> None:
    async def body(owner, _admission, _completions):
        sinks = []
        unknown = CommitUnknown(sqlstate="08006", intended=None)
        bridge = _bridge(owner, _fake(_unit(), sinks, write=unknown, disposition=UNRESOLVED_REPORT))
        with pytest.raises(ManagerUnitOfWorkUnresolved) as unresolved:
            await _in_operation(owner, lambda: bridge.write(lambda _tx: None))
        assert not isinstance(unresolved.value, DependencyUnavailable)
        assert unresolved.value.outcome is unknown and unresolved.value.error is None
        assert isinstance(unresolved.value.__cause__, ManagerResourceOwnershipError)
        with pytest.raises(ManagerUnitOfWorkNotRun) as refused:
            await _in_operation(owner, lambda: bridge.write(lambda _tx: None))
        assert refused.value.reason == "closed" and refused.value.sqlstate is None
        assert len(sinks) == 1

    _scenario(body)


def test_an_invalidated_cleanup_leaves_the_commit_unknown_and_admits_the_readback() -> None:
    async def body(owner, _admission, completions):
        unknown = CommitUnknown(sqlstate="08006", intended=None)
        bridge = _bridge(
            owner, _fake(_unit(), [], read="row", write=unknown, disposition=INVALIDATED_REPORT)
        )

        def work():
            return bridge.write(lambda _tx: None), bridge.read(lambda _tx: None)

        written, row = await _in_operation(owner, work)
        assert written is unknown and row == "row"
        assert len({item.operation.operation_id for item in completions}) == 2

    _scenario(body)


def test_a_failed_outcome_delivery_is_unresolved_and_keeps_the_committed_value() -> None:
    async def run() -> None:
        def refuse_delivery(_completion) -> None:
            raise RuntimeError("delivery failed")

        owner, admission, executors = _owned_resources(refuse_delivery)
        try:
            committed = Committed("done")
            bridge = _bridge(owner, _fake(_unit(), [], write=committed))
            with pytest.raises(ManagerUnitOfWorkUnresolved) as unresolved:
                await _in_operation(owner, lambda: bridge.write(lambda _tx: None))
            assert unresolved.value.outcome == committed
            assert isinstance(unresolved.value.__cause__, ManagerResourceOutcomeDeliveryError)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_a_busy_lane_is_a_typed_refusal_that_ran_nothing() -> None:
    async def body(owner, _admission, _completions):
        entered, go, sinks, unit = threading.Event(), threading.Event(), [], _unit()

        def slow(_work, *, report=None):
            entered.set()
            released = go.wait(5)
            report(CLEAN_REPORT)
            return released

        unit.read = slow
        first_bridge, second_bridge = _bridge(owner, unit), _bridge(owner, _fake(_unit(), sinks, read=1))
        first = asyncio.create_task(_in_operation(owner, lambda: first_bridge.read(None), "first"))
        await _until(entered.is_set)
        with pytest.raises(ManagerUnitOfWorkNotRun) as refused:
            await _in_operation(owner, lambda: second_bridge.read(None), "second")
        assert refused.value.reason == "busy" and sinks == []
        go.set()
        assert await first is True

    _scenario(body)


def test_a_unit_of_work_outside_an_operation_or_on_the_loop_thread_is_refused() -> None:
    async def body(owner, _admission, completions):
        sinks = []
        bridge = _bridge(owner, _fake(_unit(), sinks))
        with pytest.raises(RuntimeError, match="event loop thread"):
            bridge.read(lambda _tx: None)
        with pytest.raises(RuntimeError, match="run_threaded_operation"):
            await asyncio.to_thread(bridge.read, lambda _tx: None)
        with pytest.raises(TypeError, match="callable"):
            await _in_operation(owner, lambda: bridge.read(lambda _tx: None, report=1))
        assert sinks == [] and completions == []

    _scenario(body)


def test_a_nested_call_from_a_lane_thread_is_refused_before_admission() -> None:
    async def body(owner, _admission, completions):
        inner_sinks, outer = [], _unit()
        inner = _bridge(owner, _fake(_unit(), inner_sinks, read=1), group=Phase3ManagerGroup.INDEXER)

        def outer_read(_work, *, report=None):
            try:
                return inner.read(None)
            finally:
                report(CLEAN_REPORT)

        outer.read = outer_read
        bridge = _bridge(owner, outer)
        with pytest.raises(RuntimeError, match="nested"):
            await _in_operation(owner, lambda: bridge.read(None))
        assert inner_sinks == [] and len(completions) == 1

    _scenario(body)


def test_a_cancelled_operation_is_owned_to_the_end_of_its_thread_and_writes_nothing_more() -> None:
    async def body(owner, admission, _completions):
        sinks, entered, go, steps = [], threading.Event(), threading.Event(), []
        bridge = _bridge(owner, _fake(_unit(), sinks, read="row", write=Committed(1)))

        def work(operation):
            bridge.read(None)
            entered.set()
            assert go.wait(5)  # the protected verdict or a chain call: no UoW is admitted here
            for step in (operation.raise_if_cancelled, lambda: bridge.write(None)):
                try:
                    step()
                except ManagerUnitOfWorkNotRun as refused:
                    steps.append(refused.reason)

        task = asyncio.create_task(owner.run_threaded_operation("dispute-1", work))
        await _until(entered.is_set)
        task.cancel()
        drain = asyncio.create_task(owner.drain_threaded_operations())
        await asyncio.wait_for(admission.wait_for_idle(), 1)
        await asyncio.sleep(0.05)
        assert not task.done() and not drain.done()  # idle admission is not the end of the operation
        task.cancel()  # repeated cancellation does not abandon the thread either
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await drain
        assert steps == ["cancelled", "cancelled"] and len(sinks) == 1

    _scenario(body)


def test_one_operation_per_key_and_none_after_drain() -> None:
    async def body(owner, _admission, _completions):
        entered, go = threading.Event(), threading.Event()

        def work(_operation):
            entered.set()
            return go.wait(5)

        first = asyncio.create_task(owner.run_threaded_operation("dispute-1", work))
        await _until(entered.is_set)
        first.cancel()
        await asyncio.sleep(0)
        with pytest.raises(ManagerUnitOfWorkNotRun) as overlap:
            await owner.run_threaded_operation("dispute-1", work)
        assert overlap.value.reason == "overlap"
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await owner.run_threaded_operation("dispute-1", lambda _operation: "again") == "again"
        await owner.drain_threaded_operations()
        with pytest.raises(ManagerUnitOfWorkNotRun) as closed:
            await owner.run_threaded_operation("dispute-2", work)
        assert closed.value.reason == "closed"

    _scenario(body)


def test_a_context_kept_after_its_operation_ended_is_refused() -> None:
    async def body(owner, _admission, completions):
        sinks, kept = [], []
        bridge = _bridge(owner, _fake(_unit(), sinks, write=Committed(1)))

        def keep(operation):
            kept.append((operation, contextvars.copy_context()))

        await owner.run_threaded_operation("operation", keep)
        operation, context = kept[0]
        await owner.drain_threaded_operations()
        with pytest.raises(ManagerUnitOfWorkNotRun) as refused:
            await asyncio.to_thread(context.run, bridge.write, lambda _tx: None)
        assert refused.value.reason == "closed"
        with pytest.raises(ManagerUnitOfWorkNotRun):
            operation.raise_if_cancelled()  # nor may it send anything
        assert sinks == [] and completions == []

    _scenario(body)


def test_admission_closed_between_two_units_of_work_refuses_the_second() -> None:
    async def body(owner, admission, _completions):
        sinks, entered, go = [], threading.Event(), threading.Event()
        bridge = _bridge(owner, _fake(_unit(), sinks, read="row", write=Committed(1)))

        def work():
            bridge.read(None)
            entered.set()
            assert go.wait(5)
            return bridge.write(None)

        task = asyncio.create_task(_in_operation(owner, work))
        await _until(entered.is_set)
        admission.close_admission()
        go.set()
        with pytest.raises(ManagerUnitOfWorkNotRun) as refused:
            await task
        assert refused.value.reason == "closed" and len(sinks) == 1

    _scenario(body)


def test_a_caller_report_observes_each_cleanup_without_replacing_the_owner_sink() -> None:
    async def body(owner, admission, _completions):
        subject = DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())
        scheduled = Resolution(ResolutionState.RETRY_SCHEDULED, subject.dispute_id)
        sinks, observed = [], []

        class Verdicts:
            def verdict(self, asked):
                return Refused(asked, next(iter(Refusal)))

        resolver = PostgresDisputeResolution(
            lambda: None,
            Verdicts(),
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
            readiness=lambda _report: None,
            wrap_unit_of_work=lambda unit: _bridge(
                owner, _fake(unit, sinks, read=subject, write=Committed(scheduled))
            ),
        )

        resolved = await _in_operation(
            owner, lambda: resolver.resolve(subject.dispute_id, report=observed.append)
        )
        assert resolved == scheduled
        assert observed == [CLEAN_REPORT, CLEAN_REPORT]
        assert admission.snapshot().db_ownership_complete

    _scenario(body)


def test_the_factory_refuses_another_identity_or_vector() -> None:
    async def body(owner, _admission, _completions):
        with pytest.raises(ValueError, match="gpm_manager_app"):
            _bridge(owner, _unit(INDEXER_IDENTITY))
        with pytest.raises(ValueError, match="one executor"):
            _bridge(owner, _unit(), resource_vector=ManagerResourceVector(1, 2, 1))

    _scenario(body)


def test_the_relay_identity_is_accepted_on_the_relayer_lane_only() -> None:
    async def body(owner, _admission, completions):
        sinks = []
        bridge = _bridge(owner, _fake(_unit(RELAY_IDENTITY), sinks, write=Committed("done")))
        assert await _in_operation(owner, lambda: bridge.write(lambda _tx: None)) == Committed("done")
        assert len(sinks) == 1 and len(completions) == 1
        with pytest.raises(ValueError, match="RELAYER"):
            _bridge(owner, _unit(RELAY_IDENTITY), group=Phase3ManagerGroup.INDEXER)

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
            readiness=lambda _report: None,
            wrap_unit_of_work=lambda unit: _bridge(
                owner, _fake(unit, sinks, read=subject, write=Committed(scheduled))
            ),
        )

        assert await _in_operation(owner, lambda: resolver.resolve(subject.dispute_id)) == scheduled
        assert held == [ManagerResourceVector(0, 0, 0)]
        assert len(sinks) == 2 and len(completions) == 2

    _scenario(body)
