from dataclasses import FrozenInstanceError
from uuid import UUID

import pytest

from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)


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
