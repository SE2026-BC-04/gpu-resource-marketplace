"""PostgreSQL provider of :class:`~gpu_marketplace.jobs.purge_ports.JobPurge`.

One ``READ COMMITTED`` unit of work under the native purge login, in the order of ``TV2_PURGE_HOLD_PLAN.md`` section 2:
unlocked locator, Worker advisory lock (shared), security fence read after the lock, Listing then Job then attempt row
locks, the locator, settlement and retention rechecks, then one ``DELETE`` of the Job. Every child row goes by the
foreign keys, so the login holds no privilege on a child table. ``trg_jobs_guard_delete`` judges the delete again.

Not checked here: retention exceptions that have no table yet, such as an open dispute. Whoever adds one must add its
check to this transaction and to the delete guard before the exception is relied on.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeState
from gpu_marketplace.repositories.unit_of_work import (
    PURGE_IDENTITY,
    Abandon,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

_RETENTION = "552 hours"  # the figure of trg_jobs_guard_delete
_BUSY_STATES = frozenset({"55P03", "40P01"})
_GUARD = "trg_jobs_guard_delete"

_LOCATOR = text("SELECT listing_id, worker_id FROM jobs WHERE id = :job")
_WORKER_SHARED_LOCK = text(
    "SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:worker AS text), 0))"
)
_FENCE = text("SELECT security_hold FROM workers WHERE id = :worker")
_LOCK_LISTING = text("SELECT id FROM gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text(
    "SELECT listing_id, worker_id, status, terminal_at FROM jobs WHERE id = :job FOR UPDATE"
)
_LOCK_ATTEMPTS = text(
    "SELECT settlement_state, settlement_closed_as, settlement_kind FROM execution_attempts "
    "WHERE job_id = :job FOR UPDATE"
)
_EXPIRED = text(f"SELECT clock_timestamp() >= CAST(:terminal AS timestamptz) + interval '{_RETENTION}'")
_DELETE = text("DELETE FROM jobs WHERE id = :job RETURNING id")
_PRESENT = text("SELECT id FROM jobs WHERE id = :job")


def _settled(state: str, closed_as: str | None, kind: str | None) -> bool:
    return state == "IDLE" or (state == "CLOSED" and closed_as == "COMMITTED" and kind in ("FINALIZE", "FALLBACK"))


def _purge(tx: Transaction, job_id: UUID) -> PurgeOutcome | Abandon[PurgeOutcome]:
    def keep(reason: PurgeRefusal) -> Abandon[PurgeOutcome]:
        return Abandon(PurgeOutcome.refused(reason))

    located = tx.execute(_LOCATOR, {"job": job_id}).one_or_none()
    if located is None:
        return Abandon(PurgeOutcome.not_found())
    tx.execute(_WORKER_SHARED_LOCK, {"worker": str(located.worker_id)})
    held = tx.execute(_FENCE, {"worker": located.worker_id}).scalar_one_or_none()
    if held is None:
        return keep(PurgeRefusal.FENCE_UNREADABLE)
    if held:
        return keep(PurgeRefusal.SECURITY_HELD)
    tx.execute(_LOCK_LISTING, {"listing": located.listing_id})
    job = tx.execute(_LOCK_JOB, {"job": job_id}).one_or_none()
    if job is None:
        return Abandon(PurgeOutcome.not_found())
    if (job.listing_id, job.worker_id) != (located.listing_id, located.worker_id):
        return keep(PurgeRefusal.LOCATOR_CHANGED)
    attempts = tx.execute(_LOCK_ATTEMPTS, {"job": job_id}).all()
    if job.status not in ("COMPLETED", "FAILED", "CANCELLED") or job.terminal_at is None:
        return keep(PurgeRefusal.NOT_TERMINAL)
    if not all(_settled(*attempt) for attempt in attempts):
        return keep(PurgeRefusal.SETTLEMENT_HELD)
    if not tx.execute(_EXPIRED, {"terminal": job.terminal_at}).scalar_one():
        return keep(PurgeRefusal.NOT_EXPIRED)
    if tx.execute(_DELETE, {"job": job_id}).one_or_none() is None:
        return Abandon(PurgeOutcome.not_found())
    return PurgeOutcome.purged()


class PostgresJobPurge:
    """``sessions`` must connect as the native login ``gpm_purge_app``; any other login gets ``UNAVAILABLE``."""

    def __init__(self, sessions: Callable[[], Session], *, lock_timeout_ms: int, statement_timeout_ms: int) -> None:
        self._uow = PostgresUnitOfWork(
            sessions,
            identity=PURGE_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def purge(self, job_id: UUID) -> PurgeOutcome:
        try:
            result = self._uow.write(lambda tx: _purge(tx, job_id))
        except DependencyUnavailable as error:
            if error.constraint == _GUARD:
                return PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED)
            if error.sqlstate in _BUSY_STATES:
                return PurgeOutcome.busy()
            return PurgeOutcome.unavailable()
        if isinstance(result, CommitUnknown):
            return PurgeOutcome.outcome_unknown()
        if isinstance(result, CommitRolledBack):
            return PurgeOutcome.busy() if result.sqlstate in _BUSY_STATES else PurgeOutcome.unavailable()
        return result.value  # Committed, or Abandoned with the refusal

    def reconcile(self, job_id: UUID) -> PurgeState:
        def look(tx: Transaction) -> PurgeState:
            found = tx.execute(_PRESENT, {"job": job_id}).one_or_none()
            return PurgeState.ABSENT if found is None else PurgeState.PRESENT

        try:
            return self._uow.read(look)
        except DependencyUnavailable:
            return PurgeState.UNKNOWN
