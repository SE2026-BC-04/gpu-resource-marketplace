"""P2D-18 native Manager read proof on a disposable PostgreSQL 16 cluster."""

from uuid import UUID

import pytest
from gpu_marketplace.manager.listing_scan_policy import plan_listing_scan
from gpu_marketplace.repositories.allocation_discovery import PostgresListingDiscovery
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_schema_constraints import add_listing, add_worker


def discovery(engine: Engine, *, identity=MANAGER_IDENTITY) -> PostgresListingDiscovery:
    return PostgresListingDiscovery(
        PostgresUnitOfWork(
            sessionmaker(engine),
            identity=identity,
            lock_timeout_ms=1_500,
            statement_timeout_ms=7_000,
        )
    )


def test_native_manager_discovers_bounded_ordered_detached_hints(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        _, worker_id = add_worker(owner)
        _, other_worker_id = add_worker(owner)
        first_ids = tuple(UUID(add_listing(owner, worker_id)) for _ in range(5))
        other_ids = tuple(UUID(add_listing(owner, other_worker_id)) for _ in range(2))
        workers_by_listing = {
            **{listing_id: UUID(worker_id) for listing_id in first_ids},
            **{listing_id: UUID(other_worker_id) for listing_id in other_ids},
        }
        before = owner.execute(text("SELECT count(*) FROM gpu_listings")).scalar_one()

    ordered = tuple(sorted(workers_by_listing))
    adapter = discovery(native_engines["gpm_manager_app"])
    for cursor in (None, UUID(int=0), ordered[2], UUID(int=2**128 - 1)):
        for bound in (1, 3, 8):
            batch = adapter.discover_listings(cursor=cursor, max_listings=bound)
            expected = plan_listing_scan(ordered, cursor=cursor, max_listings=bound)
            assert tuple(locator.listing_id for locator in batch.locators) == expected.listing_ids
            assert {
                locator.listing_id: locator.worker_id for locator in batch.locators
            } == {
                listing_id: workers_by_listing[listing_id]
                for listing_id in expected.listing_ids
            }
            assert batch.cursor_after(len(batch.locators)) == expected.cursor_after(
                len(expected.listing_ids)
            )

    with r2_database.connect() as owner:
        assert owner.execute(text("SELECT count(*) FROM gpu_listings")).scalar_one() == before
    assert native_engines["gpm_manager_app"].pool.checkedout() == 0


def test_native_read_refuses_wrong_runtime_identity_and_invalid_bound(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    manager = native_engines["gpm_manager_app"]
    adapter = discovery(manager)
    for bad in (0, True, -1):
        with pytest.raises(ValueError):
            adapter.discover_listings(cursor=None, max_listings=bad)
        assert manager.pool.checkedout() == 0

    with pytest.raises(DependencyUnavailable):
        discovery(native_engines["gpm_api_app"]).discover_listings(
            cursor=None, max_listings=1
        )
    assert native_engines["gpm_api_app"].pool.checkedout() == 0


def test_native_row_lock_does_not_block_unlocked_discovery(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        _, worker_id = add_worker(owner)
        listing_id = UUID(add_listing(owner, worker_id))

    manager = native_engines["gpm_manager_app"]
    with r2_database.connect() as blocker, blocker.begin():
        blocker.execute(
            text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"),
            {"id": listing_id},
        )
        batch = discovery(manager).discover_listings(cursor=None, max_listings=1)
        assert batch.locators[0].listing_id == listing_id

    assert manager.pool.checkedout() == 0


def test_native_lock_failure_is_sanitized_without_partial_batch(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        _, worker_id = add_worker(owner)
        listing_id = UUID(add_listing(owner, worker_id))

    manager = native_engines["gpm_manager_app"]
    with r2_database.connect() as blocker, blocker.begin():
        blocker.execute(text("LOCK TABLE gpu_listings IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(DependencyUnavailable) as caught:
            discovery(manager).discover_listings(cursor=listing_id, max_listings=2)
        assert caught.value.sqlstate == "55P03"
        assert caught.value.__cause__ is None

    assert manager.pool.checkedout() == 0
