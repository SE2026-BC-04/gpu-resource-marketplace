"""Protected verdict logic of C-COMPARE (C04A). Pure: no database, no clock, no logging, no transaction.

The caller asks OUTSIDE its domain locks (DEC-P3-BDIS-COMPARE-CALL-05, option A). The rule is ``compare_fields``; the
rows come from a :class:`ProtectedEvidenceSource`. NO approved source exists: no runtime login may read
``simulation_references``, so the default source answers ``CAPABILITY_UNAVAILABLE`` and resolution stays deferred.
Missing capabilities: ``docs/development/handoffs/phase3/TV3_C_COMPARE_SEAM.md``.

What leaves this module is the subject, the verdict or refusal reason, the category of the reference for a MISMATCH, and
the ``evidence_version`` of the evidence that was read. No receipt or reference value, and no error of the source, is
returned, raised or logged.

``evidence_version`` is opaque: callers only compare it for equality. ``None`` means that none was attested for the asked
subject. The confirmation here ends before the caller takes its locks and is NOT the lock-time recheck of
COMPARE-CALL-05.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NoReturn, Protocol
from uuid import UUID

from gpu_marketplace.disputes.comparison import ReceiptFields, ReferenceFields, category, compare_fields
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.jobs.reputation_policy import ReputationCategory


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    """One consistent read of an OPEN Dispute. ``subject`` is what the source holds, not what was asked for.

    ``evidence_version`` is attested by the source and changes whenever the receipt or the reference changes. It is never
    derived from a protected value; the type cannot check that, so it is an obligation of the source.
    """

    subject: DisputeSubject
    evidence_version: UUID = field(repr=False)  # not yet validated: may be anything
    receipt: ReceiptFields | None = field(repr=False)
    reference: ReferenceFields | None = field(repr=False)

    def __reduce__(self) -> NoReturn:
        raise TypeError("EvidenceSnapshot holds protected values and cannot be serialized")


class ProtectedEvidenceSource(Protocol):
    def read(self, subject: DisputeSubject) -> EvidenceSnapshot | Refusal:
        """``Refusal.SUBJECT_NOT_ELIGIBLE`` for an unknown or not OPEN Dispute."""
        ...

    def current_version(self, subject: DisputeSubject) -> UUID | None:
        """``None`` if the evidence is gone."""
        ...


@dataclass(frozen=True, slots=True)
class PinnedVerdict:
    """MATCH carries no category. MISMATCH carries the category of the reference, never the reference."""

    subject: DisputeSubject
    comparison: Comparison
    expected_category: ReputationCategory | None
    evidence_version: UUID


@dataclass(frozen=True, slots=True)
class PinnedRefusal(Refused):
    """A refusal is never a decision."""

    evidence_version: UUID | None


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

    def verdict(self, subject: DisputeSubject) -> PinnedVerdict | PinnedRefusal:
        try:
            snapshot = self._source.read(subject)
            if type(snapshot) is Refusal:
                return PinnedRefusal(subject, snapshot, None)
            if type(snapshot) is not EvidenceSnapshot:
                return PinnedRefusal(subject, Refusal.CAPABILITY_UNAVAILABLE, None)
            if snapshot.subject != subject:
                return PinnedRefusal(subject, Refusal.IDENTITY_MISMATCH, None)
            if type(snapshot.evidence_version) is not UUID:
                return PinnedRefusal(subject, Refusal.REFERENCE_UNSUPPORTED, None)
        except Exception:  # noqa: BLE001 - an error of the source can carry protected values: keep nothing of it
            return PinnedRefusal(subject, Refusal.CAPABILITY_UNAVAILABLE, None)
        try:
            return self._compare(subject, snapshot)
        except Exception:  # noqa: BLE001 - as above
            return PinnedRefusal(subject, Refusal.CAPABILITY_UNAVAILABLE, snapshot.evidence_version)

    def _compare(self, subject: DisputeSubject, snapshot: EvidenceSnapshot) -> PinnedVerdict | PinnedRefusal:
        version = snapshot.evidence_version
        compared = compare_fields(subject, snapshot.receipt, snapshot.reference)
        if isinstance(compared, Refused):
            return PinnedRefusal(subject, compared.reason, version)
        current = self._source.current_version(subject)
        if type(current) is not UUID or current != version:
            return PinnedRefusal(subject, Refusal.EVIDENCE_UNAVAILABLE, version)
        expected = None
        if compared.comparison is Comparison.MISMATCH:
            expected = category(snapshot.reference.expected_outcome, snapshot.reference.expected_failure_reason)
        return PinnedVerdict(subject, compared.comparison, expected, version)


@dataclass(frozen=True, slots=True)
class AdaptedVerdict[V]:
    """The resolver's value and, apart from it, the evidence version it was computed from."""

    verdict: V | Refused
    evidence_version: UUID | None


class ResolverVerdictAdapter[V]:
    """Shim to a resolver that accepts exactly its own verdict type or ``Refused`` (``ProtectedVerdictPort``, PR #291).

    ``make_verdict`` is that verdict type, passed in by the composition: it is not on ``main``. ``verdict`` DROPS the
    evidence version, so it does not satisfy COMPARE-CALL-05: a protected source must not be wired to a resolver
    through it until the resolver takes ``pinned`` and rechecks the version under its locks.
    """

    def __init__(
        self,
        provider: ProtectedVerdictProvider,
        make_verdict: Callable[[DisputeSubject, Comparison, ReputationCategory | None], V],
    ) -> None:
        self._provider = provider
        self._make_verdict = make_verdict

    def pinned(self, subject: DisputeSubject) -> AdaptedVerdict[V]:
        result = self._provider.verdict(subject)
        if isinstance(result, PinnedRefusal):
            return AdaptedVerdict(Refused(result.subject, result.reason), result.evidence_version)
        verdict = self._make_verdict(result.subject, result.comparison, result.expected_category)
        return AdaptedVerdict(verdict, result.evidence_version)

    def verdict(self, subject: DisputeSubject) -> V | Refused:
        return self.pinned(subject).verdict
