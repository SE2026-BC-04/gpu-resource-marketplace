import asyncio
import logging
import threading

import pytest

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorClosedError,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.executor_lifecycle import (
    ExecutorWorkerFailuresError,
    SupervisorExecutorLifecycle,
)
from gpu_marketplace.manager.supervisor import (
    DrainOutcome,
    GroupLifecycle,
    ManagerDrainIncompleteError,
    ManagerGroup,
    ManagerGroupContext,
    ManagerSupervisor,
    ManagerSupervisorError,
    ManagerRuntimeMode,
    TransientManagerDependencyError,
)


class _ControlledDrainDeadline:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.expire = asyncio.Event()

    async def __call__(self, _seconds: float) -> None:
        self.started.set()
        await self.expire.wait()


def _runners(primary):
    async def passive(context: ManagerGroupContext) -> None:
        await context.stop_event.wait()

    return {
        group: primary if group is ManagerGroup.SCHEDULING_ALLOCATION else passive
        for group in ManagerGroup
    }


async def _wait_until(predicate, *, timeout: float = 3.0) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0)

    await asyncio.wait_for(poll(), timeout=timeout)


def _assert_no_pending_manager_tasks() -> None:
    current = asyncio.current_task()
    pending = [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and task.get_name().startswith("manager:")
        and not task.done()
    ]
    assert pending == []


def test_clean_shutdown_drains_runners_then_closes_executor() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        started = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            started.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        await started.wait()
        assert executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING

        lifecycle.request_stop()
        await manager_task

        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0
        assert all(
            snapshot.lifecycle is GroupLifecycle.STOPPED
            for snapshot in supervisor.snapshot().values()
        )
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert executor.snapshot().in_flight == 0
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_runner_can_submit_required_settlement_after_stop_signal() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        runner_started = asyncio.Event()
        settlement_finished = asyncio.Event()
        operation_thread: list[int] = []

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            await context.stop_event.wait()
            assert not context.claims_allowed

            def settlement() -> None:
                operation_thread.append(threading.get_ident())

            await executor.submit(settlement).wait()
            settlement_finished.set()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        await runner_started.wait()
        lifecycle.request_stop()
        await manager_task

        assert settlement_finished.is_set()
        assert len(operation_thread) == 1
        assert lifecycle.cleanup_complete
        assert executor.snapshot().accepted == 1
        assert executor.snapshot().in_flight == 0
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_stop_while_runner_awaits_worker_keeps_admission_for_settlement() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        runner_started = asyncio.Event()
        settlement_finished = asyncio.Event()
        calls: list[str] = []

        def in_flight_work() -> str:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            calls.append("work")
            return "work-done"

        def settlement(value: str) -> None:
            assert value == "work-done"
            calls.append("settlement")

        async def runner(context: ManagerGroupContext) -> None:
            handle = executor.submit(in_flight_work)
            await worker_started.wait()
            runner_started.set()
            await handle.wait()
            await context.stop_event.wait()
            assert not context.claims_allowed
            await executor.submit(settlement, "work-done").wait()
            settlement_finished.set()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            lifecycle.request_stop()
            assert executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
            assert not manager_task.done()
            release_worker.set()
            await manager_task
        finally:
            release_worker.set()

        assert calls == ["work", "settlement"]
        assert settlement_finished.is_set()
        assert executor.snapshot().accepted == 2
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_caller_cancellation_keeps_worker_owned_until_runner_finishes() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        runner_started = asyncio.Event()
        runner_finished = asyncio.Event()

        def blocked_operation() -> str:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            return "finished"

        async def runner(_context: ManagerGroupContext) -> None:
            runner_started.set()
            await executor.submit(blocked_operation).wait()
            runner_finished.set()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            await worker_started.wait()
            manager_task.cancel()
            await supervisor.stop_event.wait()
            assert not manager_task.done()
            assert not runner_finished.is_set()
            assert executor.snapshot().in_flight == 1
            assert executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
            assert not lifecycle.cleanup_complete
        finally:
            release_worker.set()

        with pytest.raises(asyncio.CancelledError):
            await manager_task
        assert runner_finished.is_set()
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert executor.snapshot().in_flight == 0
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_supervisor_observation_timeout_is_not_cleanup_completion() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        deadline = _ControlledDrainDeadline()
        runner_started = asyncio.Event()
        release_runner = asyncio.Event()

        async def runner(_context: ManagerGroupContext) -> None:
            runner_started.set()
            await release_runner.wait()

        supervisor = ManagerSupervisor(
            runners=_runners(runner),
            drain_budget_seconds=2.0,
            drain_deadline_waiter=deadline,
        )
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        await runner_started.wait()
        lifecycle.request_stop()
        await deadline.started.wait()
        deadline.expire.set()

        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        assert not manager_task.done()
        assert not supervisor.cleanup_complete
        assert not lifecycle.cleanup_complete
        assert executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING

        release_runner.set()
        with pytest.raises(ManagerDrainIncompleteError):
            await manager_task

        assert supervisor.cleanup_complete
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_runner_can_finish_while_executor_still_owns_worker() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        runner_started = asyncio.Event()
        runner_finished = asyncio.Event()

        def blocked_worker() -> str:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            return "late-success"

        async def runner(context: ManagerGroupContext) -> None:
            executor.submit(blocked_worker)
            await worker_started.wait()
            runner_started.set()
            await context.stop_event.wait()
            runner_finished.set()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            lifecycle.request_stop()
            await runner_finished.wait()
            await _wait_until(lambda: lifecycle.executor_cleanup_started)

            assert supervisor.cleanup_complete
            assert executor.snapshot().in_flight == 1
            assert executor.snapshot().lifecycle is not ExecutorLifecycle.ACCEPTING
            assert not lifecycle.cleanup_complete
            with pytest.raises(ExecutorClosedError):
                executor.submit(lambda: None)

            release_worker.set()
            await manager_task
        finally:
            release_worker.set()

        assert executor.snapshot().completed == 1
        assert executor.snapshot().in_flight == 0
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_late_worker_failure_prevents_successful_lifecycle_return(caplog) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        runner_started = asyncio.Event()
        secret_detail = "WORKER-PRIVATE-DETAIL-SENTINEL"

        def failing_worker() -> None:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            raise RuntimeError(secret_detail)

        async def runner(context: ManagerGroupContext) -> None:
            executor.submit(failing_worker)
            await worker_started.wait()
            runner_started.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            lifecycle.request_stop()
            await _wait_until(lambda: lifecycle.executor_cleanup_started)
            assert not lifecycle.cleanup_complete
            release_worker.set()
            with caplog.at_level(
                logging.ERROR, logger="gpu_marketplace.manager.bounded_executor"
            ):
                with pytest.raises(ExecutorWorkerFailuresError) as caught:
                    await manager_task
        finally:
            release_worker.set()

        assert caught.value.failed_operations == 1
        assert lifecycle.worker_failures == 1
        assert executor.snapshot().unobserved_failures == 1
        assert lifecycle.cleanup_complete
        assert "bounded_executor_operation_failed" in caplog.text
        assert secret_detail not in caplog.text
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_unobserved_failure_before_runner_drain_is_not_hidden_by_baseline(caplog) -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        failure_completed = asyncio.Event()

        def failing_worker() -> None:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            raise RuntimeError("unobserved-before-runner-drain")

        async def runner(context: ManagerGroupContext) -> None:
            executor.submit(failing_worker)
            await worker_started.wait()
            release_worker.set()
            await _wait_until(lambda: executor.snapshot().in_flight == 0)
            failure_completed.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await failure_completed.wait()
            assert executor.snapshot().failed == 1
            lifecycle.request_stop()
            with caplog.at_level(
                logging.ERROR, logger="gpu_marketplace.manager.bounded_executor"
            ):
                with pytest.raises(ExecutorWorkerFailuresError) as caught:
                    await manager_task
        finally:
            release_worker.set()

        assert caught.value.failed_operations == 1
        assert lifecycle.worker_failures == 1
        assert executor.snapshot().unobserved_failures == 1
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_runner_handled_worker_failure_is_not_reclassified_as_late_failure() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        failure_handled = asyncio.Event()

        def failing_work() -> None:
            raise RuntimeError("handled-transient-failure")

        async def runner(context: ManagerGroupContext) -> None:
            try:
                await executor.submit(failing_work).wait()
            except RuntimeError:
                context.report_transient(TransientManagerDependencyError())
                failure_handled.set()
                await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        await failure_handled.wait()
        assert supervisor.failure is None

        lifecycle.request_stop()
        await manager_task

        assert executor.snapshot().failed == 1
        assert executor.snapshot().unobserved_failures == 0
        assert lifecycle.worker_failures == 0
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_cancelled_waiter_followed_by_worker_failure_is_unobserved() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        waiter_cancelled = asyncio.Event()
        release_worker = threading.Event()

        def failing_worker() -> None:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)
            raise RuntimeError("failure-after-cancelled-waiter")

        async def runner(context: ManagerGroupContext) -> None:
            handle = executor.submit(failing_worker)
            waiter = asyncio.create_task(handle.wait())
            await worker_started.wait()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            waiter_cancelled.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await waiter_cancelled.wait()
            release_worker.set()
            await _wait_until(lambda: executor.snapshot().in_flight == 0)
            lifecycle.request_stop()
            with pytest.raises(ExecutorWorkerFailuresError) as caught:
                await manager_task
        finally:
            release_worker.set()

        assert caught.value.failed_operations == 1
        assert lifecycle.worker_failures == 1
        assert executor.snapshot().unobserved_failures == 1
        assert lifecycle.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_fatal_runner_error_is_preserved_after_executor_shutdown() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        runner_started = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            await context.stop_event.wait()
            raise ValueError("fatal-private-detail")

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        await runner_started.wait()
        lifecycle.request_stop()

        with pytest.raises(ManagerSupervisorError) as caught:
            await manager_task

        assert caught.value.cause_type == "ValueError"
        assert "fatal-private-detail" not in str(caught.value)
        assert lifecycle.cleanup_complete
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_repeated_cancellation_during_executor_cleanup_keeps_worker_owned() -> None:
    async def scenario() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        release_worker = threading.Event()
        runner_started = asyncio.Event()

        def blocked_worker() -> None:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)

        async def runner(context: ManagerGroupContext) -> None:
            executor.submit(blocked_worker)
            await worker_started.wait()
            runner_started.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            manager_task.cancel()
            await supervisor.stop_event.wait()
            await _wait_until(lambda: supervisor.cleanup_complete)
            await _wait_until(lambda: lifecycle.executor_cleanup_started)
            assert executor.snapshot().in_flight == 1
            assert not lifecycle.cleanup_complete

            manager_task.cancel()
            await asyncio.sleep(0)
            assert not manager_task.done()
            assert executor.snapshot().in_flight == 1
            release_worker.set()
        finally:
            release_worker.set()

        with pytest.raises(asyncio.CancelledError):
            await manager_task
        assert lifecycle.cleanup_complete
        assert executor.snapshot().in_flight == 0
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_primary_runner_error_survives_repeated_cleanup_cancellation() -> None:
    async def scenario() -> None:
        second_shutdown_entered = asyncio.Event()
        third_shutdown_entered = asyncio.Event()

        class SignalingBoundedExecutor(BoundedExecutor):
            def __init__(self) -> None:
                super().__init__(max_workers=1, max_pending=0)
                self.shutdown_calls = 0

            async def shutdown(self) -> None:
                self.shutdown_calls += 1
                if self.shutdown_calls == 2:
                    second_shutdown_entered.set()
                elif self.shutdown_calls == 3:
                    third_shutdown_entered.set()
                await super().shutdown()

        executor = SignalingBoundedExecutor()
        loop = asyncio.get_running_loop()
        worker_started = asyncio.Event()
        runner_started = asyncio.Event()
        release_worker = threading.Event()

        def blocked_worker() -> None:
            loop.call_soon_threadsafe(worker_started.set)
            assert release_worker.wait(timeout=5)

        async def runner(context: ManagerGroupContext) -> None:
            executor.submit(blocked_worker)
            await worker_started.wait()
            runner_started.set()
            await context.stop_event.wait()
            raise ValueError("primary-runner-error")

        supervisor = ManagerSupervisor(runners=_runners(runner))
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)
        manager_task = asyncio.create_task(lifecycle.run(), name="test:lifecycle")
        try:
            await runner_started.wait()
            lifecycle.request_stop()
            await _wait_until(lambda: lifecycle.executor_cleanup_started)
            manager_task.cancel()
            await second_shutdown_entered.wait()
            assert not manager_task.done()
            assert executor.snapshot().in_flight == 1
            manager_task.cancel()
            await third_shutdown_entered.wait()
            assert not manager_task.done()
            assert executor.snapshot().in_flight == 1
            release_worker.set()
        finally:
            release_worker.set()

        with pytest.raises(ManagerSupervisorError) as caught:
            await manager_task
        assert caught.value.cause_type == "ValueError"
        assert len(caught.value.__notes__) >= 2
        assert lifecycle.cleanup_complete
        assert executor.snapshot().in_flight == 0
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_foundation_mode_remains_compatible_and_closes_executor_cleanly() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        stop_event.set()
        supervisor = ManagerSupervisor(stop_event=stop_event)
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        lifecycle = SupervisorExecutorLifecycle(supervisor, executor)

        assert supervisor.runtime_mode is ManagerRuntimeMode.FOUNDATION
        await lifecycle.run()

        assert supervisor.cleanup_complete
        assert supervisor.drain_outcome is DrainOutcome.CLEAN
        assert lifecycle.cleanup_complete
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())
