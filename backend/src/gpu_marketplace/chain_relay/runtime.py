"""Supervisor adapter for the restart-aware A-RELAY consumer."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TypeVar

from gpu_marketplace.manager.phase3_cycle_runtime import (
    StopAwareWait,
    create_phase3_cycle_group_runner,
)
from gpu_marketplace.manager.supervisor import GroupRunner, Phase3ManagerGroup

RelayCycleResultT = TypeVar("RelayCycleResultT")


def create_relay_group_runner(
    *,
    resume_cycle: Callable[[], Awaitable[RelayCycleResultT]],
    max_attempts_per_cycle: int,
    wait_before_retry: StopAwareWait,
    wait_after_cycle: StopAwareWait,
) -> GroupRunner:
    """Bind one restart-aware relay cycle to the A-SUP RELAYER group.

    The injected cycle must run exactly one `Relay.resume(limit, observe)`
    through the composition's `ManagerOwnedResources`. `Relay.resume`
    checks the configured lane and its open-attempt history before it queries
    for new pending work. Keep `discover` and `step` behind that consumer
    path so restart reconciliation always precedes new relay admission.

    The caller supplies every retry and wait policy. Only the existing typed
    transient dependency error is retried by the generic Phase 3 adapter.
    Consumer statuses such as `OPEN_UNKNOWN`, `OUTCOME_UNKNOWN`,
    `COMMIT_UNKNOWN` and `SEND_UNKNOWN` stay ordinary results: they do not
    trigger an immediate same-cycle retry. A later cycle invokes `resume`
    again, which reconciles durable lane state before selecting new work.

    `ManagerGroupContext.claims_allowed` gates each cycle. A-SUP owns
    cancellation, in-flight task retention, drain observation and cleanup.
    This adapter does not create a database/RPC provider or choose timing.
    """
    return create_phase3_cycle_group_runner(
        group=Phase3ManagerGroup.RELAYER,
        cycle=resume_cycle,
        max_attempts_per_cycle=max_attempts_per_cycle,
        wait_before_retry=wait_before_retry,
        wait_after_cycle=wait_after_cycle,
    )
