"""``0023_escrow_intent_schema``, ``repositories/escrow_intents.py`` and ``pin_attachment`` on real PostgreSQL.

``gpm_api_app`` does every call. Object bytes are not involved: version ids are strings the adapter would return. Only
the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from time import sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.escrow_intents.ports import (
    CreateResult,
    NewIntent,
    QuoteResult,
    QuoteTerms,
)
from gpu_marketplace.repositories.escrow_intents import PostgresEscrowIntentStore
from gpu_marketplace.repositories.storage import PostgresStorageRepository
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    Abandon,
    CommitUnknown,
    PostgresUnitOfWork,
)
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
from test_storage_repository_postgres import LIMITS, _race, finished, finished_durable, rejected

REVISION = "0025_provider_registrations"  # the provider fence of a NEW commit reads the B04B-P tables
STREAM = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
REGISTRY = DeploymentKey(31337, b"\x33" * 20, b"\xee" * 32)  # the GPURegistry stream of the manifest (not the JobEscrow's)
REGISTERED_TOPIC = (0xA7).to_bytes(32, "big")
REGISTRY_BOUND = timedelta(hours=1)
WORKER_BINDING = UUID(int=0x5EED)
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
    return PostgresEscrowIntentStore(
        unit, admission_ttl=timedelta(minutes=60), registry=REGISTRY, registry_freshness_bound=REGISTRY_BOUND
    )


@pytest.fixture
def storage(unit: PostgresUnitOfWork) -> PostgresStorageRepository:
    return PostgresStorageRepository(unit, replace(LIMITS, temp_quota_bytes=1000, global_physical_bytes=4000))


@pytest.fixture
def market(database: Engine) -> tuple[UUID, UUID]:
    """A Client and a Listing."""
    with database.begin() as connection:
        client = UUID(add_user(connection, "CLIENT"))
        _, worker = add_worker(connection)
        listing = UUID(add_listing(connection, worker))
        # A funded Listing: setting the price moves both versions from 1 to 2 (the version trigger of 0024).
        connection.execute(
            text("UPDATE gpu_listings SET price_per_gpu_second_base_units = 2 WHERE id = :id"), {"id": listing}
        )
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, 31337, :address, 1)"
            ),
            {"id": UUID(int=7), "user": client, "address": b"\x04" * 20},
        )
    seed_current_provider(database, worker)
    return client, listing


def _registry_key() -> dict[str, object]:
    return {"chain": REGISTRY.chain_id, "contract": REGISTRY.contract, "deployment": REGISTRY.deployment_id}


def seed_current_provider(owner: Engine, worker: str | UUID, *, provider_ref: bytes = b"\x06" * 32, version: int = 1,
                          payee: bytes = b"\x05" * 20) -> None:
    """What the Indexer would have projected for the Worker on the registry stream: the finalized, active registration
    of ``terms()``'s provider, the Worker account's ACTIVE binding for the payee, the registration's event and block, a
    checkpoint at that block and the verified observation of that very head. Owner rows with triggers off: fixture
    authority, not a production path."""
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        account = connection.execute(text("SELECT user_id FROM workers WHERE id = :id"), {"id": worker}).scalar_one()
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, :chain, :address, 1)"
            ),
            {"id": WORKER_BINDING, "user": account, "chain": REGISTRY.chain_id, "address": payee},
        )
        for number in (20, 21):
            connection.execute(
                text(
                    "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                    " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, :number)"
                ),
                _registry_key()
                | {"number": number, "hash": number.to_bytes(32, "big"), "parent": (number - 1).to_bytes(32, "big")},
            )
        registered = (1021).to_bytes(32, "big")
        connection.execute(
            text(
                "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number, block_hash,"
                " topics, data) VALUES (:chain, :tx, 0, :contract, :deployment, 21, :hash, :topics, '')"
            ),
            _registry_key() | {"tx": registered, "hash": (21).to_bytes(32, "big"), "topics": [REGISTERED_TOPIC, provider_ref]},
        )
        connection.execute(
            text(
                "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number, block_number,"
                " block_hash) VALUES (:chain, :contract, :deployment, 20, 21, :hash)"
            ),
            _registry_key() | {"hash": (21).to_bytes(32, "big")},
        )
        connection.execute(
            text(
                "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref,"
                " chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash,"
                " log_index) VALUES (:id, :worker, :chain, :contract, :deployment, :ref, :version, true, :wallet,"
                " :binding, 1, 21, :tx, 0)"
            ),
            _registry_key()
            | {
                "id": uuid4(),
                "worker": worker,
                "ref": provider_ref,
                "version": version,
                "wallet": payee,
                "binding": WORKER_BINDING,
                "tx": registered,
            },
        )
        connection.execute(
            text(
                "INSERT INTO indexer_stream_verifications (chain_id, contract, deployment_id, verified_block_number,"
                " verified_block_hash, verified_generation) VALUES (:chain, :contract, :deployment, 21, :hash, 0)"
            ),
            _registry_key() | {"hash": (21).to_bytes(32, "big")},
        )


def new_intent(market: tuple[UUID, UUID], **overrides: object) -> NewIntent:
    base = NewIntent(market[0], "request-key-1", market[1], 1, 60, None)
    return replace(base, **overrides)  # type: ignore[arg-type]


def terms(**overrides: object) -> QuoteTerms:
    base = QuoteTerms(
        request_sha256=b"\x01" * 32,
        price_per_gpu_second_base_units=2,
        price_version=2,
        listing_version=2,
        deployment=STREAM,
        escrow_id=b"\x03" * 32,
        payer=b"\x04" * 20,
        payee=b"\x05" * 20,
        amount=120,  # price 2 x 1 GPU x 60 seconds
        expires_at=1_800_000_000,
        provider_ref=b"\x06" * 32,
        provider_version=1,
        payer_binding_id=UUID(int=7),
        payer_binding_version=1,
        attachment=None,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def commit(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID, value: QuoteTerms):  # noqa: ANN201
    return store.commit_quote(intent_id=intent_id, client_id=client, terms=value)


def sign(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID, signature: bytes = SIGNATURE):  # noqa: ANN201
    return store.publish_quote(intent_id=intent_id, client_id=client, signature=signature)


def release(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID):  # noqa: ANN201
    return store.release_quote(intent_id=intent_id, client_id=client)


def publish(store: PostgresEscrowIntentStore, client: UUID, intent_id: UUID, value: QuoteTerms):  # noqa: ANN201
    """Both writes; the refusal of the first one when it refuses."""
    committed = commit(store, client, intent_id, value)
    return committed if committed.quote is None else sign(store, client, intent_id)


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


def test_terms_are_committed_before_a_signature_and_both_are_written_once(store, market) -> None:  # noqa: ANN001
    client = market[0]
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert sign(store, client, intent_id).result is QuoteResult.NOT_COMMITTED

    committed = commit(store, client, intent_id, terms())

    assert committed.result is QuoteResult.COMMITTED
    assert committed.quote.terms == terms() and not committed.quote.published
    assert store.read_intent(intent_id=intent_id, client_id=client).quote == committed.quote
    assert release(store, client, intent_id).result is QuoteResult.NOT_PUBLISHED

    published = sign(store, client, intent_id)

    assert published.result is QuoteResult.PUBLISHED
    assert published.quote.terms == terms() and published.quote.signature == SIGNATURE
    for again in (sign(store, client, intent_id, b"\x08" * 65), release(store, client, intent_id)):
        assert (again.result, again.quote) == (QuoteResult.ALREADY_PUBLISHED, published.quote)
    replay = commit(store, client, intent_id, terms())
    assert replay.result is QuoteResult.ALREADY_COMMITTED and replay.quote.published
    assert commit(store, client, intent_id, terms(amount=1)).result is QuoteResult.QUOTE_CONFLICT
    for call in (
        commit(store, uuid4(), intent_id, terms()),
        sign(store, uuid4(), intent_id),
        release(store, uuid4(), intent_id),
    ):
        assert (call.result, call.quote) == (QuoteResult.INTENT_NOT_FOUND, None)


def test_one_escrow_id_serves_one_intent(store, market) -> None:  # noqa: ANN001
    client = market[0]
    ids = [store.create_intent(new_intent(market, request_key=f"request-key-{n}")).intent.intent_id for n in (1, 2)]

    outcomes = _race(*[lambda intent_id=intent_id: commit(store, client, intent_id, terms()) for intent_id in ids])

    assert sorted(outcome.result for outcome in outcomes) == [QuoteResult.COMMITTED, QuoteResult.QUOTE_CONFLICT]


def revoke_binding(database: Engine) -> None:
    """What a rebind does to the old binding."""
    with database.begin() as connection:
        connection.execute(text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp()"))


@pytest.mark.parametrize(
    ("event", "refused"),
    (
        ("expire", QuoteResult.DEADLINE_PASSED),
        ("abort", QuoteResult.NOT_PENDING),
        ("rebind", QuoteResult.PAYER_BINDING_STALE),
    ),
)
def test_no_quote_call_returns_a_quote_once_the_intent_is_stale(  # noqa: ANN001
    database, unit, market, event: str, refused: QuoteResult
) -> None:
    client = market[0]
    store = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(seconds=3), registry=REGISTRY, registry_freshness_bound=REGISTRY_BOUND)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert publish(store, client, intent_id, terms()).result is QuoteResult.PUBLISHED

    if event == "expire":
        sleep(3.1)
    elif event == "abort":
        abort(database, intent_id)
    else:
        revoke_binding(database)

    for call in (
        commit(store, client, intent_id, terms()),
        sign(store, client, intent_id),
        release(store, client, intent_id),
    ):
        assert (call.result, call.quote) == (refused, None)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote.published


def test_the_deadline_is_read_after_the_wallet_lock_wait(database, unit, market) -> None:  # noqa: ANN001
    client = market[0]
    store = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(seconds=2), registry=REGISTRY, registry_freshness_bound=REGISTRY_BOUND)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as rebind:  # holds the account lock a rebind takes
            rebind.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                {"name": f"wallet:{client}:31337"},
            )
            waiting = pool.submit(commit, store, client, intent_id, terms())
            sleep(3)

        assert waiting.result().result is QuoteResult.DEADLINE_PASSED


def test_a_quote_needs_the_current_payer_binding(store, market) -> None:  # noqa: ANN001
    client = market[0]
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    for wrong in ({"payer_binding_id": uuid4()}, {"payer": b"\x09" * 20}, {"payer_binding_version": 2}):
        assert commit(store, client, intent_id, terms(**wrong)).result is QuoteResult.PAYER_BINDING_STALE
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED


def test_a_pin_holds_the_chosen_object_and_fixes_the_quote(database, store, storage, market) -> None:  # noqa: ANN001
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    assert commit(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PIN_MISMATCH

    pin = storage.pin(client, intent_id, ref)

    assert (pin.intent_id, pin.ref) == (intent_id, ref)
    assert storage.pin(client, intent_id, ref) == pin
    rejected(lambda: storage.mark_delete(client, ref.object_id), ArtifactErrorCode.OBJECT_HELD)
    assert commit(store, client, intent_id, terms()).result is QuoteResult.PIN_MISMATCH
    assert publish(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PUBLISHED
    record = store.read_intent(intent_id=intent_id, client_id=client)
    assert record.pinned == ref and record.quote.terms.attachment == ref
    assert storage.pin(client, intent_id, ref) == pin

    abort(database, intent_id)

    rejected(lambda: storage.pin(client, intent_id, ref), ArtifactErrorCode.ATTACHMENT_RELEASED)
    storage.mark_delete(client, ref.object_id)


def test_a_snapshot_of_the_chosen_object_is_pinned_after_the_original_is_deleted(  # noqa: ANN001
    store, storage, market
) -> None:
    client = market[0]
    original = finished_durable(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=original.object_id)).intent.intent_id
    key = f"eintent-snapshot:{intent_id}"
    copy = storage.complete_snapshot(storage.begin_snapshot(client, original, key), "final-2")
    unrelated = finished(storage, client, "upload-key-9").ref
    rejected(lambda: storage.pin(client, intent_id, unrelated), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    rejected(lambda: storage.pin(client, intent_id, original), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    another = finished_durable(storage, client, "durable-key-2").ref
    foreign = storage.complete_snapshot(storage.begin_snapshot(client, another, "other-snapshot-1"), "final-3")
    rejected(lambda: storage.pin(client, intent_id, foreign.ref), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    for wrong in ({"sha256": "0" * 64}, {"content_version": "other"}, {"size_bytes": 99}):
        altered = replace(copy.ref, **wrong)
        rejected(lambda: storage.pin(client, intent_id, altered), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)

    storage.mark_delete(client, original.object_id)
    found = storage.find_snapshot(client, original.object_id, key)

    assert found == copy
    assert storage.pin(client, intent_id, found.ref).ref == copy.ref
    assert publish(store, client, intent_id, terms(attachment=copy.ref)).result is QuoteResult.PUBLISHED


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
    rejected(lambda: storage.pin(client, chosen, other), ArtifactErrorCode.OBJECT_NOT_FOUND)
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
    with pytest.raises(DBAPIError), database.begin() as connection:  # nor replace the signature
        connection.execute(text("UPDATE escrow_intents SET signature = decode(repeat('08', 65), 'hex')"))


@pytest.mark.parametrize("call", ("publish", "release"))
def test_the_deadline_is_read_after_the_intent_lock_wait(database, unit, market, call: str) -> None:  # noqa: ANN001
    client = market[0]
    store = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(seconds=2), registry=REGISTRY, registry_freshness_bound=REGISTRY_BOUND)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    if call == "release":
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as holder:
            holder.execute(text("SELECT 1 FROM escrow_intents WHERE intent_id = :id FOR UPDATE"), {"id": intent_id})
            waiting = pool.submit(sign if call == "publish" else release, store, client, intent_id)
            sleep(3)
            assert not waiting.done()

        outcome = waiting.result()

    assert (outcome.result, outcome.quote) == (QuoteResult.DEADLINE_PASSED, None)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote.published is (call == "release")


class _LostAfterCommit(PostgresUnitOfWork):
    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitUnknown(None, super().write(work, report=report).value)


class _LostWithRollback(PostgresUnitOfWork):
    """Runs every statement, rolls back and reports an unknown answer (simulated, not a network fault)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitUnknown(None, super().write(lambda tx: Abandon(work(tx)), report=report).value)


@pytest.mark.parametrize("unit_class", (_LostAfterCommit, _LostWithRollback), ids=("committed", "rolled-back"))
def test_an_unknown_commit_is_settled_by_the_readback(  # noqa: ANN001
    database, logins: Logins, store, market, unit_class: type[PostgresUnitOfWork]  # noqa: F811
) -> None:
    committed = unit_class is _LostAfterCommit
    client = market[0]
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    lost = PostgresEscrowIntentStore(
        unit_class(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000),
        admission_ttl=timedelta(minutes=60),
        registry=REGISTRY,
        registry_freshness_bound=REGISTRY_BOUND,
    )

    with pytest.raises(CommitOutcomeUnknown):
        lost.create_intent(new_intent(market))
    assert (store.read_intent_by_key(client_id=client, request_key="request-key-1") is not None) is committed
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    with pytest.raises(CommitOutcomeUnknown):
        commit(lost, client, intent_id, terms())
    assert (store.read_intent(intent_id=intent_id, client_id=client).quote is not None) is committed
    assert commit(store, client, intent_id, terms()).quote.terms == terms()

    with pytest.raises(CommitOutcomeUnknown):
        sign(lost, client, intent_id)
    assert store.read_intent(intent_id=intent_id, client_id=client).quote.published is committed
    if not committed:
        assert release(store, client, intent_id).result is QuoteResult.NOT_PUBLISHED
        assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    again = release(store, client, intent_id)
    assert (again.result, again.quote.signature) == (QuoteResult.ALREADY_PUBLISHED, SIGNATURE)



def test_a_pin_reads_the_deadline_after_the_object_lock_wait(database, unit, storage, market) -> None:  # noqa: ANN001
    client = market[0]
    store = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(seconds=2), registry=REGISTRY, registry_freshness_bound=REGISTRY_BOUND)
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as holder:
            holder.execute(text("SELECT 1 FROM storage_objects WHERE id = :id FOR UPDATE"), {"id": ref.object_id})
            waiting = pool.submit(storage.pin, client, intent_id, ref)
            sleep(3)
            assert not waiting.done()

        rejected(waiting.result, ArtifactErrorCode.INTENT_NOT_PINNABLE)

    assert store.read_intent(intent_id=intent_id, client_id=client).pinned is None
