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


class EvidenceVersion:
    """Opaque identity of the protected evidence a verdict was computed from.

    Equality and hash only: no ordering, no accessor, and ``repr`` names the type and nothing else. It is attested by
    the protected source and never created, derived or defaulted by the code that carries it.

    ``receipt`` is the optional second identity of the pair (reference version, receipt version) of DEC-P3-BDIS-0031-
    DESIGN-01 D2 option (b). Absent, the version is the reference version alone (the single-UUID form). A version with
    a receipt and one without never compare equal, so the two forms cannot be mixed up.
    """

    __slots__ = ("_receipt", "_value")

    def __init__(self, value: UUID, receipt: UUID | None = None) -> None:
        if type(value) is not UUID:
            raise TypeError("EvidenceVersion wraps a UUID")
        if receipt is not None and type(receipt) is not UUID:
            raise TypeError("the receipt version of an EvidenceVersion is a UUID")
        object.__setattr__(self, "_value", value)
        object.__setattr__(self, "_receipt", receipt)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("EvidenceVersion is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("EvidenceVersion is immutable")

    def __eq__(self, other: object) -> bool:
        if type(other) is not EvidenceVersion:
            return NotImplemented
        return self._value == other._value and self._receipt == other._receipt

    def __hash__(self) -> int:
        return hash((EvidenceVersion, self._value, self._receipt))

    def __repr__(self) -> str:
        return "EvidenceVersion()"

    def __reduce__(self) -> tuple[type[EvidenceVersion], tuple[UUID] | tuple[UUID, UUID]]:
        if self._receipt is None:
            return (EvidenceVersion, (self._value,))
        return (EvidenceVersion, (self._value, self._receipt))


@dataclass(frozen=True, slots=True)
class ProtectedVerdict:
    """MATCH carries no category. MISMATCH carries the category of the protected reference, never the reference.

    ``evidence`` and ``rule_revision`` bind the verdict to the evidence it was computed from and to the comparison
    rule; both are required and never defaulted.
    """

    subject: DisputeSubject
    comparison: Comparison
    expected_category: ReputationCategory | None
    evidence: EvidenceVersion
    rule_revision: str

    def __post_init__(self) -> None:
        if type(self.subject) is not DisputeSubject or type(self.comparison) is not Comparison:
            raise TypeError("ProtectedVerdict takes a DisputeSubject and a Comparison")
        if type(self.evidence) is not EvidenceVersion:
            raise TypeError("ProtectedVerdict takes an EvidenceVersion")
        if type(self.rule_revision) is not str:
            raise TypeError("rule_revision is a str")
        if not self.rule_revision:
            raise ValueError("rule_revision is not empty")
        if (self.comparison is Comparison.MISMATCH) != (type(self.expected_category) is ReputationCategory):
            raise ValueError("expected_category is present exactly for a MISMATCH")


class ProtectedVerdictPort(Protocol):
    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused: ...


class ResolutionState(StrEnum):
    RESOLVED = "RESOLVED"
    ALREADY_RESOLVED = "ALREADY_RESOLVED"  # a replay: committed no-op
    DEFERRED_HELD = "DEFERRED_HELD"  # Worker security hold (D02): OPEN stays OPEN, nothing written
    DEFERRED_NOT_READY = "DEFERRED_NOT_READY"  # schema, guard or privilege drift: OPEN stays OPEN, nothing written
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
