"""``0022_chain_relay_schema`` and ``repositories/chain_relay.py`` on real PostgreSQL (B04D).

Runtime logins do the calls: ``gpm_api_app`` and ``gpm_manager_app`` enqueue and ``gpm_relay_app`` relays; the owner
writes the finalized facts that the Indexer would. Signed bytes are opaque here: the decoder is an injected port and these
tests use a stand-in. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are
NOT_RUN.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from Crypto.Hash import keccak
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from db_safety import TestDatabase
from gpu_marketplace.chain_relay.ports import (
    ActionKind,
    CloseResult,
    ClosedState,
    EnqueueResult,
    Finality,
    FinalizedProof,
    LaneKey,
    LaneResult,
    MinedOutcome,
    NewAction,
    OpenAttemptResult,
    PreconditionCode,
    RecordResult,
    SendRefusal,
    SignedAttempt,
    SignerRole,
    recover_open_attempts,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.repositories.chain_relay import (
    PostgresChainActionStore,
    PostgresRelayStore,
    enqueue_action,
)
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    Abandon,
    CommitUnknown,
    PostgresUnitOfWork,
)
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)

REVISION = "0022_chain_relay_schema"
PARENT = "0021_wallet_binding_schema"
STREAM = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
LANE = LaneKey(31337, b"\x66" * 20)
TTL = timedelta(seconds=30)


def w(number: int) -> bytes:
    return number.to_bytes(32, "big")


def keccak256(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


def action(number: int = 1, kind: ActionKind = ActionKind.REGISTER_PROVIDER, **overrides: object) -> NewAction:
    values: dict[str, object] = {
        "deployment": STREAM,
        "action_id": w(100 + number),
        "kind": kind,
        "selector": b"\x01\x02\x03\x04",
        "calldata": b"\x01\x02\x03\x04" + w(number),
        "decision": 1 if kind is ActionKind.SETTLE else None,
        "expected_digest": w(200 + number),
        "business_id": w(100 + number) if kind is ActionKind.MINT_CLAIM else w(300 + number),
        "obligation_id": UUID(int=number),
    }
    return NewAction(**(values | overrides))  # type: ignore[arg-type]


def signed_bytes_match(wanted: NewAction, lane: LaneKey, nonce: int, signed_tx: bytes) -> bool:
    return signed_tx.startswith(b"signed:")


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def engines(database: Engine, logins: Logins, test_database: TestDatabase) -> Iterator[dict]:  # noqa: F811
    built = {
        "api": create_engine(logins.url(API_LOGIN)),
        "manager": create_engine(logins.url(MANAGER_LOGIN)),
    }
    for name, group in (("relay", "gpm_relay_rw"), ("indexer", "gpm_indexer_rw")):
        login, password = f"gpm_{name}_app", secrets.token_hex(16)
        with database.begin() as c:
            c.exec_driver_sql(f"DROP ROLE IF EXISTS {login}")
            c.exec_driver_sql(f"CREATE ROLE {login} LOGIN PASSWORD '{password}' IN ROLE {group}")
        url = make_url(test_database.url).set(username=login, password=password).render_as_string(hide_password=False)
        built[name] = create_engine(url)
    try:
        yield built
    finally:
        for engine in built.values():
            engine.dispose()
        with database.begin() as c:
            c.exec_driver_sql("DROP ROLE IF EXISTS gpm_relay_app")
            c.exec_driver_sql("DROP ROLE IF EXISTS gpm_indexer_app")


def unit(engine: Engine, identity, unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork):  # noqa: ANN001, ANN201
    return unit_class(sessionmaker(engine), identity=identity, lock_timeout_ms=10000, statement_timeout_ms=10000)


@pytest.fixture
def manager(engines: dict) -> PostgresChainActionStore:
    return PostgresChainActionStore(unit(engines["manager"], MANAGER_IDENTITY))


@pytest.fixture
def api(engines: dict) -> PostgresChainActionStore:
    return PostgresChainActionStore(unit(engines["api"], API_IDENTITY))


@pytest.fixture
def make_relay(engines: dict):  # noqa: ANN201
    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresRelayStore:
        return PostgresRelayStore(
            unit(engines["relay"], RELAY_IDENTITY, unit_class), signed_bytes_match=signed_bytes_match
        )

    return build


@pytest.fixture
def relay(make_relay) -> PostgresRelayStore:  # noqa: ANN001
    return make_relay()


def pending(relay: PostgresRelayStore, manager: PostgresChainActionStore, number: int = 1, **overrides: object):  # noqa: ANN201
    wanted = action(number, **overrides)
    assert manager.enqueue(wanted) is EnqueueResult.CREATED
    return next(item for item in relay.next_pending(list(ActionKind), 50) if item.action == wanted)


def lane(relay: PostgresRelayStore, owner_name: str = "worker", ttl: timedelta = TTL):  # noqa: ANN201
    relay.ensure_lane(LANE, SignerRole.REGISTRAR, 0)
    return relay.claim_lane(LANE, owner_name, ttl)


def attempt(ref: UUID, nonce: int = 0, tag: int = 0, **overrides: object) -> SignedAttempt:
    signed = b"signed:" + bytes([nonce, tag]) + ref.bytes
    values: dict[str, object] = {
        "action_ref": ref,
        "nonce": nonce,
        "signed_tx": signed,
        "tx_hash": keccak256(signed),
        "replaces": None,
        "cleared_block_number": None,
        "cleared_block_hash": None,
    }
    return SignedAttempt(**(values | overrides))  # type: ignore[arg-type]


def mined(of: SignedAttempt, success: bool = True, block: int = 10) -> Finality:
    return Finality(
        MinedOutcome.MINED_SUCCESS if success else MinedOutcome.MINED_REVERTED,
        block,
        w(block),
        1 if success else 0,
        (of.tx_hash, 0) if success else None,
    )


def opened(relay: PostgresRelayStore, ref: UUID, nonce: int = 0, **overrides: object):  # noqa: ANN201
    claim = lane(relay)
    of = attempt(ref, nonce, **overrides)
    result = relay.open_attempt(claim, of)
    assert result.result is OpenAttemptResult.OPENED
    return relay.claim_lane(LANE, "worker", TTL), of, result.attempt_id


_KEY = {"chain": STREAM.chain_id, "contract": STREAM.contract, "deployment": STREAM.deployment_id}


def index(database: Engine, of: NewAction | None = None, block: int = 10) -> None:
    """One finalized deployment block, with the action's event when given."""
    values = _KEY | {"number": block, "hash": w(block), "parent": w(block - 1)}
    with database.begin() as c:
        c.execute(
            text(
                "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, 1000)"
            ),
            values,
        )
        if of is not None:
            c.execute(
                text(
                    "INSERT INTO chain_events (chain_id, contract, deployment_id, tx_hash, log_index, block_number,"
                    " block_hash, topics, data, action_id, action_digest) VALUES (:chain, :contract, :deployment,"
                    " :tx, 0, :number, :hash, :topics, :data, :action, :digest)"
                ),
                values | {"tx": w(900), "topics": [w(1)], "data": b"", "action": of.action_id,
                          "digest": of.expected_digest},
            )
        c.execute(
            text(
                "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                " block_number, block_hash) VALUES (:chain, :contract, :deployment, :number, :number, :hash)"
            ),
            values,
        )


def proof(of: NewAction, digest: bytes | None = None, block: int = 10, **overrides: object) -> FinalizedProof:
    values: dict[str, object] = {
        "deployment": of.deployment,
        "action_id": of.action_id,
        "block_number": block,
        "block_hash": w(block),
        "digest_at_block": of.expected_digest if digest is None else digest,
        "event": None,
        "precondition_code": None,
    }
    return FinalizedProof(**(values | overrides))  # type: ignore[arg-type]


def rows(database: Engine, statement: str) -> list:
    with database.connect() as c:
        return [tuple(r) for r in c.execute(text(statement))]


# --- enqueue --------------------------------------------------------------------------


def test_enqueue_is_recorded_once_and_the_database_computes_the_fingerprint(manager, database: Engine) -> None:  # noqa: ANN001
    wanted = action()
    assert manager.enqueue(wanted) is EnqueueResult.CREATED
    assert manager.enqueue(wanted) is EnqueueResult.ALREADY_RECORDED
    assert manager.enqueue(replace(wanted, calldata=wanted.selector + w(9))) is EnqueueResult.ACTION_CONFLICT
    stored = manager.read_action(STREAM, wanted.action_id)
    assert stored.records(wanted)
    assert stored.call_fingerprint == wanted.call_fingerprint()
    assert manager.read_action(STREAM, w(999)) is None
    assert rows(database, "SELECT state, version FROM chain_actions") == [("PENDING", 1)]


def test_each_writer_enqueues_only_its_own_kinds(api, manager, database: Engine) -> None:  # noqa: ANN001
    claim = action(1, ActionKind.MINT_CLAIM)
    assert api.enqueue(claim) is EnqueueResult.CREATED
    for store, refused_kind in (
        (api, ActionKind.REGISTER_PROVIDER),
        (manager, ActionKind.MINT_CLAIM),
        (manager, ActionKind.BIND),  # waits for B-ADMIT
        (manager, ActionKind.SETTLE),  # waits for B-SETTLE
    ):
        with pytest.raises(Exception) as caught:
            store.enqueue(action(2, refused_kind))
        assert type(caught.value).__name__ == "ChainStoreUnavailable", refused_kind
    provider = action(3)
    assert manager.enqueue(provider) is EnqueueResult.CREATED
    # The API cannot see the provider row, so the same key is a conflict and reveals nothing else.
    hidden = action(3, ActionKind.MINT_CLAIM, action_id=provider.action_id, business_id=provider.action_id)
    assert api.enqueue(hidden) is EnqueueResult.ACTION_CONFLICT
    assert api.read_action(STREAM, provider.action_id) is None
    assert len(rows(database, "SELECT 1 FROM chain_actions")) == 2


def test_the_action_commits_or_rolls_back_with_its_writer(engines: dict, database: Engine) -> None:
    writer = unit(engines["manager"], MANAGER_IDENTITY)
    result = writer.write(lambda tx: Abandon(enqueue_action(tx, action())))
    assert result.value is EnqueueResult.CREATED
    assert rows(database, "SELECT 1 FROM chain_actions") == []


# --- lanes ----------------------------------------------------------------------------


def test_one_owner_holds_a_lane_and_every_claim_fences_the_one_before(relay, database: Engine) -> None:  # noqa: ANN001
    assert relay.claim_lane(LANE, "worker", TTL) is None  # no lane yet
    assert relay.ensure_lane(LANE, SignerRole.REGISTRAR, 4) is LaneResult.READY
    first = relay.claim_lane(LANE, "worker", TTL)
    assert relay.claim_lane(LANE, "other", TTL) is None
    second = relay.claim_lane(LANE, "worker", TTL)
    assert second.generation == first.generation + 1
    state = relay.read_lane(LANE)
    assert (state.next_nonce, state.lease_owner, state.lease_generation, state.version) == (
        4, "worker", second.generation, second.lane_version,
    )
    short = relay.claim_lane(LANE, "worker", timedelta(milliseconds=50))
    time.sleep(0.2)
    assert relay.claim_lane(LANE, "other", TTL).generation == short.generation + 1


def test_a_nonce_consumed_by_nobody_known_quarantines_the_lane(relay) -> None:  # noqa: ANN001
    relay.ensure_lane(LANE, SignerRole.REGISTRAR, 0)
    assert relay.ensure_lane(LANE, SignerRole.REGISTRAR, 1) is LaneResult.BEHIND
    assert relay.read_lane(LANE).quarantine_reason == "UNKNOWN_NONCE_CONSUMER"
    with pytest.raises(ValueError):
        relay.ensure_lane(LANE, SignerRole.BINDER, 0)


# --- attempts and sending -------------------------------------------------------------


def test_the_bytes_are_stored_before_they_are_authorized(relay, manager) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    assert relay.read_pending(item.action_ref) == item
    claim, of, attempt_id = opened(relay, item.action_ref)
    state = relay.read_lane(LANE)
    assert (state.open_nonce, state.open_action_ref, state.next_nonce) == (0, item.action_ref, 1)
    stored = relay.read_attempt(31337, of.tx_hash)
    assert stored.records_attempt(of) and stored.attempt_id == attempt_id
    assert recover_open_attempts(relay, LANE) == (stored,)
    authorization = relay.authorize_send(claim, attempt_id)
    assert (authorization.signed_tx, authorization.refusal) == (of.signed_tx, None)


def test_bytes_that_do_not_match_are_never_stored(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    claim = lane(relay)
    other = b"other"
    for wrong in (
        attempt(item.action_ref, signed_tx=other, tx_hash=keccak256(other)),  # the decoder refuses
        attempt(item.action_ref, tx_hash=w(5)),  # not the hash of the bytes
    ):
        assert relay.open_attempt(claim, wrong).result is OpenAttemptResult.BYTES_MISMATCH
    assert rows(database, "SELECT 1 FROM chain_tx_attempts") == []
    assert relay.read_lane(LANE).open_nonce is None


def test_one_open_nonce_per_signer(relay, manager) -> None:  # noqa: ANN001
    first, second = pending(relay, manager, 1), pending(relay, manager, 2)
    claim, of, _ = opened(relay, first.action_ref)
    assert relay.open_attempt(claim, attempt(second.action_ref, 1)).result is OpenAttemptResult.LANE_BUSY
    assert relay.open_attempt(claim, attempt(first.action_ref, 0, tag=1)).result is OpenAttemptResult.LANE_BUSY


def test_a_replacement_supersedes_and_one_mined_transaction_frees_the_lane(relay, manager) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    claim, first, first_id = opened(relay, item.action_ref)
    second = attempt(item.action_ref, 0, tag=1, replaces=first_id)
    second_id = relay.open_attempt(claim, second).attempt_id
    claim = relay.claim_lane(LANE, "worker", TTL)
    assert relay.authorize_send(claim, first_id).refusal is SendRefusal.SUPERSEDED
    assert relay.authorize_send(claim, second_id).signed_tx == second.signed_tx

    evidence = mined(first)  # the replaced one is the one that was mined
    assert relay.record_outcome(claim, first_id, evidence) is RecordResult.RECORDED
    assert relay.record_outcome(claim, first_id, evidence) is RecordResult.ALREADY_RECORDED
    assert relay.record_outcome(claim, first_id, mined(first, block=11)) is RecordResult.STALE
    assert relay.read_attempt_by_id(first_id).records_outcome(evidence)
    assert [a.outcome for a in relay.read_attempts(item.action_ref)] == ["MINED_SUCCESS", "CANNOT_TAKE_EFFECT"]
    assert relay.read_lane(LANE).open_nonce is None
    assert relay.read_action_state(item.action_ref).state == "PENDING"  # consuming a nonce closes nothing
    assert relay.authorize_send(claim, first_id).refusal is SendRefusal.SUPERSEDED


def test_a_new_nonce_needs_every_earlier_attempt_reverted_and_a_cleared_block(relay, manager) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    claim, first, first_id = opened(relay, item.action_ref)
    assert relay.record_outcome(claim, first_id, mined(first, success=False)) is RecordResult.RECORDED
    claim = relay.claim_lane(LANE, "worker", TTL)
    assert relay.open_attempt(claim, attempt(item.action_ref, 1)).result is OpenAttemptResult.NOT_CLEARED
    early = attempt(item.action_ref, 1, cleared_block_number=9, cleared_block_hash=w(9))
    assert relay.open_attempt(claim, early).result is OpenAttemptResult.NOT_CLEARED
    retry = attempt(item.action_ref, 1, cleared_block_number=12, cleared_block_hash=w(12))
    assert relay.open_attempt(claim, retry).result is OpenAttemptResult.OPENED
    assert relay.read_attempt(31337, retry.tx_hash).records_attempt(retry)


def test_a_first_attempt_carries_no_clearance_and_uses_the_lane_nonce(relay, manager) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    claim = lane(relay)
    cleared = attempt(item.action_ref, cleared_block_number=12, cleared_block_hash=w(12))
    assert relay.open_attempt(claim, cleared).result is OpenAttemptResult.NOT_CLEARED
    assert relay.open_attempt(claim, attempt(item.action_ref, 7)).result is OpenAttemptResult.STALE_LANE


def test_an_expired_or_replaced_lease_writes_and_sends_nothing(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    old = lane(relay)
    relay.claim_lane(LANE, "worker", TTL)
    assert relay.open_attempt(old, attempt(item.action_ref)).result is OpenAttemptResult.STALE_LANE
    assert relay.authorize_send(old, UUID(int=5)).refusal is SendRefusal.STALE_LANE
    short = relay.claim_lane(LANE, "worker", timedelta(milliseconds=50))
    time.sleep(0.2)
    assert relay.open_attempt(short, attempt(item.action_ref)).result is OpenAttemptResult.STALE_LANE
    assert rows(database, "SELECT 1 FROM chain_tx_attempts") == []


@pytest.mark.parametrize("cause", ("lane", "action", "stream", "closed"))
def test_authorize_send_refuses_each_stop(relay, manager, database: Engine, cause: str) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    claim, _, attempt_id = opened(relay, item.action_ref)
    index(database)
    if cause == "lane":
        relay.quarantine_lane(LANE, "OPERATOR_STOP")
        expected = SendRefusal.LANE_QUARANTINED
        claim = relay.claim_lane(LANE, "worker", TTL)
    elif cause == "action":
        relay.quarantine_action(item.action_ref, "OPERATOR_STOP")
        expected = SendRefusal.ACTION_QUARANTINED
    elif cause == "stream":
        with database.begin() as c:
            c.execute(
                text("UPDATE indexer_checkpoints SET quarantine_reason = 'FINALIZED_REORG', generation = 1")
            )
        expected = SendRefusal.STREAM_QUARANTINED
    else:
        conflict = proof(item.action, digest=w(77))
        assert relay.close_action(item.action_ref, ClosedState.CONFLICT, conflict, 1) is CloseResult.CLOSED
        expected = SendRefusal.ACTION_CLOSED
    authorization = relay.authorize_send(claim, attempt_id)
    assert (authorization.signed_tx, authorization.refusal) == (None, expected)


def test_a_quarantined_lane_or_closed_action_opens_nothing(relay, manager) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    lane(relay)
    relay.quarantine_lane(LANE, "OPERATOR_STOP")
    claim = relay.claim_lane(LANE, "worker", TTL)
    assert relay.open_attempt(claim, attempt(item.action_ref)).result is OpenAttemptResult.LANE_QUARANTINED
    assert relay.open_attempt(claim, attempt(UUID(int=55))).result is not OpenAttemptResult.OPENED


# --- closing --------------------------------------------------------------------------


def test_success_waits_for_the_indexed_event(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    good = proof(item.action, event=(w(900), 0))
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.INDEXER_BEHIND
    index(database, item.action)
    for wrong in (
        replace(good, event=(w(901), 0)),
        replace(good, event=None),
        replace(good, block_hash=w(11)),
        replace(good, digest_at_block=w(1)),
        replace(good, action_id=w(1)),
    ):
        assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, wrong, 1) is CloseResult.REFUSED
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 2) is CloseResult.STALE
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.CLOSED
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 2) is CloseResult.STALE
    state = relay.read_action_state(item.action_ref)
    assert (state.state, state.version, state.quarantine_reason) == ("SUCCEEDED", 2, None)
    assert relay.read_pending(item.action_ref) is None and relay.next_pending(list(ActionKind), 9) == ()


def test_not_applicable_needs_an_allowed_precondition_and_dead_attempts(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager, 1, kind=ActionKind.UPDATE_PROVIDER)
    index(database)
    passed = proof(item.action, digest=bytes(32), precondition_code=PreconditionCode.PROVIDER_VERSION_PASSED)
    wrong_code = replace(passed, precondition_code=PreconditionCode.CLAIM_EXPIRED)
    close = relay.close_action
    assert close(item.action_ref, ClosedState.NOT_APPLICABLE, wrong_code, 1) is CloseResult.REFUSED
    claim, of, attempt_id = opened(relay, item.action_ref)
    assert close(item.action_ref, ClosedState.NOT_APPLICABLE, passed, 1) is CloseResult.REFUSED  # still unresolved
    relay.record_outcome(claim, attempt_id, mined(of, success=False))
    assert close(item.action_ref, ClosedState.NOT_APPLICABLE, passed, 1) is CloseResult.CLOSED


def test_a_proof_older_than_an_attempt_of_the_action_closes_nothing(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    index(database)
    claim, of, attempt_id = opened(relay, item.action_ref)
    relay.record_outcome(claim, attempt_id, mined(of, success=False, block=11))
    stale = proof(item.action, digest=w(77), block=10)
    assert relay.close_action(item.action_ref, ClosedState.CONFLICT, stale, 1) is CloseResult.REFUSED
    assert relay.read_action_state(item.action_ref).state == "PENDING"


def test_a_different_digest_is_a_conflict_with_a_quarantine(relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    index(database)
    same = proof(item.action)
    assert relay.close_action(item.action_ref, ClosedState.CONFLICT, same, 1) is CloseResult.REFUSED
    other = proof(item.action, digest=w(77))
    assert relay.close_action(item.action_ref, ClosedState.CONFLICT, other, 1) is CloseResult.CLOSED
    state = relay.read_action_state(item.action_ref)
    assert (state.state, state.quarantine_reason) == ("CONFLICT", "DIGEST_CONFLICT")


# --- review findings: quarantine, reconciliation, lease after a lock wait ------------------


def test_a_quarantined_action_takes_no_nonce_and_no_replacement(  # noqa: ANN001
    relay, manager, engines: dict, database: Engine
) -> None:
    fresh = pending(relay, manager)
    claim = lane(relay)
    relay.quarantine_action(fresh.action_ref, "OPERATOR_STOP")
    assert relay.open_attempt(claim, attempt(fresh.action_ref)).result is OpenAttemptResult.ACTION_QUARANTINED
    state = relay.read_lane(LANE)
    assert (state.open_nonce, state.next_nonce) == (None, 0)
    assert rows(database, "SELECT 1 FROM chain_tx_attempts") == []
    direct = (
        f"UPDATE chain_nonce_lanes SET open_nonce = 0, open_action_ref = '{fresh.action_ref}', next_nonce = 1,"
        " version = version + 1"
    )
    assert refused(engines["relay"], direct) == "trg_chain_nonce_lanes_guard"

    other = pending(relay, manager, 2)
    claim, _, first_id = opened(relay, other.action_ref)
    relay.quarantine_action(other.action_ref, "OPERATOR_STOP")
    replacement = attempt(other.action_ref, 0, tag=1, replaces=first_id)
    assert relay.open_attempt(claim, replacement).result is OpenAttemptResult.ACTION_QUARANTINED
    direct = (
        "INSERT INTO chain_tx_attempts (id, action_ref, chain_id, target_contract, signer, nonce, signed_tx, tx_hash,"
        f" replaces) SELECT '{UUID(int=9)}', action_ref, chain_id, target_contract, signer, nonce, signed_tx,"
        f" decode('{w(7).hex()}', 'hex'), id FROM chain_tx_attempts"
    )
    assert refused(engines["relay"], direct) == "trg_chain_tx_attempts_guard"
    assert len(rows(database, "SELECT 1 FROM chain_tx_attempts")) == 1


def test_success_waits_for_every_attempt_to_be_reconciled(  # noqa: ANN001
    relay, manager, engines: dict, database: Engine
) -> None:
    item = pending(relay, manager)
    claim, of, attempt_id = opened(relay, item.action_ref)
    index(database, item.action)
    good = proof(item.action, event=(w(900), 0))

    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.REFUSED
    direct = (
        "UPDATE chain_actions SET state = 'SUCCEEDED', close_block_number = 10,"
        f" close_block_hash = decode('{w(10).hex()}', 'hex'), close_digest = expected_digest,"
        f" event_tx_hash = decode('{w(900).hex()}', 'hex'), event_log_index = 0, version = version + 1"
    )
    assert refused(engines["relay"], direct) == "trg_chain_actions_guard"
    assert relay.read_lane(LANE).open_nonce == 0

    assert relay.record_outcome(claim, attempt_id, mined(of)) is RecordResult.RECORDED
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.CLOSED


def test_a_conflict_closure_keeps_the_nonce_until_its_attempt_is_reconciled(  # noqa: ANN001
    relay, manager, database: Engine
) -> None:
    item = pending(relay, manager)
    claim, of, attempt_id = opened(relay, item.action_ref)
    index(database)
    conflict = proof(item.action, digest=w(77))

    assert relay.close_action(item.action_ref, ClosedState.CONFLICT, conflict, 1) is CloseResult.CLOSED

    assert relay.read_lane(LANE).open_nonce == 0
    assert relay.record_outcome(claim, attempt_id, mined(of, success=False)) is RecordResult.RECORDED
    assert relay.read_lane(LANE).open_nonce is None


@pytest.mark.parametrize("call", ("open", "authorize", "record"))
def test_a_lease_that_runs_out_during_the_action_lock_wait_is_stale(  # noqa: ANN001
    relay, manager, database: Engine, call: str
) -> None:
    item = pending(relay, manager)
    if call == "open":
        lane(relay)
        of, attempt_id = attempt(item.action_ref), None
    else:
        _, of, attempt_id = opened(relay, item.action_ref)
    claim = relay.claim_lane(LANE, "worker", timedelta(seconds=1))
    run, expected = {
        "open": (lambda: relay.open_attempt(claim, of).result, OpenAttemptResult.STALE_LANE),
        "authorize": (lambda: relay.authorize_send(claim, attempt_id).refusal, SendRefusal.STALE_LANE),
        "record": (lambda: relay.record_outcome(claim, attempt_id, mined(of)), RecordResult.STALE),
    }[call]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as holder:
            holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                {"name": f"chain_action:{item.action_ref}"},
            )
            waiting = pool.submit(run)
            time.sleep(1.5)
            assert not waiting.done()

        assert waiting.result(timeout=30) is expected


# --- concurrency and unknown COMMIT ---------------------------------------------------


def _race(database: Engine, table: str, calls: list) -> list:
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        with database.begin() as blocker:
            blocker.execute(text(f"LOCK TABLE {table} IN EXCLUSIVE MODE"))
            attempts = [pool.submit(call) for call in calls]
            time.sleep(0.5)
            assert not any(a.done() for a in attempts)
        return [a.result(timeout=30) for a in attempts]


def test_two_owners_claim_and_one_gets_the_lane(make_relay, database: Engine) -> None:  # noqa: ANN001
    make_relay().ensure_lane(LANE, SignerRole.REGISTRAR, 0)
    calls = [lambda s=make_relay(), name=name: s.claim_lane(LANE, name, TTL) for name in ("a", "b")]
    claims = _race(database, "chain_nonce_lanes", calls)
    assert sorted(claim is None for claim in claims) == [False, True]


def test_two_actions_race_for_one_nonce(make_relay, manager, database: Engine) -> None:  # noqa: ANN001
    first, second = pending(make_relay(), manager, 1), pending(make_relay(), manager, 2)
    claim = lane(make_relay())
    calls = [
        lambda s=make_relay(), ref=item.action_ref: s.open_attempt(claim, attempt(ref)).result
        for item in (first, second)
    ]
    results = _race(database, "chain_tx_attempts", calls)
    assert sorted(results) == [OpenAttemptResult.OPENED, OpenAttemptResult.STALE_LANE]
    assert len(rows(database, "SELECT 1 FROM chain_tx_attempts")) == 1


def test_a_readback_waits_for_the_attempt_that_may_still_commit(make_relay, manager, database: Engine) -> None:  # noqa: ANN001
    item = pending(make_relay(), manager)
    claim = lane(make_relay())
    of = attempt(item.action_ref)
    writer, reader = make_relay(), make_relay()
    with ThreadPoolExecutor(max_workers=2) as pool:
        with database.begin() as blocker:
            blocker.execute(text("LOCK TABLE chain_tx_attempts IN EXCLUSIVE MODE"))
            writing = pool.submit(writer.open_attempt, claim, of)
            time.sleep(0.5)
            reading = pool.submit(reader.read_attempt, 31337, of.tx_hash)
            time.sleep(0.5)
            assert not writing.done() and not reading.done()
        assert writing.result(timeout=30).result is OpenAttemptResult.OPENED
        assert reading.result(timeout=30).records_attempt(of)


class _LostAfterCommit(PostgresUnitOfWork):
    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitUnknown(None, super().write(work, report=report).value)


class _LostWithRollback(PostgresUnitOfWork):
    """Runs every statement, rolls back and reports an unknown answer (simulated, not a network fault)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        def then_abandon(tx):  # noqa: ANN001, ANN202
            value = work(tx)
            return value if isinstance(value, Abandon) else Abandon(value)

        return CommitUnknown(None, super().write(then_abandon, report=report).value)


@pytest.mark.parametrize("unit_class", (_LostAfterCommit, _LostWithRollback), ids=("committed", "rolled-back"))
def test_an_unknown_commit_is_raised_and_the_readback_settles_it(make_relay, manager, unit_class) -> None:  # noqa: ANN001
    committed = unit_class is _LostAfterCommit
    reader, lost = make_relay(), make_relay(unit_class)
    item = pending(reader, manager)
    claim = lane(reader)
    of = attempt(item.action_ref)
    with pytest.raises(CommitOutcomeUnknown):
        lost.open_attempt(claim, of)
    saved = reader.read_attempt(31337, of.tx_hash)
    assert (saved is not None and saved.records_attempt(of)) is committed
    if not committed:
        assert reader.read_lane(LANE).open_nonce is None
        assert reader.open_attempt(claim, of).result is OpenAttemptResult.OPENED
        saved = reader.read_attempt(31337, of.tx_hash)

    claim = reader.claim_lane(LANE, "worker", TTL)
    lost = make_relay(unit_class)
    with pytest.raises(CommitOutcomeUnknown):
        lost.record_outcome(claim, saved.attempt_id, mined(of))
    assert reader.read_attempt_by_id(saved.attempt_id).records_outcome(mined(of)) is committed
    assert (reader.read_lane(LANE).open_nonce is None) is committed


# --- the schema itself ----------------------------------------------------------------


def refused(engine: Engine, statement: str) -> str:
    with pytest.raises(DBAPIError) as caught:
        with engine.begin() as c:
            c.execute(text(statement))
    return caught.value.orig.diag.constraint_name or caught.value.orig.sqlstate


def test_the_guards_hold_without_the_adapter(relay, manager, engines: dict, database: Engine) -> None:  # noqa: ANN001
    item = pending(relay, manager)
    opened(relay, item.action_ref)
    runtime = engines["relay"]
    for statement, expected in (
        # The lane is freed only by a mined attempt of its open nonce.
        (
            "UPDATE chain_nonce_lanes SET open_nonce = NULL, open_action_ref = NULL, version = version + 1",
            "trg_chain_nonce_lanes_guard",
        ),
        ("UPDATE chain_nonce_lanes SET next_nonce = 9, version = version + 1", "trg_chain_nonce_lanes_guard"),
        ("UPDATE chain_nonce_lanes SET quarantine_reason = 'X'", "trg_chain_nonce_lanes_guard"),  # no version step
        ("UPDATE chain_tx_attempts SET outcome = 'CANNOT_TAKE_EFFECT'", "trg_chain_tx_attempts_guard"),
        ("UPDATE chain_actions SET state = 'SUCCEEDED', version = version + 1", "trg_chain_actions_guard"),
    ):
        assert refused(runtime, statement) == expected, statement
    assert refused(runtime, "UPDATE chain_tx_attempts SET signed_tx = 'x'") == "42501"
    assert refused(runtime, "DELETE FROM chain_actions") == "42501"
    assert refused(database, "UPDATE chain_actions SET calldata = selector, version = version + 1") == (
        "trg_chain_actions_guard"
    )


def test_the_enqueuers_read_no_calldata_and_no_attempt(engines: dict) -> None:
    for name in ("api", "manager"):
        for statement in (
            "SELECT calldata FROM chain_actions",
            "SELECT signed_tx FROM chain_tx_attempts",
            "SELECT 1 FROM chain_nonce_lanes",
            "UPDATE chain_actions SET state = 'CONFLICT'",
        ):
            assert refused(engines[name], statement) == "42501", (name, statement)
    assert refused(engines["indexer"], "SELECT 1 FROM chain_actions") == "42501"


def test_the_downgrade_refuses_data_and_then_removes_everything(manager, database: Engine, alembic_config: Config) -> None:  # noqa: ANN001
    assert manager.enqueue(action()) is EnqueueResult.CREATED
    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)
    with database.begin() as c:
        c.execute(text("DELETE FROM chain_actions"))
    command.downgrade(alembic_config, PARENT)
    left = rows(database, "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'chain\\_%'")
    assert not {"chain_actions", "chain_tx_attempts", "chain_nonce_lanes"} & {name for (name,) in left}
    command.upgrade(alembic_config, REVISION)


def test_r_b1_a_quarantined_stream_refuses_a_close_that_the_healthy_stream_accepts(  # noqa: ANN001
    relay, manager, database: Engine
) -> None:
    item = pending(relay, manager)
    index(database, item.action)
    good = proof(item.action, event=(w(900), 0))
    with database.begin() as c:
        c.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'FINALIZED_REORG', generation = 1"))
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.REFUSED
    assert rows(database, "SELECT state, version FROM chain_actions") == [("PENDING", 1)]
    # Control: the same proof closes once the checkpoint is healthy, so the refusal above was the quarantine alone.
    with database.begin() as c:
        c.exec_driver_sql("SET LOCAL session_replication_role = replica")  # fixture authority: quarantine is final
        c.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = NULL"))
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.CLOSED


def test_t8_a_quarantined_unrelated_stream_refuses_no_send_and_no_close(  # noqa: ANN001
    relay, manager, database: Engine
) -> None:
    """Design R-C3 / T8: only the streams an action depends on may gate it; today that is its own stream."""
    item = pending(relay, manager)
    index(database, item.action)
    other = _KEY | {"contract": b"\x99" * 20, "hash": w(10), "parent": w(9)}
    with database.begin() as c:
        c.execute(
            text(
                "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                " block_timestamp) VALUES (:chain, :contract, :deployment, 10, :hash, :parent, 1000)"
            ),
            other,
        )
        c.execute(
            text(
                "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                " block_number, block_hash) VALUES (:chain, :contract, :deployment, 10, 10, :hash)"
            ),
            other,
        )
        c.execute(
            text(
                "UPDATE indexer_checkpoints SET quarantine_reason = 'FINALIZED_REORG', generation = 1"
                " WHERE contract = :contract"
            ),
            other,
        )
    claim, of, attempt_id = opened(relay, item.action_ref)
    authorization = relay.authorize_send(claim, attempt_id)
    assert authorization.refusal is None and authorization.signed_tx is not None
    relay.record_outcome(claim, attempt_id, mined(of, success=True, block=10))
    good = proof(item.action, event=(w(900), 0))
    assert relay.close_action(item.action_ref, ClosedState.SUCCEEDED, good, 1) is CloseResult.CLOSED
