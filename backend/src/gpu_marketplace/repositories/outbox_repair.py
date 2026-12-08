"""D-19 missing-receipt resend discovery, claim and finish over the existing execution identity.

This provider never sends HTTP. Its claim result can be used only after a known
COMMIT; an unknown COMMIT returns an identity-only outcome for read-only
reconciliation and cannot authorize dispatch.

Incident fence: the claim takes the Worker lock shared before any row lock and
reads the hold in a later statement, before its write; a held Worker is
``SECURITY_HOLD``. Discovery leaves held Workers out as a hint. Finishing only
releases a claim and is not fenced, and the reconciliations are reads.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import TextClause, text

from gpu_marketplace.common.uow_cleanup import UowCleanupReport, UowCleanupReportSink
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.repositories.outbox_delivery import FixedTestClock
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

_OWNER_LIMIT = 128
_PROBE_DELAY = timedelta(seconds=10)


class RepairNoopReason(StrEnum):
    NOT_FOUND = "NOT_FOUND"
    OUTBOX_NOT_ACKED = "OUTBOX_NOT_ACKED"
    JOB_NOT_RUNNING = "JOB_NOT_RUNNING"
    RECEIPT_PRESENT = "RECEIPT_PRESENT"
    NOT_YET_DUE = "NOT_YET_DUE"
    PAST_DEADLINE = "PAST_DEADLINE"
    LISTING_NOT_FOUND = "LISTING_NOT_FOUND"
    LEASE_ACTIVE = "LEASE_ACTIVE"
    BACKOFF = "BACKOFF"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    LOCK_BUSY = "LOCK_BUSY"
    STALE = "STALE"
    SECURITY_HOLD = "SECURITY_HOLD"  # the Worker is held: nothing was claimed; do not retry in a loop, alert


@dataclass(frozen=True, slots=True)
class RepairNoop:
    reason: RepairNoopReason


@dataclass(frozen=True, slots=True)
class RepairClaimed:
    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    repair_version: int
    repair_count: int
    lease_until: datetime
    claimed_at: datetime
    hard_deadline_at: datetime
    payload_json: str

    def payload(self) -> dict[str, object]:
        """Return a detached value decoded from the immutable persisted Outbox payload."""
        return json.loads(self.payload_json)


@dataclass(frozen=True, slots=True)
class RepairClaimCommitUnknown:
    """Identity-only uncertainty. This value intentionally carries no dispatch payload."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    repair_version: int
    sqlstate: str | None


@dataclass(frozen=True, slots=True)
class RepairReconciled:
    """Read-only observation; ``durable`` is never dispatch authorization."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    repair_version: int
    durable: bool
    lease_until: datetime | None


@dataclass(frozen=True, slots=True)
class RepairFinished:
    event_id: uuid.UUID
    repair_version: int
    next_repair_at: datetime | None


@dataclass(frozen=True, slots=True)
class StaleRepairNoop:
    event_id: uuid.UUID
    observed_repair_version: int


@dataclass(frozen=True, slots=True)
class RepairFinishCommitUnknown:
    event_id: uuid.UUID
    observed_repair_version: int
    sqlstate: str | None


@dataclass(frozen=True, slots=True)
class RepairFinishExpectation:
    """The detached fence one finish was meant to clear, kept by the caller for reconciliation."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    repair_version: int
    repair_count: int
    next_repair_at: datetime | None

    def __post_init__(self) -> None:
        if type(self.event_id) is not uuid.UUID or type(self.attempt_id) is not uuid.UUID:
            raise ValueError("event_id and attempt_id must be UUIDs")
        _require_owner(self.owner)
        for value in (self.repair_version, self.repair_count):
            if type(value) is not int or value < 1:
                raise ValueError("repair_version and repair_count must be positive integers")
        _require_next_instant(self.next_repair_at)

    @classmethod
    def from_claim(cls, claim: RepairClaimed, next_repair_at: datetime | None) -> RepairFinishExpectation:
        """Build it from the committed claim and the instant passed to the finish, without the payload."""
        return cls(
            claim.event_id, claim.attempt_id, claim.owner, claim.repair_version, claim.repair_count,
            next_repair_at,
        )


class RepairFinishObservation(StrEnum):
    OBSERVED_FINISHED = "OBSERVED_FINISHED"
    NOT_CONFIRMED = "NOT_CONFIRMED"
    SUPERSEDED = "SUPERSEDED"
    UNRESOLVED = "UNRESOLVED"


@dataclass(frozen=True, slots=True)
class RepairFinishReconciled:
    """One read-only observation after an unknown finish COMMIT; never permission to resend.

    ``OBSERVED_FINISHED`` is the state the finish would leave, not proof of which COMMIT left
    it. ``NOT_CONFIRMED`` means the fence is still held, which a COMMIT still in flight also
    shows. ``sqlstate`` is set only for a read the database could not complete.
    """

    expected: RepairFinishExpectation
    observation: RepairFinishObservation
    sqlstate: str | None = None


RepairClaimResult = RepairClaimed | RepairNoop | RepairClaimCommitUnknown
RepairFinishResult = RepairFinished | StaleRepairNoop | RepairFinishCommitUnknown


class RepairCleanupReportDeliveryError(RuntimeError):
    """Cleanup ownership could not be handed to its owner; any dispatch payload is withheld."""

    def __init__(
        self,
        outcome: object,
        *,
        event_id: uuid.UUID | None = None,
        attempt_id: uuid.UUID | None = None,
        repair_version: int | None = None,
    ) -> None:
        super().__init__("repair cleanup report delivery failed")
        value = getattr(outcome, "intended", getattr(outcome, "value", outcome))
        # CommitUnknown carries identity under ``intended`` and SQLSTATE alongside it.
        # Do not retain the value itself: a RepairClaimed contains the dispatch payload.
        reported_event_id = getattr(value, "event_id", None)
        reported_attempt_id = getattr(value, "attempt_id", None)
        reported_version = getattr(value, "repair_version", getattr(value, "observed_repair_version", None))
        self.event_id = reported_event_id if isinstance(reported_event_id, uuid.UUID) else event_id
        self.attempt_id = reported_attempt_id if isinstance(reported_attempt_id, uuid.UUID) else attempt_id
        self.repair_version = reported_version if type(reported_version) is int else repair_version
        self.sqlstate = getattr(outcome, "sqlstate", None)


class _ReportDelivery:
    """Observe ordinary sink faults without changing the shared UoW outcome contract."""

    def __init__(self, sink: UowCleanupReportSink) -> None:
        self._sink = sink
        self.failed = False

    def __call__(self, report: UowCleanupReport, /) -> None:
        try:
            self._sink(report)
        except Exception:  # noqa: BLE001 - report failures must not leak their contents
            self.failed = True

    def require_delivery(
        self,
        outcome: object,
        *,
        event_id: uuid.UUID | None = None,
        attempt_id: uuid.UUID | None = None,
        repair_version: int | None = None,
    ) -> None:
        if self.failed:
            raise RepairCleanupReportDeliveryError(
                outcome, event_id=event_id, attempt_id=attempt_id, repair_version=repair_version
            ) from None

_LOCATE = text(
    "SELECT j.listing_id, j.worker_id, a.attempt_id, a.finish_due_at, a.hard_deadline_at, o.event_id "
    "FROM jobs j JOIN execution_attempts a ON a.job_id = j.id "
    "JOIN execution_outbox o ON o.attempt_id = a.attempt_id "
    "WHERE j.id = :job_id ORDER BY a.created_at DESC LIMIT 1"
)
_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing_id FOR UPDATE")
_LOCK_JOB = text("SELECT id, status, listing_id, worker_id FROM jobs WHERE id = :job_id FOR UPDATE")
_LOCK_OUTBOX = text(
    "SELECT event_id, attempt_id, state, dispatch_payload, repair_owner, repair_lease_until, "
    "repair_version, repair_count, repair_next_at FROM execution_outbox "
    "WHERE event_id = :event_id FOR UPDATE"
)


def _receipt_exists(attempt_id: str, hard_deadline_at: str) -> str:
    """The receipt gate of one Attempt, shared by the claim and discovery."""
    return (
        f"EXISTS (SELECT 1 FROM result_inbox AS r WHERE r.bound_attempt_id = {attempt_id} "
        f"AND (r.state = 'ACCEPTED' OR (r.state = 'PENDING' AND r.received_at < {hard_deadline_at}))) "
        f"OR EXISTS (SELECT 1 FROM signed_results AS s WHERE s.attempt_id = {attempt_id})"
    )


_RECEIPT = text("SELECT " + _receipt_exists(":attempt_id", ":hard_deadline_at"))
_CLAIM = text(
    "UPDATE execution_outbox SET repair_owner = :owner, repair_lease_until = :lease_until, "
    "repair_version = repair_version + 1, repair_count = repair_count + 1, updated_at = :now "
    "WHERE event_id = :event_id AND state = 'ACKED' AND repair_version = :version "
    "AND repair_count = :count AND repair_owner IS NOT DISTINCT FROM :old_owner "
    "AND repair_lease_until IS NOT DISTINCT FROM :old_lease_until "
    "AND repair_next_at IS NOT DISTINCT FROM :old_next_at "
    "RETURNING repair_version, repair_count, repair_lease_until"
)
_FINISH = text(
    "UPDATE execution_outbox SET repair_owner = NULL, repair_lease_until = NULL, "
    "repair_next_at = :next_at, updated_at = :now WHERE event_id = :event_id AND state = 'ACKED' "
    "AND repair_version = :version AND repair_owner = :owner "
    "AND repair_lease_until IS NOT DISTINCT FROM :lease_until AND repair_count = :count "
    "AND repair_next_at IS NOT DISTINCT FROM :old_next_at RETURNING repair_version"
)


def _due_repairs(segment: str) -> TextClause:
    """One keyset segment of the Jobs the claim would accept at ``:now``. It takes no row lock."""
    return text(
        "SELECT j.id AS job_id FROM jobs AS j "
        "JOIN execution_attempts AS a ON a.job_id = j.id "
        "JOIN execution_outbox AS o ON o.attempt_id = a.attempt_id "
        "WHERE j.status = 'RUNNING' AND o.state = 'ACKED' "
        "AND a.finish_due_at <= :probe_cutoff AND a.hard_deadline_at > :now "
        "AND o.repair_count < :budget "
        "AND (o.repair_owner IS NULL OR o.repair_lease_until <= :now) "
        "AND (o.repair_next_at IS NULL OR o.repair_next_at <= :now) "
        # Incident fence, a hint only: held Workers are passed over so they cannot fill the pages.
        "AND EXISTS (SELECT 1 FROM public.workers AS w WHERE w.id = j.worker_id AND NOT w.security_hold) "
        f"AND NOT ({_receipt_exists('a.attempt_id', 'a.hard_deadline_at')}) "
        f"{segment}ORDER BY j.id ASC LIMIT :limit"
    )


_DUE_FIRST = _due_repairs("")
_DUE_AFTER = _due_repairs("AND j.id > :cursor ")
_DUE_WRAP = _due_repairs("AND j.id <= :cursor ")
_RECONCILE = text(
    "SELECT attempt_id, repair_owner, repair_version, repair_lease_until FROM execution_outbox "
    "WHERE event_id = :event_id"
)
_OBSERVE_FINISH = text(
    "SELECT attempt_id, repair_owner, repair_lease_until, repair_version, repair_count, repair_next_at "
    "FROM execution_outbox WHERE event_id = :event_id"
)


class PostgresOutboxRepair:
    """Native Manager D-19 provider. Runtime budgets have no production defaults."""

    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        owner: str,
        lease: timedelta,
        repair_budget: int,
        test_clock: FixedTestClock | None = None,
    ) -> None:
        _require_owner(owner)
        if not isinstance(lease, timedelta) or lease <= timedelta(0):
            raise ValueError("lease must be positive")
        if type(repair_budget) is not int or repair_budget < 1:
            raise ValueError("repair_budget must be a positive integer")
        if test_clock is not None and type(test_clock) is not FixedTestClock:
            raise ValueError("test_clock must be a FixedTestClock")
        self._unit = unit_of_work
        self._owner = owner
        self._lease = lease
        self._budget = repair_budget
        self._clock = test_clock

    def discover_due_repairs(
        self, *, cursor: uuid.UUID | None, max_jobs: int, report: UowCleanupReportSink
    ) -> RepairDiscoveryBatch:
        """Detached Job hints in ``job_id`` order after ``cursor``, wrapping once (``D-IF-05``).

        One read-only unit of work and one database instant serve both segments, with the
        eligibility and the repair budget of the claim. No row is locked, so a hint may be
        stale and never authorizes HTTP: the claim decides again under locks.
        """
        _require_report(report)
        if cursor is not None and type(cursor) is not uuid.UUID:
            raise ValueError("cursor must be a UUID or None")
        if type(max_jobs) is not int or max_jobs < 1:
            raise ValueError("max_jobs must be a positive integer")

        def scan(tx: Transaction) -> RepairDiscoveryBatch:
            now = self._now(tx)
            due = {"now": now, "probe_cutoff": now - _PROBE_DELAY, "budget": self._budget}
            if cursor is None:
                rows = tx.execute(_DUE_FIRST, {**due, "limit": max_jobs}).all()
            else:
                rows = tx.execute(_DUE_AFTER, {**due, "cursor": cursor, "limit": max_jobs}).all()
                if len(rows) < max_jobs:
                    rows += tx.execute(
                        _DUE_WRAP, {**due, "cursor": cursor, "limit": max_jobs - len(rows)}
                    ).all()
            return RepairDiscoveryBatch(tuple(row.job_id for row in rows), starting_cursor=cursor)

        delivery = _ReportDelivery(report)
        try:
            batch = self._unit.read(scan, report=delivery)
        except DependencyUnavailable as error:
            delivery.require_delivery(error)
            raise
        delivery.require_delivery(None)
        return batch

    def claim_repair_resend(
        self, job_id: uuid.UUID | str, *, report: UowCleanupReportSink
    ) -> RepairClaimResult:
        """Claim the existing ACKED event after the persisted +10s probe and before hard deadline."""
        _require_report(report)
        delivery = _ReportDelivery(report)
        try:
            result = self._unit.write(lambda tx: self._claim_body(tx, job_id), report=delivery)
        except DependencyUnavailable as error:
            delivery.require_delivery(error)
            if error.sqlstate == "55P03":
                return RepairNoop(RepairNoopReason.LOCK_BUSY)
            raise
        delivery.require_delivery(result)
        if isinstance(result, Abandoned):
            return RepairNoop(result.value)
        if isinstance(result, CommitRolledBack):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        if isinstance(result, CommitUnknown):
            intended = result.intended
            if isinstance(intended, Abandon):
                return RepairNoop(intended.value)
            return RepairClaimCommitUnknown(
                intended.event_id, intended.attempt_id, intended.owner,
                intended.repair_version, result.sqlstate
            )
        if result.value is None:
            return RepairNoop(RepairNoopReason.NOT_FOUND)
        return result.value

    def reconcile_repair_claim(
        self, uncertain: RepairClaimCommitUnknown, *, report: UowCleanupReportSink
    ) -> RepairReconciled:
        """Fresh read-only identity check after unknown COMMIT; never returns payload or send permission."""
        _require_report(report)
        delivery = _ReportDelivery(report)
        row = self._unit.read(
            lambda tx: tx.execute(_RECONCILE, {"event_id": uncertain.event_id}).one_or_none(),
            report=delivery,
        )
        delivery.require_delivery(uncertain)
        durable = bool(
            row is not None and row.attempt_id == uncertain.attempt_id
            and row.repair_owner == uncertain.owner
            and row.repair_version == uncertain.repair_version
        )
        return RepairReconciled(
            uncertain.event_id, uncertain.attempt_id, uncertain.owner, uncertain.repair_version,
            durable, None if row is None else row.repair_lease_until
        )

    def finish_repair_resend(
        self,
        event_id: uuid.UUID | str,
        observed_repair_version: int,
        owner: str,
        next_repair_at: datetime | None,
        *,
        report: UowCleanupReportSink,
    ) -> RepairFinishResult:
        """Clear the exact live owner/version fence after dispatch observation; never resets ACKED."""
        _require_report(report)
        event_uuid = uuid.UUID(str(event_id))
        if type(observed_repair_version) is not int or observed_repair_version < 1:
            raise ValueError("observed_repair_version must be positive")
        _require_owner(owner)
        _require_next_instant(next_repair_at)
        delivery = _ReportDelivery(report)

        attempt_identity: uuid.UUID | None = None

        def body(tx: Transaction) -> RepairFinished | Abandon[RepairNoopReason]:
            nonlocal attempt_identity
            located = tx.execute(text(
                "SELECT a.job_id, a.attempt_id, j.listing_id FROM execution_outbox o "
                "JOIN execution_attempts a ON a.attempt_id = o.attempt_id "
                "JOIN jobs j ON j.id = a.job_id WHERE o.event_id = :event_id"
            ), {"event_id": event_uuid}).one_or_none()
            if located is None:
                return Abandon(RepairNoopReason.NOT_FOUND)
            attempt_identity = located.attempt_id
            listing = tx.execute(_LOCK_LISTING, {"listing_id": located.listing_id}).one_or_none()
            if listing is None:
                return Abandon(RepairNoopReason.LISTING_NOT_FOUND)
            tx.execute(_LOCK_JOB, {"job_id": located.job_id}).one_or_none()
            locked = tx.execute(_LOCK_OUTBOX, {"event_id": event_uuid}).one_or_none()
            if locked is None:
                return Abandon(RepairNoopReason.NOT_FOUND)
            attempt_identity = locked.attempt_id
            now = self._now(tx)
            row = tx.execute(_FINISH, {
                "event_id": event_uuid, "version": observed_repair_version, "owner": owner,
                "next_at": next_repair_at, "now": now, "lease_until": locked.repair_lease_until,
                "count": locked.repair_count, "old_next_at": locked.repair_next_at,
            }).one_or_none()
            if row is None:
                return Abandon(RepairNoopReason.STALE)
            return RepairFinished(event_uuid, row.repair_version, next_repair_at)

        try:
            result = self._unit.write(body, report=delivery)
            delivery.require_delivery(
                result, event_id=event_uuid, attempt_id=attempt_identity,
                repair_version=observed_repair_version,
            )
        except DependencyUnavailable as error:
            delivery.require_delivery(
                error, event_id=event_uuid, attempt_id=attempt_identity,
                repair_version=observed_repair_version,
            )
            # A lock timeout means this exact finish did not reach its CAS. Keep it
            # distinct from the typed stale result, which means the CAS returned zero rows.
            raise
        if isinstance(result, Abandoned):
            return StaleRepairNoop(event_uuid, observed_repair_version)
        if isinstance(result, CommitRolledBack):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        if isinstance(result, CommitUnknown):
            return RepairFinishCommitUnknown(event_uuid, observed_repair_version, result.sqlstate)
        return result.value

    def reconcile_repair_finish(
        self, expected: RepairFinishExpectation, *, report: UowCleanupReportSink
    ) -> RepairFinishReconciled:
        """Fresh read-only observation after an unknown finish COMMIT.

        It retries nothing, writes nothing and authorizes no resend. A read the database
        cannot complete is ``UNRESOLVED``; a failed cleanup-report handoff raises instead.
        """
        _require_report(report)
        if type(expected) is not RepairFinishExpectation:
            raise TypeError("expected must be a RepairFinishExpectation")
        identity = {
            "event_id": expected.event_id, "attempt_id": expected.attempt_id,
            "repair_version": expected.repair_version,
        }
        delivery = _ReportDelivery(report)
        try:
            row = self._unit.read(
                lambda tx: tx.execute(_OBSERVE_FINISH, {"event_id": expected.event_id}).one_or_none(),
                report=delivery,
            )
        except DependencyUnavailable as error:
            delivery.require_delivery(error, **identity)
            return RepairFinishReconciled(expected, RepairFinishObservation.UNRESOLVED, error.sqlstate)
        delivery.require_delivery(None, **identity)
        return RepairFinishReconciled(expected, _observe_finish(row, expected))

    def _claim_body(self, tx: Transaction, job_id: uuid.UUID | str) -> RepairClaimed | Abandon[RepairNoopReason]:
        located = tx.execute(_LOCATE, {"job_id": job_id}).one_or_none()
        if located is None:
            return Abandon(RepairNoopReason.NOT_FOUND)
        lock_worker_shared(tx, located.worker_id)  # incident fence: before any row lock
        listing = tx.execute(_LOCK_LISTING, {"listing_id": located.listing_id}).one_or_none()
        if listing is None:
            return Abandon(RepairNoopReason.LISTING_NOT_FOUND)
        job = tx.execute(_LOCK_JOB, {"job_id": job_id}).one_or_none()
        if job is None:
            return Abandon(RepairNoopReason.NOT_FOUND)
        if job.worker_id != located.worker_id:
            return Abandon(RepairNoopReason.STALE)
        row = tx.execute(_LOCK_OUTBOX, {"event_id": located.event_id}).one_or_none()
        if row is None:
            return Abandon(RepairNoopReason.NOT_FOUND)
        if row.state != "ACKED":
            return Abandon(RepairNoopReason.OUTBOX_NOT_ACKED)
        if job.status != "RUNNING":
            return Abandon(RepairNoopReason.JOB_NOT_RUNNING)
        now = self._now(tx)
        if tx.execute(
            _RECEIPT,
            {"attempt_id": row.attempt_id, "hard_deadline_at": located.hard_deadline_at},
        ).scalar_one():
            return Abandon(RepairNoopReason.RECEIPT_PRESENT)
        if now < located.finish_due_at + _PROBE_DELAY:
            return Abandon(RepairNoopReason.NOT_YET_DUE)
        if now >= located.hard_deadline_at:
            return Abandon(RepairNoopReason.PAST_DEADLINE)
        if row.repair_owner is not None and row.repair_lease_until > now:
            return Abandon(RepairNoopReason.LEASE_ACTIVE)
        if row.repair_next_at is not None and row.repair_next_at > now:
            return Abandon(RepairNoopReason.BACKOFF)
        if row.repair_count >= self._budget:
            return Abandon(RepairNoopReason.BUDGET_EXHAUSTED)
        if worker_is_held(tx, job.worker_id):
            return Abandon(RepairNoopReason.SECURITY_HOLD)
        lease_until = now + self._lease
        claimed = tx.execute(_CLAIM, {
            "event_id": row.event_id, "owner": self._owner, "lease_until": lease_until,
            "now": now, "version": row.repair_version, "count": row.repair_count,
            "old_owner": row.repair_owner, "old_lease_until": row.repair_lease_until,
            "old_next_at": row.repair_next_at,
        }).one_or_none()
        if claimed is None:
            return Abandon(RepairNoopReason.STALE)
        return RepairClaimed(
            row.event_id, row.attempt_id, self._owner, claimed.repair_version, claimed.repair_count,
            claimed.repair_lease_until, now, located.hard_deadline_at,
            json.dumps(row.dispatch_payload, sort_keys=True, separators=(",", ":")),
        )

    def _now(self, tx: Transaction) -> datetime:
        if self._clock is None:
            return tx.execute(text("SELECT clock_timestamp()")).scalar_one()
        return self._clock.instant


def _observe_finish(row: Any, expected: RepairFinishExpectation) -> RepairFinishObservation:
    """Classify the stored fence; anything not shown to be one of the three states is unresolved."""
    if row is None or row.attempt_id != expected.attempt_id:
        return RepairFinishObservation.UNRESOLVED
    if row.repair_version > expected.repair_version:
        return RepairFinishObservation.SUPERSEDED
    if row.repair_version != expected.repair_version or row.repair_count != expected.repair_count:
        return RepairFinishObservation.UNRESOLVED
    if row.repair_owner == expected.owner and row.repair_lease_until is not None:
        return RepairFinishObservation.NOT_CONFIRMED
    if (
        row.repair_owner is None and row.repair_lease_until is None
        and row.repair_next_at == expected.next_repair_at
    ):
        return RepairFinishObservation.OBSERVED_FINISHED
    return RepairFinishObservation.UNRESOLVED


def _require_owner(owner: str) -> None:
    if not isinstance(owner, str) or not owner.strip() or len(owner) > _OWNER_LIMIT:
        raise ValueError("owner must be 1 to 128 characters")


def _require_next_instant(value: datetime | None) -> None:
    if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
        raise ValueError("next_repair_at must be timezone-aware")


def _require_report(report: UowCleanupReportSink) -> None:
    if not callable(report):
        raise TypeError("a per-operation cleanup report sink is required")
