"""Bounded Manager coordination for the merged, operation-bound Job purge port.

Candidate discovery is only a hint. The purge provider repeats every
eligibility and domain-fence check in its own transaction under the dedicated
purge identity. Every read/write enters through the canonical Manager DB
admission adapter and receives a fresh cleanup report capability.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.jobs.purge_ports import (
    JobPurge,
    PurgeOutcome,
    PurgeState,
    PurgeStatus,
)
from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork, Transaction


_SELECT_ALL = text(
    "SELECT id FROM public.jobs "
    "WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED') "
    "AND terminal_at <= pg_catalog.clock_timestamp() - INTERVAL '552 hours' "
    "ORDER BY id ASC LIMIT :limit"
)
_SELECT_AFTER = text(
    "SELECT id FROM public.jobs "
    "WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED') "
    "AND terminal_at <= pg_catalog.clock_timestamp() - INTERVAL '552 hours' "
    "AND id > :cursor ORDER BY id ASC LIMIT :limit"
)
_SELECT_WRAP = text(
    "SELECT id FROM public.jobs "
    "WHERE status IN ('COMPLETED', 'FAILED', 'CANCELLED') "
    "AND terminal_at <= pg_catalog.clock_timestamp() - INTERVAL '552 hours' "
    "AND id <= :cursor ORDER BY id ASC LIMIT :limit"
)


@dataclass(frozen=True, slots=True)
class JobPurgeCandidateBatch:
    """Detached keyset hints with at most one wrap from the cursor."""

    job_ids: tuple[UUID, ...]
    starting_cursor: UUID | None

    def __post_init__(self) -> None:
        if type(self.job_ids) is not tuple:
            raise ValueError("job_ids must be a tuple")
        if self.starting_cursor is not None and type(self.starting_cursor) is not UUID:
            raise ValueError("starting_cursor must be a UUID or None")
        previous: UUID | None = None
        wrapped = False
        for job_id in self.job_ids:
            if type(job_id) is not UUID:
                raise ValueError("job_ids must contain only UUIDs")
            is_wrapped = self.starting_cursor is not None and job_id <= self.starting_cursor
            if wrapped and not is_wrapped:
                raise ValueError("batch returned to the after-cursor segment after wrapping")
            if is_wrapped and not wrapped:
                wrapped = True
                previous = None
            if previous is not None and job_id <= previous:
                raise ValueError("job_ids must be unique and ascending within each segment")
            previous = job_id

    def cursor_after(self, inspected_count: int) -> UUID | None:
        if type(inspected_count) is not int or not 0 <= inspected_count <= len(self.job_ids):
            raise ValueError("inspected_count must be within the candidate batch")
        if inspected_count == 0:
            return self.starting_cursor
        return self.job_ids[inspected_count - 1]

    def validate_for_request(self, *, cursor: UUID | None, max_jobs: int) -> JobPurgeCandidateBatch:
        if cursor is not None and type(cursor) is not UUID:
            raise ValueError("cursor must be a UUID or None")
        if type(max_jobs) is not int or max_jobs < 1:
            raise ValueError("max_jobs must be a positive integer")
        if self.starting_cursor != cursor:
            raise ValueError("batch cursor does not match the request")
        if len(self.job_ids) > max_jobs:
            raise ValueError("candidate batch exceeds the requested bound")
        return self


class JobPurgeDiscovery(Protocol):
    def discover_due_jobs(
        self,
        *,
        cursor: UUID | None,
        max_jobs: int,
        report: UowCleanupReportSink,
    ) -> JobPurgeCandidateBatch: ...


class PostgresJobPurgeDiscovery:
    """Read-only bounded hints under the normal Manager identity."""

    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        if type(unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("discovery requires the real Manager PostgreSQL UoW")
        self._unit_of_work = unit_of_work

    def discover_due_jobs(
        self,
        *,
        cursor: UUID | None,
        max_jobs: int,
        report: UowCleanupReportSink,
    ) -> JobPurgeCandidateBatch:
        if cursor is not None and type(cursor) is not UUID:
            raise ValueError("cursor must be a UUID or None")
        if type(max_jobs) is not int or max_jobs < 1:
            raise ValueError("max_jobs must be a positive integer")
        if not callable(report):
            raise TypeError("an operation-bound cleanup report is required")

        def discover(transaction: Transaction) -> JobPurgeCandidateBatch:
            if cursor is None:
                ids = tuple(transaction.execute(_SELECT_ALL, {"limit": max_jobs}).scalars().all())
            else:
                after = tuple(
                    transaction.execute(
                        _SELECT_AFTER, {"cursor": cursor, "limit": max_jobs}
                    ).scalars().all()
                )
                if len(after) == max_jobs:
                    ids = after
                else:
                    wrapped = tuple(
                        transaction.execute(
                            _SELECT_WRAP,
                            {"cursor": cursor, "limit": max_jobs - len(after)},
                        ).scalars().all()
                    )
                    ids = after + wrapped
            return JobPurgeCandidateBatch(ids, cursor)

        return self._unit_of_work.read(discover, report=report)


class ManagedJobPurgeOperations:
    """Bind discovery, purge and reconciliation to a Scheduler DB submit port."""

    def __init__(self, *, scheduler, discovery: JobPurgeDiscovery, provider: JobPurge) -> None:
        if not callable(getattr(scheduler, "submit_owned", None)) or not callable(
            getattr(scheduler, "observe", None)
        ):
            raise TypeError("a canonical Scheduler resource adapter is required")
        if not callable(getattr(discovery, "discover_due_jobs", None)):
            raise TypeError("bounded Job purge discovery is required")
        if not callable(getattr(provider, "purge", None)) or not callable(
            getattr(provider, "reconcile", None)
        ):
            raise TypeError("the merged Job purge provider is required")
        self._scheduler = scheduler
        self._discovery = discovery
        self._provider = provider

    @property
    def admission(self):
        return self._scheduler._admission

    async def discover(self, *, cursor: UUID | None, max_jobs: int) -> JobPurgeCandidateBatch:
        def operation(report_sink):
            return self._discovery.discover_due_jobs(
                cursor=cursor, max_jobs=max_jobs, report=report_sink
            )

        handle = self._scheduler.submit_owned(
            operation,
            owner_identity=("job-purge-discovery", "start" if cursor is None else str(cursor)),
        )
        return await self._scheduler.observe(handle)

    async def purge(self, job_id: UUID) -> PurgeOutcome:
        handle = self._scheduler.submit_owned(
            lambda report_sink: self._provider.purge(job_id, report=report_sink),
            owner_identity=("job-purge", str(job_id)),
        )
        return await self._scheduler.observe(handle)

    async def reconcile(self, job_id: UUID) -> PurgeState:
        handle = self._scheduler.submit_owned(
            lambda report_sink: self._provider.reconcile(job_id, report=report_sink),
            owner_identity=("job-purge-reconcile", str(job_id)),
        )
        return await self._scheduler.observe(handle)


class ManagerJobPurgeOwner:
    """Own one bounded scan and every accepted purge reconciliation outcome."""

    def __init__(
        self,
        operations: ManagedJobPurgeOperations,
        *,
        max_scan: int,
        max_per_cycle: int,
        owner_capacity: int,
    ) -> None:
        for name, value in (
            ("max_scan", max_scan),
            ("max_per_cycle", max_per_cycle),
            ("owner_capacity", owner_capacity),
        ):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if max_per_cycle > max_scan:
            raise ValueError("max_per_cycle cannot exceed max_scan")
        for port in ("discover", "purge", "reconcile"):
            if not callable(getattr(operations, port, None)):
                raise TypeError(f"managed Job purge operation {port} is required")
        self._operations = operations
        self._max_scan = max_scan
        self._max_per_cycle = max_per_cycle
        self._owner_capacity = owner_capacity
        self._cursor: UUID | None = None
        self._tasks: set[asyncio.Task] = set()
        self._unresolved: set[tuple[str, str]] = set()
        self._overflow = False
        self._running = False

    @property
    def admission(self):
        return self._operations.admission

    @property
    def cursor(self) -> UUID | None:
        return self._cursor

    def _error(self) -> ManagerResourceOutcomeDeliveryError:
        identities = tuple(sorted(self._unresolved))
        if self._overflow:
            identities += (("job-purge", "owner-capacity"),)
        return ManagerResourceOutcomeDeliveryError(unresolved_owner_identities=identities)

    async def run_once(self) -> None:
        if self._unresolved or self._overflow:
            raise self._error()
        if self._running:
            raise RuntimeError("Job purge owner already has an active scan")
        self._running = True
        try:
            batch = await self._operations.discover(cursor=self._cursor, max_jobs=self._max_scan)
            if type(batch) is not JobPurgeCandidateBatch:
                raise TypeError("Job purge discovery returned an invalid batch")
            batch.validate_for_request(cursor=self._cursor, max_jobs=self._max_scan)
            for index, job_id in enumerate(batch.job_ids[: self._max_per_cycle]):
                if len(self._tasks) + len(self._unresolved) >= self._owner_capacity:
                    self._overflow = True
                    raise self._error()
                task = asyncio.create_task(self._process(job_id), name="manager:job-purge-outcome")
                self._tasks.add(task)

                def completed(done: asyncio.Task) -> None:
                    self._tasks.discard(done)
                    if not done.cancelled():
                        done.exception()

                task.add_done_callback(completed)
                await asyncio.shield(task)
                self._cursor = batch.cursor_after(index + 1)
        finally:
            self._running = False

    async def _process(self, job_id: UUID) -> None:
        identity = ("job-purge", str(job_id))
        try:
            outcome = await self._operations.purge(job_id)
            if type(outcome) is not PurgeOutcome or type(outcome.status) is not PurgeStatus:
                raise TypeError("Job purge returned an unrecognized outcome")
            if outcome.status is not PurgeStatus.OUTCOME_UNKNOWN:
                return

            state = await self._operations.reconcile(job_id)
            if type(state) is not PurgeState:
                raise TypeError("Job purge reconciliation returned an unrecognized state")
            if state in {PurgeState.ABSENT, PurgeState.PRESENT}:
                # PRESENT is a resolved read: a later bounded sweep may make a
                # fresh purge attempt, whose provider rechecks every fence.
                return
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_owner_identities=(identity,)
            )
        except BaseException:
            if identity in self._unresolved:
                raise
            if len(self._unresolved) < self._owner_capacity:
                self._unresolved.add(identity)
            else:
                self._overflow = True
            raise

    async def drain(self) -> None:
        cancellation = None
        while self._tasks:
            joined = asyncio.gather(*tuple(self._tasks), return_exceptions=True)
            while not joined.done():
                try:
                    await asyncio.shield(joined)
                except asyncio.CancelledError as error:
                    if cancellation is None:
                        cancellation = error
            await joined
        failure = self._error() if self._unresolved or self._overflow else None
        if cancellation is not None:
            if failure is not None:
                cancellation.outcome_delivery_error = failure
                cancellation.add_note("Job purge outcomes remain unresolved after owner drain.")
            raise cancellation
        if failure is not None:
            raise failure
