"""D-IF-05 detached due-repair hints and inspected-prefix cursor ownership.

TV2 owns the read-only PostgreSQL query. TV1 owns polling and runtime wiring.
These hints never authorize an HTTP resend; the D-19 claim must recheck the
authoritative Job/Attempt/Outbox state under Listing -> Job -> Outbox locks.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink


@dataclass(frozen=True, slots=True)
class RepairDiscoveryBatch:
    """Unique Job IDs in keyset order, with at most one wrap at the cursor."""

    job_ids: tuple[UUID, ...]
    starting_cursor: UUID | None

    def __post_init__(self) -> None:
        if self.starting_cursor is not None and type(self.starting_cursor) is not UUID:
            raise ValueError("starting_cursor must be a UUID or None")
        if type(self.job_ids) is not tuple:
            raise ValueError("job_ids must be a detached tuple")

        previous: UUID | None = None
        wrapped = False
        for job_id in self.job_ids:
            if type(job_id) is not UUID:
                raise ValueError("job_ids must contain only UUIDs")
            in_wrapped_segment = self.starting_cursor is not None and job_id <= self.starting_cursor
            if wrapped and not in_wrapped_segment:
                raise ValueError("job_ids must not return to the after-cursor segment")
            if in_wrapped_segment and not wrapped:
                wrapped = True
                previous = None
            if previous is not None and job_id <= previous:
                raise ValueError("job_ids must be unique and ascending within each segment")
            previous = job_id

    def cursor_after(self, inspected_count: int) -> UUID | None:
        """Advance only through inspected hints; keep the old cursor on zero work."""
        if type(inspected_count) is not int or not 0 <= inspected_count <= len(self.job_ids):
            raise ValueError("inspected_count must be within the planned batch")
        if inspected_count == 0:
            return self.starting_cursor
        return self.job_ids[inspected_count - 1]

    def validate_for_request(
        self, *, cursor: UUID | None, max_jobs: int
    ) -> RepairDiscoveryBatch:
        """Fail closed before processing a batch that violates the caller's bound."""
        if cursor is not None and type(cursor) is not UUID:
            raise ValueError("cursor must be a UUID or None")
        if type(max_jobs) is not int or max_jobs < 1:
            raise ValueError("max_jobs must be a positive integer")
        if self.starting_cursor != cursor:
            raise ValueError("batch cursor does not match the requested cursor")
        if len(self.job_ids) > max_jobs:
            raise ValueError("batch exceeds max_jobs")
        return self


class RepairDiscovery(Protocol):
    def discover_due_repairs(
        self, *, cursor: UUID | None, max_jobs: int, report: UowCleanupReportSink
    ) -> RepairDiscoveryBatch:
        """Return at most ``max_jobs`` detached Job hints in one read-only UoW.

        ``cursor`` is UUID or None and ``max_jobs`` is an explicit positive int,
        never bool. Invalid cursor/max_jobs raise ``ValueError``; a missing
        ``report`` sink raises ``TypeError``. Validate these before submitting
        an admitted DB operation: rejection before a Session opens publishes
        no cleanup report, so an already admitted operation cannot prove its
        cleanup ownership. Use native
        PostgreSQL UUID ascending keysets: IDs > cursor, then IDs <= cursor
        only for remaining capacity. No OFFSET, SKIP LOCKED, row lock, or
        candidate table. The read uses DB-trusted time and the D-19 eligibility
        predicates approved in DEC-P2-D19-CLOSEOUT-01, including the same
        configured ``repair_budget`` as the claim (not a per-call default).
        A PAUSED Listing does not exclude a RUNNING Job. The claim rechecks
        every hint under locks.

        The consumer calls ``batch.validate_for_request`` before inspecting
        any hint, so a mismatched cursor or overfull batch cannot bypass its
        resource budget. ``report`` is the required per-operation cleanup
        sink. A failed read raises sanitized ``DependencyUnavailable``; failed
        cleanup-report delivery raises ``RepairCleanupReportDeliveryError``.
        Neither returns a partial batch: the consumer keeps its cursor and
        sends no HTTP. TV2 owns SQL, shared UoW and grants.
        """
        ...
