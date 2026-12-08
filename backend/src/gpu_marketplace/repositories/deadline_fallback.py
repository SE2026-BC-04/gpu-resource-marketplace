"""``TX-DEADLINE-FALLBACK`` and ``reconcile_settlement`` (TV2-P2B-15), isolated and unwired.

Contract: ``P2B_UOW_INTERFACES.md`` ``B-IF-07`` and ``B-IF-07A`` section 4, on the shared unit of work as
the native ``gpm_manager_app`` login with the R2 grants. Nothing imports this module at runtime.

* ``deadline_fallback(job_id, intent)`` is ``T2`` of the Gate B fence. It takes the open ``FALLBACK`` intent of
  ``FinalizationRepository.open_intent`` (composed with the same ``owner_instance``) and no proof, cursor or flag.
  Under the Listing, Job, attempt-slot and allocation locks it reads the committed graph, and commits the effects
  with the ``COMMITTED`` closure. An answer without a write closes ``NO_EFFECT``. ``fallback_hint`` is the
  unlocked read that keeps ``T1`` for work plainly due. A due ``RUNNING`` Job with no on-time ``PENDING`` receipt
  becomes ``FAILED/SYSTEM_FAULT`` with one allocation release and one counter decrement, and with no signed
  result, contribution or aggregate change. A receipt is on time iff its stored ``received_at`` is strictly
  before the attempt's ``hard_deadline_at``.
* Incident fence: the Worker lock comes first and the hold is read after the row locks. A held ``RUNNING`` Job
  closes the intent ``NO_EFFECT`` with ``SecurityHeld``. ``fallback_hint`` and ``reconcile_settlement`` are reads and
  are not fenced.
* A terminal Job is a no-op only when its whole graph is consistent (``DEC-P2B-BATCH-CLOSEOUT-02`` C2); a
  contradictory one is an invariant fault. A signed settlement is judged by TV5's one value-based mapping.
* ``reconcile_settlement(expected)`` is read-only and decides graph and slot from one statement, so one
  snapshot. It answers the graph class and what the owner may do with the slot; it never does it. Stored signed
  bytes are compared inside the database and never returned. Housekeeping batches are refused: no decision table
  exists for them. A lost closure or ``T1`` is read back by ``acknowledge`` and ``read_fence``.
* ``report`` is the optional owner-issued cleanup sink, forwarded unchanged to the unit of work.

**Gate B is not accepted.** No production caller may invoke the fallback, ``NotSettled`` permits no write,
nothing here re-drives, and no path leaves ``UNRESOLVED``: recovery is not enabled.

Every type a consumer sees comes from ``finalization_contract`` (``DEC-P2B-GATE-A-SCOPED-01`` IF-2,
``DEC-P2B-GATE-B-DIRECTION-01`` IF-1); only the classifiers and their snapshot stay here.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.jobs.reputation_policy import classify_verified_values
from gpu_marketplace.repositories.finalization_contract import (
    DEFINITIVE_REJECTION_CODES,
    HOUSEKEEPING_CODES,
    AlreadyTerminalNoop,
    ClosedAs,
    ClosedFence,
    ClosureExpectation,
    CommitOutcomeUnknown,
    ContinueCandidateScan,
    FallbackExpectation,
    FallbackOutcome,
    FallbackRolledBack,
    FenceAction,
    FencedReconciliation,
    FenceIntent,
    FenceLost,
    FenceState,
    FenceWriteRolledBack,
    FinalizeExpectation,
    GraphClass,
    HousekeepingExpectation,
    IntentExpectation,
    NoEffectClosed,
    NotSettled,
    NotYetDue,
    PendingCursor,
    Reconciliation,
    RejectExpectation,
    SecurityHeld,
    Settled,
    SettledOther,
    SettlementExpectation,
    SettlementInvariantBroken,
    SettlementKind,
    SettlementUnknown,
    SystemFaultFinalized,
    UnresolvedReason,
)
from gpu_marketplace.repositories.finalization_fence import LOCK_SLOT, close_slot, matches
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    Abandon,
    Abandoned,
    CommitRolledBack,
    CommitUnknown,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})

_LOCATE_JOB = text("SELECT listing_id, worker_id FROM jobs WHERE id = :job")
_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text("SELECT status, worker_id FROM jobs WHERE id = :job AND listing_id = :listing FOR UPDATE")
_LOCK_ALLOCATION = text("SELECT job_id FROM allocations WHERE job_id = :job FOR UPDATE")
# One statement, therefore one snapshot (B-IF-07A section 4). Explicit columns; stored bytes are never returned.
_SNAPSHOT = text(
    """
    SELECT j.status AS job_status, j.failure_reason AS job_failure_reason, j.requested_gpu_count,
           a.attempt_id, a.hard_deadline_at,
           a.settlement_state, a.settlement_version, a.settlement_operation_id, a.settlement_kind,
           a.settlement_inbox_id, a.settlement_result_id, a.settlement_closed_as, a.settlement_owner_instance,
           a.settlement_recovery_log,
           al.gpu_count AS allocation_gpu_count, al.state AS allocation_state,
           s.result_id AS signed_result_id, s.outcome AS signed_outcome,
           s.failure_reason AS signed_failure_reason,
           c.initial_category AS contribution_category,
           i.accepted_count, i.accepted_result_id, i.has_housekeeping_rejection,
           i.has_definitive_rejection, i.has_forbidden_row,
           (s.job_id IS NULL
            OR coalesce(s.attempt_id = a.attempt_id AND s.worker_id = j.worker_id
                        AND s.listing_id = j.listing_id AND c.worker_id = j.worker_id
                        AND EXISTS (SELECT 1 FROM result_inbox w
                                     WHERE w.bound_job_id = j.id AND w.state = 'ACCEPTED'
                                       AND w.result_id = s.result_id AND w.bound_attempt_id = s.attempt_id
                                       AND w.original_envelope_raw = s.original_envelope_raw), false))
               AS signed_graph_matches,
           p.id AS pending_inbox_id, p.received_at AS pending_received_at,
           e.id AS expected_inbox_id, e.result_id AS expected_result_id,
           e.bound_job_id AS expected_job_id, e.bound_attempt_id AS expected_attempt_id,
           e.state AS expected_state, e.rejection_code AS expected_rejection_code
      FROM jobs j
      LEFT JOIN execution_attempts a ON a.job_id = j.id
      LEFT JOIN allocations al ON al.job_id = j.id
      LEFT JOIN signed_results s ON s.job_id = j.id
      LEFT JOIN job_reputation_contributions c ON c.job_id = j.id
     CROSS JOIN LATERAL (
           SELECT count(*) FILTER (WHERE r.state = 'ACCEPTED') AS accepted_count,
                  (array_agg(r.result_id) FILTER (WHERE r.state = 'ACCEPTED'))[1] AS accepted_result_id,
                  coalesce(bool_or(r.rejection_code = ANY(CAST(:housekeeping AS text[]))), false)
                      AS has_housekeeping_rejection,
                  coalesce(bool_or(r.rejection_code = ANY(CAST(:definitive AS text[]))
                                   AND r.received_at < a.hard_deadline_at), false)
                      AS has_definitive_rejection,
                  coalesce(bool_or(r.result_id IS NULL
                                   AND (r.state IN ('PENDING', 'ACCEPTED')
                                        OR r.rejection_code = ANY(CAST(:definitive AS text[])))), false)
                      AS has_forbidden_row
             FROM result_inbox r
            WHERE r.bound_job_id = j.id
           ) i
      LEFT JOIN LATERAL (
           SELECT r.id, r.received_at
             FROM result_inbox r
            WHERE r.bound_job_id = j.id AND r.state = 'PENDING' AND r.received_at < a.hard_deadline_at
            ORDER BY r.received_at, r.id
            LIMIT 1
           ) p ON true
      LEFT JOIN result_inbox e ON e.id = CAST(:inbox AS uuid)
     WHERE j.id = :job
    """
)
_RELEASE_COUNTER = text(
    "UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count - :gpus "
    "WHERE id = :listing AND allocated_gpu_count >= :gpus RETURNING id"
)
_FAIL_JOB = text(
    "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = :now "
    "WHERE id = :job AND status = 'RUNNING' RETURNING id"
)
_RELEASE_ALLOCATION = text(
    "UPDATE allocations SET state = 'RELEASED', released_at = :now "
    "WHERE job_id = :job AND state = 'ACTIVE' RETURNING id"
)


class ExpectedRow(StrEnum):
    WIN = "E-WIN"
    PENDING = "E-PEND"
    DEFINITIVE = "E-DEF"
    HOUSEKEEPING = "E-HK"
    BAD = "E-BAD"


@dataclass(frozen=True, slots=True)
class InboxRowFacts:
    result_id: uuid.UUID | None
    bound_job_id: uuid.UUID | None
    bound_attempt_id: uuid.UUID | None
    state: str
    rejection_code: str | None


@dataclass(frozen=True, slots=True)
class SlotFacts:
    state: str
    version: int
    operation_id: uuid.UUID | None
    kind: str | None
    inbox_id: uuid.UUID | None
    result_id: uuid.UUID | None
    closed_as: str | None
    owner_instance: uuid.UUID | None
    recovered_operations: frozenset[str]


@dataclass(frozen=True, slots=True)
class SettlementSnapshot:
    """One Job's durable graph as of one statement. ``job_status`` is ``None`` for an unknown Job."""

    job_status: str | None
    job_failure_reason: str | None
    requested_gpu_count: int | None
    attempt_id: uuid.UUID | None
    hard_deadline_at: datetime | None
    allocation_gpu_count: int | None
    allocation_state: str | None
    signed_result_id: uuid.UUID | None
    signed_outcome: str | None
    signed_failure_reason: str | None
    contribution_category: str | None
    accepted_count: int
    accepted_result_id: uuid.UUID | None
    has_housekeeping_rejection: bool
    has_definitive_rejection: bool
    has_forbidden_row: bool
    first_pending_on_time: PendingCursor | None
    expected_row: InboxRowFacts | None
    # The signed result, accepted row and contribution agree with the Job's own identities and bytes.
    signed_graph_matches: bool
    slot: SlotFacts | None = None


_NO_JOB = SettlementSnapshot(
    job_status=None,
    job_failure_reason=None,
    requested_gpu_count=None,
    attempt_id=None,
    hard_deadline_at=None,
    allocation_gpu_count=None,
    allocation_state=None,
    signed_result_id=None,
    signed_outcome=None,
    signed_failure_reason=None,
    contribution_category=None,
    accepted_count=0,
    accepted_result_id=None,
    has_housekeeping_rejection=False,
    has_definitive_rejection=False,
    has_forbidden_row=False,
    first_pending_on_time=None,
    expected_row=None,
    signed_graph_matches=False,
)


def classify_graph(snapshot: SettlementSnapshot, attempt_id: uuid.UUID) -> GraphClass:
    """Exactly one of the four classes; anything not completely valid is ``G-INVALID``."""
    if (
        snapshot.job_status is None
        or snapshot.attempt_id is None
        or snapshot.attempt_id != attempt_id
        or snapshot.allocation_state is None
        or snapshot.allocation_gpu_count != snapshot.requested_gpu_count
        or snapshot.accepted_count > 1
        or snapshot.has_forbidden_row
    ):
        return GraphClass.INVALID
    signed = snapshot.signed_result_id is not None
    accepted = snapshot.accepted_count == 1
    untouched = not (signed or accepted or snapshot.contribution_category is not None)
    if snapshot.job_status == "RUNNING":
        if snapshot.allocation_state == "ACTIVE" and untouched and not snapshot.has_housekeeping_rejection:
            return GraphClass.RUNNING
        return GraphClass.INVALID
    if snapshot.allocation_state != "RELEASED":
        return GraphClass.INVALID
    if snapshot.job_status == "FAILED" and snapshot.job_failure_reason == "SYSTEM_FAULT":
        return GraphClass.FALLBACK if untouched else GraphClass.INVALID
    if (
        signed
        and accepted
        and snapshot.signed_result_id == snapshot.accepted_result_id
        and snapshot.signed_graph_matches
        and _is_scored_as_signed(snapshot)
    ):
        return GraphClass.FINALIZED
    return GraphClass.INVALID


def _is_scored_as_signed(snapshot: SettlementSnapshot) -> bool:
    """Job status, failure reason and original category are what the canonical mapping answers."""
    try:
        decision = classify_verified_values(snapshot.signed_outcome, snapshot.signed_failure_reason)
    except (TypeError, ValueError):
        return False
    return (snapshot.job_status, snapshot.job_failure_reason, snapshot.contribution_category) == (
        decision.job_status,
        decision.job_failure_reason,
        decision.contribution_category,
    )


def _terminal_graph_is_consistent(snapshot: SettlementSnapshot) -> bool:
    """``IF-6``, C2: ``CANCELLED`` only follows ``QUEUED``; every other end is a complete valid class."""
    if snapshot.job_status == "CANCELLED":
        return not (
            snapshot.attempt_id is not None
            or snapshot.allocation_state is not None
            or snapshot.signed_result_id is not None
            or snapshot.accepted_count
            or snapshot.contribution_category is not None
        )
    if snapshot.attempt_id is None:
        return False
    return classify_graph(snapshot, snapshot.attempt_id) in (GraphClass.FINALIZED, GraphClass.FALLBACK)


def classify_expected_row(
    facts: InboxRowFacts | None, expected: FinalizeExpectation | RejectExpectation
) -> ExpectedRow:
    if (
        facts is None
        or facts.result_id != expected.result_id
        or facts.bound_job_id != expected.job_id
        or facts.bound_attempt_id != expected.attempt_id
    ):
        return ExpectedRow.BAD
    if facts.state == "ACCEPTED":
        return ExpectedRow.WIN
    if facts.state == "PENDING":
        return ExpectedRow.PENDING
    if facts.rejection_code in DEFINITIVE_REJECTION_CODES:
        return ExpectedRow.DEFINITIVE
    if facts.rejection_code in HOUSEKEEPING_CODES:
        return ExpectedRow.HOUSEKEEPING
    return ExpectedRow.BAD


def _refuse_housekeeping(expected: SettlementExpectation) -> None:
    if isinstance(expected, HousekeepingExpectation):
        raise TypeError("a housekeeping batch is not reconciled by this port")
    if isinstance(expected, ClosureExpectation | IntentExpectation):
        raise TypeError("a lost closure is acknowledged and a lost opening is read with read_fence")


def fence_action(
    snapshot: SettlementSnapshot,
    expected: SettlementExpectation,
    answer: Reconciliation,
    owner_instance: uuid.UUID,
) -> FencedReconciliation:
    """``B-IF-07B``: what the owner of ``expected`` may do with the slot. Every unlisted state is ``HELD``."""
    held = FencedReconciliation(answer, FenceAction.HELD)
    slot = snapshot.slot
    if isinstance(expected, FallbackExpectation):
        kind, inbox_id, result_id, code = SettlementKind.FALLBACK, None, None, None
    else:
        kind = SettlementKind.REJECT if isinstance(expected, RejectExpectation) else SettlementKind.FINALIZE
        inbox_id, result_id = expected.inbox_id, expected.result_id
        code = expected.rejection_code if isinstance(expected, RejectExpectation) else None
    if (
        slot is None
        or snapshot.attempt_id != expected.attempt_id
        or str(expected.operation_id) in slot.recovered_operations
        or (slot.operation_id, slot.kind, slot.inbox_id, slot.result_id)
        != (expected.operation_id, kind.value, inbox_id, result_id)
        or slot.owner_instance != owner_instance
    ):
        return held
    if slot.state == FenceState.OPEN and slot.version == expected.version:
        graph = classify_graph(snapshot, expected.attempt_id)
        untouched = graph is GraphClass.RUNNING and (
            isinstance(expected, FallbackExpectation)
            or classify_expected_row(snapshot.expected_row, expected) is ExpectedRow.PENDING
        )
        reason = UnresolvedReason.COMMIT_UNKNOWN if untouched else UnresolvedReason.CONTRADICTION
        return FencedReconciliation(answer, FenceAction.TIGHTEN, reason=reason)
    if slot.state == FenceState.CLOSED and slot.version == expected.version + 1:
        if slot.closed_as == ClosedAs.COMMITTED and kind is not SettlementKind.REJECT and type(answer) is Settled:
            return FencedReconciliation(answer, FenceAction.FINISHED)
        intent = FenceIntent(
            expected.job_id,
            expected.attempt_id,
            expected.operation_id,
            kind,
            inbox_id,
            result_id,
            code,
            expected.version,
        )
        closure = ClosedFence(intent, ClosedAs(slot.closed_as), slot.version)
        return FencedReconciliation(answer, FenceAction.ACKNOWLEDGE, closure=closure)
    if slot.state == FenceState.IDLE and slot.version == expected.version + 2:
        return FencedReconciliation(answer, FenceAction.DONE)
    return held


def reconcile_snapshot(snapshot: SettlementSnapshot, expected: SettlementExpectation) -> Reconciliation:
    """The ``B-IF-07A`` section 4 decision table. Every unlisted combination is ``SettlementUnknown``."""
    _refuse_housekeeping(expected)
    graph = classify_graph(snapshot, expected.attempt_id)
    if graph is GraphClass.INVALID:
        return SettlementUnknown(graph)
    if isinstance(expected, FallbackExpectation):
        if graph is GraphClass.FALLBACK:
            return Settled(graph)
        return SettledOther(graph) if graph is GraphClass.FINALIZED else NotSettled(graph)
    facts = snapshot.expected_row
    row = classify_expected_row(facts, expected)
    if isinstance(expected, RejectExpectation):
        if row is ExpectedRow.DEFINITIVE and facts is not None and facts.rejection_code == expected.rejection_code:
            return Settled(graph)
    elif row is ExpectedRow.WIN and graph is GraphClass.FINALIZED:
        return Settled(graph)
    if graph is GraphClass.RUNNING:
        return NotSettled(graph) if row is ExpectedRow.PENDING else SettlementUnknown(graph)
    if row in (ExpectedRow.PENDING, ExpectedRow.HOUSEKEEPING):
        return SettledOther(graph)
    return SettlementUnknown(graph)


class PostgresDeadlineSettlement:
    """Manager-role adapter. Timeouts are required; their values belong to the runtime budget.

    ``clock_sql`` is the T-D1 test clock of ``P2B_TEST_MATRIX.md``: a trusted SQL expression that only
    test composition may pass. Production wiring never does.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        owner_instance: uuid.UUID,
        clock_sql: str = "clock_timestamp()",
    ) -> None:
        if type(owner_instance) is not uuid.UUID:
            raise TypeError("owner_instance must be a UUID chosen by this process")
        self._owner_instance = owner_instance
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        self._clock = text(f"SELECT {clock_sql}")

    def deadline_fallback(
        self, job_id: uuid.UUID, intent: FenceIntent, *, report: UowCleanupReportSink | None = None
    ) -> FallbackOutcome:
        """Run ``T2`` of one ``TX-DEADLINE-FALLBACK`` under the open ``intent``. Never retried here.

        Raises :class:`CommitOutcomeUnknown` after the Session is closed, :class:`SettlementInvariantBroken`
        after rollback (the slot stays ``OPEN``), and the unit of work's ``DependencyUnavailable``.
        """
        if type(intent) is not FenceIntent or intent.kind is not SettlementKind.FALLBACK or intent.job_id != job_id:
            raise ValueError("intent must be the open FALLBACK intent of this Job")
        result = self._unit.write(lambda tx: self._fall_back(tx, job_id, intent), report=report)
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            if isinstance(result.intended, SystemFaultFinalized):
                return FallbackRolledBack(job_id, intent.attempt_id, result.sqlstate, result.cleanup)
            return FenceWriteRolledBack(job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            expected: SettlementExpectation = (
                ClosureExpectation(result.intended.closure)
                if isinstance(result.intended, NoEffectClosed)
                else FallbackExpectation(job_id, intent.attempt_id, intent.operation_id, intent.version)
            )
            error = CommitOutcomeUnknown(expected, result.sqlstate)
            error.uow_cleanup = result.cleanup  # type: ignore[attr-defined]
            raise error from None
        return replace(result.value, cleanup=result.cleanup)

    def fallback_hint(
        self, job_id: uuid.UUID, *, report: UowCleanupReportSink | None = None
    ) -> AlreadyTerminalNoop | NotYetDue | ContinueCandidateScan | None:
        """An unlocked read before ``T1``. ``None`` means an intent is worth opening; it proves nothing else."""

        def read(tx: Transaction) -> AlreadyTerminalNoop | NotYetDue | ContinueCandidateScan | None:
            snapshot = _read_snapshot(tx, job_id, None)
            if snapshot.job_status in _TERMINAL_STATUSES:
                return AlreadyTerminalNoop(job_id) if _terminal_graph_is_consistent(snapshot) else None
            if snapshot.job_status != "RUNNING" or snapshot.hard_deadline_at is None:
                return None  # ``T1`` raises the caller or invariant fault under the locks
            if tx.execute(self._clock).scalar_one() < snapshot.hard_deadline_at:
                return NotYetDue(job_id, snapshot.hard_deadline_at)
            if snapshot.first_pending_on_time is not None:
                return ContinueCandidateScan(job_id, snapshot.first_pending_on_time)
            return None

        return self._unit.read(read, report=report)

    def reconcile_settlement(
        self, expected: SettlementExpectation, *, report: UowCleanupReportSink | None = None
    ) -> FencedReconciliation:
        """Classify graph and slot of ``expected``. A read failure raises; it is never ``NotSettled``."""
        _refuse_housekeeping(expected)
        inbox_id = None if isinstance(expected, FallbackExpectation) else expected.inbox_id
        snapshot = self._unit.read(lambda tx: _read_snapshot(tx, expected.job_id, inbox_id), report=report)
        return fence_action(snapshot, expected, reconcile_snapshot(snapshot, expected), self._owner_instance)

    def _fall_back(
        self, tx: Transaction, job_id: uuid.UUID, intent: FenceIntent
    ) -> SystemFaultFinalized | NoEffectClosed | Abandon[FallbackOutcome]:
        def no_effect(outcome: object) -> NoEffectClosed:
            return NoEffectClosed(job_id, outcome, close_slot(tx, intent, ClosedAs.NO_EFFECT))

        located = tx.execute(_LOCATE_JOB, {"job": job_id}).one_or_none()
        if located is None:
            raise SettlementInvariantBroken(job_id, "JOB_NOT_FOUND")
        listing_id = located.listing_id
        # Global lock order: Worker, Listing, Job, attempt slot, allocation. Inbox rows are only read: ingress and
        # finalization of this Job need the Job lock held here.
        lock_worker_shared(tx, located.worker_id)
        tx.execute(_LOCK_LISTING, {"listing": listing_id})
        job = tx.execute(_LOCK_JOB, {"job": job_id, "listing": listing_id}).one_or_none()
        if job is None:
            raise SettlementInvariantBroken(job_id, "JOB_NOT_FOUND")
        if job.worker_id != located.worker_id:
            raise SettlementInvariantBroken(job_id, "WORKER_LOCATOR_CHANGED")
        status = job.status
        if status != "RUNNING" and status not in _TERMINAL_STATUSES:
            raise SettlementInvariantBroken(job_id, "JOB_NOT_ALLOCATED")
        slot = tx.execute(LOCK_SLOT, {"job": job_id}).one_or_none()
        tx.execute(_LOCK_ALLOCATION, {"job": job_id})
        if not matches(slot, intent, FenceState.OPEN, self._owner_instance):
            return Abandon(FenceLost(job_id))
        snapshot = _read_snapshot(tx, job_id, None)
        if status in _TERMINAL_STATUSES:
            if not _terminal_graph_is_consistent(snapshot):
                raise SettlementInvariantBroken(job_id, "TERMINAL_GRAPH_INVALID")
            return no_effect(AlreadyTerminalNoop(job_id))
        attempt_id, deadline = snapshot.attempt_id, snapshot.hard_deadline_at
        if attempt_id is None or deadline is None:
            raise SettlementInvariantBroken(job_id, "GRAPH_INVALID")
        if worker_is_held(tx, job.worker_id):  # ahead of the clock: a hold is the answer before the deadline too
            return no_effect(SecurityHeld(job_id))
        now = tx.execute(self._clock).scalar_one()  # trusted time, read after the locks
        if now < deadline:
            return no_effect(NotYetDue(job_id, deadline))
        if classify_graph(snapshot, attempt_id) is not GraphClass.RUNNING:
            raise SettlementInvariantBroken(job_id, "GRAPH_INVALID")
        if snapshot.first_pending_on_time is not None:
            return no_effect(ContinueCandidateScan(job_id, snapshot.first_pending_on_time))
        released = {"listing": listing_id, "gpus": snapshot.allocation_gpu_count}
        if tx.execute(_RELEASE_COUNTER, released).first() is None:
            raise SettlementInvariantBroken(job_id, "COUNTER_MISMATCH")
        for statement in (_FAIL_JOB, _RELEASE_ALLOCATION):
            if tx.execute(statement, {"job": job_id, "now": now}).first() is None:
                raise SettlementInvariantBroken(job_id, "WRITE_REFUSED")
        close_slot(tx, intent, ClosedAs.COMMITTED)  # last: the effects it attests are written
        return SystemFaultFinalized(job_id, attempt_id, now, snapshot.has_definitive_rejection)


def _read_snapshot(tx: Transaction, job_id: uuid.UUID, inbox_id: uuid.UUID | None) -> SettlementSnapshot:
    row = tx.execute(
        _SNAPSHOT,
        {
            "job": job_id,
            "inbox": inbox_id,
            "definitive": sorted(DEFINITIVE_REJECTION_CODES),
            "housekeeping": sorted(HOUSEKEEPING_CODES),
        },
    ).one_or_none()
    if row is None:
        return _NO_JOB
    pending = None
    if row.pending_inbox_id is not None:
        pending = PendingCursor(row.pending_received_at, row.pending_inbox_id)
    expected = None
    if row.expected_inbox_id is not None:
        expected = InboxRowFacts(
            row.expected_result_id,
            row.expected_job_id,
            row.expected_attempt_id,
            row.expected_state,
            row.expected_rejection_code,
        )
    slot = None
    if row.attempt_id is not None:
        slot = SlotFacts(
            row.settlement_state,
            row.settlement_version,
            row.settlement_operation_id,
            row.settlement_kind,
            row.settlement_inbox_id,
            row.settlement_result_id,
            row.settlement_closed_as,
            row.settlement_owner_instance,
            frozenset(str(record.get("operation_id")) for record in row.settlement_recovery_log),
        )
    return SettlementSnapshot(
        slot=slot,
        job_status=row.job_status,
        job_failure_reason=row.job_failure_reason,
        requested_gpu_count=row.requested_gpu_count,
        attempt_id=row.attempt_id,
        hard_deadline_at=row.hard_deadline_at,
        allocation_gpu_count=row.allocation_gpu_count,
        allocation_state=row.allocation_state,
        signed_result_id=row.signed_result_id,
        signed_outcome=row.signed_outcome,
        signed_failure_reason=row.signed_failure_reason,
        contribution_category=row.contribution_category,
        accepted_count=row.accepted_count,
        accepted_result_id=row.accepted_result_id,
        has_housekeeping_rejection=row.has_housekeeping_rejection,
        has_definitive_rejection=row.has_definitive_rejection,
        has_forbidden_row=row.has_forbidden_row,
        first_pending_on_time=pending,
        expected_row=expected,
        signed_graph_matches=row.signed_graph_matches,
    )
