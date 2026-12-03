"""Isolated admission tests for shared Manager resource reservations."""

from __future__ import annotations

import asyncio
import threading

import pytest

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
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
    admission: ManagerResourceAdmission, *executors: BoundedExecutor
) -> None:
    admission.close_admission()
    await admission.drain()
    owned = tuple(dict.fromkeys((*admission.executors, *executors)))
    for executor in owned:
        if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
            await executor.shutdown()


def _admission(
    budget: ManagerResourceBudget,
    general_executor: BoundedExecutor,
    deadline_executor: BoundedExecutor,
) -> ManagerResourceAdmission:
    candidate_executor = BoundedExecutor(max_workers=1, max_pending=0)
    return ManagerResourceAdmission(
        budget,
        lane_executors={
            ManagerResourceLane.SCHEDULER: general_executor,
            ManagerResourceLane.OUTBOX: general_executor,
            ManagerResourceLane.FINALIZATION_CANDIDATE: candidate_executor,
            ManagerResourceLane.FINALIZATION_DEADLINE: deadline_executor,
        },
    )


def _submit(
    admission: ManagerResourceAdmission,
    lane: ManagerResourceLane,
    resources: ManagerResourceVector,
    operation,
    /,
    *args,
    **kwargs,
):
    owner_identity = kwargs.pop("owner_identity", None)
    if (
        lane
        in {
            ManagerResourceLane.FINALIZATION_CANDIDATE,
            ManagerResourceLane.FINALIZATION_DEADLINE,
        }
        and owner_identity is None
    ):
        owner_identity = f"test:{lane.value}:{admission.snapshot().accepted_operations + 1}"
    return admission.submit(
        lane,
        resources,
        operation,
        *args,
        on_outcome=lambda _outcome: None,
        owner_identity=owner_identity,
        **kwargs,
    )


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
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = _admission(_budget(), executor, deadline_executor)
        handles = []
        try:
            # Scheduler can use its reservation and the one unreserved slot,
            # but cannot consume the other groups' protected shares.
            handles.extend(
                _submit(
                    admission,
                    ManagerResourceLane.SCHEDULER,
                    _vector(),
                    lambda: "scheduler",
                )
                for _ in range(2)
            )
            with pytest.raises(ManagerResourceCapacityError) as scheduler_full:
                _submit(
                    admission,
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
                    _submit(
                        admission,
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
            await _close(admission, executor, deadline_executor)

    asyncio.run(scenario())


def test_scheduler_cannot_consume_outbox_reserved_shared_worker_capacity() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=2, max_pending=0)
        candidate = BoundedExecutor(max_workers=2, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(capacity=_vector(5, 5, 5)),
            lane_executors={
                ManagerResourceLane.SCHEDULER: general,
                ManagerResourceLane.OUTBOX: general,
                ManagerResourceLane.FINALIZATION_CANDIDATE: candidate,
                ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
            },
        )
        scheduler_started = threading.Event()
        outbox_started = threading.Event()
        release_scheduler = threading.Event()
        release_outbox = threading.Event()

        def scheduler_uow() -> str:
            scheduler_started.set()
            assert release_scheduler.wait(3)
            return "scheduler-finished"

        def outbox_uow() -> str:
            outbox_started.set()
            assert release_outbox.wait(3)
            return "outbox-finished"

        try:
            scheduler = _submit(
                admission,
                ManagerResourceLane.SCHEDULER,
                _vector(),
                scheduler_uow,
            )
            await _wait_for_thread_event(scheduler_started)

            # Logical executor budget still has spare units, but Scheduler
            # cannot consume Outbox's unused share on the shared pool.
            with pytest.raises(ManagerResourceCapacityError) as scheduler_rejected:
                _submit(
                    admission,
                    ManagerResourceLane.SCHEDULER,
                    _vector(),
                    lambda: "must-not-run",
                )
            assert (
                scheduler_rejected.value.reason
                is ManagerResourceRejectionReason.PROTECTED_RESERVATION
            )
            assert admission.snapshot().used == _vector()
            assert admission.snapshot().accepted_operations == 1

            outbox = _submit(
                admission,
                ManagerResourceLane.OUTBOX,
                _vector(),
                outbox_uow,
            )
            await _wait_for_thread_event(outbox_started)
            assert general.snapshot().active == 2
            assert not release_scheduler.is_set()

            release_outbox.set()
            assert await outbox.wait() == "outbox-finished"
            release_scheduler.set()
            assert await scheduler.wait() == "scheduler-finished"
            await admission.drain()
            assert admission.snapshot().used == _vector(0, 0, 0)
        finally:
            release_scheduler.set()
            release_outbox.set()
            await _close(admission, general, candidate, deadline)

    asyncio.run(scenario())


def test_candidate_share_cannot_borrow_deadline_resources() -> None:
    async def scenario() -> None:
        # Spare executor and DB capacity remains after the four explicit shares.
        # Candidate work is still capped at its own share, including registry
        # entries; the deadline lane retains its independent admission.
        budget = _budget(capacity=_vector(5, 6, 4))
        executor = BoundedExecutor(max_workers=4, max_pending=0)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = _admission(budget, executor, deadline_executor)
        handles = []
        try:
            handles.append(
                _submit(
                    admission,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    _vector(),
                    lambda: "candidate",
                )
            )
            with pytest.raises(ManagerResourceCapacityError) as candidate_full:
                _submit(
                    admission,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    _vector(),
                    lambda: "candidate-overflow",
                )
            assert (
                candidate_full.value.reason
                is ManagerResourceRejectionReason.LANE_SHARE_EXHAUSTED
            )

            handles.append(
                _submit(
                    admission,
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
            await _close(admission, executor, deadline_executor)

    asyncio.run(scenario())


def test_admission_enforces_mapped_executor_capacity_before_submit() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=2)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=4)
        admission = _admission(
            _budget(capacity=_vector(8, 8, 8)), executor, deadline_executor
        )
        started = threading.Event()
        release = threading.Event()
        handles = []

        def blocked() -> str:
            started.set()
            assert release.wait(3)
            return "done"

        try:
            for lane in (
                ManagerResourceLane.SCHEDULER,
                ManagerResourceLane.SCHEDULER,
                ManagerResourceLane.OUTBOX,
            ):
                handles.append(
                    _submit(
                        admission,
                        lane,
                        _vector(),
                        blocked,
                    )
                )
            await _wait_for_thread_event(started)
            with pytest.raises(ManagerResourceCapacityError) as full:
                _submit(
                    admission,
                    ManagerResourceLane.OUTBOX,
                    _vector(),
                    blocked,
                )
            assert (
                full.value.reason
                is ManagerResourceRejectionReason.EXECUTOR_CAPACITY_EXHAUSTED
            )

            snapshot = admission.snapshot()
            assert len(snapshot.unresolved_operations) == 3
            assert snapshot.used == _vector(3, 3, 3)
            assert snapshot.by_lane[ManagerResourceLane.SCHEDULER] == _vector(2, 2, 2)
            assert snapshot.by_lane[ManagerResourceLane.OUTBOX] == _vector()
            assert executor.snapshot().in_flight == 3

            release.set()
            assert await asyncio.gather(*(handle.wait() for handle in handles)) == [
                "done",
                "done",
                "done",
            ]
        finally:
            release.set()
            await _close(admission, executor, deadline_executor)

    asyncio.run(scenario())


def test_repeated_waiter_cancellation_holds_permit_until_worker_completion() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=3, max_pending=0)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = _admission(
            _budget(capacity=_vector(4, 4, 4)), executor, deadline_executor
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
            handle = _submit(
                admission,
                ManagerResourceLane.FINALIZATION_CANDIDATE,
                _vector(),
                blocked_uow,
            )
            await _wait_for_thread_event(started)

            for _ in range(2):
                waiter_entered = asyncio.Event()

                async def wait_with_signal() -> str:
                    waiter_entered.set()
                    return await handle.wait()

                waiter = asyncio.create_task(wait_with_signal())
                await waiter_entered.wait()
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
            await _close(admission, executor, deadline_executor)

    asyncio.run(scenario())


def test_failed_submission_does_not_leak_resource_accounting(monkeypatch) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=3, max_pending=0)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = _admission(
            _budget(capacity=_vector(4, 4, 4)), executor, deadline_executor
        )

        def fail_before_acceptance(*_args, **_kwargs):
            raise RuntimeError("simulated submit failure")

        monkeypatch.setattr(executor._thread_pool, "submit", fail_before_acceptance)
        try:
            with pytest.raises(RuntimeError, match="simulated submit failure"):
                _submit(
                    admission,
                    ManagerResourceLane.OUTBOX,
                    _vector(),
                    lambda: None,
                )
            snapshot = admission.snapshot()
            assert snapshot.used == _vector(0, 0, 0)
            assert snapshot.unresolved_operations == ()
            assert snapshot.completed_operations == 0
        finally:
            await _close(admission, executor, deadline_executor)

    asyncio.run(scenario())


def test_lifecycle_reports_stalled_operation_and_waits_before_executor_cleanup(
    monkeypatch,
) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=3, max_pending=0)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=0)
        admission = _admission(
            _budget(capacity=_vector(4, 4, 4)), executor, deadline_executor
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
            _submit(
                admission,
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
        original_wait_for_idle = admission.wait_for_idle
        idle_barrier_entered = asyncio.Event()

        async def observed_wait_for_idle() -> None:
            idle_barrier_entered.set()
            await original_wait_for_idle()

        monkeypatch.setattr(admission, "wait_for_idle", observed_wait_for_idle)
        manager_task = asyncio.create_task(lifecycle.run())
        try:
            await worker_started.wait()
            lifecycle.request_stop()
            await runner_finished.wait()

            await idle_barrier_entered.wait()
            # The provider keeps admission open until accepted outcomes have
            # reached the consumer owner; then it closes and drains lanes.
            assert admission.snapshot().lifecycle is ManagerResourceAdmissionState.ACCEPTING
            assert len(admission.snapshot().unresolved_operations) == 1
            assert executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
            assert not manager_task.done()
            assert not lifecycle.cleanup_complete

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
