import asyncio
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorCapacityError,
    ExecutorClosedError,
)
from gpu_marketplace.manager.outbox import OutboxDispatchCoordinator
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.outbox_runtime import guard_outbox_dispatch_deadline
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmissionClosedError,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    Exhausted,
    FencedClaim,
    FencedUpdated,
    OutboxDelivery,
    SettlementRequest,
    reported_settlement_operation,
)
from gpu_marketplace.repositories.outbox_repair import (
    PostgresOutboxRepair,
    RepairClaimed,
    RepairClaimCommitUnknown,
    RepairFinishCommitUnknown,
    RepairNoopReason,
    RepairReconciled,
    StaleRepairNoop,
)
from gpu_marketplace.repositories.unit_of_work import Abandoned, Committed, CommitUnknown
from gpu_marketplace.manager.supervisor import ManagerGroup
from test_manager_resource_admission import _admission, _budget


@dataclass(frozen=True)
class _Claim:
    claim_id: str


@dataclass(frozen=True)
class _Outcome:
    accepted: bool


def _executor() -> BoundedExecutor:
    return BoundedExecutor(max_workers=1, max_pending=0)


def _managed_admission():
    return _admission(
        _budget(),
        BoundedExecutor(max_workers=2, max_pending=1),
        BoundedExecutor(max_workers=1, max_pending=0),
    )


def _clean_uow_report(report) -> None:
    report(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )


async def _close_admission(admission) -> None:
    admission.close_admission()
    await admission.drain()
    for executor in admission.executors:
        await executor.shutdown()


def _assert_no_pending_executor_tasks() -> None:
    current = asyncio.current_task()
    pending = [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and task.get_name().startswith("manager:bounded-executor")
        and not task.done()
    ]
    assert pending == []


def test_sync_claim_and_settlement_preserve_typed_results_and_async_dispatch() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        event_loop_thread = threading.get_ident()
        claim = _Claim("claim-typed")
        outcome = _Outcome(True)
        worker_threads: list[int] = []
        dispatch_threads: list[int] = []
        settled: list[tuple[_Claim, _Outcome]] = []

        def sync_claim() -> _Claim:
            worker_threads.append(threading.get_ident())
            return claim

        async def dispatch(received_claim: _Claim) -> _Outcome:
            dispatch_threads.append(threading.get_ident())
            assert received_claim is claim
            return outcome

        def sync_settle(received_claim: _Claim, received_outcome: _Outcome) -> None:
            worker_threads.append(threading.get_ident())
            settled.append((received_claim, received_outcome))

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: adapter.wrap_claim(sync_claim)(),
            dispatch=dispatch,
            settle=adapter.wrap_settlement(sync_settle),
        )
        await coordinator.run_once(object())
        await executor.shutdown()

        assert worker_threads
        assert all(thread_id != event_loop_thread for thread_id in worker_threads)
        assert dispatch_threads == [event_loop_thread]
        assert settled == [(claim, outcome)]
        assert executor.snapshot().accepted == 2
        assert executor.snapshot().completed == 2
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_sync_operation_runs_off_loop_while_event_loop_remains_responsive() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        event_loop_thread = threading.get_ident()
        worker_started = asyncio.Event()
        loop_progress = asyncio.Event()
        release_worker = threading.Event()
        worker_finished = threading.Event()

        def blocked_sync_claim() -> int:
            thread_id = threading.get_ident()
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            worker_finished.set()
            return thread_id

        claim_port = adapter.wrap_claim(blocked_sync_claim)
        watchdog = threading.Timer(2.0, release_worker.set)
        watchdog.daemon = True
        watchdog.start()
        try:
            task = asyncio.create_task(claim_port())
            await asyncio.wait_for(worker_started.wait(), timeout=1)
            loop.call_soon(loop_progress.set)
            await asyncio.wait_for(loop_progress.wait(), timeout=1)
            assert not worker_finished.is_set()
            release_worker.set()
            worker_thread = await task
        finally:
            release_worker.set()
            watchdog.cancel()
            await executor.shutdown()

        assert worker_thread != event_loop_thread
        assert worker_finished.is_set()
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_worker_exception_propagates_original_and_diagnostic_is_redacted(caplog) -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        sentinel = "OUTBOX-SYNC-PRIVATE-DETAIL"
        error = RuntimeError(sentinel)

        def broken_claim() -> _Claim:
            raise error

        claim_port = adapter.wrap_claim(broken_claim)
        with caplog.at_level(logging.ERROR, logger="gpu_marketplace.manager.bounded_executor"):
            with pytest.raises(RuntimeError) as caught:
                await claim_port()
        await executor.shutdown()

        assert caught.value is error
        assert "bounded_executor_operation_failed" in caplog.text
        assert sentinel not in caplog.text
        assert executor.snapshot().failed == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_capacity_exhaustion_does_not_start_claim_dispatch_or_settlement() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        blocker_started = asyncio.Event()
        release_blocker = threading.Event()
        calls: list[str] = []

        def blocker() -> None:
            loop.call_soon_threadsafe(blocker_started.set)
            assert release_blocker.wait(timeout=5)

        blocker_handle = executor.submit(blocker)
        try:
            await asyncio.wait_for(blocker_started.wait(), timeout=2)

            def sync_claim() -> _Claim:
                calls.append("claim")
                return _Claim("unadmitted")

            async def dispatch(_claim: _Claim) -> _Outcome:
                calls.append("dispatch")
                return _Outcome(True)

            def settle(_claim: _Claim, _outcome: _Outcome) -> None:
                calls.append("settle")

            coordinator = OutboxDispatchCoordinator(
                claim_for_context=lambda _context: adapter.wrap_claim(sync_claim)(),
                dispatch=dispatch,
                settle=adapter.wrap_settlement(settle),
            )
            with pytest.raises(ExecutorCapacityError):
                await coordinator.run_once(object())

            assert calls == []
            assert executor.snapshot().accepted == 1
            assert executor.snapshot().in_flight == 1
        finally:
            release_blocker.set()
            await blocker_handle.wait()
            await executor.shutdown()

        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_closed_executor_admission_propagates_without_outbox_side_effects() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        executor.close_admission()
        calls: list[str] = []

        def sync_claim() -> _Claim:
            calls.append("claim")
            return _Claim("closed")

        async def dispatch(_claim: _Claim) -> _Outcome:
            calls.append("dispatch")
            return _Outcome(True)

        async def settle(_claim: _Claim, _outcome: _Outcome) -> None:
            calls.append("settle")

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: adapter.wrap_claim(sync_claim)(),
            dispatch=dispatch,
            settle=settle,
        )
        try:
            with pytest.raises(ExecutorClosedError):
                await coordinator.run_once(object())
            assert calls == []
            assert executor.snapshot().accepted == 0
        finally:
            await executor.shutdown()

        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_cancellation_before_worker_admission_submits_nothing() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        calls: list[str] = []

        def sync_claim() -> _Claim:
            calls.append("claim")
            return _Claim("not-started")

        claim_port = adapter.wrap_claim(sync_claim)
        task = asyncio.create_task(claim_port())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert calls == []
        assert executor.snapshot().accepted == 0
        await executor.shutdown()
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_cancellation_during_worker_keeps_executor_slot_until_real_completion() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        calls = 0

        def blocked_claim() -> _Claim:
            nonlocal calls
            calls += 1
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            return _Claim("late")

        claim_port = adapter.wrap_claim(blocked_claim)
        task = asyncio.create_task(claim_port())
        try:
            await asyncio.wait_for(worker_started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

            snapshot = executor.snapshot()
            assert snapshot.in_flight == 1
            assert snapshot.active == 1
            assert snapshot.cancelled_callers == 1
            with pytest.raises(ExecutorCapacityError):
                await claim_port()
            assert calls == 1
        finally:
            release_worker.set()
            await executor.shutdown()

        snapshot = executor.snapshot()
        assert snapshot.in_flight == 0
        assert snapshot.completed == 1
        assert calls == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_late_success_after_cancellation_is_accounted_without_resubmission() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        completed: list[_Claim] = []
        submitted_calls = 0
        result = _Claim("late-success")

        def slow_claim() -> _Claim:
            nonlocal submitted_calls
            submitted_calls += 1
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            completed.append(result)
            return result

        claim_port = adapter.wrap_claim(slow_claim)
        task = asyncio.create_task(claim_port())
        try:
            await asyncio.wait_for(worker_started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert executor.snapshot().in_flight == 1
        finally:
            release_worker.set()
            await executor.shutdown()

        assert completed == [result]
        assert submitted_calls == 1
        assert executor.snapshot().accepted == 1
        assert executor.snapshot().completed == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_cancelled_claim_that_commits_late_is_not_dispatched() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        claim_started = asyncio.Event()
        release_claim = threading.Event()
        committed_claims: list[_Claim] = []
        calls: list[str] = []
        claim = _Claim("late-committed-claim")

        def slow_committed_claim() -> _Claim:
            calls.append("claim")
            loop.call_soon_threadsafe(claim_started.set)
            assert release_claim.wait(timeout=5)
            committed_claims.append(claim)
            return claim

        async def dispatch(received_claim: _Claim) -> _Outcome:
            calls.append("dispatch")
            assert received_claim is claim
            return _Outcome(True)

        async def settle(_claim: _Claim, _outcome: _Outcome) -> None:
            calls.append("settle")

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: adapter.wrap_claim(slow_committed_claim)(),
            dispatch=dispatch,
            settle=settle,
        )
        task = asyncio.create_task(coordinator.run_once(object()))
        try:
            await asyncio.wait_for(claim_started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert executor.snapshot().in_flight == 1
        finally:
            release_claim.set()
            await executor.shutdown()

        assert committed_claims == [claim]
        assert calls == ["claim"]
        assert executor.snapshot().accepted == 1
        assert executor.snapshot().completed == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_late_worker_failure_after_cancellation_is_redacted_and_accounted(caplog) -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        sentinel = "LATE-OUTBOX-WORKER-SECRET"

        def failing_claim() -> _Claim:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            raise RuntimeError(sentinel)

        claim_port = adapter.wrap_claim(failing_claim)
        task = asyncio.create_task(claim_port())
        try:
            await asyncio.wait_for(worker_started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert executor.snapshot().in_flight == 1
        finally:
            release_worker.set()
            with caplog.at_level(
                logging.ERROR, logger="gpu_marketplace.manager.bounded_executor"
            ):
                await executor.shutdown()

        assert executor.snapshot().failed == 1
        assert "bounded_executor_operation_failed" in caplog.text
        assert sentinel not in caplog.text
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_capacity_rejection_during_settlement_is_not_reported_as_success() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        blocker_started = asyncio.Event()
        release_blocker = threading.Event()
        calls: list[str] = []
        claim = _Claim("committed-claim")
        outcome = _Outcome(True)

        def blocker() -> None:
            loop.call_soon_threadsafe(blocker_started.set)
            assert release_blocker.wait(timeout=5)

        blocker_handle = executor.submit(blocker)
        try:
            await asyncio.wait_for(blocker_started.wait(), timeout=2)

            async def claim_one_committed() -> _Claim:
                calls.append("claim")
                return claim

            async def dispatch(received_claim: _Claim) -> _Outcome:
                assert received_claim is claim
                calls.append("dispatch")
                return outcome

            def sync_settle(_claim: _Claim, _outcome: _Outcome) -> None:
                calls.append("settle")

            coordinator = OutboxDispatchCoordinator(
                claim_for_context=lambda _context: claim_one_committed(),
                dispatch=dispatch,
                settle=adapter.wrap_settlement(sync_settle),
            )
            with pytest.raises(ExecutorCapacityError):
                await coordinator.run_once(object())

            assert calls == ["claim", "dispatch"]
            assert coordinator._running is False
        finally:
            release_blocker.set()
            await blocker_handle.wait()
            await executor.shutdown()

        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_cancellation_during_settlement_is_not_reported_as_success_or_retried() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        loop = asyncio.get_running_loop()
        settle_started = asyncio.Event()
        release_settlement = threading.Event()
        settlement_done = threading.Event()
        calls: list[str] = []
        claim = _Claim("claim-1")
        outcome = _Outcome(True)

        async def claim_one_committed() -> _Claim:
            calls.append("claim")
            return claim

        async def dispatch(_claim: _Claim) -> _Outcome:
            calls.append("dispatch")
            return outcome

        def sync_settle(_claim: _Claim, _outcome: _Outcome) -> None:
            calls.append("settle")
            loop.call_soon_threadsafe(settle_started.set)
            assert release_settlement.wait(timeout=5)
            settlement_done.set()

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: claim_one_committed(),
            dispatch=dispatch,
            settle=adapter.wrap_settlement(sync_settle),
        )
        task = asyncio.create_task(coordinator.run_once(object()))
        try:
            await asyncio.wait_for(settle_started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not settlement_done.is_set()
            assert executor.snapshot().in_flight == 1
            assert calls == ["claim", "dispatch", "settle"]
            assert coordinator._running is False
        finally:
            release_settlement.set()
            await executor.shutdown()

        assert settlement_done.is_set()
        assert calls.count("settle") == 1
        assert executor.snapshot().completed == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_complete_synchronous_uow_stays_in_one_worker_context() -> None:
    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        event_loop_thread = threading.get_ident()
        phases: list[tuple[str, int]] = []

        def complete_uow() -> _Claim:
            phases.append(("begin", threading.get_ident()))
            phases.append(("read", threading.get_ident()))
            phases.append(("commit_and_close", threading.get_ident()))
            return _Claim("one-worker-uow")

        try:
            returned_claim = await adapter.wrap_claim(complete_uow)()
        finally:
            await executor.shutdown()

        worker_threads = {thread_id for _, thread_id in phases}
        assert [phase for phase, _ in phases] == ["begin", "read", "commit_and_close"]
        assert len(worker_threads) == 1
        assert event_loop_thread not in worker_threads
        assert returned_claim == _Claim("one-worker-uow")
        assert executor.snapshot().accepted == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_unknown_claim_commit_propagates_without_dispatch_or_resubmission() -> None:
    class CommitOutcomeUnknown(RuntimeError):
        pass

    async def scenario() -> None:
        executor = _executor()
        adapter = OutboxExecutorAdapter(executor, isolated_test_only=True)
        calls: list[str] = []
        unknown = CommitOutcomeUnknown("commit result is unknown")

        def uncertain_claim() -> _Claim:
            calls.append("claim")
            raise unknown

        async def dispatch(_claim: _Claim) -> _Outcome:
            calls.append("dispatch")
            return _Outcome(True)

        async def settle(_claim: _Claim, _outcome: _Outcome) -> None:
            calls.append("settle")

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: adapter.wrap_claim(uncertain_claim)(),
            dispatch=dispatch,
            settle=settle,
        )
        try:
            with pytest.raises(CommitOutcomeUnknown) as caught:
                await coordinator.run_once(object())
        finally:
            await executor.shutdown()

        assert caught.value is unknown
        assert calls == ["claim"]
        assert executor.snapshot().accepted == 1
        assert executor.snapshot().failed == 1
        _assert_no_pending_executor_tasks()

    asyncio.run(scenario())


def test_managed_delivery_ports_forward_real_operation_bound_cleanup_reports() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        completions = []
        reports = []
        consumed = []
        now = datetime.now(timezone.utc)
        claim = FencedClaim(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now,
            hard_deadline_at=now + timedelta(minutes=2),
            payload_json='{"workload_profile":"demo-v1"}',
        )
        request = SettlementRequest(
            claim.event_id,
            claim.attempt_id,
            claim.owner,
            claim.lease_version,
            Acknowledged(),
        )
        outcome = FencedUpdated(request, "ACKED")
        delivery = object.__new__(OutboxDelivery)
        candidate = SimpleNamespace(event_id=claim.event_id, attempt_id=claim.attempt_id)
        batch = SimpleNamespace(candidates=(candidate,))

        def locate_due(report=None, *, after, bound):
            assert after is None
            assert bound == 1
            reports.append(report)
            _clean_uow_report(report)
            return batch

        def claim_candidate(received, report=None):
            assert received is candidate
            reports.append(report)
            _clean_uow_report(report)
            return claim

        def settle(received_claim, decision, *, report=None):
            reports.append(report)
            assert received_claim is claim
            assert isinstance(decision, Acknowledged)
            _clean_uow_report(report)
            return outcome

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate
        delivery.settle = settle
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=completions.append,
        )
        try:
            operations = adapter.wrap_fenced_delivery(delivery)
            settlement = reported_settlement_operation(
                delivery,
                decide=lambda _claim, _observation: Acknowledged(),
                consume=consumed.append,
            )
            settle_port = adapter.wrap_settlement(settlement)

            await operations.locate_due(after=None, bound=1)
            returned_claim = await operations.claim_candidate(candidate)
            await settle_port(returned_claim, object())
            await admission.drain()

            assert returned_claim is claim
            assert reports and all(callable(report) for report in reports)
            assert len(reports) == 3
            assert consumed == [outcome]
            assert len(completions) == 3
            snapshot = admission.snapshot()
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
            assert snapshot.outcome_delivery_complete is True
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_fenced_delivery_ports_use_separate_managed_db_operations_and_sinks() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        completions = []
        reports = []
        candidate = SimpleNamespace(event_id=uuid4(), attempt_id=uuid4())
        batch = object()
        claim = FencedClaim(
            event_id=candidate.event_id,
            attempt_id=candidate.attempt_id,
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=datetime.now(timezone.utc) + timedelta(seconds=30),
            claimed_at=datetime.now(timezone.utc),
            hard_deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            payload_json='{"workload_profile":"demo-v1"}',
        )
        delivery = object.__new__(OutboxDelivery)

        def locate_due(report=None, *, after, bound):
            assert after is None
            assert bound == 3
            reports.append(report)
            _clean_uow_report(report)
            return batch

        def claim_candidate(received_candidate, report=None):
            assert received_candidate is candidate
            reports.append(report)
            _clean_uow_report(report)
            return claim

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=completions.append,
        )
        try:
            operations = adapter.wrap_fenced_delivery(delivery)
            located = await operations.locate_due(after=None, bound=3)
            claimed = await operations.claim_candidate(candidate)
            await admission.drain()

            assert located is batch
            assert claimed is claim
            assert len(reports) == 2 and all(callable(report) for report in reports)
            assert reports[0] is not reports[1]
            assert len(completions) == 2
            assert all(
                completion.operation.lane is ManagerResourceLane.OUTBOX
                for completion in completions
            )
            snapshot = admission.snapshot()
            assert snapshot.accepted_operations == 2
            assert snapshot.completed_operations == 2
            assert snapshot.db_ownership_complete is True
            assert snapshot.outcome_delivery_complete is True
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_fenced_delivery_requires_both_provider_operations_before_wiring() -> None:
    async def scenario() -> None:
        delivery = object.__new__(OutboxDelivery)
        delivery.locate_due = lambda *_args, **_kwargs: None
        delivery.claim_candidate = None
        adapter = OutboxExecutorAdapter(
            resource_admission=_managed_admission(),
            on_outcome=lambda _completion: None,
        )
        try:
            with pytest.raises(TypeError, match="claim_candidate"):
                adapter.wrap_fenced_delivery(delivery)
        finally:
            await _close_admission(adapter._resource_admission)

    asyncio.run(scenario())


def test_transition_era_claim_one_delivery_adapter_is_rejected() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        delivery = object.__new__(OutboxDelivery)
        delivery.claim_one = lambda *_args, **_kwargs: pytest.fail(
            "legacy claim_one must never be invoked"
        )
        delivery.settle = lambda *_args, **_kwargs: None
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=lambda _completion: None,
        )
        try:
            with pytest.raises(TypeError, match="locate_due.*claim_candidate"):
                adapter.wrap_delivery(
                    delivery,
                    decide=lambda _claim, _observation: Acknowledged(),
                    consume=lambda _outcome: None,
                )
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_fenced_candidate_cancellation_retains_worker_until_report_and_suppresses_http() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        completions = []
        started = threading.Event()
        release = threading.Event()
        candidate = SimpleNamespace(event_id=uuid4(), attempt_id=uuid4())
        now = datetime.now(timezone.utc)
        claim = FencedClaim(
            event_id=candidate.event_id,
            attempt_id=candidate.attempt_id,
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now,
            hard_deadline_at=now + timedelta(minutes=2),
            payload_json="{}",
        )
        delivery = object.__new__(OutboxDelivery)

        def locate_due(report=None, *, after, bound):
            _clean_uow_report(report)
            return SimpleNamespace(
                starting_cursor=after,
                candidates=(candidate,),
                last_inspected_cursor=1,
                exhausted_prefix=True,
                cursor_after=lambda count: 1 if count else after,
            )

        def claim_candidate(_candidate, report=None):
            started.set()
            try:
                assert release.wait(3)
                return claim
            finally:
                _clean_uow_report(report)

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate
        operations = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=completions.append,
        ).wrap_fenced_delivery(delivery)
        sends = []

        async def claim_then_send():
            authorized = await operations.claim_candidate(candidate)
            if type(authorized) is FencedClaim:
                sends.append(authorized)

        waiter = asyncio.create_task(claim_then_send())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            shutdown = asyncio.create_task(_close_admission(admission))
            await asyncio.sleep(0)
            assert not shutdown.done()
            assert admission.snapshot().worker_idle is False
            assert sends == []
            release.set()
            await shutdown
            snapshot = admission.snapshot()
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.outcome_delivery_complete is True
            assert snapshot.registry_complete is True
            assert len(completions) == 1
            assert sends == []
        finally:
            release.set()
            if not waiter.done():
                waiter.cancel()
            await _close_admission(admission)

    asyncio.run(scenario())


@pytest.mark.parametrize("fault", ["locate_cleanup", "claim_cleanup", "outcome_delivery"])
def test_fenced_claim_faults_never_reach_http(fault: str) -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        candidate = SimpleNamespace(event_id=uuid4(), attempt_id=uuid4())
        now = datetime.now(timezone.utc)
        claim = FencedClaim(
            event_id=candidate.event_id,
            attempt_id=candidate.attempt_id,
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now,
            hard_deadline_at=now + timedelta(minutes=2),
            payload_json="{}",
        )
        delivery = object.__new__(OutboxDelivery)
        claims = []

        def locate_due(report=None, *, after, bound):
            if fault != "locate_cleanup":
                _clean_uow_report(report)
            return SimpleNamespace(
                starting_cursor=after,
                candidates=(candidate,),
                last_inspected_cursor=1,
                exhausted_prefix=True,
                cursor_after=lambda count: 1 if count else after,
            )

        def claim_candidate(received_candidate, report=None):
            claims.append(received_candidate)
            if fault != "claim_cleanup":
                _clean_uow_report(report)
            return claim

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate

        def observe(_completion):
            if fault == "outcome_delivery":
                raise RuntimeError("outcome delivery failed")

        operations = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=observe,
        ).wrap_fenced_delivery(delivery)
        sends = []

        async def claim_port():
            await operations.locate_due(after=None, bound=1)
            return await operations.claim_candidate(candidate)

        async def dispatch(received):
            sends.append(received)
            return "sent"

        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda _context: claim_port(),
            dispatch=dispatch,
            settle=lambda _claim, _outcome: asyncio.sleep(0),
        )
        try:
            with pytest.raises((ManagerResourceOutcomeDeliveryError, RuntimeError)):
                await coordinator.run_once(object())
            assert sends == []
            if fault == "locate_cleanup" or fault == "outcome_delivery":
                assert claims == []
            else:
                assert claims == [candidate]
            snapshot = admission.snapshot()
            assert snapshot.db_admissions_closed is True
            assert snapshot.db_ownership_complete is False or fault == "outcome_delivery"
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_managed_settlement_decide_failure_has_no_report_and_fails_closed() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        claim = FencedClaim(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=datetime.now(timezone.utc) + timedelta(seconds=30),
            claimed_at=datetime.now(timezone.utc),
            hard_deadline_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            payload_json="{}",
        )
        reports = []
        settlement_calls = []
        primary = RuntimeError("decision failed before unit of work")
        delivery = object.__new__(OutboxDelivery)

        def settle(_claim, _decision, *, report=None):
            settlement_calls.append((report,))
            reports.append(report)
            _clean_uow_report(report)
            raise AssertionError("settlement must not run after decide fails")

        delivery.settle = settle
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=lambda _completion: None,
        )
        try:
            settlement = reported_settlement_operation(
                delivery,
                decide=lambda _claim, _observation: (_ for _ in ()).throw(primary),
                consume=lambda _outcome: pytest.fail("there is no settlement outcome"),
            )
            settle_port = adapter.wrap_settlement(settlement)

            with pytest.raises(RuntimeError) as caught:
                await settle_port(claim, object())
            await admission.wait_for_idle()

            assert caught.value is primary
            assert settlement_calls == []
            assert reports == []
            assert admission.snapshot().worker_idle is True
            assert admission.snapshot().db_ownership_complete is False
            assert admission.snapshot().db_admissions_closed is True
            with pytest.raises(ManagerResourceAdmissionClosedError):
                admission.submit_db(
                    ManagerResourceLane.OUTBOX,
                    ManagerResourceVector(1, 1, 1),
                    lambda report: _clean_uow_report(report),
                    on_outcome=lambda _completion: None,
                )
            snapshot = await admission.drain()
            assert snapshot.db_ownership_complete is False
            assert snapshot.unresolved_db_ownership
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_composed_outbox_runner_skips_send_at_deadline_and_fences_exhausted_settlement() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        now = datetime.now(timezone.utc)
        claim = FencedClaim(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            lease_version=2,
            delivery_attempts=2,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now - timedelta(seconds=3),
            hard_deadline_at=now - timedelta(microseconds=1),
            payload_json='{"workload_profile":"demo-v1"}',
        )
        request = SettlementRequest(
            claim.event_id,
            claim.attempt_id,
            claim.owner,
            claim.lease_version,
            Exhausted(),
        )
        result = FencedUpdated(request, "EXHAUSTED")
        reports = []
        consumed = []
        dispatched = []
        heartbeat = []
        delivery = object.__new__(OutboxDelivery)
        candidate = SimpleNamespace(
            event_id=claim.event_id,
            attempt_id=claim.attempt_id,
            cursor=SimpleNamespace(key=1),
        )

        def locate_due(report, *, after, bound):
            assert after is None and bound == 1
            reports.append(report)
            _clean_uow_report(report)
            return SimpleNamespace(
                starting_cursor=None,
                candidates=(candidate,),
                last_inspected_cursor=candidate.cursor,
                exhausted_prefix=True,
                cursor_after=lambda inspected: candidate.cursor if inspected else None,
            )

        def claim_candidate(received, report):
            assert received is candidate
            reports.append(report)
            _clean_uow_report(report)
            return claim

        def settle(received_claim, decision, *, report=None):
            assert received_claim is claim
            assert isinstance(decision, Exhausted)
            reports.append(report)
            _clean_uow_report(report)
            return result

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate
        delivery.settle = settle
        resources = ManagerOwnedResources(
            admission,
            lambda _completion: None,
            1,
            1,
            lambda report: _clean_uow_report(report),
        )

        async def dispatch(_claim):
            dispatched.append(_claim)
            return object()

        def decide(_claim, _observation):
            pytest.fail("deadline expiry must map directly to Exhausted")

        async def stop_after_cycle(stop_event, _interval):
            stop_event.set()
            return True

        stop_event = asyncio.Event()
        runner = resources.create_fenced_outbox_runner(
            delivery=delivery,
            dispatch=dispatch,
            decide=decide,
            consume=consumed.append,
            max_candidates_per_cycle=1,
            scan_budget_seconds=1,
            wait_for_interval=stop_after_cycle,
        )
        context = SimpleNamespace(
            group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
            stop_event=stop_event,
            claims_allowed=True,
            heartbeat=lambda: heartbeat.append(True),
        )

        try:
            await runner(context)
            await admission.drain()

            assert dispatched == []
            assert reports and len(reports) == 3
            assert all(callable(report) for report in reports)
            assert consumed == [result]
            assert heartbeat == [True]
            snapshot = admission.snapshot()
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
            assert snapshot.outcome_delivery_complete is True
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_outbox_deadline_guard_uses_strict_deadline_and_preserves_claim() -> None:
    async def scenario() -> None:
        deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
        claim = FencedClaim(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=deadline,
            claimed_at=deadline - timedelta(seconds=1),
            hard_deadline_at=deadline,
            payload_json="{}",
        )
        sent = []

        async def dispatch(received_claim):
            sent.append(received_claim)
            return "transport-observed"

        before_deadline = guard_outbox_dispatch_deadline(
            dispatch,
            utc_clock=lambda: deadline - timedelta(microseconds=1),
        )
        at_deadline = guard_outbox_dispatch_deadline(
            dispatch,
            utc_clock=lambda: deadline,
        )

        assert await before_deadline(claim) == "transport-observed"
        late = await at_deadline(claim)

        from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed

        assert isinstance(late, DispatchDeadlineElapsed)
        assert sent == [claim]

    asyncio.run(scenario())


def test_d19_deadline_guard_uses_persisted_attempt_deadline() -> None:
    async def scenario() -> None:
        deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
        claim = RepairClaimed(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            repair_version=1,
            repair_count=1,
            lease_until=deadline,
            claimed_at=deadline - timedelta(seconds=1),
            hard_deadline_at=deadline,
            payload_json="{}",
        )
        sent = []

        async def dispatch(received):
            sent.append(received)
            return "sent"

        guarded = guard_outbox_dispatch_deadline(
            dispatch,
            utc_clock=lambda: deadline,
        )
        result = await guarded(claim)

        from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed

        assert type(result) is DispatchDeadlineElapsed
        assert sent == []

    asyncio.run(scenario())


def test_d19_repair_operations_use_managed_db_admission_and_forward_reports() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        completions = []
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=completions.append,
        )
        event_id = uuid4()
        attempt_id = uuid4()
        claimed_at = datetime.now(timezone.utc)
        lease_until = claimed_at + timedelta(seconds=20)
        claim = RepairClaimed(
            event_id=event_id,
            attempt_id=attempt_id,
            owner="manager-test",
            repair_version=1,
            repair_count=1,
            lease_until=lease_until,
            claimed_at=claimed_at,
            hard_deadline_at=claimed_at + timedelta(seconds=100),
            payload_json="{}",
        )
        reports = []

        class _Unit:
            def write(self, operation, *, report):
                reports.append(report)
                _clean_uow_report(report)
                return write_results.pop(0)

            def read(self, operation, *, report):
                reports.append(report)
                _clean_uow_report(report)
                return SimpleNamespace(
                    attempt_id=attempt_id,
                    repair_owner="manager-test",
                    repair_version=1,
                    repair_lease_until=lease_until,
                )

        write_results = [
            Committed(claim),
            CommitUnknown(
                "08006",
                SimpleNamespace(
                    event_id=event_id,
                    attempt_id=attempt_id,
                    owner="manager-test",
                    repair_version=1,
                ),
            ),
            Abandoned(RepairNoopReason.STALE),
            CommitUnknown("08006", SimpleNamespace()),
        ]
        unit = _Unit()
        provider = PostgresOutboxRepair(
            unit, owner="manager-test", lease=timedelta(seconds=30), repair_budget=3
        )
        operations = adapter.wrap_repair(provider)
        try:
            committed_claim = await operations.claim_repair_resend(uuid4())
            assert committed_claim is claim

            uncertain = await operations.claim_repair_resend(uuid4())
            assert type(uncertain) is RepairClaimCommitUnknown
            reconciled = await operations.reconcile_repair_claim(uncertain)
            assert type(reconciled) is RepairReconciled
            assert reconciled.durable is True

            finished = await operations.finish_repair_resend(
                event_id,
                1,
                "manager-test",
                claimed_at + timedelta(seconds=60),
            )
            assert type(finished) is StaleRepairNoop
            finish_uncertain = await operations.finish_repair_resend(
                event_id,
                1,
                "manager-test",
                claimed_at + timedelta(seconds=60),
            )
            assert type(finish_uncertain) is RepairFinishCommitUnknown

            await admission.drain()
            assert admission.snapshot().db_ownership_complete is True
            assert admission.snapshot().outcome_delivery_complete is True
            assert len(completions) == 5
            assert len(reports) == 5
            assert all(callable(report) for report in reports)
            assert all(
                completion.operation.lane is ManagerResourceLane.OUTBOX
                for completion in completions
            )
            assert [completion.outcome.value for completion in completions] == [
                committed_claim,
                uncertain,
                reconciled,
                finished,
                finish_uncertain,
            ]
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_d19_report_delivery_failure_closes_shared_db_admission() -> None:
    async def scenario() -> None:
        admission = _managed_admission()
        external_outcomes = []
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=external_outcomes.append,
        )
        now = datetime.now(timezone.utc)
        claim = RepairClaimed(
            event_id=uuid4(),
            attempt_id=uuid4(),
            owner="manager-test",
            repair_version=1,
            repair_count=1,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now,
            hard_deadline_at=now + timedelta(seconds=100),
            payload_json="{}",
        )
        provider = PostgresOutboxRepair(
            SimpleNamespace(
                write=lambda _operation, *, report: Committed(claim),
                read=lambda _operation, *, report: None,
            ),
            owner="manager-test",
            lease=timedelta(seconds=30),
            repair_budget=3,
        )
        try:
            with pytest.raises(ManagerResourceOutcomeDeliveryError):
                await adapter.wrap_repair(provider).claim_repair_resend(uuid4())
            snapshot = await admission.drain()
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is False
            assert snapshot.db_admissions_closed is True
            assert snapshot.unresolved_db_ownership
            assert external_outcomes == []
        finally:
            await _close_admission(admission)

    asyncio.run(scenario())


def test_managed_claim_cannot_escape_when_cleanup_evidence_missing():
    async def scenario():
        admission = _managed_admission()
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        claim = adapter.wrap_claim(lambda _report: _Claim('committed'))
        with pytest.raises(ManagerResourceOutcomeDeliveryError):
            await claim()
        assert not admission.snapshot().db_ownership_complete
        admission.close_admission()
        await admission.wait_for_workers_idle()
        for executor in admission.executors:
            await executor.shutdown()
    asyncio.run(scenario())


def test_managed_claim_does_not_escape_failed_outcome_observer():
    async def scenario():
        admission = _managed_admission()
        def fail(_completion):
            raise RuntimeError('delivery failure')
        def claim(report):
            _clean_uow_report(report)
            return _Claim('committed')
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=fail)
        with pytest.raises(RuntimeError, match='delivery failure'):
            await adapter.wrap_claim(claim)()
        assert not admission.snapshot().outcome_delivery_complete
        admission.close_admission()
        await admission.wait_for_workers_idle()
        for executor in admission.executors:
            await executor.shutdown()
    asyncio.run(scenario())


def test_managed_settlement_does_not_report_success_without_cleanup():
    async def scenario():
        admission = _managed_admission()
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        settle = adapter.wrap_settlement(lambda _report, _claim, _outcome: None)
        with pytest.raises(ManagerResourceOutcomeDeliveryError):
            await settle(_Claim('committed'), _Outcome(True))
        assert not admission.snapshot().db_ownership_complete
        admission.close_admission()
        await admission.wait_for_workers_idle()
        for executor in admission.executors:
            await executor.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize('evidence', ['clean', 'missing'])
def test_d19_discovery_uses_canonical_db_admission_and_cleanup(monkeypatch, evidence):
    from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
    async def scenario():
        admission = _managed_admission()
        completed = []
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=completed.append)
        provider = PostgresOutboxRepair(SimpleNamespace(), owner='test', lease=timedelta(seconds=30), repair_budget=3)
        job_id = uuid4()
        seen = []
        def discover(*, cursor, max_jobs, report):
            seen.append((cursor, max_jobs, report))
            if evidence == 'clean':
                _clean_uow_report(report)
            return RepairDiscoveryBatch((job_id,), cursor)
        monkeypatch.setattr(provider, 'discover_due_repairs', discover, raising=False)
        operations = adapter.wrap_repair(provider)
        try:
            if evidence == 'missing':
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await operations.discover_due_repairs(cursor=None, max_jobs=1)
                assert not admission.snapshot().db_ownership_complete
            else:
                batch = await operations.discover_due_repairs(cursor=None, max_jobs=1)
                assert batch.job_ids == (job_id,)
                assert completed[0].operation.lane is ManagerResourceLane.OUTBOX
                assert admission.snapshot().db_ownership_complete
            assert len(seen) == 1 and seen[0][:2] == (None, 1) and callable(seen[0][2])
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


def test_d19_discovery_missing_provider_and_invalid_input_do_not_acquire_ownership(monkeypatch):
    async def scenario():
        admission = _managed_admission()
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        provider = PostgresOutboxRepair(SimpleNamespace(), owner='test', lease=timedelta(seconds=30), repair_budget=3)
        monkeypatch.setattr(provider, 'discover_due_repairs', None, raising=False)
        operations = adapter.wrap_repair(provider)
        try:
            for cursor, bound in [(False, 1), (None, True), (None, 0)]:
                with pytest.raises(ValueError):
                    await operations.discover_due_repairs(cursor=cursor, max_jobs=bound)
            with pytest.raises(RuntimeError, match='discovery provider'):
                await operations.discover_due_repairs(cursor=None, max_jobs=1)
            assert admission.snapshot().accepted_operations == 0
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


def test_d19_discovery_rejects_overfull_provider_batch(monkeypatch):
    from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
    async def scenario():
        admission = _managed_admission()
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        provider = PostgresOutboxRepair(SimpleNamespace(), owner='test', lease=timedelta(seconds=30), repair_budget=3)
        def discover(*, cursor, max_jobs, report):
            _clean_uow_report(report)
            return RepairDiscoveryBatch(tuple(sorted((uuid4(), uuid4()))), cursor)
        monkeypatch.setattr(provider, 'discover_due_repairs', discover, raising=False)
        try:
            with pytest.raises(ValueError, match='exceeds max_jobs'):
                await adapter.wrap_repair(provider).discover_due_repairs(cursor=None, max_jobs=1)
            assert admission.snapshot().db_ownership_complete
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


@pytest.mark.parametrize("cleanup", ["clean", "missing"])
def test_managed_d19_finish_reconciliation_uses_operation_bound_report(monkeypatch, cleanup):
    from gpu_marketplace.repositories.outbox_repair import RepairFinishExpectation, RepairFinishReconciled, RepairFinishObservation
    async def scenario():
        admission = _managed_admission()
        completions = []
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=completions.append)
        provider = PostgresOutboxRepair(SimpleNamespace(), owner="manager-test", lease=timedelta(seconds=30), repair_budget=3)
        expected = RepairFinishExpectation(uuid4(), uuid4(), "manager-test", 2, 2, datetime.now(timezone.utc))
        result = RepairFinishReconciled(expected, RepairFinishObservation.OBSERVED_FINISHED)
        def reconcile(value, *, report):
            assert value is expected
            if cleanup == "clean":
                _clean_uow_report(report)
            return result
        monkeypatch.setattr(provider, "reconcile_repair_finish", reconcile)
        try:
            operations = adapter.wrap_repair(provider)
            if cleanup == "missing":
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await operations.reconcile_repair_finish(expected)
                assert not admission.snapshot().db_ownership_complete
                assert admission.snapshot().db_admissions_closed
            else:
                assert await operations.reconcile_repair_finish(expected) is result
                assert len(completions) == 1
                assert completions[0].operation.owner_identity == ("d19-reconcile-finish", str(expected.event_id))
                assert completions[0].operation.lane is ManagerResourceLane.OUTBOX
                assert admission.snapshot().db_ownership_complete
            before = admission.snapshot().accepted_operations
            with pytest.raises(TypeError):
                await operations.reconcile_repair_finish(object())
            assert admission.snapshot().accepted_operations == before
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["cancel", "delivery_failure", "closed_db"])
def test_outbox_http_uses_bounded_non_db_owner(monkeypatch, mode):
    from gpu_marketplace.manager.outbox_http import SimulatorDispatchHttpAdapter, DispatchObservation, DispatchObservationKind
    from gpu_marketplace.manager.config import ManagerPhase2Config
    async def scenario():
        admission = _managed_admission()
        entered, release = threading.Event(), threading.Event()
        seen = []
        def observer(completion):
            seen.append(completion)
            if mode == "delivery_failure":
                raise RuntimeError("consumer failed")
        async def slow_dispatch(self, claim):
            entered.set()
            release.wait(2)
            return DispatchObservation(DispatchObservationKind.ACCEPTED, 202)
        monkeypatch.setattr(SimulatorDispatchHttpAdapter, '__call__', slow_dispatch)
        transport = SimulatorDispatchHttpAdapter(base_url="http://localhost:8081", config=ManagerPhase2Config(dispatch_token="A"*43, database_url="postgresql+psycopg://gpm_manager_app:p@localhost/test"), max_request_bytes=100, max_response_bytes=100)
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=observer)
        now = datetime.now(timezone.utc)
        claim = RepairClaimed(uuid4(), uuid4(), "owner", 1, 1, now+timedelta(seconds=30), now, now+timedelta(seconds=120), '{}')
        try:
            dispatch = adapter.wrap_dispatch(transport)
            if mode == "closed_db":
                handle = admission.submit_db(ManagerResourceLane.OUTBOX, ManagerResourceVector(1,1,1), lambda report: None, on_outcome=lambda _: None)
                await handle.wait()
                await asyncio.sleep(0)
                with pytest.raises(ManagerResourceAdmissionClosedError):
                    await dispatch(claim)
                assert not entered.is_set()
            else:
                task = asyncio.create_task(dispatch(claim))
                for _ in range(100):
                    if entered.is_set(): break
                    await asyncio.sleep(.002)
                assert entered.is_set()
                assert admission.snapshot().used.database_connections == 0
                assert admission.snapshot().used.executor_slots == 1
                if mode == "cancel":
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError): await task
                    assert not admission.snapshot().worker_idle
                    release.set()
                    await admission.wait_for_workers_idle()
                else:
                    release.set()
                    with pytest.raises(RuntimeError, match="consumer failed"):
                        await task
                    assert not admission.snapshot().outcome_delivery_complete
                assert len(seen) == 1
                assert seen[0].operation.resources.database_connections == 0
        finally:
            release.set()
            await _close_admission(admission)
    asyncio.run(scenario())


def test_outbox_owned_http_dns_timeout_reaps_resolver_before_resource_release(monkeypatch):
    from dataclasses import replace
    import time
    from gpu_marketplace.manager import signer_http, outbox_http
    from test_manager_outbox_http import _claim, _config
    processes = []
    original_spawn = asyncio.create_subprocess_exec
    async def spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', 'import time;time.sleep(2)')
    monkeypatch.setattr(outbox_http, '_TOTAL_TIMEOUT_SECONDS', .05)
    monkeypatch.setattr(outbox_http, '_CONNECT_TIMEOUT_SECONDS', .05)
    async def scenario():
        admission = _managed_admission()
        completions = []
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=completions.append)
        http = outbox_http.SimulatorDispatchHttpAdapter(base_url='http://slow-resolver.invalid:8080', config=_config(), max_request_bytes=4096, max_response_bytes=256)
        now = datetime.now(timezone.utc)
        claim = replace(_claim(), lease_until=now+timedelta(seconds=30), hard_deadline_at=now+timedelta(seconds=120))
        try:
            started = time.monotonic()
            outcome = await adapter.wrap_dispatch(http)(claim)
            elapsed = time.monotonic() - started
            assert outcome.kind is outbox_http.DispatchObservationKind.RETRYABLE
            assert elapsed < .5
            assert processes and all(process.returncode is not None for process in processes)
            assert admission.snapshot().used == ManagerResourceVector(0,0,0)
            assert len(completions) == 1 and completions[0].operation.resources.database_connections == 0
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


@pytest.mark.parametrize('expired', ['lease', 'deadline'])
def test_queued_http_expiry_does_not_exhaust_a_still_live_job(monkeypatch, expired):
    from dataclasses import replace
    from gpu_marketplace.manager.outbox_http import SimulatorDispatchHttpAdapter, decide_dispatch_observation
    from gpu_marketplace.repositories.outbox_delivery import RetryAfter
    from test_manager_outbox_http import _claim, _config
    async def no_http(*args):
        pytest.fail('expired authority cannot start HTTP')
    monkeypatch.setattr(SimulatorDispatchHttpAdapter, '__call__', no_http)
    async def scenario():
        admission = _managed_admission()
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        now = datetime.now(timezone.utc)
        claim = replace(_claim(), lease_until=now-timedelta(seconds=1), hard_deadline_at=now+timedelta(seconds=120) if expired=='lease' else now-timedelta(seconds=1))
        try:
            observation = await adapter.wrap_dispatch(SimulatorDispatchHttpAdapter(base_url='http://localhost:8080', config=_config(), max_request_bytes=4096, max_response_bytes=256))(claim)
            decision = decide_dispatch_observation(claim, observation)
            assert type(decision) is (RetryAfter if expired=='lease' else Exhausted)
            assert admission.snapshot().used == ManagerResourceVector(0,0,0)
        finally:
            await _close_admission(admission)
    asyncio.run(scenario())


def test_http_queued_before_cleanup_fault_cannot_send_after_gate_closes(monkeypatch):
    from dataclasses import replace
    from gpu_marketplace.manager.outbox_http import SimulatorDispatchHttpAdapter, DispatchObservation, DispatchObservationKind
    from test_manager_outbox_http import _claim, _config
    async def scenario():
        admission = _managed_admission()
        release = threading.Event()
        entered = [threading.Event(), threading.Event()]
        sent = []
        def block(index):
            entered[index].set()
            release.wait(3)
        handles = [admission.submit_non_db(ManagerResourceLane.SCHEDULER, ManagerResourceVector(1,0,1), block, index, on_outcome=lambda _: None) for index in range(2)]
        async def dispatch(self, claim):
            sent.append(claim)
            return DispatchObservation(DispatchObservationKind.ACCEPTED, 202)
        monkeypatch.setattr(SimulatorDispatchHttpAdapter, '__call__', dispatch)
        adapter = OutboxExecutorAdapter(resource_admission=admission, on_outcome=lambda _: None)
        now = datetime.now(timezone.utc)
        claim = replace(_claim(), lease_until=now+timedelta(seconds=30), hard_deadline_at=now+timedelta(seconds=120))
        task = None
        try:
            for _ in range(100):
                if all(event.is_set() for event in entered): break
                await asyncio.sleep(.002)
            assert all(event.is_set() for event in entered)
            task = asyncio.create_task(adapter.wrap_dispatch(SimulatorDispatchHttpAdapter(base_url='http://localhost:8080', config=_config(), max_request_bytes=4096, max_response_bytes=256))(claim))
            await asyncio.sleep(0)
            assert admission.snapshot().accepted_operations == 3
            fault = admission.submit_db(ManagerResourceLane.FINALIZATION_CANDIDATE, ManagerResourceVector(1,1,1), lambda report: None, on_outcome=lambda _: None, owner_identity=('cleanup-fault', 'attempt'))
            await fault.wait()
            await asyncio.sleep(0)
            assert admission.snapshot().db_admissions_closed
            release.set()
            with pytest.raises(ManagerResourceAdmissionClosedError):
                await task
            assert sent == []
        finally:
            release.set()
            for handle in handles:
                await handle.wait()
            if task is not None and not task.done():
                await task
            await _close_admission(admission)
    asyncio.run(scenario())
