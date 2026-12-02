"""P2D-19 independent ten-key payload contract, before TX-ALLOCATE wiring."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.manager.allocation_dispatch_payload import build_allocation_dispatch_payload


def test_dispatch_payload_has_exact_ids_keys_and_microsecond_utc_times() -> None:
    event_id, job_id, attempt_id, worker_id, listing_id = (uuid4() for _ in range(5))
    finish = datetime(2026, 12, 3, 4, 5, 6, 123456, tzinfo=timezone(timedelta(hours=7)))
    hard = finish + timedelta(seconds=120)

    payload = build_allocation_dispatch_payload(
        event_id=event_id,
        job_id=job_id,
        attempt_id=attempt_id,
        worker_id=worker_id,
        listing_id=listing_id,
        gpu_count=2,
        duration_seconds=60,
        finish_due_at=finish,
        hard_deadline_at=hard,
    )

    assert payload == {
        "outbox_event_id": str(event_id),
        "job_id": str(job_id),
        "attempt_id": str(attempt_id),
        "worker_id": str(worker_id),
        "listing_id": str(listing_id),
        "gpu_count": 2,
        "duration_seconds": 60,
        "simulation_input": {"workload_profile": "demo-v1"},
        "finish_due_at": "2026-12-02T21:05:06.123456Z",
        "hard_deadline_at": "2026-12-02T21:07:06.123456Z",
    }
    assert len(payload) == 10
    assert not set(payload) & {"simulation_references", "seed", "token", "expected_digest"}


def test_each_payload_gets_fresh_fixed_simulation_input() -> None:
    ids = [uuid4() for _ in range(5)]
    finish = datetime(2026, 12, 3, tzinfo=timezone.utc)
    args = dict(
        zip(("event_id", "job_id", "attempt_id", "worker_id", "listing_id"), ids)
    )
    args.update(gpu_count=1, duration_seconds=30, finish_due_at=finish,
                hard_deadline_at=finish + timedelta(seconds=120))
    first = build_allocation_dispatch_payload(**args)
    first["simulation_input"]["workload_profile"] = "tampered"  # type: ignore[index]
    second = build_allocation_dispatch_payload(**args)
    assert second["simulation_input"] == {"workload_profile": "demo-v1"}


@pytest.mark.parametrize("field,value", [("gpu_count", True), ("gpu_count", 0),
                                           ("duration_seconds", 0), ("attempt_id", "not-a-UUID")])
def test_invalid_scalar_inputs_fail_before_any_database_work(field: str, value: object) -> None:
    ids = [uuid4() for _ in range(5)]
    finish = datetime(2026, 12, 3, tzinfo=timezone.utc)
    args = dict(zip(("event_id", "job_id", "attempt_id", "worker_id", "listing_id"), ids))
    args.update(gpu_count=1, duration_seconds=30, finish_due_at=finish,
                hard_deadline_at=finish + timedelta(seconds=120))
    args[field] = value
    with pytest.raises(ValueError):
        build_allocation_dispatch_payload(**args)


def test_naive_or_wrong_hard_deadline_is_rejected() -> None:
    ids = [uuid4() for _ in range(5)]
    finish = datetime(2026, 12, 3, tzinfo=timezone.utc)
    args = dict(zip(("event_id", "job_id", "attempt_id", "worker_id", "listing_id"), ids))
    args.update(gpu_count=1, duration_seconds=30, finish_due_at=finish,
                hard_deadline_at=finish + timedelta(seconds=120))
    for changed in (
        {"finish_due_at": finish.replace(tzinfo=None)},
        {"hard_deadline_at": finish + timedelta(seconds=119)},
    ):
        with pytest.raises(ValueError):
            build_allocation_dispatch_payload(**(args | changed))


@pytest.mark.parametrize("field", ["event_id", "attempt_id"])
def test_caller_generated_ids_must_be_uuid_v4(field: str) -> None:
    ids = [uuid4() for _ in range(5)]
    finish = datetime(2026, 12, 3, tzinfo=timezone.utc)
    args = dict(zip(("event_id", "job_id", "attempt_id", "worker_id", "listing_id"), ids))
    args.update(
        gpu_count=1,
        duration_seconds=30,
        finish_due_at=finish,
        hard_deadline_at=finish + timedelta(seconds=120),
    )
    args[field] = UUID("00000000-0000-1000-8000-000000000000")
    with pytest.raises(ValueError, match="UUIDv4"):
        build_allocation_dispatch_payload(**args)
