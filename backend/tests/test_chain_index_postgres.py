"""``repositories/chain_index.py`` as ``gpm_indexer_app`` on real PostgreSQL (FIN-08, 09, 10, 21, 25).

The login is created for the test and dropped afterwards; no migration creates it. Only the disposable cluster that
passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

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
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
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
