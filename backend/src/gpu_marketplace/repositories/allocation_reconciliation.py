"""Read-only resolution of an uncertain TX-ALLOCATE COMMIT (P2D-20).

The one SELECT gives a coherent graph view within TV2's fresh read-only UoW.
No result from this module authorizes a blind allocation retry; TV1 owns recovery.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from gpu_marketplace.repositories.unit_of_work import (
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)


@dataclass(frozen=True, slots=True)
class AllocationCommitted:
    job_id: UUID
    attempt_id: UUID
    event_id: UUID
    job_status: str
    allocation_state: str


@dataclass(frozen=True, slots=True)
class AllocationNotCommitted:
    """The expected Job remains QUEUED and its entire allocation graph is absent."""


@dataclass(frozen=True, slots=True)
class AllocationUnknown:
    """The durable graph is missing, partial, mismatched or contradictory."""


AllocationReconciliation = AllocationCommitted | AllocationNotCommitted | AllocationUnknown


_GRAPH = text(
    "SELECT j.id AS job_id, j.listing_id AS job_listing_id, j.status AS job_status, "
    "a.attempt_id, a.job_id AS attempt_job_id, "
    "al.job_id AS allocation_job_id, al.listing_id AS allocation_listing_id, "
    "al.state AS allocation_state, "
    "o.event_id, o.attempt_id AS event_attempt_id "
    "FROM jobs AS j "
    "LEFT JOIN execution_attempts AS a ON a.job_id = j.id "
    "LEFT JOIN allocations AS al ON al.job_id = j.id "
    "LEFT JOIN execution_outbox AS o ON o.attempt_id = a.attempt_id "
    "AND o.event_type = 'EXECUTE_JOB' "
    "WHERE j.id = :job_id"
)


class PostgresAllocationReconciliation:
    """Resolve the four original IDs without mutation, locks or a retry loop."""

    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit_of_work = unit_of_work

    def reconcile_allocation(
        self, *, expected: tuple[UUID, UUID, UUID, UUID]
    ) -> AllocationReconciliation:
        if (
            not isinstance(expected, tuple)
            or len(expected) != 4
            or any(not isinstance(value, UUID) for value in expected)
        ):
            raise ValueError("expected must contain listing, job, attempt and event UUIDs")
        listing_id, job_id, attempt_id, event_id = expected

        def inspect(transaction: Transaction) -> AllocationReconciliation:
            row = transaction.execute(_GRAPH, {"job_id": job_id}).one_or_none()
            if row is None or row.job_id != job_id or row.job_listing_id != listing_id:
                return AllocationUnknown()

            absent = (
                row.attempt_id is None
                and row.allocation_job_id is None
                and row.event_id is None
            )
            if absent:
                if row.job_status == "QUEUED":
                    return AllocationNotCommitted()
                return AllocationUnknown()

            identities_match = (
                row.attempt_id == attempt_id
                and row.attempt_job_id == job_id
                and row.allocation_job_id == job_id
                and row.allocation_listing_id == listing_id
                and row.event_id == event_id
                and row.event_attempt_id == attempt_id
            )
            state_matches = (
                row.job_status == "RUNNING" and row.allocation_state == "ACTIVE"
            ) or (
                row.job_status in ("COMPLETED", "FAILED")
                and row.allocation_state == "RELEASED"
            )
            if not identities_match or not state_matches:
                return AllocationUnknown()
            return AllocationCommitted(
                job_id, attempt_id, event_id, row.job_status, row.allocation_state
            )

        try:
            return self._unit_of_work.read(inspect)
        except SQLAlchemyError as error:
            unavailable = DependencyUnavailable()
            unavailable.uow_cleanup = getattr(error, "uow_cleanup", unavailable.uow_cleanup)
            raise unavailable from None
