"""Native PostgreSQL checks for the TV1 committed-state snapshot helper.

These tests use only the guarded disposable ``db_engine`` fixture. Each test owns
a UUID-named schema so it never resets or depends on the shared public schema.
"""
from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from phase2a_acceptance_support import SnapshotQuery, capture_committed_snapshot


@pytest.fixture
def snapshot_table(db_engine: Engine) -> Iterator[str]:
    schema = f"tv1_snapshot_{uuid4().hex}"
    table = f'"{schema}".snapshot_rows'
    try:
        with db_engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(
                f"CREATE TABLE {table} (id integer PRIMARY KEY, value text NOT NULL)"
            )
        yield table
    finally:
        with db_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _rows_query(table: str) -> SnapshotQuery:
    return SnapshotQuery(f"SELECT id, value FROM {table} ORDER BY id")


def test_fresh_snapshot_sees_newly_committed_state(db_engine: Engine, snapshot_table: str) -> None:
    with db_engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO {snapshot_table} (id, value) VALUES (:id, :value)"),
            {"id": 1, "value": "first"},
        )

    first = capture_committed_snapshot(db_engine, {"rows": _rows_query(snapshot_table)})
    assert first.rows["rows"] == ((1, "first"),)

    with db_engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO {snapshot_table} (id, value) VALUES (:id, :value)"),
            {"id": 2, "value": "second"},
        )

    second = capture_committed_snapshot(db_engine, {"rows": _rows_query(snapshot_table)})
    assert second.rows["rows"] == ((1, "first"), (2, "second"))


def test_snapshot_does_not_see_uncommitted_writes(db_engine: Engine, snapshot_table: str) -> None:
    writer = db_engine.connect()
    transaction = writer.begin()
    try:
        writer.execute(
            text(f"INSERT INTO {snapshot_table} (id, value) VALUES (1, 'uncommitted')")
        )

        snapshot = capture_committed_snapshot(db_engine, {"rows": _rows_query(snapshot_table)})
        assert snapshot.rows["rows"] == ()
    finally:
        transaction.rollback()
        writer.close()


def test_repeatable_read_keeps_one_snapshot_across_queries(
    db_engine: Engine, snapshot_table: str
) -> None:
    with db_engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO {snapshot_table} (id, value) VALUES (1, 'before')")
        )

    inserted_between_reads = False

    def commit_after_first_read(
        connection: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        nonlocal inserted_between_reads
        if not inserted_between_reads and statement.lstrip().upper().startswith("SELECT COUNT(*)"):
            inserted_between_reads = True
            with db_engine.begin() as writer:
                writer.execute(
                    text(f"INSERT INTO {snapshot_table} (id, value) VALUES (2, 'between')")
                )

    event.listen(db_engine, "after_cursor_execute", commit_after_first_read)
    try:
        snapshot = capture_committed_snapshot(
            db_engine,
            {
                "before": SnapshotQuery(f"SELECT count(*) FROM {snapshot_table}"),
                "after": SnapshotQuery(f"SELECT count(*) FROM {snapshot_table}"),
            },
        )
    finally:
        event.remove(db_engine, "after_cursor_execute", commit_after_first_read)

    assert inserted_between_reads
    assert snapshot.rows == {"before": ((1,),), "after": ((1,),)}
    latest = capture_committed_snapshot(
        db_engine, {"count": SnapshotQuery(f"SELECT count(*) FROM {snapshot_table}")}
    )
    assert latest.rows["count"] == ((2,),)


def test_read_only_snapshot_rejects_data_modifying_cte(
    db_engine: Engine, snapshot_table: str
) -> None:
    with db_engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO {snapshot_table} (id, value) VALUES (1, 'retained')")
        )

    mutation = SnapshotQuery(
        f"WITH removed AS (DELETE FROM {snapshot_table} RETURNING id) "
        "SELECT count(*) FROM removed"
    )
    with pytest.raises(DBAPIError):
        capture_committed_snapshot(db_engine, {"mutation": mutation})

    retained = capture_committed_snapshot(db_engine, {"rows": _rows_query(snapshot_table)})
    assert retained.rows["rows"] == ((1, "retained"),)


def test_failed_query_rolls_back_and_releases_snapshot_connection(
    db_engine: Engine, snapshot_table: str
) -> None:
    with pytest.raises(DBAPIError):
        capture_committed_snapshot(
            db_engine,
            {"missing": SnapshotQuery(f"SELECT id FROM {snapshot_table}_missing")},
        )

    recovered = capture_committed_snapshot(db_engine, {"rows": _rows_query(snapshot_table)})
    assert recovered.rows["rows"] == ()
