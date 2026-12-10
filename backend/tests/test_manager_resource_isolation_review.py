"""Owner-review regressions for Manager resource isolation contracts."""

from __future__ import annotations

import asyncio
import threading

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorAdmissionOwnedError,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceAdmissionState,
    ManagerResourceBudget,
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    DrainOutcome,
    ManagerDrainIncompleteError,
    ManagerGroup,
    ManagerGroupContext,
    ManagerSupervisor,
)


def _publish_clean(report_sink, value=None):
    report_sink(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )
    return value


def _unit() -> ManagerResourceVector:
    return ManagerResourceVector(1, 1, 1)


def _budget(
    *,
    executor_slots: int,
    deadline_slots: int = 1,
    scheduler_slots: int = 1,
    outbox_slots: int = 1,
) -> ManagerResourceBudget:
    reservations = {
        ManagerResourceLane.SCHEDULER: ManagerResourceVector(
            scheduler_slots, scheduler_slots, scheduler_slots
        ),
        ManagerResourceLane.OUTBOX: ManagerResourceVector(
            outbox_slots, outbox_slots, outbox_slots
        ),
        ManagerResourceLane.FINALIZATION_CANDIDATE: ManagerResourceVector(2, 2, 2),
        ManagerResourceLane.FINALIZATION_DEADLINE: ManagerResourceVector(
            deadline_slots, deadline_slots, deadline_slots
        ),
    }
    return ManagerResourceBudget(
        capacity=ManagerResourceVector(executor_slots, executor_slots, executor_slots),
        reservations=reservations,
    )


def _lane_executors(
    general: BoundedExecutor,
    deadline: BoundedExecutor,
    candidate: BoundedExecutor | None = None,
) -> dict[ManagerResourceLane, BoundedExecutor]:
    if candidate is None:
        candidate = getattr(general, "_review_candidate_executor", None)
    if candidate is None:
        candidate = BoundedExecutor(max_workers=2, max_pending=0)
        setattr(general, "_review_candidate_executor", candidate)
    return {
        ManagerResourceLane.SCHEDULER: general,
        ManagerResourceLane.OUTBOX: general,
        ManagerResourceLane.FINALIZATION_CANDIDATE: candidate,
        ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
    }


async def _shutdown_executors(
    general: BoundedExecutor, deadline: BoundedExecutor
) -> None:
    candidate = getattr(general, "_review_candidate_executor", None)
    executors = tuple(
        dict.fromkeys(
            executor
            for executor in (general, candidate, deadline)
            if executor is not None
        )
    )
    for executor in executors:
        if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
            await executor.shutdown()


async def _wait_for_thread_event(event: threading.Event) -> None:
    assert await asyncio.wait_for(asyncio.to_thread(event.wait, 3), timeout=4)


def test_deadline_worker_starts_while_candidate_and_general_queue_are_blocked() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=2, max_pending=2)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        lane_executors = _lane_executors(general, deadline)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=7, scheduler_slots=2, outbox_slots=2),
            lane_executors=lane_executors,
        )
        candidate_started = [threading.Event(), threading.Event()]
        candidate_release = threading.Event()
        scheduler_started = [threading.Event(), threading.Event()]
        outbox_started = [threading.Event(), threading.Event()]
        general_release = threading.Event()
        deadline_started = threading.Event()
        session_cleanup_finished = threading.Event()
        handles = []

        def blocked(
            started: threading.Event,
            release: threading.Event,
        ) -> str:
            started.set()
            assert release.wait(timeout=5)
            return "finished"

        def deadline_uow() -> str:
            deadline_started.set()
            session_cleanup_finished.set()
            return "deadline-progressed"

        def on_outcome(_completion: ManagerResourceCompletion) -> None:
            return None

        try:
            for started in candidate_started:
                handles.append(
                    admission.submit(
                        ManagerResourceLane.FINALIZATION_CANDIDATE,
                        _unit(),
                        blocked,
                        started,
                        candidate_release,
                        on_outcome=on_outcome,
                        owner_identity=f"candidate-{len(handles)}",
                    )
                )
            for started in candidate_started:
                await _wait_for_thread_event(started)
            assert lane_executors[
                ManagerResourceLane.FINALIZATION_CANDIDATE
            ].snapshot().active == 2

            for started in scheduler_started:
                handles.append(
                    admission.submit(
                        ManagerResourceLane.SCHEDULER,
                        _unit(),
                        blocked,
                        started,
                        general_release,
                        on_outcome=on_outcome,
                    )
                )
            for started in outbox_started:
                handles.append(
                    admission.submit(
                        ManagerResourceLane.OUTBOX,
                        _unit(),
                        blocked,
                        started,
                        general_release,
                        on_outcome=on_outcome,
                    )
                )

            assert (general.snapshot().active, general.snapshot().pending) == (2, 2)
            handles.append(
                admission.submit(
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                    _unit(),
                    deadline_uow,
                    on_outcome=on_outcome,
                    owner_identity="deadline-under-candidate-saturation",
                )
            )

            # All three stages are visible independently: the provider's ledger
            # accepts it, its lane-owned executor accepts it, and the real
            # deadline worker starts and completes while candidates stay live.
            assert admission.snapshot().accepted_operations == 7
            assert deadline.snapshot().accepted == 1
            assert (general.snapshot().active, general.snapshot().pending) == (2, 2)
            await _wait_for_thread_event(deadline_started)
            assert await handles[-1].wait() == "deadline-progressed"
            assert session_cleanup_finished.is_set()
            assert not candidate_release.is_set()
            assert general.snapshot().active == 2
            assert general.snapshot().pending == 2

            candidate_release.set()
            await _wait_for_thread_event(scheduler_started[0])
            general_release.set()
            assert await asyncio.gather(*(handle.wait() for handle in handles)) == [
                *(["finished"] * 6),
                "deadline-progressed",
            ]
        finally:
            candidate_release.set()
            general_release.set()
            if handles:
                await asyncio.gather(*(handle.wait() for handle in handles), return_exceptions=True)
            admission.close_admission()
            await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_capacity_budget_must_fit_unique_mapped_executor_instances() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=2, max_pending=2)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        try:
            lane_executors = _lane_executors(general, deadline)
            assert sum(executor.capacity for executor in set(lane_executors.values())) == 7
            with pytest.raises(ValueError, match="executor|capacity"):
                ManagerResourceAdmission(
                    _budget(executor_slots=8),
                    lane_executors=lane_executors,
                )
        finally:
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_candidate_lane_requires_its_own_worker_executor() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=4, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        try:
            with pytest.raises(ValueError, match="candidate lane requires a distinct"):
                ManagerResourceAdmission(
                    _budget(executor_slots=5),
                    lane_executors={
                        ManagerResourceLane.SCHEDULER: general,
                        ManagerResourceLane.OUTBOX: general,
                        ManagerResourceLane.FINALIZATION_CANDIDATE: general,
                        ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
                    },
                )
        finally:
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_lane_reservation_must_fit_mapped_worker_capacity() -> None:
    async def scenario() -> None:
        # The general pool can hold four admitted submissions, but only one
        # candidate worker is injected, but the candidate lane reserves two.
        general = BoundedExecutor(max_workers=1, max_pending=3)
        candidate = BoundedExecutor(max_workers=1, max_pending=4)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        try:
            with pytest.raises(ValueError, match="worker capacity"):
                ManagerResourceAdmission(
                    _budget(executor_slots=5),
                    lane_executors=_lane_executors(general, deadline, candidate),
                )
        finally:
            await general.shutdown()
            await candidate.shutdown()
            await deadline.shutdown()

    asyncio.run(scenario())


def test_logical_executor_budget_may_be_stricter_than_physical_capacity() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        budget = ManagerResourceBudget(
            capacity=ManagerResourceVector(4, 4, 4),
            reservations={lane: _unit() for lane in ManagerResourceLane},
        )
        admission = ManagerResourceAdmission(
            budget,
            lane_executors=_lane_executors(general, deadline),
        )
        try:
            assert sum(executor.capacity for executor in admission.executors) == 7
            assert admission.snapshot().capacity.executor_slots == 4
        finally:
            admission.close_admission()
            await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_owned_executors_reject_direct_submit_and_second_admission_owner() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        release = threading.Event()
        started = threading.Event()

        def blocked() -> str:
            started.set()
            assert release.wait(timeout=5)
            return "finished"

        try:
            for executor in admission.executors:
                with pytest.raises(ExecutorAdmissionOwnedError):
                    executor.submit(blocked)
            with pytest.raises(RuntimeError, match="owner|admission|managed"):
                ManagerResourceAdmission(
                    _budget(executor_slots=5),
                    lane_executors=_lane_executors(general, deadline),
                )

            handle = admission.submit(
                ManagerResourceLane.SCHEDULER,
                _unit(),
                blocked,
                on_outcome=lambda _outcome: None,
            )
            await _wait_for_thread_event(started)
            assert general.snapshot().in_flight == 1
            assert admission.snapshot().used == _unit()
            release.set()
            assert await handle.wait() == "finished"
        finally:
            release.set()
            admission.close_admission()
            await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_managed_outbox_rejects_unfenced_claim_and_keeps_settlement_managed() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        outcomes = []
        managed_outbox = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=outcomes.append,
        )
        bypass_outbox = OutboxExecutorAdapter(general, isolated_test_only=True)
        try:
            with pytest.raises(ExecutorAdmissionOwnedError):
                await bypass_outbox.wrap_claim(lambda: "bypass")()

            with pytest.raises(TypeError, match="require locate_due and claim_candidate"):
                managed_outbox.wrap_claim(
                    lambda sink: _publish_clean(sink, "unfenced-claim")
                )
            assert admission.snapshot().accepted_operations == 0
            settled = []
            await managed_outbox.wrap_settlement(
                lambda sink, claim, outcome: _publish_clean(sink, settled.append((claim, outcome)))
            )("fenced-claim", "accepted")

            admission.close_admission()
            snapshot = await admission.drain()
            assert snapshot.accepted_operations == 1
            assert snapshot.completed_operations == 1
            assert snapshot.outcome_deliveries == 1
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert snapshot.by_lane[ManagerResourceLane.OUTBOX] == ManagerResourceVector(0, 0, 0)
            assert len(outcomes) == 1
            assert outcomes[0].outcome.succeeded
            assert settled == [("fenced-claim", "accepted")]
        finally:
            admission.close_admission()
            await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_cancelled_waiters_keep_typed_outcomes_owned_until_delivery_drains() -> None:
    class CommitOutcomeUnknown(RuntimeError):
        pass

    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=2, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=6, deadline_slots=2),
            lane_executors=_lane_executors(general, deadline),
        )
        started = [threading.Event(), threading.Event()]
        release_workers = threading.Event()
        cleanup_finished = [threading.Event(), threading.Event()]
        delivered = []
        expected_value = object()
        expected_error = CommitOutcomeUnknown("commit acknowledgement lost")

        def successful_uow() -> object:
            started[0].set()
            assert release_workers.wait(timeout=5)
            cleanup_finished[0].set()
            return expected_value

        def unknown_commit_uow() -> object:
            started[1].set()
            assert release_workers.wait(timeout=5)
            cleanup_finished[1].set()
            raise expected_error

        def owner(completion: ManagerResourceCompletion) -> None:
            assert any(
                operation.operation_id == completion.operation.operation_id
                for operation in admission.snapshot().unresolved_operations
            )
            delivered.append(completion)

        handles = []
        try:
            handles.append(
                admission.submit(
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                    _unit(),
                    successful_uow,
                    on_outcome=owner,
                    owner_identity="job-1:attempt-1",
                )
            )
            handles.append(
                admission.submit(
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                    _unit(),
                    unknown_commit_uow,
                    on_outcome=owner,
                    owner_identity=("job-2", "attempt-2"),
                )
            )
            for event in started:
                await _wait_for_thread_event(event)

            waiter_entered = [asyncio.Event() for _ in handles]

            async def wait_with_signal(handle, entered: asyncio.Event):
                entered.set()
                return await handle.wait()

            waiters = [
                asyncio.create_task(wait_with_signal(handle, entered))
                for handle, entered in zip(handles, waiter_entered, strict=True)
            ]
            await asyncio.gather(*(entered.wait() for entered in waiter_entered))
            for waiter in waiters:
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter

            # The original caller handles are abandoned; only the retained
            # provider owner can now observe the exact typed outcomes.
            handles.clear()
            waiters.clear()
            assert admission.snapshot().used == ManagerResourceVector(2, 2, 2)
            actual_drain = admission.drain
            drain_entered = asyncio.Event()

            async def observed_drain() -> None:
                drain_entered.set()
                await actual_drain()

            admission.drain = observed_drain
            drain = asyncio.create_task(admission.drain())
            await drain_entered.wait()
            assert not drain.done(), "drain must retain the worker and its owner"
            release_workers.set()
            await drain
            assert all(event.is_set() for event in cleanup_finished)
            assert admission.snapshot().used == ManagerResourceVector(0, 0, 0)
            assert admission.snapshot().unresolved_operations == ()
            assert len(delivered) == 2
            successful = next(
                completion for completion in delivered
                if completion.operation.owner_identity == "job-1:attempt-1"
            )
            failed = next(
                completion for completion in delivered
                if completion.operation.owner_identity == ("job-2", "attempt-2")
            )
            assert successful.outcome.value is expected_value
            assert failed.outcome.value is None
            assert failed.outcome.error is expected_error
            assert admission.snapshot().outcome_deliveries == 2
            assert admission.snapshot().outcome_delivery_failures == 0
            assert admission.snapshot().unresolved_outcome_deliveries == ()
        finally:
            release_workers.set()
            admission.close_admission()
            await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_shutdown_observation_timeout_keeps_worker_and_engine_owned_until_drain() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=4, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        observation_waiting = asyncio.Event()
        observation_expired = asyncio.Event()
        release_worker = threading.Event()
        worker_cleanup_finished = threading.Event()
        engine_disposed = False
        shutdown_order = []
        outcomes = []
        result = object()

        def stalled_uow() -> object:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            worker_cleanup_finished.set()
            return result

        def owner(completion: ManagerResourceCompletion) -> None:
            outcomes.append(completion)

        async def deadline_waiter(_seconds: float) -> None:
            observation_waiting.set()
            await observation_expired.wait()

        async def finalization_runner(context: ManagerGroupContext) -> None:
            handle = admission.submit(
                ManagerResourceLane.FINALIZATION_DEADLINE,
                _unit(),
                stalled_uow,
                on_outcome=owner,
                owner_identity=("job-7", "attempt-2"),
            )
            await worker_started.wait()
            await handle.wait()

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners={
                group: (
                    finalization_runner
                    if group is ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE
                    else passive
                )
                for group in ManagerGroup
            },
            drain_budget_seconds=1,
            drain_deadline_waiter=deadline_waiter,
        )
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
        )
        actual_general_shutdown = general.shutdown
        actual_deadline_shutdown = deadline.shutdown

        async def checked_general_shutdown() -> None:
            snapshot = admission.snapshot()
            assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED
            assert snapshot.outcome_deliveries == 1
            assert snapshot.unresolved_outcome_deliveries == ()
            assert len(outcomes) == 1
            shutdown_order.append("general")
            await actual_general_shutdown()

        async def checked_deadline_shutdown() -> None:
            snapshot = admission.snapshot()
            assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED
            assert snapshot.outcome_deliveries == 1
            assert snapshot.unresolved_outcome_deliveries == ()
            assert len(outcomes) == 1
            shutdown_order.append("deadline")
            await actual_deadline_shutdown()

        general.shutdown = checked_general_shutdown
        deadline.shutdown = checked_deadline_shutdown

        async def managed_process() -> None:
            nonlocal engine_disposed
            try:
                await lifecycle.run()
            finally:
                engine_disposed = True

        manager_task = asyncio.create_task(managed_process())
        try:
            await asyncio.wait_for(worker_started.wait(), timeout=3)
            lifecycle.request_stop()
            await asyncio.wait_for(observation_waiting.wait(), timeout=3)
            observation_expired.set()
            assert await asyncio.wait_for(
                supervisor.wait_for_drain_timeout(), timeout=3
            ) is DrainOutcome.INCOMPLETE

            # The observer's deadline is bounded; the synchronous callable,
            # resource record, engine, and executor remain owned while it runs.
            assert not manager_task.done()
            assert not lifecycle.cleanup_complete
            assert deadline.snapshot().in_flight == 1
            assert len(admission.snapshot().unresolved_operations) == 1
            assert admission.snapshot().used == _unit()
            assert not worker_cleanup_finished.is_set()
            assert not engine_disposed

            release_worker.set()
            with pytest.raises(ManagerDrainIncompleteError):
                await manager_task

            # Resource cleanup completed, but the Supervisor's bounded
            # observation still makes this an incomplete (not clean) shutdown.
            assert lifecycle.cleanup_complete
            assert deadline.snapshot().in_flight == 0
            assert general.snapshot().in_flight == 0
            assert admission.snapshot().unresolved_operations == ()
            assert general.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert admission.executors[1].snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert deadline.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert shutdown_order == ["general", "deadline"]
            assert worker_cleanup_finished.is_set()
            assert len(outcomes) == 1
            assert outcomes[0].operation.owner_identity == ("job-7", "attempt-2")
            assert outcomes[0].outcome.value is result
            assert engine_disposed
        finally:
            release_worker.set()
            observation_expired.set()
            if not manager_task.done():
                try:
                    await manager_task
                except ManagerDrainIncompleteError:
                    pass

    asyncio.run(scenario())


def test_outcome_owner_drain_runs_before_admission_closes() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        order = []
        owner_calls = 0

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        async def drain_outcome_owner() -> None:
            nonlocal owner_calls
            owner_calls += 1
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING
            order.append("owner-drain-start")
            if owner_calls == 1:
                reconciliation = admission.submit(
                    ManagerResourceLane.SCHEDULER,
                    _unit(),
                    lambda: "reconciled",
                    on_outcome=lambda _completion: None,
                )
                assert await reconciliation.wait() == "reconciled"
            order.append("owner-drain-complete")

        supervisor = ManagerSupervisor(runners={group: passive for group in ManagerGroup})
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
            outcome_owner_drain=drain_outcome_owner,
        )
        actual_close_admission = admission.close_admission
        actual_general_shutdown = general.shutdown
        actual_deadline_shutdown = deadline.shutdown

        def checked_close_admission() -> None:
            if admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING:
                order.append("admission-close")
            actual_close_admission()

        async def checked_general_shutdown() -> None:
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.DRAINED
            order.append("general-shutdown")
            await actual_general_shutdown()

        async def checked_deadline_shutdown() -> None:
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.DRAINED
            order.append("deadline-shutdown")
            await actual_deadline_shutdown()

        admission.close_admission = checked_close_admission
        general.shutdown = checked_general_shutdown
        deadline.shutdown = checked_deadline_shutdown

        task = asyncio.create_task(lifecycle.run())
        lifecycle.request_stop()
        await task
        assert order == [
            "owner-drain-start",
            "owner-drain-complete",
            "owner-drain-start",
            "owner-drain-complete",
            "admission-close",
            "general-shutdown",
            "deadline-shutdown",
        ]
        assert lifecycle.cleanup_complete

    asyncio.run(scenario())


def test_outcome_owner_drain_waits_for_late_worker_and_reconciliation_outcomes() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        worker_started = threading.Event()
        release_worker = threading.Event()
        events = []
        owner_calls = 0

        def original_uow() -> str:
            worker_started.set()
            assert release_worker.wait(timeout=5)
            return "commit-outcome-unknown"

        def observe(completion: ManagerResourceCompletion) -> None:
            events.append(("outcome", completion.outcome.value))

        async def drain_owner() -> None:
            nonlocal owner_calls
            owner_calls += 1
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING
            events.append(("owner-drain", owner_calls))
            if owner_calls == 1:
                # This item must already be present: the provider waits for
                # existing workers and their synchronous outcome callbacks.
                assert events[0] == ("outcome", "commit-outcome-unknown")
                reconciliation = admission.submit(
                    ManagerResourceLane.SCHEDULER,
                    _unit(),
                    lambda: "reconciled",
                    on_outcome=observe,
                )
                assert await reconciliation.wait() == "reconciled"

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners={group: passive for group in ManagerGroup})
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )
        original = admission.submit(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            _unit(),
            original_uow,
            on_outcome=observe,
            owner_identity=("job-late", "attempt-3"),
        )
        assert await asyncio.to_thread(worker_started.wait, 3)

        idle_barrier_entered = asyncio.Event()
        actual_wait_for_idle = admission.wait_for_idle

        async def observed_wait_for_idle() -> None:
            idle_barrier_entered.set()
            await actual_wait_for_idle()

        admission.wait_for_idle = observed_wait_for_idle
        task = asyncio.create_task(lifecycle.run())
        try:
            lifecycle.request_stop()
            await idle_barrier_entered.wait()
            assert not task.done()
            assert owner_calls == 0
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING

            release_worker.set()
            await task
            assert await original.wait() == "commit-outcome-unknown"
            assert owner_calls == 2
            assert events == [
                ("outcome", "commit-outcome-unknown"),
                ("owner-drain", 1),
                ("outcome", "reconciled"),
                ("owner-drain", 2),
            ]
            assert admission.snapshot().outcome_deliveries == 2
            assert admission.snapshot().unresolved_operations == ()
            assert lifecycle.cleanup_complete
            assert general.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert deadline.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        finally:
            release_worker.set()
            if not task.done():
                try:
                    await task
                except BaseException:
                    pass
            snapshot = admission.snapshot()
            if snapshot.lifecycle is ManagerResourceAdmissionState.ACCEPTING:
                admission.close_admission()
            if admission.snapshot().lifecycle in {
                ManagerResourceAdmissionState.ACCEPTING,
                ManagerResourceAdmissionState.CLOSING,
            }:
                await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "cancel_phase", ["initial_idle", "outcome_owner", "reconciliation_idle"]
)
@pytest.mark.parametrize("primary_is_cancellation", [False, True])
def test_repeated_cancellation_cannot_interrupt_owned_lifecycle_cleanup(
    cancel_phase: str, primary_is_cancellation: bool
) -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=3, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        original_started = threading.Event()
        release_original = threading.Event()
        original_cleanup_finished = threading.Event()
        reconciliation_started = threading.Event()
        release_reconciliation = threading.Event()
        reconciliation_cleanup_finished = threading.Event()
        completion_received = asyncio.Event()
        owner_entered = asyncio.Event()
        owner_cancelled = asyncio.Event()
        release_owner = asyncio.Event()
        reconciliation_submitted = asyncio.Event()
        reconciliation_idle_entered = asyncio.Event()
        owner_calls = 0
        delivered: list[ManagerResourceCompletion] = []

        class CommitOutcomeUnknown(RuntimeError):
            pass

        late_error = CommitOutcomeUnknown("commit acknowledgement was lost")
        primary_error: BaseException
        if primary_is_cancellation:
            primary_error = asyncio.CancelledError("supervisor caller cancellation")
        else:
            primary_error = RuntimeError("primary supervisor failure")

        def original_uow() -> None:
            original_started.set()
            assert release_original.wait(timeout=5)
            original_cleanup_finished.set()
            raise late_error

        def reconciliation_uow() -> str:
            reconciliation_started.set()
            assert release_reconciliation.wait(timeout=5)
            reconciliation_cleanup_finished.set()
            return "reconciled"

        def observe(completion: ManagerResourceCompletion) -> None:
            delivered.append(completion)
            if completion.operation.owner_identity == ("job-late", "attempt-8"):
                completion_received.set()

        class FailedSupervisor:
            stop_event = asyncio.Event()
            active_task_count = 0

            async def run(self) -> None:
                raise primary_error

        async def drain_owner() -> None:
            nonlocal owner_calls
            owner_calls += 1
            if owner_calls == 1:
                owner_entered.set()
                if cancel_phase == "outcome_owner":
                    try:
                        await release_owner.wait()
                    except asyncio.CancelledError:
                        owner_cancelled.set()
                        raise
                assert completion_received.is_set()
                assert len(delivered) == 1
                assert delivered[0].outcome.error is late_error
                admission.submit(
                    ManagerResourceLane.SCHEDULER,
                    _unit(),
                    reconciliation_uow,
                    on_outcome=observe,
                )
                reconciliation_submitted.set()

        supervisor = FailedSupervisor()
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,  # type: ignore[arg-type]
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )
        original_handle = admission.submit(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            _unit(),
            original_uow,
            on_outcome=observe,
            owner_identity=("job-late", "attempt-8"),
        )
        await _wait_for_thread_event(original_started)

        initial_idle_entered = asyncio.Event()
        actual_wait_for_idle = admission.wait_for_idle
        wait_for_idle_calls = 0

        async def observed_wait_for_idle() -> None:
            nonlocal wait_for_idle_calls
            wait_for_idle_calls += 1
            if wait_for_idle_calls == 1:
                initial_idle_entered.set()
            else:
                reconciliation_idle_entered.set()
                await reconciliation_submitted.wait()
            await actual_wait_for_idle()

        admission.wait_for_idle = observed_wait_for_idle
        engine_disposed = False
        engine_disposal_state = None

        async def lifecycle_then_dispose_engine() -> None:
            nonlocal engine_disposed, engine_disposal_state
            try:
                await lifecycle.run()
            finally:
                snapshot = admission.snapshot()
                engine_disposal_state = (
                    lifecycle.cleanup_complete,
                    snapshot.lifecycle,
                    snapshot.used,
                    snapshot.unresolved_operations,
                    tuple(
                        executor.snapshot().lifecycle
                        for executor in admission.executors
                    ),
                    original_cleanup_finished.is_set(),
                    reconciliation_cleanup_finished.is_set(),
                )
                engine_disposed = True

        manager_task = asyncio.create_task(lifecycle_then_dispose_engine())

        async def cancel_repeatedly_at_barrier() -> None:
            loop = asyncio.get_running_loop()
            for _ in range(3):
                manager_task.cancel()
                cancellation_dispatched = asyncio.Event()
                # Task cancellation is queued before this callback. Waiting
                # for this loop turn proves the lifecycle handled each cancel.
                loop.call_soon(cancellation_dispatched.set)
                await cancellation_dispatched.wait()
                assert not manager_task.done()

        try:
            await initial_idle_entered.wait()
            if cancel_phase == "initial_idle":
                await cancel_repeatedly_at_barrier()
                assert not engine_disposed
                assert admission.snapshot().used == _unit()
                assert len(admission.snapshot().unresolved_operations) == 1
                release_original.set()
            else:
                release_original.set()
                await completion_received.wait()
                await owner_entered.wait()
                if cancel_phase == "outcome_owner":
                    await cancel_repeatedly_at_barrier()
                    assert not engine_disposed
                    assert owner_calls == 1
                    assert not owner_cancelled.is_set(), (
                        "caller cancellation must not cancel the owned outcome drain"
                    )
                    assert not reconciliation_submitted.is_set()
                    release_owner.set()
                else:
                    await reconciliation_idle_entered.wait()
                    assert reconciliation_submitted.is_set()
                    await _wait_for_thread_event(reconciliation_started)
                    await cancel_repeatedly_at_barrier()
                    assert not engine_disposed

            await completion_received.wait()
            await reconciliation_submitted.wait()
            await _wait_for_thread_event(reconciliation_started)
            assert not manager_task.done()
            assert not engine_disposed
            assert admission.snapshot().used == _unit()
            assert len(admission.snapshot().unresolved_operations) == 1
            assert not reconciliation_cleanup_finished.is_set()

            if cancel_phase != "reconciliation_idle":
                await reconciliation_idle_entered.wait()
            release_reconciliation.set()
            try:
                await manager_task
            except BaseException as error:
                assert error is primary_error
            else:
                pytest.fail("the primary supervisor failure must remain caller-visible")

            assert engine_disposed
            assert engine_disposal_state is not None
            assert engine_disposal_state[0] is True
            assert engine_disposal_state[1] is ManagerResourceAdmissionState.DRAINED
            assert engine_disposal_state[2] == ManagerResourceVector(0, 0, 0)
            assert engine_disposal_state[3] == ()
            assert all(
                state is ExecutorLifecycle.CLOSED
                for state in engine_disposal_state[4]
            )
            assert engine_disposal_state[5:] == (True, True)
            assert lifecycle.cleanup_complete
            assert len(delivered) == 2
            late_completion = next(
                completion
                for completion in delivered
                if completion.operation.owner_identity == ("job-late", "attempt-8")
            )
            assert late_completion.outcome.error is late_error
            assert sum(
                completion.outcome.error is late_error for completion in delivered
            ) == 1
            assert admission.snapshot().outcome_deliveries == 2
            assert original_handle.outcome() == late_completion.outcome
        finally:
            release_original.set()
            release_owner.set()
            release_reconciliation.set()
            if not manager_task.done():
                try:
                    await asyncio.wait_for(manager_task, timeout=5)
                except BaseException:
                    pass
            snapshot = admission.snapshot()
            if snapshot.lifecycle is ManagerResourceAdmissionState.ACCEPTING:
                admission.close_admission()
            if admission.snapshot().lifecycle in {
                ManagerResourceAdmissionState.ACCEPTING,
                ManagerResourceAdmissionState.CLOSING,
            }:
                await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_failed_outcome_callback_reports_identity_after_worker_cleanup() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=4, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        delivered = []

        def failing_owner(completion: ManagerResourceCompletion) -> None:
            delivered.append(completion)
            raise RuntimeError("late outcome handoff failed")

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners={group: passive for group in ManagerGroup})
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
        )
        handle = admission.submit(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            _unit(),
            lambda: "finished",
            on_outcome=failing_owner,
            owner_identity=("job-9", "attempt-4"),
        )
        assert await handle.wait() == "finished"
        await admission.wait_for_idle()
        assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.CLOSING
        with pytest.raises(ManagerResourceAdmissionClosedError):
            admission.submit(
                ManagerResourceLane.SCHEDULER,
                _unit(),
                lambda: "must-not-run",
                on_outcome=lambda _completion: None,
            )

        task = asyncio.create_task(lifecycle.run())
        lifecycle.request_stop()
        with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
            await task

        snapshot = admission.snapshot()
        assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OUTCOMES
        assert snapshot.used == ManagerResourceVector(0, 0, 0)
        assert snapshot.unresolved_operations == ()
        assert len(snapshot.unresolved_outcome_deliveries) == 1
        unresolved = snapshot.unresolved_outcome_deliveries[0]
        assert unresolved.owner_identity == ("job-9", "attempt-4")
        assert not hasattr(unresolved, "outcome")
        assert raised.value.unresolved_operation_ids == (
            unresolved.operation_id,
        )
        assert raised.value.unresolved_owner_identities == (("job-9", "attempt-4"),)
        assert raised.value.unresolved_completions[0].operation == unresolved
        assert raised.value.unresolved_completions[0].outcome.value == "finished"
        assert len(delivered) == 1
        assert lifecycle.cleanup_complete
        assert lifecycle.executor_cleanup_started
        assert general.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert deadline.snapshot().lifecycle is ExecutorLifecycle.CLOSED

    asyncio.run(scenario())


def test_failed_consumer_owner_drain_keeps_admission_and_executors_owned() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=4, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        delivered = []

        async def drain_owner() -> None:
            assert len(delivered) == 1
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=(delivered[0],)
            )

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners={group: passive for group in ManagerGroup})
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )
        handle = admission.submit(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            _unit(),
            lambda: "commit-outcome-unknown",
            on_outcome=delivered.append,
            owner_identity=("job-10", "attempt-5"),
        )
        assert await handle.wait() == "commit-outcome-unknown"

        task = asyncio.create_task(lifecycle.run())
        try:
            lifecycle.request_stop()
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await task

            assert raised.value.unresolved_owner_identities == (("job-10", "attempt-5"),)
            assert raised.value.unresolved_completions == (delivered[0],)
            assert raised.value.unresolved_completions[0].outcome.value == "commit-outcome-unknown"
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.DRAINED
            assert admission.snapshot().unresolved_operations == ()
            assert admission.snapshot().used == ManagerResourceVector(0, 0, 0)
            assert len(delivered) == 1
            assert lifecycle.cleanup_complete
            assert lifecycle.executor_cleanup_started
            assert general.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert deadline.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        finally:
            if not task.done():
                try:
                    await task
                except BaseException:
                    pass
            # This models idempotent physical cleanup after the error assertion.
            if admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING:
                admission.close_admission()
            if admission.snapshot().lifecycle in {
                ManagerResourceAdmissionState.ACCEPTING,
                ManagerResourceAdmissionState.CLOSING,
            }:
                await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())


def test_delivery_error_keeps_prior_supervisor_exception_inspectable() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=4, max_pending=0)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(executor_slots=5),
            lane_executors=_lane_executors(general, deadline),
        )
        delivered = []
        primary = asyncio.CancelledError("caller cancellation")

        class CancelledSupervisor:
            active_task_count = 0

            async def run(self) -> None:
                raise primary

        async def drain_owner() -> None:
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=(delivered[0],)
            )

        lifecycle = SupervisorExecutorLifecycle(
            CancelledSupervisor(),  # type: ignore[arg-type]
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )
        handle = admission.submit(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            _unit(),
            lambda: "typed-result",
            on_outcome=delivered.append,
            owner_identity=("job-cancel", "attempt-6"),
        )
        assert await handle.wait() == "typed-result"

        try:
            with pytest.raises(asyncio.CancelledError) as raised:
                await lifecycle.run()

            assert raised.value is primary
            delivery_error = raised.value.outcome_delivery_error
            assert isinstance(delivery_error, ManagerResourceOutcomeDeliveryError)
            assert delivery_error.unresolved_completions == (delivered[0],)
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.DRAINED
            assert lifecycle.cleanup_complete
            assert general.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            assert deadline.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        finally:
            if admission.snapshot().lifecycle in {
                ManagerResourceAdmissionState.ACCEPTING,
                ManagerResourceAdmissionState.CLOSING,
            }:
                admission.close_admission()
                await admission.drain()
            await _shutdown_executors(general, deadline)

    asyncio.run(scenario())
