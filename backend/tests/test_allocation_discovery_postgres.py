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
        ids = tuple(UUID(add_listing(owner, worker_id)) for _ in range(5))
        before = owner.execute(text("SELECT count(*) FROM gpu_listings")).scalar_one()

    ordered = tuple(sorted(ids))
    adapter = discovery(native_engines["gpm_manager_app"])
    for cursor in (None, UUID(int=0), ordered[2], UUID(int=2**128 - 1)):
        for bound in (1, 3, 8):
            batch = adapter.discover_listings(cursor=cursor, max_listings=bound)
            expected = plan_listing_scan(ordered, cursor=cursor, max_listings=bound)
            assert tuple(locator.listing_id for locator in batch.locators) == expected.listing_ids
            assert {locator.worker_id for locator in batch.locators} == {UUID(worker_id)}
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
