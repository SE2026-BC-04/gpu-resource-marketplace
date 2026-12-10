"""Neutral typed contract for finalization, deadline settlement and discovery (``B-IF-05``, ``B-IF-07``, ``B-IF-07A``).

Owned by TV2 (``DEC-P2B-GATE-A-SCOPED-01`` IF-2). It contains no statements or Session use and re-exports TV5's
canonical ``FinalizationDecision`` so consumers share the exact class without a duplicate definition.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NamedTuple

from gpu_marketplace.jobs.reputation_policy import FinalizationDecision
from gpu_marketplace.repositories.unit_of_work import Cleanup

DEFINITIVE_REJECTION_CODES = frozenset(
    {"UNKNOWN_KEY", "KEY_WORKER_MISMATCH", "CONTEXT_MISMATCH", "INVALID_SIGNATURE"}
)
HOUSEKEEPING_CODES = frozenset({"NOT_SELECTED", "ALREADY_TERMINAL"})


class PendingCursor(NamedTuple):
    """The ``(received_at, inbox_id)`` pair of ``B-IF-05``; a plain tuple compares equal."""

    received_at: datetime
    inbox_id: uuid.UUID


# --- what to reconcile ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FallbackExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    operation_id: uuid.UUID
    version: int


@dataclass(frozen=True, slots=True)
class FinalizeExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    inbox_id: uuid.UUID
    result_id: uuid.UUID
    operation_id: uuid.UUID
    version: int


@dataclass(frozen=True, slots=True)
class RejectExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    inbox_id: uuid.UUID
    result_id: uuid.UUID
    rejection_code: str
    operation_id: uuid.UUID
    version: int

    def __post_init__(self) -> None:
        if self.rejection_code not in DEFINITIVE_REJECTION_CODES:
            raise ValueError("rejection_code must be a definitive verifier code")


@dataclass(frozen=True, slots=True)
class HousekeepingExpectation:
    """One post-terminal batch: exactly these rows were to become ``REJECTED`` with this code."""

    job_id: uuid.UUID
    inbox_ids: tuple[uuid.UUID, ...]
    rejection_code: str

    def __post_init__(self) -> None:
        if self.rejection_code not in HOUSEKEEPING_CODES:
            raise ValueError("rejection_code must be a housekeeping code")
        if not self.inbox_ids:
            raise ValueError("a batch names at least one row")


# --- reconciliation answers (``B-IF-07A`` section 4) -----------------------------------


class GraphClass(StrEnum):
    INVALID = "G-INVALID"
    FINALIZED = "G-FINALIZED"
    FALLBACK = "G-FALLBACK"
    RUNNING = "G-RUNNING"


@dataclass(frozen=True, slots=True)
class Settled:
    graph: GraphClass


@dataclass(frozen=True, slots=True)
class SettledOther:
    graph: GraphClass


@dataclass(frozen=True, slots=True)
class NotSettled:
    """A classification only. It does not prove the lost COMMIT rolled back and authorizes no write."""

    graph: GraphClass


@dataclass(frozen=True, slots=True)
class SettlementUnknown:
    graph: GraphClass


Reconciliation = Settled | SettledOther | NotSettled | SettlementUnknown


# --- faults --------------------------------------------------------------------------


class CommitOutcomeUnknown(Exception):
    """The COMMIT may or may not be durable. Reconcile ``expected``; never resend blindly."""

    def __init__(self, expected: SettlementExpectation, sqlstate: str | None) -> None:
        super().__init__("settlement commit outcome is unknown")
        self.expected = expected
        self.sqlstate = sqlstate


class SettlementInvariantBroken(Exception):
    """The durable state or evidence contradicts the contract. Nothing was written; escalate, do not retry.

    ``reason`` is a fixed category. No stored byte, signed value or library message is carried.
    """

    def __init__(self, job_id: uuid.UUID, reason: str) -> None:
        super().__init__(f"settlement invariant broken: {reason}")
        self.job_id = job_id
        self.reason = reason


class RejectionProvenanceBlocked(Exception):
    """``reject_candidate`` has no approved way to prove a definitive code (GA-6). Nothing was written."""

    def __init__(self) -> None:
        super().__init__("rejection provenance is not decided (GA-6); no rejection is written")


# --- outcomes ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Finalized:
    job_id: uuid.UUID
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class FinalizeRolledBack:
    """PostgreSQL proved the COMMIT failed. Nothing is durable; this port does not retry."""

    expected: FinalizeExpectation
    sqlstate: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class AlreadyTerminalNoop:
    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class SecurityHeld:
    """The Job's Worker is under a security hold: no intent, effect or row settlement is written.

    ``T1`` and housekeeping return it and write nothing. A ``T2`` carries it inside ``NoEffectClosed``, whose
    closure of its own intent is acknowledged as usual. Do not retry in a loop; alert.
    """

    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class AlreadyDecidedNoop:
    job_id: uuid.UUID
    inbox_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class PrecedingPending:
    job_id: uuid.UUID
    first_pending_cursor: PendingCursor


# --- deadline fallback outcomes (``B-IF-07``) ------------------------------------------


@dataclass(frozen=True, slots=True)
class SystemFaultFinalized:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    terminal_at: datetime
    # Diagnostic only, it authorizes nothing. True: on-time receipts existed and all were definitively rejected.
    had_rejected_receipt: bool
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class ContinueCandidateScan:
    """A hint that an on-time ``PENDING`` receipt exists. Rescan the Job from ``None``: candidate reads return
    rows strictly after their cursor, so starting at ``first_pending_cursor`` would skip that row."""

    job_id: uuid.UUID
    first_pending_cursor: PendingCursor


@dataclass(frozen=True, slots=True)
class NotYetDue:
    job_id: uuid.UUID
    hard_deadline_at: datetime


@dataclass(frozen=True, slots=True)
class FallbackRolledBack:
    """PostgreSQL proved the COMMIT failed. Nothing is durable; this port does not retry."""

    job_id: uuid.UUID
    attempt_id: uuid.UUID
    sqlstate: str
    cleanup: Cleanup = Cleanup.CLEAN


class RejectionReason(StrEnum):
    BINDING_MISMATCH = "BINDING_MISMATCH"


@dataclass(frozen=True, slots=True)
class RejectedCandidate:
    """The call is refused with zero state or business change. It is not a verdict on the receipt."""

    job_id: uuid.UUID
    reason: RejectionReason = RejectionReason.BINDING_MISMATCH


# --- Gate B settlement fence (``database-design.md`` 11.1.2) --------------------------


class SettlementKind(StrEnum):
    FINALIZE = "FINALIZE"
    FALLBACK = "FALLBACK"
    REJECT = "REJECT"


class FenceState(StrEnum):
    IDLE = "IDLE"
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    UNRESOLVED = "UNRESOLVED"


class ClosedAs(StrEnum):
    COMMITTED = "COMMITTED"
    NO_EFFECT = "NO_EFFECT"
    ROLLED_BACK = "ROLLED_BACK"
    LIFTED = "LIFTED"  # written only by the recovery path, which this change does not enable


class UnresolvedReason(StrEnum):
    COMMIT_UNKNOWN = "COMMIT_UNKNOWN"
    VERDICT_CHANGED = "VERDICT_CHANGED"
    ROLLBACK_UNPROVEN = "ROLLBACK_UNPROVEN"
    CONTRADICTION = "CONTRADICTION"


class FenceIntent(NamedTuple):
    """The identity of one open intent and the slot version it holds."""

    job_id: uuid.UUID
    attempt_id: uuid.UUID
    operation_id: uuid.UUID
    kind: SettlementKind
    inbox_id: uuid.UUID | None
    result_id: uuid.UUID | None
    rejection_code: str | None
    version: int


class ClosedFence(NamedTuple):
    """A closure the caller positively knows, and the slot version it produced."""

    intent: FenceIntent
    closed_as: ClosedAs
    version: int


class FenceSnapshot(NamedTuple):
    state: FenceState
    version: int
    operation_id: uuid.UUID | None
    kind: SettlementKind | None
    closed_as: ClosedAs | None
    unresolved_reason: UnresolvedReason | None
    owner_instance: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class IntentExpectation:
    intent: FenceIntent


@dataclass(frozen=True, slots=True)
class ClosureExpectation:
    closure: ClosedFence


SettlementExpectation = (
    FallbackExpectation
    | FinalizeExpectation
    | RejectExpectation
    | HousekeepingExpectation
    | IntentExpectation
    | ClosureExpectation
)


@dataclass(frozen=True, slots=True)
class IntentOpened:
    intent: FenceIntent
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class IntentAlreadyOpen:
    """This process already holds exactly this intent; nothing was written."""

    intent: FenceIntent


@dataclass(frozen=True, slots=True)
class IntentAlreadyClosed:
    """The operation id is used up. Its ``T2`` must never be sent again."""

    job_id: uuid.UUID
    closed_as: ClosedAs


@dataclass(frozen=True, slots=True)
class OperationIdReused:
    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class IntentRolledBack:
    job_id: uuid.UUID
    sqlstate: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class FenceHeld:
    """Another intent, owner or unresolved outcome holds the slot; nothing was written."""

    job_id: uuid.UUID
    state: FenceState


@dataclass(frozen=True, slots=True)
class FenceLost:
    """The slot no longer carries this intent at this version; nothing was written."""

    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class FenceAcknowledgementDeferred:
    """The process holds as many unanswered acknowledgements as its capacity allows; nothing was written.

    Repeat the unanswered ones until each has an answer, then this one.
    """

    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class FenceAcknowledged:
    job_id: uuid.UUID
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class FenceContradiction:
    """The locked graph contradicts the closure; the slot is now ``UNRESOLVED``."""

    job_id: uuid.UUID
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class FenceMarked:
    job_id: uuid.UUID
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class FenceWriteRolledBack:
    """PostgreSQL proved that a fence-only COMMIT failed; the slot is as it was."""

    job_id: uuid.UUID
    sqlstate: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class NoEffectClosed:
    """``T2`` decided to write no effect; the closure is durable and still needs its acknowledgement."""

    job_id: uuid.UUID
    outcome: object
    closure: ClosedFence
    cleanup: Cleanup = Cleanup.CLEAN


IntentOutcome = (
    IntentOpened
    | IntentAlreadyOpen
    | IntentAlreadyClosed
    | OperationIdReused
    | IntentRolledBack
    | FenceHeld
    | AlreadyTerminalNoop
    | AlreadyDecidedNoop
    | RejectedCandidate
    | SecurityHeld  # nothing was written
)


FinalizeOutcome = (
    Finalized
    | FinalizeRolledBack
    | NoEffectClosed
    | RejectedCandidate
    | FenceLost
    | FenceWriteRolledBack
)


FallbackOutcome = (
    SystemFaultFinalized
    | FallbackRolledBack
    | NoEffectClosed
    | AlreadyTerminalNoop  # the unlocked hint only; under the fence it arrives inside ``NoEffectClosed``
    | FenceLost
    | FenceWriteRolledBack
)


class FenceAction(StrEnum):
    """What the owning process may do with the slot of a lost ``T2``. The graph answer alone authorizes nothing."""

    ACKNOWLEDGE = "ACKNOWLEDGE"  # a durable closure: ``acknowledge(closure)`` rechecks it under the locks
    FINISHED = "FINISHED"  # a terminal ``COMMITTED`` closure over its effects; nothing is left to do
    TIGHTEN = "TIGHTEN"  # ``mark_unresolved`` with ``reason``; a changed verdict uses ``VERDICT_CHANGED``
    DONE = "DONE"  # already acknowledged
    HELD = "HELD"  # not this process's slot, or ``UNRESOLVED``: write nothing


@dataclass(frozen=True, slots=True)
class FencedReconciliation:
    answer: Reconciliation
    action: FenceAction
    reason: UnresolvedReason | None = None
    closure: ClosedFence | None = None


class FenceReport(NamedTuple):
    """The startup read. ``finished`` are terminal ``COMMITTED`` closures; ``held_gpus`` are still allocated."""

    open: int
    closed: int
    unresolved: int
    finished: int
    held_gpus: int


# --- post-terminal housekeeping (IF-7) -----------------------------------------------


@dataclass(frozen=True, slots=True)
class HousekeepingSettled:
    """``count`` pending rows of a terminal Job were settled; ``has_more`` rows are still pending."""

    job_id: uuid.UUID
    count: int
    rejection_code: str
    has_more: bool
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class HousekeepingRolledBack:
    """PostgreSQL proved the COMMIT failed. Nothing is durable; this port does not retry."""

    expected: HousekeepingExpectation
    sqlstate: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class HousekeepingNoWork:
    """The Job is terminal and consistent, and has no pending row."""

    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class HousekeepingNotTerminal:
    """The Job is still ``QUEUED`` or ``RUNNING``. Nothing was touched."""

    job_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class HousekeepingDeferred:
    """The terminal Job's fence is held; no row was touched."""

    job_id: uuid.UUID
    state: FenceState


HousekeepingOutcome = (
    HousekeepingSettled
    | HousekeepingRolledBack
    | HousekeepingNoWork
    | HousekeepingNotTerminal
    | HousekeepingDeferred
    | SecurityHeld
)
