"""Neutral typed contract of finalization, deadline settlement and discovery (``B-IF-05``, ``B-IF-07``, ``B-IF-07A``).

Owned by TV2 (``DEC-P2B-GATE-A-SCOPED-01`` IF-2). Types only: no statement, no Session, no classifier. It imports
nothing but the shared unit of work's cleanup value, so every adapter can import it without a cycle and none keeps
a second copy.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NamedTuple

from gpu_marketplace.repositories.unit_of_work import Cleanup

DEFINITIVE_REJECTION_CODES = frozenset(
    {"UNKNOWN_KEY", "KEY_WORKER_MISMATCH", "CONTEXT_MISMATCH", "INVALID_SIGNATURE"}
)


class PendingCursor(NamedTuple):
    """The ``(received_at, inbox_id)`` pair of ``B-IF-05``; a plain tuple compares equal."""

    received_at: datetime
    inbox_id: uuid.UUID


# --- what to reconcile ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FallbackExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class FinalizeExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    inbox_id: uuid.UUID
    result_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class RejectExpectation:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    inbox_id: uuid.UUID
    result_id: uuid.UUID
    rejection_code: str

    def __post_init__(self) -> None:
        if self.rejection_code not in DEFINITIVE_REJECTION_CODES:
            raise ValueError("rejection_code must be a definitive verifier code")


SettlementExpectation = FallbackExpectation | FinalizeExpectation | RejectExpectation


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


# --- scoring policy (TV5 owns the function; TV2 consumes it) -------------------------


@dataclass(frozen=True, slots=True)
class FinalizationDecision:
    """What one verified ``(outcome, failure_reason)`` does. The counter delta follows from the category (D-11)."""

    job_status: str
    job_failure_reason: str | None
    contribution_category: str

    def __post_init__(self) -> None:
        if self.job_status not in ("COMPLETED", "FAILED"):
            raise ValueError("a verified result ends the Job COMPLETED or FAILED")
        if self.contribution_category not in ("SUCCESS", "WORKER_FAULT", "NONE"):
            raise ValueError("unknown contribution category")


FinalizationPolicy = Callable[[str, str | None], FinalizationDecision]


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
class AlreadyDecidedNoop:
    job_id: uuid.UUID
    inbox_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class PrecedingPending:
    job_id: uuid.UUID
    first_pending_cursor: PendingCursor


@dataclass(frozen=True, slots=True)
class AlreadyTerminalNoop:
    job_id: uuid.UUID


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


FallbackOutcome = SystemFaultFinalized | ContinueCandidateScan | NotYetDue | AlreadyTerminalNoop | FallbackRolledBack


class RejectionReason(StrEnum):
    BINDING_MISMATCH = "BINDING_MISMATCH"


@dataclass(frozen=True, slots=True)
class RejectedCandidate:
    """The call is refused with zero state or business change. It is not a verdict on the receipt."""

    job_id: uuid.UUID
    reason: RejectionReason = RejectionReason.BINDING_MISMATCH


FinalizeOutcome = (
    Finalized | FinalizeRolledBack | AlreadyTerminalNoop | AlreadyDecidedNoop | PrecedingPending | RejectedCandidate
)
