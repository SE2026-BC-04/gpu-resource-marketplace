"""Supervisor-owned lifecycle adapter for the Manager Outbox group.

This adapter binds the existing Outbox coordinator and poller to the
Supervisor's stop signal, live claim gate, and completed-cycle heartbeat. It
does not provide persistence, HTTP transport, retry policy, or runtime
activation. Expected transport failures remain typed observations returned by
the dispatch port and are passed to settlement. Exceptions escaping claim or
settlement propagate unchanged; the adapter adds no transient classifier or
resubmission behavior.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TypeVar

from gpu_marketplace.repositories.outbox_delivery import FencedClaim
from gpu_marketplace.repositories.outbox_repair import RepairClaimed
from gpu_marketplace.manager.outbox import (
    ClaimForContext,
    ClaimOneCommitted,
    Dispatch,
    OutboxDispatchCoordinator,
    OutboxPoller,
    Settle,
    WaitForInterval,
)
from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroup,
    ManagerGroupContext,
)

ClaimT = TypeVar("ClaimT")
TransportOutcomeT = TypeVar("TransportOutcomeT")


@dataclass(frozen=True, slots=True)
class DispatchDeadlineElapsed:
    """No transport call was made because the committed claim was already late."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def guard_outbox_dispatch_deadline(
    dispatch: Dispatch[ClaimT, TransportOutcomeT],
    *,
    utc_clock: Callable[[], datetime] = _utc_now,
) -> Dispatch[ClaimT, TransportOutcomeT | DispatchDeadlineElapsed]:
    """Check the persisted hard deadline immediately before invoking transport.

    ``utc_clock`` is a deterministic test seam. Production uses the host's
    aware UTC clock and supplies no timing parameter. A claim at equality is
    late; the integration maps this sentinel to ``Exhausted`` without sending.
    """

    if not callable(dispatch):
        raise TypeError("dispatch must be callable")
    if not callable(utc_clock):
        raise TypeError("utc_clock must be callable")

    async def guarded(
        claim: ClaimT,
    ) -> TransportOutcomeT | DispatchDeadlineElapsed:
        if type(claim) not in {FencedClaim, RepairClaimed}:
            raise TypeError(
                "deadline guard requires a committed FencedClaim or RepairClaimed"
            )
        now = utc_clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise TypeError("UTC clock must return an aware datetime")
        if now >= claim.hard_deadline_at:  # type: ignore[attr-defined]
            return DispatchDeadlineElapsed()
        return await dispatch(claim)

    return guarded


def create_outbox_group_runner(
    *,
    claim_one_committed: ClaimOneCommitted[ClaimT] | None = None,
    claim_for_context: ClaimForContext[ClaimT] | None = None,
    dispatch: Dispatch[ClaimT, TransportOutcomeT] | None,
    settle: Settle[ClaimT, TransportOutcomeT] | None,
    repair_cycle: Callable | None = None,
    wait_for_interval: WaitForInterval | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> GroupRunner:
    """Create a runner for ``OUTBOX_DISPATCH_RETRY``.

    Each cycle is exactly one existing ``OutboxDispatchCoordinator.run_once``
    operation. The existing OutboxPoller owns the accepted fixed two-second
    cadence, stop-aware wait, non-overlap guard, and successful-cycle progress
    signal. The coordinator owns claim → dispatch → settlement sequencing, so
    no partial unit of work or uncommitted claim can be dispatched by this
    adapter.

    ``wait_for_interval`` and ``monotonic_clock`` only make the existing poller
    deterministic in tests; they do not configure production cadence. Claim,
    dispatch, settlement, and Supervisor lifecycle behavior remain injected.
    """
    coordinator = OutboxDispatchCoordinator(
        claim_one_committed=claim_one_committed,
        claim_for_context=claim_for_context,
        dispatch=dispatch,
        settle=settle,
    )

    async def run(context: ManagerGroupContext) -> None:
        if context.group is not ManagerGroup.OUTBOX_DISPATCH_RETRY:
            raise ValueError("Outbox group runner requires the Outbox group")

        poller_options: dict[str, object] = {}
        if wait_for_interval is not None:
            poller_options["wait_for_interval"] = wait_for_interval
        if monotonic_clock is not None:
            poller_options["monotonic_clock"] = monotonic_clock

        async def cycle():
            await coordinator.run_once(context)
            if repair_cycle is not None and context.claims_allowed and not context.stop_event.is_set():
                await repair_cycle(context)

        poller = OutboxPoller(
            cycle=cycle,
            stop_event=context.stop_event,
            claim_allowed=lambda: context.claims_allowed,
            on_cycle_completed=context.heartbeat,
            **poller_options,  # type: ignore[arg-type]
        )
        await poller.run()

    return run
