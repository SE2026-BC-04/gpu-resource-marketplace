"""Isolated A-RUN lifecycle adapter tests; no domain persistence is faked."""

from __future__ import annotations

import asyncio

import pytest

from gpu_marketplace.manager.phase3_cycle_runtime import (
    create_phase3_cycle_group_runner,
)
from gpu_marketplace.manager.supervisor import (
    ALL_MANAGER_GROUPS,
    GroupLifecycle,
    ManagerGroupContext,
    ManagerSupervisor,
    Phase3ManagerGroup,
    TransientManagerDependencyError,
)


def _context(group: Phase3ManagerGroup = Phase3ManagerGroup.INDEXER):
    async def wait_for_stop(context: ManagerGroupContext) -> None:
        await context.stop_event.wait()

    supervisor = ManagerSupervisor(
        runners={current: wait_for_stop for current in ALL_MANAGER_GROUPS},
        required_groups=ALL_MANAGER_GROUPS,
    )
    return supervisor, ManagerGroupContext(supervisor, group)


async def _continue(_stop_event: asyncio.Event) -> bool:
    return False


def test_phase3_cycle_runner_retries_only_typed_transient_fault_and_recovers():
    async def scenario() -> None:
        supervisor, context = _context()
        attempts = 0
        waits: list[str] = []

        async def cycle() -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TransientManagerDependencyError("temporary RPC outage")

        async def retry_wait(_stop_event: asyncio.Event) -> bool:
            waits.append("retry")
            return False

        async def cycle_wait(_stop_event: asyncio.Event) -> bool:
            waits.append("cycle")
            context.stop_event.set()
            return True

        runner = create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.INDEXER,
            cycle=cycle,
            max_attempts_per_cycle=2,
            wait_before_retry=retry_wait,
            wait_after_cycle=cycle_wait,
        )

        await runner(context)

        snapshot = supervisor.snapshot()[Phase3ManagerGroup.INDEXER]
        assert attempts == 2
        assert waits == ["retry", "cycle"]
        assert snapshot.lifecycle is GroupLifecycle.RUNNING
        assert snapshot.progress_count == 1
        assert snapshot.diagnostic_type is None

    asyncio.run(scenario())


def test_phase3_cycle_runner_exhausts_bounded_retry_and_stays_owned():
    async def scenario() -> None:
        supervisor, context = _context(Phase3ManagerGroup.RELAYER)
        attempts = 0
        waits: list[str] = []

        async def cycle() -> None:
            nonlocal attempts
            attempts += 1
            raise TransientManagerDependencyError("temporary signer outage")

        async def retry_wait(_stop_event: asyncio.Event) -> bool:
            waits.append("retry")
            return False

        async def cycle_wait(_stop_event: asyncio.Event) -> bool:
            waits.append("cycle")
            context.stop_event.set()
            return True

        runner = create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.RELAYER,
            cycle=cycle,
            max_attempts_per_cycle=2,
            wait_before_retry=retry_wait,
            wait_after_cycle=cycle_wait,
        )

        await runner(context)

        snapshot = supervisor.snapshot()[Phase3ManagerGroup.RELAYER]
        assert attempts == 2
        assert waits == ["retry", "cycle"]
        assert snapshot.lifecycle is GroupLifecycle.DEGRADED
        assert snapshot.progress_count == 0
        assert snapshot.diagnostic_type == "TransientManagerDependencyError"
        assert supervisor.failure is None

    asyncio.run(scenario())


def test_phase3_cycle_runner_propagates_fatal_faults_unchanged():
    async def scenario() -> None:
        _, context = _context(Phase3ManagerGroup.STORAGE_MAINTENANCE)
        fatal = RuntimeError("invalid maintenance composition")

        async def cycle() -> None:
            raise fatal

        runner = create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.STORAGE_MAINTENANCE,
            cycle=cycle,
            max_attempts_per_cycle=3,
            wait_before_retry=_continue,
            wait_after_cycle=_continue,
        )

        with pytest.raises(RuntimeError) as raised:
            await runner(context)
        assert raised.value is fatal

    asyncio.run(scenario())


def test_phase3_cycle_runner_refuses_wrong_group_and_invalid_budget():
    async def cycle() -> None:
        return None

    with pytest.raises(ValueError, match="positive explicit integer"):
        create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.INDEXER,
            cycle=cycle,
            max_attempts_per_cycle=True,
            wait_before_retry=_continue,
            wait_after_cycle=_continue,
        )

    runner = create_phase3_cycle_group_runner(
        group=Phase3ManagerGroup.INDEXER,
        cycle=cycle,
        max_attempts_per_cycle=1,
        wait_before_retry=_continue,
        wait_after_cycle=_continue,
    )
    _, wrong_context = _context(Phase3ManagerGroup.RELAYER)
    with pytest.raises(ValueError, match="requires the phase3_indexer Manager group"):
        asyncio.run(runner(wrong_context))


def test_phase3_cycle_runner_does_not_start_work_after_stop():
    async def scenario() -> None:
        _, context = _context()
        context.stop_event.set()
        calls = 0

        async def cycle() -> None:
            nonlocal calls
            calls += 1

        runner = create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.INDEXER,
            cycle=cycle,
            max_attempts_per_cycle=1,
            wait_before_retry=_continue,
            wait_after_cycle=_continue,
        )

        await runner(context)
        assert calls == 0

    asyncio.run(scenario())


def test_phase3_cycle_runner_propagates_cancellation_from_inflight_cycle():
    async def scenario() -> None:
        _, context = _context()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def cycle() -> None:
            entered.set()
            await release.wait()

        runner = create_phase3_cycle_group_runner(
            group=Phase3ManagerGroup.INDEXER,
            cycle=cycle,
            max_attempts_per_cycle=1,
            wait_before_retry=_continue,
            wait_after_cycle=_continue,
        )
        task = asyncio.create_task(runner(context))
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
