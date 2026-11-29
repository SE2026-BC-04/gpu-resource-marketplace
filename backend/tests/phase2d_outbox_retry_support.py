"""Test assertions for committed snapshots of a PAUSED dispatch retry."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class AllocationSnapshot:
    allocation_id: UUID
    state: str
    released_at: datetime | None


@dataclass(frozen=True, slots=True)
class RetrySnapshot:
    listing_status: str
    job_status: str
    listing_id: UUID
    job_id: UUID
    allocations: tuple[AllocationSnapshot, ...]
    attempt_id: UUID
    event_id: UUID
    dispatch_payload: bytes
    finish_due_at: datetime
    hard_deadline_at: datetime
    listing_allocated_gpu_count: int


@dataclass(frozen=True, slots=True)
class LeaseSnapshot:
    event_id: UUID
    owner: str | None
    version: int
    state: str
    lease_until: datetime | None
    next_retry_at: datetime
    delivery_attempts: int


def assert_paused_retry_preserves_execution(before: RetrySnapshot, after: RetrySnapshot) -> None:
    """Compare after PAUSE and before any authorized finalization or release."""
    assert before.listing_status == "PAUSED" and before.job_status == "RUNNING"
    assert before.finish_due_at.tzinfo is UTC and before.hard_deadline_at.tzinfo is UTC
    assert len(before.allocations) == 1 and before.listing_allocated_gpu_count > 0
    assert before.allocations[0].state == "ACTIVE"
    assert before.allocations[0].released_at is None
    assert after == before, "dispatch retry changed the PAUSED Listing's execution snapshot"


def assert_stale_settlement_is_inert(
    current_lease: LeaseSnapshot, observed_from_fresh_read: LeaseSnapshot,
) -> None:
    """A fresh committed read proves a stale owner did not change the lease."""
    assert observed_from_fresh_read == current_lease, (
        "stale settlement changed the replacement lease"
    )
