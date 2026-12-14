"""``0020_chain_index_schema`` (B04B) on real PostgreSQL: tables, guards and the grant matrix.

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. Constraint and
trigger names are asserted because the adapter will map database errors by them.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import violated

REVISION = "0020_chain_index_schema"
PARENT = "0019_storage_schema"
TABLES = (
    "indexer_checkpoints",
    "chain_blocks",
    "chain_events",
    "chain_escrows",
    "indexer_initialization_changes",
)
INDEXER = "gpm_indexer_rw"

CHAIN = 11155111
CONTRACT = b"\x11" * 20
DEPLOYMENT = b"\x22" * 32
KEY = {"chain": CHAIN, "contract": CONTRACT, "deployment": DEPLOYMENT}
ESCROW = b"\x33" * 32


def h(number: int) -> bytes:
    return number.to_bytes(32, "big")


@pytest.fixture
def migrated(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def indexer(migrated: Engine) -> Iterator[Connection]:
    """A transaction as the Indexer group; rolled back afterwards, so deferred checks are not reached."""
    with migrated.connect() as connection:
        transaction = connection.begin()
        connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
        yield connection
        transaction.rollback()


def add_block(connection: Connection, number: int, *, block_hash: bytes | None = None, parent: bytes | None = None) -> None:
    connection.execute(
        text(
            "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
            " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, :number)"
        ),
        KEY | {"number": number, "hash": block_hash or h(number), "parent": parent or h(number - 1)},
    )


def add_event(connection: Connection, number: int, log_index: int = 0, **overrides: object) -> dict[str, object]:
    values = KEY | {
        "tx": h(1000 + number),
        "log": log_index,
        "number": number,
        "hash": h(number),
        "topics": [h(1)],
        "data": b"",
        "action": None,
        "digest": None,
    } | overrides
    connection.execute(
        text(
            "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number, block_hash,"
            " topics, data, action_id, action_digest) VALUES (:chain, :tx, :log, :contract, :deployment, :number,"
            " :hash, :topics, :data, :action, :digest)"
        ),
        values,
    )
    return values


CHECKPOINT = (
    "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number, block_number, block_hash)"
    " VALUES (:chain, :contract, :deployment, :deploy, :number, :hash)"
)


def start(connection: Connection, number: int = 10) -> None:
    add_block(connection, number)
    connection.execute(text(CHECKPOINT), KEY | {"deploy": number, "number": number, "hash": h(number)})


def advance(connection: Connection, number: int) -> None:
    connection.execute(
        text("UPDATE indexer_checkpoints SET block_number = :number, block_hash = :hash"), {"number": number, "hash": h(number)}
    )


ESCROW_INSERT = (
    "INSERT INTO chain_escrows (chain_id, contract, deployment_id, escrow_id, payer, payee, amount, expires_at, state,"
    " funding_tx_hash, funding_log_index) VALUES (:chain, :contract, :deployment, :escrow, :payer, :payee,"
    " CAST(:amount AS numeric), 100, :state, :tx, :log)"
)


def escrow_values(event: dict[str, object], **overrides: object) -> dict[str, object]:
    return KEY | {
        "escrow": ESCROW,
        "payer": b"\x44" * 20,
        "payee": b"\x55" * 20,
        "amount": "5",
        "state": 1,
        "tx": event["tx"],
        "log": event["log"],
    } | overrides


def funded(connection: Connection) -> None:
    """A started stream at block 10 with one funded escrow proven by block 11."""
    start(connection)
    add_block(connection, 11)
    event = add_event(connection, 11)
    connection.execute(text(ESCROW_INSERT), escrow_values(event))
    advance(connection, 11)


def next_event(connection: Connection, number: int) -> dict[str, object]:
    add_block(connection, number)
    return add_event(connection, number)


def move(state: int, event: dict[str, object], column: str, *, bump: int = 1, extra: str = "") -> tuple[str, dict[str, object]]:
    return (
        f"UPDATE chain_escrows SET state = {state}, {column}_tx_hash = :tx, {column}_log_index = :log,"
        f" version = version + {bump}{extra}",
        {"tx": event["tx"], "log": event["log"]},
    )


# --- migration ------------------------------------------------------------------------


def test_upgrade_then_downgrade_refuses_data_and_removes_everything(
    owner: Engine, logins: Logins, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)
    with owner.begin() as connection:
        start(connection)

    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)

    with owner.begin() as connection:
        connection.execute(text("DELETE FROM indexer_checkpoints"))
        connection.execute(text("DELETE FROM chain_blocks"))
    command.downgrade(alembic_config, PARENT)
    with owner.begin() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
        usage = connection.execute(text("SELECT nspacl::text FROM pg_namespace WHERE nspname = 'public'")).scalar_one()
    assert not set(TABLES) & present
    assert INDEXER not in usage


def test_the_grant_matrix_is_exact(migrated: Engine) -> None:
    held = (
        "SELECT c.relname, p.privilege, string_agg(a.attname, ' ' ORDER BY a.attname) FROM pg_class c"
        " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
        " CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE']) AS p(privilege)"
        " WHERE c.relname = ANY(:tables) AND has_column_privilege(:role, c.oid, a.attnum, p.privilege)"
        " GROUP BY 1, 2"
    )
    with migrated.connect() as connection:

        def matrix(role: str) -> dict[tuple[str, str], str]:
            rows = connection.execute(text(held), {"role": role, "tables": list(TABLES)})
            return {(table, privilege): columns for table, privilege, columns in rows}

        indexer_matrix = matrix(INDEXER)
        assert {key for key in indexer_matrix if key[1] == "SELECT"} == {(table, "SELECT") for table in TABLES}
        assert {key for key in indexer_matrix if key[1] == "INSERT"} == {(table, "INSERT") for table in TABLES}
        assert {key: value for key, value in indexer_matrix.items() if key[1] == "UPDATE"} == {
            ("indexer_checkpoints", "UPDATE"): "block_hash block_number generation quarantine_reason",
            ("chain_escrows", "UPDATE"): (
                "binding_log_index binding_tx_hash state terminal_log_index terminal_tx_hash version"
            ),
        }
        for role in ("gpm_api_rw", "gpm_manager_rw"):
            assert set(matrix(role)) == {("indexer_checkpoints", "SELECT"), ("chain_escrows", "SELECT")}, role
        for role in (INDEXER, "gpm_api_rw", "gpm_manager_rw"):
            for table in TABLES:
                for privilege in ("DELETE", "TRUNCATE"):
                    assert not connection.execute(
                        text("SELECT has_table_privilege(:role, :table, :privilege)"),
                        {"role": role, "table": table, "privilege": privilege},
                    ).scalar_one(), (role, table, privilege)
        for table in TABLES:
            assert matrix("gpm_provision_rw") == {} and matrix("gpm_purge_rw") == {}, table


# --- blocks, events and the checkpoint ------------------------------------------------


def test_a_block_must_follow_its_stored_parent_and_old_history_is_frozen(indexer: Connection) -> None:
    start(indexer)

    for number, parent in ((11, h(99)), (12, h(11))):
        savepoint = indexer.begin_nested()
        with pytest.raises(DBAPIError) as caught:
            add_block(indexer, number, parent=parent)
        assert caught.value.orig.diag.constraint_name == "trg_chain_blocks_guard_insert"
        savepoint.rollback()

    savepoint = indexer.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        add_event(indexer, 10)  # the checkpoint already covers block 10
    assert caught.value.orig.diag.constraint_name == "trg_chain_events_guard_insert"
    savepoint.rollback()

    add_block(indexer, 11)
    add_event(indexer, 11)
    advance(indexer, 11)


def test_a_block_cannot_commit_without_the_checkpoint(migrated: Engine) -> None:
    with pytest.raises(DBAPIError) as caught:
        with migrated.begin() as connection:
            add_block(connection, 10)
    assert caught.value.orig.diag.constraint_name == "trg_chain_blocks_require_checkpoint"

    with migrated.begin() as connection:
        start(connection)
    with pytest.raises(DBAPIError) as caught:
        with migrated.begin() as connection:
            add_block(connection, 11)
    assert caught.value.orig.diag.constraint_name == "trg_chain_blocks_require_checkpoint"


def test_an_event_names_a_stored_block_of_its_own_stream(indexer: Connection) -> None:
    add_block(indexer, 10)
    for overrides in ({"hash": h(99)}, {"deployment": b"\x99" * 32}):
        savepoint = indexer.begin_nested()
        with pytest.raises(DBAPIError) as caught:
            add_event(indexer, 10, **overrides)
        assert caught.value.orig.diag.constraint_name == "fk_chain_events_block"
        savepoint.rollback()


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"topics": []}, "ck_chain_events_topics"),
        ({"topics": [h(1)] * 5}, "ck_chain_events_topics"),
        ({"topics": [h(1), b"\x01" * 31]}, "ck_chain_events_topics"),
        ({"action": h(7)}, "ck_chain_events_action"),
        ({"action": b"\x00" * 32, "digest": h(7)}, "ck_chain_events_action"),
        ({"log": -1}, "ck_chain_events_values"),
    ),
)
def test_event_checks(indexer: Connection, overrides: dict[str, object], constraint: str) -> None:
    add_block(indexer, 10)
    savepoint = indexer.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        add_event(indexer, 10, **overrides)
    assert caught.value.orig.diag.constraint_name == constraint
    savepoint.rollback()


def test_the_checkpoint_only_moves_forward_and_quarantine_is_final(indexer: Connection) -> None:
    start(indexer)
    add_block(indexer, 11)
    advance(indexer, 11)
    guard = "trg_indexer_checkpoints_guard"

    for statement in (
        "UPDATE indexer_checkpoints SET block_number = 10",
        f"UPDATE indexer_checkpoints SET block_hash = decode('{h(10).hex()}', 'hex')",
        "UPDATE indexer_checkpoints SET generation = generation + 1",
        "UPDATE indexer_checkpoints SET quarantine_reason = 'GAP'",  # the generation must rise with it
    ):
        assert violated(indexer, statement) == guard, statement

    indexer.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'GAP', generation = generation + 1"))

    for statement in (
        "UPDATE indexer_checkpoints SET quarantine_reason = NULL",
        "UPDATE indexer_checkpoints SET generation = generation + 1",
    ):
        assert violated(indexer, statement) == guard, statement
    savepoint = indexer.begin_nested()
    with pytest.raises(DBAPIError) as caught:
        add_block(indexer, 12)
    assert caught.value.orig.diag.constraint_name == "trg_chain_blocks_guard_insert"
    savepoint.rollback()


def test_a_stream_starts_at_generation_zero_on_its_deployment_block(indexer: Connection) -> None:
    add_block(indexer, 10)
    insert = CHECKPOINT.replace("block_hash)", "block_hash, generation)").replace(":hash)", ":hash, 1)")
    values = KEY | {"deploy": 10, "number": 10, "hash": h(10)}
    assert violated(indexer, insert, **values) == "trg_indexer_checkpoints_guard"
    assert violated(indexer, CHECKPOINT, **values | {"deploy": 9}) == "trg_indexer_checkpoints_guard"


# --- escrows --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"amount": "0"}, "ck_chain_escrows_terms"),
        ({"amount": "1.5"}, "ck_chain_escrows_terms"),
        ({"amount": "NaN"}, "ck_chain_escrows_terms"),
        ({"amount": str(2**256)}, "ck_chain_escrows_terms"),
        ({"payer": b"\x44" * 19}, "ck_chain_escrows_terms"),
        ({"payee": b"\x00" * 20}, "ck_chain_escrows_terms"),
        ({"state": 2}, "trg_chain_escrows_guard"),
    ),
)
def test_escrow_terms_and_initial_state(indexer: Connection, overrides: dict[str, object], constraint: str) -> None:
    add_block(indexer, 10)
    event = add_event(indexer, 10)
    assert violated(indexer, ESCROW_INSERT, **escrow_values(event, **overrides)) == constraint


def test_the_largest_amount_is_stored_exactly(indexer: Connection) -> None:
    add_block(indexer, 10)
    event = add_event(indexer, 10)
    indexer.execute(text(ESCROW_INSERT), escrow_values(event, amount=str(2**256 - 1)))
    assert int(indexer.execute(text("SELECT amount FROM chain_escrows")).scalar_one()) == 2**256 - 1


def test_escrow_follows_funded_bound_paid_and_nothing_else(indexer: Connection) -> None:
    funded(indexer)
    guard = "trg_chain_escrows_guard"
    event = next_event(indexer, 12)

    statement, values = move(3, event, "terminal")  # FUNDED cannot be paid
    assert violated(indexer, statement, **values) in (guard, "ck_chain_escrows_state_events")
    statement, values = move(2, event, "binding", bump=2)  # versions rise by one
    assert violated(indexer, statement, **values) == guard
    statement, values = move(2, event, "binding", extra=", amount = amount + 1")
    assert violated(indexer, statement, **values) in (guard, "42501")  # terms are not even granted

    indexer.execute(text(*move(2, event, "binding")[:1]), move(2, event, "binding")[1])
    statement, values = move(1, event, "binding")
    assert violated(indexer, statement, **values) in (guard, "ck_chain_escrows_state_events")
    statement, values = move(3, event, "terminal")
    indexer.execute(text(statement), values)
    statement, values = move(4, event, "terminal")  # PAID is final
    assert violated(indexer, statement, **values) == guard


def test_a_funded_escrow_can_be_refunded(indexer: Connection) -> None:
    funded(indexer)
    statement, values = move(4, next_event(indexer, 12), "terminal")
    indexer.execute(text(statement), values)


def test_an_escrow_change_needs_its_event(indexer: Connection) -> None:
    funded(indexer)
    statement, values = move(2, {"tx": h(5), "log": 0}, "binding")
    assert violated(indexer, statement, **values) == "fk_chain_escrows_binding_event"


def test_a_quarantined_stream_takes_no_escrow_change(indexer: Connection) -> None:
    funded(indexer)
    event = next_event(indexer, 12)
    indexer.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'GAP', generation = generation + 1"))
    statement, values = move(2, event, "binding")
    assert violated(indexer, statement, **values) == "trg_chain_escrows_guard"


# --- the immutable initialization proof -----------------------------------------------


CHANGE_INSERT = (
    "INSERT INTO indexer_initialization_changes (chain_id, contract, deployment_id, tx_hash, log_index, escrow_id,"
    " change, payer, payee, amount, expires_at) VALUES (:chain, :contract, :deployment, :tx, :log, :escrow,"
    " :change, :payer, :payee, :amount, :expires)"
)
TERMS = {"payer": b"\x44" * 20, "payee": b"\x55" * 20, "amount": 5, "expires": 100}


def change_values(event: dict[str, object], change: str = "FUNDED") -> dict[str, object]:
    terms = TERMS if change == "FUNDED" else dict.fromkeys(TERMS)
    return KEY | terms | {"escrow": ESCROW, "tx": event["tx"], "log": event["log"], "change": change}


def test_initialization_changes_are_written_only_before_the_checkpoint(indexer: Connection) -> None:
    add_block(indexer, 10)
    first, second = add_event(indexer, 10, 0), add_event(indexer, 10, 1)
    insert, terms = CHANGE_INSERT, TERMS
    base = KEY | {"escrow": ESCROW, "tx": first["tx"]}

    indexer.execute(text(insert), base | terms | {"log": 0, "change": "FUNDED"})
    for values in ({"change": "BOUND"} | terms, {"change": "FUNDED"} | dict.fromkeys(terms)):
        assert violated(indexer, insert, **base | values | {"log": 1}) == "ck_indexer_initialization_changes_terms"
    indexer.execute(text(CHECKPOINT), KEY | {"deploy": 10, "number": 10, "hash": h(10)})

    closed = base | dict.fromkeys(terms) | {"log": second["log"], "change": "BOUND"}
    assert violated(indexer, insert, **closed) == "trg_indexer_initialization_changes_guard_insert"
    assert violated(indexer, "UPDATE indexer_initialization_changes SET change = 'PAID'") == "42501"


def test_an_initialization_fact_outside_the_deployment_block_cannot_commit(migrated: Engine) -> None:
    with pytest.raises(DBAPIError) as caught:
        with migrated.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
            add_block(connection, 10)
            add_block(connection, 11)
            connection.execute(text(CHANGE_INSERT), change_values(add_event(connection, 11)))
            connection.execute(text(CHECKPOINT), KEY | {"deploy": 10, "number": 10, "hash": h(10)})
            advance(connection, 11)
    assert caught.value.orig.diag.constraint_name == "trg_indexer_initialization_changes_deploy_block"


def test_a_deployment_block_proof_commits(migrated: Engine) -> None:
    with migrated.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
        add_block(connection, 10)
        connection.execute(text(CHANGE_INSERT), change_values(add_event(connection, 10)))
        connection.execute(text(CHECKPOINT), KEY | {"deploy": 10, "number": 10, "hash": h(10)})


def _waits_for_the_stream(owner: Engine, attempt) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not attempt.done():
        with owner.connect() as connection:
            if connection.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted)")
            ).scalar_one():
                return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize(
    ("write", "constraint"),
    (
        (
            lambda c, event: c.execute(text(CHANGE_INSERT), change_values(event, "BOUND")),
            "trg_indexer_initialization_changes_guard_insert",
        ),
        (lambda c, event: add_event(c, 10, 1), "trg_chain_events_guard_insert"),
    ),
    ids=("fact", "event"),
)
def test_a_concurrent_writer_waits_for_initialization_and_is_then_refused(
    migrated: Engine, write, constraint: str
) -> None:
    def late() -> str | None:
        with pytest.raises(DBAPIError) as caught:
            with migrated.begin() as connection:
                connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
                write(connection, event)
        return caught.value.orig.diag.constraint_name

    with ThreadPoolExecutor(max_workers=1) as pool:
        with migrated.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {INDEXER}"))
            add_block(connection, 10)
            event = add_event(connection, 10)
            connection.execute(text(CHECKPOINT), KEY | {"deploy": 10, "number": 10, "hash": h(10)})
            attempt = pool.submit(late)
            waited = _waits_for_the_stream(migrated, attempt)
        assert attempt.result(timeout=30) == constraint
    assert waited
