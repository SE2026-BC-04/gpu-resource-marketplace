"""Pure retention policy for terminal Job history (B-CLEAN, ADR-006, NFR-D02/D06/D07/D08).

Nothing here reads or writes a database. The functions decide from facts the caller supplies, so a caller that reads
those facts without the locks of ``TV2_PURGE_HOLD_PLAN.md`` section 2 gets no guarantee. The authoritative purge stays
``PostgresJobPurge``, which repeats every check under its locks; this module is the single written statement of the
rules and of the figures, and the tests tie it to the provider, the discovery query and the migration.

Ordering of the decision follows the provider: Worker security hold, terminal state, settlement fence, allocation,
expiry, then the OPEN Dispute hold (the provider reaches that one through the delete guard of ``0016``).

No Dispute adjudication is decided here and no hold is released here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeStatus

# Approved figures. 552 hours is the 23 days of NFR-D02; the others are ADR-006 decisions 2 to 4.
JOB_RETENTION = timedelta(hours=552)
DISPUTE_FILING_WINDOW = timedelta(hours=168)  # [terminal_at, terminal_at + 168h), enforced by B-DIS, not here
EXCEPTION_WARNING_AFTER = timedelta(seconds=3600)
EXCEPTION_CRITICAL_AFTER = timedelta(seconds=86400)
ADJUDICATION_RETRY_EVERY = timedelta(seconds=900)
POST_RESOLUTION_CLEANUP_WITHIN = timedelta(seconds=3600)

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})


class RetentionDecision(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    NOT_TERMINAL = "NOT_TERMINAL"
    NOT_EXPIRED = "NOT_EXPIRED"
    SECURITY_HELD = "SECURITY_HELD"
    FENCE_UNREADABLE = "FENCE_UNREADABLE"
    SETTLEMENT_HELD = "SETTLEMENT_HELD"
    ALLOCATION_ACTIVE = "ALLOCATION_ACTIVE"
    DISPUTE_HELD = "DISPUTE_HELD"


@dataclass(frozen=True, slots=True)
class JobRetentionFacts:
    status: str
    terminal_at: datetime | None
    security_hold: bool | None  # None: the Worker fence could not be read, which fails closed
    settlement_settled: bool  # IDLE, or CLOSED + COMMITTED + FINALIZE/FALLBACK, for every attempt
    allocation_released: bool  # every allocation of the Job is RELEASED
    dispute_status: str | None  # None: no Dispute; otherwise OPEN or RESOLVED

    def __post_init__(self) -> None:
        if self.dispute_status not in (None, "OPEN", "RESOLVED"):
            raise ValueError("dispute_status must be None, OPEN or RESOLVED")


def expiry_at(terminal_at: datetime) -> datetime:
    return terminal_at + JOB_RETENTION


def evaluate_job(facts: JobRetentionFacts, now: datetime) -> RetentionDecision:
    """Whether one Job's history may be offered to the purge at ``now`` (the database clock, timezone aware)."""
    if facts.security_hold is None:
        return RetentionDecision.FENCE_UNREADABLE
    if facts.security_hold:
        return RetentionDecision.SECURITY_HELD
    if facts.status not in TERMINAL_STATUSES or facts.terminal_at is None:
        return RetentionDecision.NOT_TERMINAL
    if not facts.settlement_settled:
        return RetentionDecision.SETTLEMENT_HELD
    if not facts.allocation_released:
        return RetentionDecision.ALLOCATION_ACTIVE
    if now < expiry_at(facts.terminal_at):
        return RetentionDecision.NOT_EXPIRED
    if facts.dispute_status == "OPEN":
        return RetentionDecision.DISPUTE_HELD
    return RetentionDecision.ELIGIBLE


def cleanup_due_by(
    terminal_at: datetime, *, resolved_at: datetime | None = None, last_hold_ceased_at: datetime | None = None
) -> datetime:
    """Latest time, with healthy services, by which expired evidence must be gone.

    ADR-006 decision 4 and the held-Worker addendum: the 3600 second bound starts at the latest of the normal expiry,
    the resolution of the Dispute and the end of the last applicable hold. A Dispute that resolved before expiry keeps
    the normal expiry; the same formula gives DAT-03 (expiry plus 3600 seconds) when nothing else applies.
    """
    start = expiry_at(terminal_at)
    for later in (resolved_at, last_hold_ceased_at):
        if later is not None and later > start:
            start = later
    return start + POST_RESOLUTION_CLEANUP_WITHIN


class MarkerAction(StrEnum):
    RAISE_WARNING = "RAISE_WARNING"
    RAISE_CRITICAL = "RAISE_CRITICAL"
    CLOSE = "CLOSE"


@dataclass(frozen=True, slots=True)
class MarkerFacts:
    """One ``retention_exceptions`` row and the status of its Dispute, as the schema of ``0016`` stores them."""

    status: str  # OPEN or CLOSED
    detected_at: datetime
    warning_raised_at: datetime | None
    critical_raised_at: datetime | None
    dispute_status: str  # OPEN or RESOLVED


def marker_due(marker: MarkerFacts, now: datetime) -> tuple[MarkerAction, ...]:
    """What is owed on a retention exception at ``now``. Escalation never implies an adjudication.

    A marker whose Dispute is RESOLVED is closed, not escalated. A CLOSED marker is owed nothing. The warning is due
    from ``detected_at + 3600s`` and the CRITICAL from ``detected_at + 86400s``; both are raised once.
    """
    if marker.status == "CLOSED":
        return ()
    if marker.dispute_status == "RESOLVED":
        return (MarkerAction.CLOSE,)
    owed: list[MarkerAction] = []
    if marker.warning_raised_at is None and now >= marker.detected_at + EXCEPTION_WARNING_AFTER:
        owed.append(MarkerAction.RAISE_WARNING)
    if marker.critical_raised_at is None and now >= marker.detected_at + EXCEPTION_CRITICAL_AFTER:
        owed.append(MarkerAction.RAISE_CRITICAL)
    return tuple(owed)


def next_adjudication_retry(previous_due: datetime) -> datetime:
    """Successive due instants, not ``now + 900s``: a restart that finds work overdue does not push the schedule out."""
    return previous_due + ADJUDICATION_RETRY_EVERY


class CleanupCategory(StrEnum):
    PURGED = "PURGED"
    GONE = "GONE"  # no such Job any more
    NOT_DUE = "NOT_DUE"  # not terminal or not expired
    HELD = "HELD"  # a retention hold keeps the Job
    ANOMALY = "ANOMALY"  # nothing is deleted and an operator should look
    RETRY_LATER = "RETRY_LATER"
    OPERATOR = "OPERATOR"  # database, identity or grant problem
    RECONCILE = "RECONCILE"  # the COMMIT may be durable; read, never resend


_REFUSAL_CATEGORY = {
    PurgeRefusal.NOT_TERMINAL: (CleanupCategory.NOT_DUE, False),
    PurgeRefusal.NOT_EXPIRED: (CleanupCategory.NOT_DUE, False),
    PurgeRefusal.SECURITY_HELD: (CleanupCategory.HELD, False),
    PurgeRefusal.SETTLEMENT_HELD: (CleanupCategory.HELD, False),
    # TV2_PURGE_PROVIDER.md section 4: these three deserve an alert. GUARD_REFUSED also covers an OPEN Dispute, which
    # the provider cannot tell from another guard refusal (open question 1 of TV2_B_CLEAN_RETENTION.md).
    PurgeRefusal.GUARD_REFUSED: (CleanupCategory.ANOMALY, True),
    PurgeRefusal.ALLOCATION_ACTIVE: (CleanupCategory.ANOMALY, True),
    PurgeRefusal.LOCATOR_CHANGED: (CleanupCategory.ANOMALY, True),
    PurgeRefusal.FENCE_UNREADABLE: (CleanupCategory.ANOMALY, False),
}
_STATUS_CATEGORY = {
    PurgeStatus.PURGED: CleanupCategory.PURGED,
    PurgeStatus.NOT_FOUND: CleanupCategory.GONE,
    PurgeStatus.BUSY: CleanupCategory.RETRY_LATER,
    PurgeStatus.UNAVAILABLE: CleanupCategory.OPERATOR,
    PurgeStatus.OUTCOME_UNKNOWN: CleanupCategory.RECONCILE,
}


@dataclass(frozen=True, slots=True)
class CleanupResult:
    """A closed, sanitized view of one purge outcome: enum values only, no identifier, no driver text."""

    category: CleanupCategory
    reason: PurgeRefusal | None
    alert: bool


def classify(outcome: PurgeOutcome) -> CleanupResult:
    """Map a port outcome to a category. An outcome this module does not know fails closed to ``ANOMALY``."""
    if type(outcome) is not PurgeOutcome or type(outcome.status) is not PurgeStatus:
        return CleanupResult(CleanupCategory.ANOMALY, None, True)
    if outcome.status is PurgeStatus.REFUSED:
        category, alert = _REFUSAL_CATEGORY.get(outcome.reason, (CleanupCategory.ANOMALY, True))
        return CleanupResult(category, outcome.reason, alert)
    category = _STATUS_CATEGORY.get(outcome.status)
    if category is None:
        return CleanupResult(CleanupCategory.ANOMALY, None, True)
    return CleanupResult(category, None, category is CleanupCategory.OPERATOR)


class SweepSummary:
    """Counts of one sweep by category. ``fields()`` is safe to log: fixed keys, integer values."""

    def __init__(self) -> None:
        self._counts: Counter[CleanupCategory] = Counter()
        self._alerts = 0

    def add(self, outcome: PurgeOutcome) -> CleanupResult:
        result = classify(outcome)
        self._counts[result.category] += 1
        if result.alert:
            self._alerts += 1
        return result

    def fields(self) -> dict[str, int]:
        out = {category.value.lower(): self._counts[category] for category in CleanupCategory}
        out["alerts"] = self._alerts
        return out
