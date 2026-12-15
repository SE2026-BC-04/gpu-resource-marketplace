"""PROPOSED pure settlement policy for B-SETTLE (``TV2_B_SETTLE_PREPARATION.md`` section 4).

Nothing here reads a database, a chain, a clock or an environment variable. The caller gathers the facts inside the
locked transaction and passes the database time it sampled after its last lock wait.

Fixed by accepted text:

* The Job outcome, the effective contribution category and a Dispute decide the settlement: an effective ``SUCCESS``
  pays in full, every other eligible outcome refunds in full (Phase 3 README section 2).
* An ``OPEN`` Dispute blocks settlement (README section 2).
* The filing window is the half-open interval ``[terminal_at, terminal_at + 168 hours)`` by the trusted database
  clock (database design ``TX-OPEN-DISPUTE``).
* Decision codes on chain: ``1`` pay, ``2`` refund (DEC-P3-CABI-01, ``CONTRACTS.md`` section 5.2).
* ``SYSTEM_FAULT`` and a cancelled Job have no signed result and no contribution, so they cannot be disputed.

Proposed, not decided (open question Q1 of the preparation document): a decision for a Job that can still be disputed
waits until its window has closed. That is the conservative reading of "no early transfer"; the tests that encode it
are named after Q1.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum

DISPUTE_WINDOW = timedelta(hours=168)


class SettlementInputError(ValueError):
    """The facts are inconsistent or malformed. The message names the field and never carries a value."""


class Decision(IntEnum):
    """The ``decision`` argument of ``JobEscrow.settle``."""

    PAY = 1
    REFUND = 2


class Category(StrEnum):
    """``job_reputation_contributions.effective_category``."""

    SUCCESS = "SUCCESS"
    WORKER_FAULT = "WORKER_FAULT"
    NONE = "NONE"


class JobEnd(StrEnum):
    """How the funded escrow's Job ended, or that it never had one."""

    COMPLETED = "COMPLETED"  # accepted signed SUCCESS
    FAILED_WORKER_FAULT = "FAILED_WORKER_FAULT"  # accepted signed FAILED / WORKER_FAULT
    FAILED_JOB_FAULT = "FAILED_JOB_FAULT"  # accepted signed FAILED / JOB_FAULT
    FAILED_SYSTEM_FAULT = "FAILED_SYSTEM_FAULT"  # Manager fallback, no signed result
    CANCELLED = "CANCELLED"  # a Client cancelled its own QUEUED Job
    NO_JOB_ABORT = "NO_JOB_ABORT"  # BOUND escrow, finalized proof that no Job exists


# The ends that carry an accepted signed result, hence a contribution and the right to file a Dispute.
_SIGNED_ENDS: dict[JobEnd, Category] = {
    JobEnd.COMPLETED: Category.SUCCESS,
    JobEnd.FAILED_WORKER_FAULT: Category.WORKER_FAULT,
    JobEnd.FAILED_JOB_FAULT: Category.NONE,
}


class DisputeState(StrEnum):
    NONE = "NONE"  # no Dispute row
    OPEN = "OPEN"
    UPHELD = "UPHELD"
    REJECTED = "REJECTED"


class HoldReason(StrEnum):
    DISPUTE_OPEN = "DISPUTE_OPEN"
    DISPUTE_WINDOW_OPEN = "DISPUTE_WINDOW_OPEN"  # proposed, open question Q1


def _aware(value: object, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise SettlementInputError(field)
    return value


def filing_window_open(terminal_at: datetime, now: datetime) -> bool:
    """``terminal_at <= now < terminal_at + 168 hours``. Exactly at the cutoff the window is closed."""
    start = _aware(terminal_at, "terminal_at")
    instant = _aware(now, "decided_at")
    if instant < start:
        raise SettlementInputError("decided_at")
    return instant < start + DISPUTE_WINDOW


@dataclass(frozen=True)
class SettlementFacts:
    end: JobEnd
    # ``effective_category`` of the Job's contribution; ``None`` exactly when the end has no signed result.
    effective_category: Category | None
    dispute: DisputeState
    # ``jobs.terminal_at``; ``None`` exactly for ``NO_JOB_ABORT``.
    terminal_at: datetime | None
    # Trusted database time, sampled after the last lock wait of the transaction.
    decided_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.end, JobEnd):
            raise SettlementInputError("end")
        if not isinstance(self.dispute, DisputeState):
            raise SettlementInputError("dispute")
        _aware(self.decided_at, "decided_at")
        signed = self.end in _SIGNED_ENDS
        if self.end is JobEnd.NO_JOB_ABORT:
            if self.terminal_at is not None:
                raise SettlementInputError("terminal_at")
        else:
            _aware(self.terminal_at, "terminal_at")
            if self.decided_at < self.terminal_at:
                raise SettlementInputError("decided_at")
        if signed:
            if not isinstance(self.effective_category, Category):
                raise SettlementInputError("effective_category")
            # correction_version 0 means effective = initial; only an upheld Dispute may differ.
            if self.dispute is not DisputeState.UPHELD and self.effective_category is not _SIGNED_ENDS[self.end]:
                raise SettlementInputError("effective_category")
        else:
            if self.effective_category is not None:
                raise SettlementInputError("effective_category")
            if self.dispute is not DisputeState.NONE:
                raise SettlementInputError("dispute")


@dataclass(frozen=True)
class Decided:
    decision: Decision


@dataclass(frozen=True)
class Hold:
    reason: HoldReason


Verdict = Decided | Hold


def decide_settlement(facts: SettlementFacts) -> Verdict:
    """The settlement verdict of one funded escrow. Deterministic; the same facts always give the same verdict."""
    if not isinstance(facts, SettlementFacts):
        raise SettlementInputError("facts")
    if facts.end not in _SIGNED_ENDS:
        return Decided(Decision.REFUND)
    if facts.dispute is DisputeState.OPEN:
        return Hold(HoldReason.DISPUTE_OPEN)
    if facts.dispute is DisputeState.NONE and filing_window_open(facts.terminal_at, facts.decided_at):
        return Hold(HoldReason.DISPUTE_WINDOW_OPEN)
    return Decided(Decision.PAY if facts.effective_category is Category.SUCCESS else Decision.REFUND)


def anchor_obligation_required(*, funded: bool, accepted_signed_result: bool) -> bool:
    """Interface section 2.4: a funded Job with an accepted, verified V1 receipt. A legacy or unfunded Job, a
    cancelled Job and a ``SYSTEM_FAULT`` (no signed receipt) get none."""
    if type(funded) is not bool or type(accepted_signed_result) is not bool:
        raise SettlementInputError("flags")
    return funded and accepted_signed_result
