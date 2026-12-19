"""D-CATALOG funded projection of the Listing repository on real PostgreSQL (``funded_projection=True``).

``gpm_api_app`` does every read; the owner stands in for another writer. The projection is a display snapshot read in the
same statement as status and capacity, never a quote precondition. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from alembic import command
from alembic.config import Config
from gpu_marketplace.listings.models import ListingQuery, ListingRecord, WorkerProfile
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_listing_versions_postgres import (  # noqa: F401 - fixtures are collected from here
    PRIOR,
    Logins,
    api_engine,
    database,
    edit_price,
    fresh,
    logins,
    owner,
    script,
    versions,
)


def funded_unit(engine: Engine, *, funded: bool = True) -> PostgresListingUnitOfWork:
    return PostgresListingUnitOfWork(
        sessionmaker(engine),
        worker_record=WorkerProfile,
        listing_record=ListingRecord,
        unavailable_error=lambda: RuntimeError("unavailable"),
        funded_projection=funded,
    )


def funded_fields(record: ListingRecord) -> tuple[int | None, int | None, int | None]:
    return record.price_per_gpu_second_base_units, record.listing_version, record.price_version


def read(engine: Engine, listing, *, funded: bool = True) -> tuple[ListingRecord, ListingRecord]:  # noqa: ANN001
    """The Listing as the page and as the detail read return it, in one UoW."""
    with funded_unit(engine, funded=funded) as uow:
        page = [item for item in uow.listings.page(ListingQuery(status=None), None, 101) if item.id == listing]
        assert len(page) == 1
        detail = uow.listings.get(listing)
        assert detail is not None
        return page[0], detail


def test_an_unpriced_listing_projects_a_null_price_and_versions_one(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    page, detail = read(api_engine, listing)
    assert funded_fields(page) == funded_fields(detail) == (None, 1, 1)


def test_list_and_detail_agree_after_a_price_write_and_after_pause_and_resume(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    edit_price(database, listing, 120)
    page, detail = read(api_engine, listing)
    assert funded_fields(page) == funded_fields(detail) == (120, 2, 2)  # a price write bumps both versions
    assert versions(database, listing) == (2, 2, 120)
    for status, expected in (("PAUSED", (120, 3, 2)), ("ACTIVE", (120, 4, 2))):  # a status change bumps only the Listing
        with funded_unit(api_engine) as uow:
            uow.listings.get_for_update(listing)
            uow.listings.set_status(listing, status)
            uow.commit()
        page, detail = read(api_engine, listing)
        assert funded_fields(page) == funded_fields(detail) == expected
        assert page.status == detail.status == status


def test_the_price_is_an_exact_integer_not_a_float(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    exact = 2**200 + 1
    edit_price(database, listing, exact)
    page, _ = read(api_engine, listing)
    assert page.price_per_gpu_second_base_units == exact and type(page.price_per_gpu_second_base_units) is int


def test_a_disabled_version_trigger_projects_all_three_as_null_without_raising(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=5)
    with database.begin() as connection:
        connection.execute(text("ALTER TABLE gpu_listings DISABLE TRIGGER trg_gpu_listings_versions"))
    try:
        page, detail = read(api_engine, listing)
        assert funded_fields(page) == funded_fields(detail) == (None, None, None)
        assert page.status == "ACTIVE" and page.total_gpu_count == 4  # the legacy columns are still read
    finally:
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE gpu_listings ENABLE TRIGGER trg_gpu_listings_versions"))
    assert funded_fields(read(api_engine, listing)[0]) == (5, 2, 2)


def test_the_default_constructor_path_reads_no_version_column(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=5)
    statements: list[str] = []
    event.listen(api_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    page, detail = read(api_engine, listing, funded=False)
    assert funded_fields(page) == funded_fields(detail) == (None, None, None)  # the dataclass defaults
    assert not any("listing_version" in sql or "pg_attribute" in sql for sql in statements)


def test_a_page_is_one_listing_select_and_one_catalog_probe(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    for _ in range(3):
        fresh(database, price=7)
    statements: list[str] = []
    event.listen(api_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    with funded_unit(api_engine) as uow:
        assert len(uow.listings.page(ListingQuery(status=None), None, 101)) >= 3
    assert sum("FROM gpu_listings" in sql for sql in statements) == 1  # no per-item read
    assert sum("pg_attribute" in sql for sql in statements) == 1  # the probe runs once per unit of work
    assert not any("pg_advisory" in sql or "FOR UPDATE" in sql for sql in statements)  # no lock


def test_a_database_before_0024_projects_null_funded_fields_and_reads_the_legacy_columns(  # noqa: F811
    owner: Engine, alembic_config: Config, logins: Logins
) -> None:
    command.upgrade(alembic_config, PRIOR)
    _, listing = fresh(owner)
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    page, detail = read(engine, listing)
    assert funded_fields(page) == funded_fields(detail) == (None, None, None)
    assert (page.status, page.total_gpu_count, page.allocated_gpu_count) == ("ACTIVE", 4, 0)
    plain_page, plain_detail = read(engine, listing, funded=False)
    assert (plain_page, plain_detail) == (page, detail)  # the default path returns the same legacy values


def drop_column(owner: Engine, column: str) -> None:
    with owner.begin() as connection:
        connection.execute(text(f"ALTER TABLE gpu_listings DROP COLUMN {column} CASCADE"))


def test_a_partly_migrated_schema_is_refused_and_never_read_as_pre_0024_or_funded(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=5)
    drop_column(database, "price_version")  # two of the three columns remain
    with pytest.raises(RuntimeError, match="unavailable"):
        read(api_engine, listing)
    page, detail = read(api_engine, listing, funded=False)  # the legacy path never named those columns
    assert page == detail and page.status == "ACTIVE"


def test_a_schema_change_between_the_probe_and_the_read_fails_closed(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=5)
    with funded_unit(api_engine) as uow:
        assert uow.listings._funded_columns() is True  # the probe ran and said funded
        drop_column(database, "price_version")
        with pytest.raises(RuntimeError, match="unavailable"):  # the page statement fails: never a mixed shape
            uow.listings.page(ListingQuery(status=None), None, 101)


def test_a_true_baseline_read_failure_is_the_same_unavailable_error_with_or_without_the_projection(  # noqa: F811
    database: Engine, api_engine: Engine
) -> None:
    _, listing = fresh(database)
    with database.begin() as connection:
        connection.execute(text("REVOKE SELECT ON gpu_listings FROM gpm_api_rw"))
    for funded in (False, True):
        with pytest.raises(RuntimeError, match="unavailable"):
            read(api_engine, listing, funded=funded)


def test_the_projection_changes_no_mutation_or_locking_semantics(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    statements: list[str] = []
    event.listen(api_engine, "before_cursor_execute", lambda *args: statements.append(args[2]))
    with funded_unit(api_engine) as uow:
        assert uow.listings.get_for_update(listing) is not None
        with database.connect() as other:  # the row is locked exactly as without the projection
            other.execute(text("SET lock_timeout = '200ms'"))
            with pytest.raises(DBAPIError):
                other.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"), {"id": listing})
        changed = uow.listings.update(listing, {"vram_gb": 48})
        paused = uow.listings.set_status(listing, "PAUSED")
        assert (changed.listing_version, paused.listing_version) == (2, 3)  # the funded view follows the write
        assert (changed.status, paused.status) == ("ACTIVE", "PAUSED")
        uow.commit()
    assert sum("FOR UPDATE" in sql and "gpu_listings" in sql for sql in statements) == 1  # no extra lock
    assert versions(database, listing)[0] == 3


def test_the_projection_is_read_only_and_leaves_the_api_privileges_as_they_were(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=5)

    def matrix() -> list[tuple[object, ...]]:
        with database.connect() as connection:
            return [
                tuple(row)
                for row in connection.execute(
                    text(
                        "SELECT a.attname, p.privilege, has_column_privilege(CAST(:role AS name), c.oid, a.attnum, CAST(p.privilege AS text))"
                        " FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
                        " CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(privilege)"
                        " WHERE c.oid = 'public.gpu_listings'::regclass ORDER BY 1, 2"
                    ),
                    {"role": API_LOGIN},
                )
            ]

    before = matrix()
    read(api_engine, listing)
    assert matrix() == before
    allowed = {(name, privilege) for name, privilege, granted in before if granted}
    assert ("listing_version", "SELECT") in allowed and ("price_version", "SELECT") in allowed  # read through the table grant
    assert ("listing_version", "UPDATE") not in allowed and ("price_version", "UPDATE") not in allowed  # trigger-managed
