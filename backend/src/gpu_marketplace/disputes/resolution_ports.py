"""Typed port of ``TX-RESOLVE-DISPUTE`` (B-DIS). Types only; the adapter is ``repositories.dispute_resolution``.

The verdict provider is a protected capability (C-COMPARE, TV3). ``DisputeComparisonPort`` of C04A returns only MATCH
or MISMATCH, which is not enough to apply a correction: the net delta needs the category of the protected reference.
``ProtectedVerdictPort`` below is the smallest extension B-DIS needs. It is PROPOSED, not accepted (see
``docs/development/handoffs/phase3/TV2_B_DIS_IMPLEMENTATION.md`` question Q3); no adapter of it exists.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refused
from gpu_marketplace.jobs.reputation_policy import ReputationCategory


@dataclass(frozen=True, slots=True)
class ProtectedVerdict:
    """MATCH carries no category. MISMATCH carries the category of the protected reference, never the reference."""

    subject: DisputeSubject
    comparison: Comparison
    expected_category: ReputationCategory | None

    def __post_init__(self) -> None:
        if type(self.subject) is not DisputeSubject or type(self.comparison) is not Comparison:
            raise TypeError("ProtectedVerdict takes a DisputeSubject and a Comparison")
        if (self.comparison is Comparison.MISMATCH) != (type(self.expected_category) is ReputationCategory):
            raise ValueError("expected_category is present exactly for a MISMATCH")


class ProtectedVerdictPort(Protocol):
    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused: ...


class ResolutionState(StrEnum):
    RESOLVED = "RESOLVED"
    ALREADY_RESOLVED = "ALREADY_RESOLVED"  # a replay: committed no-op
    DEFERRED_HELD = "DEFERRED_HELD"  # Worker security hold (D02): OPEN stays OPEN, nothing written
    RETRY_SCHEDULED = "RETRY_SCHEDULED"  # the verdict was refused: OPEN stays OPEN, next retry in 15 minutes
    NOT_DUE = "NOT_DUE"  # next_retry_at is still in the future: nothing is asked or written
    NOT_FOUND = "NOT_FOUND"


@dataclass(frozen=True, slots=True)
class Resolution:
    state: ResolutionState
    dispute_id: UUID
    decision: str | None = None  # UPHELD or REJECTED, only for RESOLVED and ALREADY_RESOLVED
    correction_applied: bool = False  # True only for the commit that wrote the correction


class DisputeResolution(Protocol):
    def resolve(self, dispute_id: UUID) -> Resolution:
        """Raises ``DependencyUnavailable`` for a storage fault and ``CommitOutcomeUnknown`` for an unknown COMMIT.
        Replaying after either is safe: a durable first commit makes the replay ``ALREADY_RESOLVED``."""
        ...
