"""Candidate locator and discovery reads for finalization (TV2-P2B-13).

Implements ``iter_eligible_inbox`` (``P2B_UOW_INTERFACES.md`` B-IF-05),
``list_pending_candidates`` / ``list_due_running_jobs`` (B-IF-07A sections 1 and 2, D-20)
and ``list_terminal_pending_rows`` (``DEC-P2B-BATCH-CLOSEOUT-02`` A3) over the shared unit of
work, as the native Manager login. Nothing mounts or calls this yet: B-IF-07A is
``PROPOSED_FOR_ACK`` and D-20 runtime activation stays held.

The candidate cursor is the shared ``PendingCursor`` of ``finalization_contract.py``.

All four are unlocked, bounded, read-only **hints**:

* No row lock is taken. A returned item may be stale, and every decision is re-made by a
  write port under the Listing, Job, Allocation, Inbox lock order.
* Only identifiers and trusted timestamps are read; signed bytes are loaded separately by
  ``inbox_id`` (``trusted_verification_read.py``).
* ``bound`` and the cursor are arguments of one scan. Nothing is persisted, and neither an
  empty page nor ``has_more = False`` proves that no work is left.

The three scans across Jobs leave out held Workers (incident fence). An uncommitted hold is not seen and nothing waits
for it. ``iter_eligible_inbox`` reads one Job and is not filtered: the locked calls decide.

``report`` is the optional one-shot cleanup sink of one operation (``DEC-P2A-DB-OWNERSHIP-01``).
It is only handed to the unit of work, which alone attests the release. An argument refused
before the unit of work publishes nothing, so the admission owner fails closed.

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

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.finalization_contract import PendingCursor
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

DueCursor = tuple[datetime, UUID]
"""``(hard_deadline_at, job_id)``. Not a ``PendingCursor``, whose key names an Inbox row."""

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

# Incident fence, a hint only: the scans across Jobs pass over held Workers so they cannot fill the pages.
_UNHELD = "AND EXISTS (SELECT 1 FROM public.workers AS w WHERE w.id = j.worker_id AND NOT w.security_hold) "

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
    f"{_UNHELD}{_AFTER_CANDIDATE}"
)
# DEC-P2B-BATCH-CLOSEOUT-02 A3: rows left PENDING on a terminal Job, on time or late.
_TERMINAL_PENDING_SQL = text(
    f"SELECT {_LOCATOR_COLUMNS} FROM result_inbox AS i "
    "JOIN jobs AS j ON j.id = i.bound_job_id "
    "WHERE j.status IN ('COMPLETED', 'FAILED', 'CANCELLED') AND i.state = 'PENDING' "
    f"{_UNHELD}{_AFTER_CANDIDATE}"
)
# B-IF-07A section 2: the database clock, not the caller's, says what is due.
_DUE_JOBS_SQL = text(
    "SELECT a.job_id, a.hard_deadline_at "
    "FROM jobs AS j JOIN execution_attempts AS a ON a.job_id = j.id "
    "WHERE j.status = 'RUNNING' AND clock_timestamp() >= a.hard_deadline_at "
    f"{_UNHELD}"
    "AND (CAST(:after_at AS timestamptz) IS NULL "
    "OR (a.hard_deadline_at, a.job_id) > (CAST(:after_at AS timestamptz), CAST(:after_id AS uuid))) "
    "ORDER BY a.hard_deadline_at, a.job_id LIMIT :limit"
)


# A plain pair compares equal to a PendingCursor, so both are taken for candidate keys.
_CANDIDATE_CURSORS = (tuple, PendingCursor)
_DUE_CURSORS = (tuple,)


@dataclass(frozen=True, slots=True)
class CandidateLocator:
    """One ``PENDING`` Inbox row, without its bytes."""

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
    scanned_through: PendingCursor | None


@dataclass(frozen=True, slots=True)
class CandidateBatch:
    """One page across all Jobs. ``next_after`` is a page-fetch cursor only."""

    candidates: tuple[CandidateLocator, ...]
    has_more: bool
    next_after: PendingCursor | None


@dataclass(frozen=True, slots=True)
class DueJob:
    job_id: UUID
    hard_deadline_at: datetime


@dataclass(frozen=True, slots=True)
class DueBatch:
    """One page of due ``RUNNING`` Jobs. ``next_after`` is a page-fetch cursor only."""

    jobs: tuple[DueJob, ...]
    has_more: bool
    next_after: DueCursor | None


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

    def iter_eligible_inbox(
        self, job_id: UUID, cursor: PendingCursor | None, bound: int, *, report: UowCleanupReportSink | None = None
    ) -> Batch:
        """The Job's ``PENDING`` on-time rows after ``cursor``, in ``(received_at, id)`` order."""
        if type(job_id) is not UUID:
            raise TypeError("job_id must be a uuid.UUID")
        parameters = {"job_id": job_id, **_page_parameters(cursor, bound, _CANDIDATE_CURSORS)}
        rows, has_more = self._page(_JOB_CANDIDATES_SQL, parameters, bound, report)
        candidates = tuple(map(_locator, rows))
        return Batch(candidates, has_more, _candidate_key(candidates[-1]) if candidates else None)

    def list_pending_candidates(
        self, after: PendingCursor | None, bound: int, *, report: UowCleanupReportSink | None = None
    ) -> CandidateBatch:
        """``PENDING`` on-time rows of ``RUNNING`` Jobs after ``after``, across all Jobs."""
        return self._candidates(_PENDING_CANDIDATES_SQL, after, bound, report)

    def list_terminal_pending_rows(
        self, after: PendingCursor | None, bound: int, *, report: UowCleanupReportSink | None = None
    ) -> CandidateBatch:
        """Rows still ``PENDING`` on a terminal Job after ``after``, for post-terminal housekeeping.

        The receive time is not filtered. Whether the terminal graph is consistent, and which
        code a row gets, is decided under locks by the write port, not here.
        """
        return self._candidates(_TERMINAL_PENDING_SQL, after, bound, report)

    def list_due_running_jobs(
        self, after: DueCursor | None, bound: int, *, report: UowCleanupReportSink | None = None
    ) -> DueBatch:
        """``RUNNING`` Jobs at or past their hard deadline after ``after``."""
        rows, has_more = self._page(_DUE_JOBS_SQL, _page_parameters(after, bound, _DUE_CURSORS), bound, report)
        jobs = tuple(DueJob(row.job_id, row.hard_deadline_at) for row in rows)
        return DueBatch(jobs, has_more, (jobs[-1].hard_deadline_at, jobs[-1].job_id) if has_more else None)

    def _candidates(
        self, statement: TextClause, after: PendingCursor | None, bound: int, report: UowCleanupReportSink | None
    ) -> CandidateBatch:
        rows, has_more = self._page(statement, _page_parameters(after, bound, _CANDIDATE_CURSORS), bound, report)
        candidates = tuple(map(_locator, rows))
        return CandidateBatch(candidates, has_more, _candidate_key(candidates[-1]) if has_more else None)

    def _page(
        self, statement: TextClause, parameters: Mapping[str, Any], bound: int, report: UowCleanupReportSink | None
    ) -> tuple[list[Any], bool]:
        rows = self._unit.read(lambda transaction: transaction.execute(statement, parameters).all(), report=report)
        # One row beyond the bound was asked for; it only says that the page is not the end.
        return list(rows[:bound]), len(rows) > bound


def _page_parameters(after: tuple[datetime, UUID] | None, bound: int, kinds: tuple[type, ...]) -> dict[str, Any]:
    if type(bound) is not int:
        raise TypeError("bound must be an int")
    if bound < 1:
        raise ValueError("bound must be positive")
    if after is None:
        return {"after_at": None, "after_id": None, "limit": bound + 1}
    if type(after) not in kinds or len(after) != 2 or not isinstance(after[0], datetime) or type(after[1]) is not UUID:
        raise TypeError("a cursor must be a (datetime, uuid.UUID) pair")
    if after[0].utcoffset() is None:
        raise ValueError("a cursor timestamp must carry a time zone")
    return {"after_at": after[0], "after_id": after[1], "limit": bound + 1}


def _locator(row: Any) -> CandidateLocator:
    return CandidateLocator(row.inbox_id, row.job_id, row.attempt_id, row.received_at)


def _candidate_key(candidate: CandidateLocator) -> PendingCursor:
    return PendingCursor(candidate.received_at, candidate.inbox_id)
