"""PostgreSQL provider of :class:`~gpu_marketplace.disputes.filing_ports.DisputeFiling` (``TX-OPEN-DISPUTE``).

One ``READ COMMITTED`` unit of work under the native API login, in the order of database design 9.5 C:

1. unlocked locator read (Listing and owner of the Job);
2. Listing lock, then Job lock; the locator is rechecked under the Job lock;
3. the trusted database instant, read in a statement AFTER the Job lock;
4. the facts (Job status, terminal time, accepted receipt, existing Dispute) read under the locks;
5. the pure decision (``disputes.policy.decide_filing``), then one ``INSERT`` or nothing;
6. the stored ``filed_at`` returned by the INSERT is checked against the same window (R291-01); outside it the
   transaction is abandoned and rolled back.

A stranger's request ends at step 1 without taking a lock. ``UNIQUE (disputes.job_id)`` stays the decisive backstop.
No receipt column other than the identifiers is read, and nothing of ``simulation_references``.

NEEDS G3: the API login holds no ``SELECT`` on ``signed_results (result_id)`` at ``0023`` (``job_id`` is granted by ``0017``)
(``TV2_B_DIS_IMPLEMENTATION.md`` section 5). Without it this provider fails closed with ``DependencyUnavailable``.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.disputes.filing_ports import Filed, FilingRefused, FilingRequest
from gpu_marketplace.disputes.policy import FilingFacts, FilingRefusal, decide_filing, window_open
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    Abandon,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

_UNIQUE_JOB = "uq_disputes_job_id"

_LOCATOR = text("SELECT listing_id, client_id FROM public.jobs WHERE id = :job")
_LOCK_LISTING = text("SELECT id FROM public.gpu_listings WHERE id = :listing FOR UPDATE")
_LOCK_JOB = text(
    "SELECT listing_id, client_id, status, terminal_at FROM public.jobs WHERE id = :job FOR UPDATE"
)
_NOW = text("SELECT pg_catalog.clock_timestamp()")
_RECEIPT = text("SELECT result_id FROM public.signed_results WHERE job_id = :job")
_EXISTING = text("SELECT id FROM public.disputes WHERE job_id = :job")
_INSERT = text(
    "INSERT INTO public.disputes (job_id, signed_result_id, client_id, reason) "
    "VALUES (:job, :receipt, :client, :reason) RETURNING id, filed_at"
)


def _file(tx: Transaction, request: FilingRequest) -> Filed | FilingRefused | Abandon[FilingRefused]:
    def refuse(reason: FilingRefusal) -> Abandon[FilingRefused]:
        return Abandon(FilingRefused(reason))

    located = tx.execute(_LOCATOR, {"job": request.job_id}).one_or_none()
    if located is None or located.client_id != request.requester_id:
        return refuse(FilingRefusal.JOB_NOT_FOUND)
    tx.execute(_LOCK_LISTING, {"listing": located.listing_id})
    job = tx.execute(_LOCK_JOB, {"job": request.job_id}).one_or_none()
    if job is None or (job.listing_id, job.client_id) != (located.listing_id, located.client_id):
        return refuse(FilingRefusal.JOB_NOT_FOUND)
    decided_at = tx.execute(_NOW).scalar_one()  # after the Job lock
    receipt_id = tx.execute(_RECEIPT, {"job": request.job_id}).scalar_one_or_none()
    exists = tx.execute(_EXISTING, {"job": request.job_id}).first() is not None
    refusal = decide_filing(
        FilingFacts(
            requester_id=request.requester_id,
            client_id=job.client_id,
            job_status=job.status,
            terminal_at=job.terminal_at,
            receipt_id=receipt_id,
            dispute_exists=exists,
            decided_at=decided_at,
        )
    )
    if refusal is not None:
        return refuse(refusal)
    inserted = tx.execute(
        _INSERT,
        {"job": request.job_id, "receipt": receipt_id, "client": request.requester_id, "reason": request.reason},
    ).one()
    # The stored ``filed_at`` is the database default sampled by the INSERT itself; the API holds no privilege to set it
    # (0016) and none is added. The decision above used an earlier sample, so the stored evidence is checked against the
    # same half-open window: a filing whose stored instant falls outside it is rolled back, never committed.
    if job.terminal_at is None or not window_open(job.terminal_at, inserted.filed_at):
        return refuse(FilingRefusal.WINDOW_CLOSED)
    return Filed(dispute_id=inserted.id, job_id=request.job_id)


class PostgresDisputeFiling:
    """``sessions`` must connect as the native login ``gpm_api_app``; any other login is ``DependencyUnavailable``."""

    def __init__(self, sessions: Callable[[], Session], *, lock_timeout_ms: int, statement_timeout_ms: int) -> None:
        self._uow = PostgresUnitOfWork(
            sessions,
            identity=API_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def file(self, request: FilingRequest, *, report: UowCleanupReportSink | None = None) -> Filed | FilingRefused:
        try:
            result = self._uow.write(lambda tx: _file(tx, request), report=report)
        except DependencyUnavailable as error:
            if error.constraint == _UNIQUE_JOB:
                return FilingRefused(FilingRefusal.ALREADY_FILED)
            raise
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown()
        if isinstance(result, CommitRolledBack):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        return result.value  # Committed with Filed, or Abandoned with the refusal
