"""Protected verdict logic of C-COMPARE (C04A). Pure: no database, no clock, no logging, no transaction.

The caller asks OUTSIDE its domain locks (DEC-P3-BDIS-COMPARE-CALL-05, option A). The rule is ``compare_fields``; the
rows come from a :class:`ProtectedEvidenceSource`. NO approved source exists: no runtime login may read
``simulation_references``, so the default source answers ``CAPABILITY_UNAVAILABLE`` and resolution stays deferred.
Missing capabilities: ``docs/development/handoffs/phase3/TV3_C_COMPARE_SEAM.md``.

What leaves this module is a ``ProtectedVerdict`` (subject, MATCH or MISMATCH, the category of the reference for a
MISMATCH, the ``EvidenceVersion`` and the ``rule_revision`` of the source) or a plain ``Refused``. No receipt or reference
value, and no error of the source, is returned, raised or logged. A refusal never decides anything, so it carries no
version.

The provider never creates, defaults, derives or rotates an ``EvidenceVersion``: it passes on what the source attested,
after checking its type and, for the rule revision, that it is exactly ``COMPARISON_RULE_REVISION``. The confirmation here ends before the caller takes its locks and is NOT the lock-time recheck
of COMPARE-CALL-05.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NoReturn, Protocol

from gpu_marketplace.disputes.comparison import (
    COMPARISON_RULE_REVISION,
    ReceiptFields,
    ReferenceFields,
    category,
    compare_fields,
)
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    """One consistent read of an OPEN Dispute. ``subject`` is what the source holds, not what was asked for.

    ``evidence`` is attested by the source and changes whenever the receipt or the reference changes. It is never
    derived from a protected value; the type cannot check that, so it is an obligation of the source. ``evidence`` and
    ``rule_revision`` are not yet validated here: they may be anything until the provider has checked them.
    """

    subject: DisputeSubject
    evidence: EvidenceVersion = field(repr=False)
    rule_revision: str = field(repr=False)
    receipt: ReceiptFields | None = field(repr=False)
    reference: ReferenceFields | None = field(repr=False)

    def __reduce__(self) -> NoReturn:
        raise TypeError("EvidenceSnapshot holds protected values and cannot be serialized")


class ProtectedEvidenceSource(Protocol):
    def read(self, subject: DisputeSubject) -> EvidenceSnapshot | Refusal:
        """``Refusal.SUBJECT_NOT_ELIGIBLE`` for an unknown or not OPEN Dispute."""
        ...

    def current_version(self, subject: DisputeSubject) -> EvidenceVersion | None:
        """``None`` if the evidence is gone."""
        ...


class UnavailableSource:
    """The default: there is no approved protected source."""

    def read(self, subject: DisputeSubject) -> Refusal:
        return Refusal.CAPABILITY_UNAVAILABLE

    def current_version(self, subject: DisputeSubject) -> None:
        return None


class ProtectedVerdictProvider:
    """Stateless: every call reads, compares and confirms the version on its own."""

    def __init__(self, source: ProtectedEvidenceSource | None = None) -> None:
        self._source = UnavailableSource() if source is None else source

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        try:
            return self._decide(subject)
        except Exception:  # noqa: BLE001 - an error of the source can carry protected values: keep nothing of it
            return Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)

    def _decide(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        snapshot = self._source.read(subject)
        if type(snapshot) is Refusal:
            return Refused(subject, snapshot)
        if type(snapshot) is not EvidenceSnapshot:
            return Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)
        if snapshot.subject != subject:
            return Refused(subject, Refusal.IDENTITY_MISMATCH)
        evidence, rule_revision = snapshot.evidence, snapshot.rule_revision
        if type(evidence) is not EvidenceVersion or type(rule_revision) is not str:
            return Refused(subject, Refusal.REFERENCE_UNSUPPORTED)
        if rule_revision != COMPARISON_RULE_REVISION:  # exact: this build only speaks its own rule revision
            return Refused(subject, Refusal.REFERENCE_UNSUPPORTED)
        compared = compare_fields(subject, snapshot.receipt, snapshot.reference)
        if isinstance(compared, Refused):
            return Refused(subject, compared.reason)
        current = self._source.current_version(subject)
        if type(current) is not EvidenceVersion or current != evidence:
            return Refused(subject, Refusal.EVIDENCE_UNAVAILABLE)
        expected = None
        if compared.comparison is Comparison.MISMATCH:
            expected = category(snapshot.reference.expected_outcome, snapshot.reference.expected_failure_reason)
        return ProtectedVerdict(subject, compared.comparison, expected, evidence, rule_revision)
