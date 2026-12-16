"""PROPOSED pure settlement policy for B-SETTLE (``TV2_B_SETTLE_PREPARATION.md`` section 4).

Nothing here reads a database, a chain, a clock or an environment variable. The caller gathers the facts inside the
locked transaction and passes the database time it sampled after its last lock wait.

Fixed by accepted text:

* The Job outcome, the effective contribution category and a Dispute decide the settlement: an effective ``SUCCESS``
  pays in full, every other eligible outcome refunds in full (Phase 3 README section 2).
* An ``OPEN`` Dispute blocks settlement (README section 2).
* The filing window is the half-open interval ``[terminal_at, terminal_at + 168 hours)`` of ELAPSED time by the
  trusted database clock (database design ``TX-OPEN-DISPUTE``). Every instant is normalized to UTC before it is added or
  compared, so a daylight-saving offset change never makes the window 167 or 169 hours (R290-01).
* Decision codes on chain: ``1`` pay, ``2`` refund (DEC-P3-CABI-01, ``CONTRACTS.md`` section 5.2).
* ``SYSTEM_FAULT`` and a cancelled Job have no signed result and no contribution, so they cannot be disputed.

Decided by TV1 (DEC-P3-BSETTLE-PREPARATION-01, Q1): both PAY and REFUND of a signed, disputable outcome wait for the
exact cutoff when no Dispute exists. An ``OPEN`` Dispute always blocks. A Dispute that resolved lawfully with a final
correction may decide before the cutoff. There is no early transfer and no shortened production cutoff.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import IntEnum, StrEnum
from uuid import UUID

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
    DISPUTE_WINDOW_OPEN = "DISPUTE_WINDOW_OPEN"  # Q1, decided
    # DEC-P3-BSETTLE-HANDOFF-03: a NEW PAY stays fenced while the Worker's security hold is set. The obligation stays
    # durable and discoverable; it is never discarded, converted to REFUND or timed out. Indefinite delay is an open
    # integration/activation blocker, not a product behavior.
    WORKER_SECURITY_HOLD = "WORKER_SECURITY_HOLD"


def _utc(value: object, field: str) -> datetime:
    """The instant as an aware UTC datetime. Naive and non-datetime values are refused."""
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise SettlementInputError(field)
    return value.astimezone(timezone.utc)


def filing_cutoff(terminal_at: datetime) -> datetime:
    """``terminal_at + 168 elapsed hours``, as a UTC instant. Never wall-clock arithmetic in a local zone."""
    return _utc(terminal_at, "terminal_at") + DISPUTE_WINDOW


def filing_window_open(terminal_at: datetime, now: datetime) -> bool:
    """``terminal_at <= now < terminal_at + 168 hours``. Exactly at the cutoff the window is closed."""
    start = _utc(terminal_at, "terminal_at")
    instant = _utc(now, "decided_at")
    if instant < start:
        raise SettlementInputError("decided_at")
    return instant < start + DISPUTE_WINDOW


@dataclass(frozen=True)
class SettlementFacts:
    """Authoritative facts read inside the locked transaction. A caller-supplied category is never enough: the
    contribution row, its correction provenance and the Dispute row are read together (R290-04)."""

    end: JobEnd
    # ``initial_category`` and ``effective_category`` of the Job's contribution; ``None`` exactly when the end has no
    # signed result.
    initial_category: Category | None
    effective_category: Category | None
    dispute: DisputeState
    # ``jobs.terminal_at``; ``None`` exactly for ``NO_JOB_ABORT``.
    terminal_at: datetime | None
    # Trusted database time, sampled after the last lock wait of the transaction.
    decided_at: datetime
    # ``disputes.id`` of the Job's single Dispute; ``None`` exactly when ``dispute`` is ``NONE``.
    dispute_id: UUID | None = None
    # ``job_reputation_contributions.correction_version`` (0 or 1) and ``corrected_by_dispute_id``.
    correction_version: int = 0
    corrected_by_dispute_id: UUID | None = None
    # ``workers.security_hold`` read in a statement AFTER the shared Worker fence. Only a PAY is deferred by it.
    worker_held: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.end, JobEnd):
            raise SettlementInputError("end")
        if not isinstance(self.dispute, DisputeState):
            raise SettlementInputError("dispute")
        # Normalize once: every later comparison and the 168-hour addition work on UTC instants.
        object.__setattr__(self, "decided_at", _utc(self.decided_at, "decided_at"))
        if self.end is JobEnd.NO_JOB_ABORT:
            if self.terminal_at is not None:
                raise SettlementInputError("terminal_at")
        else:
            object.__setattr__(self, "terminal_at", _utc(self.terminal_at, "terminal_at"))
            if self.decided_at < self.terminal_at:
                raise SettlementInputError("decided_at")
        if type(self.worker_held) is not bool:
            raise SettlementInputError("worker_held")
        if type(self.correction_version) is not int or self.correction_version not in (0, 1):
            raise SettlementInputError("correction_version")
        if self.end in _SIGNED_ENDS:
            self._check_signed()
        else:
            self._check_unsigned()

    def _check_signed(self) -> None:
        if not isinstance(self.initial_category, Category) or not isinstance(self.effective_category, Category):
            raise SettlementInputError("effective_category")
        if self.initial_category is not _SIGNED_ENDS[self.end]:
            raise SettlementInputError("initial_category")
        none = self.dispute is DisputeState.NONE
        if none != (self.dispute_id is None) or not (none or isinstance(self.dispute_id, UUID)):
            raise SettlementInputError("dispute_id")
        if self.dispute is DisputeState.UPHELD:
            # TX-RESOLVE-DISPUTE: the correction is committed once with the resolution, by this Job's own Dispute.
            if self.correction_version != 1 or self.corrected_by_dispute_id != self.dispute_id:
                raise SettlementInputError("corrected_by_dispute_id")
        else:
            # No Dispute, OPEN and REJECTED all leave the contribution as the receipt made it.
            if self.correction_version != 0 or self.corrected_by_dispute_id is not None:
                raise SettlementInputError("correction_version")
            if self.effective_category is not self.initial_category:
                raise SettlementInputError("effective_category")

    def _check_unsigned(self) -> None:
        if self.initial_category is not None or self.effective_category is not None:
            raise SettlementInputError("effective_category")
        if self.dispute is not DisputeState.NONE or self.dispute_id is not None:
            raise SettlementInputError("dispute")
        if self.correction_version != 0 or self.corrected_by_dispute_id is not None:
            raise SettlementInputError("correction_version")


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
    if facts.effective_category is Category.SUCCESS:
        return Hold(HoldReason.WORKER_SECURITY_HOLD) if facts.worker_held else Decided(Decision.PAY)
    return Decided(Decision.REFUND)


def anchor_obligation_required(*, funded: bool, accepted_signed_result: bool) -> bool:
    """Interface section 2.4: a funded Job with an accepted, verified V1 receipt. A legacy or unfunded Job, a
    cancelled Job and a ``SYSTEM_FAULT`` (no signed receipt) get none."""
    if type(funded) is not bool or type(accepted_signed_result) is not bool:
        raise SettlementInputError("flags")
    return funded and accepted_signed_result
