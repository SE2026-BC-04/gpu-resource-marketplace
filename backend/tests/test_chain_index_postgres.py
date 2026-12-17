"""``repositories/chain_index.py`` as ``gpm_indexer_app`` on real PostgreSQL (FIN-08, 09, 10, 21, 25).

The login is created for the test and dropped afterwards; no migration creates it. Only the disposable cluster that
passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from db_safety import TestDatabase
from gpu_marketplace.chain_index.indexer import BoundedEscrowIndexer
from gpu_marketplace.chain_index.ports import (
    ApplyResult,
    Bound,
    EscrowChange,
    FinalizedBlock,
    FinalizedEvent,
    Funded,
    Paid,
    QuarantineResult,
    Refunded,
    StartResult,
    batch_applied,
    expected_initialization_proof,
    initialization_absent,
    initialization_applied,
)
from gpu_marketplace.common.a_rpc_readonly import RpcMethod, RpcPolicy
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.chain_index import PostgresChainIndexStore
from gpu_marketplace.repositories.unit_of_work import (
    INDEXER_IDENTITY,
    Abandon,
    CommitUnknown,
    PostgresUnitOfWork,
)
from test_chain_index_batch import T_FUND, T_PAID, Rpc, config, log
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)

LOGIN, GROUP = "gpm_indexer_app", "gpm_indexer_rw"
STREAM = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
ESCROW = b"\x33" * 32
PAYER, PAYEE = b"\x44" * 20, b"\x55" * 20


def w(number: int) -> bytes:
    return number.to_bytes(32, "big")


def hx(value: bytes) -> str:
    return "0x" + value.hex()


def block(number: int, **overrides: object) -> FinalizedBlock:
    return replace(FinalizedBlock(number, w(number), w(number - 1), 1000 + number), **overrides)


def event(number: int, log_index: int = 0, **overrides: object) -> FinalizedEvent:
    base = FinalizedEvent(w(5000 + number), log_index, number, w(number), (w(1), ESCROW), b"\x01", None, None)
    return replace(base, **overrides)


def funded(of: FinalizedEvent, escrow: bytes = ESCROW, amount: int = 5) -> EscrowChange:
    return EscrowChange(escrow, of.tx_hash, of.log_index, Funded(PAYER, PAYEE, amount, 100))


def change(of: FinalizedEvent, kind: object, escrow: bytes = ESCROW) -> EscrowChange:
    return EscrowChange(escrow, of.tx_hash, of.log_index, kind)


DEPLOY = block(10)
DEPLOY_EVENT = event(10)
DEPLOY_CHANGES = (funded(DEPLOY_EVENT),)


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, "0020_chain_index_schema")
    return owner


@pytest.fixture
def make_store(database: Engine, test_database: TestDatabase) -> Iterator[object]:
    password = secrets.token_hex(16)
    with database.begin() as connection:
        connection.exec_driver_sql(f"DROP ROLE IF EXISTS {LOGIN}")
        connection.exec_driver_sql(f"CREATE ROLE {LOGIN} LOGIN PASSWORD '{password}' IN ROLE {GROUP}")
    url = make_url(test_database.url).set(username=LOGIN, password=password).render_as_string(hide_password=False)
    engine = create_engine(url)

    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresChainIndexStore:
        unit = unit_class(
            sessionmaker(engine), identity=INDEXER_IDENTITY, lock_timeout_ms=10000, statement_timeout_ms=10000
        )
        return PostgresChainIndexStore(unit)

    try:
        yield build
    finally:
        engine.dispose()
        with database.begin() as connection:
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {LOGIN}")


@pytest.fixture
def store(make_store) -> PostgresChainIndexStore:  # noqa: ANN001
    return make_store()


@pytest.fixture
def started(store: PostgresChainIndexStore) -> PostgresChainIndexStore:
    assert store.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.CREATED
    return store


def snapshot(database: Engine) -> tuple:
    with database.connect() as c:
        return tuple(
            tuple(c.execute(text(f"SELECT * FROM {table} ORDER BY {order}")).all())
            for table, order in (
                ("indexer_checkpoints", "chain_id"),
                ("chain_blocks", "block_number"),
                ("chain_events", "block_number, log_index"),
                ("chain_escrows", "escrow_id"),
                ("indexer_initialization_changes", "tx_hash, log_index"),
            )
        )


def apply(store, number: int, events=(), changes=(), *, expected: int | None = None, generation: int = 0):  # noqa: ANN001
    return store.apply_finalized(
        STREAM, generation, number - 1 if expected is None else expected, (block(number),), events, changes
    )


def escrow_row(database: Engine, escrow: bytes = ESCROW) -> tuple[int, int]:
    with database.connect() as c:
        row = c.execute(text("SELECT state, version FROM chain_escrows WHERE escrow_id = :e"), {"e": escrow}).one()
    return row.state, row.version


# --- initialization -------------------------------------------------------------------


def test_start_stream_is_atomic_and_repeatable(store, database: Engine) -> None:  # noqa: ANN001
    assert store.read_checkpoint(STREAM) is None
    assert initialization_absent(store.read_initialization(STREAM, 10, (ESCROW,)))

    assert store.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.CREATED
    stored = snapshot(database)
    assert store.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.ALREADY_RECORDED
    for other in (
        (block(10, timestamp=1), (DEPLOY_EVENT,), DEPLOY_CHANGES),
        (DEPLOY, (event(10, data=b"\x02"),), DEPLOY_CHANGES),
        (DEPLOY, (DEPLOY_EVENT,), (funded(DEPLOY_EVENT, amount=6),)),
    ):
        assert store.start_stream(STREAM, *other) is StartResult.CONFLICT
    assert snapshot(database) == stored

    checkpoint = store.read_checkpoint(STREAM)
    assert (checkpoint.block_number, checkpoint.block_hash, checkpoint.generation) == (10, w(10), 0)
    readback = store.read_initialization(STREAM, 10, (ESCROW,))
    assert readback.proof == expected_initialization_proof(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)


def test_a_deployment_block_with_several_transitions_and_no_events_at_all(store, database: Engine) -> None:  # noqa: ANN001
    events = (event(10, 0), event(10, 1, tx_hash=w(7)))
    changes = (funded(events[0]), change(events[1], Bound()))
    assert store.start_stream(STREAM, DEPLOY, events, changes) is StartResult.CREATED
    assert escrow_row(database) == (2, 2)
    assert initialization_applied(
        store.read_initialization(STREAM, 10, (ESCROW,)), STREAM, DEPLOY, events, changes
    )

    empty = DeploymentKey(31337, b"\x22" * 20, b"\xee" * 32)
    assert store.start_stream(empty, DEPLOY, (), ()) is StartResult.CREATED
    assert initialization_applied(store.read_initialization(empty, 10, ()), empty, DEPLOY, (), ())


def test_the_proof_does_not_move_with_later_transitions(started) -> None:  # noqa: ANN001
    bound = event(11)
    assert apply(started, 11, (bound,), (change(bound, Bound()),)) is ApplyResult.APPLIED
    readback = started.read_initialization(STREAM, 10, (ESCROW,))
    assert initialization_applied(readback, STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)
    assert started.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.ALREADY_RECORDED


def test_a_failed_initialization_leaves_nothing(started, database: Engine) -> None:  # noqa: ANN001
    other = DeploymentKey(31337, b"\x22" * 20, b"\xee" * 32)
    stored = snapshot(database)
    # The event key already belongs to the first stream, so the third statement of the unit of work fails.
    assert started.start_stream(other, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.CONFLICT
    assert snapshot(database) == stored


# --- apply (FIN-08, 10, 21) -----------------------------------------------------------


def test_fin08_replay_gap_and_wrong_parent_leave_everything_unmoved(started, database: Engine) -> None:  # noqa: ANN001
    bound = event(11)
    assert apply(started, 11, (bound,), (change(bound, Bound()),)) is ApplyResult.APPLIED
    stored = snapshot(database)

    assert apply(started, 11, (bound,), (change(bound, Bound()),)) is ApplyResult.STALE_CHECKPOINT
    altered = event(11, data=b"\x02")
    assert apply(started, 11, (altered,), (change(altered, Bound()),)) is ApplyResult.CONFLICT
    assert apply(started, 14) is ApplyResult.GAP
    assert (
        started.apply_finalized(STREAM, 0, 11, (block(12, parent_hash=w(99)),), (), ()) is ApplyResult.GAP
    )
    assert (
        started.apply_finalized(STREAM, 0, 11, (block(12), block(13, parent_hash=w(99))), (), ()) is ApplyResult.GAP
    )
    assert apply(started, 12, generation=1) is ApplyResult.STALE_CHECKPOINT
    assert snapshot(database) == stored


def test_empty_and_multi_block_batches_advance(started, database: Engine) -> None:  # noqa: ANN001
    assert started.apply_finalized(STREAM, 0, 10, (block(11), block(12)), (), ()) is ApplyResult.APPLIED
    assert started.read_checkpoint(STREAM).block_number == 12
    stored = started.read_batch(STREAM, 11, 12)
    assert batch_applied(stored, (block(11), block(12)), ())


@pytest.mark.parametrize("kind", (Paid(), Funded(PAYER, PAYEE, 5, 100)), ids=("paid-from-funded", "funded-twice"))
def test_fin10_a_forbidden_transition_is_a_conflict_and_writes_nothing(started, database: Engine, kind) -> None:  # noqa: ANN001
    stored = snapshot(database)
    of = event(11)
    assert apply(started, 11, (of,), (change(of, kind),)) is ApplyResult.CONFLICT
    assert snapshot(database) == stored


def test_fin10_transitions_without_an_escrow_and_after_a_terminal_state(started, database: Engine) -> None:  # noqa: ANN001
    of = event(11)
    assert apply(started, 11, (of,), (change(of, Bound(), b"\x99" * 32),)) is ApplyResult.CONFLICT
    assert apply(started, 11, (of,), (change(of, Refunded()),)) is ApplyResult.APPLIED
    assert escrow_row(database) == (4, 2)
    later = event(12)
    assert apply(started, 12, (later,), (change(later, Bound()),)) is ApplyResult.CONFLICT


@pytest.mark.parametrize(
    "steps",
    (
        ((0, Bound()), (0, Paid())),  # one event proving two transitions
        ((1, Bound()), (0, Paid())),  # the order of the changes is not the order of the logs
    ),
    ids=("repeated-event", "out-of-order"),
)
def test_changes_must_each_have_one_event_in_log_order(started, database: Engine, steps) -> None:  # noqa: ANN001
    events = (event(11, 0), event(11, 1, tx_hash=w(8)))
    changes = tuple(change(events[index], kind) for index, kind in steps)
    stored = snapshot(database)
    with pytest.raises(ValueError):
        apply(started, 11, events, changes)
    assert snapshot(database) == stored


def test_change_order_is_by_block_before_log_index(started, database: Engine) -> None:  # noqa: ANN001
    events = (event(11, 5), event(12, 0))
    changes = (change(events[1], Bound()), change(events[0], Paid()))
    stored = snapshot(database)
    with pytest.raises(ValueError):
        started.apply_finalized(STREAM, 0, 10, (block(11), block(12)), events, changes)
    assert snapshot(database) == stored

    changes = (change(events[0], Bound()), change(events[1], Paid()))
    assert started.apply_finalized(STREAM, 0, 10, (block(11), block(12)), events, changes) is ApplyResult.APPLIED
    assert escrow_row(database) == (3, 3)


def test_a_whole_life_in_one_batch(started, database: Engine) -> None:  # noqa: ANN001
    events = (event(11, 0), event(11, 1, tx_hash=w(8)))
    changes = (change(events[0], Bound()), change(events[1], Paid()))
    assert apply(started, 11, events, changes) is ApplyResult.APPLIED
    assert escrow_row(database) == (3, 3)


def test_fin21_readback_with_the_checkpoint_ahead_detects_other_content(started) -> None:  # noqa: ANN001
    of = event(11)
    assert apply(started, 11, (of,)) is ApplyResult.APPLIED
    assert apply(started, 12) is ApplyResult.APPLIED
    stored = started.read_batch(STREAM, 11, 11)
    assert batch_applied(stored, (block(11),), (of,))
    assert not batch_applied(stored, (block(11),), (event(11, data=b"\x02"),))
    with pytest.raises(ValueError):  # an event naming another block never reaches the database
        apply(started, 13, (event(13, block_hash=w(1)),))


# --- quarantine (FIN-25) --------------------------------------------------------------


def test_fin25_quarantine_is_final_and_fences_writers(started, database: Engine) -> None:  # noqa: ANN001
    assert started.quarantine(STREAM, 1, "FINALIZED_REORG") is QuarantineResult.STALE_CHECKPOINT
    assert started.quarantine(STREAM, 0, "FINALIZED_REORG") is QuarantineResult.QUARANTINED
    stored = snapshot(database)
    checkpoint = started.read_checkpoint(STREAM)
    assert (checkpoint.generation, checkpoint.quarantine_reason) == (1, "FINALIZED_REORG")

    assert apply(started, 11) is ApplyResult.QUARANTINED
    assert apply(started, 11, generation=1) is ApplyResult.QUARANTINED
    assert started.quarantine(STREAM, 0, "GAP") is QuarantineResult.STALE_CHECKPOINT
    assert started.quarantine(STREAM, 1, "GAP") is QuarantineResult.QUARANTINED  # the first reason stays
    assert snapshot(database) == stored


def test_quarantine_before_initialization_has_nothing_to_record(store) -> None:  # noqa: ANN001
    assert store.quarantine(STREAM, 0, "FINALIZED_REORG") is QuarantineResult.STALE_CHECKPOINT
    with pytest.raises(ValueError):
        store.quarantine(STREAM, 0, "not a reason")


# --- concurrency (FIN-09) and unknown COMMIT ------------------------------------------


def _waiting(database: Engine) -> int:
    with database.connect() as c:
        return c.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")).scalar_one()


def _race(database: Engine, calls: list) -> list:
    """Start every call while the stream lock is held, so that all of them are waiting when it is released."""
    key = f"chain_index:{STREAM.chain_id}:{STREAM.contract.hex()}:{STREAM.deployment_id.hex()}"
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        with database.begin() as blocker:
            blocker.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key})
            attempts = [pool.submit(call) for call in calls]
            deadline = time.monotonic() + 15
            while _waiting(database) < len(calls) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert _waiting(database) == len(calls)
        return [attempt.result(timeout=30) for attempt in attempts]


def test_two_initializers_create_one_stream(make_store, database: Engine) -> None:  # noqa: ANN001
    calls = [
        lambda s=make_store(): s.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) for _ in range(2)
    ]
    assert sorted(_race(database, calls)) == [StartResult.ALREADY_RECORDED, StartResult.CREATED]


def test_fin09_two_indexers_one_applies(started, make_store, database: Engine) -> None:  # noqa: ANN001
    of = event(11)
    calls = [lambda s=make_store(): apply(s, 11, (of,), (change(of, Bound()),)) for _ in range(2)]
    assert sorted(_race(database, calls)) == [ApplyResult.APPLIED, ApplyResult.STALE_CHECKPOINT]
    assert escrow_row(database) == (2, 2)


class _LostAfterCommit(PostgresUnitOfWork):
    """Commits for real and then reports that the answer was lost."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        result = super().write(work, report=report)
        return CommitUnknown(None, result.value)


def test_an_unknown_commit_is_raised_and_the_readback_settles_it(make_store) -> None:  # noqa: ANN001
    lost, reader = make_store(_LostAfterCommit), make_store()
    with pytest.raises(CommitOutcomeUnknown):
        lost.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)
    readback = reader.read_initialization(STREAM, 10, (ESCROW,))
    assert initialization_applied(readback, STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)

    with pytest.raises(CommitOutcomeUnknown):
        apply(lost, 11)
    assert batch_applied(reader.read_batch(STREAM, 11, 11), (block(11),), ())
    with pytest.raises(CommitOutcomeUnknown):
        lost.quarantine(STREAM, 0, "GAP")
    assert reader.read_checkpoint(STREAM).quarantine_reason == "GAP"


class _LostWithRollback(PostgresUnitOfWork):
    """Runs every statement, rolls back and reports that the answer was lost.

    The rollback is real; the unknown answer is simulated, not a network fault.
    """

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        def then_abandon(tx):  # noqa: ANN001, ANN202
            value = work(tx)
            return value if isinstance(value, Abandon) else Abandon(value)

        return CommitUnknown(None, super().write(then_abandon, report=report).value)


def test_a_rolled_back_initialization_reads_back_absent_and_is_written_once(make_store, database: Engine) -> None:  # noqa: ANN001
    lost, store = make_store(_LostWithRollback), make_store()
    with pytest.raises(CommitOutcomeUnknown):
        lost.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)
    assert initialization_absent(store.read_initialization(STREAM, 10, (ESCROW,)))
    assert snapshot(database) == ((), (), (), (), ())

    assert store.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.CREATED
    assert [len(rows) for rows in snapshot(database)] == [1, 1, 1, 1, 1]


def test_a_rolled_back_batch_reads_back_absent_and_is_written_once(started, make_store, database: Engine) -> None:  # noqa: ANN001
    of = event(11)
    changes = (change(of, Bound()),)
    stored = snapshot(database)
    with pytest.raises(CommitOutcomeUnknown):
        apply(make_store(_LostWithRollback), 11, (of,), changes)
    readback = started.read_batch(STREAM, 11, 11)
    assert (readback.checkpoint.block_number, readback.blocks, readback.events) == (10, (), ())
    assert not batch_applied(readback, (block(11),), (of,))
    assert snapshot(database) == stored

    assert apply(started, 11, (of,), changes) is ApplyResult.APPLIED
    assert escrow_row(database) == (2, 2)
    assert apply(started, 11, (of,), changes) is ApplyResult.STALE_CHECKPOINT
    assert [len(rows) for rows in snapshot(database)][1:3] == [2, 2]


def test_a_lost_initialization_is_proven_after_the_escrow_was_bound_and_paid(make_store, database: Engine) -> None:  # noqa: ANN001
    store = make_store()
    with pytest.raises(CommitOutcomeUnknown):
        make_store(_LostAfterCommit).start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)
    bound, paid = event(11), event(12)
    assert apply(store, 11, (bound,), (change(bound, Bound()),)) is ApplyResult.APPLIED
    assert apply(store, 12, (paid,), (change(paid, Paid()),)) is ApplyResult.APPLIED
    assert escrow_row(database) == (3, 3)

    stored = snapshot(database)
    readback = store.read_initialization(STREAM, 10, (ESCROW,))
    assert readback.checkpoint.block_number == 12
    assert initialization_applied(readback, STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES)
    assert store.start_stream(STREAM, DEPLOY, (DEPLOY_EVENT,), DEPLOY_CHANGES) is StartResult.ALREADY_RECORDED
    assert snapshot(database) == stored


# --- the A-IDX consumer over the real store -------------------------------------------


def test_the_bounded_indexer_runs_on_the_postgres_store(store, database: Engine) -> None:  # noqa: ANN001
    fund = log(T_FUND, 2, [w(1), w(2), w(3)], w(500) + w(2000))
    paid = log(T_PAID, 4, [w(1), w(2), w(7)], w(500) + w(8))
    bound_topic = bytes.fromhex("198cd5aaf5d839c90a9da3754b800116e6a2737eaa6a3fa3b845cf024e9d9091")
    bound = log(bound_topic, 3, [w(1), w(7)], w(9))
    rpc = Rpc([fund, bound, paid], head=6)
    settings = config(deploy_block=2, max_block_span=2)
    indexer = BoundedEscrowIndexer(rpc, store, settings)

    result = asyncio.run(indexer.run_once())

    assert result.checkpoint == 5
    assert escrow_row(database, w(1)) == (3, 3)
    assert asyncio.run(BoundedEscrowIndexer(rpc, store, settings).run_once()).checkpoint == 5


class _ManagedIndexerRpcHandler(BaseHTTPRequestHandler):
    head_number = 3
    logs: list[dict[str, object]] = []
    request_methods: list[str] = []

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        size = int(self.headers["content-length"])
        request = json.loads(self.rfile.read(size))
        method = request["method"]
        type(self).request_methods.append(method)
        if method == "eth_chainId":
            result: object = hex(31337)
        elif method == "eth_getBlockByNumber":
            requested = request["params"][0]
            number = type(self).head_number if requested == "latest" else int(requested, 16)
            result = {
                "number": hex(number),
                "hash": hx(w(number)),
                "parentHash": hx(w(max(0, number - 1))),
                "timestamp": hex(1000 + number),
            }
        elif method == "eth_getLogs":
            query = request["params"][0]
            first, last = int(query["fromBlock"], 16), int(query["toBlock"], 16)
            result = [
                item
                for item in type(self).logs
                if first <= int(item["blockNumber"], 16) <= last
            ]
        else:
            self.send_error(400)
            return
        body = json.dumps(
            {"jsonrpc": "2.0", "id": request["id"], "result": result}
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return


@pytest.mark.skipif(
    not callable(getattr(BoundedEscrowIndexer, "_store_call", None)),
    reason="Manager-owned indexer runner requires the awaitable store consumer from #268",
)
def test_manager_owned_runner_initializes_applies_and_replays_real_postgres(
    make_store, database: Engine
) -> None:  # noqa: ANN001
    """Exercise the real B04B store behind per-operation Manager admission on PostgreSQL."""
    from gpu_marketplace.chain_index.indexer import IndexerConfig, event_topics_from_cabi

    base_store = make_store()
    unit = base_store._unit
    assert type(unit) is PostgresUnitOfWork
    assert unit._identity is INDEXER_IDENTITY
    stream = DeploymentKey(31337, b"\x22" * 20, secrets.token_bytes(32))
    event_topics = event_topics_from_cabi()
    funded_topic = next(topic for topic, kind in event_topics.items() if kind == "Funded")
    escrow_id = secrets.token_bytes(32)
    payer, payee = w(2), w(3)
    event_log = {
        "address": hx(stream.contract),
        "blockNumber": hex(1),
        "blockHash": hx(w(1)),
        "transactionHash": hx(secrets.token_bytes(32)),
        "logIndex": hex(0),
        "topics": [hx(funded_topic), hx(escrow_id), hx(payer), hx(payee)],
        "data": hx(w(500) + w(2000)),
    }
    _ManagedIndexerRpcHandler.head_number = 3
    _ManagedIndexerRpcHandler.logs = [event_log]
    rpc_server = ThreadingHTTPServer(("127.0.0.1", 0), _ManagedIndexerRpcHandler)
    rpc_thread = Thread(target=rpc_server.serve_forever, daemon=True)
    rpc_thread.start()

    vector = ManagerResourceVector(1, 1, 1)
    reservations = {lane: vector for lane in ALL_MANAGER_RESOURCE_LANES}
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in ALL_MANAGER_RESOURCE_LANES
    }
    completions = []
    settings = IndexerConfig(
        stream=stream,
        deploy_block=1,
        finality_depth=1,
        max_block_span=2,
        max_logs_per_range=20,
        max_batches_per_cycle=2,
        event_topics=event_topics,
        block_by_number_method=RpcMethod.BLOCK_BY_NUMBER,
    )

    async def run_manager_cycles() -> None:
        admission = ManagerResourceAdmission(
            ManagerResourceBudget(
                capacity=ManagerResourceVector(
                    len(reservations), len(reservations), len(reservations)
                ),
                reservations=reservations,
            ),
            lane_executors=executors,
        )
        resources = ManagerOwnedResources(
            admission,
            completions.append,
            1,
            1,
            phase2_readiness_operation=lambda _report_sink: None,
        )

        async def wait_before_retry(_stop_event: asyncio.Event) -> bool:
            return False

        async def wait_after_cycle(_stop_event: asyncio.Event) -> bool:
            return True

        async def run_one_manager_cycle() -> None:
            runner = resources.create_postgres_escrow_indexer_runner(
                unit_of_work=unit,
                rpc_endpoint=f"http://127.0.0.1:{rpc_server.server_port}/",
                rpc_policy=RpcPolicy(
                    connect_timeout_seconds=1,
                    read_timeout_seconds=1,
                    write_timeout_seconds=1,
                    pool_timeout_seconds=1,
                    operation_timeout_seconds=3,
                    max_attempts=1,
                    max_in_flight=1,
                    max_response_bytes=16384,
                    max_request_bytes=8192,
                    retry_delay_seconds=0,
                ),
                indexer_config=settings,
                resource_vector=vector,
                max_attempts_per_cycle=1,
                wait_before_retry=wait_before_retry,
                wait_after_cycle=wait_after_cycle,
            )
            context = SimpleNamespace(
                group=Phase3ManagerGroup.INDEXER,
                stop_event=asyncio.Event(),
                claims_allowed=True,
                heartbeat=lambda: None,
                report_transient=lambda error: pytest.fail(str(error)),
                report_recovered=lambda: None,
            )
            await runner(context)
            idle = await admission.wait_for_workers_idle()
            assert idle.worker_idle
            assert await admission.wait_for_db_ownership_resolution()
            assert await admission.wait_for_outcome_delivery()
            assert await admission.wait_for_registry_settlement()
            assert admission.snapshot().used.database_connections == 0
            assert all(item.outcome.succeeded for item in completions)
            assert all(item.operation.lane is Phase3ResourceLane.INDEXER for item in completions)

        try:
            before = snapshot(database)
            await run_one_manager_cycle()
            first_cycle = snapshot(database)
            assert first_cycle != before
            with database.connect() as connection:
                checkpoint = connection.execute(
                    text(
                        "SELECT block_number, quarantine_reason FROM indexer_checkpoints "
                        "WHERE chain_id = :chain_id AND contract = :contract "
                        "AND deployment_id = :deployment_id"
                    ),
                    {
                        "chain_id": stream.chain_id,
                        "contract": stream.contract,
                        "deployment_id": stream.deployment_id,
                    },
                ).one()
                assert checkpoint.block_number == 2
                assert checkpoint.quarantine_reason is None
                assert connection.execute(
                    text(
                        "SELECT count(*) FROM chain_blocks WHERE chain_id = :chain_id "
                        "AND contract = :contract AND deployment_id = :deployment_id"
                    ),
                    {
                        "chain_id": stream.chain_id,
                        "contract": stream.contract,
                        "deployment_id": stream.deployment_id,
                    },
                ).scalar_one() == 2
                assert connection.execute(
                    text("SELECT state, version FROM chain_escrows WHERE escrow_id = :escrow_id"),
                    {"escrow_id": escrow_id},
                ).one() == (1, 1)
            first_operation_count = len(completions)
            assert first_operation_count == 5

            await run_one_manager_cycle()
            assert len(completions) == first_operation_count + 1
            assert snapshot(database) == first_cycle
        finally:
            admission.close_admission()
            try:
                await admission.drain()
            finally:
                for executor in executors.values():
                    await executor.shutdown()

    try:
        asyncio.run(run_manager_cycles())
    finally:
        rpc_server.shutdown()
        rpc_server.server_close()
        rpc_thread.join(timeout=2)


@pytest.mark.skipif(
    not callable(getattr(BoundedEscrowIndexer, "_store_call", None)),
    reason="Manager-owned indexer runner requires the awaitable consumer from #268",
)
def test_cancelled_supervised_indexer_waits_for_native_db_owner_before_engine_disposal(
    make_store, database: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    """A bounded Supervisor timeout cannot dispose Engines before a native UoW settles."""
    from gpu_marketplace.manager import __main__ as manager_main
    from gpu_marketplace.manager.composition import AdmissionManagerComposition
    from gpu_marketplace.manager.resource_admission import (
        ManagerResourceAdmission,
        ManagerResourceBudget,
        ManagerResourceVector,
    )
    from gpu_marketplace.manager.supervisor import (
        DrainOutcome,
        ManagerGroup,
        PHASE2_REQUIRED_MANAGER_GROUPS,
        PHASE3_MANAGER_GROUPS,
        Phase3ManagerGroup,
    )

    from gpu_marketplace.chain_index.indexer import IndexerConfig, event_topics_from_cabi

    store = make_store()
    unit = store._unit
    assert type(unit) is PostgresUnitOfWork
    assert unit._identity is INDEXER_IDENTITY
    indexer_engine = unit._sessions.kw["bind"]
    assert isinstance(indexer_engine, Engine)

    stream = DeploymentKey(31337, b"\x22" * 20, secrets.token_bytes(32))
    vector = ManagerResourceVector(1, 1, 1)
    reservations = {lane: vector for lane in ALL_MANAGER_RESOURCE_LANES}
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in ALL_MANAGER_RESOURCE_LANES
    }
    admission = ManagerResourceAdmission(
        ManagerResourceBudget(
            capacity=ManagerResourceVector(
                len(reservations), len(reservations), len(reservations)
            ),
            reservations=reservations,
        ),
        lane_executors=executors,
    )
    completions = []
    lock_id = secrets.randbits(62) + 1
    blocker = database.connect()
    blocker_transaction = blocker.begin()
    blocker.execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id}
    )
    _ManagedIndexerRpcHandler.head_number = 3
    _ManagedIndexerRpcHandler.logs = []
    _ManagedIndexerRpcHandler.request_methods = []
    rpc_server = ThreadingHTTPServer(("127.0.0.1", 0), _ManagedIndexerRpcHandler)
    rpc_thread = Thread(target=rpc_server.serve_forever, daemon=True)
    rpc_thread.start()

    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        db_operation_entered = asyncio.Event()
        drain_deadline_entered = asyncio.Event()
        release_drain_deadline = asyncio.Event()
        supervisors = []
        disposal_calls = []
        track_lifecycle_disposals = [True]
        original_read = unit.read

        def block_real_read(work, *, report=None):
            def blocked_work(session):
                loop.call_soon_threadsafe(db_operation_entered.set)
                session.execute(
                    text(
                        "SELECT pg_advisory_xact_lock(:lock_id) "
                        "/* manager-aidx-lifecycle-regression */"
                    ),
                    {"lock_id": lock_id},
                )
                return work(session)

            return original_read(blocked_work, report=report)

        unit.read = block_real_read

        async def wait_stop(stop_event: asyncio.Event) -> bool:
            await stop_event.wait()
            return True

        async def drain_deadline(_budget: float) -> None:
            drain_deadline_entered.set()
            await release_drain_deadline.wait()

        async def owner_drain() -> None:
            return None

        async def idle_runner(context) -> None:
            await context.stop_event.wait()

        indexer_config = IndexerConfig(
            stream=stream,
            deploy_block=100,
            finality_depth=1,
            max_block_span=2,
            max_logs_per_range=2,
            max_batches_per_cycle=1,
            event_topics=event_topics_from_cabi(),
            block_by_number_method=RpcMethod.BLOCK_BY_NUMBER,
        )

        def indexer_factory(resources):
            return resources.create_postgres_escrow_indexer_runner(
                unit_of_work=unit,
                rpc_endpoint=f"http://127.0.0.1:{rpc_server.server_port}/",
                rpc_policy=RpcPolicy(
                    connect_timeout_seconds=1,
                    read_timeout_seconds=1,
                    write_timeout_seconds=1,
                    pool_timeout_seconds=1,
                    operation_timeout_seconds=30,
                    max_attempts=1,
                    max_in_flight=1,
                    max_response_bytes=4096,
                    max_request_bytes=4096,
                    retry_delay_seconds=0,
                ),
                indexer_config=indexer_config,
                resource_vector=vector,
                max_attempts_per_cycle=1,
                wait_before_retry=wait_stop,
                wait_after_cycle=wait_stop,
            )

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: (lambda _resources: idle_runner) for group in ManagerGroup},
            phase3_runner_factories={
                Phase3ManagerGroup.RELAYER: lambda _resources: idle_runner,
                Phase3ManagerGroup.INDEXER: indexer_factory,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: lambda _resources: idle_runner,
            },
            phase3_drain_budget_seconds=5,
            phase3_drain_deadline_waiter=drain_deadline,
            phase2_readiness_operation=lambda _report_sink: None,
            outcome_owner_drain=owner_drain,
            on_outcome=completions.append,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        composition.indexer_engine = indexer_engine

        database_dispose = database.dispose
        indexer_dispose = indexer_engine.dispose

        def record_database_disposal(*args, **kwargs):
            if not track_lifecycle_disposals[0]:
                return database_dispose(*args, **kwargs)
            assert composition.resource_lifecycle.engine_disposal_is_safe()
            disposal_calls.append("manager")
            return database_dispose(*args, **kwargs)

        def record_indexer_disposal(*args, **kwargs):
            if not track_lifecycle_disposals[0]:
                return indexer_dispose(*args, **kwargs)
            assert composition.resource_lifecycle.engine_disposal_is_safe()
            disposal_calls.append("indexer")
            return indexer_dispose(*args, **kwargs)

        monkeypatch.setattr(database, "dispose", record_database_disposal)
        monkeypatch.setattr(indexer_engine, "dispose", record_indexer_disposal)
        monkeypatch.setattr(
            manager_main,
            "Settings",
            lambda: SimpleNamespace(log_level="INFO", database_url="unused"),
        )
        monkeypatch.setattr(manager_main, "configure_logging", lambda _level: None)

        async def run_manager(**kwargs) -> None:
            supervisor = composition.build_supervisor(stop_event=kwargs["stop_event"])
            supervisors.append(supervisor)
            await composition.resource_lifecycle.run(supervisor)

        monkeypatch.setattr(manager_main, "run_manager", run_manager)
        manager_task = asyncio.create_task(
            manager_main.run(composition=composition, engine=database)
        )
        try:
            await asyncio.wait_for(db_operation_entered.wait(), timeout=10)

            async def wait_for_native_lock_wait() -> None:
                for _ in range(1000):
                    with database.connect() as connection:
                        waiting = connection.execute(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                                "WHERE usename = :role AND state = 'active' "
                                "AND wait_event_type = 'Lock' "
                                "AND query LIKE '%manager-aidx-lifecycle-regression%')"
                            ),
                            {"role": INDEXER_IDENTITY.login},
                        ).scalar_one()
                    if waiting:
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("native A-IDX UoW did not wait on the held PostgreSQL lock")

            await wait_for_native_lock_wait()
            assert len(supervisors) == 1
            supervisor = supervisors[0]
            assert admission.snapshot().worker_idle is False
            assert admission.snapshot().db_ownership_complete is False

            manager_task.cancel()
            await asyncio.wait_for(drain_deadline_entered.wait(), timeout=10)
            assert disposal_calls == []
            assert composition.resource_lifecycle.engine_disposal_is_safe() is False

            release_drain_deadline.set()
            assert await asyncio.wait_for(supervisor.wait_for_drain_timeout(), timeout=10) is DrainOutcome.INCOMPLETE
            assert supervisor.active_task_count > 0
            assert admission.snapshot().worker_idle is False
            assert admission.snapshot().db_ownership_complete is False
            assert disposal_calls == []
            assert composition.resource_lifecycle.engine_disposal_is_safe() is False

            blocker_transaction.rollback()
            blocker.close()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(manager_task), timeout=20)

            status = composition.resource_lifecycle.shutdown_status()
            assert all(status.values())
            assert composition.resource_lifecycle.engine_disposal_is_safe()
            assert admission.snapshot().worker_idle
            assert admission.snapshot().db_ownership_complete
            assert admission.snapshot().outcome_delivery_complete
            assert admission.snapshot().registry_complete
            assert completions and all(item.outcome.succeeded for item in completions)
            assert completions[0].operation.lane is Phase3ResourceLane.INDEXER
            assert _ManagedIndexerRpcHandler.request_methods == [
                "eth_chainId",
                "eth_getBlockByNumber",
            ]
            assert set(disposal_calls) == {"manager", "indexer"}
        finally:
            release_drain_deadline.set()
            try:
                if blocker.in_transaction():
                    blocker_transaction.rollback()
                blocker.close()
                if not manager_task.done():
                    manager_task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(asyncio.shield(manager_task), timeout=20)
            finally:
                track_lifecycle_disposals[0] = False

    try:
        asyncio.run(scenario())
    finally:
        if blocker.in_transaction():
            blocker_transaction.rollback()
        blocker.close()
        rpc_server.shutdown()
        rpc_server.server_close()
        rpc_thread.join(timeout=2)
