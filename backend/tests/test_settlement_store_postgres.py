"""The PostgreSQL settlement store and the provisional B-SETTLE schema delta on real PostgreSQL (BSET-N-21 to 40).

Real logins: ``gpm_manager_app`` runs the store and the direct-INSERT cases, ``gpm_api_app`` the negative role case. The
owner seeds what B-ADMIT, B-DIS and the Indexer would write; every such row is DISPOSABLE FIXTURE EVIDENCE, not a proof
of a production path (the funded admission and the Indexer writer are not on ``main``). The action factory below is a
DISPOSABLE FIXTURE, not the frozen C-ABI builder (TV3's, not yet written). The revision
``0027_settlement_obligation`` (parent ``0026_b_admit_admission``) is applied through Alembic. Threads meet at
barriers; nothing sleeps. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise NOT_RUN.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from itertools import count
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.repositories.settlement import PostgresSettlementStore
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, Abandon, CommitUnknown, PostgresUnitOfWork
from gpu_marketplace.settlement.policy import Decision, HoldReason
from gpu_marketplace.settlement.ports import (
    DiscoveryCursor,
    EscrowRef,
    ObligationKind,
    SettleOutcome,
    SettlementStoreUnavailable,
)
from dispute_pg_support import blocked_on_lock, wait_for
from phase2_pg_support import Phase1Seed, insert_attempt, insert_inbox, insert_signed, seed_phase1
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_schema_constraints import new_id as new_uuid
from test_rollout_readiness_postgres import MANAGER_LOGIN, Logins, logins, owner  # noqa: F401

PARENT = "0026_b_admit_admission"
REVISION = "0027_settlement_obligation"
INDEXER = "gpm_indexer_rw"
AGE = timedelta(hours=1)
NUMBERS = count(1)


def fixture_bind_digest(stream: DeploymentKey, escrow: bytes) -> bytes:
    """DISPOSABLE FIXTURE derivation. The frozen builder (TV3) derives the real keccak digest; this stands in for it."""
    return hashlib.sha256(b"fixture-bind" + stream.contract + stream.deployment_id + escrow).digest()


class FixtureFactory:
    """DISPOSABLE FIXTURE. Not the frozen ABI: the selector, calldata and digest below mean nothing on a chain."""

    def build(self, *, escrow: EscrowRef, decision: Decision, action_id: bytes, obligation_id: UUID) -> NewAction:
        selector = b"\xfe\xed\xfa\xce"
        calldata = selector + escrow.escrow_id + bytes([int(decision)]) + action_id
        return NewAction(
            deployment=escrow.deployment,
            action_id=action_id,
            kind=ActionKind.SETTLE,
            selector=selector,
            calldata=calldata,
            decision=int(decision),
            expected_digest=hashlib.sha256(b"fixture" + calldata).digest(),
            business_id=escrow.escrow_id,
            obligation_id=obligation_id,
        )


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    set_bind_digest(owner, True)  # CONTROLLED TEST INPUT, owner-only; production keeps the NULL body
    set_bound(owner, "3600")  # CONTROLLED TEST INPUT, owner-only; production keeps the NULL body (PENDING_PARAMS)
    return owner


def set_bind_digest(owner: Engine, derive: bool) -> None:
    """The owner replaces the body of the digest function: the fixture derivation, or NULL (the production body)."""
    body = (
        "SELECT sha256(convert_to('fixture-bind', 'UTF8') || $2 || $3 || $4)" if derive else "SELECT CAST(NULL AS bytea)"
    )
    with owner.begin() as connection:
        connection.execute(
            text(
                "CREATE OR REPLACE FUNCTION public.fn_settle_bind_digest(bigint, bytea, bytea, bytea) RETURNS bytea"
                f" LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog AS $digest${body}$digest$"
            )
        )


def set_bound(owner: Engine, expression: str) -> None:
    """The owner replaces the body of the bound function. A runtime login cannot: the function is not its own."""
    with owner.begin() as connection:
        connection.execute(
            text(
                "CREATE OR REPLACE FUNCTION public.fn_settle_checkpoint_max_age_seconds() RETURNS numeric LANGUAGE sql"
                f" STABLE SECURITY INVOKER SET search_path = pg_catalog AS $bound$SELECT CAST({expression} AS numeric)$bound$"
            )
        )


@pytest.fixture
def manager_engine(database: Engine, logins: Logins) -> Engine:  # noqa: F811
    return logins.track(create_engine(logins.url(MANAGER_LOGIN)))


def make_unit(engine: Engine, unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresUnitOfWork:
    return unit_class(sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=10000, statement_timeout_ms=10000)


@pytest.fixture
def store(manager_engine: Engine) -> PostgresSettlementStore:
    return PostgresSettlementStore(make_unit(manager_engine), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)


def h(number: int) -> bytes:
    return number.to_bytes(32, "big")


class World:
    def __init__(self, intent_id: UUID, worker_id: UUID | None, job_id: UUID | None, stream: DeploymentKey, escrow: bytes):
        self.intent_id, self.worker_id, self.job_id, self.stream, self.escrow = intent_id, worker_id, job_id, stream, escrow
        self.seed: Phase1Seed | None = None  # the Phase 1 rows of an admitted world
        self.result_id: str | None = None  # the accepted receipt, when the world has one
        self.dispute_id: UUID | None = None  # the Dispute row, when the world has one


def add_receipt(connection: Connection, seed: Phase1Seed) -> str:
    """DISPOSABLE FIXTURE: an accepted receipt of the Job. Triggers are skipped for the seed only, because an accepted
    receipt needs a settlement closure that this seed does not model (the same stand-in ``dispute_pg_support`` uses)."""
    connection.execute(text("SET LOCAL session_replication_role = replica"))
    attempt = insert_attempt(connection, seed.job_id)
    result = new_uuid()
    insert_inbox(connection, seed.job_id, attempt, result=result)
    insert_signed(connection, seed, attempt, result=result)
    return result


def insert_dispute(connection: Connection, one: World, *, state: str = "OPEN", decision: str | None = None) -> UUID:
    """DISPOSABLE FIXTURE: the Dispute row TX-OPEN-DISPUTE would write. The 0028 guards are skipped here because the
    seeded Job is outside its filing window; the lock order of the real adapters is exercised by the race tests."""
    connection.execute(text("SET LOCAL session_replication_role = replica"))
    seed = one.seed
    return connection.execute(
        text(
            "INSERT INTO disputes (job_id, signed_result_id, client_id, reason, status, decision, resolved_at)"
            " VALUES (:j, :r, :c, 'wrong', :s, :d, CASE WHEN CAST(:resolved AS boolean) THEN clock_timestamp() END)"
            " RETURNING id"
        ),
        {"j": seed.job_id, "r": one.result_id, "c": seed.client_id, "s": state, "d": decision, "resolved": state == "RESOLVED"},
    ).scalar_one()


def resolve_dispute(
    connection: Connection, one: World, decision: str, corrected_to: str | None = None, *, by_other: bool = False
) -> None:
    """DISPOSABLE FIXTURE for what TX-RESOLVE-DISPUTE commits: the resolution and, once, the corrected contribution.
    ``by_other`` records another Dispute as the corrector, which the policy must refuse (R290-04)."""
    connection.execute(text("SET LOCAL session_replication_role = replica"))
    connection.execute(
        text("UPDATE disputes SET status = 'RESOLVED', decision = :d, resolved_at = clock_timestamp() WHERE id = :i"),
        {"d": decision, "i": one.dispute_id},
    )
    if corrected_to is not None:
        connection.execute(
            text(
                "UPDATE job_reputation_contributions SET effective_category = :e, correction_version = 1,"
                " corrected_by_dispute_id = :by, updated_at = now() WHERE job_id = :j"
            ),
            {"e": corrected_to, "by": uuid4() if by_other else one.dispute_id, "j": one.job_id},
        )


def event_tx(stream: DeploymentKey, number: int) -> bytes:
    return h(1000000 + (int.from_bytes(stream.deployment_id, "big") << 16) + number)


def hold_stream_fence(connection: Connection, stream: DeploymentKey) -> None:
    name = f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"
    connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


def index_stream(
    connection: Connection, stream: DeploymentKey, escrow: bytes, *, amount: int, bound: bool, age_seconds: int,
    bind: tuple[bytes, bytes] | None = None,
) -> None:
    """Disposable fixture evidence as the Indexer group: a started stream, a funded and optionally bound escrow."""
    key = {"chain": stream.chain_id, "contract": stream.contract, "deployment": stream.deployment_id}
    stamp = int(time.time()) - age_seconds
    hold_stream_fence(connection, stream)  # 0025: every checkpoint advance holds the exclusive stream fence

    def block(number: int) -> None:
        connection.execute(
            text(
                "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                " block_timestamp) VALUES (:chain, :contract, :deployment, :n, :hash, :parent, :ts)"
            ),
            key | {"n": number, "hash": h(number), "parent": h(number - 1), "ts": stamp},
        )

    def event(number: int, log: int = 0, action: tuple[bytes, bytes] | None = None) -> None:
        connection.execute(
            text(
                "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number,"
                " block_hash, topics, data, action_id, action_digest) VALUES (:chain, :tx, :log, :contract,"
                " :deployment, :n, :hash, ARRAY[CAST(:topic AS bytea)], ''::bytea, :action, :digest)"
            ),
            key | {
                "n": number, "hash": h(number), "tx": event_tx(stream, number), "log": log, "topic": h(1),
                "action": None if action is None else action[0], "digest": None if action is None else action[1],
            },
        )

    def advance(number: int) -> None:
        connection.execute(
            text(
                "UPDATE indexer_checkpoints SET block_number = :n, block_hash = :hash WHERE chain_id = :chain"
                " AND contract = :contract AND deployment_id = :deployment"
            ),
            key | {"n": number, "hash": h(number)},
        )

    block(10)
    connection.execute(
        text(
            "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number, block_number,"
            " block_hash) VALUES (:chain, :contract, :deployment, 10, 10, :hash)"
        ),
        key | {"hash": h(10)},
    )
    block(11)
    event(11)
    connection.execute(
        text(
            "INSERT INTO chain_escrows (chain_id, contract, deployment_id, escrow_id, payer, payee, amount, expires_at,"
            " state, funding_tx_hash, funding_log_index) VALUES (:chain, :contract, :deployment, :escrow, :payer,"
            " :payee, :amount, 1800000000, 1, :tx, 0)"
        ),
        key | {"escrow": escrow, "payer": b"\x04" * 20, "payee": b"\x05" * 20, "amount": amount, "tx": event_tx(stream, 11)},
    )
    advance(11)
    if bound:
        block(12)
        event(12, 0, bind)
        if bind is not None:
            event(12, 1, bind)  # a second event of the same BIND action: the WRONG_EVENT case references this one
        connection.execute(
            text(
                "UPDATE chain_escrows SET state = 2, binding_tx_hash = :tx, binding_log_index = 0, version = version + 1"
                " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment AND escrow_id = :escrow"
            ),
            key | {"tx": event_tx(stream, 12), "escrow": escrow},
        )
        advance(12)


def world(
    database: Engine,
    *,
    state: str = "ADMITTED",
    status: str = "COMPLETED",
    failure: str | None = None,
    age: timedelta = timedelta(days=8),
    categories: tuple[str, str] | None = ("SUCCESS", "SUCCESS"),
    bound: bool = True,
    stamp_age: int = 0,
    intent_amount: int = 120,
    indexed: bool = True,
    decided_offset: int = 0,
    bind: str = "SUCCEEDED",
    receipt: bool = False,
    dispute: bool = False,
) -> World:
    """``bind``: SUCCEEDED, PENDING, NONE, WRONG_DIGEST (finalized, other digest) or WRONG_EVENT (other event).

    ``receipt`` adds an accepted receipt of the Job, ``dispute`` also an OPEN Dispute on it (both need an admitted Job
    with a contribution)."""
    number = next(NUMBERS)
    seed = None
    stream = DeploymentKey(31337, b"\x22" * 20, number.to_bytes(32, "big"))
    escrow = (b"\x30" + number.to_bytes(31, "big"))
    intent_id = uuid4()
    with database.begin() as connection:
        if state == "ADMITTED":
            seed = seed_phase1(connection, status="QUEUED" if status == "CANCELLED" else "RUNNING")
            client, worker_id, job_id, listing = (UUID(seed.client_id), UUID(seed.worker_id), UUID(seed.job_id), seed.listing_id)
            connection.execute(
                text(
                    "UPDATE jobs SET status = :s, failure_reason = :f,"
                    " terminal_at = clock_timestamp() - make_interval(secs => CAST(:secs AS double precision))"
                    " WHERE id = :j"
                ),
                {"s": status, "f": failure, "secs": age.total_seconds(), "j": job_id},
            )
            if categories is not None:
                connection.execute(
                    text(
                        "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category,"
                        " effective_category, applied_at, updated_at) VALUES (:j, :w, :i, :e, now(), now())"
                    ),
                    {"j": job_id, "w": worker_id, "i": categories[0], "e": categories[1]},
                )
        else:
            from test_schema_constraints import add_listing, add_user, add_worker

            client = UUID(add_user(connection, "CLIENT"))
            _, wid = add_worker(connection)
            listing, worker_id, job_id = add_listing(connection, wid), None, None
        connection.execute(
            text(
                "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
                " duration_seconds, created_at, admit_by, quote_committed_at, request_sha256,"
                " price_per_gpu_second_base_units, price_version, listing_version, chain_id, contract, deployment_id,"
                " escrow_id, payer, payee, amount, expires_at, provider_ref, provider_version, payer_binding_id,"
                " payer_binding_version, signature, quote_published_at, state, decided_at, job_id) VALUES (:i, :c,"
                " :key, :l, 1, 60, now() - interval '9 days', now() + interval '1 day', now() - interval '9 days',"
                " :sha, 2, 2, 2, :chain, :contract, :deployment, :escrow, :payer, :payee, :amount, 1800000000,"
                " :provider, 1, :binding, 1, :sig, now() - interval '9 days', :state,"
                " timestamptz '2026-01-01 00:00:00+00' + make_interval(secs => CAST(:offset AS double precision)), :job)"
            ),
            {
                "i": intent_id, "c": client, "key": f"k-{intent_id}", "l": listing, "sha": b"\x01" * 32,
                "chain": stream.chain_id, "contract": stream.contract, "deployment": stream.deployment_id,
                "escrow": escrow, "payer": b"\x04" * 20, "payee": b"\x05" * 20, "amount": intent_amount,
                "provider": b"\x06" * 32, "binding": uuid4(), "sig": b"\x07" * 65, "state": state,
                "offset": decided_offset or number, "job": job_id,
            },
        )
    bind_action = None
    if indexed and bound and bind != "NONE":
        digest = fixture_bind_digest(stream, escrow)
        if bind == "WRONG_DIGEST":
            digest = hashlib.sha256(digest).digest()
        bind_action = (new_id(), digest)
        selector = b"\xb1\xd0\x00\x01"
        with database.begin() as connection:  # DISPOSABLE FIXTURE: B-ADMIT (#292) is the production writer of this row
            connection.execute(
                text(
                    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                    " calldata, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract,"
                    " :deployment, :action, 'BIND', :selector, :calldata, :digest, :business, :obligation)"
                ),
                {
                    "id": uuid4(), "chain": stream.chain_id, "contract": stream.contract,
                    "deployment": stream.deployment_id, "action": bind_action[0], "selector": selector,
                    "calldata": selector + escrow + bind_action[0], "digest": bind_action[1], "business": escrow,
                    "obligation": intent_id,
                },
            )
    if indexed:
        with database.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
            index_stream(connection, stream, escrow, amount=120, bound=bound, age_seconds=stamp_age, bind=bind_action)
    if bind_action is not None and bind != "PENDING":
        with database.begin() as connection:  # closed through the real 0022 guard: event, block and checkpoint must exist
            connection.execute(
                text(
                    "UPDATE chain_actions SET state = 'SUCCEEDED', close_block_number = 12, close_block_hash = :hash,"
                    " close_digest = expected_digest, event_tx_hash = :tx, event_log_index = :log,"
                    " version = version + 1 WHERE kind = 'BIND' AND obligation_id = :obligation"
                ),
                {
                    "hash": h(12), "tx": event_tx(stream, 12), "log": 1 if bind == "WRONG_EVENT" else 0,
                    "obligation": intent_id,
                },
            )
    built = World(intent_id, worker_id, job_id, stream, escrow)
    built.seed = seed
    if receipt or dispute:
        assert seed is not None, "a receipt needs an admitted Job"
        with database.begin() as connection:
            built.result_id = add_receipt(connection, seed)
            if dispute:
                built.dispute_id = insert_dispute(connection, built)
    return built


def actions(database: Engine) -> list:
    with database.connect() as connection:
        return [tuple(r) for r in connection.execute(text("SELECT kind, decision, obligation_id FROM chain_actions WHERE kind = 'SETTLE'"))]


def new_id() -> bytes:
    return uuid4().bytes * 2


# --- decisions ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "decision"),
    [
        ({}, Decision.PAY),
        ({"status": "FAILED", "failure": "WORKER_FAULT", "categories": ("WORKER_FAULT", "WORKER_FAULT")}, Decision.REFUND),
        ({"status": "FAILED", "failure": "JOB_FAULT", "categories": ("NONE", "NONE")}, Decision.REFUND),
        ({"status": "CANCELLED", "categories": None, "age": timedelta(0)}, Decision.REFUND),
        ({"status": "FAILED", "failure": "SYSTEM_FAULT", "categories": None, "age": timedelta(0)}, Decision.REFUND),
        ({"state": "ABORTED_NO_JOB", "categories": None}, Decision.REFUND),
    ],
    ids=("pay", "worker-fault", "job-fault", "cancelled", "system-fault", "no-job-abort"),
)
def test_bset_n_21_each_lawful_end_enqueues_one_settle_with_its_decision(database, store, kwargs, decision) -> None:  # noqa: ANN001
    one = world(database, **kwargs)
    result = store.decide(intent_id=one.intent_id, proposed_action_id=new_id())
    assert result.outcome is SettleOutcome.ENQUEUED and result.settlement.decision is decision
    assert actions(database) == [("SETTLE", int(decision), one.intent_id)]


def test_bset_n_22_r290_01_an_open_window_holds_and_stays_discoverable(database, store) -> None:  # noqa: ANN001
    one = world(database, age=timedelta(hours=167))
    result = store.decide(intent_id=one.intent_id, proposed_action_id=new_id())
    assert (result.outcome, result.hold) == (SettleOutcome.HELD, HoldReason.DISPUTE_WINDOW_OPEN)
    assert actions(database) == []
    assert [o.intent_id for o in store.find_undecided(limit=10)] == [one.intent_id]


def test_bset_n_23_r290_02_a_later_decider_gets_the_first_committed_identity(database, store) -> None:  # noqa: ANN001
    one = world(database)
    first = store.decide(intent_id=one.intent_id, proposed_action_id=new_id())
    second = store.decide(intent_id=one.intent_id, proposed_action_id=new_id())
    assert first.outcome is SettleOutcome.ENQUEUED and second.outcome is SettleOutcome.ALREADY_DECIDED
    assert second.settlement == first.settlement == store.read_settlement(intent_id=one.intent_id)
    assert len(actions(database)) == 1
    assert store.find_undecided(limit=10) == ()


def test_bset_n_24_r290_02_eight_barrier_joined_deciders_commit_one_action(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    barrier = threading.Barrier(8)
    results = []

    def decider() -> None:
        own = PostgresSettlementStore(make_unit(manager_engine), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
        barrier.wait(timeout=30)
        results.append(own.decide(intent_id=one.intent_id, proposed_action_id=new_id()))

    threads = [threading.Thread(target=decider) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(r.outcome.value for r in results) == ["ALREADY_DECIDED"] * 7 + ["ENQUEUED"]
    assert len({r.settlement.action_id for r in results}) == 1 and len(actions(database)) == 1


class _LostAfterCommit(PostgresUnitOfWork):
    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitUnknown(None, super().write(work, report=report).value)


class _LostWithRollback(PostgresUnitOfWork):
    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitUnknown(None, super().write(lambda tx: Abandon(work(tx)), report=report).value)


@pytest.mark.parametrize("unit_class", (_LostAfterCommit, _LostWithRollback), ids=("committed", "rolled-back"))
def test_bset_n_25_r290_07_a_lost_acknowledgement_is_settled_by_readback_and_keeps_the_id(  # noqa: ANN001
    database, store, manager_engine, unit_class
) -> None:
    one = world(database)
    committed = unit_class is _LostAfterCommit
    lost = PostgresSettlementStore(make_unit(manager_engine, unit_class), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
    proposed = new_id()
    with pytest.raises(CommitOutcomeUnknown):
        lost.decide(intent_id=one.intent_id, proposed_action_id=proposed)
    stored = store.read_settlement(intent_id=one.intent_id)
    assert (stored is not None) is committed
    again = store.decide(intent_id=one.intent_id, proposed_action_id=proposed if not committed else new_id())
    assert again.outcome is (SettleOutcome.ALREADY_DECIDED if committed else SettleOutcome.ENQUEUED)
    assert again.settlement.action_id == (stored.action_id if committed else proposed)


# --- evidence -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "outcome"),
    [
        ({"indexed": False}, SettleOutcome.EVIDENCE_UNAVAILABLE),  # no checkpoint
        ({"stamp_age": 7200}, SettleOutcome.EVIDENCE_UNAVAILABLE),  # stale checkpoint block
        ({"bound": False}, SettleOutcome.NOT_FUNDED),  # FUNDED, not BOUND
        ({"intent_amount": 121}, SettleOutcome.CONFLICT),  # stored terms differ from the finalized escrow
        ({"bind": "NONE"}, SettleOutcome.EVIDENCE_UNAVAILABLE),  # no BIND action of the intent
        ({"bind": "PENDING"}, SettleOutcome.EVIDENCE_UNAVAILABLE),  # the BIND is not finalized yet
        ({"bind": "WRONG_DIGEST"}, SettleOutcome.CONFLICT),  # a finalized BIND of another escrow or deployment
        ({"bind": "WRONG_EVENT"}, SettleOutcome.CONFLICT),  # the escrow references an event other than the BIND's
    ],
    ids=("no-checkpoint", "stale", "unbound", "terms-differ", "no-bind", "bind-pending", "bind-other-digest", "bind-other-event"),
)
def test_bset_n_26_r290_05_missing_stale_unbound_or_contradicting_evidence_writes_nothing(database, store, kwargs, outcome) -> None:  # noqa: ANN001
    one = world(database, **kwargs)
    assert store.decide(intent_id=one.intent_id, proposed_action_id=new_id()).outcome is outcome
    assert actions(database) == []
    assert [o.intent_id for o in store.find_undecided(limit=10)] == [one.intent_id]  # still discoverable


def test_bset_n_27_r290_05_a_quarantined_stream_refuses_a_new_decision_but_not_the_replay(database, store) -> None:  # noqa: ANN001
    refused = world(database)
    decided = world(database)
    assert store.decide(intent_id=decided.intent_id, proposed_action_id=new_id()).outcome is SettleOutcome.ENQUEUED
    with database.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
        for one in (refused, decided):
            hold_stream_fence(connection, one.stream)
        connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'FIXTURE_QUARANTINE', generation = generation + 1"))
    assert store.decide(intent_id=refused.intent_id, proposed_action_id=new_id()).outcome is SettleOutcome.EVIDENCE_UNAVAILABLE
    assert store.decide(intent_id=decided.intent_id, proposed_action_id=new_id()).outcome is SettleOutcome.ALREADY_DECIDED
    assert len(actions(database)) == 1


def test_r_b1_the_backstop_refuses_a_direct_insert_on_a_quarantined_stream(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    with database.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
        hold_stream_fence(connection, one.stream)
        connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'FIXTURE_QUARANTINE', generation = generation + 1"))
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"
    assert actions(database) == []


def test_t8_a_quarantined_unrelated_stream_does_not_refuse_a_decision(database, store) -> None:  # noqa: ANN001
    one = world(database)
    other = {"chain": one.stream.chain_id, "contract": b"\x99" * 20, "deployment": one.stream.deployment_id}
    other |= {"hash": h(10), "parent": h(9)}
    with database.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                " block_timestamp) VALUES (:chain, :contract, :deployment, 10, :hash, :parent, 1000)"
            ),
            other,
        )
        connection.execute(
            text(
                "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                " block_number, block_hash) VALUES (:chain, :contract, :deployment, 10, 10, :hash)"
            ),
            other,
        )
        connection.execute(
            text(
                "UPDATE indexer_checkpoints SET quarantine_reason = 'FIXTURE_QUARANTINE', generation = generation + 1"
                " WHERE contract = :contract"
            ),
            other,
        )
    assert store.decide(intent_id=one.intent_id, proposed_action_id=new_id()).outcome is SettleOutcome.ENQUEUED


# --- Worker hold ----------------------------------------------------------------------


def hold(database: Engine, worker_id: UUID) -> None:
    with database.begin() as connection:
        connection.execute(
            text("UPDATE workers SET security_hold = true, security_hold_version = 1 WHERE id = :w"), {"w": worker_id}
        )


def test_bset_n_28_q3_a_held_worker_defers_pay_durably_and_never_a_refund_or_a_replay(database, store) -> None:  # noqa: ANN001
    paying = world(database)
    refunding = world(database, status="FAILED", failure="WORKER_FAULT", categories=("WORKER_FAULT", "WORKER_FAULT"))
    hold(database, paying.worker_id)
    hold(database, refunding.worker_id)
    result = store.decide(intent_id=paying.intent_id, proposed_action_id=new_id())
    assert (result.outcome, result.hold) == (SettleOutcome.HELD, HoldReason.WORKER_SECURITY_HOLD)
    assert store.decide(intent_id=refunding.intent_id, proposed_action_id=new_id()).settlement.decision is Decision.REFUND
    assert actions(database) == [("SETTLE", 2, refunding.intent_id)]
    assert paying.intent_id in [o.intent_id for o in store.find_undecided(limit=10)]  # durable, not discarded


def test_bset_n_28_q3_a_hold_set_after_the_decision_does_not_turn_it_into_a_conflict(database, store) -> None:  # noqa: ANN001
    one = world(database)
    first = store.decide(intent_id=one.intent_id, proposed_action_id=new_id())
    hold(database, one.worker_id)
    assert store.decide(intent_id=one.intent_id, proposed_action_id=new_id()).settlement == first.settlement


# --- discovery fairness ---------------------------------------------------------------


def test_bset_n_29_r290_07_a_held_prefix_cannot_starve_a_later_eligible_obligation(database, store) -> None:  # noqa: ANN001
    held = [world(database, age=timedelta(hours=1), decided_offset=10 + n) for n in range(3)]
    eligible = world(database, decided_offset=100)
    seen: list[UUID] = []
    cursor = None
    for _ in range(3):
        page = store.find_undecided(limit=2, after=cursor)
        if not page:
            break
        for item in page:
            result = store.decide(intent_id=item.intent_id, proposed_action_id=new_id())
            seen.append(item.intent_id)
            assert (result.outcome is SettleOutcome.ENQUEUED) is (item.intent_id == eligible.intent_id)
        cursor = DiscoveryCursor(page[-1].decided_at, page[-1].intent_id)
    assert set(seen) == {w.intent_id for w in held} | {eligible.intent_id}
    kinds = {o.kind for o in store.find_undecided(limit=10)}
    assert kinds == {ObligationKind.ADMITTED_JOB}


# --- direct INSERT as the Manager (the backstop) --------------------------------------

INSERT = (
    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector, calldata,"
    " decision, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract, :deployment, :action,"
    " 'SETTLE', :selector, :calldata, :decision, :digest, :business, :obligation)"
)


FENCES = ("worker", "intent", "stream")


def take_fences(connection: Connection, one: World, fences: tuple[str, ...]) -> None:
    """What the adapter holds when it inserts: the canonical keys of the Worker, the intent and the stream, and the bound."""
    if "worker" in fences and one.worker_id is not None:
        connection.execute(
            text("SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": one.worker_id},
        )
    if "intent" in fences:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('settle:' || CAST(:i AS text), 0))"), {"i": one.intent_id}
        )
    if "stream" in fences:
        name = f"chain_index:{one.stream.chain_id}:{one.stream.contract.hex()}:{one.stream.deployment_id.hex()}"
        connection.execute(text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))"), {"name": name})


def direct(
    engine: Engine, one: World, decision: int, *, escrow: bytes | None = None, fences: tuple[str, ...] = FENCES,
    inside=None,  # noqa: ANN001
) -> None:
    action = FixtureFactory().build(
        escrow=EscrowRef(one.stream, escrow or one.escrow), decision=Decision(decision), action_id=new_id(),
        obligation_id=one.intent_id,
    )
    with engine.begin() as connection:
        take_fences(connection, one, fences)
        connection.execute(
            text(INSERT),
            {
                "id": uuid4(), "chain": one.stream.chain_id, "contract": one.stream.contract,
                "deployment": one.stream.deployment_id, "action": action.action_id, "selector": action.selector,
                "calldata": action.calldata, "decision": decision, "digest": action.expected_digest,
                "business": action.business_id, "obligation": one.intent_id,
            },
        )
        if inside is not None:
            inside()


def refused(engine: Engine, one: World, decision: int, **kwargs: object) -> str:
    with pytest.raises(DBAPIError) as caught:
        direct(engine, one, decision, **kwargs)
    return caught.value.orig.diag.constraint_name or caught.value.orig.sqlstate


@pytest.mark.parametrize(
    ("kwargs", "wrong"),
    [
        ({}, 2),  # a SUCCESS outcome refunded
        ({"status": "FAILED", "failure": "WORKER_FAULT", "categories": ("WORKER_FAULT", "WORKER_FAULT")}, 1),
        ({"age": timedelta(hours=1)}, 1),  # window open
        ({"status": "CANCELLED", "categories": None, "age": timedelta(0)}, 1),
        ({"state": "ABORTED_NO_JOB", "categories": None}, 1),
        ({"bound": False}, 1),
        ({"indexed": False}, 1),
        ({"bind": "NONE"}, 1),
        ({"bind": "PENDING"}, 1),
        ({"bind": "WRONG_DIGEST"}, 1),
        ({"bind": "WRONG_EVENT"}, 1),
    ],
    ids=(
        "success-refunded", "fault-paid", "window-open", "cancelled-paid", "abort-paid", "unbound", "no-checkpoint",
        "no-bind", "bind-pending", "bind-other-digest", "bind-other-event",
    ),
)
def test_bset_n_30_r290_08_the_backstop_refuses_an_unlawful_direct_insert(database, manager_engine, kwargs, wrong) -> None:  # noqa: ANN001
    one = world(database, **kwargs)
    assert refused(manager_engine, one, wrong) == "trg_chain_actions_settle_backstop"
    assert actions(database) == []


def test_bset_n_30_the_backstop_refuses_wrong_escrow_unknown_intent_and_a_held_pay(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    assert refused(manager_engine, one, 1, escrow=b"\x99" * 32) == "trg_chain_actions_settle_backstop"
    ghost = World(uuid4(), None, None, one.stream, one.escrow)
    assert refused(manager_engine, ghost, 2) == "trg_chain_actions_settle_backstop"
    hold(database, one.worker_id)
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"
    assert actions(database) == []


def test_bset_n_30_a_lawful_direct_insert_is_accepted_and_a_second_is_refused(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    direct(manager_engine, one, 1)
    with pytest.raises(DBAPIError) as caught:
        direct(manager_engine, one, 1)
    assert caught.value.orig.sqlstate == "23505"
    assert len(actions(database)) == 1


def test_bset_n_31_the_api_login_cannot_insert_a_settle_row(database, logins: Logins) -> None:  # noqa: F811
    one = world(database)
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    with pytest.raises(DBAPIError) as caught:
        direct(api, one, 1)
    assert caught.value.orig.sqlstate in {"42501"}


# --- grants and migration -------------------------------------------------------------


def test_bset_n_32_the_manager_reads_only_the_listed_columns(database, manager_engine) -> None:  # noqa: ANN001
    with manager_engine.connect() as connection:
        for statement in (
            "SELECT intent_id, state, job_id, escrow_id, payer, payee, amount FROM escrow_intents",
            "SELECT id, job_id, status, decision FROM disputes",
            "SELECT block_number, block_hash, block_timestamp FROM chain_blocks",
            "SELECT kind, state, obligation_id, expected_digest, event_tx_hash, event_log_index FROM chain_actions",
        ):
            connection.execute(text(statement)).all()
    for statement in (
        "SELECT signature FROM escrow_intents",
        "SELECT reason FROM disputes",
        "SELECT decision_reason FROM disputes",
        "SELECT parent_hash FROM chain_blocks",
        "SELECT topics FROM chain_events",
        "SELECT decision FROM chain_actions",
        "SELECT calldata FROM chain_actions",
        "SELECT business_id FROM chain_actions",
        "SELECT close_digest FROM chain_actions",
    ):
        with pytest.raises(DBAPIError) as caught, manager_engine.connect() as connection:
            connection.execute(text(statement))
        assert caught.value.orig.sqlstate == "42501", statement


def test_bset_n_33_the_revision_refuses_a_replayed_upgrade_and_a_downgrade_over_evidence(database, alembic_config) -> None:  # noqa: ANN001
    script = ScriptDirectory.from_config(alembic_config)
    module = script.get_revision(REVISION).module
    with pytest.raises(Exception, match="alembic_version"), database.begin() as connection:
        module.apply_upgrade(connection, script)  # the version table is at the revision itself, not its parent
    one = world(database)
    direct(database, one, 1)  # the owner is not a Manager: the SETTLE row is evidence
    with pytest.raises(Exception, match="evidence"):
        command.downgrade(alembic_config, PARENT)
    with database.begin() as connection:
        connection.execute(text("ALTER TABLE chain_actions DISABLE TRIGGER USER"))
        connection.execute(text("DELETE FROM chain_actions"))
        connection.execute(text("ALTER TABLE chain_actions ENABLE TRIGGER USER"))
    command.downgrade(alembic_config, PARENT)
    with database.connect() as connection:  # nothing of the revision is left
        left = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_proc WHERE proname IN ('fn_chain_actions_settle_backstop',"
                " 'fn_settle_checkpoint_max_age_seconds', 'fn_settle_bind_digest'))"
                " + (SELECT count(*) FROM pg_policy WHERE polname = 'pl_chain_actions_manager_settle_insert')"
                " + (SELECT count(*) FROM pg_class WHERE relname = 'ix_escrow_intents_settle_discovery')"
                " + (SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_chain_actions_settle_backstop')"
            )
        ).scalar_one()
        assert left == 0
        assert connection.execute(
            text("SELECT has_column_privilege('gpm_manager_rw', 'public.chain_actions', 'event_tx_hash', 'SELECT')")
        ).scalar_one() is False
    command.upgrade(alembic_config, REVISION)
    with database.connect() as connection:
        assert connection.execute(
            text("SELECT has_column_privilege('gpm_manager_rw', 'public.chain_actions', 'event_tx_hash', 'SELECT')")
        ).scalar_one() is True


# --- the backstop takes no lock out of order and does not guess the evidence (R290-05, R290-06, R290-08) ---------


@pytest.mark.parametrize(
    "missing", [("intent", "stream"), ("worker", "stream"), ("worker", "intent")], ids=("no-worker", "no-intent", "no-stream")
)
def test_bset_n_34_r290_06_a_direct_insert_without_a_canonical_fence_is_refused(database, manager_engine, missing) -> None:  # noqa: ANN001
    one = world(database)
    assert refused(manager_engine, one, 1, fences=missing) == "trg_chain_actions_settle_backstop"
    assert actions(database) == []


def test_bset_n_34_r290_06_the_no_job_path_needs_only_the_intent_and_the_stream(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database, state="ABORTED_NO_JOB", categories=None)
    assert refused(manager_engine, one, 2, fences=("stream",)) == "trg_chain_actions_settle_backstop"
    assert refused(manager_engine, one, 2, fences=("intent",)) == "trg_chain_actions_settle_backstop"
    direct(manager_engine, one, 2, fences=("intent", "stream"))
    assert actions(database) == [("SETTLE", 2, one.intent_id)]


@pytest.mark.parametrize(
    "bound",
    ["NULL", "'NaN'", "'Infinity'", "'-Infinity'", "0", "-5", "1e300"],
    ids=("unapproved", "nan", "infinity", "minus-infinity", "zero", "negative", "oversized"),
)
def test_bset_n_35_r290_05_an_absent_or_unusable_bound_fails_closed_for_every_caller(database, manager_engine, bound) -> None:  # noqa: ANN001
    one = world(database)
    set_bound(database, bound)
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"
    store = PostgresSettlementStore(make_unit(manager_engine), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
    with pytest.raises(SettlementStoreUnavailable):
        store.decide(intent_id=one.intent_id, proposed_action_id=new_id())  # the adapter is gated by the same bound
    assert actions(database) == []
    assert [o.intent_id for o in store.find_undecided(limit=10)] == [one.intent_id]  # the obligation stays durable


def test_bset_n_35_r290_05_a_refund_is_also_gated_by_the_bound(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database, status="FAILED", failure="WORKER_FAULT", categories=("WORKER_FAULT", "WORKER_FAULT"))
    set_bound(database, "NULL")
    assert refused(manager_engine, one, 2) == "trg_chain_actions_settle_backstop"  # no bypass of the evidence gate
    set_bound(database, "3600")
    direct(manager_engine, one, 2)  # the controlled test input makes the lawful refund pass
    assert actions(database) == [("SETTLE", 2, one.intent_id)]


def test_bset_n_35_r290_05_the_runtime_login_cannot_replace_or_shadow_the_bound(database, manager_engine) -> None:  # noqa: ANN001
    with manager_engine.connect() as connection:
        with pytest.raises(DBAPIError) as caught:
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION public.fn_settle_checkpoint_max_age_seconds() RETURNS numeric"
                    " LANGUAGE sql AS 'SELECT 1e9::numeric'"
                )
            )
        assert caught.value.orig.sqlstate in {"42501", "42P07"}


def test_bset_n_35_r290_05_a_stale_checkpoint_is_refused_and_a_wider_owner_bound_makes_it_fresh(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database, stamp_age=7200)
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"  # the controlled bound is 3600 s
    set_bound(database, "86400")
    direct(manager_engine, one, 1)
    assert len(actions(database)) == 1



def blocked(database: Engine, *, minimum: int = 1) -> None:
    """Waits (bounded) until another session is waiting on an advisory lock."""
    deadline = time.monotonic() + 20
    pause = threading.Event()
    while time.monotonic() < deadline:
        with database.connect() as connection:
            waiting = connection.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            ).scalar_one()
        if waiting >= minimum:
            return
        pause.wait(0.05)
    raise AssertionError("no session is waiting for the lock")


def test_bset_n_36_r290_06_a_direct_insert_that_commits_first_is_replayed_by_the_adapter(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    inserted, release = threading.Event(), threading.Event()
    outcome: list = []

    def hold() -> None:
        inserted.set()
        assert release.wait(30)

    inserter = threading.Thread(target=direct, args=(manager_engine, one, 1), kwargs={"inside": hold})
    inserter.start()
    assert inserted.wait(30)
    own = PostgresSettlementStore(make_unit(manager_engine), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
    decider = threading.Thread(target=lambda: outcome.append(own.decide(intent_id=one.intent_id, proposed_action_id=new_id())))
    decider.start()
    blocked(database)  # the adapter waits on the obligation the direct writer holds
    assert outcome == []
    release.set()
    inserter.join()
    decider.join()
    assert outcome[0].outcome is SettleOutcome.ALREADY_DECIDED and outcome[0].settlement.decision is Decision.PAY
    assert len(actions(database)) == 1


class GatedFactory(FixtureFactory):
    def __init__(self) -> None:
        self.built, self.go = threading.Event(), threading.Event()

    def build(self, **kwargs):  # noqa: ANN003, ANN201
        self.built.set()
        assert self.go.wait(30)
        return super().build(**kwargs)


def test_bset_n_36_r290_06_an_adapter_that_holds_the_fences_first_makes_the_direct_insert_lose(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    gated = GatedFactory()
    own = PostgresSettlementStore(make_unit(manager_engine), factory=gated, max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
    outcome: list = []
    decider = threading.Thread(target=lambda: outcome.append(own.decide(intent_id=one.intent_id, proposed_action_id=new_id())))
    decider.start()
    assert gated.built.wait(30)  # the adapter holds Worker, intent, Listing, stream and Job
    failure: list = []

    def attempt() -> None:
        try:
            direct(manager_engine, one, 1)
        except DBAPIError as error:
            failure.append(error.orig.sqlstate)

    inserter = threading.Thread(target=attempt)
    inserter.start()
    blocked(database)  # the direct writer waits on the intent fence the adapter holds
    gated.go.set()
    decider.join()
    inserter.join()
    assert outcome[0].outcome is SettleOutcome.ENQUEUED and failure == ["23505"]
    assert len(actions(database)) == 1


# --- the finalized BIND (DEC-P3-BSETTLE-CLOSEOUT-06) -------------------------------------------------------------


def test_bset_n_38_closeout_06_the_digest_is_derived_in_the_database_and_is_fail_closed_without_it(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    set_bind_digest(database, False)  # the production body: no trusted derivation exists yet
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"
    store = PostgresSettlementStore(make_unit(manager_engine), factory=FixtureFactory(), max_checkpoint_age=AGE, bind_digest=fixture_bind_digest)
    with pytest.raises(SettlementStoreUnavailable):
        store.decide(intent_id=one.intent_id, proposed_action_id=new_id())  # the adapter alone is not the gate
    assert actions(database) == []
    set_bind_digest(database, True)  # the controlled test input: a fixture derivation from trusted inputs only
    assert store.decide(intent_id=one.intent_id, proposed_action_id=new_id()).outcome is SettleOutcome.ENQUEUED


def test_bset_n_38_closeout_06_the_runtime_login_cannot_replace_the_digest_function(database, manager_engine) -> None:  # noqa: ANN001
    with manager_engine.connect() as connection:
        with pytest.raises(DBAPIError) as caught:
            connection.execute(
                text(
                    "CREATE OR REPLACE FUNCTION public.fn_settle_bind_digest(bigint, bytea, bytea, bytea) RETURNS bytea"
                    " LANGUAGE sql AS 'SELECT sha256(''x''::bytea)'"
                )
            )
        assert caught.value.orig.sqlstate == "42501"


def test_bset_n_38_closeout_06_a_bind_closed_for_another_deployment_or_intent_is_not_evidence(database, manager_engine) -> None:  # noqa: ANN001
    one = world(database)
    other = world(database)
    with database.begin() as connection:  # the BIND of the other intent now claims this one's obligation: refused by shape
        connection.execute(text("ALTER TABLE chain_actions DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE chain_actions SET obligation_id = :new WHERE kind = 'BIND' AND obligation_id = :old"),
            {"new": uuid4(), "old": one.intent_id},
        )
        connection.execute(text("ALTER TABLE chain_actions ENABLE TRIGGER USER"))
    assert refused(manager_engine, one, 1) == "trg_chain_actions_settle_backstop"
    direct(manager_engine, other, 1)  # the unrelated world is untouched and lawful


# --- disputes: the correction a decision uses, and the lock order against filing and resolution --------------------


def decide(store: PostgresSettlementStore, one: World):  # noqa: ANN201
    return store.decide(intent_id=one.intent_id, proposed_action_id=new_id())


@pytest.mark.parametrize(
    ("decision", "corrected_to", "settle"),
    [
        ("UPHELD", "WORKER_FAULT", Decision.REFUND),  # the Worker was at fault: the corrected category refunds
        ("UPHELD", "NONE", Decision.REFUND),
        ("UPHELD", "SUCCESS", Decision.PAY),  # UPHELD with a zero net delta still pays
        ("REJECTED", None, Decision.PAY),  # the receipt stands
    ],
    ids=("upheld-worker-fault", "upheld-none", "upheld-zero-net", "rejected"),
)
def test_bset_n_06_an_open_dispute_holds_and_its_resolution_releases_with_the_corrected_category(  # noqa: ANN001
    database, store, decision, corrected_to, settle
) -> None:
    one = world(database, dispute=True)
    held = decide(store, one)
    assert (held.outcome, held.hold) == (SettleOutcome.HELD, HoldReason.DISPUTE_OPEN)
    assert actions(database) == []
    assert [o.intent_id for o in store.find_undecided(limit=10)] == [one.intent_id]  # still discoverable while held
    with database.begin() as connection:
        resolve_dispute(connection, one, decision, corrected_to)
    released = decide(store, one)
    assert released.outcome is SettleOutcome.ENQUEUED and released.settlement.decision is settle
    assert decide(store, one).outcome is SettleOutcome.ALREADY_DECIDED  # used once
    assert actions(database) == [("SETTLE", int(settle), one.intent_id)]


@pytest.mark.parametrize(
    ("decision", "corrected_to", "by_other"),
    [
        ("UPHELD", "WORKER_FAULT", True),  # corrected by a Dispute that is not this Job's
        ("UPHELD", None, False),  # resolved UPHELD, but the contribution was never corrected
        ("REJECTED", "WORKER_FAULT", False),  # REJECTED must leave the contribution as the receipt made it
    ],
    ids=("other-dispute", "upheld-uncorrected", "rejected-corrected"),
)
def test_bset_n_06_r290_04_a_wrong_correction_provenance_is_refused_and_writes_nothing(  # noqa: ANN001
    database, store, decision, corrected_to, by_other
) -> None:
    one = world(database, dispute=True)
    with database.begin() as connection:
        resolve_dispute(connection, one, decision, corrected_to, by_other=by_other)
    assert decide(store, one).outcome is SettleOutcome.CONFLICT
    assert actions(database) == []
    assert [o.intent_id for o in store.find_undecided(limit=10)] == [one.intent_id]


def take_domain_locks(connection: Connection, one: World, *, job: bool = True) -> None:
    """What TX-OPEN-DISPUTE and TX-RESOLVE-DISPUTE take, in their order: the Listing, then the Job. DISPOSABLE
    FIXTURE: the real adapters need other logins; this takes the same rows in the same order as owner."""
    connection.execute(
        text("SELECT id FROM gpu_listings WHERE id = (SELECT listing_id FROM jobs WHERE id = :j) FOR UPDATE"),
        {"j": one.job_id},
    )
    if job:
        connection.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": one.job_id})


def decide_in_background(pool: ThreadPoolExecutor, store: PostgresSettlementStore, one: World):  # noqa: ANN201
    return pool.submit(store.decide, intent_id=one.intent_id, proposed_action_id=new_id())


def test_bset_n_01_a_filing_that_holds_the_domain_locks_first_holds_the_decision(database, store) -> None:  # noqa: ANN001
    """Filing commits first: the decision queues behind the Listing lock, takes no Job lock while it waits, and then
    reads the committed OPEN Dispute."""
    one = world(database, receipt=True)
    with ThreadPoolExecutor(1) as pool:
        with database.begin() as filing:
            take_domain_locks(filing, one, job=False)
            deciding = decide_in_background(pool, store, one)
            wait_for(lambda: blocked_on_lock(database, MANAGER_LOGIN), what="the decision to wait for the Listing lock")
            # Listing before Job: a decision that waits on the Listing holds no Job lock yet, so the filing can take it.
            filing.execute(text("SET LOCAL lock_timeout = '1s'"))
            filing.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE NOWAIT"), {"j": one.job_id})
            one.dispute_id = insert_dispute(filing, one)
            assert actions(database) == []
        result = deciding.result(30)
    assert (result.outcome, result.hold) == (SettleOutcome.HELD, HoldReason.DISPUTE_OPEN)
    assert actions(database) == []


def test_bset_n_01_a_resolution_that_holds_the_domain_locks_first_is_never_decided_around(database, store) -> None:  # noqa: ANN001
    """Resolution commits first: the decision queues, then uses the corrected category and not the stale receipt one."""
    one = world(database, dispute=True)
    with ThreadPoolExecutor(1) as pool:
        with database.begin() as resolving:
            take_domain_locks(resolving, one)
            deciding = decide_in_background(pool, store, one)
            wait_for(lambda: blocked_on_lock(database, MANAGER_LOGIN), what="the decision to wait for the Listing lock")
            resolve_dispute(resolving, one, "UPHELD", "WORKER_FAULT")
            assert actions(database) == []
        result = deciding.result(30)
    assert result.outcome is SettleOutcome.ENQUEUED and result.settlement.decision is Decision.REFUND  # not PAY
    assert actions(database) == [("SETTLE", int(Decision.REFUND), one.intent_id)]


def test_bset_n_01_a_decision_committed_first_is_not_reversed_by_a_later_filing(database, store) -> None:  # noqa: ANN001
    """Decision commits first: the filing then finds the locks free, and the stored decision stands."""
    one = world(database, receipt=True)
    assert decide(store, one).outcome is SettleOutcome.ENQUEUED
    with database.begin() as filing:
        filing.execute(text("SET LOCAL lock_timeout = '1s'"))  # the decision holds nothing after it commits
        take_domain_locks(filing, one)
        one.dispute_id = insert_dispute(filing, one)
    replay = decide(store, one)
    assert replay.outcome is SettleOutcome.ALREADY_DECIDED and replay.settlement.decision is Decision.PAY
    assert actions(database) == [("SETTLE", int(Decision.PAY), one.intent_id)]

