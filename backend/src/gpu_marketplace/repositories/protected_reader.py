"""Protected reader of C-COMPARE (C04A): the real ``ProtectedEvidenceSource`` and the provider built on it.

The connection is INJECTED. It must be the login of the protected-reader group (column ``SELECT`` only, no write, no
``seed_value``, member of no other group). This module creates no role, login, grant or password, and reads no
configuration: with no factory the provider is not built and ``NoTrustedEvidence`` stays the default of the resolver.

Exactly ONE statement reads the Dispute, its accepted receipt and its reference, so the evidence version and every
compared value come from one snapshot. It never names ``seed_value``. Nothing is logged. A database error is not kept,
chained or returned: it can carry a column or a value, so it becomes ``CAPABILITY_UNAVAILABLE``.

The provider calls the source outside every lock of the resolver (DEC-P3-BDIS-COMPARE-CALL-05, option A); this module
holds no lock and takes no advisory lock. The lock-time recheck of the version belongs to the resolver (TV2).
Proposed grants and SQL: ``docs`` delta ``g3_protected_reader_delta`` (PROPOSED, not an authorization).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION, ReceiptFields, ReferenceFields
from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.disputes.verdict_provider import EvidenceSnapshot, ProtectedVerdictProvider

# A connection of the protected-reader login, scoped to one read. The factory owns pooling, timeouts and read-only mode.
ReaderConnectionFactory = Callable[[], AbstractContextManager[Connection]]

# The column list is the whole of what the reader may see. ``seed_value`` is not here and must never be.
SNAPSHOT_COLUMNS = (
    "disputes: id, job_id, signed_result_id, status",
    "signed_results: result_id, job_id, outcome, failure_reason, result_digest",
    (
        "simulation_references: job_id, algorithm_version, expected_outcome, expected_failure_reason, expected_digest, "
        "evidence_version"
    ),
)

SNAPSHOT_SQL = text(
    """
    SELECT d.id, d.job_id, d.signed_result_id, d.status,
           s.result_id, s.job_id, s.outcome, s.failure_reason, s.result_digest,
           r.job_id, r.algorithm_version, r.expected_outcome, r.expected_failure_reason, r.expected_digest,
           r.evidence_version
    FROM public.disputes d
    LEFT JOIN public.signed_results s ON s.result_id = d.signed_result_id
    LEFT JOIN public.simulation_references r ON r.job_id = d.job_id
    WHERE d.id = :dispute_id
    """
)

# D2 option (b) of DEC-P3-BDIS-0031-DESIGN-01: the SAME statement plus the receipt version, so the pair of versions comes
# from one snapshot. It is the PRODUCTION statement (pair contract of DEC-P3-CCOMPARE-READER-G3-02) and is used when the
# source is built with ``receipt_version=True``, which needs the real ``signed_results.evidence_version`` column and its
# reader grant (G3 of 0031, TV2). It adds exactly one column. The statement above is compatibility/test-only.
SNAPSHOT_PAIR_SQL = text(
    """
    SELECT d.id, d.job_id, d.signed_result_id, d.status,
           s.result_id, s.job_id, s.outcome, s.failure_reason, s.result_digest,
           r.job_id, r.algorithm_version, r.expected_outcome, r.expected_failure_reason, r.expected_digest,
           r.evidence_version, s.evidence_version
    FROM public.disputes d
    LEFT JOIN public.signed_results s ON s.result_id = d.signed_result_id
    LEFT JOIN public.simulation_references r ON r.job_id = d.job_id
    WHERE d.id = :dispute_id
    """
)

# Exact number of times ONE verdict calls the connection factory: the read, then the confirmation of the version. The
# two reads deliberately do NOT share a connection (the confirmation must be an independent snapshot taken after the
# comparison, and every existing drift test relies on the second acquisition), so a total deadline is computed with this
# count: see ``disputes.reader_config.ReaderBudget`` and ``repositories.protected_reader_deadline``.
ACQUISITIONS_PER_VERDICT = 2


class PostgresEvidenceSource:
    """``ProtectedEvidenceSource`` over the injected reader connection. Stateless; safe to share between threads.

    ``receipt_version`` is required and has no default. ``True`` is the pair (reference version, receipt version), the
    production contract of DEC-P3-CCOMPARE-READER-G3-02; it needs the real ``signed_results.evidence_version`` column and
    its reader grant (0031, TV2). ``False`` is the single-version form (the reference version alone). It is
    COMPATIBILITY/TEST-ONLY, because a receipt-only change is not seen by it (see the drift test of the pair suite), and
    it needs ``allow_single_version_for_tests=True`` as well. That statement never names the receipt column, so it also
    works against a schema that has only the reference version.

    Every table is schema-qualified (``public.``): the statement does not depend on the login's ``search_path`` and an
    object of the same name in another schema cannot shadow a table.
    """

    def __init__(
        self,
        connect: ReaderConnectionFactory,
        *,
        receipt_version: bool,
        allow_single_version_for_tests: bool = False,
    ) -> None:
        if not callable(connect):
            raise TypeError("connect is a callable returning a context manager of the reader connection")
        require_authorized_form(receipt_version, allow_single_version_for_tests)
        self._connect = connect
        self._pair = receipt_version

    def _row(self, subject: DisputeSubject) -> tuple[object, ...] | None:
        with self._connect() as connection:
            try:
                statement = SNAPSHOT_PAIR_SQL if self._pair else SNAPSHOT_SQL
                return connection.execute(statement, {"dispute_id": subject.dispute_id}).one_or_none()
            finally:
                connection.rollback()  # a read: nothing to commit, and the snapshot ends here

    def read(self, subject: DisputeSubject) -> EvidenceSnapshot | Refusal:
        try:
            row = self._row(subject)
            if row is None:
                return Refusal.SUBJECT_NOT_ELIGIBLE
            return _snapshot(row, self._pair)
        except Exception:  # noqa: BLE001 - a database error can carry a column or a value: keep nothing of it
            return Refusal.CAPABILITY_UNAVAILABLE

    def current_version(self, subject: DisputeSubject) -> EvidenceVersion | None:
        try:
            row = self._row(subject)
            if row is None:
                return None
            snapshot = _snapshot(row, self._pair)
            if type(snapshot) is not EvidenceSnapshot or snapshot.subject != subject:
                return None
            return snapshot.evidence if type(snapshot.evidence) is EvidenceVersion else None
        except Exception:  # noqa: BLE001 - see read()
            return None


def _evidence(version: object, receipt_version: object, pair: bool) -> object:
    """The attested version. An unusable value is passed on as it is, so the provider refuses it as unsupported."""
    if type(version) is not UUID:
        return version
    if not pair:
        return EvidenceVersion(version)
    if type(receipt_version) is not UUID:
        return receipt_version  # NULL or unusable receipt version: never made up, refused as unsupported
    return EvidenceVersion(version, receipt_version)


def _snapshot(row: tuple[object, ...], pair: bool = False) -> EvidenceSnapshot | Refusal:
    (dispute_id, job_id, signed_result_id, status, result_id, receipt_job_id, outcome, failure_reason, digest) = row[:9]
    (reference_job_id, algorithm_version, expected_outcome, expected_reason, expected_digest, version) = row[9:15]
    receipt_version = row[15] if pair else None
    if status != "OPEN":
        return Refusal.SUBJECT_NOT_ELIGIBLE
    subject = DisputeSubject(dispute_id=dispute_id, job_id=job_id, result_id=signed_result_id)  # type: ignore[arg-type]
    if result_id is None:
        return Refusal.EVIDENCE_UNAVAILABLE
    if reference_job_id is None:
        return Refusal.REFERENCE_UNAVAILABLE
    return EvidenceSnapshot(
        subject=subject,
        evidence=_evidence(version, receipt_version, pair),  # type: ignore[arg-type]
        rule_revision=COMPARISON_RULE_REVISION,
        receipt=ReceiptFields(receipt_job_id, result_id, outcome, failure_reason, digest),  # type: ignore[arg-type]
        reference=ReferenceFields(
            reference_job_id,
            algorithm_version,
            expected_outcome,
            expected_reason,
            expected_digest,  # type: ignore[arg-type]
        ),
    )


def require_authorized_form(receipt_version: object, allow_single_version_for_tests: object) -> None:
    """The construction contract of the source and both providers; it raises before any connection is acquired.

    ``True`` is the pair. ``False`` (a single version) needs the explicit test-only flag. Only a real ``bool`` counts.
    """
    if type(receipt_version) is not bool:
        raise TypeError("receipt_version is a bool")
    if type(allow_single_version_for_tests) is not bool:
        raise TypeError("allow_single_version_for_tests is a bool")
    if not receipt_version and not allow_single_version_for_tests:
        raise ValueError("a single-version provider is test-only: it needs allow_single_version_for_tests=True")


class ProtectedReferenceProvider:
    """``ProtectedVerdictPort`` over the protected reader. Build it only with an injected reader connection factory.

    Production contract: ``receipt_version=True`` (the pair), always passed explicitly: the keyword is required and has no
    default. The single-version form is compatibility/test-only, needs ``allow_single_version_for_tests=True`` as well,
    and its verdicts are not an eligible production adjudication input (DEC-P3-CCOMPARE-READER-G3-02). Anything else is
    refused at construction, before any connection is acquired. One verdict calls ``connect`` exactly
    ``ACQUISITIONS_PER_VERDICT`` times and has NO deadline of its own: the hard deadline belongs to
    ``protected_reader_deadline.BoundedReferenceProvider``.
    """

    def __init__(
        self,
        connect: ReaderConnectionFactory,
        *,
        receipt_version: bool,
        allow_single_version_for_tests: bool = False,
    ) -> None:
        source = PostgresEvidenceSource(
            connect,
            receipt_version=receipt_version,
            allow_single_version_for_tests=allow_single_version_for_tests,
        )
        self._provider = ProtectedVerdictProvider(source)

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        return self._provider.verdict(subject)

    def __repr__(self) -> str:
        return "ProtectedReferenceProvider()"

    def __reduce__(self) -> tuple[type, tuple[()]]:
        raise TypeError("ProtectedReferenceProvider holds a database capability and cannot be serialized")
