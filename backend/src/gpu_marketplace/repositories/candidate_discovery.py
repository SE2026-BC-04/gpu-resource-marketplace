"""Candidate locator and discovery reads for finalization (TV2-P2B-13).

Implements ``iter_eligible_inbox`` (``P2B_UOW_INTERFACES.md`` B-IF-05) and
``list_pending_candidates`` / ``list_due_running_jobs`` (B-IF-07A sections 1 and 2, D-20)
over the shared unit of work, as the native Manager login. Nothing mounts or calls this
yet: B-IF-07A is ``PROPOSED_FOR_ACK`` and D-20 runtime activation stays held.

All three are unlocked, bounded, read-only **hints**:

* No row lock is taken. A returned item may be stale, and every decision is re-made by a
  write port under the Listing, Job, Allocation, Inbox lock order.
* Only identifiers and trusted timestamps are read; signed bytes are loaded separately by
  ``inbox_id`` (``trusted_verification_read.py``).
* ``bound`` and the cursor are arguments of one scan. Nothing is persisted, and neither an
  empty page nor ``has_more = False`` proves that no work is left.

``DependencyUnavailable`` and ``TransactionOwnershipLost`` of the unit of work propagate
unchanged; no batch is returned beside them and nothing is retried here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

Cursor = tuple[datetime, UUID]
"""``(received_at, inbox_id)`` for candidates, ``(hard_deadline_at, job_id)`` for due Jobs."""

_LOCATOR_COLUMNS = "i.id AS inbox_id, i.bound_job_id AS job_id, i.bound_attempt_id AS attempt_id, i.received_at"
_ON_TIME_INBOX = (
    "FROM result_inbox AS i "
    "JOIN execution_attempts AS a "
    "ON a.job_id = i.bound_job_id AND a.attempt_id = i.bound_attempt_id "
)
_AFTER_CANDIDATE = (
    "AND (CAST(:after_at AS timestamptz) IS NULL "
    "OR (i.received_at, i.id) > (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid))) "
    "ORDER BY i.received_at, i.id LIMIT :limit"
)

# B-IF-05: one Job; the contract names the row state and the deadline, not the Job status.
_JOB_CANDIDATES_SQL = text(
    f"SELECT {_LOCATOR_COLUMNS} {_ON_TIME_INBOX}"
    "WHERE i.bound_job_id = :job_id AND i.state = 'PENDING' AND i.received_at < a.hard_deadline_at "
    f"{_AFTER_CANDIDATE}"
)
# B-IF-07A section 1: across all Jobs; rows of a terminal Job are not returned.
_PENDING_CANDIDATES_SQL = text(
    f"SELECT {_LOCATOR_COLUMNS} {_ON_TIME_INBOX}"
    "JOIN jobs AS j ON j.id = i.bound_job_id "
    "WHERE j.status = 'RUNNING' AND i.state = 'PENDING' AND i.received_at < a.hard_deadline_at "
    f"{_AFTER_CANDIDATE}"
)
# B-IF-07A section 2: the database clock, not the caller's, says what is due.
_DUE_JOBS_SQL = text(
    "SELECT a.job_id, a.hard_deadline_at "
    "FROM jobs AS j JOIN execution_attempts AS a ON a.job_id = j.id "
    "WHERE j.status = 'RUNNING' AND clock_timestamp() >= a.hard_deadline_at "
    "AND (CAST(:after_at AS timestamptz) IS NULL "
    "OR (a.hard_deadline_at, a.job_id) > (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid))) "
    "ORDER BY a.hard_deadline_at, a.job_id LIMIT :limit"
)


@dataclass(frozen=True, slots=True)
class CandidateLocator:
    """One ``PENDING`` on-time Inbox row, without its bytes."""

    inbox_id: UUID
    job_id: UUID
    attempt_id: UUID
    received_at: datetime


@dataclass(frozen=True, slots=True)
class Batch:
    """One page of ``iter_eligible_inbox``.

    ``has_more`` forbids fallback. ``scanned_through`` is the key of the last candidate in
    this page, and ``None`` for an empty page.
    """

    candidates: tuple[CandidateLocator, ...]
    has_more: bool
    scanned_through: Cursor | None


@dataclass(frozen=True, slots=True)
class CandidateBatch:
    """One page across all Jobs. ``next_after`` is a page-fetch cursor only."""

    candidates: tuple[CandidateLocator, ...]
    has_more: bool
    next_after: Cursor | None


@dataclass(frozen=True, slots=True)
class DueJob:
    job_id: UUID
    hard_deadline_at: datetime


@dataclass(frozen=True, slots=True)
class DueBatch:
    """One page of due ``RUNNING`` Jobs. ``next_after`` is a page-fetch cursor only."""

    jobs: tuple[DueJob, ...]
    has_more: bool
    next_after: Cursor | None


class PostgresCandidateDiscovery:
    """Each read is one short read-only Manager unit of work.

    ``sessions`` must connect as the native Manager login. The two timeouts and every
    ``bound`` belong to the runtime budget; nothing here has a default.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def iter_eligible_inbox(self, job_id: UUID, cursor: Cursor | None, bound: int) -> Batch:
        """The Job's ``PENDING`` on-time rows after ``cursor``, in ``(received_at, id)`` order."""
        if type(job_id) is not UUID:
            raise TypeError("job_id must be a uuid.UUID")
        parameters = {"job_id": job_id, **_page_parameters(cursor, bound)}
        rows, has_more = self._page(_JOB_CANDIDATES_SQL, parameters, bound)
        candidates = tuple(map(_locator, rows))
        return Batch(candidates, has_more, _candidate_key(candidates[-1]) if candidates else None)

    def list_pending_candidates(self, after: Cursor | None, bound: int) -> CandidateBatch:
        """``PENDING`` on-time rows of ``RUNNING`` Jobs after ``after``, across all Jobs."""
        rows, has_more = self._page(_PENDING_CANDIDATES_SQL, _page_parameters(after, bound), bound)
        candidates = tuple(map(_locator, rows))
        return CandidateBatch(candidates, has_more, _candidate_key(candidates[-1]) if has_more else None)

    def list_due_running_jobs(self, after: Cursor | None, bound: int) -> DueBatch:
        """``RUNNING`` Jobs at or past their hard deadline after ``after``."""
        rows, has_more = self._page(_DUE_JOBS_SQL, _page_parameters(after, bound), bound)
        jobs = tuple(DueJob(row.job_id, row.hard_deadline_at) for row in rows)
        return DueBatch(jobs, has_more, (jobs[-1].hard_deadline_at, jobs[-1].job_id) if has_more else None)

    def _page(
        self, statement: TextClause, parameters: Mapping[str, Any], bound: int
    ) -> tuple[list[Any], bool]:
        rows = self._unit.read(lambda transaction: transaction.execute(statement, parameters).all())
        # One row beyond the bound was asked for; it only says that the page is not the end.
        return list(rows[:bound]), len(rows) > bound


def _page_parameters(after: Cursor | None, bound: int) -> dict[str, Any]:
    if type(bound) is not int:
        raise TypeError("bound must be an int")
    if bound < 1:
        raise ValueError("bound must be positive")
    if after is None:
        return {"after_at": None, "after_id": None, "limit": bound + 1}
    if type(after) is not tuple or len(after) != 2 or not isinstance(after[0], datetime) or type(after[1]) is not UUID:
        raise TypeError("a cursor must be a (datetime, uuid.UUID) pair")
    if after[0].utcoffset() is None:
        raise ValueError("a cursor timestamp must carry a time zone")
    return {"after_at": after[0], "after_id": after[1], "limit": bound + 1}


def _locator(row: Any) -> CandidateLocator:
    return CandidateLocator(row.inbox_id, row.job_id, row.attempt_id, row.received_at)


def _candidate_key(candidate: CandidateLocator) -> Cursor:
    return (candidate.received_at, candidate.inbox_id)
