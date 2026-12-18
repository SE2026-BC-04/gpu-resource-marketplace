"""The provider and payee fence of a NEW ``commit_quote`` and the owner-scoped preparation read, on real PostgreSQL.

TV1 decision on #282 (comment 7777971897): before persisting NEW terms the store rechecks the exact Listing/Worker, the
pinned GPURegistry stream, the finalized active provider identity and version and the current ACTIVE Worker binding
(payee) under the existing lock order (``TV2_D_LIST_PERSISTENCE.md`` section 5), and refuses with ``PROVIDER_STALE``.
Replay of stored terms, publication and release are unchanged. DL-09 (rebind and registry writes against the quote
calls, both orders) is covered here for ``commit_quote``.

``gpm_api_app`` does every store call: these tests are also the evidence that the API role's existing grants (``0002``
``workers``, ``0020`` checkpoints, ``0021`` bindings, ``0025`` provider and verification) are enough. No grant is added.
Fixture rows are written by the owner with triggers off: fixture authority, not a production path.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable, QuoteResult
from gpu_marketplace.escrow_intents.quote_terms_policy import (
    QuoteDeploymentPins,
    ScopedCurrentBinding,
    prepare_quote_terms,
)
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.escrow_intents import PostgresEscrowIntentStore
from test_escrow_intent_store_postgres import (  # noqa: F401 - fixtures and helpers of the E-INTENT tests
    REGISTRY,
    REGISTRY_BOUND,
    STREAM,
    WORKER_BINDING,
    commit,
    database,
    logins,
    market,
    new_intent,
    owner,
    release,
    sign,
    store,
    terms,
    unit,
)

_REGISTRY_CONTRACT = "decode(repeat('33', 20), 'hex')"


def _as_owner(database: Engine, statement: str) -> None:  # noqa: F811
    """Change what the Indexer, the Manager or the account owner would have changed (triggers off)."""
    with database.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for part in statement.split(";"):
            connection.exec_driver_sql(part)


def _stored(database: Engine, intent_id: UUID) -> bool:  # noqa: F811
    with database.connect() as connection:
        return connection.execute(
            text("SELECT quote_committed_at IS NOT NULL FROM escrow_intents WHERE intent_id = :id"), {"id": intent_id}
        ).scalar_one()


def _waiting(database: Engine, count: int, *, timeout: float = 10.0) -> None:  # noqa: F811
    """Until ``count`` backends wait for a lock: a barrier, not a sleep, decides that a call is queued."""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with database.connect() as connection:
            if connection.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted")).scalar_one() >= count:
                return
        sleep(0.05)
    raise AssertionError(f"fewer than {count} backends wait for a lock")


def _worker(database: Engine, listing: UUID) -> tuple[UUID, UUID]:  # noqa: F811
    with database.connect() as connection:
        row = connection.execute(
            text("SELECT w.id, w.user_id FROM gpu_listings l JOIN workers w ON w.id = l.worker_id WHERE l.id = :id"),
            {"id": listing},
        ).one()
    return row.id, row.user_id


def _stream_lock(stream=REGISTRY) -> str:  # noqa: ANN001
    return f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"


# --- the fence: every way the registration can be not current refuses a NEW commit --------------------------------

_STALE = {
    "no-registration": "DELETE FROM provider_registrations",
    "deactivated": "UPDATE provider_registrations SET chain_active = false",
    "pending": (
        "UPDATE provider_registrations SET pending_action_id = decode(repeat('a3', 32), 'hex'), pending_kind = 'UPDATE',"
        " pending_action_digest = decode(repeat('a4', 32), 'hex'), pending_expected_version = 1,"
        " pending_binding_id = wallet_binding_id, pending_binding_version = 1, pending_wallet = wallet"
    ),
    "other-provider-ref": "UPDATE provider_registrations SET provider_ref = decode(repeat('08', 32), 'hex')",
    "other-version": "UPDATE provider_registrations SET chain_version = 2",
    "other-payee": "UPDATE provider_registrations SET wallet = decode(repeat('0a', 20), 'hex')",
    "binding-revoked": f"UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = '{WORKER_BINDING}'",
    "binding-of-another-account": "UPDATE workers SET user_id = (SELECT u.id FROM users u WHERE u.id <> workers.user_id"
    " LIMIT 1)",
    "binding-version-moved": "UPDATE provider_registrations SET wallet_binding_version = 2",
    "quarantined": f"UPDATE indexer_checkpoints SET quarantine_reason = 'REORG' WHERE contract = {_REGISTRY_CONTRACT}",
    "checkpoint-below-the-registration": "UPDATE indexer_checkpoints SET block_number = 20, block_hash = decode("
    f"repeat('00', 31) || '14', 'hex') WHERE contract = {_REGISTRY_CONTRACT}",
    "no-checkpoint": f"DELETE FROM indexer_checkpoints WHERE contract = {_REGISTRY_CONTRACT}",
    "no-observation": "DELETE FROM indexer_stream_verifications",
    "observation-of-another-head": "UPDATE indexer_stream_verifications SET verified_block_number = 20,"
    " verified_block_hash = decode(repeat('00', 31) || '14', 'hex')",
    "observation-of-another-generation": "UPDATE indexer_stream_verifications SET verified_generation = 1",
    "stale-observation": "UPDATE indexer_stream_verifications SET verified_at = clock_timestamp() - interval '2 hours'",
    "observation-from-the-future": "UPDATE indexer_stream_verifications SET verified_at = clock_timestamp()"
    " + interval '1 hour'",
}


_ONLY_AGAINST_TERMS = {"other-provider-ref", "other-version"}


def test_a_current_registration_commits(store, market) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED


@pytest.mark.parametrize("kind", sorted(_STALE))
def test_a_not_current_registration_refuses_a_new_commit(database, store, market, kind: str) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    _as_owner(database, _STALE[kind])

    outcome = commit(store, client, intent_id, terms())

    assert outcome.result is QuoteResult.PROVIDER_STALE and outcome.quote is None
    assert not _stored(database, intent_id)


@pytest.mark.parametrize(
    "override",
    (
        {"provider_ref": b"\x08" * 32},
        {"provider_version": 2},
        {"payee": b"\x0a" * 20},
    ),
    ids=("provider_ref", "provider_version", "payee"),
)
def test_terms_that_differ_from_the_registration_refuse(database, store, market, override) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    assert commit(store, client, intent_id, terms(**override)).result is QuoteResult.PROVIDER_STALE
    assert not _stored(database, intent_id)


@pytest.mark.parametrize(
    ("registry", "bound"),
    (
        (None, REGISTRY_BOUND),
        (REGISTRY, None),
        (None, None),
        (STREAM, REGISTRY_BOUND),  # the JobEscrow stream is never the registry
        (DeploymentKey(1, REGISTRY.contract, REGISTRY.deployment_id), REGISTRY_BOUND),  # another chain
    ),
    ids=("no-pin", "no-bound-PENDING_PARAMS", "neither", "escrow-stream", "other-chain"),
)
def test_without_an_approved_pin_and_bound_every_new_commit_refuses(  # noqa: ANN001, F811
    database, unit, market, registry, bound
) -> None:
    unconfigured = PostgresEscrowIntentStore(
        unit, admission_ttl=timedelta(minutes=60), registry=registry, registry_freshness_bound=bound
    )
    client, _ = market
    intent_id = unconfigured.create_intent(new_intent(market)).intent.intent_id

    assert commit(unconfigured, client, intent_id, terms()).result is QuoteResult.PROVIDER_STALE
    assert not _stored(database, intent_id)


@pytest.mark.parametrize(
    ("registry", "bound"),
    ((b"not-a-key", REGISTRY_BOUND), (REGISTRY, timedelta(0)), (REGISTRY, timedelta(seconds=-1)), (REGISTRY, 3600)),
)
def test_the_registry_configuration_is_validated(unit, registry, bound) -> None:  # noqa: ANN001, F811
    with pytest.raises(ValueError):
        PostgresEscrowIntentStore(unit, admission_ttl=timedelta(minutes=60), registry=registry, registry_freshness_bound=bound)


def test_the_listing_refusals_come_first(database, store, market) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    _as_owner(database, _STALE["deactivated"])

    assert commit(store, client, intent_id, terms(listing_version=9)).result is QuoteResult.LISTING_CHANGED


def test_stored_terms_replay_publish_and_release_are_unchanged(database, store, market) -> None:  # noqa: ANN001, F811
    """TV1: the fence is for NEW commits; exact stored-terms replay and the publication gates are as before."""
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert commit(store, client, intent_id, terms()).result is QuoteResult.COMMITTED
    _as_owner(database, _STALE["deactivated"])

    assert commit(store, client, intent_id, terms()).result is QuoteResult.ALREADY_COMMITTED
    assert commit(store, client, intent_id, terms(provider_version=2)).result is QuoteResult.QUOTE_CONFLICT
    assert sign(store, client, intent_id).result is QuoteResult.PUBLISHED
    assert release(store, client, intent_id).result is QuoteResult.ALREADY_PUBLISHED


# --- DL-09: registry writes and rebinds against a NEW commit, both orders ------------------------------------------


def test_dl09_a_registry_writer_first_is_waited_for_and_its_change_refuses(database, store, market) -> None:  # noqa: ANN001, F811
    """The Indexer (or the Manager) holds the registry stream fence exclusively; the commit waits at position 4 and reads
    the registration after the wait."""
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as writer:
            writer.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": _stream_lock()})
            writer.execute(text("SET LOCAL session_replication_role = replica"))
            writer.execute(text("UPDATE provider_registrations SET chain_active = false"))
            waiting = pool.submit(commit, store, client, intent_id, terms())
            _waiting(database, 1)
        outcome = waiting.result()

    assert outcome.result is QuoteResult.PROVIDER_STALE
    assert not _stored(database, intent_id)


def test_dl09_a_commit_first_holds_off_the_registry_writer(database, store, market) -> None:  # noqa: ANN001, F811
    """The commit holds the stream fence (shared) and the wallet locks to its COMMIT: a writer that arrives while the
    commit is in flight (stalled at the escrow lock, position 6) waits and sees the committed terms."""
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    value = terms()
    escrow = f"escrow_id:{STREAM.chain_id}:{STREAM.contract.hex()}:{value.escrow_id.hex()}"
    seen: list[bool] = []

    def registry_write() -> None:
        with database.begin() as writer:
            writer.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": _stream_lock()})
            seen.append(writer.execute(
                text("SELECT quote_committed_at IS NOT NULL FROM escrow_intents WHERE intent_id = :id"), {"id": intent_id}
            ).scalar_one())
            writer.execute(text("SET LOCAL session_replication_role = replica"))
            writer.execute(text("UPDATE provider_registrations SET chain_active = false"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        with database.begin() as holder:
            holder.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": escrow})
            committing = pool.submit(commit, store, client, intent_id, value)
            _waiting(database, 1)
            writing = pool.submit(registry_write)
            _waiting(database, 2)
        assert committing.result().result is QuoteResult.COMMITTED
        writing.result()

    assert seen == [True]


def test_dl09_a_payee_rebind_first_is_waited_for_and_refuses(database, store, market) -> None:  # noqa: ANN001, F811
    """A rebind of the Worker account takes its wallet lock exclusively and revokes the old binding; the commit waits at
    position 5 and reads the binding after the wait (no ABA)."""
    client, listing = market
    _, account = _worker(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as rebind:
            rebind.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": f"wallet:{account}:{REGISTRY.chain_id}"}
            )
            rebind.execute(
                text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                {"id": WORKER_BINDING},
            )
            waiting = pool.submit(commit, store, client, intent_id, terms())
            _waiting(database, 1)
        outcome = waiting.result()

    assert outcome.result is QuoteResult.PROVIDER_STALE
    assert not _stored(database, intent_id)


def test_dl09_a_commit_first_holds_off_the_payee_rebind(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    _, account = _worker(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    value = terms()
    escrow = f"escrow_id:{STREAM.chain_id}:{STREAM.contract.hex()}:{value.escrow_id.hex()}"
    seen: list[bool] = []

    def rebind() -> None:
        with database.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": f"wallet:{account}:{REGISTRY.chain_id}"}
            )
            seen.append(connection.execute(
                text("SELECT quote_committed_at IS NOT NULL FROM escrow_intents WHERE intent_id = :id"), {"id": intent_id}
            ).scalar_one())

    with ThreadPoolExecutor(max_workers=2) as pool:
        with database.begin() as holder:
            holder.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": escrow})
            committing = pool.submit(commit, store, client, intent_id, value)
            _waiting(database, 1)
            rebinding = pool.submit(rebind)
            _waiting(database, 2)
        assert committing.result().result is QuoteResult.COMMITTED
        rebinding.result()

    assert seen == [True]


# --- the owner-scoped preparation read ------------------------------------------------------------------------------


def test_the_preparation_read_feeds_the_mapper_and_the_commit(database, unit, market) -> None:  # noqa: ANN001, F811
    """End to end: preparation read, the #282 mapper with one manifest's pins, then the fenced NEW commit.

    The manifest pins share the deployment id, so the registry stream of the fixture is moved to the JobEscrow's
    deployment id first (owner, triggers off)."""
    manifest = DeploymentKey(REGISTRY.chain_id, REGISTRY.contract, STREAM.deployment_id)
    for table in ("chain_blocks", "chain_events", "indexer_checkpoints", "provider_registrations",
                  "indexer_stream_verifications"):
        _as_owner(database, f"UPDATE {table} SET deployment_id = decode('{STREAM.deployment_id.hex()}', 'hex')"
                            f" WHERE contract = {_REGISTRY_CONTRACT}")
    store = PostgresEscrowIntentStore(
        unit, admission_ttl=timedelta(minutes=60), registry=manifest, registry_freshness_bound=REGISTRY_BOUND
    )
    client, listing = market
    worker, account = _worker(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    snapshot = store.read_quote_preparation(intent_id=intent_id, client_id=client)

    assert snapshot is not None and snapshot.provider is not None
    assert (snapshot.listing.listing_id, snapshot.listing.worker_id, snapshot.listing.worker_account_id) == (
        listing, worker, account,
    )
    facts = snapshot.listing.facts
    assert (facts.status, facts.price_per_gpu_second_base_units, facts.listing_version, facts.price_version) == (
        "ACTIVE", "2", 2, 2,
    )
    provider = snapshot.provider
    assert (provider.registry_deployment, provider.provider_ref, provider.provider_version, provider.payee) == (
        manifest, b"\x06" * 32, 1, b"\x05" * 20,
    )
    assert (provider.chain_active, provider.registration_binding_id, provider.registration_binding_version) == (
        True, WORKER_BINDING, 1,
    )
    assert provider.current_binding == ScopedCurrentBinding(
        account, REGISTRY.chain_id, CurrentBinding(WORKER_BINDING, b"\x05" * 20, 1)
    )
    record = store.read_intent(intent_id=intent_id, client_id=client)
    prepared = prepare_quote_terms(
        record=record,
        authenticated_client_id=client,
        snapshot=snapshot,
        payer_binding=ScopedCurrentBinding(client, STREAM.chain_id, CurrentBinding(UUID(int=7), b"\x04" * 20, 1)),
        pins=QuoteDeploymentPins(registry=manifest, escrow=STREAM),
        token_supply_cap_base_units=str(10**30),
        escrow_id=b"\x03" * 32,
        expires_at=1_800_000_000,
    )
    assert commit(store, client, intent_id, prepared).result is QuoteResult.COMMITTED


def test_the_preparation_read_is_owner_scoped(store, market) -> None:  # noqa: ANN001, F811
    intent_id = store.create_intent(new_intent(market)).intent.intent_id

    assert store.read_quote_preparation(intent_id=intent_id, client_id=uuid4()) is None
    assert store.read_quote_preparation(intent_id=uuid4(), client_id=market[0]) is None


@pytest.mark.parametrize("kind", sorted(_STALE))
def test_the_preparation_read_returns_no_provider_unless_current(database, store, market, kind: str) -> None:  # noqa: ANN001, F811
    if kind in _ONLY_AGAINST_TERMS:
        pytest.skip("a registration of another ref or version is current: only the terms that name the old one refuse")
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    _as_owner(database, _STALE[kind])

    snapshot = store.read_quote_preparation(intent_id=intent_id, client_id=client)

    assert snapshot is not None and snapshot.provider is None


def test_the_preparation_read_without_pin_or_bound_returns_no_provider(unit, market) -> None:  # noqa: ANN001, F811
    unconfigured = PostgresEscrowIntentStore(
        unit, admission_ttl=timedelta(minutes=60), registry=REGISTRY, registry_freshness_bound=None
    )
    intent_id = unconfigured.create_intent(new_intent(market)).intent.intent_id

    snapshot = unconfigured.read_quote_preparation(intent_id=intent_id, client_id=market[0])

    assert snapshot is not None and snapshot.provider is None


def test_a_held_worker_reads_as_a_paused_listing(database, store, market) -> None:  # noqa: ANN001, F811
    client, listing = market
    worker, _ = _worker(database, listing)
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    _as_owner(
        database,
        "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(),"
        f" security_hold_version = security_hold_version + 1 WHERE id = '{worker}'",
    )

    snapshot = store.read_quote_preparation(intent_id=intent_id, client_id=client)

    assert snapshot is not None and snapshot.listing.facts.status == "PAUSED"


def test_the_preparation_read_waits_for_a_registry_writer(database, store, market) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as writer:
            writer.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": _stream_lock()})
            writer.execute(text("SET LOCAL session_replication_role = replica"))
            writer.execute(text("UPDATE provider_registrations SET chain_active = false"))
            waiting = pool.submit(store.read_quote_preparation, intent_id=intent_id, client_id=client)
            _waiting(database, 1)
        snapshot = waiting.result()

    assert snapshot is not None and snapshot.provider is None


def test_an_unreadable_store_is_unavailable(database, store, market) -> None:  # noqa: ANN001, F811
    client, _ = market
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with database.begin() as holder:
        holder.execute(text("LOCK TABLE provider_registrations IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(IntentStoreUnavailable):
            store.read_quote_preparation(intent_id=intent_id, client_id=client)

