"""Focused deterministic tests for the approved Manager recovery policy."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager import composition as manager_composition
from gpu_marketplace.manager.allocation_ports import (
    Allocated,
    CommitOutcomeUnknown,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import SchedulerResourceAdapter
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.scheduler import (
    SchedulerOrchestrator,
    SchedulerRecoveryStopped,
    SchedulerUowRetryExhausted,
)
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationUnknown,
)
from gpu_marketplace.repositories.unit_of_work import (
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
)
from test_manager_resource_admission import _admission, _budget


def _report_clean(report_sink) -> None:
    report_sink(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )


def _new_adapter() -> tuple[SchedulerResourceAdapter, object]:
    general = BoundedExecutor(max_workers=2, max_pending=4)
    deadline = BoundedExecutor(max_workers=1, max_pending=1)
    admission = _admission(
        _budget(capacity=ManagerResourceVector(5, 5, 5)), general, deadline
    )
    return SchedulerResourceAdapter(admission, lambda _completion: None), admission


async def _close_admission(admission) -> None:
    admission.close_admission()
    await admission.drain()
    for executor in admission.executors:
        await executor.shutdown()


def _configure(adapter, stop_event, wait_for_interval, *, claims_allowed=lambda: True):
    adapter.configure_recovery(
        stop_event=stop_event,
        claims_allowed=claims_allowed,
        wait_for_interval=wait_for_interval,
        scan_interval_seconds=7.5,
    )


def test_retry_exhaustion_degrades_then_recovers_on_the_next_authoritative_scan() -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        operation_calls = 0
        waits: list[float] = []
        degraded: list[bool] = []
        recovered: list[bool] = []
        heartbeats: list[bool] = []

        async def wait_for_interval(_event: asyncio.Event, seconds: float) -> bool:
            waits.append(seconds)
            return False

        _configure(adapter, stop_event, wait_for_interval)

        def operation(report_sink):
            nonlocal operation_calls
            operation_calls += 1
            _report_clean(report_sink)
            if operation_calls <= 3:
                raise DependencyUnavailable(sqlstate="08006")
            return "authoritative-success"

        async def cycle() -> bool:
            try:
                result = await adapter.observe_uow(
                    lambda: adapter.submit(operation),
                    repeatable=True,
                    operation_kind="test-read",
                )
            except SchedulerUowRetryExhausted:
                return False
            assert result == "authoritative-success"
            stop_event.set()
            return True

        runner = SchedulerOrchestrator(
            cycle=cycle,
            stop_event=stop_event,
            claim_allowed=lambda: True,
            initial_scan_immediately=True,
            scan_interval_seconds=7.5,
            is_transient_failure=lambda _error: False,
            on_cycle_degraded=lambda: degraded.append(True),
            on_cycle_recovered=lambda: recovered.append(True),
            on_cycle_completed=lambda: heartbeats.append(True),
            wait_for_interval=wait_for_interval,
        )
        try:
            await runner.run()
            assert operation_calls == 4
            # Two bounded retry waits, then the existing scan wait before recovery.
            assert waits == [7.5, 7.5, 7.5]
            assert degraded == [True]
            assert recovered == [True]
            assert heartbeats == [True]
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure",
    [
        DependencyUnavailable(),
        DependencyUnavailable(sqlstate="28P01"),
        DependencyUnavailable(sqlstate="42501"),
        DependencyUnavailable(sqlstate="40001", constraint="jobs_pkey"),
    ],
    ids=["unclassified", "authentication", "grant", "constraint"],
)
def test_fatal_or_unclassified_dependency_is_not_retried(failure) -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        calls = 0
        waits = 0

        async def wait_for_interval(_event: asyncio.Event, _seconds: float) -> bool:
            nonlocal waits
            waits += 1
            return False

        _configure(adapter, stop_event, wait_for_interval)

        def operation(report_sink):
            nonlocal calls
            calls += 1
            _report_clean(report_sink)
            raise failure

        try:
            with pytest.raises(DependencyUnavailable):
                await adapter.observe_uow(
                    lambda: adapter.submit(operation),
                    repeatable=True,
                    operation_kind="test-read",
                )
            assert calls == 1
            assert waits == 0
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_stop_during_retry_wait_prevents_a_new_uow() -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        calls = 0
        waits = 0

        async def wait_for_interval(event: asyncio.Event, seconds: float) -> bool:
            nonlocal waits
            assert event is stop_event
            assert seconds == 7.5
            waits += 1
            stop_event.set()
            return True

        _configure(adapter, stop_event, wait_for_interval)

        def operation(report_sink):
            nonlocal calls
            calls += 1
            _report_clean(report_sink)
            raise DependencyUnavailable(sqlstate="08006")

        try:
            with pytest.raises(SchedulerRecoveryStopped):
                await adapter.observe_uow(
                    lambda: adapter.submit(operation),
                    repeatable=True,
                    operation_kind="test-read",
                )
            assert calls == 1
            assert waits == 1
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_unresolved_cleanup_blocks_retry_and_closes_db_admission() -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        calls = 0
        waits = 0

        async def wait_for_interval(_event: asyncio.Event, _seconds: float) -> bool:
            nonlocal waits
            waits += 1
            return False

        _configure(adapter, stop_event, wait_for_interval)

        def operation(_report_sink):
            nonlocal calls
            calls += 1
            raise DependencyUnavailable(sqlstate="08006")

        try:
            with pytest.raises(ManagerResourceOwnershipError):
                await adapter.observe_uow(
                    lambda: adapter.submit(operation),
                    repeatable=True,
                    operation_kind="test-read",
                )
            snapshot = admission.snapshot()
            assert calls == 1
            assert waits == 0
            assert snapshot.db_admissions_closed
            assert not snapshot.db_ownership_complete
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_unknown_allocation_reconciles_with_original_ids_and_recovers_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        waits: list[float] = []
        expected = (uuid4(), uuid4(), uuid4(), uuid4())
        unknown = CommitOutcomeUnknown(*expected)
        observed: list[tuple] = []
        read_count = 0

        async def wait_for_interval(_event: asyncio.Event, seconds: float) -> bool:
            waits.append(seconds)
            return False

        _configure(adapter, stop_event, wait_for_interval)

        def reconcile(_unit, *, expected):
            nonlocal read_count
            read_count += 1
            observed.append(expected)
            if read_count <= 3:
                result = AllocationUnknown()
            else:
                result = AllocationCommitted(
                    expected[1], expected[2], expected[3], "RUNNING", "ACTIVE"
                )
            return adapter.submit(
                lambda report_sink: (_report_clean(report_sink), result)[1]
            )

        monkeypatch.setattr(adapter, "submit_allocation_reconciliation", reconcile)
        def submit_unknown():
            return adapter.submit(
                lambda report_sink: (_report_clean(report_sink), unknown)[1],
                owner_identity=("allocation", str(expected[0])),
            )

        try:
            with pytest.raises(manager_composition.AllocationReconciliationDeferred):
                await adapter.resolve_allocation(submit_unknown, object())
            assert adapter.has_pending_allocation_for_listing(expected[0])
            assert observed == [expected, expected, expected]
            assert read_count == 3
            assert waits == [7.5, 7.5]

            # A later ordinary scan resolves the same outcome; no allocation
            # submission or replacement identity is created by reconciliation.
            assert await adapter.reconcile_pending_allocations() == frozenset()
            assert observed[-1] == expected
            assert read_count == 4
            assert not adapter.has_pending_allocation_for_listing(expected[0])
            await adapter.drain()
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_commit_rolled_back_allocation_result_is_never_safely_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        waits = 0
        calls = 0
        listing_id, job_id, attempt_id, event_id = (uuid4() for _ in range(4))
        allocated = Allocated(job_id, attempt_id, event_id)
        write_result = CommitRolledBack("08006", allocated)

        async def wait_for_interval(_event: asyncio.Event, _seconds: float) -> bool:
            nonlocal waits
            waits += 1
            return False

        _configure(adapter, stop_event, wait_for_interval)

        class FakeUnitOfWork:
            def write(self, _work, *, report):
                _report_clean(report)
                return write_result

        class Provider:
            def __init__(self, unit_of_work):
                self.unit_of_work = unit_of_work

            def allocate_one_listing(self, _listing_id, _signer):
                nonlocal calls
                calls += 1
                self.unit_of_work.write(lambda _tx: allocated)
                raise DependencyUnavailable(sqlstate="08006")

        monkeypatch.setattr(
            manager_composition, "PostgresAllocationTransaction", Provider
        )
        try:
            with pytest.raises(manager_composition.SchedulerAllocationCommitAttempted):
                await adapter.observe_uow(
                    lambda: adapter.submit_allocation_transaction(
                        FakeUnitOfWork(),
                        listing_id=listing_id,
                        signer=object(),
                    ),
                    repeatable=True,
                    operation_kind="allocation",
                )
            assert calls == 1
            assert waits == 0
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_unknown_allocation_commit_is_reconciled_without_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        waits = 0
        allocate_calls = 0
        expected = (uuid4(), uuid4(), uuid4(), uuid4())
        allocated = Allocated(expected[1], expected[2], expected[3])
        observed: list[tuple] = []

        async def wait_for_interval(_event: asyncio.Event, _seconds: float) -> bool:
            nonlocal waits
            waits += 1
            return False

        _configure(adapter, stop_event, wait_for_interval)

        class FakeUnitOfWork:
            def write(self, _work, *, report):
                _report_clean(report)
                return CommitUnknown("08006", allocated)

        class Provider:
            def __init__(self, unit_of_work):
                self.unit_of_work = unit_of_work

            def allocate_one_listing(self, _listing_id, _signer):
                nonlocal allocate_calls
                allocate_calls += 1
                self.unit_of_work.write(lambda _tx: allocated)
                raise DependencyUnavailable(sqlstate="08006")

        def reconcile(_unit, *, expected):
            observed.append(expected)
            return adapter.submit(
                lambda report_sink: (_report_clean(report_sink), AllocationUnknown())[1]
            )

        monkeypatch.setattr(
            manager_composition, "PostgresAllocationTransaction", Provider
        )
        monkeypatch.setattr(adapter, "submit_allocation_reconciliation", reconcile)
        try:
            with pytest.raises(manager_composition.AllocationReconciliationDeferred):
                await adapter.resolve_allocation(
                    lambda: adapter.submit_allocation_transaction(
                        FakeUnitOfWork(),
                        listing_id=expected[0],
                        signer=object(),
                    ),
                    FakeUnitOfWork(),
                )
            assert allocate_calls == 1
            assert observed == [expected, expected, expected]
            assert waits == 2
            assert adapter.has_pending_allocation_for_listing(expected[0])
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await adapter.drain()
            assert (str(expected[1]), str(expected[2])) in raised.value.unresolved_owner_identities
            assert (str(expected[0]), str(expected[3])) in raised.value.unresolved_owner_identities
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_pending_allocation_capacity_defers_new_writes_and_drain_keeps_all_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        adapter, admission = _new_adapter()
        stop_event = asyncio.Event()
        waits: list[float] = []
        existing = [tuple(uuid4() for _ in range(4)) for _ in range(5)]
        reads: list[tuple] = []
        submissions: list[tuple] = []

        async def wait_for_interval(_event: asyncio.Event, seconds: float) -> bool:
            waits.append(seconds)
            return False

        _configure(adapter, stop_event, wait_for_interval)

        def reconcile(_unit, *, expected):
            reads.append(expected)
            return adapter.submit(
                lambda report_sink: (_report_clean(report_sink), AllocationUnknown())[1]
            )

        def submit_unknown(expected):
            def submit():
                submissions.append(expected)
                return adapter.submit(
                    lambda report_sink: (
                        _report_clean(report_sink), CommitOutcomeUnknown(*expected)
                    )[1],
                    owner_identity=("allocation", str(expected[0])),
                )

            return submit

        monkeypatch.setattr(adapter, "submit_allocation_reconciliation", reconcile)
        try:
            for expected in existing:
                with pytest.raises(manager_composition.AllocationReconciliationDeferred):
                    await adapter.resolve_allocation(submit_unknown(expected), object())

            assert submissions == existing
            assert len(adapter._pending_allocation_reconciliations) == 5
            assert len(reads) == 15
            assert waits == [7.5] * 10

            rejected = tuple(uuid4() for _ in range(4))
            with pytest.raises(manager_composition.AllocationCapacityDeferred):
                await adapter.resolve_allocation(submit_unknown(rejected), object())
            assert submissions == existing
            assert rejected not in reads

            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await adapter.drain()
            identities = set(raised.value.unresolved_owner_identities)
            for listing_id, job_id, _attempt_id, event_id in existing:
                assert (str(job_id), str(_attempt_id)) in identities
                assert (str(listing_id), str(event_id)) in identities
            assert ("allocation", "owner_capacity") not in identities
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())
