"""Neutral typed contract for finalization (``B-IF-05``, ``B-IF-07``).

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


SettlementExpectation = FallbackExpectation | FinalizeExpectation | RejectExpectation | HousekeepingExpectation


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
class AlreadyDecidedNoop:
    job_id: uuid.UUID
    inbox_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class PrecedingPending:
    job_id: uuid.UUID
    first_pending_cursor: PendingCursor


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


HousekeepingOutcome = HousekeepingSettled | HousekeepingRolledBack | HousekeepingNoWork | HousekeepingNotTerminal
