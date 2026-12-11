"""Read the currently authorized subset of the Admin dashboard aggregates.

The public Dashboard DTO also requires Signed Result, rejected Inbox, and Dispute counts. Those fields are intentionally
not represented here until the API role has the approved column grants and the Dispute schema is on the migration head.
This component is not mounted as an HTTP route and never substitutes unavailable fields with zero.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork, Transaction

_AVAILABLE_COUNT_COLUMNS = (
    "worker_count",
    "listing_count",
    "queued_jobs",
    "running_jobs",
    "completed_jobs",
    "failed_jobs",
)

_AVAILABLE_COUNTS = text(
    "SELECT "
    "(SELECT count(*) FROM public.workers) AS worker_count, "
    "(SELECT count(*) FROM public.gpu_listings) AS listing_count, "
    "count(*) FILTER (WHERE status = 'QUEUED') AS queued_jobs, "
    "count(*) FILTER (WHERE status = 'RUNNING') AS running_jobs, "
    "count(*) FILTER (WHERE status = 'COMPLETED') AS completed_jobs, "
    "count(*) FILTER (WHERE status = 'FAILED') AS failed_jobs "
    "FROM public.jobs"
)


class AdminDashboardReadUnavailable(Exception):
    """The aggregate row is incomplete or contains values outside the read contract."""


@dataclass(frozen=True, slots=True)
class AdminDashboardAvailableCounts:
    """Only Dashboard counts currently readable under the API role; never a public response DTO."""

    worker_count: int
    listing_count: int
    queued_jobs: int
    running_jobs: int
    completed_jobs: int
    failed_jobs: int

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value < 0:
                raise AdminDashboardReadUnavailable() from None


class PostgresAdminDashboardReader:
    """Run one bounded, read-only aggregate as the native API login.

    Timeout values are explicit caller inputs. The single SELECT uses one PostgreSQL statement snapshot and only reads
    tables already granted to ``gpm_api_rw``. It does not read the unavailable Signed Result, Inbox, or Dispute counts.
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

    def read_available_counts(
        self, *, report: UowCleanupReportSink | None = None
    ) -> AdminDashboardAvailableCounts:
        """Return only the six counts whose source columns the API role can currently read."""
        return self._unit.read(self._read, report=report)

    @staticmethod
    def _read(transaction: Transaction) -> AdminDashboardAvailableCounts:
        row = transaction.execute(_AVAILABLE_COUNTS).mappings().one()
        if not isinstance(row, Mapping) or set(row.keys()) != set(_AVAILABLE_COUNT_COLUMNS):
            raise AdminDashboardReadUnavailable() from None
        try:
            return AdminDashboardAvailableCounts(*(row[column] for column in _AVAILABLE_COUNT_COLUMNS))
        except (TypeError, ValueError, AdminDashboardReadUnavailable):
            raise AdminDashboardReadUnavailable() from None
