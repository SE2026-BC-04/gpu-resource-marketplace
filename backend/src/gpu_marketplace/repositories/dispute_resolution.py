"""PostgreSQL provider of :class:`~gpu_marketplace.disputes.resolution_ports.DisputeResolution`
(``TX-RESOLVE-DISPUTE``).

Database readiness gate: ``readiness`` inspects the deployed revision, the guards and the effective privileges (the
rollout inspection, ``PostgresPhase2ReadinessOperation``). It runs before the verdict is requested and again before
the write unit of work. A database that is not ready ends the call as ``DEFERRED_NOT_READY``: nothing is asked (first
check), nothing is written, no attempt is counted. The gate does not replace fencing adjudication during a restore: a
change committed after the second check is not seen by this call.

Two ``READ COMMITTED`` units of work under the native Manager login (DEC-P3-BDIS-COMPARE-CALL-05, option A). The
protected verdict is computed BEFORE any domain lock and is rechecked under the canonical locks (database design 9.5 C,
fence delta 3.4.1):

1. UNLOCKED, read only, nothing held afterwards: locator read (Job, Listing, Worker of the Dispute) and an identity-only
   ``DisputeSubject(dispute_id, job_id, result_id)``. A ``RESOLVED`` Dispute, a Dispute that is not due and a held Worker
   end here without a verdict;
2. the protected verdict is requested OUTSIDE every unit of work: no transaction, no row lock and no advisory lock is
   held while the capability runs. Its subject must be exactly the subject asked for, for a verdict and for a refusal
   alike, otherwise nothing is written;
3. ONE write unit of work: the Worker lock SHARED, then the hold read in a LATER statement; a held Worker leaves the
   Dispute ``OPEN`` and writes nothing (D02). Listing, Job, Dispute locks, then the locator AND the subject are
   rechecked against the locked rows: a changed Dispute, Job or signed result discards the verdict and fails closed. A
   ``RESOLVED`` Dispute is a no-op. Then the per-Job evidence fence of revision 0031 SHARED (writers of a reference or
   a receipt take it EXCLUSIVE in their row triggers, held to their COMMIT) and, in a LATER statement, both persisted
   evidence versions: unless the pair still equals the one the verdict was computed from (re-versioned, deleted,
   replaced, or a verdict without a receipt version) the verdict is stale and is handled exactly like a refusal;
4. the Dispute must be DUE under the locks: ``next_retry_at`` is ``NULL`` (first attempt, immediately due) or not after
   the database clock sampled under the locks; otherwise the call is ``NOT_DUE`` and writes nothing (R291-02). A refusal
   records the 15 minute retry IN THE SAME transaction (``attempts + 1``, the next instant of the 900 second grid of
   ``policy.next_retry_due``) and commits it: no verdict-dependent write precedes it, and the retry can be recorded only
   while the Dispute is due, so replays, concurrent callers and an unknown COMMIT can neither burst nor postpone the
   due time;
5. ``MISMATCH`` is ``UPHELD``: the contribution row, then the aggregate row, are locked; the contribution is corrected
   once (``correction_version 0 -> 1``); the row guard of that UPDATE applies the single net delta in the same statement; ``MATCH`` is ``REJECTED`` and
   touches no reputation;
6. the Dispute becomes ``RESOLVED`` and an existing retention exception is closed; one COMMIT.

Several callers can hold a verdict for the same Dispute at once; the Dispute lock and its guarded UPDATEs let exactly one
of them decide. The lock-time version recheck needs revision 0031; without it the read fails and the call is
``DependencyUnavailable``.

The reference, its seed and its expected values never enter this module. The signed receipt is never updated.

NEEDS G3: the Manager holds none of the Dispute or correction privileges below at ``0023``
(``TV2_B_DIS_IMPLEMENTATION.md`` section 5). Without them this provider fails closed with ``DependencyUnavailable``.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReport, UowCleanupReportSink
from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refused
from gpu_marketplace.disputes.policy import ADJUDICATION_RETRY, correction_delta
from gpu_marketplace.disputes.resolution_ports import (
    EvidenceVersion,
    ProtectedVerdict,
    ProtectedVerdictPort,
    Resolution,
    ResolutionState,
)
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.jobs.reputation_policy import ReputationCategory
from gpu_marketplace.repositories.phase2_readiness import RolloutNotReady
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    Abandon,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

UPHELD_REASON = "The signed outcome differs from the protected reference."
REJECTED_REASON = "The signed outcome matches the protected reference."

_LOCATOR = text(
    "SELECT d.job_id, j.listing_id, j.worker_id FROM public.disputes AS d "
    "JOIN public.jobs AS j ON j.id = d.job_id WHERE d.id = :dispute"
)
_PRELOCK = text(
    "SELECT d.job_id, d.signed_result_id, d.status, d.decision, j.worker_id, "
    "(d.next_retry_at IS NULL OR d.next_retry_at <= pg_catalog.clock_timestamp()) AS due "
    "FROM public.disputes AS d JOIN public.jobs AS j ON j.id = d.job_id WHERE d.id = :dispute"
)
_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text("SELECT listing_id, worker_id FROM jobs WHERE id = :job FOR UPDATE")
_LOCK_DISPUTE = text(
    "SELECT job_id, signed_result_id, status, decision FROM public.disputes WHERE id = :dispute FOR UPDATE"
)
# The key of the evidence guards of revision 0031. Shared: resolvers do not exclude each other, only evidence writers.
_LOCK_EVIDENCE = text(
    "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended("
    "'gpm:dispute-evidence:' || CAST(CAST(:job AS uuid) AS text), 0))"
)
# A statement of its own, after the fence: its snapshot holds whatever a writer committed while the fence was awaited.
_EVIDENCE = text(
    "SELECT r.evidence_version AS reference, s.evidence_version AS receipt FROM public.signed_results AS s "
    "JOIN public.simulation_references AS r ON r.job_id = :job WHERE s.result_id = :result AND s.job_id = :job"
)
_LOCK_CONTRIBUTION = text(
    "SELECT worker_id, effective_category, correction_version FROM public.job_reputation_contributions "
    "WHERE job_id = :job FOR UPDATE"
)
_LOCK_AGGREGATE = text(
    "SELECT successful_jobs, worker_fault_jobs FROM public.worker_reputation_aggregates "
    "WHERE worker_id = :worker FOR UPDATE"
)
_CORRECT = text(
    "UPDATE public.job_reputation_contributions SET effective_category = :category, correction_version = 1, "
    "corrected_by_dispute_id = :dispute, updated_at = pg_catalog.clock_timestamp() "
    "WHERE job_id = :job AND correction_version = 0 RETURNING job_id"
)
_READ_AGGREGATE = text(
    "SELECT successful_jobs, worker_fault_jobs FROM public.worker_reputation_aggregates WHERE worker_id = :worker"
)
_RESOLVE = text(
    "UPDATE public.disputes SET status = 'RESOLVED', decision = :decision, "
    "resolved_at = pg_catalog.clock_timestamp(), decision_reason = :reason, next_retry_at = NULL "
    "WHERE id = :dispute AND status = 'OPEN' RETURNING id"
)
_CLOSE_EXCEPTION = text(
    "UPDATE public.retention_exceptions SET status = 'CLOSED', resolved_at = pg_catalog.clock_timestamp(), "
    "closed_at = pg_catalog.clock_timestamp() WHERE dispute_id = :dispute AND status = 'OPEN'"
)
_RETRY_SECONDS = int(ADJUDICATION_RETRY.total_seconds())
# The same grid as ``policy.next_retry_due``: the previous due instant plus whole 900 second steps past now; the first
# refusal (``NULL`` due) starts the grid at now. The WHERE clause is the due condition again, under the row lock.
_SCHEDULE_RETRY = text(
    "UPDATE public.disputes SET next_retry_at = CASE WHEN next_retry_at IS NULL "
    f"THEN pg_catalog.clock_timestamp() + interval '{_RETRY_SECONDS} seconds' "
    f"ELSE next_retry_at + interval '{_RETRY_SECONDS} seconds' * "
    f"CAST(pg_catalog.floor(EXTRACT(EPOCH FROM (pg_catalog.clock_timestamp() - next_retry_at)) / {_RETRY_SECONDS}) + 1 AS double precision) END, "
    "resolution_attempts = resolution_attempts + 1 "
    "WHERE id = :dispute AND status = 'OPEN' "
    "AND (next_retry_at IS NULL OR next_retry_at <= pg_catalog.clock_timestamp()) RETURNING id"
)

_IS_DUE = text(
    "SELECT next_retry_at IS NULL OR next_retry_at <= pg_catalog.clock_timestamp() "
    "FROM public.disputes WHERE id = :dispute"
)


class _Locked:
    __slots__ = ("job_id", "result_id", "status", "decision", "worker_id")

    def __init__(self, job_id: UUID, result_id: UUID, status: str, decision: str | None, worker_id: UUID) -> None:
        self.job_id, self.result_id, self.status, self.decision, self.worker_id = (
            job_id,
            result_id,
            status,
            decision,
            worker_id,
        )


def _lock_prefix(tx: Transaction, dispute_id: UUID, subject: DisputeSubject) -> _Locked | Abandon[Resolution]:
    """Steps 1 to 3. Returns the locked Dispute, or the Abandon that ends the transaction."""
    located = tx.execute(_LOCATOR, {"dispute": dispute_id}).one_or_none()
    if located is None:
        return Abandon(Resolution(ResolutionState.NOT_FOUND, dispute_id))
    lock_worker_shared(tx, located.worker_id)
    if worker_is_held(tx, located.worker_id):
        return Abandon(Resolution(ResolutionState.DEFERRED_HELD, dispute_id))
    tx.execute(_LOCK_LISTING, {"listing": located.listing_id})
    job = tx.execute(_LOCK_JOB, {"job": located.job_id}).one_or_none()
    dispute = tx.execute(_LOCK_DISPUTE, {"dispute": dispute_id}).one_or_none()
    if (
        job is None
        or dispute is None
        or (job.listing_id, job.worker_id) != (located.listing_id, located.worker_id)
        or dispute.job_id != located.job_id
        or located.job_id != subject.job_id
    ):
        raise DependencyUnavailable()  # the locator changed: nothing may be written on a stale view
    if dispute.status == "RESOLVED":
        return Abandon(Resolution(ResolutionState.ALREADY_RESOLVED, dispute_id, decision=dispute.decision))
    if not tx.execute(_IS_DUE, {"dispute": dispute_id}).scalar_one():  # sampled after the locks
        return Abandon(Resolution(ResolutionState.NOT_DUE, dispute_id))
    if dispute.signed_result_id != subject.result_id:
        raise DependencyUnavailable()  # the verdict was computed for another signed result: discard it
    return _Locked(dispute.job_id, dispute.signed_result_id, dispute.status, dispute.decision, located.worker_id)


def _evidence_is_current(tx: Transaction, locked: _Locked, evidence: EvidenceVersion) -> bool:
    """Whether the persisted pair still is the one the verdict names. The value built here is only compared."""
    tx.execute(_LOCK_EVIDENCE, {"job": locked.job_id})
    row = tx.execute(_EVIDENCE, {"job": locked.job_id, "result": locked.result_id}).one_or_none()
    return row is not None and EvidenceVersion(row.reference, row.receipt) == evidence


def _unlocked(tx: Transaction, dispute_id: UUID) -> Resolution | DisputeSubject:
    """Step 1: no lock is taken. A Dispute that needs no verdict is answered here; otherwise its identity-only subject."""
    row = tx.execute(_PRELOCK, {"dispute": dispute_id}).one_or_none()
    if row is None:
        return Resolution(ResolutionState.NOT_FOUND, dispute_id)
    if row.status == "RESOLVED":
        return Resolution(ResolutionState.ALREADY_RESOLVED, dispute_id, decision=row.decision)
    if worker_is_held(tx, row.worker_id):
        return Resolution(ResolutionState.DEFERRED_HELD, dispute_id)
    if not row.due:
        return Resolution(ResolutionState.NOT_DUE, dispute_id)
    return DisputeSubject(dispute_id=dispute_id, job_id=row.job_id, result_id=row.signed_result_id)


def _resolve(
    tx: Transaction, dispute_id: UUID, subject: DisputeSubject, verdict: ProtectedVerdict | Refused
) -> Resolution | Abandon:
    """Steps 3 to 6 with a verdict computed before the locks. The locked rows, not the verdict, decide what is written."""
    locked = _lock_prefix(tx, dispute_id, subject)
    if isinstance(locked, Abandon):
        return locked
    # A verdict of another comparison-rule revision, or of evidence that changed or is gone, cannot decide: it is
    # handled exactly like a refusal.
    if (
        isinstance(verdict, Refused)
        or verdict.rule_revision != COMPARISON_RULE_REVISION
        or not _evidence_is_current(tx, locked, verdict.evidence)
    ):
        if tx.execute(_SCHEDULE_RETRY, {"dispute": dispute_id}).one_or_none() is None:
            raise DependencyUnavailable()
        return Resolution(ResolutionState.RETRY_SCHEDULED, dispute_id)
    corrected = False
    if verdict.comparison is Comparison.MISMATCH:
        contribution = tx.execute(_LOCK_CONTRIBUTION, {"job": locked.job_id}).one_or_none()
        aggregate = tx.execute(_LOCK_AGGREGATE, {"worker": locked.worker_id}).one_or_none()
        if (
            contribution is None
            or aggregate is None
            or contribution.worker_id != locked.worker_id
            or contribution.correction_version != 0
        ):
            raise DependencyUnavailable()
        assert verdict.expected_category is not None
        delta = correction_delta(ReputationCategory(contribution.effective_category), verdict.expected_category)
        if tx.execute(
            _CORRECT,
            {"category": verdict.expected_category.value, "dispute": dispute_id, "job": locked.job_id},
        ).one_or_none() is None:
            raise DependencyUnavailable()
        # The net delta is applied BY the correction itself: the candidate row guard (``TV2_B_DIS_IMPLEMENTATION.md`` 5.6)
        # updates the aggregate in the same statement, so the correction and its delta cannot be separated. The resolver
        # does not apply a delta of its own; it proves the effect and fails closed (full rollback) if the guard is absent
        # or the aggregate is not exactly ``before + delta``.
        after = tx.execute(_READ_AGGREGATE, {"worker": locked.worker_id}).one()
        if (
            after.successful_jobs != aggregate.successful_jobs + delta.successful_jobs
            or after.worker_fault_jobs != aggregate.worker_fault_jobs + delta.worker_fault_jobs
        ):
            raise DependencyUnavailable()
        decision, reason, corrected = "UPHELD", UPHELD_REASON, True
    else:
        decision, reason = "REJECTED", REJECTED_REASON
    if tx.execute(_RESOLVE, {"decision": decision, "reason": reason, "dispute": dispute_id}).one_or_none() is None:
        raise DependencyUnavailable()
    tx.execute(_CLOSE_EXCEPTION, {"dispute": dispute_id})
    return Resolution(ResolutionState.RESOLVED, dispute_id, decision=decision, correction_applied=corrected)


def _discard_report(_report: UowCleanupReport) -> None:
    """For a caller that passes no sink: the readiness operation always reports to one."""


class PostgresDisputeResolution:
    """``sessions`` must connect as the native login ``gpm_manager_app``; any other login is ``DependencyUnavailable``.

    ``readiness`` is required and has no default. It returns when the database is ready and raises ``RolloutNotReady``
    when it is not; any other exception reaches the caller and nothing is written. ``wrap_unit_of_work`` does not wrap
    it: the composer passes an operation that admits its own database work.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        verdicts: ProtectedVerdictPort,
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        readiness: Callable[[UowCleanupReportSink], None],
        wrap_unit_of_work: Callable[[PostgresUnitOfWork], PostgresUnitOfWork] | None = None,
    ) -> None:
        self._verdicts = verdicts
        self._readiness = readiness
        unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        # The Manager passes a wrapper that admits each UoW on its own; the verdict port stays outside both.
        self._uow = unit if wrap_unit_of_work is None else wrap_unit_of_work(unit)

    def resolve(self, dispute_id: UUID, *, report: UowCleanupReportSink | None = None) -> Resolution:
        early = self._uow.read(lambda tx: _unlocked(tx, dispute_id), report=report)
        if isinstance(early, Resolution):
            return early
        if not self._ready(report):  # the protected capability is not asked about an unready database
            return Resolution(ResolutionState.DEFERRED_NOT_READY, dispute_id)
        verdict = self._verdicts.verdict(early)  # no transaction, row lock or advisory lock is held here
        if type(verdict) not in (ProtectedVerdict, Refused) or verdict.subject != early:
            raise DependencyUnavailable()  # a verdict or refusal about another subject must never schedule or decide
        if not self._ready(report):  # drift while the verdict was computed: the verdict is dropped
            return Resolution(ResolutionState.DEFERRED_NOT_READY, dispute_id)
        return self._write(lambda tx: _resolve(tx, dispute_id, early, verdict), report)

    def _ready(self, report: UowCleanupReportSink | None) -> bool:
        try:
            self._readiness(_discard_report if report is None else report)
        except RolloutNotReady:
            return False
        return True

    def _write(self, work: Callable[[Transaction], Resolution | Abandon], report: UowCleanupReportSink | None) -> Resolution:
        result = self._uow.write(work, report=report)
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown()
        if isinstance(result, CommitRolledBack):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        return result.value
