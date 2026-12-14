"""Lifecycle adapter for one injected Phase 3 Manager cycle.

This is orchestration only. A cycle is supplied by the existing domain/DB
ports and must use the canonical Manager resource owner for any DB work. The
adapter adds no persistence surface, retry value, polling interval or runtime
activation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroupContext,
    Phase3ManagerGroup,
    TransientManagerDependencyError,
)

CycleResultT = TypeVar("CycleResultT")
StopAwareWait = Callable[[asyncio.Event], Awaitable[bool]]


def create_phase3_cycle_group_runner(
    *,
    group: Phase3ManagerGroup,
    cycle: Callable[[], Awaitable[CycleResultT]],
    max_attempts_per_cycle: int,
    wait_before_retry: StopAwareWait,
    wait_after_cycle: StopAwareWait,
) -> GroupRunner:
    """Adapt bounded ``run_once`` work to an A-SUP Phase 3 group.

    Both waits are required injected policies so callers must supply timing
    from an approved configuration. Each scheduling tick calls the operation
    once successfully at most; a transient dependency fault may be retried up
    to ``max_attempts_per_cycle``. Exhausting that budget leaves the group
    degraded and advances to the next tick. Fatal errors and cancellation
    propagate to A-SUP, which owns peer shutdown and drain.
    """
    if not isinstance(group, Phase3ManagerGroup):
        raise TypeError("group must be a Phase3ManagerGroup")
    if not callable(cycle):
        raise TypeError("cycle must be callable")
    if type(max_attempts_per_cycle) is not int or max_attempts_per_cycle < 1:
        raise ValueError("max_attempts_per_cycle must be a positive explicit integer")
    if not callable(wait_before_retry) or not callable(wait_after_cycle):
        raise TypeError("stop-aware retry and cycle waits are required")

    async def run(context: ManagerGroupContext) -> None:
        if context.group is not group:
            raise ValueError(f"runner requires the {group.value} Manager group")

        degraded = False
        while not context.stop_event.is_set():
            if not context.claims_allowed:
                if await _wait(wait_after_cycle, context.stop_event):
                    return
                continue

            attempt = 0
            while context.claims_allowed and not context.stop_event.is_set():
                attempt += 1
                try:
                    await cycle()
                except TransientManagerDependencyError as error:
                    context.report_transient(error)
                    degraded = True
                    if attempt >= max_attempts_per_cycle:
                        break
                    if await _wait(wait_before_retry, context.stop_event):
                        return
                else:
                    if degraded:
                        context.report_recovered()
                        degraded = False
                    context.heartbeat()
                    break

            if context.stop_event.is_set():
                return
            if await _wait(wait_after_cycle, context.stop_event):
                return

    return run


async def _wait(wait: StopAwareWait, stop_event: asyncio.Event) -> bool:
    stopped = await wait(stop_event)
    if type(stopped) is not bool:
        raise TypeError("stop-aware wait must return bool")
    return stopped
