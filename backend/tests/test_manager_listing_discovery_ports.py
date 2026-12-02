from dataclasses import FrozenInstanceError
from uuid import UUID

import pytest

from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)
from gpu_marketplace.manager.listing_scan_policy import plan_listing_scan


def test_detached_batch_advances_only_over_the_inspected_prefix() -> None:
    first = ListingLocator(listing_id=UUID(int=2), worker_id=UUID(int=20))
    second = ListingLocator(listing_id=UUID(int=4), worker_id=UUID(int=40))
    batch = ListingDiscoveryBatch((first, second), starting_cursor=UUID(int=1))

    assert batch.cursor_after(0) == UUID(int=1)
    assert batch.cursor_after(1) == first.listing_id
    assert batch.cursor_after(2) == second.listing_id
    assert batch.locators == (first, second)


def test_empty_batch_preserves_a_missing_cursor_position() -> None:
    batch = ListingDiscoveryBatch((), starting_cursor=UUID(int=99))

    assert batch.cursor_after(0) == UUID(int=99)


@pytest.mark.parametrize("count", [-1, 2, True, 0.5])
def test_invalid_inspected_count_is_rejected(count: object) -> None:
    batch = ListingDiscoveryBatch(
        (ListingLocator(UUID(int=1), UUID(int=2)),), starting_cursor=None
    )

    with pytest.raises(ValueError, match="inspected_count"):
        batch.cursor_after(count)  # type: ignore[arg-type]


def test_locators_and_batch_cannot_be_modified_after_read() -> None:
    locator = ListingLocator(UUID(int=1), UUID(int=2))
    batch = ListingDiscoveryBatch((locator,), starting_cursor=None)

    with pytest.raises(FrozenInstanceError):
        locator.worker_id = UUID(int=3)  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        batch.starting_cursor = UUID(int=4)  # type: ignore[misc]


@pytest.mark.parametrize("size", range(5))
@pytest.mark.parametrize("cursor", [None, UUID(int=0), UUID(int=2), UUID(int=99)])
def test_cursor_after_matches_the_existing_scan_policy(
    size: int, cursor: UUID | None
) -> None:
    ordered_ids = tuple(UUID(int=value) for value in range(1, size + 1))
    policy_batch = plan_listing_scan(ordered_ids, cursor=cursor, max_listings=3)
    discovery_batch = ListingDiscoveryBatch(
        tuple(
            ListingLocator(listing_id, UUID(int=100 + index))
            for index, listing_id in enumerate(policy_batch.listing_ids)
        ),
        starting_cursor=cursor,
    )

    for inspected_count in range(len(policy_batch.listing_ids) + 1):
        assert discovery_batch.cursor_after(inspected_count) == policy_batch.cursor_after(
            inspected_count
        )
    for invalid in (-1, len(policy_batch.listing_ids) + 1, True, 0.5, None, "1"):
        with pytest.raises(ValueError):
            policy_batch.cursor_after(invalid)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            discovery_batch.cursor_after(invalid)  # type: ignore[arg-type]
