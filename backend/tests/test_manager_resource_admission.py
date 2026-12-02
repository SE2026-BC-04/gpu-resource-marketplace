"""Isolated admission tests for shared Manager resource reservations."""

from __future__ import annotations

import asyncio
import threading

import pytest

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorCapacityError,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceAdmissionState,
    ManagerResourceBudget,
    ManagerResourceCapacityError,
    ManagerResourceLane,
    ManagerResourceRejectionReason,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerGroupContext,
    ManagerSupervisor,
)


def _vector(
    executor_slots: int = 1,
    database_connections: int = 1,
    outstanding_operations: int = 1,
) -> ManagerResourceVector:
    return ManagerResourceVector(
        executor_slots=executor_slots,
        database_connections=database_connections,
        outstanding_operations=outstanding_operations,
    )


def _budget(
    *,
    capacity: ManagerResourceVector | None = None,
    reservations: dict[ManagerResourceLane, ManagerResourceVector] | None = None,
) -> ManagerResourceBudget:
    return ManagerResourceBudget(
        capacity=capacity or _vector(5, 5, 5),
        reservations=reservations
        or {lane: _vector() for lane in ManagerResourceLane},
    )


async def _wait_for_thread_event(event: threading.Event) -> None:
    assert await asyncio.wait_for(asyncio.to_thread(event.wait, 3), timeout=3)


async def _close(
    admission: ManagerResourceAdmission, executor: BoundedExecutor
) -> None:
    admission.close_admission()
    await admission.drain()
    await executor.shutdown()


def test_resource_budget_rejects_invalid_and_incomplete_reservations() -> None:
    with pytest.raises(ValueError):
        _vector(True, 1, 1)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        _vector(1, -1, 1)

    reservations = {lane: _vector() for lane in ManagerResourceLane}
    with pytest.raises(ValueError, match="exceed capacity"):
        _budget(capacity=_vector(3, 4, 4), reservations=reservations)

    reservations.pop(ManagerResourceLane.FINALIZATION_DEADLINE)
    with pytest.raises(ValueError, match="every resource lane"):
        _budget(reservations=reservations)


def test_scheduler_saturation_preserves_outbox_and_finalization_progress() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=5, max_pending=0)
        admission = ManagerResourceAdmission(_budget())
        handles = []
        try:
            # Scheduler can use its reservation and the one unreserved slot,
            # but cannot consume the other groups' protected shares.
            handles.extend(
                admission.submit(
                    executor,
                    ManagerResourceLane.SCHEDULER,
                    _vector(),
                    lambda: "scheduler",
                )
                for _ in range(2)
            )
            with pytest.raises(ManagerResourceCapacityError) as scheduler_full:
                admission.submit(
                    executor,
                    ManagerResourceLane.SCHEDULER,
                    _vector(),
                    lambda: "must-not-run",
                )
            assert (
                scheduler_full.value.reason
                is ManagerResourceRejectionReason.PROTECTED_RESERVATION
            )

            for lane in (
                ManagerResourceLane.OUTBOX,
                ManagerResourceLane.FINALIZATION_CANDIDATE,
                ManagerResourceLane.FINALIZATION_DEADLINE,
            ):
                handles.append(
                    admission.submit(
                        executor,
                        lane,
                        _vector(),
                        lambda current_lane=lane: current_lane.value,
                    )
                )

            snapshot = admission.snapshot()
            assert snapshot.used == _vector(5, 5, 5)
            assert snapshot.by_lane[ManagerResourceLane.SCHEDULER] == _vector(2, 2, 2)
            assert snapshot.by_lane[ManagerResourceLane.OUTBOX] == _vector()
            assert snapshot.by_lane[ManagerResourceLane.FINALIZATION_CANDIDATE] == _vector()
            assert snapshot.by_lane[ManagerResourceLane.FINALIZATION_DEADLINE] == _vector()
            assert len(snapshot.unresolved_operations) == 5
            assert await asyncio.gather(*(handle.wait() for handle in handles)) == [
                "scheduler",
                "scheduler",
                "outbox",
                "finalization_candidate",
                "finalization_deadline",
            ]
        finally:
            await _close(admission, executor)

    asyncio.run(scenario())


def test_candidate_share_cannot_borrow_deadline_resources() -> None:
    async def scenario() -> None:
        # Spare executor and DB capacity remains after the four explicit shares.
        # Candidate work is still capped at its own share, including registry
        # entries; the deadline lane retains its independent admission.
        budget = _budget(capacity=_vector(6, 6, 4))
        executor = BoundedExecutor(max_workers=4, max_pending=0)
        admission = ManagerResourceAdmission(budget)
        handles = []
        try:
            handles.append(
                admission.submit(
                    executor,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    _vector(),
                    lambda: "candidate",
                )
            )
            with pytest.raises(ManagerResourceCapacityError) as candidate_full:
                admission.submit(
                    executor,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    _vector(),
                    lambda: "candidate-overflow",
                )
            assert (
                candidate_full.value.reason
                is ManagerResourceRejectionReason.LANE_SHARE_EXHAUSTED
            )

            handles.append(
                admission.submit(
                    executor,
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                    _vector(),
                    lambda: "deadline",
                )
            )
            snapshot = admission.snapshot()
            assert snapshot.used == _vector(2, 2, 2)
            assert snapshot.by_lane[ManagerResourceLane.FINALIZATION_CANDIDATE] == _vector()
            assert snapshot.by_lane[ManagerResourceLane.FINALIZATION_DEADLINE] == _vector()
            assert await asyncio.gather(*(handle.wait() for handle in handles)) == [
                "candidate",
                "deadline",
            ]
        finally:
            await _close(admission, executor)

    asyncio.run(scenario())


def test_bounded_executor_rejection_releases_shared_reservation() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(capacity=_vector(4, 4, 4))
        )
        started = threading.Event()
        release = threading.Event()
        outbox_started = threading.Event()

        def blocked() -> str:
            started.set()
            assert release.wait(3)
            return "done"

        try:
            first = admission.submit(
                executor,
                ManagerResourceLane.SCHEDULER,
                _vector(),
                blocked,
            )
            await _wait_for_thread_event(started)
            with pytest.raises(ExecutorCapacityError):
                admission.submit(
                    executor,
                    ManagerResourceLane.OUTBOX,
                    _vector(),
                    lambda: outbox_started.set(),
                )

            snapshot = admission.snapshot()
            assert len(snapshot.unresolved_operations) == 1
            assert snapshot.by_lane[ManagerResourceLane.SCHEDULER] == _vector()
            assert snapshot.by_lane[ManagerResourceLane.OUTBOX] == _vector(0, 0, 0)
            assert not outbox_started.is_set()

            release.set()
            assert await first.wait() == "done"
        finally:
            release.set()
            await _close(admission, executor)

    asyncio.run(scenario())


def test_repeated_waiter_cancellation_holds_permit_until_worker_completion() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(capacity=_vector(4, 4, 4))
        )
        started = threading.Event()
        release = threading.Event()
        cleanup_finished = threading.Event()

        def blocked_uow() -> str:
            started.set()
            assert release.wait(3)
            cleanup_finished.set()
            return "committed-and-closed"

        try:
            handle = admission.submit(
                executor,
                ManagerResourceLane.FINALIZATION_CANDIDATE,
                _vector(),
                blocked_uow,
            )
            await _wait_for_thread_event(started)

            for _ in range(2):
                waiter = asyncio.create_task(handle.wait())
                await asyncio.sleep(0)
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                snapshot = admission.snapshot()
                assert snapshot.used == _vector()
                assert len(snapshot.unresolved_operations) == 1
                assert not cleanup_finished.is_set()

            release.set()
            assert await handle.wait() == "committed-and-closed"
            await admission.drain()
            snapshot = admission.snapshot()
            assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED
            assert snapshot.used == _vector(0, 0, 0)
            assert snapshot.unresolved_operations == ()
            assert snapshot.completed_operations == 1
            assert await handle.wait() == "committed-and-closed"
            assert admission.snapshot().completed_operations == 1
        finally:
            release.set()
            await _close(admission, executor)

    asyncio.run(scenario())


def test_failed_submission_does_not_leak_resource_accounting(monkeypatch) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(capacity=_vector(4, 4, 4))
        )

        def fail_before_acceptance(*_args, **_kwargs):
            raise RuntimeError("simulated submit failure")

        monkeypatch.setattr(executor._thread_pool, "submit", fail_before_acceptance)
        try:
            with pytest.raises(RuntimeError, match="simulated submit failure"):
                admission.submit(
                    executor,
                    ManagerResourceLane.OUTBOX,
                    _vector(),
                    lambda: None,
                )
            snapshot = admission.snapshot()
            assert snapshot.used == _vector(0, 0, 0)
            assert snapshot.unresolved_operations == ()
            assert snapshot.completed_operations == 0
        finally:
            await _close(admission, executor)

    asyncio.run(scenario())


def test_lifecycle_reports_stalled_operation_and_waits_before_executor_cleanup(
    monkeypatch,
) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(capacity=_vector(4, 4, 4))
        )
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        runner_finished = asyncio.Event()
        release_worker = threading.Event()
        uow_cleanup_finished = threading.Event()
        shutdown_order: list[str] = []

        def stalled_uow() -> str:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(3)
            uow_cleanup_finished.set()
            return "done"

        async def scheduler(context: ManagerGroupContext) -> None:
            admission.submit(
                executor,
                ManagerResourceLane.SCHEDULER,
                _vector(),
                stalled_uow,
            )
            await worker_started.wait()
            await context.stop_event.wait()
            runner_finished.set()

        async def passive(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners={
                group: scheduler if group is ManagerGroup.SCHEDULING_ALLOCATION else passive
                for group in ManagerGroup
            }
        )
        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            executor,
            resource_admission=admission,
        )
        actual_shutdown = executor.shutdown

        async def checked_executor_shutdown() -> None:
            snapshot = admission.snapshot()
            assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED
            assert snapshot.unresolved_operations == ()
            assert uow_cleanup_finished.is_set()
            shutdown_order.append("executor")
            await actual_shutdown()

        monkeypatch.setattr(executor, "shutdown", checked_executor_shutdown)
        manager_task = asyncio.create_task(lifecycle.run())
        try:
            await worker_started.wait()
            lifecycle.request_stop()
            await runner_finished.wait()

            async def resource_drain_started() -> None:
                while admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING:
                    await asyncio.sleep(0)

            await asyncio.wait_for(resource_drain_started(), timeout=3)
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.CLOSING
            assert len(admission.snapshot().unresolved_operations) == 1
            assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSING
            assert not manager_task.done()
            assert not lifecycle.cleanup_complete
            with pytest.raises(ManagerResourceAdmissionClosedError):
                admission.submit(
                    executor,
                    ManagerResourceLane.OUTBOX,
                    _vector(),
                    lambda: "closed",
                )

            release_worker.set()
            await manager_task
        finally:
            release_worker.set()
            if not manager_task.done():
                await manager_task

        snapshot = admission.snapshot()
        assert shutdown_order == ["executor"]
        assert snapshot.lifecycle is ManagerResourceAdmissionState.DRAINED
        assert snapshot.used == _vector(0, 0, 0)
        assert snapshot.unresolved_operations == ()
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert lifecycle.cleanup_complete

    asyncio.run(scenario())
