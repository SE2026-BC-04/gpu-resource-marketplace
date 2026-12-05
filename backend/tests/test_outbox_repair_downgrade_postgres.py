"""Native PostgreSQL proofs for the guarded downgrade of ``0009_outbox_repair_fence`` (TV1 option A, issue #159).

The downgrade drops the five repair fence columns, so it must never miss repair state that another session commits.
Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError

from conftest import reset_schema
from db_safety import TestDatabase
from phase2_pg_support import FINISH_DUE_AT, insert_attempt, insert_outbox, seed_phase1

REVISION = "0009_outbox_repair_fence"
PARENT = "0008_manager_revision_read"
REPAIR_COLUMNS = {"repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at"}
CLAIM = (
    "UPDATE execution_outbox SET repair_owner = 'repair-a', repair_lease_until = clock_timestamp() + interval '1 hour', "
    "repair_version = repair_version + 1, repair_count = repair_count + 1 WHERE event_id = :event"
)
THREAD_SECONDS = 30


@pytest.fixture
def at_revision(clean_database: Engine, alembic_config: Config, test_database: TestDatabase) -> Iterator[Engine]:
    """The disposable database exactly at 0009, whatever later revisions exist."""
    command.upgrade(alembic_config, REVISION)
    try:
        yield clean_database
    finally:
        reset_schema(clean_database, test_database)


def _acked_event(engine: Engine) -> str:
    with engine.begin() as connection:
        seed = seed_phase1(connection)
        attempt_id = insert_attempt(connection, seed.job_id)
        return insert_outbox(
            connection, seed, attempt_id, state="ACKED", acked_at=FINISH_DUE_AT + timedelta(seconds=1)
        )


def _session_options(monkeypatch: pytest.MonkeyPatch, target: TestDatabase, options: str) -> None:
    """Give the migration session (and only it) the libpq startup ``options``."""
    url = make_url(target.url).update_query_dict({"options": options})
    monkeypatch.setenv("GPU_MARKETPLACE_DATABASE_URL", url.render_as_string(hide_password=False))


def _columns(connection: Connection) -> set[str]:
    return set(connection.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'execution_outbox'"
    )).scalars())


def _fence_objects(connection: Connection) -> tuple[Any, ...]:
    return tuple(connection.execute(text(
        "SELECT to_regprocedure('public.fn_execution_outbox_repair_guard()') IS NOT NULL, "
        "(SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_execution_outbox_repair_guard'), "
        "(SELECT count(*) FROM pg_constraint WHERE conname LIKE 'ck\\_execution\\_outbox\\_repair\\_%'), "
        "(SELECT count(*) FROM information_schema.column_privileges WHERE table_schema = 'public' "
        " AND table_name = 'execution_outbox' AND grantee = 'gpm_manager_rw' AND column_name LIKE 'repair\\_%' "
        " AND privilege_type = 'UPDATE')"
    )).one())


def _assert_nothing_dropped(engine: Engine) -> None:
    with engine.connect() as connection:
        assert REPAIR_COLUMNS <= _columns(connection)
        assert _fence_objects(connection) == (True, 1, 4, 5)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REVISION


def _repair_state(engine: Engine, event_id: str) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(connection.execute(text(
            "SELECT repair_owner, repair_version, repair_count FROM execution_outbox WHERE event_id = :event"
        ), {"event": event_id}).one())


class _Downgrade:
    """``alembic downgrade`` in a thread, with its outcome handed to the asserting thread."""

    def __init__(self, config: Config) -> None:
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(config,), name="outbox-repair-downgrade", daemon=True)
        self._thread.start()

    def _run(self, config: Config) -> None:
        try:
            command.downgrade(config, PARENT)
        except BaseException as error:  # noqa: BLE001 (re-asserted by the test)
            self.error = error

    def alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float = THREAD_SECONDS) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()


def _wait_for_queued_exclusive_lock(engine: Engine, downgrade: _Downgrade) -> None:
    deadline = time.monotonic() + 20
    with engine.connect() as watcher:
        while time.monotonic() < deadline:
            if watcher.execute(text(
                "SELECT count(*) FROM pg_locks WHERE NOT granted AND mode = 'AccessExclusiveLock' "
                "AND relation = 'public.execution_outbox'::regclass"
            )).scalar_one():
                return
            assert downgrade.alive(), f"the downgrade ended before queuing for its lock: {downgrade.error!r}"
            time.sleep(0.05)
    pytest.fail("the downgrade never queued for its ACCESS EXCLUSIVE lock")


def test_a_repair_claim_committed_while_the_downgrade_waits_is_seen_and_refused(
    at_revision: Engine, alembic_config: Config
) -> None:
    event_id = _acked_event(at_revision)
    writer = at_revision.connect()
    transaction = writer.begin()
    try:
        writer.execute(text(CLAIM), {"event": event_id})
        downgrade = _Downgrade(alembic_config)
        _wait_for_queued_exclusive_lock(at_revision, downgrade)
        transaction.commit()
    finally:
        if transaction.is_active:
            transaction.rollback()
        writer.close()
    assert downgrade.join()
    assert isinstance(downgrade.error, RuntimeError), repr(downgrade.error)
    assert "durable state" in str(downgrade.error)
    _assert_nothing_dropped(at_revision)
    assert _repair_state(at_revision, event_id) == ("repair-a", 1, 1)


def test_a_repair_claim_rolled_back_while_the_downgrade_waits_lets_it_finish(
    at_revision: Engine, alembic_config: Config
) -> None:
    event_id = _acked_event(at_revision)
    writer = at_revision.connect()
    transaction = writer.begin()
    try:
        writer.execute(text(CLAIM), {"event": event_id})
        downgrade = _Downgrade(alembic_config)
        _wait_for_queued_exclusive_lock(at_revision, downgrade)
        transaction.rollback()
    finally:
        if transaction.is_active:
            transaction.rollback()
        writer.close()
    assert downgrade.join()
    assert downgrade.error is None, repr(downgrade.error)
    with at_revision.connect() as connection:
        assert not REPAIR_COLUMNS & _columns(connection)


@pytest.mark.parametrize("level", ["repeatable read", "serializable"])
def test_a_stronger_isolation_level_is_refused_before_waiting_for_any_lock(
    at_revision: Engine, alembic_config: Config, test_database: TestDatabase,
    monkeypatch: pytest.MonkeyPatch, level: str,
) -> None:
    event_id = _acked_event(at_revision)
    escaped = level.replace(" ", "\\ ")
    # The lock_timeout only bounds a wrong implementation that queues behind the writer.
    _session_options(monkeypatch, test_database, f"-c default_transaction_isolation={escaped} -c lock_timeout=3000")
    writer = at_revision.connect()
    transaction = writer.begin()
    try:
        writer.execute(text(CLAIM), {"event": event_id})
        with pytest.raises(RuntimeError, match="READ COMMITTED") as refused:
            command.downgrade(alembic_config, PARENT)
        assert level in str(refused.value)
        transaction.commit()
    finally:
        if transaction.is_active:
            transaction.rollback()
        writer.close()
    _assert_nothing_dropped(at_revision)
    assert _repair_state(at_revision, event_id) == ("repair-a", 1, 1)


@pytest.mark.parametrize(
    ("options", "at_least", "below"),
    [("-c lock_timeout=700", 0.6, 8.0), (None, 9.0, 25.0)],
    ids=["session-lock-timeout-kept", "default-lock-timeout-when-unset"],
)
def test_a_blocked_downgrade_fails_closed_on_a_bounded_lock_timeout(
    at_revision: Engine, alembic_config: Config, test_database: TestDatabase,
    monkeypatch: pytest.MonkeyPatch, options: str | None, at_least: float, below: float,
) -> None:
    event_id = _acked_event(at_revision)
    if options is not None:
        _session_options(monkeypatch, test_database, options)
    writer = at_revision.connect()
    transaction = writer.begin()
    started = time.monotonic()
    try:
        writer.execute(text(CLAIM), {"event": event_id})
        downgrade = _Downgrade(alembic_config)
        ended = downgrade.join()
        elapsed = time.monotonic() - started
    finally:
        transaction.rollback()
        writer.close()
    assert downgrade.join(), "the downgrade thread must not outlive the writer"
    assert ended, "the downgrade waited without a bound"
    assert isinstance(downgrade.error, DBAPIError), repr(downgrade.error)
    assert downgrade.error.orig.sqlstate == "55P03"  # type: ignore[union-attr]  # lock_not_available
    assert at_least <= elapsed < below, elapsed
    _assert_nothing_dropped(at_revision)


@pytest.mark.parametrize(
    "assignment",
    [
        "repair_owner = 'repair-a', repair_lease_until = clock_timestamp()",
        "repair_version = 1",
        "repair_count = 1",
        "repair_next_at = clock_timestamp()",
    ],
    ids=["owner-and-lease", "version-only", "count-only", "next-at-only"],
)
def test_every_durable_repair_field_blocks_the_downgrade(
    at_revision: Engine, alembic_config: Config, assignment: str
) -> None:
    event_id = _acked_event(at_revision)
    with at_revision.begin() as connection:
        # Owner-only test setup: isolate one field, which the repair guard would never let a runtime write alone.
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(text(f"UPDATE execution_outbox SET {assignment} WHERE event_id = :event"), {"event": event_id})
    with pytest.raises(RuntimeError, match="durable state"):
        command.downgrade(alembic_config, PARENT)
    _assert_nothing_dropped(at_revision)


@pytest.mark.parametrize("shadow", ["search_path", "temporary_table"])
def test_objects_resolving_outside_public_are_refused(
    at_revision: Engine, alembic_config: Config, shadow: str
) -> None:
    script = _revision_module(alembic_config)
    with at_revision.connect() as connection:
        transaction = connection.begin()
        try:
            if shadow == "search_path":
                connection.execute(text("CREATE SCHEMA p2_downgrade_scratch"))
                connection.execute(text("SET LOCAL search_path = p2_downgrade_scratch, public"))
            else:
                connection.execute(text("CREATE TEMPORARY TABLE execution_outbox (squatter integer)"))
            with pytest.raises(RuntimeError, match="search_path"):
                script.run_downgrade_guard(connection)
            assert _exclusive_locks(connection) == 0
        finally:
            transaction.rollback()
    _assert_nothing_dropped(at_revision)


def test_the_guard_keeps_writers_out_until_the_downgrade_transaction_ends(
    at_revision: Engine, alembic_config: Config
) -> None:
    event_id = _acked_event(at_revision)
    script = _revision_module(alembic_config)
    with at_revision.connect() as guard:
        transaction = guard.begin()
        try:
            script.run_downgrade_guard(guard)  # no repair state: passes and keeps its lock
            assert _exclusive_locks(guard) == 1
            with at_revision.connect() as writer:
                writer.execute(text("SET lock_timeout = '300ms'"))
                with pytest.raises(DBAPIError) as blocked:
                    writer.execute(text(CLAIM), {"event": event_id})
                assert blocked.value.orig.sqlstate == "55P03"  # type: ignore[union-attr]
        finally:
            transaction.rollback()


def test_a_downgrade_without_repair_state_removes_the_fence_and_keeps_the_rows(
    at_revision: Engine, alembic_config: Config
) -> None:
    event_id = _acked_event(at_revision)
    command.downgrade(alembic_config, PARENT)
    with at_revision.connect() as connection:
        assert not REPAIR_COLUMNS & _columns(connection)
        assert _fence_objects(connection) == (False, 0, 0, 0)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT
        assert connection.execute(
            text("SELECT state FROM execution_outbox WHERE event_id = :event"), {"event": event_id}
        ).scalar_one() == "ACKED"
    command.upgrade(alembic_config, REVISION)
    _assert_nothing_dropped(at_revision)


def _revision_module(config: Config) -> Any:
    return ScriptDirectory.from_config(config).get_revision(REVISION).module


def _exclusive_locks(connection: Connection) -> int:
    return connection.execute(text(
        "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND granted AND mode = 'AccessExclusiveLock' "
        "AND relation = 'public.execution_outbox'::regclass"
    )).scalar_one()
