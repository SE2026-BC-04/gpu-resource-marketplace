"""Protected verdict logic of C-COMPARE (C04A). Pure: no database, no clock, no logging, no transaction.

The caller asks OUTSIDE its domain locks (DEC-P3-BDIS-COMPARE-CALL-05, option A). The rule is ``compare_fields``; the
rows come from a :class:`ProtectedEvidenceSource`. NO approved source exists: no runtime login may read
``simulation_references``, so this module is not yet a working provider.

What leaves this module is the subject, the verdict, the category of the reference for a MISMATCH, and the pin of the
evidence that was compared. No receipt or reference value, and no error of the source, is returned, raised or logged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from gpu_marketplace.disputes.comparison import ReceiptFields, ReferenceFields
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.jobs.reputation_policy import ReputationCategory


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    """One consistent read of an OPEN Dispute. ``subject`` is what the source holds, not what was asked for.

    ``version`` is attested by the source and changes whenever the receipt or the reference changes. It is never derived
    from a protected value.
    """

    subject: DisputeSubject
    version: int
    receipt: ReceiptFields | None = field(repr=False)
    reference: ReferenceFields | None = field(repr=False)


class ProtectedEvidenceSource(Protocol):
    def read(self, subject: DisputeSubject) -> EvidenceSnapshot | Refusal:
        """``Refusal.SUBJECT_NOT_ELIGIBLE`` for an unknown or not OPEN Dispute."""
        ...

    def current_version(self, subject: DisputeSubject) -> int | None:
        """``None`` if the evidence is gone."""
        ...


@dataclass(frozen=True, slots=True)
class EvidencePin:
    """Identity and version of the compared evidence, for the caller to revalidate under its locks."""

    subject: DisputeSubject
    version: int


@dataclass(frozen=True, slots=True)
class PinnedVerdict:
    """MATCH carries no category. MISMATCH carries the category of the reference, never the reference."""

    subject: DisputeSubject
    comparison: Comparison
    expected_category: ReputationCategory | None
    evidence: EvidencePin


class ProtectedVerdictProvider:
    """Stateless: every call reads, compares and confirms the version on its own."""

    def __init__(self, source: ProtectedEvidenceSource) -> None:
        self._source = source

    def verdict(self, subject: DisputeSubject) -> PinnedVerdict | Refused:
        raise NotImplementedError
