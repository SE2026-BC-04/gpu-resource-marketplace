"""PostgreSQL provider of :class:`~gpu_marketplace.jobs.purge_ports.JobPurge`.

One ``READ COMMITTED`` unit of work under the native purge login, in the order of ``TV2_PURGE_HOLD_PLAN.md`` section 2:
unlocked locator, Worker advisory lock (shared), security fence read after the lock, Listing then Job then attempt row
locks, the locator, settlement, allocation and retention rechecks, then one ``DELETE`` of the Job. Every child row goes
by the foreign keys, so the login deletes from no child table. ``trg_jobs_guard_delete`` judges the delete again, and
refuses it without the Worker lock.

The allocation read is stable under the locks held: a new allocation of the Job needs ``FOR KEY SHARE`` on the Job row,
which waits for ``FOR UPDATE``, and the only change an allocation accepts is ``ACTIVE`` to ``RELEASED``.

Every relation and function is schema qualified, and the identity pins ``search_path`` for the transaction.

The Dispute hold of ``0016_dispute_schema`` is not rechecked here: this login holds no privilege on Disputes.
``trg_disputes_guard_delete`` refuses the cascade of an OPEN Dispute, so the whole delete fails and is reported as
``DISPUTE_HELD`` (TV1 decision Q1 on PR #287; no purge privilege is added to tell it apart). A RESOLVED Dispute goes with its Job by the foreign keys.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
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
# The delete guard of the Job itself, and the one of an OPEN Dispute reached by the cascade.
_JOB_GUARD = "trg_jobs_guard_delete"
_DISPUTE_GUARD = "trg_disputes_guard_delete"

_LOCATOR = text("SELECT listing_id, worker_id FROM public.jobs WHERE id = :job")
_WORKER_SHARED_LOCK = text(
    "SELECT pg_catalog.pg_advisory_xact_lock_shared("
    "pg_catalog.hashtextextended('gpm:worker-key:' || CAST(:worker AS pg_catalog.text), 0))"
)
_FENCE = text("SELECT security_hold FROM public.workers WHERE id = :worker")
_LOCK_LISTING = text("SELECT id FROM public.gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text(
    "SELECT listing_id, worker_id, status, terminal_at FROM public.jobs WHERE id = :job FOR UPDATE"
)
_LOCK_ATTEMPTS = text(
    "SELECT settlement_state, settlement_closed_as, settlement_kind FROM public.execution_attempts "
    "WHERE job_id = :job FOR UPDATE"
)
# Read only: the login has no row lock here. See the module docstring for why the answer stays true.
_UNRELEASED = text("SELECT job_id FROM public.allocations WHERE job_id = :job AND state <> 'RELEASED'")
_EXPIRED = text(
    "SELECT pg_catalog.clock_timestamp() >= CAST(:terminal AS pg_catalog.timestamptz) "
    f"+ CAST('{_RETENTION}' AS pg_catalog.interval)"
)
_DELETE = text("DELETE FROM public.jobs WHERE id = :job RETURNING id")
_PRESENT = text("SELECT id FROM public.jobs WHERE id = :job")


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
    if tx.execute(_UNRELEASED, {"job": job_id}).first() is not None:
        return keep(PurgeRefusal.ALLOCATION_ACTIVE)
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

    def purge(self, job_id: UUID, *, report: UowCleanupReportSink | None = None) -> PurgeOutcome:
        try:
            result = self._uow.write(lambda tx: _purge(tx, job_id), report=report)
        except DependencyUnavailable as error:
            if error.constraint == _DISPUTE_GUARD:
                return PurgeOutcome.refused(PurgeRefusal.DISPUTE_HELD)
            if error.constraint == _JOB_GUARD:
                return PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED)
            if error.sqlstate in _BUSY_STATES:
                return PurgeOutcome.busy()
            return PurgeOutcome.unavailable()
        if isinstance(result, CommitUnknown):
            return PurgeOutcome.outcome_unknown()
        if isinstance(result, CommitRolledBack):
            return PurgeOutcome.busy() if result.sqlstate in _BUSY_STATES else PurgeOutcome.unavailable()
        return result.value  # Committed, or Abandoned with the refusal

    def reconcile(self, job_id: UUID, *, report: UowCleanupReportSink | None = None) -> PurgeState:
        def look(tx: Transaction) -> PurgeState:
            found = tx.execute(_PRESENT, {"job": job_id}).one_or_none()
            return PurgeState.ABSENT if found is None else PurgeState.PRESENT

        try:
            return self._uow.read(look, report=report)
        except DependencyUnavailable:
            return PurgeState.UNKNOWN
