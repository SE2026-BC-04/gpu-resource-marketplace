"""``TX-FINALIZE`` for a verified receipt (TV2-P2B-14), isolated and unwired.

Contract: ``P2B_UOW_INTERFACES.md`` ``B-IF-05`` / ``B-IF-07`` and ``DEC-P2B-GATE-A-SCOPED-01``, on the shared unit
of work as the native ``gpm_manager_app`` login with the R2 grants. Nothing imports this module at runtime.

``finalize_one`` is ``T2`` of the Gate B fence (``finalization_fence``): it needs the intent ``open_intent``
returned, and commits the effects together with the ``COMMITTED`` closure. A decision that writes no effect closes
``NO_EFFECT`` and returns ``NoEffectClosed``, which the caller acknowledges. A binding mismatch after the intent
tightens the slot to ``UNRESOLVED``.

**Incident fence.** The Worker lock is taken shared before any row lock and the hold is read in a later statement,
before any write. A held ``T2`` closes only its own ``OPEN`` intent ``NO_EFFECT`` with ``SecurityHeld``; held
housekeeping writes nothing. A consistent terminal Job keeps its no-op.

It locks Listing, Job, attempt slot, allocation and the candidate Inbox row, re-parses the **locked** original
bytes with TV3's strict parser, and refuses the call with zero change if any carried value or identity differs
from them or from the locked rows. Everything it persists or scores comes from those bytes and rows, never from
the carrier. One COMMIT writes the signed result, the terminal Job, the release, the Inbox settlement, the
contribution and the aggregate delta, with one database instant read after the locks. The only deadline test is
on the stored ``received_at``.

``settle_terminal_pending`` is the separate, bounded post-terminal housekeeping call (``IF-7``): same lock order,
one instant read after the locks, consistent terminal graphs only, and nothing but pending Inbox rows is written.

**Trust residual (GA-5, V-OUT).** The signature is verified outside this module and is not verified again under
the locks. Equality with the stored bytes does not attest the signature: a carrier forged inside the Manager
process for a stored row whose signature is invalid cannot be told apart from an honest one. Only the output of
``verify_signed_result_v1`` may reach this port in production; the exact-type check stops accidents, not a
hostile in-process caller.

**GA-6 is open.** ``reject_candidate`` writes nothing: no approved design proves a definitive rejection code.
**Gate B is not accepted:** a raised ``CommitOutcomeUnknown`` is reconciled elsewhere; nothing here retries or
re-drives.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, replace
from typing import Any, NoReturn

from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.jobs.reputation_policy import FinalizationDecision, classify_verified_values
from gpu_marketplace.repositories.finalization_contract import (
    DEFINITIVE_REJECTION_CODES,
    AlreadyDecidedNoop,
    AlreadyTerminalNoop,
    ClosedAs,
    ClosureExpectation,
    CommitOutcomeUnknown,
    FenceIntent,
    FenceLost,
    FenceState,
    FenceWriteRolledBack,
    FinalizeExpectation,
    FinalizeOutcome,
    Finalized,
    FinalizeRolledBack,
    HousekeepingDeferred,
    HousekeepingExpectation,
    HousekeepingNotTerminal,
    HousekeepingNoWork,
    HousekeepingOutcome,
    HousekeepingRolledBack,
    HousekeepingSettled,
    IntentExpectation,
    NoEffectClosed,
    PendingCursor,
    PrecedingPending,
    RejectedCandidate,
    RejectionProvenanceBlocked,
    SecurityHeld,
    SettlementExpectation,
    SettlementInvariantBroken,
    SettlementKind,
    UnresolvedReason,
)
from gpu_marketplace.repositories.finalization_fence import (
    LOCK_SLOT,
    SettlementFenceMixin,
    close_slot,
    housekeeping_may_write,
    matches,
    tighten_slot,
)
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    CommitRolledBack,
    CommitUnknown,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import worker_is_held
from gpu_marketplace.result_verification.verifier_v1 import VerifiedV1Receipt
from gpu_marketplace.result_verification.wire_v1 import (
    SignedPayloadV1,
    SignedV1WireError,
    extract_signed_parts_v1,
    parse_signed_envelope_v1,
)

_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})
_COUNTER_DELTAS = {"SUCCESS": (1, 0), "WORKER_FAULT": (0, 1)}  # NONE issues no aggregate statement (D-11)

_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text(
    "SELECT status, failure_reason, worker_id, listing_id, requested_gpu_count FROM jobs "
    "WHERE id = :job AND listing_id = :listing FOR UPDATE"
)
_LOCK_ALLOCATION = text("SELECT state, gpu_count FROM allocations WHERE job_id = :job FOR UPDATE")
# One statement after the locks: the rest of the Job's graph. ``winner_matches`` ties the one signed result to the
# accepted Inbox row it was copied from (identities and original bytes).
_GRAPH = text(
    """
    SELECT a.attempt_id, a.hard_deadline_at,
           s.job_id IS NOT NULL AS has_signed,
           s.attempt_id AS signed_attempt_id, s.worker_id AS signed_worker_id, s.listing_id AS signed_listing_id,
           s.outcome AS signed_outcome, s.failure_reason AS signed_failure_reason,
           c.job_id IS NOT NULL AS has_contribution,
           c.worker_id AS contribution_worker_id, c.initial_category,
           (SELECT count(*) FROM result_inbox WHERE bound_job_id = j.id AND state = 'ACCEPTED') AS accepted_rows,
           EXISTS (SELECT 1 FROM result_inbox i
                    WHERE i.bound_job_id = j.id AND i.state = 'ACCEPTED' AND i.result_id = s.result_id
                      AND i.bound_attempt_id = s.attempt_id
                      AND i.original_envelope_raw = s.original_envelope_raw) AS winner_matches
      FROM jobs j
      LEFT JOIN execution_attempts a ON a.job_id = j.id
      LEFT JOIN signed_results s ON s.job_id = j.id
      LEFT JOIN job_reputation_contributions c ON c.job_id = j.id
     WHERE j.id = :job
    """
)
_LOCK_CANDIDATE = text(
    "SELECT result_id, bound_job_id, bound_attempt_id, original_envelope_raw, envelope_sha256, received_at, "
    "state, rejection_code FROM result_inbox WHERE id = :inbox AND bound_job_id = :job FOR UPDATE"
)
_REGISTERED_KEY = text("SELECT key_id FROM worker_public_keys WHERE key_id = :key AND worker_id = :worker")
_EARLIER_PENDING = text(
    "SELECT received_at, id FROM result_inbox "
    "WHERE bound_job_id = :job AND state = 'PENDING' AND received_at < :deadline "
    "AND (received_at, id) < (:received, :inbox) "
    "ORDER BY received_at, id LIMIT 1"
)
_CLOCK = text("SELECT clock_timestamp()")
# Housekeeping: one row past the bound is read to answer ``has_more``.
_UNIDENTIFIED_PENDING = text(
    "SELECT EXISTS (SELECT 1 FROM result_inbox WHERE bound_job_id = :job AND state = 'PENDING' AND result_id IS NULL)"
)
_LOCK_PENDING = text(
    "SELECT id FROM result_inbox WHERE bound_job_id = :job AND state = 'PENDING' "
    "ORDER BY received_at, id LIMIT :rows FOR UPDATE"
)
_SETTLE_PENDING = text(
    "UPDATE result_inbox SET state = 'REJECTED', rejection_code = :code, processed_at = :now "
    "WHERE id = ANY(:ids) AND state = 'PENDING' RETURNING id"
)
_RELEASE_COUNTER = text(
    "UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count - :gpus "
    "WHERE id = :listing AND allocated_gpu_count >= :gpus RETURNING id"
)
_END_JOB = text(
    "UPDATE jobs SET status = :status, failure_reason = :reason, terminal_at = :now "
    "WHERE id = :job AND status = 'RUNNING' RETURNING id"
)
_RELEASE_ALLOCATION = text(
    "UPDATE allocations SET state = 'RELEASED', released_at = :now "
    "WHERE job_id = :job AND state = 'ACTIVE' RETURNING job_id"
)
_ACCEPT_ROW = text(
    "UPDATE result_inbox SET state = 'ACCEPTED', processed_at = :now "
    "WHERE id = :inbox AND state = 'PENDING' RETURNING id"
)
# The original bytes are copied inside the database from the locked row. A plain INSERT: a replay never overwrites.
_INSERT_SIGNED_RESULT = text(
    """
    INSERT INTO signed_results (result_id, job_id, attempt_id, worker_id, listing_id, key_id, schema_version,
        outcome, failure_reason, result_digest, finished_at_wire, payload_jcs_raw, original_envelope_raw,
        signature_raw, verified_at, accepted_at)
    SELECT i.result_id, i.bound_job_id, i.bound_attempt_id, :worker, :listing, :key, :schema_version,
        :outcome, :failure_reason, :result_digest, :finished_at_wire, :payload_jcs_raw, i.original_envelope_raw,
        :signature_raw, :now, :now
      FROM result_inbox i
     WHERE i.id = :inbox
    """
)
_INSERT_CONTRIBUTION = text(
    "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
    "applied_at, updated_at) VALUES (:job, :worker, :category, :category, :now, :now)"
)
# DB-R02: the conflict arm binds the instant again; reading EXCLUDED.updated_at needs a grant the Manager lacks.
_ADD_TO_AGGREGATE = text(
    "INSERT INTO worker_reputation_aggregates (worker_id, successful_jobs, worker_fault_jobs, updated_at) "
    "VALUES (:worker, :successes, :faults, :now) ON CONFLICT (worker_id) DO UPDATE SET "
    "successful_jobs = worker_reputation_aggregates.successful_jobs + EXCLUDED.successful_jobs, "
    "worker_fault_jobs = worker_reputation_aggregates.worker_fault_jobs + EXCLUDED.worker_fault_jobs, "
    "updated_at = :now"
)


@dataclass(frozen=True, slots=True)
class _SignedEvidence:
    """What the locked original bytes say, re-derived with the canonical parser."""

    payload: SignedPayloadV1
    payload_jcs_raw: bytes
    signature_raw: bytes


@dataclass(frozen=True, slots=True)
class _Batch:
    """What one housekeeping transaction intends to commit."""

    expected: HousekeepingExpectation
    has_more: bool


class FinalizationRepository(SettlementFenceMixin):
    """Manager-role adapter. Parser limits are required and have no production defaults.

    ``max_bytes`` / ``max_depth`` must be the values ingress admits with (GA-10). The canonical TV5 value-based
    policy is called only with claims re-derived from locked bytes or an immutable signed result (GA-7).
    ``owner_instance`` is the UUID this process owns its settlement intents with.
    ``acknowledgement_capacity`` bounds the evidence of sent acknowledgements and has no default either.
    """

    def __init__(
        self,
        unit: PostgresUnitOfWork,
        *,
        max_bytes: int,
        max_depth: int,
        owner_instance: uuid.UUID,
        acknowledgement_capacity: int,
    ) -> None:
        for value in (max_bytes, max_depth):
            if type(value) is not int or value < 1:
                raise ValueError("limits must be positive integers")
        self._unit = unit
        self._limits = {"max_bytes": max_bytes, "max_depth": max_depth}
        self._init_fence(owner_instance, acknowledgement_capacity)

    def finalize_one(
        self,
        job_id: uuid.UUID,
        verified: VerifiedV1Receipt,
        intent: FenceIntent,
        *,
        report: UowCleanupReportSink | None = None,
    ) -> FinalizeOutcome:
        """Run ``T2`` of one ``TX-FINALIZE`` under the open ``intent``. Never retried here.

        Raises :class:`CommitOutcomeUnknown` after the Session is closed, :class:`SettlementInvariantBroken`
        after rollback (the candidate stays as it was and keeps blocking fallback), and the unit of work's
        ``DependencyUnavailable`` (``55P03`` for a busy lock).
        """
        if type(verified) is not VerifiedV1Receipt:
            raise TypeError("verified must be a VerifiedV1Receipt issued by the verifier")
        if (
            type(intent) is not FenceIntent
            or intent.kind is not SettlementKind.FINALIZE
            or (intent.job_id, intent.inbox_id, intent.result_id) != (job_id, verified.inbox_id, verified.result_id)
        ):
            raise ValueError("intent must be the open FINALIZE intent of this Job and candidate")
        result = self._unit.write(lambda tx: self._finalize(tx, job_id, verified, intent), report=report)
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            if isinstance(result.intended, FinalizeExpectation):
                return FinalizeRolledBack(result.intended, result.sqlstate, result.cleanup)
            return FenceWriteRolledBack(job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _unknown(_expectation(result.intended, intent), result) from None
        if isinstance(result.value, FinalizeExpectation):
            return Finalized(job_id, result.cleanup)
        if isinstance(result.value, NoEffectClosed):
            return replace(result.value, cleanup=result.cleanup)
        return result.value

    def settle_terminal_pending(
        self, job_id: uuid.UUID, *, limit: int, report: UowCleanupReportSink | None = None
    ) -> HousekeepingOutcome:
        """Settle at most ``limit`` pending rows of a terminal Job, oldest first (``IF-7``). No business effect.

        Rows of a Job with a verified result become ``NOT_SELECTED``, others ``ALREADY_TERMINAL``; settled rows
        keep their code. Never retried here; raises as :meth:`finalize_one` does.
        """
        if type(limit) is not int or limit < 1:
            raise ValueError("limit must be a positive integer")
        result = self._unit.write(lambda tx: self._settle_terminal(tx, job_id, limit), report=report)
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            return HousekeepingRolledBack(result.intended.expected, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _unknown(result.intended.expected, result) from None
        batch = result.value
        return HousekeepingSettled(
            job_id, len(batch.expected.inbox_ids), batch.expected.rejection_code, batch.has_more, result.cleanup
        )

    def reject_candidate(self, job_id: uuid.UUID, rejected: Any) -> NoReturn:
        """Refused until GA-6 is decided. Touches no database and trusts no carried code."""
        raise RejectionProvenanceBlocked()

    def _finalize(
        self, tx: Transaction, job_id: uuid.UUID, verified: VerifiedV1Receipt, intent: FenceIntent
    ) -> FinalizeExpectation | NoEffectClosed | RejectedCandidate | Abandon[FinalizeOutcome]:
        def mismatch() -> RejectedCandidate:
            tighten_slot(tx, intent, UnresolvedReason.CONTRADICTION)  # committed: the intent cannot be honoured
            return RejectedCandidate(job_id)

        def no_effect(outcome: object) -> NoEffectClosed:
            return NoEffectClosed(job_id, outcome, close_slot(tx, intent, ClosedAs.NO_EFFECT))

        def broken(reason: str) -> SettlementInvariantBroken:
            return SettlementInvariantBroken(job_id, reason)

        job, slot, allocation, graph = self._lock_located(tx, job_id, fenced=True)
        if not matches(slot, intent, FenceState.OPEN, self._owner_instance):
            return Abandon(FenceLost(job_id))
        if verified.job_id != job_id:
            return mismatch()
        if job.status in _TERMINAL_STATUSES:
            if not self._terminal_graph_is_consistent(job, allocation, graph):
                raise broken("TERMINAL_GRAPH_INVALID")
            return no_effect(AlreadyTerminalNoop(job_id))
        if not self._running_graph_is_coherent(job, allocation, graph):
            raise broken("RUNNING_GRAPH_INVALID")
        if worker_is_held(tx, job.worker_id):  # the candidate and the allocation stay as they are
            return no_effect(SecurityHeld(job_id))

        row = tx.execute(_LOCK_CANDIDATE, {"inbox": verified.inbox_id, "job": job_id}).one_or_none()
        if row is None:
            return mismatch()
        if row.state != "PENDING":
            if row.state != "REJECTED" or row.rejection_code not in DEFINITIVE_REJECTION_CODES or row.result_id is None:
                raise broken("SETTLED_ROW_INVALID")
            return no_effect(AlreadyDecidedNoop(job_id, verified.inbox_id))
        if row.result_id is None:
            raise broken("PENDING_ROW_WITHOUT_RESULT_ID")
        if row.bound_attempt_id != graph.attempt_id or not row.received_at < graph.hard_deadline_at:
            return mismatch()

        evidence = self._read_evidence(job_id, bytes(row.original_envelope_raw), bytes(row.envelope_sha256))
        signed = evidence.payload
        locked = (
            row.result_id,
            row.bound_job_id,
            row.bound_attempt_id,
            job.worker_id,
            job.listing_id,
        )
        claimed = (
            uuid.UUID(signed.result_id),
            uuid.UUID(signed.job_id),
            uuid.UUID(signed.attempt_id),
            uuid.UUID(signed.worker_id),
            uuid.UUID(signed.listing_id),
        )
        carried = (
            verified.result_id,
            verified.job_id,
            verified.attempt_id,
            verified.worker_id,
            verified.listing_id,
        )
        if not (carried == locked == claimed):
            return mismatch()
        key_id = uuid.UUID(signed.key_id)
        if (
            verified.envelope_sha256 != bytes(row.envelope_sha256)
            or verified.key_id != key_id
            or verified.schema_version != signed.schema_version
            or verified.outcome != signed.outcome
            or verified.failure_reason != signed.failure_reason
            or verified.result_digest != signed.result_digest
            or verified.finished_at_wire != signed.finished_at
            or verified.payload_jcs_raw != evidence.payload_jcs_raw
            or verified.signature_raw != evidence.signature_raw
        ):
            return mismatch()
        # The signed key, never a current one; a retired key stays valid for what it signed.
        if tx.execute(_REGISTERED_KEY, {"key": key_id, "worker": job.worker_id}).first() is None:
            return mismatch()

        earlier = tx.execute(
            _EARLIER_PENDING,
            {"job": job_id, "deadline": graph.hard_deadline_at, "received": row.received_at, "inbox": verified.inbox_id},
        ).one_or_none()
        if earlier is not None:
            return no_effect(PrecedingPending(job_id, PendingCursor(earlier.received_at, earlier.id)))

        decision = self._decide(signed.outcome, signed.failure_reason)
        now = tx.execute(_CLOCK).scalar_one()  # one instant for every timestamp of this commit (GA-8/9)

        released = tx.execute(_RELEASE_COUNTER, {"listing": job.listing_id, "gpus": allocation.gpu_count}).first()
        if released is None:
            raise broken("COUNTER_MISMATCH")
        ended = {"job": job_id, "now": now, "status": decision.job_status, "reason": decision.job_failure_reason}
        for statement, parameters in (
            (_END_JOB, ended),
            (_RELEASE_ALLOCATION, {"job": job_id, "now": now}),
            (_ACCEPT_ROW, {"inbox": verified.inbox_id, "now": now}),
        ):
            if tx.execute(statement, parameters).first() is None:
                raise broken("WRITE_REFUSED")
        tx.execute(
            _INSERT_SIGNED_RESULT,
            {
                "inbox": verified.inbox_id,
                "worker": job.worker_id,
                "listing": job.listing_id,
                "key": key_id,
                "schema_version": signed.schema_version,
                "outcome": signed.outcome,
                "failure_reason": signed.failure_reason,
                "result_digest": signed.result_digest,
                "finished_at_wire": signed.finished_at,
                "payload_jcs_raw": evidence.payload_jcs_raw,
                "signature_raw": evidence.signature_raw,
                "now": now,
            },
        )
        category = decision.contribution_category
        tx.execute(_INSERT_CONTRIBUTION, {"job": job_id, "worker": job.worker_id, "category": category, "now": now})
        if category in _COUNTER_DELTAS:
            successes, faults = _COUNTER_DELTAS[category]
            tx.execute(
                _ADD_TO_AGGREGATE,
                {"worker": job.worker_id, "successes": successes, "faults": faults, "now": now},
            )
        closure = close_slot(tx, intent, ClosedAs.COMMITTED)  # last: the effects it attests are written
        return FinalizeExpectation(
            job_id, graph.attempt_id, verified.inbox_id, row.result_id, intent.operation_id, closure.intent.version
        )

    def _lock_job(self, tx: Transaction, job_id: uuid.UUID, listing_id: uuid.UUID) -> tuple[Any, Any, Any, Any]:
        """Global lock order: Listing, Job, attempt slot, allocation; Inbox, contribution and aggregate follow."""
        tx.execute(_LOCK_LISTING, {"listing": listing_id})
        job = tx.execute(_LOCK_JOB, {"job": job_id, "listing": listing_id}).one_or_none()
        if job is None:
            raise SettlementInvariantBroken(job_id, "JOB_NOT_FOUND")
        slot = tx.execute(LOCK_SLOT, {"job": job_id}).one_or_none()
        allocation = tx.execute(_LOCK_ALLOCATION, {"job": job_id}).one_or_none()
        return job, slot, allocation, tx.execute(_GRAPH, {"job": job_id}).one()

    def _running_graph_is_coherent(self, job: Any, allocation: Any, graph: Any) -> bool:
        return (
            job.status == "RUNNING"
            and graph.attempt_id is not None
            and allocation is not None
            and allocation.state == "ACTIVE"
            and allocation.gpu_count == job.requested_gpu_count
            and not (graph.has_signed or graph.has_contribution or graph.accepted_rows)
        )

    def _settle_terminal(self, tx: Transaction, job_id: uuid.UUID, limit: int) -> _Batch | Abandon[HousekeepingOutcome]:
        job, slot, allocation, graph = self._lock_located(tx, job_id, fenced=True)
        if job.status not in _TERMINAL_STATUSES:
            return Abandon(HousekeepingNotTerminal(job_id))
        if not self._terminal_graph_is_consistent(job, allocation, graph):
            raise SettlementInvariantBroken(job_id, "TERMINAL_GRAPH_INVALID")
        if slot is not None and not housekeeping_may_write(slot):
            return Abandon(HousekeepingDeferred(job_id, FenceState(slot.settlement_state)))
        if tx.execute(_UNIDENTIFIED_PENDING, {"job": job_id}).scalar_one():
            raise SettlementInvariantBroken(job_id, "PENDING_ROW_WITHOUT_RESULT_ID")
        rows = tx.execute(_LOCK_PENDING, {"job": job_id, "rows": limit + 1}).scalars().all()
        if not rows:
            return Abandon(HousekeepingNoWork(job_id))
        if worker_is_held(tx, job.worker_id):
            return Abandon(SecurityHeld(job_id))
        ids = list(rows[:limit])
        code = "NOT_SELECTED" if graph.has_signed else "ALREADY_TERMINAL"
        now = tx.execute(_CLOCK).scalar_one()
        if len(tx.execute(_SETTLE_PENDING, {"ids": ids, "code": code, "now": now}).all()) != len(ids):
            raise SettlementInvariantBroken(job_id, "WRITE_REFUSED")
        return _Batch(HousekeepingExpectation(job_id, tuple(ids), code), len(rows) > limit)

    def _decide(self, outcome: str, failure_reason: str | None) -> FinalizationDecision:
        decision = classify_verified_values(outcome, failure_reason)
        if type(decision) is not FinalizationDecision:
            raise TypeError("canonical classifier must return a FinalizationDecision")
        return decision

    def _terminal_graph_is_consistent(self, job: Any, allocation: Any, graph: Any) -> bool:
        """The whole terminal graph, identities and verdict included (``DEC-P2B-BATCH-CLOSEOUT-02`` C2).

        ``CANCELLED`` only follows ``QUEUED``, so it has no attempt (hence no Outbox or bound Inbox row), no
        allocation and no result effect. ``SYSTEM_FAULT`` has its released allocation and no result effect. Every
        other terminal Job has one accepted winner whose signed claim the Job and the contribution agree with.
        """
        scored = graph.has_signed or graph.has_contribution or graph.accepted_rows
        if job.status == "CANCELLED":
            return graph.attempt_id is None and allocation is None and not scored
        if (
            graph.attempt_id is None
            or allocation is None
            or allocation.state != "RELEASED"
            or allocation.gpu_count != job.requested_gpu_count
        ):
            return False
        if job.status == "FAILED" and job.failure_reason == "SYSTEM_FAULT":
            return not scored
        if not (graph.has_signed and graph.has_contribution and graph.accepted_rows == 1 and graph.winner_matches):
            return False
        if (graph.signed_attempt_id, graph.signed_worker_id, graph.signed_listing_id, graph.contribution_worker_id) != (
            graph.attempt_id,
            job.worker_id,
            job.listing_id,
            job.worker_id,
        ):
            return False
        expected = self._decide(graph.signed_outcome, graph.signed_failure_reason)
        # The original category: a later correction changes only the effective one.
        return (job.status, job.failure_reason, graph.initial_category) == (
            expected.job_status,
            expected.job_failure_reason,
            expected.contribution_category,
        )

    def _read_evidence(self, job_id: uuid.UUID, raw: bytes, sha256: bytes) -> _SignedEvidence:
        """Strictly re-parse the locked bytes. A failure is an invariant fault with its category, never a verdict."""
        if hashlib.sha256(raw).digest() != sha256:
            raise SettlementInvariantBroken(job_id, "SIGNED_EVIDENCE_HASH_MISMATCH")
        try:
            payload = parse_signed_envelope_v1(raw, **self._limits).envelope.payload
            payload_jcs_raw, signature_raw = extract_signed_parts_v1(raw, **self._limits)
        except SignedV1WireError as error:
            category = error.code.value
        except Exception:  # noqa: BLE001 - any parser or extractor failure is the same fail-closed fault
            category = "EXTRACTOR_FAILURE"
        else:
            return _SignedEvidence(payload, payload_jcs_raw, signature_raw)
        # Raised outside ``except``: a library error can hold the input.
        raise SettlementInvariantBroken(job_id, f"SIGNED_EVIDENCE_{category}")


def _expectation(intended: object, intent: FenceIntent) -> SettlementExpectation:
    """What a lost ``T2`` COMMIT answer was to make durable."""
    if isinstance(intended, FinalizeExpectation):
        return intended
    if isinstance(intended, NoEffectClosed):
        return ClosureExpectation(intended.closure)
    return IntentExpectation(intent)


def _unknown(expected: SettlementExpectation, result: CommitUnknown[Any]) -> CommitOutcomeUnknown:
    error = CommitOutcomeUnknown(expected, result.sqlstate)
    error.uow_cleanup = result.cleanup  # type: ignore[attr-defined]
    return error
