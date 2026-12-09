"""Normal Outbox delivery transactions, ``TX-OUTBOX-CLAIM/ACK/RETRY`` (TV2-P2B-11).

The PostgreSQL side of the Manager's Outbox ports on the shared unit of work. Each call is one
synchronous Manager transaction, so :meth:`OutboxDelivery.claim_one` returns only after its
COMMIT and nothing is locked while the caller performs HTTP.

Claim (``P2B_UOW_INTERFACES.md`` B-IF-06). One row that is ``PENDING`` and due, or ``CLAIMED``
with an expired lease, is locked with ``SKIP LOCKED`` and leased under a higher
``lease_version``. ``ACKED`` and ``EXHAUSTED`` rows are never selected. The Job status and the
attempt's hard deadline are read without locking them (``database-design.md`` section 11.1): a
due row whose Job is no longer ``RUNNING``, or whose ``hard_deadline_at`` has been reached
(ADR-005), is written ``EXHAUSTED`` instead of being handed out. ``scan_limit`` bounds how many
rows one claim examines.

Split claim and incident fence (``DEC-P2A-OUTBOX-FENCE-OWNERSHIP-01``, ``TV3_INCIDENT_FENCE_DELTA.md``
3.3). :meth:`OutboxDelivery.locate_due` returns unlocked hints in ``(next_retry_at, event_id)`` order,
leaving held Workers out; :meth:`OutboxDelivery.claim_candidate` decides one hint in its own
transaction: Worker lock shared, that exact row with ``SKIP LOCKED``, binding and due recheck, then the
fence before any write. A held Worker gets no claim and no suppression. The caller owns the loop, the
cursor and the budget; each call takes its own report sink. ``claim_one`` is **not fenced**: it stays
only until the Manager has switched to these two operations. Settlement is outside the fence.

Settlement. Every transition is fenced by ``state = 'CLAIMED'``, ``lease_owner`` and
``lease_version``; zero rows is :class:`StaleClaimNoop`. Lease expiry is not part of the fence,
so an owner nobody took over from may still record what happened. A retry that would fall at or
beyond the hard deadline, or whose Job is no longer ``RUNNING``, is recorded ``EXHAUSTED``.
Choosing the decision and the backoff delay from a transport observation belongs to the caller.

The accepted settlement port returns ``None``. :func:`settlement_operation` is the owner adapter:
it hands every typed outcome, with the identity of the request, to one required consumer inside
the worker operation, so a cancelled waiter cannot lose it.

The deadline and Job facts are checked at claim time. A claim carries ``claimed_at`` and
``hard_deadline_at`` so that the caller can check again before sending; a Job may still
terminalize, or the deadline pass, between that check and the send. Delivery is at least once
(ADR-003) and a repeated event has no second business effect.

Cleanup reporting (``DEC-P2A-DB-OWNERSHIP-01``). ``report`` is the one-shot sink that
``ManagerResourceAdmission.submit_db`` passes first to its operation. The adapter only hands it to
the unit of work, which alone attests the release: :meth:`OutboxDelivery.claim_one` is such an
operation as it stands, and :func:`reported_settlement_operation` is the settlement one. A failure
before the unit of work, such as a ``decide`` that raises, publishes nothing, so the admission
owner fails closed. The ``cleanup`` fields and :class:`ClaimCleanupFault` stay diagnostic.

Only ``execution_outbox`` is locked or written: a ``202`` acknowledgement terminalizes nothing, a
retry creates no Attempt or Allocation and Listing status is not consulted. The missing-receipt
repair of an ``ACKED`` row (``B-IF-06R``, D-19) is not implemented.

Owner, lease length and scan bound have no defaults. Time is PostgreSQL's timezone-aware
``clock_timestamp()``. ``test_clock`` is the T-D1 test seam (``P2B_TEST_MATRIX.md``): only a
:class:`FixedTestClock` built in code replaces it, never text from input or configuration.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, TypeVar

from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Cleanup,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

_OWNER_MAX_LENGTH = 128  # execution_outbox.lease_owner
_LOCK_NOT_AVAILABLE = "55P03"


class _WorkerLockUnavailable(Exception):
    """The Worker advisory lock alone was unavailable; cleanup is attached by the UoW."""


_Observation = TypeVar("_Observation")

_FENCE = (
    "event_id = :event_id AND state = 'CLAIMED' "
    "AND lease_owner = :owner AND lease_version = :version"
)

_LOCK_FENCED = text(f"SELECT attempt_id FROM execution_outbox WHERE {_FENCE} FOR UPDATE")

_SUPPRESS = text(
    "UPDATE execution_outbox SET state = 'EXHAUSTED', lease_owner = NULL, lease_until = NULL, "
    "updated_at = :now WHERE event_id = :event_id"
)

_CLAIM = text(
    "UPDATE execution_outbox SET state = 'CLAIMED', lease_owner = :owner, "
    "lease_until = :lease_until, lease_version = lease_version + 1, updated_at = :now "
    "WHERE event_id = :event_id "
    "RETURNING event_id, attempt_id, lease_owner, lease_version, delivery_attempts, lease_until, "
    "CAST(dispatch_payload AS text) AS payload_json"
)

_ACK = text(
    "UPDATE execution_outbox SET state = 'ACKED', acked_at = :now, lease_owner = NULL, "
    f"lease_until = NULL, updated_at = :now WHERE {_FENCE} RETURNING state"
)

_RETRY = text(
    "UPDATE execution_outbox SET state = 'PENDING', delivery_attempts = delivery_attempts + 1, "
    "next_retry_at = :next_retry_at, lease_owner = NULL, lease_until = NULL, updated_at = :now "
    f"WHERE {_FENCE} RETURNING state"
)

_EXHAUST = text(
    "UPDATE execution_outbox SET state = 'EXHAUSTED', delivery_attempts = delivery_attempts + 1, "
    f"lease_owner = NULL, lease_until = NULL, updated_at = :now WHERE {_FENCE} RETURNING state"
)


class ClaimCommitUnknown(Exception):
    """The claim may or may not be durable. No handle is returned and nothing may be sent.

    Recovery is the lease: a claim that did commit is taken over after it expires.
    """

    def __init__(self, *, sqlstate: str | None, cleanup: Cleanup) -> None:
        super().__init__("outbox claim outcome is unknown")
        self.sqlstate = sqlstate
        self.uow_cleanup = cleanup


class ClaimCleanupFault(Exception):
    """A claim call that hands out nothing committed, but its release was not clean.

    There is no handle to carry the evidence, so it is raised for the owner of the call.
    """

    def __init__(self, *, cleanup: Cleanup) -> None:
        super().__init__("outbox claim cleanup is not clean")
        self.uow_cleanup = cleanup


class ClaimIdentityMismatch(Exception):
    """The claim names an attempt that its Outbox row does not carry.

    Raised before any write and instead of an outcome, so nothing is attributed to either attempt.
    """

    def __init__(
        self, *, event_id: uuid.UUID, claimed_attempt_id: uuid.UUID, held_attempt_id: uuid.UUID
    ) -> None:
        super().__init__("outbox claim does not match the attempt of its row")
        self.event_id = event_id
        self.claimed_attempt_id = claimed_attempt_id
        self.held_attempt_id = held_attempt_id


class _ReportAcceptance:
    """Notice a sink that raises. The unit of work only logs that, so the split operations check it.

    ``sink`` is what the unit of work gets; :meth:`require` refuses the answer of a call whose
    cleanup report was not taken over.
    """

    def __init__(self, report: UowCleanupReportSink | None) -> None:
        self._report = report
        self._refused = False
        self.sink = None if report is None else self._publish

    def _publish(self, report: Any, /) -> None:
        try:
            self._report(report)
        except Exception:
            self._refused = True
            raise  # logged by the unit of work, which never lets it replace an outcome

    def require(self) -> None:
        if self._refused:
            raise ClaimCleanupFault(cleanup=Cleanup.UNRESOLVED) from None


@dataclass(frozen=True, slots=True)
class FixedTestClock:
    """T-D1: a fixed, timezone-aware instant that stands in for the database clock in tests."""

    instant: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.instant, datetime) or self.instant.utcoffset() is None:
            raise ValueError("instant must be a timezone-aware datetime")


@dataclass(frozen=True, slots=True)
class FencedClaim:
    """A committed lease, detached from any Session. ``lease_version`` is the fencing token.

    ``claimed_at`` and ``lease_until`` come from the database clock. ``payload_json`` is only the
    stored representation: producing the canonical request bytes is the sender's job.
    ``cleanup`` is diagnostic and is not proof that the connection was released.
    """

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    lease_version: int
    delivery_attempts: int
    lease_until: datetime
    claimed_at: datetime
    hard_deadline_at: datetime
    payload_json: str = field(repr=False)
    cleanup: Cleanup = Cleanup.CLEAN

    def payload(self) -> dict[str, Any]:
        """A fresh copy of the stored dispatch body. The wire serialization is the caller's."""
        return json.loads(self.payload_json)


@dataclass(frozen=True, slots=True)
class DueEventCursor:
    """The keyset position of one Outbox row. Callers only keep it and hand it back."""

    next_retry_at: datetime
    event_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class DueEvent:
    """An unlocked hint. It authorizes nothing: :meth:`OutboxDelivery.claim_candidate` decides again."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    job_id: uuid.UUID
    worker_id: uuid.UUID
    next_retry_at: datetime

    @property
    def cursor(self) -> DueEventCursor:
        return DueEventCursor(self.next_retry_at, self.event_id)


@dataclass(frozen=True, slots=True)
class DueEventBatch:
    """One page of hints after ``starting_cursor``, without wrapping.

    ``exhausted_prefix`` says that at that read no further due row of an unheld Worker followed the page.
    """

    candidates: tuple[DueEvent, ...]
    starting_cursor: DueEventCursor | None
    exhausted_prefix: bool

    @property
    def last_inspected_cursor(self) -> DueEventCursor | None:
        return self.candidates[-1].cursor if self.candidates else None

    def cursor_after(self, inspected_count: int) -> DueEventCursor | None:
        """Advance only through inspected hints; keep the old cursor on zero work."""
        if type(inspected_count) is not int or not 0 <= inspected_count <= len(self.candidates):
            raise ValueError("inspected_count must be within the page")
        if inspected_count == 0:
            return self.starting_cursor
        return self.candidates[inspected_count - 1].cursor


class ClaimSkipReason(StrEnum):
    SECURITY_HOLD = "SECURITY_HOLD"  # the Worker is held: nothing was written; do not retry in a loop, alert
    NOT_DUE_OR_TAKEN = "NOT_DUE_OR_TAKEN"  # no longer claimable by this hint, or the Worker lock was busy
    SUPPRESSED = "SUPPRESSED"  # the row was committed EXHAUSTED: it may no longer be sent


@dataclass(frozen=True, slots=True)
class ClaimSkipped:
    """This hint gave no claim. Nothing may be sent for it."""

    reason: ClaimSkipReason


@dataclass(frozen=True, slots=True)
class Acknowledged:
    """The dispatch was accepted (``202``). This is a delivery fact, never a Job result."""


@dataclass(frozen=True, slots=True)
class RetryAfter:
    """Send the same event again ``delay`` after the instant this failure is recorded."""

    delay: timedelta

    def __post_init__(self) -> None:
        if not isinstance(self.delay, timedelta) or self.delay <= timedelta(0):
            raise ValueError("delay must be a positive timedelta")


@dataclass(frozen=True, slots=True)
class Exhausted:
    """Stop dispatching this event: the caller classified the failure as not retryable."""


SettlementDecision = Acknowledged | RetryAfter | Exhausted


@dataclass(frozen=True, slots=True)
class SettlementRequest:
    """Which lease was being settled, and with what decision (retry delay included)."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    lease_version: int
    decision: SettlementDecision


@dataclass(frozen=True, slots=True)
class IntendedWrite:
    """The row change the transaction issued. ``next_retry_at`` is set only for ``PENDING``."""

    state: str
    recorded_at: datetime
    next_retry_at: datetime | None


@dataclass(frozen=True, slots=True)
class FencedUpdated:
    """The settlement committed and left the row in ``state``."""

    request: SettlementRequest
    state: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class StaleClaimNoop:
    """The claim no longer holds the row. Nothing was written; this is expected."""

    request: SettlementRequest


@dataclass(frozen=True, slots=True)
class SettlementRolledBack:
    """PostgreSQL proved the COMMIT failed: the row is still as the claim left it."""

    request: SettlementRequest
    intended: IntendedWrite
    sqlstate: str
    cleanup: Cleanup


@dataclass(frozen=True, slots=True)
class CommitOutcomeUnknown:
    """The settlement may or may not be durable. Never resend it; the lease decides."""

    request: SettlementRequest
    intended: IntendedWrite
    sqlstate: str | None
    cleanup: Cleanup


SettlementResult = FencedUpdated | StaleClaimNoop | SettlementRolledBack | CommitOutcomeUnknown


class OutboxDelivery:
    """Claims and settles Outbox rows for one lease owner.

    ``unit_of_work`` must run as the Manager identity. :meth:`claim_one` and :meth:`settle` are
    complete blocking transactions, to be submitted whole to the bounded executor. A failed
    begin or statement raises ``DependencyUnavailable`` from the unit of work.
    """

    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        owner: str,
        lease: timedelta,
        scan_limit: int,
        test_clock: FixedTestClock | None = None,
    ) -> None:
        if not isinstance(owner, str) or not owner.strip() or len(owner) > _OWNER_MAX_LENGTH:
            raise ValueError(f"owner must be 1 to {_OWNER_MAX_LENGTH} characters")
        if not isinstance(lease, timedelta) or lease <= timedelta(0):
            raise ValueError("lease must be a positive timedelta")
        if type(scan_limit) is not int or scan_limit < 1:
            raise ValueError("scan_limit must be a positive integer")
        if test_clock is not None and type(test_clock) is not FixedTestClock:
            raise ValueError("test_clock must be a FixedTestClock")
        clock_sql = "clock_timestamp()" if test_clock is None else "CAST(:test_now AS timestamptz)"
        clock_values = {} if test_clock is None else {"test_now": test_clock.instant}
        self._unit = unit_of_work
        self._owner = owner
        self._lease = lease
        self._scan_limit = scan_limit
        due = (
            f"((o.state = 'PENDING' AND o.next_retry_at <= (SELECT {clock_sql})) "
            f"OR (o.state = 'CLAIMED' AND o.lease_until <= (SELECT {clock_sql})))"
        )
        self._lock_due = text(
            f"SELECT o.event_id, o.attempt_id FROM execution_outbox AS o WHERE {due} "
            "ORDER BY o.next_retry_at, o.event_id LIMIT 1 FOR UPDATE SKIP LOCKED"
        ).bindparams(**clock_values)
        self._lock_hinted = text(
            f"SELECT o.attempt_id FROM execution_outbox AS o WHERE o.event_id = :event_id AND {due} "
            "FOR UPDATE SKIP LOCKED"
        ).bindparams(**clock_values)
        hints = (
            "SELECT o.event_id, o.attempt_id, a.job_id, j.worker_id, o.next_retry_at "
            "FROM execution_outbox AS o "
            "JOIN execution_attempts AS a ON a.attempt_id = o.attempt_id "
            "JOIN jobs AS j ON j.id = a.job_id "
            "JOIN workers AS w ON w.id = j.worker_id "
            f"WHERE {due} AND w.security_hold IS FALSE "
        )
        ordered = "ORDER BY o.next_retry_at, o.event_id LIMIT :limit"
        self._hints_first = text(hints + ordered).bindparams(**clock_values)
        self._hints_after = text(
            hints + "AND (o.next_retry_at, o.event_id) > (:after_at, :after_id) " + ordered
        ).bindparams(**clock_values)
        # Run after the Outbox row is locked, so the instant and the Job state are current.
        # The Job and the attempt are read, never locked.
        self._dispatch_facts = text(
            f"SELECT {clock_sql} AS now, j.status AS job_status, a.hard_deadline_at, a.job_id, j.worker_id "
            "FROM execution_attempts AS a JOIN jobs AS j ON j.id = a.job_id "
            "WHERE a.attempt_id = :attempt_id"
        ).bindparams(**clock_values)

    def claim_one(self, report: UowCleanupReportSink | None = None) -> FencedClaim | None:
        """Lease the next dispatchable row and return it once the lease is committed.

        ``None`` means this call has nothing to send. Raises :class:`ClaimCommitUnknown`,
        :class:`ClaimCleanupFault` or ``DependencyUnavailable``; either way no row may be
        dispatched from this call.
        """
        result = self._unit.write(self._claim_body, report=report)
        _require_committed_claim(result)
        if isinstance(result, Abandoned):
            return None
        if result.value is None:
            if result.cleanup is not Cleanup.CLEAN:
                raise ClaimCleanupFault(cleanup=result.cleanup)
            return None
        return replace(result.value, cleanup=result.cleanup)

    def locate_due(
        self,
        report: UowCleanupReportSink | None = None,
        *,
        after: DueEventCursor | None,
        bound: int,
    ) -> DueEventBatch:
        """At most ``bound`` due hints of unheld Workers after ``after``, in one read-only unit of work.

        No row or Worker is locked, so a hint may be stale and an uncommitted hold is not seen.
        Held rows are filtered in the query, so they never fill a page; the scan cost grows with
        their number and only ``statement_timeout`` caps it. Raises ``DependencyUnavailable``, or
        :class:`ClaimCleanupFault` when the sink does not accept the report.
        """
        if after is not None and type(after) is not DueEventCursor:
            raise ValueError("after must be a DueEventCursor or None")
        if type(bound) is not int or bound < 1:
            raise ValueError("bound must be a positive integer")
        statement = self._hints_first if after is None else self._hints_after
        parameters: dict[str, Any] = {"limit": bound + 1}  # the extra row only says that more follow
        if after is not None:
            parameters |= {"after_at": after.next_retry_at, "after_id": after.event_id}

        def scan(tx: Transaction) -> DueEventBatch:
            rows = tx.execute(statement, parameters).all()
            candidates = tuple(
                DueEvent(row.event_id, row.attempt_id, row.job_id, row.worker_id, row.next_retry_at)
                for row in rows[:bound]
            )
            return DueEventBatch(candidates, after, len(rows) <= bound)

        acceptance = _ReportAcceptance(report)
        batch = self._unit.read(scan, report=acceptance.sink)
        acceptance.require()
        return batch

    def claim_candidate(
        self, candidate: DueEvent, report: UowCleanupReportSink | None = None
    ) -> FencedClaim | ClaimSkipped:
        """Claim or suppress exactly the hinted row, once its COMMIT is known.

        A :class:`FencedClaim` is the only answer that allows a send. A Worker lock that cannot be
        had within ``lock_timeout_ms`` writes nothing and is ``NOT_DUE_OR_TAKEN``. Raises as
        :meth:`claim_one` does, and :class:`ClaimCleanupFault` also when the sink does not accept
        the report; this call retries nothing.
        """
        if type(candidate) is not DueEvent:
            raise TypeError("candidate must be a DueEvent of locate_due")
        acceptance = _ReportAcceptance(report)
        try:
            result = self._unit.write(
                lambda tx: self._claim_candidate_body(tx, candidate), report=acceptance.sink
            )
        except _WorkerLockUnavailable as error:
            acceptance.require()
            cleanup = getattr(error, "uow_cleanup", Cleanup.UNRESOLVED)
            if cleanup is not Cleanup.CLEAN:
                raise ClaimCleanupFault(cleanup=cleanup) from None
            return ClaimSkipped(ClaimSkipReason.NOT_DUE_OR_TAKEN)
        _require_committed_claim(result)
        acceptance.require()
        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result.value, FencedClaim):
            return replace(result.value, cleanup=result.cleanup)
        if result.cleanup is not Cleanup.CLEAN:  # a committed suppression has no handle to carry it
            raise ClaimCleanupFault(cleanup=result.cleanup)
        return result.value

    def settle(
        self,
        claim: FencedClaim,
        decision: SettlementDecision,
        *,
        report: UowCleanupReportSink | None = None,
    ) -> SettlementResult:
        """Record ``decision`` for ``claim`` if it still holds the row. Never retried here.

        Raises :class:`ClaimIdentityMismatch` when the held row carries another attempt.
        """
        if not isinstance(decision, SettlementDecision):
            raise TypeError("decision must be Acknowledged, RetryAfter or Exhausted")
        request = SettlementRequest(
            claim.event_id, claim.attempt_id, claim.owner, claim.lease_version, decision
        )
        fence = {"event_id": claim.event_id, "owner": claim.owner, "version": claim.lease_version}

        def body(tx: Transaction) -> IntendedWrite | Abandon[None]:
            held = tx.execute(_LOCK_FENCED, fence).one_or_none()
            if held is None:
                return Abandon(None)
            if held.attempt_id != claim.attempt_id:
                raise ClaimIdentityMismatch(
                    event_id=claim.event_id,
                    claimed_attempt_id=claim.attempt_id,
                    held_attempt_id=held.attempt_id,
                )
            facts = tx.execute(self._dispatch_facts, {"attempt_id": held.attempt_id}).one()
            parameters: dict[str, Any] = {**fence, "now": facts.now}
            statement = _ACK if isinstance(decision, Acknowledged) else _EXHAUST
            if isinstance(decision, RetryAfter):
                next_retry_at = facts.now + decision.delay
                if _may_dispatch(facts.job_status, next_retry_at, facts.hard_deadline_at):
                    statement = _RETRY
                    parameters["next_retry_at"] = next_retry_at
            state = tx.execute(statement, parameters).scalar_one()
            return IntendedWrite(state, facts.now, parameters.get("next_retry_at"))

        result = self._unit.write(body, report=report)
        if isinstance(result, Abandoned):
            return StaleClaimNoop(request)
        if isinstance(result, CommitRolledBack):
            return SettlementRolledBack(request, result.intended, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            return CommitOutcomeUnknown(request, result.intended, result.sqlstate, result.cleanup)
        return FencedUpdated(request, result.value.state, result.cleanup)

    def _claim_body(self, tx: Transaction) -> FencedClaim | Abandon[None] | None:
        suppressed = False
        for _ in range(self._scan_limit):
            due = tx.execute(self._lock_due).one_or_none()
            if due is None:
                break
            facts = tx.execute(self._dispatch_facts, {"attempt_id": due.attempt_id}).one()
            if not _may_dispatch(facts.job_status, facts.now, facts.hard_deadline_at):
                tx.execute(_SUPPRESS, {"event_id": due.event_id, "now": facts.now})
                suppressed = True
                continue
            return self._lease_row(tx, due.event_id, facts)
        # Suppressions must commit; a scan that wrote nothing has nothing to commit.
        return None if suppressed else Abandon(None)

    def _claim_candidate_body(
        self, tx: Transaction, candidate: DueEvent
    ) -> FencedClaim | ClaimSkipped | Abandon[ClaimSkipped]:
        not_due = Abandon(ClaimSkipped(ClaimSkipReason.NOT_DUE_OR_TAKEN))
        try:
            lock_worker_shared(tx, candidate.worker_id)  # before any row lock
        except DependencyUnavailable as error:
            if error.sqlstate != _LOCK_NOT_AVAILABLE:
                raise
            raise _WorkerLockUnavailable() from None
        row = tx.execute(self._lock_hinted, {"event_id": candidate.event_id}).one_or_none()
        if row is None or row.attempt_id != candidate.attempt_id:
            return not_due
        facts = tx.execute(self._dispatch_facts, {"attempt_id": row.attempt_id}).one()
        if (facts.job_id, facts.worker_id) != (candidate.job_id, candidate.worker_id):
            return not_due  # the lock held may not be the lock of this Job's Worker
        if worker_is_held(tx, facts.worker_id):
            return Abandon(ClaimSkipped(ClaimSkipReason.SECURITY_HOLD))
        if not _may_dispatch(facts.job_status, facts.now, facts.hard_deadline_at):
            tx.execute(_SUPPRESS, {"event_id": candidate.event_id, "now": facts.now})
            return ClaimSkipped(ClaimSkipReason.SUPPRESSED)
        return self._lease_row(tx, candidate.event_id, facts)

    def _lease_row(self, tx: Transaction, event_id: uuid.UUID, facts: Any) -> FencedClaim:
        row = tx.execute(
            _CLAIM,
            {
                "event_id": event_id,
                "owner": self._owner,
                "now": facts.now,
                "lease_until": facts.now + self._lease,
            },
        ).one()
        return FencedClaim(
            event_id=row.event_id,
            attempt_id=row.attempt_id,
            owner=row.lease_owner,
            lease_version=row.lease_version,
            delivery_attempts=row.delivery_attempts,
            lease_until=row.lease_until,
            claimed_at=facts.now,
            hard_deadline_at=facts.hard_deadline_at,
            payload_json=row.payload_json,
        )


def _require_committed_claim(result: Any) -> None:
    """Raise unless a claim transaction either committed or was rolled back on purpose."""
    if isinstance(result, CommitUnknown):
        raise ClaimCommitUnknown(sqlstate=result.sqlstate, cleanup=result.cleanup)
    if isinstance(result, CommitRolledBack):
        error = DependencyUnavailable(sqlstate=result.sqlstate)
        error.uow_cleanup = result.cleanup
        raise error


def settlement_operation(
    delivery: OutboxDelivery,
    *,
    decide: Callable[[FencedClaim, _Observation], SettlementDecision],
    consume: Callable[[SettlementResult], None],
) -> Callable[[FencedClaim, _Observation], None]:
    """The blocking operation behind the accepted ``Settle`` port, which returns ``None``.

    ``decide`` maps a transport observation to a decision. ``consume`` receives the typed outcome
    exactly once, on the worker, whether or not anything still awaits the call. If it raises, the
    exception carries ``outbox_outcome`` and nothing is settled again. Both belong to the caller.
    """
    managed = reported_settlement_operation(delivery, decide=decide, consume=consume)

    def operation(claim: FencedClaim, observation: _Observation) -> None:
        managed(None, claim, observation)

    return operation


def reported_settlement_operation(
    delivery: OutboxDelivery,
    *,
    decide: Callable[[FencedClaim, _Observation], SettlementDecision],
    consume: Callable[[SettlementResult], None],
) -> Callable[[UowCleanupReportSink | None, FencedClaim, _Observation], None]:
    """:func:`settlement_operation` as ``submit_db`` calls it, with the report sink first.

    The unit of work publishes the report before ``consume`` runs, so a consumer failure does not
    change what the admission owner releases.
    """
    if not callable(decide) or not callable(consume):
        raise TypeError("decide and consume must be callable")

    def operation(
        report: UowCleanupReportSink | None, claim: FencedClaim, observation: _Observation
    ) -> None:
        outcome = delivery.settle(claim, decide(claim, observation), report=report)
        try:
            consume(outcome)
        except BaseException as error:
            error.outbox_outcome = outcome  # type: ignore[attr-defined]
            raise

    return operation


def _may_dispatch(job_status: str, at: datetime, hard_deadline_at: datetime) -> bool:
    """ADR-005: dispatch only a ``RUNNING`` Job, strictly before its hard deadline."""
    return job_status == "RUNNING" and at < hard_deadline_at
