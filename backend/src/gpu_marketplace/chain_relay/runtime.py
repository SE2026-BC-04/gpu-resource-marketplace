"""Supervisor adapter for the restart-aware A-RELAY consumer."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from gpu_marketplace.manager.phase3_cycle_runtime import (
    StopAwareWait,
    create_phase3_cycle_group_runner,
)
from gpu_marketplace.manager.supervisor import GroupRunner, Phase3ManagerGroup

RelayCycleResultT = TypeVar("RelayCycleResultT")
FinishSweepReportT = TypeVar("FinishSweepReportT")
logger = logging.getLogger(__name__)


class RelayManagerUowUnresolved(RuntimeError):
    """An accepted Manager UoW did not produce its required clean attestation."""


class RelayFinishTailUnresolved(RelayManagerUowUnresolved):
    """Accepted Manager finish work has unresolved database ownership or reporting."""


async def run_manager_verified_relay_cycle(
    *,
    relay,
    reservation_verifier,
    limit: int,
    observe: Callable,
):
    """Run one Relay selection with per-item Manager-owned Faucet reads.

    Selection/recovery and each Relay store step remain outside Manager DB
    admissions. A new MintClaim gets one reservation read before attempt
    persistence and a second, fresh read after persistence before every send.
    The verifier is awaited separately for each item; no verdict is carried to
    another action and no DB operation spans observation, signing, or RPC.
    """
    from gpu_marketplace.chain_relay import ports as p
    from gpu_marketplace.chain_relay.relay import PendingRelaySend
    from gpu_marketplace.repositories.faucet import NotVerified, VerifiedReservation

    if not callable(getattr(relay, "select_pending", None)):
        raise TypeError("Relay must expose split select_pending")
    if not callable(getattr(reservation_verifier, "verify_reservation", None)):
        raise TypeError("a Manager-owned reservation verifier is required")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be positive")

    selection = relay.select_pending(limit)
    if selection.open_attempt and not selection.items:
        return "WAIT"
    for item in selection.items:
        view = observe(item)
        verification = None
        if item.action.kind is p.ActionKind.MINT_CLAIM:
            if _relay_cycle_cancelled():
                raise asyncio.CancelledError
            verification = await _verify_reservation(
                reservation_verifier,
                item.action.obligation_id,
                item.action.action_id,
                item.action.deployment,
                NotVerified,
                VerifiedReservation,
            )
            if type(verification) is str:
                return verification
            if _relay_cycle_cancelled():
                raise asyncio.CancelledError

        result = relay.step(
            item,
            view,
            reservation_verification=verification,
            defer_mint_send=True,
        )
        if type(result) is PendingRelaySend:
            if _relay_cycle_cancelled():
                raise asyncio.CancelledError
            fresh = await _verify_reservation(
                reservation_verifier,
                item.action.obligation_id,
                item.action.action_id,
                item.action.deployment,
                NotVerified,
                VerifiedReservation,
            )
            if type(fresh) is str:
                return fresh
            if _relay_cycle_cancelled():
                raise asyncio.CancelledError
            return relay.send_persisted(result, fresh)
        if result != "WAIT" or not relay._can_advance_after_wait(item, view):
            return result
    return "WAIT"


def _relay_cycle_cancelled() -> bool:
    current = asyncio.current_task()
    return current is not None and current.cancelling() > 0


async def _verify_reservation(
    verifier, obligation_id, action_id, deployment, not_verified_type, verified_type
):
    """Map exact missing/unknown verifier outcomes to Relay's fail-closed results."""
    try:
        result = await verifier.verify_reservation(obligation_id, action_id, deployment)
    except RelayManagerUowUnresolved:
        raise
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the admission/cleanup result is indeterminate
        return "VALIDATION_UNKNOWN"
    if type(result) is verified_type:
        if (
            result.obligation_id == obligation_id
            and result.claim_id == action_id
            and result.deployment == deployment
        ):
            return result
        return "VALIDATION_REFUSED"
    if type(result) is not_verified_type:
        if result is not_verified_type.UNAVAILABLE:
            return "VALIDATION_UNKNOWN"
        return result
    return "VALIDATION_UNKNOWN"


def create_relay_finish_tail_cycle(
    *,
    resume_cycle: Callable[[], Awaitable[RelayCycleResultT]],
    finish_sweep_cycle: Callable[[], Awaitable[FinishSweepReportT]],
    on_finish_sweep_report: Callable[[FinishSweepReportT], None],
    on_finish_sweep_error: Callable[[], None],
) -> Callable[[], Awaitable[RelayCycleResultT]]:
    """Run one canonical resume, then one bounded Manager-owned Faucet finish sweep.

    ``finish_sweep_cycle`` is async orchestration. Each discovery, claim read,
    finish write, and allowed unknown-commit readback must settle its own
    Manager UoW admission before the sweep starts another one. The Relay
    result remains authoritative: an unexpected sweep or reporting error is
    recorded and cannot alter the result or stop the next Relay cycle.
    Timing, resource budgets, database identities and sweep parameters remain
    required inputs of the supplied composition.
    """
    if not callable(resume_cycle):
        raise TypeError("resume_cycle is required")
    if not callable(finish_sweep_cycle):
        raise TypeError("finish_sweep_cycle is required")
    if not callable(on_finish_sweep_report):
        raise TypeError("on_finish_sweep_report is required")
    if not callable(on_finish_sweep_error):
        raise TypeError("on_finish_sweep_error is required")

    async def cycle() -> RelayCycleResultT:
        result = await resume_cycle()
        try:
            report = await finish_sweep_cycle()
        except RelayFinishTailUnresolved:
            # A-SUP must stop and drain this runner; another tick could overlap
            # an operation whose Manager-owned DB cleanup was not established.
            raise
        except Exception:  # noqa: BLE001 - tail failure cannot change the Relay result or starve its next cycle
            try:
                on_finish_sweep_error()
            except Exception:  # noqa: BLE001 - report failure is also isolated from the canonical cycle
                logger.error("faucet_finish_tail_report_failed")
        else:
            try:
                on_finish_sweep_report(report)
            except Exception:  # noqa: BLE001 - report processing is isolated from the canonical cycle
                logger.error("faucet_finish_tail_report_failed")
        return result

    return cycle


def create_relay_group_runner(
    *,
    resume_cycle: Callable[[], Awaitable[RelayCycleResultT]],
    max_attempts_per_cycle: int,
    wait_before_retry: StopAwareWait,
    wait_after_cycle: StopAwareWait,
) -> GroupRunner:
    """Bind one restart-aware relay cycle to the A-SUP RELAYER group.

    The injected cycle performs exactly one canonical Relay resume
    progression. Faucet Option A uses the split `select_pending`, per-item
    Manager verification, `step(defer_mint_send=True)`, fresh pre-send
    verification, and `send_persisted` sequence so each Manager read can be
    separately admitted around persistence. This split preserves open-attempt
    reconciliation before new pending work; do not wrap the sequence in one
    Manager database operation or hold one across signing or RPC.

    The caller supplies every retry and wait policy. Only the existing typed
    transient dependency error is retried by the generic Phase 3 adapter.
    Consumer statuses such as `OPEN_UNKNOWN`, `OUTCOME_UNKNOWN`,
    `COMMIT_UNKNOWN` and `SEND_UNKNOWN` stay ordinary results: they do not
    trigger an immediate same-cycle retry. A later cycle reconciles durable
    lane state before selecting new work.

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
