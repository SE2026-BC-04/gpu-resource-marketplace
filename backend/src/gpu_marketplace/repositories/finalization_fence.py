"""Gate B settlement fence on the finalization port: intent, acknowledgement and tightening (``B-IF-07B``).

Contract: ``database-design.md`` 11.1.2 and ``TV2_GATE_B_FENCE_LEDGER_V03_DELTA.md`` sections 2 and 3. The slot is
the Job's ``execution_attempts`` row, locked after Listing and Job and before the allocation. Every call is one unit
of work with its own one-shot cleanup ``report``. No call retries, no edge is driven by time or restart, and no call
leaves ``UNRESOLVED``.

**Incident fence.** ``T1`` opens nothing for a held Worker (``SecurityHeld``). Acknowledgement, ``ROLLED_BACK``
closure and tightening move only the slot: they take no Worker lock and are not fenced.

**Trust residual.** The database login is shared, so ``owner_instance`` separates conforming processes only. An
acknowledgement that finds the slot already moved on is accepted only for one this instance actually sent.

**Evidence of sent acknowledgements** lives in memory, bounded by :class:`IssuedAcknowledgements`; a restart has none.
"""

from __future__ import annotations

import threading
import uuid
from typing import Any

from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.finalization_contract import (
    DEFINITIVE_REJECTION_CODES,
    AlreadyDecidedNoop,
    AlreadyTerminalNoop,
    ClosedAs,
    ClosedFence,
    ClosureExpectation,
    CommitOutcomeUnknown,
    FenceAcknowledged,
    FenceAcknowledgementDeferred,
    FenceContradiction,
    FenceHeld,
    FenceIntent,
    FenceLost,
    FenceMarked,
    FenceReport,
    FenceSnapshot,
    FenceState,
    FenceWriteRolledBack,
    IntentAlreadyClosed,
    IntentAlreadyOpen,
    IntentExpectation,
    IntentOpened,
    IntentOutcome,
    IntentRolledBack,
    OperationIdReused,
    RejectedCandidate,
    RejectionProvenanceBlocked,
    SecurityHeld,
    SettlementInvariantBroken,
    SettlementKind,
    UnresolvedReason,
)
from gpu_marketplace.repositories.unit_of_work import Abandon, Abandoned, CommitRolledBack, CommitUnknown, Transaction
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

_COLUMNS = (
    "attempt_id, settlement_state, settlement_version, settlement_operation_id, settlement_kind, "
    "settlement_inbox_id, settlement_result_id, settlement_rejection_code, settlement_owner_instance, "
    "settlement_closed_as, settlement_unresolved_reason, settlement_recovery_log"
)
LOCK_SLOT = text(f"SELECT {_COLUMNS} FROM execution_attempts WHERE job_id = :job FOR UPDATE")  # noqa: S608
_READ_SLOT = text(f"SELECT {_COLUMNS} FROM execution_attempts WHERE job_id = :job")  # noqa: S608
_OPEN = text(
    "UPDATE execution_attempts SET settlement_state = 'OPEN', settlement_version = settlement_version + 1, "
    "settlement_operation_id = :operation, settlement_kind = :kind, settlement_inbox_id = :inbox, "
    "settlement_result_id = :result, settlement_rejection_code = NULL, settlement_opened_at = clock_timestamp(), "
    "settlement_owner_instance = :owner, settlement_closed_as = NULL, settlement_unresolved_reason = NULL "
    "WHERE job_id = :job AND settlement_state = 'IDLE' AND settlement_version = :version RETURNING settlement_version"
)
# One compare-and-set on identity, version and state; it keeps the identity and, unless given, the closure.
_MOVE = text(
    "UPDATE execution_attempts SET settlement_state = :target, settlement_version = settlement_version + 1, "
    "settlement_closed_as = COALESCE(CAST(:closed AS varchar), settlement_closed_as), "
    "settlement_unresolved_reason = :reason "
    "WHERE job_id = :job AND settlement_operation_id = :operation AND settlement_version = :version "
    "AND settlement_state = ANY(:sources) RETURNING settlement_version"
)
# The startup read: one statement over every slot that is not ``IDLE``.
_FINISHED = (
    "a.settlement_state = 'CLOSED' AND a.settlement_closed_as = 'COMMITTED' "
    "AND a.settlement_kind IN ('FINALIZE', 'FALLBACK')"
)
_REPORT = text(
    "SELECT count(*) FILTER (WHERE a.settlement_state = 'OPEN'), "  # noqa: S608
    f"count(*) FILTER (WHERE a.settlement_state = 'CLOSED' AND NOT ({_FINISHED})), "
    "count(*) FILTER (WHERE a.settlement_state = 'UNRESOLVED'), "
    f"count(*) FILTER (WHERE {_FINISHED}), "
    "COALESCE(sum(al.gpu_count) FILTER (WHERE al.state = 'ACTIVE'), 0) "
    "FROM execution_attempts a LEFT JOIN allocations al ON al.job_id = a.job_id "
    "WHERE a.settlement_state <> 'IDLE'"
)
_LOCATE_JOB = text("SELECT listing_id, worker_id FROM jobs WHERE id = :job")
_ROW = text(
    "SELECT result_id, bound_attempt_id, received_at, state, rejection_code FROM result_inbox "
    "WHERE id = :inbox AND bound_job_id = :job FOR UPDATE"
)


def _move(
    tx: Transaction,
    intent: FenceIntent,
    version: int,
    sources: list[str],
    target: str,
    *,
    closed: str | None = None,
    reason: str | None = None,
) -> int | None:
    return tx.execute(
        _MOVE,
        {
            "job": intent.job_id,
            "operation": intent.operation_id,
            "version": version,
            "sources": sources,
            "target": target,
            "closed": closed,
            "reason": reason,
        },
    ).scalar_one_or_none()


def close_slot(tx: Transaction, intent: FenceIntent, closed_as: ClosedAs) -> ClosedFence:
    """``OPEN`` to ``CLOSED`` inside the caller's transaction. A lost slot aborts that whole transaction."""
    version = _move(tx, intent, intent.version, ["OPEN"], "CLOSED", closed=closed_as.value)
    if version is None:
        raise SettlementInvariantBroken(intent.job_id, "FENCE_CLOSURE_REFUSED")
    return ClosedFence(intent, closed_as, version)


def tighten_slot(tx: Transaction, intent: FenceIntent, reason: UnresolvedReason) -> None:
    if _move(tx, intent, intent.version, ["OPEN"], "UNRESOLVED", reason=reason.value) is None:
        raise SettlementInvariantBroken(intent.job_id, "FENCE_TIGHTENING_REFUSED")


def _identity(slot: Any) -> tuple[Any, ...]:
    return (
        slot.attempt_id,
        slot.settlement_operation_id,
        slot.settlement_kind,
        slot.settlement_inbox_id,
        slot.settlement_result_id,
        slot.settlement_rejection_code,
    )


def _expected(intent: FenceIntent) -> tuple[Any, ...]:
    return (
        intent.attempt_id,
        intent.operation_id,
        intent.kind.value,
        intent.inbox_id,
        intent.result_id,
        intent.rejection_code,
    )


def matches(slot: Any, intent: FenceIntent, state: FenceState, owner: uuid.UUID) -> bool:
    return (
        slot is not None
        and slot.settlement_state == state.value
        and slot.settlement_version == intent.version
        and slot.settlement_owner_instance == owner
        and _identity(slot) == _expected(intent)
    )


def housekeeping_may_write(slot: Any) -> bool:
    """``IDLE``, or a finished terminal closure, which needs no acknowledgement."""
    if slot.settlement_state == "IDLE":
        return True
    return (
        slot.settlement_state == "CLOSED"
        and slot.settlement_closed_as == "COMMITTED"
        and slot.settlement_kind in ("FINALIZE", "FALLBACK")
    )


_Sent = tuple[uuid.UUID, int]  # operation id and closure version


class IssuedAcknowledgements:
    """The acknowledgements this process may still recognise as its own, at most ``capacity`` of them.

    One is unanswered from just before its ``COMMIT`` can be sent until an answer is positively known, and answered
    afterwards. Room is made only by dropping the oldest answered one, whose later repeat is then ``FenceLost``. An
    unanswered one is never dropped, so a set full of them refuses a new send. Nothing here is durable.
    """

    def __init__(self, capacity: int) -> None:
        if type(capacity) is not int or capacity < 1:
            raise ValueError("acknowledgement_capacity must be a positive integer")
        self._capacity = capacity
        self._lock = threading.Lock()
        self._unanswered: dict[_Sent, object] = {}  # the token of the latest send
        self._answered: dict[_Sent, None] = {}  # insertion order: oldest first

    def __len__(self) -> int:
        with self._lock:
            return len(self._unanswered) + len(self._answered)

    def knows(self, key: _Sent) -> bool:
        with self._lock:
            return key in self._unanswered or key in self._answered

    def issue(self, key: _Sent) -> object | None:
        """Record a send that is about to commit and return its token; ``None`` when there is no room for it."""
        with self._lock:
            held = key in self._unanswered or key in self._answered
            if not held and len(self._unanswered) + len(self._answered) >= self._capacity:
                if not self._answered:
                    return None
                del self._answered[next(iter(self._answered))]
            self._answered.pop(key, None)
            token = self._unanswered[key] = object()
            return token

    def acknowledged(self, key: _Sent) -> None:
        """The send is positively known to have been applied."""
        with self._lock:
            if self._unanswered.pop(key, None) is not None or key in self._answered:
                self._answered.pop(key, None)
                self._answered[key] = None

    def withdraw(self, key: _Sent, token: object) -> None:
        """The ``COMMIT`` of the send ``token`` is proven rolled back. A newer send of the key stays."""
        with self._lock:
            if self._unanswered.get(key) is token:
                del self._unanswered[key]

    def void(self, key: _Sent) -> None:
        """The slot is ``UNRESOLVED`` or under recovery: this closure is never acknowledged or asked about again."""
        with self._lock:
            self._unanswered.pop(key, None)
            self._answered.pop(key, None)


class SettlementFenceMixin:
    """Fence calls of ``FinalizationRepository``, which supplies the unit of work, the lock and the graph checks."""

    _unit: Any

    def _init_fence(self, owner_instance: uuid.UUID, acknowledgement_capacity: int) -> None:
        if type(owner_instance) is not uuid.UUID:
            raise TypeError("owner_instance must be a UUID chosen by this process")
        self._owner_instance = owner_instance
        self._acknowledgements = IssuedAcknowledgements(acknowledgement_capacity)

    def open_intent(
        self,
        job_id: uuid.UUID,
        kind: SettlementKind,
        operation_id: uuid.UUID,
        *,
        inbox_id: uuid.UUID | None = None,
        result_id: uuid.UUID | None = None,
        report: UowCleanupReportSink | None = None,
    ) -> IntentOutcome:
        """``T1``: make the intent durable before any settlement effect. It writes no business row.

        Raises :class:`CommitOutcomeUnknown` with an ``IntentExpectation``: read the slot with :meth:`read_fence`;
        anything but ``OPEN`` with this id means abandoning the id and never sending its ``T2``.
        """
        if type(kind) is not SettlementKind or type(operation_id) is not uuid.UUID:
            raise TypeError("kind and operation_id are required and typed")
        if kind is SettlementKind.REJECT:
            raise RejectionProvenanceBlocked()  # GA-6: no durable rejection, so no intent to reject
        named = (inbox_id is not None, result_id is not None)
        if named != ((True, True) if kind is SettlementKind.FINALIZE else (False, False)):
            raise ValueError("FINALIZE names a candidate and FALLBACK names none")
        result = self._unit.write(
            lambda tx: self._open(tx, job_id, kind, operation_id, inbox_id, result_id), report=report
        )
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            return IntentRolledBack(job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _lost(IntentExpectation(result.intended), result) from None
        return IntentOpened(result.value, result.cleanup)

    def _open(
        self,
        tx: Transaction,
        job_id: uuid.UUID,
        kind: SettlementKind,
        operation_id: uuid.UUID,
        inbox_id: uuid.UUID | None,
        result_id: uuid.UUID | None,
    ) -> FenceIntent | Abandon[IntentOutcome]:
        job, slot, allocation, graph = self._lock_located(tx, job_id, fenced=True)
        if slot is not None:
            same_id = slot.settlement_operation_id == operation_id
            same = same_id and (slot.settlement_kind, slot.settlement_inbox_id, slot.settlement_result_id) == (
                kind.value,
                inbox_id,
                result_id,
            )
            if same_id and not same:
                return Abandon(OperationIdReused(job_id))
            if not housekeeping_may_write(slot):  # a finished terminal closure holds nothing
                if same and slot.settlement_state == "OPEN" and slot.settlement_owner_instance == self._owner_instance:
                    held = FenceIntent(
                        job_id, slot.attempt_id, operation_id, kind, inbox_id, result_id, None, slot.settlement_version
                    )
                    return Abandon(IntentAlreadyOpen(held))
                return Abandon(FenceHeld(job_id, FenceState(slot.settlement_state)))
            if same:
                return Abandon(IntentAlreadyClosed(job_id, ClosedAs(slot.settlement_closed_as)))
        if job.status in ("COMPLETED", "FAILED", "CANCELLED"):
            if not self._terminal_graph_is_consistent(job, allocation, graph):
                raise SettlementInvariantBroken(job_id, "TERMINAL_GRAPH_INVALID")
            return Abandon(AlreadyTerminalNoop(job_id))
        if kind is SettlementKind.FALLBACK and job.status != "RUNNING":
            raise SettlementInvariantBroken(job_id, "JOB_NOT_ALLOCATED")
        if slot is None or not self._running_graph_is_coherent(job, allocation, graph):
            raise SettlementInvariantBroken(job_id, "RUNNING_GRAPH_INVALID")
        # A terminal closure on a RUNNING Job cannot be true: open nothing over it.
        if slot.settlement_closed_as == "COMMITTED" and slot.settlement_kind != "REJECT":
            raise SettlementInvariantBroken(job_id, "FENCE_CLOSURE_CONTRADICTION")
        if worker_is_held(tx, job.worker_id):
            return Abandon(SecurityHeld(job_id))
        if kind is SettlementKind.FINALIZE:
            row = tx.execute(_ROW, {"inbox": inbox_id, "job": job_id}).one_or_none()
            if row is not None and row.state == "PENDING" and row.result_id is None:
                raise SettlementInvariantBroken(job_id, "PENDING_ROW_WITHOUT_RESULT_ID")
            if (
                row is None
                or row.result_id != result_id
                or row.bound_attempt_id != slot.attempt_id
                or not row.received_at < graph.hard_deadline_at
            ):
                return Abandon(RejectedCandidate(job_id))
            if row.state != "PENDING":
                if row.state != "REJECTED" or row.rejection_code not in DEFINITIVE_REJECTION_CODES:
                    raise SettlementInvariantBroken(job_id, "SETTLED_ROW_INVALID")
                return Abandon(AlreadyDecidedNoop(job_id, inbox_id))
        version = tx.execute(
            _OPEN,
            {
                "job": job_id,
                "version": slot.settlement_version,
                "operation": operation_id,
                "kind": kind.value,
                "inbox": inbox_id,
                "result": result_id,
                "owner": self._owner_instance,
            },
        ).scalar_one_or_none()
        if version is None:
            raise SettlementInvariantBroken(job_id, "FENCE_OPEN_REFUSED")
        return FenceIntent(job_id, slot.attempt_id, operation_id, kind, inbox_id, result_id, None, version)

    def acknowledge(self, closure: ClosedFence, *, report: UowCleanupReportSink | None = None) -> Any:
        """``CLOSED`` to ``IDLE``, by the owner, only after it positively knows that exact closure.

        Returns ``FenceAcknowledged``, ``FenceContradiction`` (the slot was tightened), ``FenceHeld``,
        ``FenceLost``, ``FenceAcknowledgementDeferred`` (nothing written) or ``FenceWriteRolledBack``; raises
        :class:`CommitOutcomeUnknown` with a ``ClosureExpectation``, after which the same call must be repeated
        until it is answered.
        """
        if type(closure) is not ClosedFence:
            raise TypeError("closure must be the ClosedFence returned by the closing call")
        intent = closure.intent
        evidence, key = self._acknowledgements, (intent.operation_id, closure.version)
        sent: object | None = None  # the token of this call's own send
        final = False  # the slot shows that this closure can never be acknowledged

        def body(tx: Transaction) -> Any:
            nonlocal sent, final
            job, slot, allocation, graph = self._lock_located(tx, intent.job_id)
            if slot is None:
                raise SettlementInvariantBroken(intent.job_id, "ATTEMPT_MISSING")
            held = Abandon(FenceHeld(intent.job_id, FenceState(slot.settlement_state)))
            if any(r.get("operation_id") == str(intent.operation_id) for r in slot.settlement_recovery_log):
                final = True
                return held
            moved_on = slot.settlement_operation_id != intent.operation_id or (
                slot.settlement_state == "IDLE" and slot.settlement_version == closure.version + 1
            )
            if moved_on:
                known = evidence.knows(key)
                return Abandon(FenceAcknowledged(intent.job_id) if known else FenceLost(intent.job_id))
            final = slot.settlement_state == "UNRESOLVED"
            if (
                slot.settlement_state != "CLOSED"
                or slot.settlement_version != closure.version
                or slot.settlement_closed_as != closure.closed_as.value
                or slot.settlement_owner_instance != self._owner_instance
                or _identity(slot) != _expected(intent)
            ):
                return held
            coherent = self._closure_holds(tx, closure, job, allocation, graph)
            target, reason = ("IDLE", None) if coherent else ("UNRESOLVED", UnresolvedReason.CONTRADICTION.value)
            if _move(tx, intent, closure.version, ["CLOSED"], target, reason=reason) is None:
                raise SettlementInvariantBroken(intent.job_id, "FENCE_ACKNOWLEDGEMENT_REFUSED")
            if coherent:
                sent = evidence.issue(key)
                if sent is None:  # the move above is rolled back
                    return Abandon(FenceAcknowledgementDeferred(intent.job_id))
            return coherent

        result = self._unit.write(body, report=report)
        if isinstance(result, Abandoned):
            if isinstance(result.value, FenceAcknowledged):
                evidence.acknowledged(key)
            elif final:
                evidence.void(key)
            return result.value
        if isinstance(result, CommitRolledBack):
            if sent is not None:
                evidence.withdraw(key, sent)
            return FenceWriteRolledBack(intent.job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _lost(ClosureExpectation(closure), result) from None
        if not result.value:  # the tightening committed
            evidence.void(key)
            return FenceContradiction(intent.job_id, result.cleanup)
        evidence.acknowledged(key)
        return FenceAcknowledged(intent.job_id, result.cleanup)

    def _closure_holds(self, tx: Transaction, closure: ClosedFence, job: Any, allocation: Any, graph: Any) -> bool:
        """The effect predicates of ``closed_as``, rechecked under the locks."""
        intent = closure.intent
        row = None
        if intent.kind is SettlementKind.REJECT:
            row = tx.execute(_ROW, {"inbox": intent.inbox_id, "job": intent.job_id}).one_or_none()
        if closure.closed_as is ClosedAs.COMMITTED:
            if intent.kind is SettlementKind.REJECT:
                return row is not None and (row.state, row.rejection_code) == ("REJECTED", intent.rejection_code)
            return job.status != "RUNNING" and self._terminal_graph_is_consistent(job, allocation, graph)
        if intent.kind is SettlementKind.REJECT and (row is None or row.state != "PENDING"):
            return False
        return self._running_graph_is_coherent(job, allocation, graph)

    def close_rolled_back(self, intent: FenceIntent, *, report: UowCleanupReportSink | None = None) -> Any:
        """``OPEN`` to ``CLOSED`` ``ROLLED_BACK``. Call it only on positive proof: ``FinalizeRolledBack``, or an
        abandoned ``T2`` before any COMMIT was sent. ``DependencyUnavailable`` raised by this intent's own ``T2``
        unit of work, lock timeout included, is the latter: it is raised only before COMMIT. A lost or unknown
        COMMIT answer is not proof, and neither is a fault or timeout seen anywhere else.
        """

        def body(tx: Transaction) -> Any:
            _, slot, _, _ = self._lock_located(tx, intent.job_id)
            if not matches(slot, intent, FenceState.OPEN, self._owner_instance):
                return Abandon(FenceLost(intent.job_id))
            return close_slot(tx, intent, ClosedAs.ROLLED_BACK)

        result = self._unit.write(body, report=report)
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            return FenceWriteRolledBack(intent.job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _lost(ClosureExpectation(result.intended), result) from None
        return result.value

    def mark_unresolved(
        self, intent: FenceIntent, reason: UnresolvedReason, *, report: UowCleanupReportSink | None = None
    ) -> Any:
        """Tighten ``OPEN`` to ``UNRESOLVED`` by compare-and-set. Safety never depends on this succeeding."""
        if type(reason) is not UnresolvedReason:
            raise TypeError("reason must be an UnresolvedReason")

        def body(tx: Transaction) -> Any:
            self._lock_located(tx, intent.job_id)
            if _move(tx, intent, intent.version, ["OPEN"], "UNRESOLVED", reason=reason.value) is None:
                return Abandon(FenceLost(intent.job_id))
            return None

        result = self._unit.write(body, report=report)
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, CommitRolledBack):
            return FenceWriteRolledBack(intent.job_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            raise _lost(IntentExpectation(intent), result) from None
        return FenceMarked(intent.job_id, result.cleanup)

    def read_fence(self, job_id: uuid.UUID, *, report: UowCleanupReportSink | None = None) -> FenceSnapshot | None:
        """The slot in one read-only statement, without locks; ``None`` when the Job has no attempt."""
        row = self._unit.read(lambda tx: tx.execute(_READ_SLOT, {"job": job_id}).one_or_none(), report=report)
        if row is None:
            return None
        return FenceSnapshot(
            FenceState(row.settlement_state),
            row.settlement_version,
            row.settlement_operation_id,
            SettlementKind(row.settlement_kind) if row.settlement_kind else None,
            ClosedAs(row.settlement_closed_as) if row.settlement_closed_as else None,
            UnresolvedReason(row.settlement_unresolved_reason) if row.settlement_unresolved_reason else None,
            row.settlement_owner_instance,
        )

    def fence_report(self, *, report: UowCleanupReportSink | None = None) -> FenceReport:
        """The startup read. A failure raises, so settlement stays off; a non-zero count blocks no other Job."""
        row = self._unit.read(lambda tx: tx.execute(_REPORT).one(), report=report)
        return FenceReport(*(int(value) for value in row))

    def _lock_located(self, tx: Transaction, job_id: uuid.UUID, *, fenced: bool = False) -> tuple[Any, Any, Any, Any]:
        """Locate without a lock, then lock the rows.

        ``fenced`` is for the calls that can settle: the Worker lock comes before any row lock and the immutable
        ``worker_id`` locator is rechecked under the rows. Slot housekeeping takes no Worker lock.
        """
        located = tx.execute(_LOCATE_JOB, {"job": job_id}).one_or_none()
        if located is None:
            raise SettlementInvariantBroken(job_id, "JOB_NOT_FOUND")
        if fenced:
            lock_worker_shared(tx, located.worker_id)
        locked = self._lock_job(tx, job_id, located.listing_id)  # type: ignore[attr-defined]
        if fenced and locked[0].worker_id != located.worker_id:
            raise SettlementInvariantBroken(job_id, "WORKER_LOCATOR_CHANGED")
        return locked


def _lost(expected: Any, result: CommitUnknown[Any]) -> CommitOutcomeUnknown:
    error = CommitOutcomeUnknown(expected, result.sqlstate)
    error.uow_cleanup = result.cleanup  # type: ignore[attr-defined]
    return error
