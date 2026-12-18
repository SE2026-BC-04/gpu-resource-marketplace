"""Pure Dispute rules of B-DIS: filing eligibility, the half-open window and the single net reputation delta.

No database, no clock, no logging. The caller samples the trusted database clock AFTER it holds the Listing and Job
locks (``TX-OPEN-DISPUTE``, database design 9.5 C) and passes the instant in.

The window is the same half-open 168 hour interval the settlement policy uses (``settlement/policy.py``,
``filing_window_open``): ``terminal_at <= now < terminal_at + 168 hours``. Exactly at the cutoff it is closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

from gpu_marketplace.jobs.reputation_policy import ReputationCategory

DISPUTE_WINDOW = timedelta(hours=168)
# ADR-006: a healthy adjudication retry every 15 minutes.
ADJUDICATION_RETRY = timedelta(minutes=15)

# Job statuses that can carry an accepted signed result.
_SIGNED_STATUSES = frozenset({"COMPLETED", "FAILED"})


class FilingRefusal(StrEnum):
    """Why a filing is refused. API mapping (not decided here): JOB_NOT_FOUND is 404, the rest are 409."""

    JOB_NOT_FOUND = "JOB_NOT_FOUND"  # unknown Job, or not owned by the requester (uniform, no existence oracle)
    NOT_ELIGIBLE = "NOT_ELIGIBLE"  # not terminal, cancelled, SYSTEM_FAULT or no accepted receipt
    ALREADY_FILED = "ALREADY_FILED"
    WINDOW_CLOSED = "WINDOW_CLOSED"


@dataclass(frozen=True, slots=True)
class FilingFacts:
    """What the transaction read under the Listing and Job locks. ``receipt_id`` is ``None`` without a receipt."""

    requester_id: UUID
    client_id: UUID
    job_status: str
    terminal_at: datetime | None
    receipt_id: UUID | None
    dispute_exists: bool
    decided_at: datetime


def _aware(value: object, name: str) -> datetime:
    """The instant in UTC. A naive value is refused. Elapsed time is always computed on UTC, never on wall-clock
    fields, so a zone with daylight saving time cannot shift the 168 hour cutoff by an hour."""
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def window_open(terminal_at: datetime, now: datetime) -> bool:
    """``terminal_at <= now < terminal_at + 168 elapsed hours``, both instants normalized to UTC."""
    start = _aware(terminal_at, "terminal_at")
    instant = _aware(now, "now")
    return start <= instant < start + DISPUTE_WINDOW


def decide_filing(facts: FilingFacts) -> FilingRefusal | None:
    """``None`` means the Dispute may be inserted. The order is the order of API contract section 10.1."""
    if type(facts) is not FilingFacts:
        raise TypeError("facts must be FilingFacts")
    _aware(facts.decided_at, "decided_at")
    if facts.requester_id != facts.client_id:
        return FilingRefusal.JOB_NOT_FOUND
    if facts.job_status not in _SIGNED_STATUSES or facts.terminal_at is None or facts.receipt_id is None:
        return FilingRefusal.NOT_ELIGIBLE
    if facts.dispute_exists:
        return FilingRefusal.ALREADY_FILED
    if not window_open(facts.terminal_at, facts.decided_at):
        return FilingRefusal.WINDOW_CLOSED
    return None


def next_retry_due(previous_due: datetime | None, now: datetime) -> datetime:
    """The due instant recorded after a refused verdict, on the SAME 900 second grid ``jobs.retention_policy`` uses
    (``next_adjudication_retry`` and ``adjudication_retry_plan``, PR #287): successive instants of the previous due time, not
    ``now + 900 s``, so a late or restarted caller does not push the schedule out. The first refusal has no previous due
    instant (``NULL`` means due immediately) and starts the grid at ``now``. ``TX-RESOLVE-DISPUTE`` computes the same
    value in SQL; a native test pins the two together.
    """
    instant = _aware(now, "now")
    if previous_due is None:
        return instant + ADJUDICATION_RETRY
    due = _aware(previous_due, "previous_due")
    if instant < due:
        raise ValueError("a Dispute is only retried once it is due")
    return due + ((instant - due) // ADJUDICATION_RETRY + 1) * ADJUDICATION_RETRY


@dataclass(frozen=True, slots=True)
class CorrectionDelta:
    """The single net change of the lifetime counters. Either field may be zero or negative."""

    successful_jobs: int
    worker_fault_jobs: int

    @property
    def is_zero(self) -> bool:
        return self.successful_jobs == 0 and self.worker_fault_jobs == 0


def correction_delta(signed: ReputationCategory, expected: ReputationCategory) -> CorrectionDelta:
    """``-count(signed) + count(expected)``. ``NONE`` is not counted. Same category gives a zero delta.

    Database design 9.5 C: an UPHELD verdict whose classification does not change is still UPHELD, with a zero
    delta, and still sets the correction on the contribution.
    """
    if type(signed) is not ReputationCategory or type(expected) is not ReputationCategory:
        raise TypeError("categories must be ReputationCategory")

    def counts(category: ReputationCategory) -> tuple[int, int]:
        return (
            1 if category is ReputationCategory.SUCCESS else 0,
            1 if category is ReputationCategory.WORKER_FAULT else 0,
        )

    old, new = counts(signed), counts(expected)
    return CorrectionDelta(new[0] - old[0], new[1] - old[1])
