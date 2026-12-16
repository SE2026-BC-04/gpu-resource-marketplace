"""D-LIST service on the real 0024 Listing UoW and restricted API login."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.listings.commercial_request import FundedPriceChange
from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.errors import ListingDependencyUnavailable, ListingError
from gpu_marketplace.listings.models import ListingRecord, WorkerProfile
from gpu_marketplace.listings.service import ListingService
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork

from test_listing_versions_postgres import api_engine, database, logins, versions  # noqa: F401 - fixtures
from test_rollout_readiness_postgres import owner  # noqa: F401 - required fixture for database
from test_schema_constraints import add_listing, add_worker


def test_versioned_service_uses_real_owner_lock_and_database_versions(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    with database.begin() as connection:
        user, worker = add_worker(connection)
        listing = UUID(add_listing(connection, worker))
        foreign_user, _ = add_worker(connection)

    sessions = sessionmaker(api_engine)
    service = ListingService(
        lambda: PostgresListingUnitOfWork(
            sessions,
            worker_record=WorkerProfile,
            listing_record=ListingRecord,
            unavailable_error=ListingDependencyUnavailable,
        ),
        ListingCursorCodec(b"disposable-only-cursor-key-not-a-secret"),
        funded_token_cap_base_units="1000",
    )
    owner = SimpleNamespace(user_id=UUID(user), role="WORKER", status="ACTIVE")
    foreign = SimpleNamespace(user_id=UUID(foreign_user), role="WORKER", status="ACTIVE")

    assert service.read_funded_price(owner, listing).listing_version == 1
    with pytest.raises(ListingError) as foreign_read:
        service.read_funded_price(foreign, listing)
    assert (foreign_read.value.status_code, foreign_read.value.code) == (404, "LISTING_NOT_FOUND")

    set_price = FundedPriceChange(expected_listing_version="1", price_per_gpu_second_base_units="7")
    result = service.set_funded_price(owner, listing, set_price)
    assert (result.price_per_gpu_second_base_units, result.listing_version, result.price_version) == (7, 2, 2)
    assert versions(database, listing) == (2, 2, 7)
    assert service.read_funded_price(owner, listing) == result

    with pytest.raises(ListingError) as refused:
        service.set_funded_price(foreign, listing, FundedPriceChange(expected_listing_version="2", price_per_gpu_second_base_units="9"))
    assert (refused.value.status_code, refused.value.code) == (404, "LISTING_NOT_FOUND")

    with pytest.raises(ListingError) as stale:
        service.set_funded_price(owner, listing, set_price)
    assert (stale.value.status_code, stale.value.code) == (409, "STALE_LISTING_VERSION")
    assert versions(database, listing) == (2, 2, 7)

    cleared = service.set_funded_price(
        owner, listing, FundedPriceChange(expected_listing_version="2", price_per_gpu_second_base_units=None)
    )
    assert (cleared.price_per_gpu_second_base_units, cleared.listing_version, cleared.price_version) == (None, 3, 3)
    assert versions(database, listing) == (3, 3, None)
    with database.connect() as connection:
        audit = connection.execute(
            text("SELECT metadata_redacted FROM audit_events WHERE subject_id = :listing "
                 "AND event_type = 'LISTING_FUNDED_PRICE_UPDATE' AND outcome = 'SUCCESS'"),
            {"listing": listing},
        ).scalars().all()
    assert len(audit) == 2
    assert {tuple(row.items()) for row in audit} == {(("price_configured", True),), (("price_configured", False),)}
