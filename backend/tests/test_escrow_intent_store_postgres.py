"""``0023_escrow_intent_schema``, ``repositories/escrow_intents.py`` and ``pin_attachment`` on real PostgreSQL.

``gpm_api_app`` does every call. Object bytes are not involved: version ids are strings the adapter would return. Only
the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import (
    CreateResult,
    NewIntent,
    PublishResult,
    QuoteTerms,
)
from gpu_marketplace.repositories.escrow_intents import PostgresEscrowIntentStore
from gpu_marketplace.repositories.storage import PostgresStorageRepository
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.storage.ports import (
    ArtifactErrorCode,
    AttachmentRef,
    IntentState,
)
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import add_listing, add_user, add_worker
from test_storage_repository_postgres import LIMITS, _race, finished, rejected

REVISION = "0023_escrow_intent_schema"
STREAM = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
SIGNATURE = b"\x07" * 65


@pytest.fixture
def database(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def unit(database: Engine, logins: Logins) -> Iterator[PostgresUnitOfWork]:  # noqa: F811
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    yield PostgresUnitOfWork(
        sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
    )


@pytest.fixture
def store(unit: PostgresUnitOfWork) -> PostgresEscrowIntentStore:
    return PostgresEscrowIntentStore(unit, admission_ttl=timedelta(minutes=60))


@pytest.fixture
def storage(unit: PostgresUnitOfWork) -> PostgresStorageRepository:
    return PostgresStorageRepository(unit, replace(LIMITS, temp_quota_bytes=1000, global_physical_bytes=4000))


@pytest.fixture
def market(database: Engine) -> tuple[UUID, UUID]:
    """A Client and a Listing."""
    with database.begin() as connection:
        client = UUID(add_user(connection, "CLIENT"))
        worker = add_worker(connection, add_user(connection, "WORKER"))
        listing = UUID(add_listing(connection, worker))
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, 31337, :address, 1)"
            ),
            {"id": UUID(int=7), "user": client, "address": b"\x04" * 20},
        )
    return client, listing


def new_intent(market: tuple[UUID, UUID], **overrides: object) -> NewIntent:
    base = NewIntent(market[0], "request-key-1", market[1], 1, 60, None)
    return replace(base, **overrides)  # type: ignore[arg-type]


def terms(**overrides: object) -> QuoteTerms:
    base = QuoteTerms(
        request_sha256=b"\x01" * 32,
        price_per_gpu_second_base_units=2,
        price_version=1,
        listing_version=1,
        deployment=STREAM,
        escrow_id=b"\x03" * 32,
        payer=b"\x04" * 20,
        payee=b"\x05" * 20,
        amount=2**255,
        expires_at=1_800_000_000,
        provider_ref=b"\x06" * 32,
        provider_version=1,
        payer_binding_id=UUID(int=7),
        attachment=None,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def publish(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID, value: QuoteTerms):  # noqa: ANN201
    return store.publish_quote(intent_id=intent_id, client_id=client, terms=value, signature=SIGNATURE)


def abort(database: Engine, intent_id: UUID) -> None:
    """B-ADMIT does not exist yet: the owner decides the intent."""
    with database.begin() as connection:
        connection.execute(
            text(
                "UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp()"
                " WHERE intent_id = :id"
            ),
            {"id": intent_id},
        )


def test_create_replays_only_the_identical_request(store, market) -> None:  # noqa: ANN001
    first = store.create_intent(new_intent(market))

    assert first.result is CreateResult.CREATED
    assert first.intent.state is IntentState.PENDING
    assert first.intent.admit_by - first.intent.created_at == timedelta(minutes=60)
    again = store.create_intent(new_intent(market))
    assert (again.result, again.intent) == (CreateResult.REPLAYED, first.intent)
    for change in ({"requested_gpu_count": 2}, {"duration_seconds": 61}, {"attachment_object_id": uuid4()}):
        assert store.create_intent(new_intent(market, **change)).result is CreateResult.IDEMPOTENCY_CONFLICT
    missing = new_intent(market, request_key="request-key-2", listing_id=uuid4())
    assert store.create_intent(missing).result is CreateResult.LISTING_NOT_FOUND
    client = market[0]
    assert store.read_intent_by_key(client_id=client, request_key="request-key-1").intent == first.intent
    assert store.read_intent_by_key(client_id=client, request_key="request-key-2") is None
    assert store.read_intent(intent_id=first.intent.intent_id, client_id=uuid4()) is None


def test_concurrent_creates_of_one_key_make_one_intent(store, market) -> None:  # noqa: ANN001
    for attempt in range(5):
        request = new_intent(market, request_key=f"request-key-{attempt}")

        outcomes = _race(*[lambda: store.create_intent(request)] * 2)

        assert sorted(outcome.result for outcome in outcomes) == [CreateResult.CREATED, CreateResult.REPLAYED]
        assert outcomes[0].intent == outcomes[1].intent


def test_a_quote_is_published_once_and_replayed_by_its_terms(store, market) -> None:  # noqa: ANN001
    client = market[0]
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    published = publish(store, client, intent_id, terms())

    assert published.result is PublishResult.PUBLISHED
    assert published.quote.terms == terms() and published.quote.signature == SIGNATURE
    other_signature = store.publish_quote(
        intent_id=intent_id, client_id=client, terms=terms(), signature=b"\x08" * 65
    )
    assert (other_signature.result, other_signature.quote) == (PublishResult.ALREADY_PUBLISHED, published.quote)
    assert publish(store, client, intent_id, terms(amount=1)).result is PublishResult.QUOTE_CONFLICT
    assert publish(store, uuid4(), intent_id, terms()).result is PublishResult.INTENT_NOT_FOUND
    assert store.read_intent(intent_id=intent_id, client_id=client).quote == published.quote


def test_one_escrow_id_serves_one_intent(store, market) -> None:  # noqa: ANN001
    client = market[0]
    ids = [store.create_intent(new_intent(market, request_key=f"request-key-{n}")).intent.intent_id for n in (1, 2)]

    outcomes = _race(*[lambda intent_id=intent_id: publish(store, client, intent_id, terms()) for intent_id in ids])

    assert sorted(outcome.result for outcome in outcomes) == [PublishResult.PUBLISHED, PublishResult.QUOTE_CONFLICT]


def test_publish_refuses_a_late_or_decided_intent(database, unit, store, market) -> None:  # noqa: ANN001
    client = market[0]
    late = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(microseconds=1))
    expired = late.create_intent(new_intent(market)).intent.intent_id
    decided = store.create_intent(new_intent(market, request_key="request-key-2")).intent.intent_id
    abort(database, decided)

    assert publish(store, client, expired, terms()).result is PublishResult.DEADLINE_PASSED
    assert publish(store, client, decided, terms()).result is PublishResult.NOT_PENDING


def revoke_binding(database: Engine) -> None:
    """What a rebind does to the old binding."""
    with database.begin() as connection:
        connection.execute(text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp()"))


def test_a_quote_needs_the_current_payer_binding(database, store, market) -> None:  # noqa: ANN001
    client = market[0]
    first = store.create_intent(new_intent(market)).intent.intent_id
    second = store.create_intent(new_intent(market, request_key="request-key-2")).intent.intent_id
    for wrong in ({"payer_binding_id": uuid4()}, {"payer": b"\x09" * 20}):
        assert publish(store, client, first, terms(**wrong)).result is PublishResult.PAYER_BINDING_STALE
    assert publish(store, client, first, terms()).result is PublishResult.PUBLISHED

    revoke_binding(database)

    for intent_id, escrow_id in ((first, b"\x03" * 32), (second, b"\x0a" * 32)):
        outcome = publish(store, client, intent_id, terms(escrow_id=escrow_id))
        assert (outcome.result, outcome.quote) == (PublishResult.PAYER_BINDING_STALE, None)
    assert store.read_intent(intent_id=second, client_id=client).quote is None
    abort(database, first)
    assert publish(store, client, first, terms()).result is PublishResult.ALREADY_PUBLISHED


def test_a_pin_holds_the_chosen_object_and_fixes_the_quote(database, store, storage, market) -> None:  # noqa: ANN001
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    assert publish(store, client, intent_id, terms(attachment=ref)).result is PublishResult.PIN_MISMATCH

    pin = storage.pin(client, intent_id, ref)

    assert (pin.intent_id, pin.ref) == (intent_id, ref)
    assert storage.pin(client, intent_id, ref) == pin
    rejected(lambda: storage.mark_delete(client, ref.object_id), ArtifactErrorCode.OBJECT_HELD)
    assert publish(store, client, intent_id, terms()).result is PublishResult.PIN_MISMATCH
    assert publish(store, client, intent_id, terms(attachment=ref)).result is PublishResult.PUBLISHED
    record = store.read_intent(intent_id=intent_id, client_id=client)
    assert record.pinned == ref and record.quote.terms.attachment == ref
    assert storage.pin(client, intent_id, ref) == pin

    abort(database, intent_id)

    rejected(lambda: storage.pin(client, intent_id, ref), ArtifactErrorCode.ATTACHMENT_RELEASED)
    storage.mark_delete(client, ref.object_id)


def test_pin_refusals(store, storage, market) -> None:  # noqa: ANN001
    client = market[0]
    ref = finished(storage, client).ref
    plain = store.create_intent(new_intent(market)).intent.intent_id
    chosen = store.create_intent(
        new_intent(market, request_key="request-key-2", attachment_object_id=ref.object_id)
    ).intent.intent_id
    other = AttachmentRef(uuid4(), ref.content_version, ref.sha256, ref.size_bytes)

    rejected(lambda: storage.pin(client, uuid4(), ref), ArtifactErrorCode.INTENT_NOT_FOUND)
    rejected(lambda: storage.pin(uuid4(), chosen, ref), ArtifactErrorCode.INTENT_NOT_FOUND)
    rejected(lambda: storage.pin(client, plain, ref), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    rejected(lambda: storage.pin(client, chosen, other), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    rejected(
        lambda: storage.pin(client, chosen, replace(ref, content_version="other")),
        ArtifactErrorCode.OBJECT_VERSION_CONFLICT,
    )
    storage.mark_delete(client, ref.object_id)
    rejected(lambda: storage.pin(client, chosen, ref), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)


def test_a_pin_and_a_delete_never_both_win(store, storage, market) -> None:  # noqa: ANN001
    client = market[0]
    for attempt in range(4):
        ref = finished(storage, client, f"upload-key-{attempt}").ref
        intent_id = store.create_intent(
            new_intent(market, request_key=f"request-key-{attempt}", attachment_object_id=ref.object_id)
        ).intent.intent_id

        pinned, deleted = _race(
            lambda: storage.pin(client, intent_id, ref),
            lambda: storage.mark_delete(client, ref.object_id),
        )

        assert (deleted is ArtifactErrorCode.OBJECT_HELD) != (pinned is ArtifactErrorCode.OBJECT_VERSION_CONFLICT)


def test_the_api_cannot_decide_or_rewrite_an_intent(database, unit, store, market) -> None:  # noqa: ANN001
    client = market[0]
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    publish(store, client, intent_id, terms())

    for statement in (
        "UPDATE escrow_intents SET state = 'ADMITTED'",
        "UPDATE escrow_intents SET duration_seconds = 1",
        "DELETE FROM escrow_intents",
        "UPDATE storage_attachment_pins SET content_version = 'x'",
    ):
        with pytest.raises(Exception):  # noqa: B017 - the unit of work hides the driver error
            unit.write(lambda tx: tx.execute(text(statement)))
    with pytest.raises(DBAPIError), database.begin() as connection:  # even the owner cannot reprice
        connection.execute(text("UPDATE escrow_intents SET amount = 1"))
