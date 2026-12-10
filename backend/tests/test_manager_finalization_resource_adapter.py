"""Isolated Finalization resource-consumer tests; no PostgreSQL claim."""

from __future__ import annotations

import asyncio
import threading

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.finalization_resource_adapter import (
    FinalizationResourceAdapter,
    FinalizationResourceState,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceAdmissionState,
    ManagerResourceBudget,
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceRejectionReason,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerGroupContext,
    ManagerSupervisor,
)


def _with_clean_report(operation):
    def invoke(report_sink, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        finally:
            report_sink(
                UowCleanupReport(
                    CleanupDisposition.CLEAN,
                    frozenset(
                        {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
                    ),
                )
            )
    return invoke


def _vector(value: int = 1) -> ManagerResourceVector:
    return ManagerResourceVector(value, value, value)


def _admission() -> tuple[
    ManagerResourceAdmission,
    dict[ManagerResourceLane, BoundedExecutor],
]:
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in ManagerResourceLane
    }
    budget = ManagerResourceBudget(
        capacity=_vector(len(ManagerResourceLane)),
        reservations={lane: _vector() for lane in ManagerResourceLane},
    )
    return (
        ManagerResourceAdmission(budget, lane_executors=executors),
        executors,
    )


async def _close(
    admission: ManagerResourceAdmission,
    executors: dict[ManagerResourceLane, BoundedExecutor],
) -> None:
    if admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING:
        await admission.drain()
    for executor in dict.fromkeys(executors.values()):
        if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
            await executor.shutdown()


def test_candidate_saturation_keeps_deadline_worker_progress_independent() -> None:
    async def scenario() -> None:
        admission, executors = _admission()
        owner_queue: asyncio.Queue[ManagerResourceCompletion] = asyncio.Queue(maxsize=4)
        completions: list[ManagerResourceCompletion] = []
        candidate_cleanup = threading.Event()
        candidate_release = threading.Event()
        candidate_started = threading.Event()
        candidate_completed = asyncio.Event()

        def observe(completion: ManagerResourceCompletion) -> None:
            owner_queue.put_nowait(completion)
            completions.append(completion)
            if completion.operation.owner_identity == "inbox-1":
                assert candidate_cleanup.is_set()
                candidate_completed.set()

        adapter = FinalizationResourceAdapter(
            admission=admission,
            on_completion=observe,
            candidate_observation_seconds=0.02,
            deadline_observation_seconds=1.0,
        )

        def blocked_candidate_uow() -> str:
            candidate_started.set()
            try:
                candidate_release.wait()
                return "candidate-committed"
            finally:
                candidate_cleanup.set()

        try:
            candidate_task = asyncio.create_task(
                adapter.candidate_uow("inbox-1", _with_clean_report(blocked_candidate_uow))
            )
            assert await asyncio.to_thread(candidate_started.wait, 1)
            candidate_observation = await candidate_task
            assert candidate_observation.state is FinalizationResourceState.OUTSTANDING
            assert not candidate_cleanup.is_set()

            saturated = await adapter.candidate_uow(
                "inbox-2", _with_clean_report(lambda: "must-not-run")
            )
            assert saturated.state is FinalizationResourceState.SATURATED
            assert (
                saturated.saturation_reason
                is ManagerResourceRejectionReason.LANE_SHARE_EXHAUSTED
            )
            assert saturated.blocked_resources == (
                "executor_slots",
                "database_connections",
                "outstanding_operations",
            )

            deadline_started = threading.Event()

            def deadline_uow() -> str:
                deadline_started.set()
                return "deadline-progressed"

            deadline_observation = await adapter.deadline_uow(
                ("job-1", "attempt-1"), _with_clean_report(deadline_uow)
            )
            assert deadline_observation.state is FinalizationResourceState.OBSERVED
            assert deadline_started.is_set()
            assert not candidate_release.is_set()
            snapshot = admission.snapshot()
            assert (
                snapshot.by_lane[ManagerResourceLane.FINALIZATION_CANDIDATE]
                == _vector()
            )
            assert (
                snapshot.by_lane[ManagerResourceLane.FINALIZATION_DEADLINE]
                == _vector(0)
            )

            candidate_release.set()
            await asyncio.wait_for(candidate_completed.wait(), timeout=1)
            assert candidate_cleanup.is_set()
            assert len(completions) == 2
            assert {
                completion.operation.owner_identity: completion.outcome.value
                for completion in completions
            } == {
                "inbox-1": "candidate-committed",
                ("job-1", "attempt-1"): "deadline-progressed",
            }
            assert owner_queue.qsize() == 2
            assert admission.snapshot().used == _vector(0)
        finally:
            candidate_release.set()
            await _close(admission, executors)

    asyncio.run(scenario())


@pytest.mark.parametrize("failure_kind", ["queue_full", "callback_error"])
def test_owner_failure_preserves_typed_outcome_and_closes_admission(
    failure_kind: str,
) -> None:
    class CommitOutcomeUnknown(RuntimeError):
        pass

    async def scenario() -> None:
        admission, executors = _admission()
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        worker_threads: list[int] = []
        seen: list[ManagerResourceCompletion] = []
        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=1)
        queue.put_nowait(object())
        expected = CommitOutcomeUnknown("unknown")
        called = 0

        def operation() -> None:
            nonlocal called
            called += 1
            worker_threads.append(threading.get_ident())
            raise expected

        def owner(completion: ManagerResourceCompletion) -> None:
            assert asyncio.get_running_loop() is loop
            assert threading.get_ident() == loop_thread
            seen.append(completion)
            if failure_kind == "queue_full":
                queue.put_nowait(completion)
            else:
                raise RuntimeError("owner failed")

        adapter = FinalizationResourceAdapter(
            admission=admission, on_completion=owner,
            candidate_observation_seconds=0.05, deadline_observation_seconds=1,
        )

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        async def drain_owner() -> None:
            pass

        lifecycle = SupervisorExecutorLifecycle(
            ManagerSupervisor(runners={group: passive for group in ManagerGroup}),
            resource_admission=admission, outcome_owner_drain=drain_owner,
        )
        try:
            observation = await adapter.candidate_uow("inbox-failed", _with_clean_report(operation))
            assert observation.state is FinalizationResourceState.OUTSTANDING
            await admission.wait_for_idle()
            assert worker_threads and worker_threads[0] != loop_thread
            assert called == 1
            assert len(seen) == 1
            assert seen[0].outcome.error is expected
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.CLOSING
            with pytest.raises(ManagerResourceAdmissionClosedError):
                await adapter.candidate_uow("inbox-failed", _with_clean_report(operation))
            task = asyncio.create_task(lifecycle.run())
            lifecycle.request_stop()
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await task
            assert raised.value.unresolved_completions == (seen[0],)
            assert raised.value.unresolved_completions[0].outcome.error is expected
            assert raised.value.unresolved_owner_identities == ("inbox-failed",)
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OUTCOMES
            assert called == 1
        finally:
            await _close(admission, executors)

    asyncio.run(scenario())


def test_caller_cancellation_does_not_release_candidate_before_cleanup() -> None:
    async def scenario() -> None:
        admission, executors = _admission()
        owner_queue: asyncio.Queue[ManagerResourceCompletion] = asyncio.Queue(maxsize=4)
        completions: list[ManagerResourceCompletion] = []
        worker_started = threading.Event()
        cleanup_finished = threading.Event()
        release_worker = threading.Event()
        completion_delivered = asyncio.Event()

        def observe(completion: ManagerResourceCompletion) -> None:
            owner_queue.put_nowait(completion)
            completions.append(completion)
            completion_delivered.set()

        adapter = FinalizationResourceAdapter(
            admission=admission,
            on_completion=observe,
            candidate_observation_seconds=10.0,
            deadline_observation_seconds=1.0,
        )

        def uow_with_cleanup() -> str:
            worker_started.set()
            try:
                release_worker.wait()
                return "committed"
            finally:
                cleanup_finished.set()

        try:
            waiter = asyncio.create_task(
                adapter.candidate_uow("inbox-cancel", _with_clean_report(uow_with_cleanup))
            )
            assert await asyncio.to_thread(worker_started.wait, 1)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter

            snapshot = admission.snapshot()
            assert (
                snapshot.by_lane[ManagerResourceLane.FINALIZATION_CANDIDATE]
                == _vector()
            )
            assert not cleanup_finished.is_set()
            assert completions == []

            release_worker.set()
            await asyncio.wait_for(completion_delivered.wait(), timeout=1)
            assert cleanup_finished.is_set()
            assert len(completions) == 1
            assert completions[0].outcome.value == "committed"
            assert owner_queue.qsize() == 1
            assert admission.snapshot().used == _vector(0)
        finally:
            release_worker.set()
            await _close(admission, executors)

    asyncio.run(scenario())


def test_unknown_commit_reaches_one_canonical_owner_after_uow_cleanup() -> None:
    class CommitOutcomeUnknown(RuntimeError):
        pass

    async def scenario() -> None:
        admission, executors = _admission()
        owner_queue: asyncio.Queue[ManagerResourceCompletion] = asyncio.Queue(maxsize=4)
        completions: list[ManagerResourceCompletion] = []
        cleanup_finished = threading.Event()
        owner_received = asyncio.Event()
        expected_error = CommitOutcomeUnknown("commit acknowledgment unknown")
        calls = 0

        def observe(completion: ManagerResourceCompletion) -> None:
            owner_queue.put_nowait(completion)
            completions.append(completion)
            owner_received.set()

        adapter = FinalizationResourceAdapter(
            admission=admission,
            on_completion=observe,
            candidate_observation_seconds=1.0,
            deadline_observation_seconds=1.0,
        )

        def uncertain_uow() -> None:
            nonlocal calls
            calls += 1
            try:
                raise expected_error
            finally:
                cleanup_finished.set()

        try:
            observation = await adapter.candidate_uow("inbox-unknown", _with_clean_report(uncertain_uow))
            assert observation.state is FinalizationResourceState.OBSERVED
            assert await asyncio.wait_for(owner_received.wait(), timeout=1)
            assert cleanup_finished.is_set()
            assert calls == 1
            assert len(completions) == 1
            assert completions[0].outcome.error is expected_error
            assert completions[0].operation.owner_identity == "inbox-unknown"
            assert owner_queue.qsize() == 1
            assert admission.snapshot().used == _vector(0)
        finally:
            await _close(admission, executors)

    asyncio.run(scenario())


def test_lifecycle_waits_for_late_completion_owner_before_closing_pools() -> None:
    async def scenario() -> None:
        admission, executors = _admission()
        owner_queue: asyncio.Queue[ManagerResourceCompletion] = asyncio.Queue(maxsize=4)
        completions: list[ManagerResourceCompletion] = []
        drained: list[ManagerResourceCompletion] = []
        worker_started = threading.Event()
        release_worker = threading.Event()
        owner_drain_calls = 0
        cleanup_task: asyncio.Task[None] | None = None

        def observe(completion: ManagerResourceCompletion) -> None:
            owner_queue.put_nowait(completion)
            completions.append(completion)

        adapter = FinalizationResourceAdapter(
            admission=admission,
            on_completion=observe,
            candidate_observation_seconds=0.02,
            deadline_observation_seconds=1.0,
        )

        def slow_uow() -> str:
            worker_started.set()
            release_worker.wait()
            return "late-result"

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        async def drain_owner() -> None:
            nonlocal owner_drain_calls
            owner_drain_calls += 1
            assert (
                admission.snapshot().lifecycle
                is ManagerResourceAdmissionState.ACCEPTING
            )
            while not owner_queue.empty():
                drained.append(owner_queue.get_nowait())
            completions.clear()

        supervisor = ManagerSupervisor(
            runners={group: passive for group in ManagerGroup}
        )
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )

        try:
            observation = await adapter.candidate_uow("inbox-shutdown", _with_clean_report(slow_uow))
            assert observation.state is FinalizationResourceState.OUTSTANDING
            assert await asyncio.to_thread(worker_started.wait, 1)

            cleanup_task = asyncio.create_task(lifecycle.run())
            lifecycle.request_stop()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(cleanup_task), timeout=0.02)
            assert not cleanup_task.done()
            assert not lifecycle.cleanup_complete
            assert admission.snapshot().used == _vector()
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
                for executor in executors.values()
            )

            release_worker.set()
            await asyncio.wait_for(cleanup_task, timeout=1)
            assert lifecycle.cleanup_complete
            assert owner_drain_calls >= 1
            assert len(drained) == 1
            assert drained[0].outcome.value == "late-result"
            assert (
                admission.snapshot().lifecycle
                is ManagerResourceAdmissionState.DRAINED
            )
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                for executor in executors.values()
            )
        finally:
            release_worker.set()
            if cleanup_task is not None and not cleanup_task.done():
                try:
                    await asyncio.wait_for(cleanup_task, timeout=1)
                except (Exception, asyncio.CancelledError):
                    pass
            await _close(admission, executors)

    asyncio.run(scenario())
