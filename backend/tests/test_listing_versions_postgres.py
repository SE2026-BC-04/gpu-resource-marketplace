"""D-LIST persistence (``0024_listing_versions``) on real PostgreSQL: DL-01 to DL-09 of ``TV2_D_LIST_PERSISTENCE.md``.

PROPOSED, pending the scoped G3. ``gpm_api_app`` does every runtime call and the owner stands in for another writer.
Orders are made deterministic with held locks and ``pg_blocking_pids``, never a fixed sleep: a call is released only
once the backend that has to wait is observed waiting. Only the disposable cluster that passes ``db_safety.py`` is used;
otherwise these tests are NOT_RUN. DL-09 needs ``provider_registrations`` (B04B-P) and is an explicit skip.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.rollout_readiness import Problem, ProblemCode
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable, QuoteResult, QuoteTerms
from gpu_marketplace.listings.commercial_versions import CommercialTerms, plan_legacy_change
from gpu_marketplace.listings.models import ListingRecord, WorkerProfile
from gpu_marketplace.listings.ports import ListingVersionExhausted, StaleListingVersion
from gpu_marketplace.repositories.escrow_intents import PostgresEscrowIntentStore
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_escrow_intent_store_postgres import (  # noqa: F401 - fixtures are collected from here
    abort,
    commit,
    database,
    market,
    new_intent,
    release,
    sign,
    store,
    terms,
    unit,
)
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins and script are fixtures
    Logins,
    logins,
    owner,
    script,
)
from test_schema_constraints import add_listing, add_user, add_worker

REVISION = "0024_listing_versions"
PRIOR = "0023_escrow_intent_schema"
PRICE = "price_per_gpu_second_base_units"
MAX_U256 = 2**256 - 1
MAX_BIGINT = 2**63 - 1
WAIT = 15.0


# ---------------------------------------------------------------------------------------------------- helpers
def versions(owner: Engine, listing: UUID) -> tuple[int, int, int | None]:
    with owner.connect() as connection:
        row = connection.execute(
            text(f"SELECT listing_version, price_version, {PRICE} FROM gpu_listings WHERE id = :id"), {"id": listing}
        ).one()
    return row[0], row[1], None if row[2] is None else int(row[2])


def worker_of(owner: Engine, listing: UUID) -> UUID:
    with owner.connect() as connection:
        return connection.execute(text("SELECT worker_id FROM gpu_listings WHERE id = :id"), {"id": listing}).scalar_one()


def blocked_by(owner: Engine, blocker: int) -> int:
    """The pid of a backend waiting for ``blocker``; polls the catalog, never sleeps for a fixed time."""
    deadline = monotonic() + WAIT
    while monotonic() < deadline:
        with owner.connect() as connection:  # a new transaction: pg_stat_activity is cached inside one
            waiting = connection.execute(
                text("SELECT pid FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))"),
                {"blocker": blocker},
            ).scalar()
        if waiting is not None:
            return waiting
        sleep(0.01)
    raise AssertionError("no backend is waiting for the lock holder")


@contextmanager
def held(owner: Engine, name: str) -> Iterator[tuple[Connection, int]]:
    """A transaction that holds the exclusive advisory lock ``name`` until the block ends (then it rolls back)."""
    with owner.connect() as holder:
        holder.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})
        yield holder, holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        holder.rollback()


@contextmanager
def refused(constraint: str) -> Iterator[None]:
    """The statement must fail on exactly this constraint (the guards name it in ``diag``, not in the message)."""
    with pytest.raises(DBAPIError) as caught:
        yield
    assert caught.value.orig.diag.constraint_name == constraint


def params(statement: str, **values: object) -> dict[str, object]:
    return {name: value for name, value in values.items() if f":{name}" in statement}


def wallet_lock(client: UUID) -> str:
    return f"wallet:{client}:31337"


def edit_price(owner: Engine, listing: UUID, price: int | None) -> None:
    with owner.begin() as connection:
        connection.execute(text(f"UPDATE gpu_listings SET {PRICE} = :price WHERE id = :id"), {"price": price, "id": listing})


def pause(owner: Engine, listing: UUID) -> None:
    with owner.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"), {"id": listing})


def set_hold(owner: Engine, worker: UUID) -> None:
    """What the hold setter does: the exclusive Worker lock, then one compare-and-set."""
    with owner.begin() as connection:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": worker},
        )
        connection.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(),"
                " security_hold_version = security_hold_version + 1 WHERE id = :w"
            ),
            {"w": worker},
        )


def fresh(owner: Engine, *, total: int = 4, price: int | None = None) -> tuple[UUID, UUID]:
    with owner.begin() as connection:
        _, worker = add_worker(connection)
        listing = UUID(add_listing(connection, worker, total))
        if price is not None:
            connection.execute(text(f"UPDATE gpu_listings SET {PRICE} = :price WHERE id = :id"), {"price": price, "id": listing})
    return UUID(worker), listing


def raw_commit(connection: Connection, intent_id: UUID, value: QuoteTerms) -> None:
    """Quote terms written by a writer other than the adapter, to reach the guard of section 2.3."""
    connection.execute(
        text(
            "UPDATE escrow_intents SET quote_committed_at = clock_timestamp(), request_sha256 = :sha,"
            f" {PRICE} = :price, price_version = :pv, listing_version = :lv, chain_id = :chain, contract = :contract,"
            " deployment_id = :deployment, escrow_id = :escrow, payer = :payer, payee = :payee, amount = :amount,"
            " expires_at = :expires, provider_ref = :ref, provider_version = :version, payer_binding_id = :binding,"
            " payer_binding_version = :bv WHERE intent_id = :id"
        ),
        {
            "sha": value.request_sha256,
            "price": value.price_per_gpu_second_base_units,
            "pv": value.price_version,
            "lv": value.listing_version,
            "chain": value.deployment.chain_id,
            "contract": value.deployment.contract,
            "deployment": value.deployment.deployment_id,
            "escrow": value.escrow_id,
            "payer": value.payer,
            "payee": value.payee,
            "amount": value.amount,
            "expires": value.expires_at,
            "ref": value.provider_ref,
            "version": value.provider_version,
            "binding": value.payer_binding_id,
            "bv": value.payer_binding_version,
            "id": intent_id,
        },
    )


# ------------------------------------------------------------------------------------------------------ DL-01
def test_dl01_the_upgrade_leaves_one_head_and_untouched_rows(owner: Engine, alembic_config: Config, script) -> None:  # noqa: ANN001, F811
    assert script.get_heads() == ["0029_provider_quarantine_guard"]  # a later revision, approved by name
    assert script.get_revision("0025_provider_registrations").down_revision == REVISION
    assert script.get_revision("0028_dispute_authority").down_revision == "0027_settlement_obligation"
    assert script.get_revision(REVISION).down_revision == PRIOR
    command.upgrade(alembic_config, PRIOR)
    with owner.begin() as connection:
        _, worker = add_worker(connection)
        listing = add_listing(connection, worker)
        before = connection.execute(text("SELECT updated_at FROM gpu_listings WHERE id = :id"), {"id": listing}).scalar_one()

    command.upgrade(alembic_config, REVISION)

    with owner.connect() as connection:
        row = connection.execute(
            text(f"SELECT listing_version, price_version, {PRICE}, updated_at FROM gpu_listings WHERE id = :id"),
            {"id": listing},
        ).one()
        head = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert tuple(row) == (1, 1, None, before)
    assert head == REVISION


def shape(owner: Engine) -> tuple[int, int, int]:
    """(columns, functions, triggers) of this revision that exist."""
    with owner.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT count(*) FROM pg_attribute WHERE attrelid = 'public.gpu_listings'::regclass AND attnum > 0"
                " AND NOT attisdropped AND attname IN ('price_per_gpu_second_base_units', 'listing_version',"
                " 'price_version')"
            )
        ).scalar_one()
        functions = connection.execute(
            text(
                "SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname IN"
                " ('fn_gpu_listings_versions', 'fn_escrow_intents_guard_listing')"
            )
        ).scalar_one()
        triggers = connection.execute(
            text(
                "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal AND tgname IN"
                " ('trg_gpu_listings_versions', 'trg_escrow_intents_guard_listing')"
            )
        ).scalar_one()
    return columns, functions, triggers


@pytest.mark.parametrize("touched", ("priced", "edited", "resized", "quoted"))
def test_dl01_the_downgrade_refuses_once_a_version_could_repeat(  # noqa: ANN001
    owner: Engine, alembic_config: Config, touched: str
) -> None:
    command.upgrade(alembic_config, REVISION)
    worker, listing = fresh(owner)
    if touched == "priced":
        edit_price(owner, listing, 5)
    elif touched == "edited":  # an unpriced Listing, edited once: both versions never go back below 2
        with owner.begin() as connection:
            connection.execute(text("UPDATE gpu_listings SET vram_gb = 40 WHERE id = :id"), {"id": listing})
    elif touched == "quoted":
        edit_price(owner, listing, 2)
        with owner.begin() as connection:
            client = UUID(add_user(connection, "CLIENT"))
            intent = uuid4()
            connection.execute(
                text(
                    "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
                    " duration_seconds, created_at, admit_by) VALUES (:id, :client, 'request-key-1', :listing, 1, 60,"
                    " clock_timestamp(), clock_timestamp() + interval '1 hour')"
                ),
                {"id": intent, "client": client, "listing": listing},
            )
            raw_commit(connection, intent, terms())
    else:  # "resized": any commercial edit of an unpriced Listing is enough
        with owner.begin() as connection:
            connection.execute(text("UPDATE gpu_listings SET total_gpu_count = 3 WHERE id = :id"), {"id": listing})

    with pytest.raises(Exception, match="versions never decrease"):
        command.downgrade(alembic_config, PRIOR)

    assert shape(owner) == (3, 2, 2)
    with owner.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REVISION


def test_dl01_a_pristine_database_can_downgrade_and_upgrade_again(owner: Engine, alembic_config: Config) -> None:
    command.upgrade(alembic_config, REVISION)
    fresh(owner)  # a Listing that was never edited is no obstacle

    command.downgrade(alembic_config, PRIOR)

    assert shape(owner) == (0, 0, 0)
    command.upgrade(alembic_config, REVISION)
    assert shape(owner) == (3, 2, 2)


# ------------------------------------------------------------------------------------------------------ DL-02
def test_dl02_only_an_exact_positive_uint256_integer_is_stored(database: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    for bad in ("1.0", "0.5", "1.5", "0", "-1", str(2**256), "NaN", "Infinity", "-Infinity"):
        with refused("ck_gpu_listings_price_base_units"), database.begin() as connection:
            connection.execute(
                text(f"UPDATE gpu_listings SET {PRICE} = CAST(:value AS numeric) WHERE id = :id"),
                {"value": bad, "id": listing},
            )
    assert versions(database, listing) == (1, 1, None)

    for stored in (1, MAX_U256):
        edit_price(database, listing, stored)
        assert versions(database, listing)[2] == stored


# ------------------------------------------------------------------------------------------------------ DL-03
def test_dl03_each_row_of_the_bump_table(database: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    steps: tuple[tuple[str, tuple[int, int]], ...] = (
        ("gpu_model = 'H100'", (2, 1)),
        ("vram_gb = 40", (3, 1)),
        ("total_gpu_count = 5", (4, 1)),
        ("status = 'PAUSED'", (5, 1)),
        ("status = 'ACTIVE'", (6, 1)),
        (f"{PRICE} = 7", (7, 2)),
        (f"{PRICE} = 8", (8, 3)),
        (f"{PRICE} = NULL", (9, 4)),
        ("gpu_model = gpu_model, vram_gb = vram_gb", (9, 4)),  # a write of equal values
        (f"{PRICE} = NULL", (9, 4)),  # an equal clear
        ("allocated_gpu_count = 1", (9, 4)),
        ("mock_price_per_hour = 12.50", (9, 4)),
        ("allocated_gpu_count = 0, mock_price_per_hour = NULL", (9, 4)),
    )
    for assignment, expected in steps:
        with database.begin() as connection:
            connection.execute(text(f"UPDATE gpu_listings SET {assignment} WHERE id = :id"), {"id": listing})
        assert versions(database, listing)[:2] == expected, assignment


def commercial_terms(owner: Engine, listing: UUID) -> CommercialTerms:
    with owner.connect() as connection:
        row = connection.execute(
            text(f"SELECT gpu_model, vram_gb, total_gpu_count, status, {PRICE} FROM gpu_listings WHERE id = :id"),
            {"id": listing},
        ).one()
    return CommercialTerms(row[0], row[1], row[2], row[3], None if row[4] is None else str(int(row[4])))


def test_dl03_the_trigger_agrees_with_the_application_plan_of_the_same_rule(database: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    for assignment in (
        "gpu_model = 'H100'",
        "vram_gb = 40, total_gpu_count = 6",
        "status = 'PAUSED'",
        f"{PRICE} = 7",
        f"{PRICE} = 7",
        f"{PRICE} = 9, status = 'ACTIVE'",
        "allocated_gpu_count = 2",
        "mock_price_per_hour = 1.25",
        f"{PRICE} = NULL",
        f"{PRICE} = NULL",
    ):
        before, (listing_version, price_version, _) = commercial_terms(database, listing), versions(database, listing)
        with database.begin() as connection:
            connection.execute(text(f"UPDATE gpu_listings SET {assignment} WHERE id = :id"), {"id": listing})
        plan = plan_legacy_change(
            before=before,
            after=commercial_terms(database, listing),
            listing_version=listing_version,
            price_version=price_version,
        )
        assert versions(database, listing)[:2] == (plan.listing_version, plan.price_version), assignment


def test_dl03_a_funded_price_edit_moves_both_versions_by_one_and_leaves_the_rest(database: Engine) -> None:  # noqa: F811
    _, listing = fresh(database, price=3)
    assert versions(database, listing) == (2, 2, 3)


def test_dl03_only_the_database_writes_versions_and_only_the_api_writes_the_price(  # noqa: F811, ANN001
    database: Engine, unit: PostgresUnitOfWork
) -> None:
    worker, listing = fresh(database)
    for statement in (
        "UPDATE gpu_listings SET listing_version = 9 WHERE id = :id",
        "UPDATE gpu_listings SET price_version = 9 WHERE id = :id",
        "INSERT INTO gpu_listings (worker_id, gpu_model, vram_gb, total_gpu_count, price_version)"
        " VALUES (:worker, 'A100', 80, 1, 9)",
        f"INSERT INTO gpu_listings (worker_id, gpu_model, vram_gb, total_gpu_count, {PRICE})"
        " VALUES (:worker, 'A100', 80, 1, 5)",  # decision P1: no INSERT grant on the price
    ):
        with pytest.raises(Exception):  # noqa: B017 - the unit of work hides the driver error
            unit.write(
                lambda tx, statement=statement: tx.execute(
                    text(statement), params(statement, id=listing, worker=worker)
                )
            )
    assert versions(database, listing) == (1, 1, None)
    for statement, kind in (
        ("UPDATE gpu_listings SET listing_version = 9 WHERE id = :id", "ck_gpu_listings_version_managed"),
        ("UPDATE gpu_listings SET price_version = 9 WHERE id = :id", "ck_gpu_listings_version_managed"),
        (
            "INSERT INTO gpu_listings (worker_id, gpu_model, vram_gb, total_gpu_count, listing_version)"
            " VALUES (:worker, 'A100', 80, 1, 2)",
            "ck_gpu_listings_version_managed",
        ),
    ):  # even the owner cannot choose a version
        with refused(kind), database.begin() as connection:
            connection.execute(text(statement), params(statement, id=listing, worker=worker))

    unit.write(lambda tx: tx.execute(text(f"UPDATE gpu_listings SET {PRICE} = 5 WHERE id = :id"), {"id": listing}))

    assert versions(database, listing) == (2, 2, 5)


@pytest.mark.parametrize("which", ("listing_version", "price_version"))
def test_dl03_overflow_refuses_the_whole_write(database: Engine, which: str) -> None:  # noqa: F811
    _, listing = fresh(database, price=3)
    with database.begin() as connection:  # the owner can only reach the maximum by bypassing the trigger
        connection.execute(text("ALTER TABLE gpu_listings DISABLE TRIGGER trg_gpu_listings_versions"))
        connection.execute(text(f"UPDATE gpu_listings SET {which} = {MAX_BIGINT} WHERE id = :id"), {"id": listing})
        connection.execute(text("ALTER TABLE gpu_listings ENABLE TRIGGER trg_gpu_listings_versions"))
    before = versions(database, listing)

    with refused("ck_gpu_listings_version_overflow"), database.begin() as connection:
        connection.execute(text(f"UPDATE gpu_listings SET {PRICE} = 4, vram_gb = 24 WHERE id = :id"), {"id": listing})

    assert versions(database, listing) == before
    with database.connect() as connection:
        assert connection.execute(text("SELECT vram_gb FROM gpu_listings WHERE id = :id"), {"id": listing}).scalar_one() == 80


def listing_unit(engine: Engine) -> PostgresListingUnitOfWork:
    return PostgresListingUnitOfWork(
        sessionmaker(engine),
        worker_record=WorkerProfile,
        listing_record=ListingRecord,
        unavailable_error=lambda: RuntimeError("unavailable"),
    )


@pytest.fixture
def api_engine(database: Engine, logins: Logins) -> Engine:  # noqa: F811
    return logins.track(create_engine(logins.url(API_LOGIN)))


def test_dl03_the_funded_price_write_compares_the_expected_version(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)

    with listing_unit(api_engine) as uow:
        assert uow.listings.get_for_update(listing) is not None
        with pytest.raises(StaleListingVersion):
            uow.listings.set_funded_price(listing, expected_listing_version=7, price_per_gpu_second_base_units=5)
        written = uow.listings.set_funded_price(listing, expected_listing_version=1, price_per_gpu_second_base_units=5)
        assert (written.price_per_gpu_second_base_units, written.listing_version, written.price_version) == (5, 2, 2)
        same = uow.listings.set_funded_price(listing, expected_listing_version=2, price_per_gpu_second_base_units=5)
        assert (same.listing_version, same.price_version) == (2, 2)  # an equal price writes nothing
        uow.commit()
    with listing_unit(api_engine) as uow:
        uow.listings.get_for_update(listing)
        cleared = uow.listings.set_funded_price(listing, expected_listing_version=2, price_per_gpu_second_base_units=None)
        assert (cleared.price_per_gpu_second_base_units, cleared.listing_version, cleared.price_version) == (None, 3, 3)
        uow.commit()
    assert versions(database, listing) == (3, 3, None)


def test_dl03_the_funded_price_write_fails_closed_without_the_trigger(database: Engine, api_engine: Engine) -> None:  # noqa: F811
    _, listing = fresh(database)
    with database.begin() as connection:
        connection.execute(text("ALTER TABLE gpu_listings DISABLE TRIGGER trg_gpu_listings_versions"))
    try:
        with listing_unit(api_engine) as uow:
            uow.listings.get_for_update(listing)
            with pytest.raises(RuntimeError, match="unavailable"):
                uow.listings.set_funded_price(listing, expected_listing_version=1, price_per_gpu_second_base_units=5)
    finally:
        with database.begin() as connection:
            connection.execute(text("ALTER TABLE gpu_listings ENABLE TRIGGER trg_gpu_listings_versions"))
    assert versions(database, listing) == (1, 1, None)


@pytest.mark.parametrize("which", ("listing_version", "price_version"))
def test_dl03_the_funded_price_write_refuses_an_exhausted_version(  # noqa: F811
    database: Engine, api_engine: Engine, which: str
) -> None:
    _, listing = fresh(database, price=3)
    with database.begin() as connection:
        connection.execute(text("ALTER TABLE gpu_listings DISABLE TRIGGER trg_gpu_listings_versions"))
        connection.execute(text(f"UPDATE gpu_listings SET {which} = {MAX_BIGINT} WHERE id = :id"), {"id": listing})
        connection.execute(text("ALTER TABLE gpu_listings ENABLE TRIGGER trg_gpu_listings_versions"))
    expected = versions(database, listing)[0]

    with listing_unit(api_engine) as uow:
        uow.listings.get_for_update(listing)
        with pytest.raises(ListingVersionExhausted):
            uow.listings.set_funded_price(listing, expected_listing_version=expected, price_per_gpu_second_base_units=4)
    assert versions(database, listing)[2] == 3


# ------------------------------------------------------------------------------------------------------ DL-04
def test_dl04_a_price_edit_that_committed_first_refuses_the_commit(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    edit_price(database, listing, 3)  # versions 3 and 3 now; the terms still state 2 and 2

    refused = commit(store, client, intent_id, terms())
    assert (refused.result, refused.quote) == (QuoteResult.LISTING_CHANGED, None)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote is None
    assert commit(store, client, intent_id, terms(price_per_gpu_second_base_units=3, price_version=3, listing_version=3, amount=180)).result is QuoteResult.COMMITTED


def test_dl04_an_edit_in_flight_makes_the_waiting_commit_see_the_new_price(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool, database.connect() as editor:
        editor.execute(text(f"UPDATE gpu_listings SET {PRICE} = 3 WHERE id = :id"), {"id": listing})  # uncommitted
        pid = editor.execute(text("SELECT pg_backend_pid()")).scalar_one()
        waiting = pool.submit(commit, store, client, intent_id, terms())
        blocked_by(database, pid)
        editor.commit()

        outcome = waiting.result(WAIT)

    assert (outcome.result, outcome.quote) == (QuoteResult.LISTING_CHANGED, None)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote is None


def test_dl04_a_commit_in_flight_holds_the_price_it_read_and_the_edit_waits(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=2) as pool, held(database, wallet_lock(client)) as (_, holder):
        calling = pool.submit(commit, store, client, intent_id, terms())
        backend = blocked_by(database, holder)  # the Listing row is locked by now, the wallet lock is not
        editing = pool.submit(edit_price, database, listing, 3)
        blocked_by(database, backend)

    outcome = calling.result(WAIT)
    editing.result(WAIT)
    assert outcome.result is QuoteResult.COMMITTED and outcome.quote.terms == terms()
    assert versions(database, listing) == (3, 3, 3)
    later = release(store, client, intent_id)  # the stored terms are history now
    assert (later.result, later.quote) == (QuoteResult.LISTING_CHANGED, None)


# ------------------------------------------------------------------------------------------------------ DL-05
@pytest.mark.parametrize(("edit", "refused"), (("price", QuoteResult.LISTING_CHANGED), ("pause", QuoteResult.LISTING_UNAVAILABLE)))
@pytest.mark.parametrize("call", ("publish", "release"))
def test_dl05_no_signature_leaves_after_the_edit_committed(  # noqa: ANN001, F811
    database, store, market, edit: str, refused: QuoteResult, call: str
) -> None:
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    if call == "release":
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED

    edit_price(database, listing, 3) if edit == "price" else pause(database, listing)

    for outcome in (sign(store, client, intent_id), release(store, client, intent_id)):
        assert (outcome.result, outcome.quote) == (refused, None)
    record = store.read_intent(intent_id=intent_id, client_id=client)  # the history is kept, no signature with it
    assert record.quote.terms == terms() and record.quote.published is (call == "release")


@pytest.mark.parametrize("edit", ("price", "pause"))
def test_dl05_a_publication_in_flight_is_the_last_signature_before_the_edit(database, store, market, edit: str) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    change = (lambda: edit_price(database, listing, 3)) if edit == "price" else (lambda: pause(database, listing))
    with ThreadPoolExecutor(max_workers=2) as pool, held(database, wallet_lock(client)) as (_, holder):
        publishing = pool.submit(sign, store, client, intent_id)
        backend = blocked_by(database, holder)
        editing = pool.submit(change)
        blocked_by(database, backend)

    assert publishing.result(WAIT).result is QuoteResult.PUBLISHED
    editing.result(WAIT)
    again = release(store, client, intent_id)
    assert (again.result, again.quote) == (
        QuoteResult.LISTING_CHANGED if edit == "price" else QuoteResult.LISTING_UNAVAILABLE,
        None,
    )


@pytest.mark.parametrize("call", ("publish", "release"))
def test_dl05_an_edit_in_flight_makes_the_waiting_call_refuse(database, store, market, call: str) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    if call == "release":
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    with ThreadPoolExecutor(max_workers=1) as pool, database.connect() as editor:
        editor.execute(text(f"UPDATE gpu_listings SET {PRICE} = 3 WHERE id = :id"), {"id": listing})
        pid = editor.execute(text("SELECT pg_backend_pid()")).scalar_one()
        waiting = pool.submit(sign if call == "publish" else release, store, client, intent_id)
        blocked_by(database, pid)
        editor.commit()

        outcome = waiting.result(WAIT)

    assert (outcome.result, outcome.quote) == (QuoteResult.LISTING_CHANGED, None)


# ------------------------------------------------------------------------------------------------------ DL-06
def test_dl06_a_direct_quote_write_with_stale_terms_is_refused_by_the_guard(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market

    def intent(key: str, **request: int) -> UUID:
        return store.create_intent(new_intent(market, request_key=key, **request)).intent.intent_id

    stale = {
        "listing_version": terms(listing_version=1),
        "price_version": terms(price_version=1),
        "price": terms(price_per_gpu_second_base_units=3, amount=180),
        "amount": terms(amount=121),
    }
    for name, value in stale.items():
        with refused("trg_escrow_intents_guard_listing"), database.begin() as connection:
            raw_commit(connection, intent(f"request-key-{name}"), value)
    too_many = intent("request-key-count", requested_gpu_count=5)  # the Listing has 4
    with refused("trg_escrow_intents_guard_listing"), database.begin() as connection:
        raw_commit(connection, too_many, terms(amount=2 * 5 * 60))

    exact = intent("request-key-exact")
    with database.begin() as connection:  # the same write with the current terms is allowed
        raw_commit(connection, exact, terms())
    assert store.read_intent(intent_id=exact, client_id=client).quote.terms == terms()

    pause(database, listing)
    with refused("trg_escrow_intents_guard_listing"), database.begin() as connection:
        raw_commit(connection, intent("request-key-paused"), terms(escrow_id=b"\x0a" * 32))


def test_dl06_the_guard_fires_only_when_terms_are_first_committed(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert publish_quote(store, client, intent_id).result is QuoteResult.PUBLISHED

    edit_price(database, listing, 3)

    # Publication wrote only signature columns, so the guard (first commit of terms) never saw it; the adapter refuses.
    assert sign(store, client, intent_id).quote is None


def publish_quote(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID):  # noqa: ANN201
    commit(store, client, intent_id, terms())
    return sign(store, client, intent_id)


# ------------------------------------------------------------------------------------------------------ DL-07
def test_dl07_allocation_and_a_mock_price_edit_move_no_version_and_do_not_deadlock(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=2) as pool, held(database, wallet_lock(client)) as (_, holder):
        calling = pool.submit(commit, store, client, intent_id, terms())
        backend = blocked_by(database, holder)

        def allocate() -> None:
            with database.begin() as connection:
                connection.execute(
                    text("UPDATE gpu_listings SET allocated_gpu_count = 1, mock_price_per_hour = 9 WHERE id = :id"),
                    {"id": listing},
                )

        allocating = pool.submit(allocate)
        blocked_by(database, backend)

    assert calling.result(WAIT).result is QuoteResult.COMMITTED
    allocating.result(WAIT)  # a deadlock would raise here
    assert versions(database, listing) == (2, 2, 2)
    assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    with database.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET allocated_gpu_count = 0 WHERE id = :id"), {"id": listing})
    assert release(store, client, intent_id).result is QuoteResult.ALREADY_PUBLISHED


# ------------------------------------------------------------------------------------------------------ DL-08
# Admission (B-ADMIT) does not exist yet: its two checks are specified in section 4.2 and are not tested here.
@pytest.mark.parametrize("call", ("commit", "publish", "release"))
def test_dl08_a_hold_that_committed_first_refuses_every_call_but_not_the_readback(database, store, market, call: str) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    if call != "commit":
        assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    if call == "release":
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED

    set_hold(database, worker_of(database, listing))

    attempt = {
        "commit": lambda: commit(store, client, intent_id, terms()),
        "publish": lambda: sign(store, client, intent_id),
        "release": lambda: release(store, client, intent_id),
    }[call]()
    assert (attempt.result, attempt.quote) == (QuoteResult.LISTING_UNAVAILABLE, None)
    record = store.read_intent(intent_id=intent_id, client_id=client)  # evidence only; never a signature
    assert record is not None and (record.quote is None) is (call == "commit")
    assert store.read_intent_by_key(client_id=client, request_key="request-key-1") is not None


def test_dl08_a_decided_intent_keeps_its_own_refusal_while_the_worker_is_held(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    abort(database, intent_id)

    set_hold(database, worker_of(database, listing))

    for outcome in (release(store, client, intent_id), sign(store, client, intent_id)):
        assert (outcome.result, outcome.quote) == (QuoteResult.NOT_PENDING, None)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote.terms == terms()


def prepare_call(store, client, intent_id, call: str):  # noqa: ANN001, ANN201
    """The state a call starts from, and the call itself."""
    if call != "commit":
        assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    if call == "release":
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    return {
        "commit": lambda: commit(store, client, intent_id, terms()),
        "publish": lambda: sign(store, client, intent_id),
        "release": lambda: release(store, client, intent_id),
    }[call]


@pytest.mark.parametrize("call", ("commit", "publish", "release"))
def test_dl08_a_hold_in_flight_makes_the_waiting_call_refuse(database, store, market, call: str) -> None:  # noqa: ANN001, F811
    client, listing = market
    worker = worker_of(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    attempt = prepare_call(store, client, intent_id, call)
    with ThreadPoolExecutor(max_workers=1) as pool, database.connect() as setter:
        setter.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": worker},
        )
        setter.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(),"
                " security_hold_version = security_hold_version + 1 WHERE id = :w"
            ),
            {"w": worker},
        )
        pid = setter.execute(text("SELECT pg_backend_pid()")).scalar_one()
        waiting = pool.submit(attempt)
        blocked_by(database, pid)  # the shared fence waits for the setter's exclusive lock
        setter.commit()

        outcome = waiting.result(WAIT)

    assert (outcome.result, outcome.quote) == (QuoteResult.LISTING_UNAVAILABLE, None)


@pytest.mark.parametrize(
    ("call", "expected"),
    (
        ("commit", QuoteResult.COMMITTED),
        ("publish", QuoteResult.PUBLISHED),
        ("release", QuoteResult.ALREADY_PUBLISHED),
    ),
)
def test_dl08_a_call_in_flight_finishes_and_the_hold_waits_behind_it(  # noqa: ANN001, F811
    database, store, market, call: str, expected: QuoteResult
) -> None:
    client, listing = market
    worker = worker_of(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    attempt = prepare_call(store, client, intent_id, call)
    with ThreadPoolExecutor(max_workers=2) as pool, held(database, wallet_lock(client)) as (_, holder):
        calling = pool.submit(attempt)
        backend = blocked_by(database, holder)  # holds the shared Worker fence
        setting = pool.submit(set_hold, database, worker)
        blocked_by(database, backend)

    assert calling.result(WAIT).result is expected
    setting.result(WAIT)
    after = release(store, client, intent_id)
    assert (after.result, after.quote) == (QuoteResult.LISTING_UNAVAILABLE, None)


# ------------------------------------------------------------------------- R289-01: exact guard identity
def test_dl10_the_pinned_definitions_are_what_postgres_prints(database: Engine) -> None:  # noqa: F811
    with database.connect() as connection:
        definitions = {
            row.conname: readiness.squash(row.definition)
            for row in connection.execute(
                text(
                    "SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint"
                    " WHERE conrelid = 'public.gpu_listings'::regclass AND contype = 'c'"
                    " AND conname IN ('ck_gpu_listings_price_base_units', 'ck_gpu_listings_versions')"
                )
            )
        }
        predicate = connection.execute(
            text(
                "SELECT substring(pg_get_triggerdef(oid), ' WHEN (.*) EXECUTE (FUNCTION|PROCEDURE) ')"
                " FROM pg_trigger WHERE tgname = 'trg_escrow_intents_guard_listing' AND NOT tgisinternal"
            )
        ).scalar_one()
    assert definitions == readiness.LISTING_CHECK_DEFINITIONS
    assert readiness.squash(predicate) == readiness.QUOTE_GUARD_PREDICATE
    with database.connect() as connection:
        assert readiness.listing_version_problems(connection) == []


@pytest.mark.parametrize(
    ("statement", "expected"),
    (
        (
            "ALTER TABLE public.gpu_listings DROP CONSTRAINT ck_gpu_listings_versions,"
            " ADD CONSTRAINT ck_gpu_listings_versions CHECK (true)",
            Problem(ProblemCode.LISTING_CHECK_SHAPE, "ck_gpu_listings_versions"),
        ),
        (
            "ALTER TABLE public.gpu_listings DROP CONSTRAINT ck_gpu_listings_price_base_units,"
            " ADD CONSTRAINT ck_gpu_listings_price_base_units CHECK (true)",
            Problem(ProblemCode.LISTING_CHECK_SHAPE, "ck_gpu_listings_price_base_units"),
        ),
        (
            # Collides with the canonical text under a lossy normalization (casts and grouping dropped), yet it lets
            # fractional prices through after the double conversion.
            "ALTER TABLE public.gpu_listings DROP CONSTRAINT ck_gpu_listings_price_base_units,"
            " ADD CONSTRAINT ck_gpu_listings_price_base_units CHECK (price_per_gpu_second_base_units IS NULL OR"
            " (price_per_gpu_second_base_units > 0 AND price_per_gpu_second_base_units <= "
            "115792089237316195423570985008687907853269984665640564039457584007913129639935"
            " AND scale(price_per_gpu_second_base_units::bigint::numeric) = 0))",
            Problem(ProblemCode.LISTING_CHECK_SHAPE, "ck_gpu_listings_price_base_units"),
        ),
        (
            "ALTER TABLE public.gpu_listings DROP CONSTRAINT ck_gpu_listings_versions,"
            " ADD CONSTRAINT ck_gpu_listings_versions CHECK (listing_version > 0 OR price_version > 0)",
            Problem(ProblemCode.LISTING_CHECK_SHAPE, "ck_gpu_listings_versions"),
        ),
        (
            "DROP TRIGGER trg_escrow_intents_guard_listing ON public.escrow_intents;"
            " CREATE TRIGGER trg_escrow_intents_guard_listing BEFORE UPDATE ON public.escrow_intents"
            " FOR EACH ROW WHEN (false) EXECUTE FUNCTION public.fn_escrow_intents_guard_listing()",
            Problem(ProblemCode.GUARD_SHAPE, "trg_escrow_intents_guard_listing"),
        ),
        (
            "DROP TRIGGER trg_escrow_intents_guard_listing ON public.escrow_intents;"
            " CREATE TRIGGER trg_escrow_intents_guard_listing BEFORE UPDATE ON public.escrow_intents"
            " FOR EACH ROW WHEN (OLD.quote_committed_at IS NULL) EXECUTE FUNCTION"
            " public.fn_escrow_intents_guard_listing()",
            Problem(ProblemCode.GUARD_SHAPE, "trg_escrow_intents_guard_listing"),
        ),
    ),
    ids=("versions-check-true", "price-check-true", "price-lossy-cast", "versions-or", "when-false", "when-wider"),
)
def test_dl10_a_same_name_wrong_definition_is_drift(database: Engine, statement: str, expected: Problem) -> None:  # noqa: F811
    with database.connect() as connection:
        for part in statement.split(";"):
            connection.execute(text(part))
        found = readiness.listing_version_problems(connection)
        connection.rollback()  # the original definitions are back
    assert expected in found
    with database.connect() as connection:
        assert readiness.listing_version_problems(connection) == []


# -------------------------------------------------------------- R289-02: no commercial path over a broken guard
def break_guard(owner: Engine, mode: str) -> Callable[[], None]:
    with owner.connect() as connection:
        body = connection.execute(
            text("SELECT prosrc FROM pg_proc WHERE proname = 'fn_gpu_listings_versions'")
        ).scalar_one()
    with owner.begin() as connection:
        if mode == "disabled":
            connection.execute(text("ALTER TABLE public.gpu_listings DISABLE TRIGGER trg_gpu_listings_versions"))
        else:
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION public.fn_gpu_listings_versions() RETURNS trigger LANGUAGE plpgsql"
                    " SECURITY INVOKER SET search_path = pg_catalog AS $x$ BEGIN RETURN NEW; END; $x$"
                )
            )

    def restore() -> None:
        with owner.begin() as connection:
            connection.execute(text("ALTER TABLE public.gpu_listings ENABLE TRIGGER trg_gpu_listings_versions"))
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION public.fn_gpu_listings_versions() RETURNS trigger LANGUAGE plpgsql"
                    f" SECURITY INVOKER SET search_path = pg_catalog AS $restore${body}$restore$"
                )
            )

    return restore


@pytest.mark.parametrize("mode", ("disabled", "substituted"))
def test_dl11_no_listing_write_goes_through_a_broken_version_guard(  # noqa: F811
    database: Engine, api_engine: Engine, mode: str
) -> None:
    _, listing = fresh(database, price=3)
    before = versions(database, listing)
    restore = break_guard(database, mode)
    try:
        for write in (
            lambda uow: uow.listings.set_status(listing, "PAUSED"),
            lambda uow: uow.listings.update(listing, {"total_gpu_count": 6}),
            lambda uow: uow.listings.set_funded_price(listing, expected_listing_version=before[0], price_per_gpu_second_base_units=4),
            lambda uow: uow.listings.set_funded_price(listing, expected_listing_version=before[0], price_per_gpu_second_base_units=3),
            lambda uow: uow.listings.set_funded_price(listing, expected_listing_version=99, price_per_gpu_second_base_units=3),
        ):
            with listing_unit(api_engine) as uow:
                uow.listings.get_for_update(listing)
                with pytest.raises(RuntimeError, match="unavailable"):
                    write(uow)
        with database.connect() as connection:
            row = connection.execute(
                text("SELECT status, total_gpu_count FROM gpu_listings WHERE id = :id"), {"id": listing}
            ).one()
        assert tuple(row) == ("ACTIVE", 4) and versions(database, listing) == before  # no partial change
    finally:
        restore()
    with listing_unit(api_engine) as uow:  # the same writes work again once the guard is whole
        uow.listings.get_for_update(listing)
        uow.listings.set_status(listing, "PAUSED")
        uow.commit()
    assert versions(database, listing)[:2] == (before[0] + 1, before[1])


@pytest.mark.parametrize("mode", ("disabled", "substituted"))
@pytest.mark.parametrize("call", ("commit", "publish", "release"))
def test_dl11_stale_terms_never_yield_a_quote_over_a_broken_version_guard(  # noqa: ANN001, F811
    database, store, market, mode: str, call: str
) -> None:
    client, listing = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    attempt = prepare_call(store, client, intent_id, call)
    restore = break_guard(database, mode)
    try:
        with database.begin() as connection:  # a commercial change that moves no version because the guard is broken
            connection.execute(text("UPDATE gpu_listings SET vram_gb = 40 WHERE id = :id"), {"id": listing})
        assert versions(database, listing) == (2, 2, 2)
        with pytest.raises(IntentStoreUnavailable):
            attempt()
        record = store.read_intent(intent_id=intent_id, client_id=client)  # nothing durable was written by the call
        assert (record.quote is None) is (call == "commit") and (call != "publish" or not record.quote.published)
    finally:
        restore()


def test_dl11_the_real_role_works_over_the_correct_guard(database, api_engine, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    with listing_unit(api_engine) as uow:
        uow.listings.get_for_update(listing)
        uow.listings.set_status(listing, "PAUSED")
        uow.listings.set_status(listing, "ACTIVE")
        uow.listings.update(listing, {"total_gpu_count": 8})
        uow.commit()
    assert versions(database, listing) == (5, 2, 2)  # three commercial changes after the funded price (2, 2)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    fresh_terms = terms(listing_version=5)
    assert commit(store, client, intent_id, fresh_terms).result is QuoteResult.COMMITTED


def test_dl11_the_supported_pre_0024_path_needs_no_version_trigger(  # noqa: F811
    owner: Engine, alembic_config: Config, logins: Logins
) -> None:
    command.upgrade(alembic_config, PRIOR)
    _, listing = fresh(owner)
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    with listing_unit(engine) as uow:
        uow.listings.get_for_update(listing)
        assert uow.listings.update(listing, {"total_gpu_count": 6}).total_gpu_count == 6
        uow.commit()


# ------------------------------------------------------------------------------------------------------ DL-09
@pytest.mark.skip(
    reason="DL-09 needs provider_registrations and the provider and payee check (B04B-P, TV2 and TV3); neither exists"
    " yet. NOT_RUN, never a pass."
)
def test_dl09_payer_and_provider_rebind_and_registry_writes_against_the_quote_calls() -> None:
    raise AssertionError("not implemented: blocked on B04B-P")
