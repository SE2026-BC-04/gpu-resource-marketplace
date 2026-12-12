"""Read the approved nine Admin dashboard counts in one API-role snapshot."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork, Transaction

_COUNT_COLUMNS = (
    "worker_count",
    "listing_count",
    "queued_jobs",
    "running_jobs",
    "completed_jobs",
    "failed_jobs",
    "accepted_signed_results",
    "rejected_inbox_results",
    "open_disputes",
)

_COUNTS = text(
    "SELECT "
    "(SELECT count(*) FROM public.workers) AS worker_count, "
    "(SELECT count(*) FROM public.gpu_listings) AS listing_count, "
    "count(*) FILTER (WHERE status = 'QUEUED') AS queued_jobs, "
    "count(*) FILTER (WHERE status = 'RUNNING') AS running_jobs, "
    "count(*) FILTER (WHERE status = 'COMPLETED') AS completed_jobs, "
    "count(*) FILTER (WHERE status = 'FAILED') AS failed_jobs, "
    "(SELECT count(job_id) FROM public.signed_results) AS accepted_signed_results, "
    "(SELECT rejected_inbox_results FROM public.admin_rejected_inbox_count) AS rejected_inbox_results, "
    "(SELECT count(*) FROM public.disputes WHERE status = 'OPEN') AS open_disputes "
    "FROM public.jobs"
)


class AdminDashboardReadUnavailable(Exception):
    """The aggregate row is incomplete or contains values outside the read contract."""


@dataclass(frozen=True, slots=True)
class AdminDashboardCounts:
    """The exact nine-field Dashboard projection, validated without defaults or unavailable-field substitution."""

    worker_count: int
    listing_count: int
    queued_jobs: int
    running_jobs: int
    completed_jobs: int
    failed_jobs: int
    accepted_signed_results: int
    rejected_inbox_results: int
    open_disputes: int

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value < 0:
                raise AdminDashboardReadUnavailable() from None


class PostgresAdminDashboardReader:
    """Run one bounded, read-only aggregate as the native API login.

    Timeout values are explicit caller inputs. The single SELECT uses one PostgreSQL statement snapshot. The rejected
    Inbox count comes only from the approved count-only view; this query never reads ``result_inbox.state``.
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
            identity=API_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def read_counts(
        self, *, report: UowCleanupReportSink | None = None
    ) -> AdminDashboardCounts:
        """Return all nine approved counts from one operation-bound read UoW."""
        return self._unit.read(self._read, report=report)

    @staticmethod
    def _read(transaction: Transaction) -> AdminDashboardCounts:
        row = transaction.execute(_COUNTS).mappings().one()
        if not isinstance(row, Mapping) or set(row.keys()) != set(_COUNT_COLUMNS):
            raise AdminDashboardReadUnavailable() from None
        try:
            return AdminDashboardCounts(*(row[column] for column in _COUNT_COLUMNS))
        except (TypeError, ValueError, AdminDashboardReadUnavailable):
            raise AdminDashboardReadUnavailable() from None


