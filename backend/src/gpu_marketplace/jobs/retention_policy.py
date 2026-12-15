"""Pure retention policy for terminal Job history (B-CLEAN, ADR-006, NFR-D02/D06/D07/D08).

Nothing here reads or writes a database. The functions decide from facts the caller supplies, so a caller that reads
those facts without the locks of ``TV2_PURGE_HOLD_PLAN.md`` section 2 gets no guarantee. The authoritative purge stays
``PostgresJobPurge``, which repeats every check under its locks; this module is the single written statement of the
rules and of the figures, and the tests tie it to the provider, the discovery query and the migration.

Two questions are kept apart (R287-03):

* ``evaluate_job``: may the purge be offered this Job now? It reports the first refusal, in the provider's order.
* ``monitoring_due`` / ``independent_holds``: which retention holds apply and what must be monitored. These look at
  each hold on its own, so a Job that is also security held still owes the OPEN Dispute marker.

All time arithmetic is done on UTC instants (R287-01): 552 hours is elapsed time, never a local-calendar 23 days. A
naive datetime is refused. Facts that are missing, mistyped or contradictory keep the evidence and are reported as
``INVALID_FACTS`` (R287-02); nothing is ever decided from them.

No Dispute adjudication is decided here and no hold is released here.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum

from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeStatus

# Approved figures. 552 hours is the 23 days of NFR-D02; the others are ADR-006 decisions 2 to 4.
JOB_RETENTION = timedelta(hours=552)
DISPUTE_FILING_WINDOW = timedelta(hours=168)  # [terminal_at, terminal_at + 168h), enforced by B-DIS, not here
EXCEPTION_WARNING_AFTER = timedelta(seconds=3600)
EXCEPTION_CRITICAL_AFTER = timedelta(seconds=86400)
ADJUDICATION_RETRY_EVERY = timedelta(seconds=900)
POST_RESOLUTION_CLEANUP_WITHIN = timedelta(seconds=3600)
MAX_RETRY_BURST = 1  # runs of one catch-up after a restart; the missed instants are skipped, not replayed

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
LIVE_STATUSES = frozenset({"QUEUED", "RUNNING"})
_DISPUTE_STATUSES = frozenset({"OPEN", "RESOLVED"})


def _utc(moment: object) -> datetime:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("a timezone aware datetime is required")
    return moment.astimezone(timezone.utc)


class RetentionDecision(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    NOT_TERMINAL = "NOT_TERMINAL"
    NOT_EXPIRED = "NOT_EXPIRED"
    SECURITY_HELD = "SECURITY_HELD"
    FENCE_UNREADABLE = "FENCE_UNREADABLE"
    SETTLEMENT_HELD = "SETTLEMENT_HELD"
    ALLOCATION_ACTIVE = "ALLOCATION_ACTIVE"
    DISPUTE_HELD = "DISPUTE_HELD"
    INVALID_FACTS = "INVALID_FACTS"  # evidence is kept; an operator looks


class RetentionHold(StrEnum):
    SECURITY = "SECURITY"
    SETTLEMENT = "SETTLEMENT"
    ALLOCATION = "ALLOCATION"
    OPEN_DISPUTE = "OPEN_DISPUTE"


@dataclass(frozen=True, slots=True)
class JobRetentionFacts:
    """Plain data. It is judged by :func:`facts_problem`; construction never raises, so bad facts stay reportable."""

    status: object
    terminal_at: object  # an aware datetime, or None for a live Job
    security_hold: object  # a bool; None means the Worker fence could not be read, which fails closed
    settlement_settled: object  # a bool: IDLE, or CLOSED + COMMITTED + FINALIZE/FALLBACK, for every attempt
    allocation_released: object  # a bool: every allocation of the Job is RELEASED
    dispute_status: object  # None, "OPEN" or "RESOLVED"


def facts_problem(facts: JobRetentionFacts) -> str | None:
    """A fixed reason code when the facts cannot be trusted, else ``None``. The reason never echoes a value."""
    if type(facts) is not JobRetentionFacts:
        return "facts_type"
    if not isinstance(facts.status, str) or (
        facts.status not in TERMINAL_STATUSES and facts.status not in LIVE_STATUSES
    ):
        return "status"
    if facts.status in TERMINAL_STATUSES:
        if not isinstance(facts.terminal_at, datetime) or facts.terminal_at.utcoffset() is None:
            return "terminal_at"
    elif facts.terminal_at is not None:
        return "terminal_at_on_live_job"
    if facts.security_hold is not None and type(facts.security_hold) is not bool:
        return "security_hold"
    if type(facts.settlement_settled) is not bool:
        return "settlement_settled"
    if type(facts.allocation_released) is not bool:
        return "allocation_released"
    if facts.dispute_status is not None and facts.dispute_status not in _DISPUTE_STATUSES:
        return "dispute_status"
    if facts.dispute_status is not None and facts.status in LIVE_STATUSES:
        return "dispute_on_live_job"  # a Dispute needs a terminal Job
    return None


def expiry_at(terminal_at: datetime) -> datetime:
    """``terminal_at`` plus 552 elapsed hours, as a UTC instant."""
    return _utc(terminal_at) + JOB_RETENTION


def independent_holds(facts: JobRetentionFacts) -> frozenset[RetentionHold]:
    """Every retention hold that applies, each on its own. Empty for facts that are not trusted (see ``facts_problem``)."""
    if facts_problem(facts) is not None:
        return frozenset()
    holds: set[RetentionHold] = set()
    if facts.security_hold is not False:  # True, or None (unreadable) fails closed
        holds.add(RetentionHold.SECURITY)
    if not facts.settlement_settled:
        holds.add(RetentionHold.SETTLEMENT)
    if not facts.allocation_released:
        holds.add(RetentionHold.ALLOCATION)
    if facts.dispute_status == "OPEN":
        holds.add(RetentionHold.OPEN_DISPUTE)
    return frozenset(holds)


def evaluate_job(facts: JobRetentionFacts, now: datetime) -> RetentionDecision:
    """Whether one Job's history may be offered to the purge at ``now`` (the database clock, timezone aware)."""
    if facts_problem(facts) is not None:
        return RetentionDecision.INVALID_FACTS
    try:
        instant = _utc(now)
    except ValueError:
        return RetentionDecision.INVALID_FACTS
    if facts.security_hold is None:
        return RetentionDecision.FENCE_UNREADABLE
    if facts.security_hold:
        return RetentionDecision.SECURITY_HELD
    if facts.status not in TERMINAL_STATUSES:
        return RetentionDecision.NOT_TERMINAL
    if not facts.settlement_settled:
        return RetentionDecision.SETTLEMENT_HELD
    if not facts.allocation_released:
        return RetentionDecision.ALLOCATION_ACTIVE
    if instant < expiry_at(facts.terminal_at):
        return RetentionDecision.NOT_EXPIRED
    if facts.dispute_status == "OPEN":
        return RetentionDecision.DISPUTE_HELD
    return RetentionDecision.ELIGIBLE


def marker_required(facts: JobRetentionFacts, now: datetime) -> bool:
    """An expired Job with an OPEN Dispute owes a retention-exception marker whatever other holds apply.

    Independent of :func:`evaluate_job`: a security or settlement hold does not hide this obligation (R287-03). Facts
    that are not trusted owe nothing here and are reported by ``evaluate_job`` instead.
    """
    if facts_problem(facts) is not None or facts.status not in TERMINAL_STATUSES:
        return False
    try:
        return facts.dispute_status == "OPEN" and _utc(now) >= expiry_at(facts.terminal_at)
    except ValueError:
        return False


def cleanup_due_by(
    terminal_at: datetime, *, resolved_at: datetime | None = None, last_hold_ceased_at: datetime | None = None
) -> datetime:
    """Latest time, with healthy services, by which expired evidence must be gone (a UTC instant).

    ADR-006 decision 4 and the held-Worker addendum: the 3600 second bound starts at the latest of the normal expiry,
    the resolution of the Dispute and the end of the last applicable hold. A Dispute that resolved before expiry keeps
    the normal expiry; the same formula gives DAT-03 (expiry plus 3600 seconds) when nothing else applies.
    """
    start = expiry_at(terminal_at)
    for later in (resolved_at, last_hold_ceased_at):
        if later is not None and _utc(later) > start:
            start = _utc(later)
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
    from ``detected_at + 3600s`` and the CRITICAL from ``detected_at + 86400s``; both are raised once. A marker that
    is not well formed raises ``ValueError`` instead of being guessed at.
    """
    if marker.status not in ("OPEN", "CLOSED") or marker.dispute_status not in _DISPUTE_STATUSES:
        raise ValueError("marker status is not recognized")
    detected = _utc(marker.detected_at)
    instant = _utc(now)
    for raised in (marker.warning_raised_at, marker.critical_raised_at):
        if raised is not None:
            _utc(raised)
    if marker.status == "CLOSED":
        return ()
    if marker.dispute_status == "RESOLVED":
        return (MarkerAction.CLOSE,)
    owed: list[MarkerAction] = []
    if marker.warning_raised_at is None and instant >= detected + EXCEPTION_WARNING_AFTER:
        owed.append(MarkerAction.RAISE_WARNING)
    if marker.critical_raised_at is None and instant >= detected + EXCEPTION_CRITICAL_AFTER:
        owed.append(MarkerAction.RAISE_CRITICAL)
    return tuple(owed)


def next_adjudication_retry(previous_due: datetime) -> datetime:
    """Successive due instants, not ``now + 900s``: a restart that finds work overdue does not push the schedule out."""
    return _utc(previous_due) + ADJUDICATION_RETRY_EVERY


@dataclass(frozen=True, slots=True)
class RetryPlan:
    runs: int  # attempts to make now: at most ``max_burst``
    next_due: datetime  # first instant of the 900 second grid after ``now``, or the unchanged due instant


def adjudication_retry_plan(next_due: datetime, now: datetime, *, max_burst: int = MAX_RETRY_BURST) -> RetryPlan:
    """Bounded catch-up (R287-05). Nothing is due before ``next_due``. After a long outage the number of missed
    instants is large, but at most ``max_burst`` attempts run and the schedule resumes on the original grid, so a
    restart never produces a burst of retries.
    """
    if type(max_burst) is not int or max_burst < 1:
        raise ValueError("max_burst must be a positive integer")
    due = _utc(next_due)
    instant = _utc(now)
    if instant < due:
        return RetryPlan(0, due)
    missed = (instant - due) // ADJUDICATION_RETRY_EVERY + 1
    return RetryPlan(min(missed, max_burst), due + missed * ADJUDICATION_RETRY_EVERY)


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
    PurgeRefusal.DISPUTE_HELD: (CleanupCategory.HELD, False),
    # TV2_PURGE_PROVIDER.md section 4: these three deserve an alert.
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


_ANOMALY = CleanupResult(CleanupCategory.ANOMALY, None, True)


def classify(outcome: PurgeOutcome) -> CleanupResult:
    """Map a port outcome to a category. An outcome this module does not know fails closed to ``ANOMALY``."""
    if type(outcome) is not PurgeOutcome or type(outcome.status) is not PurgeStatus:
        return _ANOMALY
    if outcome.status is PurgeStatus.REFUSED:
        if type(outcome.reason) is not PurgeRefusal or outcome.reason not in _REFUSAL_CATEGORY:
            return _ANOMALY
        category, alert = _REFUSAL_CATEGORY[outcome.reason]
        return CleanupResult(category, outcome.reason, alert)
    if outcome.reason is not None:
        return _ANOMALY
    category = _STATUS_CATEGORY.get(outcome.status)
    if category is None:
        return _ANOMALY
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
