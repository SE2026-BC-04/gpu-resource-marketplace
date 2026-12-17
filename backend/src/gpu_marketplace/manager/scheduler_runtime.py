"""Supervisor-owned adapter for the Manager scheduling/allocation group.

This module connects the lifecycle signals of ``ManagerGroupContext`` to the
existing scheduler orchestrator. It does not compose a production allocation
cycle or activate the Manager runtime.
"""

from __future__ import annotations

from collections.abc import Callable

from gpu_marketplace.manager.scheduler import (
    DEFAULT_SCAN_INTERVAL_SECONDS,
    SchedulingCycle,
    SchedulerOrchestrator,
    WaitForInterval,
)
from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroup,
    ManagerGroupContext,
    TransientManagerDependencyError,
)


def create_scheduler_group_runner(
    *,
    cycle: SchedulingCycle,
    initial_scan_immediately: bool,
    is_transient_failure: Callable[[Exception], bool],
    scan_interval_seconds: float = DEFAULT_SCAN_INTERVAL_SECONDS,
    wait_for_interval: WaitForInterval | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> GroupRunner:
    """Create a runner for the Supervisor's scheduling/allocation group.

    Startup timing and transient classification remain explicit inputs. The
    scan cadence defaults to the Scheduler's accepted interval and is validated
    by ``SchedulerOrchestrator``, which owns the normal stop-aware wait; optional
    wait/clock injection is passed through for deterministic tests. A degraded
    cycle reports the transient state but does not emit a progress heartbeat.
    Recovery is reported only after a later authoritative cycle completes.
    """

    async def run(context: ManagerGroupContext) -> None:
        if context.group is not ManagerGroup.SCHEDULING_ALLOCATION:
            raise ValueError(
                "Scheduler group runner requires the scheduling/allocation group"
            )

        scheduler_options: dict[str, object] = {}
        if wait_for_interval is not None:
            scheduler_options["wait_for_interval"] = wait_for_interval
        if monotonic_clock is not None:
            scheduler_options["monotonic_clock"] = monotonic_clock

        scheduler = SchedulerOrchestrator(
            cycle=cycle,
            stop_event=context.stop_event,
            claim_allowed=lambda: context.claims_allowed,
            initial_scan_immediately=initial_scan_immediately,
            scan_interval_seconds=scan_interval_seconds,
            is_transient_failure=is_transient_failure,
            on_cycle_completed=context.heartbeat,
            on_cycle_degraded=lambda: context.report_transient(
                TransientManagerDependencyError()
            ),
            on_cycle_recovered=context.report_recovered,
            **scheduler_options,  # type: ignore[arg-type]
        )
        await scheduler.run()

    return run
