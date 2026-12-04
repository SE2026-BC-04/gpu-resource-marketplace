"""D-IF-05 consumer cursor contract for the approved D-19 due-repair discovery."""

from uuid import UUID

import pytest

from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch


def _id(value: int) -> UUID:
    return UUID(int=value)


def test_cursor_advances_only_over_the_inspected_prefix_across_wrap() -> None:
    batch = RepairDiscoveryBatch((_id(8), _id(9), _id(1)), starting_cursor=_id(7))

    assert batch.cursor_after(0) == _id(7)
    assert batch.cursor_after(1) == _id(8)
    assert batch.cursor_after(2) == _id(9)
    assert batch.cursor_after(3) == _id(1)
    # A caller that stops after one candidate must revisit the uninspected tail.
    resumed = RepairDiscoveryBatch((_id(9), _id(1)), starting_cursor=batch.cursor_after(1))
    assert resumed.cursor_after(2) == _id(1)


def test_empty_batch_preserves_cursor_and_restart_starts_at_lowest_id() -> None:
    assert RepairDiscoveryBatch((), starting_cursor=_id(4)).cursor_after(0) == _id(4)
    first = RepairDiscoveryBatch((_id(1), _id(3)), starting_cursor=None)
    assert first.cursor_after(0) is None
    assert first.cursor_after(2) == _id(3)


@pytest.mark.parametrize("count", [-1, 4, True, 1.0, "1"])
def test_invalid_inspected_count_cannot_advance_cursor(count: object) -> None:
    batch = RepairDiscoveryBatch((_id(1), _id(2), _id(3)), starting_cursor=None)
    with pytest.raises(ValueError, match="inspected_count"):
        batch.cursor_after(count)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "job_ids,cursor",
    [
        ((_id(2), _id(1)), None),
        ((_id(8), _id(8)), _id(7)),
        ((_id(1), _id(9)), _id(7)),
        ((_id(8), _id(1), _id(9)), _id(7)),
        ((_id(7), _id(8)), _id(7)),
        (("not-a-uuid",), None),
    ],
)
def test_malformed_or_duplicate_hints_fail_closed(job_ids: tuple[object, ...], cursor: UUID | None) -> None:
    with pytest.raises(ValueError):
        RepairDiscoveryBatch(job_ids, starting_cursor=cursor)  # type: ignore[arg-type]


def test_cursor_may_be_missing_from_current_candidate_set() -> None:
    batch = RepairDiscoveryBatch((_id(9), _id(1), _id(3)), starting_cursor=_id(7))
    assert batch.cursor_after(3) == _id(3)


def test_consumer_accepts_only_the_requested_bounded_batch() -> None:
    batch = RepairDiscoveryBatch((_id(8), _id(1)), starting_cursor=_id(7))
    assert batch.validate_for_request(cursor=_id(7), max_jobs=2) is batch
    assert RepairDiscoveryBatch((), starting_cursor=None).validate_for_request(
        cursor=None, max_jobs=1
    ).cursor_after(0) is None


@pytest.mark.parametrize(
    "requested_cursor,max_jobs",
    [(_id(6), 2), (None, 2), (_id(7), 1), (_id(7), 0), (_id(7), True)],
)
def test_consumer_rejects_mismatched_cursor_or_overfull_batch_before_processing(
    requested_cursor: UUID | None, max_jobs: int
) -> None:
    batch = RepairDiscoveryBatch((_id(8), _id(1)), starting_cursor=_id(7))
    with pytest.raises(ValueError):
        batch.validate_for_request(cursor=requested_cursor, max_jobs=max_jobs)
