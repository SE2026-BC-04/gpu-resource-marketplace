"""D-19 missing-receipt resend claim and finish over the existing execution identity.

This provider never sends HTTP. Its claim result can be used only after a known
COMMIT; an unknown COMMIT returns an identity-only outcome for read-only
reconciliation and cannot authorize dispatch.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import UowCleanupReport, UowCleanupReportSink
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
    "SELECT j.listing_id, a.attempt_id, a.finish_due_at, a.hard_deadline_at, o.event_id "
    "FROM jobs j JOIN execution_attempts a ON a.job_id = j.id "
    "JOIN execution_outbox o ON o.attempt_id = a.attempt_id "
    "WHERE j.id = :job_id ORDER BY a.created_at DESC LIMIT 1"
)
_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing_id FOR UPDATE")
_LOCK_JOB = text("SELECT id, status, listing_id FROM jobs WHERE id = :job_id FOR UPDATE")
_LOCK_OUTBOX = text(
    "SELECT event_id, attempt_id, state, dispatch_payload, repair_owner, repair_lease_until, "
    "repair_version, repair_count, repair_next_at FROM execution_outbox "
    "WHERE event_id = :event_id FOR UPDATE"
)
_RECEIPT = text(
    "SELECT EXISTS (SELECT 1 FROM result_inbox WHERE bound_attempt_id = :attempt_id "
    "AND (state = 'ACCEPTED' OR (state = 'PENDING' AND received_at < :hard_deadline_at))) "
    "OR EXISTS (SELECT 1 FROM signed_results WHERE attempt_id = :attempt_id)"
)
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
_RECONCILE = text(
    "SELECT attempt_id, repair_owner, repair_version, repair_lease_until FROM execution_outbox "
    "WHERE event_id = :event_id"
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
        if not isinstance(owner, str) or not owner.strip() or len(owner) > _OWNER_LIMIT:
            raise ValueError("owner must be 1 to 128 characters")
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
        if not isinstance(owner, str) or not owner.strip() or len(owner) > _OWNER_LIMIT:
            raise ValueError("owner must be 1 to 128 characters")
        if next_repair_at is not None and next_repair_at.utcoffset() is None:
            raise ValueError("next_repair_at must be timezone-aware")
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

    def _claim_body(self, tx: Transaction, job_id: uuid.UUID | str) -> RepairClaimed | Abandon[RepairNoopReason]:
        located = tx.execute(_LOCATE, {"job_id": job_id}).one_or_none()
        if located is None:
            return Abandon(RepairNoopReason.NOT_FOUND)
        listing = tx.execute(_LOCK_LISTING, {"listing_id": located.listing_id}).one_or_none()
        if listing is None:
            return Abandon(RepairNoopReason.LISTING_NOT_FOUND)
        job = tx.execute(_LOCK_JOB, {"job_id": job_id}).one_or_none()
        if job is None:
            return Abandon(RepairNoopReason.NOT_FOUND)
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


def _require_report(report: UowCleanupReportSink) -> None:
    if not callable(report):
        raise TypeError("a per-operation cleanup report sink is required")
