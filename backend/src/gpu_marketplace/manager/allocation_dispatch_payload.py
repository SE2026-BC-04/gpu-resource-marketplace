"""Build the immutable ten-key TX-ALLOCATE payload from trusted scalar values.

This is the stored JSONB value, not TV1's canonical HTTP byte serializer.
The allocation UoW must supply DB-derived deadlines and stable P1 identifiers.
"""

from datetime import datetime, timedelta, timezone
from uuid import UUID


def build_allocation_dispatch_payload(
    *,
    event_id: UUID,
    job_id: UUID,
    attempt_id: UUID,
    worker_id: UUID,
    listing_id: UUID,
    gpu_count: int,
    duration_seconds: int,
    finish_due_at: datetime,
    hard_deadline_at: datetime,
) -> dict[str, object]:
    """Return only the ten approved P1 fields, with UTC microsecond timestamps."""
    identifiers = (event_id, job_id, attempt_id, worker_id, listing_id)
    if any(not isinstance(identifier, UUID) for identifier in identifiers):
        raise ValueError("allocation payload identifiers must be UUIDs")
    if event_id.version != 4 or attempt_id.version != 4:
        raise ValueError("caller-generated event_id and attempt_id must be UUIDv4")
    if type(gpu_count) is not int or gpu_count < 1:
        raise ValueError("gpu_count must be a positive integer")
    if type(duration_seconds) is not int or duration_seconds < 1:
        raise ValueError("duration_seconds must be a positive integer")
    if (
        not isinstance(finish_due_at, datetime)
        or not isinstance(hard_deadline_at, datetime)
        or finish_due_at.utcoffset() is None
        or hard_deadline_at.utcoffset() is None
        or hard_deadline_at != finish_due_at + timedelta(seconds=120)
    ):
        raise ValueError("allocation payload deadlines must be aware and 120 seconds apart")

    def wire_time(value: datetime) -> str:
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    return {
        "outbox_event_id": str(event_id),
        "job_id": str(job_id),
        "attempt_id": str(attempt_id),
        "worker_id": str(worker_id),
        "listing_id": str(listing_id),
        "gpu_count": gpu_count,
        "duration_seconds": duration_seconds,
        "simulation_input": {"workload_profile": "demo-v1"},
        "finish_due_at": wire_time(finish_due_at),
        "hard_deadline_at": wire_time(hard_deadline_at),
    }
