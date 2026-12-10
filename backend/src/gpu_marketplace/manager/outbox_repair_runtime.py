"""Bounded Manager D-19 consumer; PostgreSQL owns all repair authority.

This owner adds no durable state or retrying transaction. The existing Outbox
poller invokes one bounded scan per cycle. Every port is the composition's
operation-bound admission wrapper, and only its known committed claim may be
sent. Detached candidate work is joined before the resource lifecycle closes.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import UUID

from gpu_marketplace.manager.outbox_http import DispatchObservation, DispatchObservationKind
from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
from gpu_marketplace.repositories.outbox_repair import (
    RepairClaimed, RepairClaimCommitUnknown, RepairNoop, RepairNoopReason,
    RepairReconciled, RepairFinished, RepairFinishCommitUnknown,
    RepairFinishExpectation, RepairFinishReconciled, RepairFinishObservation,
    StaleRepairNoop,
)

if TYPE_CHECKING:
    from gpu_marketplace.manager.outbox_executor import ManagedOutboxRepairOperations
    from gpu_marketplace.manager.supervisor import ManagerGroupContext

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ManagerOutboxRepairOwner:
    """Own one sequential bounded repair scan, including cancelled waiters.

    Budgets are explicit; no production setting is selected here. A failed
    candidate keeps its redacted identity and prevents a clean owner drain.
    Cancellation before HTTP suppresses sending but still finishes the known
    claim fence; cancellation after HTTP starts retains its exact observation
    and finish/reconciliation work. No unknown outcome causes a write retry.
    """

    def __init__(
        self, *, operations: ManagedOutboxRepairOperations,
        dispatch: Callable, max_jobs: int, max_repairs_per_cycle: int,
        max_pending: int, repair_backoff: timedelta,
        utc_clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        for name, value in (("max_jobs", max_jobs),
                            ("max_repairs_per_cycle", max_repairs_per_cycle),
                            ("max_pending", max_pending)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if max_repairs_per_cycle > max_jobs:
            raise ValueError("max_repairs_per_cycle must not exceed max_jobs")
        if not isinstance(repair_backoff, timedelta) or repair_backoff <= timedelta(0):
            raise ValueError("repair_backoff must be positive")
        if not callable(dispatch) or not callable(utc_clock):
            raise TypeError("dispatch and utc_clock must be callable")
        for port in ("discover_due_repairs", "claim_repair_resend", "reconcile_repair_claim",
                     "finish_repair_resend", "reconcile_repair_finish"):
            if not callable(getattr(operations, port, None)):
                raise TypeError(f"repair operation {port} is required")
        self._operations = operations
        self._dispatch = dispatch
        self._max_jobs = max_jobs
        self._max_repairs_per_cycle = max_repairs_per_cycle
        self._max_pending = max_pending
        self._repair_backoff = repair_backoff
        self._utc_clock = utc_clock
        self._cursor: UUID | None = None
        self._tasks: set[asyncio.Task] = set()
        self._failures: set[tuple[str, str]] = set()
        self._overflow = False
        self._running = False

    @property
    def cursor(self) -> UUID | None:
        """The last inspected hint; restart intentionally starts at None."""
        return self._cursor

    @staticmethod
    def _allowed(context: ManagerGroupContext) -> bool:
        return context.claims_allowed is True and not context.stop_event.is_set()

    def _failure(self) -> ManagerResourceOutcomeDeliveryError:
        identities = tuple(sorted(self._failures))
        if self._overflow:
            identities += (("d19", "owner_capacity"),)
        return ManagerResourceOutcomeDeliveryError(unresolved_owner_identities=identities)

    async def run_once(self, context: ManagerGroupContext) -> None:
        """Inspect at most the injected share of one validated discovery batch."""
        if self._failures or self._overflow:
            raise self._failure()
        if self._running or self._tasks:
            raise RuntimeError("D-19 repair owner already has a running cycle")
        if not self._allowed(context):
            return
        self._running = True
        abandoned = asyncio.Event()
        try:
            batch = await self._operations.discover_due_repairs(
                cursor=self._cursor, max_jobs=self._max_jobs,
            )
            if type(batch) is not RepairDiscoveryBatch:
                raise TypeError("D-19 discovery returned an invalid batch")
            batch.validate_for_request(cursor=self._cursor, max_jobs=self._max_jobs)
            for index, job_id in enumerate(batch.job_ids[:self._max_repairs_per_cycle]):
                if not self._allowed(context):
                    return
                if len(self._tasks) + len(self._failures) >= self._max_pending:
                    self._overflow = True
                    raise self._failure()
                task = asyncio.create_task(
                    self._candidate(job_id, context, abandoned),
                    name="manager:d19-repair-outcome",
                )
                self._tasks.add(task)
                def completed(done):
                    self._tasks.discard(done)
                    if not done.cancelled():
                        done.exception()
                task.add_done_callback(completed)
                self._cursor = batch.cursor_after(index + 1)
                await asyncio.shield(task)
        except asyncio.CancelledError:
            abandoned.set()
            raise
        finally:
            self._running = False

    async def _candidate(self, job_id: UUID, context, abandoned: asyncio.Event) -> None:
        identity = ("d19-job", str(job_id))
        try:
            claim = await self._operations.claim_repair_resend(job_id)
            if type(claim) is RepairNoop:
                if type(claim.reason) is not RepairNoopReason:
                    raise TypeError("unrecognized D-19 no-effect reason")
                if str(claim.reason) == "SECURITY_HOLD":
                    # #192's provider-owned reason is consumed without logging
                    # candidate identity or retrying this held Job. The bounded
                    # outer scan can continue to an unrelated Worker.
                    logger.warning("manager_outbox_repair_security_hold")
                return
            if type(claim) is RepairClaimCommitUnknown:
                identity = (str(claim.event_id), str(claim.attempt_id))
                reconciled = await self._operations.reconcile_repair_claim(claim)
                if type(reconciled) is not RepairReconciled or (
                    reconciled.event_id, reconciled.attempt_id, reconciled.owner,
                    reconciled.repair_version,
                ) != (claim.event_id, claim.attempt_id, claim.owner, claim.repair_version):
                    raise TypeError("invalid D-19 claim reconciliation")
                if type(reconciled.durable) is not bool:
                    raise TypeError("invalid D-19 durable observation")
                # Even a matching committed fence contains no send authority.
                return
            if type(claim) is not RepairClaimed:
                raise TypeError("unrecognized D-19 claim outcome")
            identity = (str(claim.event_id), str(claim.attempt_id))
            if type(claim.repair_count) is not int or claim.repair_count < 1:
                raise TypeError("invalid D-19 committed repair count")
            for instant in (claim.claimed_at, claim.hard_deadline_at, claim.lease_until):
                if not isinstance(instant, datetime) or instant.utcoffset() is None:
                    raise TypeError("D-19 claim requires aware persisted instants")
            now = self._utc_clock()
            if not isinstance(now, datetime) or now.utcoffset() is None:
                raise TypeError("UTC clock must return an aware datetime")
            if now >= claim.hard_deadline_at:
                next_at = claim.hard_deadline_at
            elif abandoned.is_set() or not self._allowed(context) or now >= claim.lease_until:
                next_at = self._next_at(claim, self._repair_backoff)
            else:
                observation = await self._dispatch(claim)
                next_at = self._transport_next_at(claim, observation)
            expected = RepairFinishExpectation.from_claim(claim, next_at)
            finished = await self._operations.finish_repair_resend(
                claim.event_id, claim.repair_version, claim.owner, next_at,
            )
            if type(finished) is RepairFinished:
                if (finished.event_id, finished.repair_version, finished.next_repair_at) != (
                    expected.event_id, expected.repair_version, expected.next_repair_at,
                ):
                    raise TypeError("D-19 finish identity does not match")
                return
            if type(finished) is StaleRepairNoop:
                if (finished.event_id, finished.observed_repair_version) != (
                    expected.event_id, expected.repair_version,
                ):
                    raise TypeError("D-19 stale finish identity does not match")
                return
            if type(finished) is not RepairFinishCommitUnknown or (
                finished.event_id, finished.observed_repair_version,
            ) != (expected.event_id, expected.repair_version):
                raise TypeError("unrecognized D-19 finish outcome")
            observed = await self._operations.reconcile_repair_finish(expected)
            if type(observed) is not RepairFinishReconciled or observed.expected != expected:
                raise TypeError("invalid D-19 finish reconciliation")
            if observed.observation not in {
                RepairFinishObservation.OBSERVED_FINISHED, RepairFinishObservation.SUPERSEDED,
            } or type(observed.observation) is not RepairFinishObservation:
                raise ManagerResourceOutcomeDeliveryError(unresolved_owner_identities=(identity,))
        except BaseException:
            if len(self._failures) < self._max_pending:
                self._failures.add(identity)
            else:
                self._overflow = True
            raise

    @staticmethod
    def _next_at(claim: RepairClaimed, delay: timedelta) -> datetime:
        return min(claim.claimed_at + delay, claim.hard_deadline_at)

    def _transport_next_at(self, claim: RepairClaimed, observation) -> datetime:
        if type(observation) is DispatchDeadlineElapsed:
            return claim.hard_deadline_at
        if type(observation) is not DispatchObservation:
            raise TypeError("D-19 transport returned an unrecognized observation")
        if observation.kind is DispatchObservationKind.ACCEPTED:
            return self._next_at(claim, self._repair_backoff)
        if observation.kind is DispatchObservationKind.AUTH_RECOVERY:
            return self._next_at(claim, timedelta(seconds=30))
        if observation.kind in {DispatchObservationKind.RETRYABLE,
                                DispatchObservationKind.UNKNOWN_ACCEPTANCE}:
            seconds = (2, 4, 8, 16, 30)[min(claim.repair_count, 5) - 1]
            return self._next_at(claim, timedelta(seconds=seconds))
        if observation.kind is DispatchObservationKind.PERMANENT:
            return claim.hard_deadline_at
        raise TypeError("D-19 transport returned an unrecognized kind")

    async def drain(self) -> None:
        """Join accepted candidates before reporting delivery or cancellation."""
        cancellation = None
        while self._tasks:
            joined = asyncio.gather(*tuple(self._tasks), return_exceptions=True)
            while not joined.done():
                try:
                    await asyncio.shield(joined)
                except asyncio.CancelledError as error:
                    if cancellation is None:
                        cancellation = error
            await joined
        failure = self._failure() if self._failures or self._overflow else None
        if cancellation is not None:
            if failure is not None:
                cancellation.outcome_delivery_error = failure
                cancellation.add_note("D-19 repair outcomes remain unresolved after owner drain.")
            raise cancellation
        if failure is not None:
            raise failure
