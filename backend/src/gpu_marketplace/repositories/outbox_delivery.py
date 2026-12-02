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

Settlement. Every transition is fenced by ``state = 'CLAIMED'``, ``lease_owner`` and
``lease_version``; zero rows is :class:`StaleClaimNoop`. Lease expiry is not part of the fence,
so an owner nobody took over from may still record what happened. A retry that would fall at or
beyond the hard deadline, or whose Job is no longer ``RUNNING``, is recorded ``EXHAUSTED``.
Choosing the decision and the backoff delay from a transport observation belongs to the caller.

Only ``execution_outbox`` is locked or written: a ``202`` acknowledgement terminalizes nothing, a
retry creates no Attempt or Allocation and Listing status is not consulted. The missing-receipt
repair of an ``ACKED`` row (``B-IF-06R``, D-19) is not implemented.

Owner, lease length and scan bound have no defaults. ``clock_sql`` is the T-D1 test seam
(``P2B_TEST_MATRIX.md``): a trusted SQL expression, ``clock_timestamp()`` everywhere but tests.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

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

_OWNER_MAX_LENGTH = 128  # execution_outbox.lease_owner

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


@dataclass(frozen=True, slots=True)
class FencedClaim:
    """A committed lease, detached from any Session. ``lease_version`` is the fencing token."""

    event_id: uuid.UUID
    attempt_id: uuid.UUID
    owner: str
    lease_version: int
    delivery_attempts: int
    lease_until: datetime
    payload_json: str = field(repr=False)
    cleanup: Cleanup = Cleanup.CLEAN

    def payload(self) -> dict[str, Any]:
        """A fresh copy of the stored dispatch body. The wire serialization is the caller's."""
        return json.loads(self.payload_json)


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
class FencedUpdated:
    """The settlement committed and left the row in ``state``."""

    state: str
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class StaleClaimNoop:
    """The claim no longer holds the row. Nothing was written."""


@dataclass(frozen=True, slots=True)
class SettlementRolledBack:
    """PostgreSQL proved the COMMIT failed: the row is still as the claim left it."""

    event_id: uuid.UUID
    sqlstate: str
    cleanup: Cleanup


@dataclass(frozen=True, slots=True)
class CommitOutcomeUnknown:
    """The settlement may or may not be durable. Never resend it; the lease decides."""

    event_id: uuid.UUID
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
        clock_sql: str = "clock_timestamp()",
    ) -> None:
        if not isinstance(owner, str) or not owner.strip() or len(owner) > _OWNER_MAX_LENGTH:
            raise ValueError(f"owner must be 1 to {_OWNER_MAX_LENGTH} characters")
        if not isinstance(lease, timedelta) or lease <= timedelta(0):
            raise ValueError("lease must be a positive timedelta")
        if type(scan_limit) is not int or scan_limit < 1:
            raise ValueError("scan_limit must be a positive integer")
        self._unit = unit_of_work
        self._owner = owner
        self._lease = lease
        self._scan_limit = scan_limit
        self._lock_due = text(
            "SELECT event_id, attempt_id FROM execution_outbox "
            f"WHERE (state = 'PENDING' AND next_retry_at <= (SELECT {clock_sql})) "
            f"OR (state = 'CLAIMED' AND lease_until <= (SELECT {clock_sql})) "
            "ORDER BY next_retry_at, event_id LIMIT 1 FOR UPDATE SKIP LOCKED"
        )
        # Run after the Outbox row is locked, so the instant and the Job state are current.
        # The Job and the attempt are read, never locked.
        self._dispatch_facts = text(
            f"SELECT {clock_sql} AS now, j.status AS job_status, a.hard_deadline_at "
            "FROM execution_attempts AS a JOIN jobs AS j ON j.id = a.job_id "
            "WHERE a.attempt_id = :attempt_id"
        )

    def claim_one(self) -> FencedClaim | None:
        """Lease the next dispatchable row and return it once the lease is committed.

        ``None`` means this call has nothing to send. Raises :class:`ClaimCommitUnknown` or
        ``DependencyUnavailable``; either way no row may be dispatched from this call.
        """
        result = self._unit.write(self._claim_body)
        if isinstance(result, CommitUnknown):
            raise ClaimCommitUnknown(sqlstate=result.sqlstate, cleanup=result.cleanup)
        if isinstance(result, CommitRolledBack):
            error = DependencyUnavailable(sqlstate=result.sqlstate)
            error.uow_cleanup = result.cleanup
            raise error
        if isinstance(result, Abandoned) or result.value is None:
            return None
        return replace(result.value, cleanup=result.cleanup)

    def settle(self, claim: FencedClaim, decision: SettlementDecision) -> SettlementResult:
        """Record ``decision`` for ``claim`` if it still holds the row. Never retried here."""
        if not isinstance(decision, SettlementDecision):
            raise TypeError("decision must be Acknowledged, RetryAfter or Exhausted")
        fence = {"event_id": claim.event_id, "owner": claim.owner, "version": claim.lease_version}

        def body(tx: Transaction) -> str | Abandon[None]:
            held = tx.execute(_LOCK_FENCED, fence).one_or_none()
            if held is None:
                return Abandon(None)
            facts = tx.execute(self._dispatch_facts, {"attempt_id": held.attempt_id}).one()
            parameters: dict[str, Any] = {**fence, "now": facts.now}
            statement = _ACK if isinstance(decision, Acknowledged) else _EXHAUST
            if isinstance(decision, RetryAfter):
                next_retry_at = facts.now + decision.delay
                if _may_dispatch(facts.job_status, next_retry_at, facts.hard_deadline_at):
                    statement = _RETRY
                    parameters["next_retry_at"] = next_retry_at
            return tx.execute(statement, parameters).scalar_one()

        result = self._unit.write(body)
        if isinstance(result, Abandoned):
            return StaleClaimNoop()
        if isinstance(result, CommitRolledBack):
            return SettlementRolledBack(claim.event_id, result.sqlstate, result.cleanup)
        if isinstance(result, CommitUnknown):
            return CommitOutcomeUnknown(claim.event_id, result.sqlstate, result.cleanup)
        return FencedUpdated(result.value, result.cleanup)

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
            row = tx.execute(
                _CLAIM,
                {
                    "event_id": due.event_id,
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
                payload_json=row.payload_json,
            )
        # Suppressions must commit; a scan that wrote nothing has nothing to commit.
        return None if suppressed else Abandon(None)


def _may_dispatch(job_status: str, at: datetime, hard_deadline_at: datetime) -> bool:
    """ADR-005: dispatch only a ``RUNNING`` Job, strictly before its hard deadline."""
    return job_status == "RUNNING" and at < hard_deadline_at
