"""``0011_worker_key_raw_unique``: one public key is registered once, across all Workers and retired rows.

``KL-D04-UNIQUE-01`` (``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-02``). Rows are written by the database owner: no runtime
role may insert a key, and the provisioning identity is a later revision. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import secrets
import threading
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from conftest import reset_schema
from db_safety import TestDatabase
from test_schema_constraints import add_worker

PARENT = "0010_settlement_fence"
REVISION = "0011_worker_key_raw_unique"
QUARANTINE = "0029_provider_quarantine_guard"
HEAD = "0031_dispute_evidence_version"  # the current database head
CONSTRAINT = "uq_worker_public_keys_raw"
THREAD_SECONDS = 40
TABLE = "worker_public_keys"
INSERT = text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:key, :worker, :raw)")


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def at_parent(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    command.upgrade(alembic_config, PARENT)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


def worker(engine: Engine) -> str:
    with engine.begin() as c:
        return add_worker(c)[1]


def key(c: Connection, worker_id: str, raw: bytes, key_id: uuid.UUID | None = None) -> uuid.UUID:
    key_id = key_id or uuid.uuid4()
    c.execute(INSERT, {"key": key_id, "worker": worker_id, "raw": raw})
    return key_id


def register(engine: Engine, worker_id: str, raw: bytes, key_id: uuid.UUID | None = None) -> uuid.UUID:
    with engine.begin() as c:
        return key(c, worker_id, raw, key_id)


def keys(engine: Engine) -> list[tuple[Any, ...]]:
    with engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT key_id, worker_id, public_key_raw, registered_at, retired_at "
                "FROM worker_public_keys ORDER BY key_id"
            )
        )
        return [tuple(row) for row in rows]


def refused_by(error: IntegrityError) -> str | None:
    return error.orig.diag.constraint_name  # type: ignore[union-attr]


def version(engine: Engine) -> str:
    with engine.connect() as c:
        return str(c.execute(text("SELECT version_num FROM alembic_version")).scalar_one())


def definition(engine: Engine) -> str | None:
    with engine.connect() as c:
        return c.execute(
            text(
                "SELECT pg_get_constraintdef(oid) || CASE WHEN condeferrable THEN ' DEFERRABLE' ELSE '' END "
                "FROM pg_constraint WHERE conname = :n AND conrelid = 'public.worker_public_keys'::regclass"
            ),
            {"n": CONSTRAINT},
        ).scalar_one_or_none()


def blocked(engine: Engine, deadline: float = 15.0) -> None:
    until = time.monotonic() + deadline
    while time.monotonic() < until:
        with engine.connect() as c:
            if c.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one():
                return
        time.sleep(0.02)
    raise AssertionError("nothing waited on a lock")


def started(call: Any) -> tuple[threading.Thread, list[Any]]:
    """Run ``call`` in a thread; the list receives its result or the exception it raised."""
    out: list[Any] = []

    def run() -> None:
        try:
            out.append(call())
        except BaseException as error:  # noqa: BLE001 - handed to the test
            out.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


# --- the constraint -------------------------------------------------------------------


def test_head_carries_the_named_immediate_constraint(owner: Engine) -> None:
    assert definition(owner) == "UNIQUE (public_key_raw)"


@pytest.mark.parametrize("retired", [False, True], ids=["active", "retired"])
@pytest.mark.parametrize("same_worker", [False, True], ids=["other-worker", "same-worker"])
def test_a_registered_key_is_never_registered_again(owner: Engine, same_worker: bool, retired: bool) -> None:
    first, raw = worker(owner), secrets.token_bytes(32)
    first_key = register(owner, first, raw)
    if retired:
        with owner.begin() as c:
            c.execute(
                text("UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :k"),
                {"k": first_key},
            )
    before = keys(owner)

    with pytest.raises(IntegrityError) as caught:
        register(owner, first if same_worker else worker(owner), raw)

    assert refused_by(caught.value) == CONSTRAINT
    assert keys(owner) == before


def test_a_repeated_key_id_with_the_same_facts_is_reported_as_the_key_id(owner: Engine) -> None:
    owner_id, raw = worker(owner), secrets.token_bytes(32)
    key_id = register(owner, owner_id, raw)

    with pytest.raises(IntegrityError) as caught:
        register(owner, owner_id, raw, key_id)

    # The writer tells a repeated registration from reused material by this name.
    assert refused_by(caught.value) == "pk_worker_public_keys"


@pytest.mark.parametrize("same_worker", [False, True], ids=["other-worker", "same-worker"])
@pytest.mark.parametrize("first_commits", [True, False], ids=["first-commits", "first-rolls-back"])
def test_concurrent_inserts_of_one_key_commit_at_most_once(
    owner: Engine, same_worker: bool, first_commits: bool
) -> None:
    first = worker(owner)
    second = first if same_worker else worker(owner)
    raw = secrets.token_bytes(32)
    winner, loser = uuid.uuid4(), uuid.uuid4()

    with owner.connect() as holding:
        transaction = holding.begin()
        key(holding, first, raw, winner)
        thread, out = started(lambda: register(owner, second, raw, loser))
        blocked(owner)
        assert not out, "the second insert did not wait for the first"
        transaction.commit() if first_commits else transaction.rollback()
    thread.join(timeout=15)

    assert not thread.is_alive()
    if first_commits:
        assert isinstance(out[0], IntegrityError) and refused_by(out[0]) == CONSTRAINT, out
        assert [row[0] for row in keys(owner)] == [winner]
    else:
        assert out == [loser]
        assert [row[0] for row in keys(owner)] == [loser]


def test_different_keys_of_one_worker_are_both_registered(owner: Engine) -> None:
    owner_id = worker(owner)
    register(owner, owner_id, secrets.token_bytes(32))
    register(owner, owner_id, secrets.token_bytes(32))

    assert len(keys(owner)) == 2


# --- the revision ---------------------------------------------------------------------


@pytest.mark.parametrize("start", ["base", "0007_phase2b_r2_grants", PARENT])
def test_a_fresh_or_lagging_database_upgrades_to_head(
    db_engine: Engine, test_database: TestDatabase, alembic_config: Config, start: str
) -> None:
    reset_schema(db_engine, test_database)
    try:
        if start != "base":
            command.upgrade(alembic_config, start)

        command.upgrade(alembic_config, "head")

        assert (version(db_engine), definition(db_engine)) == (HEAD, "UNIQUE (public_key_raw)")
    finally:
        reset_schema(db_engine, test_database)


def test_the_earlier_revisions_name_the_new_head(alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)

    assert script.get_heads() == ["0031_dispute_evidence_version"]
    for revision in ("0008_manager_revision_read", "0009_outbox_repair_fence", PARENT, REVISION):
        assert {REVISION, QUARANTINE, HEAD} <= set(script.get_revision(revision).module.APPROVED_HEADS), revision


def test_upgrade_refuses_existing_duplicates_and_changes_nothing(at_parent: Engine, alembic_config: Config) -> None:
    raw = secrets.token_bytes(32)
    reused = [register(at_parent, worker(at_parent), raw), register(at_parent, worker(at_parent), raw)]
    register(at_parent, worker(at_parent), secrets.token_bytes(32))
    before = keys(at_parent)

    with pytest.raises(RuntimeError, match="reused public key") as caught:
        command.upgrade(alembic_config, REVISION)

    message = str(caught.value)
    assert all(str(key_id) in message for key_id in reused), message
    assert raw.hex() not in message
    assert (version(at_parent), definition(at_parent), keys(at_parent)) == (PARENT, None, before)


def test_upgrade_waits_for_an_uncommitted_duplicate_and_then_refuses(
    at_parent: Engine, alembic_config: Config
) -> None:
    raw = secrets.token_bytes(32)
    register(at_parent, worker(at_parent), raw)
    late = worker(at_parent)

    with at_parent.connect() as holding:
        transaction = holding.begin()
        key(holding, late, raw)
        thread, out = started(lambda: command.upgrade(alembic_config, REVISION))
        blocked(at_parent)
        transaction.commit()
    thread.join(timeout=30)

    assert not thread.is_alive()
    assert isinstance(out[0], RuntimeError) and "reused public key" in str(out[0]), out
    assert raw.hex() not in str(out[0])
    assert (version(at_parent), definition(at_parent)) == (PARENT, None)


def test_upgrade_under_a_snapshot_isolation_session_is_refused(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "GPU_MARKETPLACE_DATABASE_URL",
        make_url(test_database.url)
        .update_query_dict({"options": "-c default_transaction_isolation=serializable"})
        .render_as_string(hide_password=False),
    )

    with pytest.raises(RuntimeError, match="READ COMMITTED"):
        command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == PARENT


def test_downgrade_drops_only_the_constraint_and_a_new_duplicate_blocks_the_way_back(
    owner: Engine, alembic_config: Config
) -> None:
    raw = secrets.token_bytes(32)
    register(owner, worker(owner), raw)
    before = keys(owner)

    command.downgrade(alembic_config, PARENT)
    assert (version(owner), definition(owner), keys(owner)) == (PARENT, None, before)

    register(owner, worker(owner), raw)
    with pytest.raises(RuntimeError, match="reused public key"):
        command.upgrade(alembic_config, REVISION)
    assert version(owner) == PARENT


def session_options(monkeypatch: pytest.MonkeyPatch, target: TestDatabase, options: str) -> None:
    """Give the migration session (and only it) the libpq startup ``options``."""
    url = make_url(target.url).update_query_dict({"options": options})
    monkeypatch.setenv("GPU_MARKETPLACE_DATABASE_URL", url.render_as_string(hide_password=False))


def revision_module(alembic_config: Config) -> Any:
    return ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module


class Migration:
    """One Alembic command in a thread, so a missing bound fails the test instead of hanging it."""

    def __init__(self, run: Any, config: Config, target: str) -> None:
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(run, config, target), daemon=True)
        self._thread.start()

    def _run(self, run: Any, config: Config, target: str) -> None:
        try:
            run(config, target)
        except BaseException as error:  # noqa: BLE001 (re-asserted by the test)
            self.error = error

    def join(self) -> bool:
        self._thread.join(THREAD_SECONDS)
        return not self._thread.is_alive()


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
@pytest.mark.parametrize(
    ("options", "at_least", "below"),
    [("-c lock_timeout=700", 0.6, 8.0), (None, 9.0, 25.0)],
    ids=["session-lock-timeout-kept", "default-lock-timeout-when-unset"],
)
def test_a_blocked_migration_fails_on_a_bounded_lock_timeout_and_changes_nothing(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    direction: str, options: str | None, at_least: float, below: float,
) -> None:
    register(at_parent, worker(at_parent), secrets.token_bytes(32))
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run, target = command.downgrade, PARENT
    else:
        run, target = command.upgrade, REVISION
    before = (version(at_parent), definition(at_parent), keys(at_parent))
    if options is not None:
        session_options(monkeypatch, test_database, options)
    blocker = at_parent.connect()
    blocking = blocker.begin()
    try:
        blocker.execute(text(f"LOCK TABLE public.{TABLE} IN ACCESS SHARE MODE"))
        started_at = time.monotonic()
        migration = Migration(run, alembic_config, target)
        ended = migration.join()
        elapsed = time.monotonic() - started_at
    finally:
        blocking.rollback()
        blocker.close()

    assert migration.join(), "the migration thread must not outlive the blocker"
    assert ended, "the migration waited without a bound"
    assert isinstance(migration.error, DBAPIError), repr(migration.error)
    assert migration.error.orig.sqlstate == "55P03"  # type: ignore[union-attr]  # lock_not_available
    assert at_least <= elapsed < below, elapsed
    assert (version(at_parent), definition(at_parent), keys(at_parent)) == before


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_shadowing_search_path_is_refused_before_any_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    direction: str,
) -> None:
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run, target = command.downgrade, PARENT
    else:
        run, target = command.upgrade, REVISION
    before = (version(at_parent), definition(at_parent), keys(at_parent))
    with at_parent.begin() as c:
        c.execute(text("CREATE SCHEMA p2_key_scratch"))
    try:
        session_options(monkeypatch, test_database, "-c search_path=p2_key_scratch,public")
        with pytest.raises(RuntimeError, match="search_path"):
            run(alembic_config, target)
        assert (version(at_parent), definition(at_parent), keys(at_parent)) == before
    finally:
        with at_parent.begin() as c:
            c.execute(text("DROP SCHEMA p2_key_scratch CASCADE"))


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
@pytest.mark.parametrize("shadowed", [TABLE, "alembic_version"])
def test_a_temporary_table_shadowing_a_read_table_is_refused_without_a_lock(
    at_parent: Engine, alembic_config: Config, direction: str, shadowed: str
) -> None:
    command.upgrade(alembic_config, REVISION)
    module = revision_module(alembic_config)
    if direction == "upgrade":
        command.downgrade(alembic_config, PARENT)
    with at_parent.connect() as c:
        transaction = c.begin()
        try:
            c.execute(text(f"CREATE TEMPORARY TABLE {shadowed} (squatter integer)"))
            with pytest.raises(RuntimeError, match="search_path"):
                if direction == "upgrade":
                    module.run_preflight(c, [REVISION])
                else:
                    module.run_downgrade_guard(c)
            assert c.execute(text(
                "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock' "
                f"AND relation = to_regclass('public.{TABLE}')"
            )).scalar_one() == 0
        finally:
            transaction.rollback()


def test_the_refusal_counts_every_reused_row_but_fetches_and_names_only_twenty(
    at_parent: Engine, alembic_config: Config
) -> None:
    module = revision_module(alembic_config)
    owner_id = worker(at_parent)
    reused: list[uuid.UUID] = []
    raws: list[bytes] = []
    for _ in range(25):
        raw = secrets.token_bytes(32)
        raws.append(raw)
        reused += [register(at_parent, owner_id, raw), register(at_parent, owner_id, raw)]
    seen: list[str] = []

    def record(connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        seen.append(statement)

    event.listen(at_parent, "before_cursor_execute", record)
    try:
        with at_parent.connect() as c:
            with pytest.raises(RuntimeError, match="reused public key") as caught:
                module.run_preflight(c, [REVISION])
    finally:
        event.remove(at_parent, "before_cursor_execute", record)

    message = str(caught.value)
    named = sorted(reused)[:20]
    assert "50 rows hold a reused public key" in message, message
    assert all(str(key_id) in message for key_id in named), message
    assert not any(str(key_id) in message for key_id in sorted(reused)[20:]), message
    assert "and 30 more" in message, message
    assert not any(raw.hex() in message for raw in raws)
    fetches = [statement for statement in seen if "SELECT key_id" in statement]
    assert fetches and all("LIMIT" in statement for statement in fetches), fetches


def test_offline_sql_is_refused(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)
    with pytest.raises(RuntimeError, match="live connection"):
        command.downgrade(alembic_config, f"{REVISION}:{PARENT}", sql=True)
