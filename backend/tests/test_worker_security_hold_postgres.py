"""``0013_worker_security_hold``: the Worker-level incident fence in the database (FEN-DB-01..04, 17, 20).

TV1 ``DEC-P2C-FENCE-FINAL-04`` (issue #159 comment 7432985035), test-first set-hold only; contract
``TV3_INCIDENT_FENCE_DELTA.md`` (#171) sections 1, 2 and 6. No domain path reads the fence in this revision. Only the
disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import hashlib
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.pool import NullPool

from conftest import reset_schema
from db_safety import TestDatabase
from role_credentials import restored_login_role_credentials
from test_jobs_guard_delete import make_job
from test_key_provisioning_role_postgres import (
    FENCE_PROVISION,
    GROUP,
    MATRIX as KEY_MATRIX,
    WORKER_LOCK,
    WORKER_SHARED,
    acting_as,
    privileges,
    provisioning_login,
    refused,
    run,
)
from test_schema_constraints import add_listing, add_worker
from test_worker_key_unique_postgres import blocked, register, started, version

PARENT = "0012_key_provisioning_grants"
REVISION = "0013_worker_security_hold"
BACKEND_ROOT = Path(__file__).resolve().parents[1]
GUARD = "trg_workers_security_hold_guard"
DELETE_GUARD = "trg_jobs_guard_delete"
COLUMNS = ("security_hold", "security_hold_at", "security_hold_version")
MANAGER = "gpm_manager_rw"
# ``user_id`` is the 0025 addition: the provider registration guard resolves the Worker's account for the wallet lock.
MANAGER_READS = {
    ("SELECT", "workers", name) for name in ("id", "security_hold", "security_hold_version", "user_id")
}
SET_HOLD = (
    "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(), "
    "security_hold_version = security_hold_version + 1 "
    "WHERE id = :w AND security_hold_version = :expected AND NOT security_hold "
    "RETURNING security_hold_version, security_hold_at"
)
OLD_AGE = timedelta(days=24)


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


def seeded_worker(engine: Engine) -> str:
    with engine.begin() as c:
        return add_worker(c)[1]


def fence(engine: Engine, worker_id: str) -> tuple[Any, ...]:
    with engine.connect() as c:
        return tuple(
            c.execute(
                text("SELECT security_hold, security_hold_at, security_hold_version FROM workers WHERE id = :w"),
                {"w": worker_id},
            ).one()
        )


def hold(engine: Engine, worker_id: str) -> None:
    with engine.begin() as c:
        c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()


def fence_columns(engine: Engine) -> set[str]:
    with engine.connect() as c:
        return set(
            c.execute(
                text(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
                    "AND table_name = 'workers' AND column_name LIKE 'security_hold%'"
                )
            ).scalars()
        )


def body(engine: Engine, function: str) -> str:
    with engine.connect() as c:
        source = c.execute(
            text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:f)"), {"f": f"public.{function}()"}
        ).scalar_one()
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def violation(error: DBAPIError) -> tuple[str, str, str]:
    diag = error.orig.diag  # type: ignore[union-attr]
    return error.orig.sqlstate, diag.constraint_name, diag.message_primary  # type: ignore[union-attr]


# --- FEN-DB-01: upgrade ------------------------------------------------------------------


def test_upgrade_of_a_populated_database_leaves_every_worker_clear(at_parent: Engine, alembic_config: Config) -> None:
    worker_id = seeded_worker(at_parent)

    command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == REVISION
    assert fence(at_parent, worker_id) == (False, None, 0)


def test_the_revision_is_the_single_head_and_every_earlier_one_names_it(alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)

    assert script.get_heads() == ["0031_dispute_evidence_version"]
    assert script.get_revision(REVISION).down_revision == PARENT
    for revision in (
        "0008_manager_revision_read", "0009_outbox_repair_fence", "0010_settlement_fence",
        "0011_worker_key_raw_unique", PARENT, REVISION,
    ):
        assert {REVISION, "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version"} <= set(script.get_revision(revision).module.APPROVED_HEADS), revision
    module = script.get_revision(REVISION).module
    parent_grants = script.get_revision("0010_settlement_fence").module.METADATA_GRANTS
    assert module.METADATA_GRANTS == parent_grants + module.MANAGER_GRANTS


# --- FEN-DB-02: the transition guard -----------------------------------------------------


def test_set_is_the_one_edge_and_stores_database_time(owner: Engine) -> None:
    worker_id = seeded_worker(owner)
    with owner.begin() as c:
        before = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        c.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = '2000-01-01T00:00:00Z', "
                "security_hold_version = 1 WHERE id = :w"
            ),
            {"w": worker_id},
        )
        after = c.execute(text("SELECT clock_timestamp()")).scalar_one()

    held, at, number = fence(owner, worker_id)

    assert (held, number) == (True, 1)
    assert before <= at <= after


@pytest.mark.parametrize(
    "change",
    [
        "security_hold = true",
        "security_hold_version = 1",
        "security_hold = true, security_hold_version = 2",
        "security_hold_at = clock_timestamp()",
    ],
    ids=["no-version-step", "version-without-hold", "version-skip", "stamp-without-hold"],
)
def test_the_owner_cannot_change_a_clear_fence_in_any_other_way(owner: Engine, change: str) -> None:
    worker_id = seeded_worker(owner)

    with pytest.raises(DBAPIError) as caught, owner.begin() as c:
        c.execute(text(f"UPDATE workers SET {change} WHERE id = :w"), {"w": worker_id})

    assert violation(caught.value) == ("23000", GUARD, "worker_security_hold_transition")
    assert fence(owner, worker_id) == (False, None, 0)


@pytest.mark.parametrize(
    "change",
    [
        "security_hold = false",
        "security_hold = false, security_hold_at = NULL, security_hold_version = 0",
        "security_hold = false, security_hold_version = 2",
        "security_hold_version = 2",
        "security_hold_version = 0",
        "security_hold_at = clock_timestamp()",
    ],
    ids=["clear", "reset", "clear-and-step", "step-while-held", "decrease", "re-stamp"],
)
def test_the_owner_cannot_leave_or_rewrite_a_held_fence(owner: Engine, change: str) -> None:
    worker_id = seeded_worker(owner)
    hold(owner, worker_id)
    held = fence(owner, worker_id)

    with pytest.raises(DBAPIError) as caught, owner.begin() as c:
        c.execute(text(f"UPDATE workers SET {change} WHERE id = :w"), {"w": worker_id})

    assert violation(caught.value) == ("23000", GUARD, "worker_security_hold_transition")
    assert fence(owner, worker_id) == held


@pytest.mark.parametrize(
    "values",
    ["true, NULL, 0", "false, clock_timestamp(), 0", "true, clock_timestamp(), 1", "false, clock_timestamp(), 1"],
    ids=["held", "stamped", "set", "versioned"],
)
def test_a_new_worker_can_only_be_clear(owner: Engine, values: str) -> None:
    with owner.begin() as c:
        user_id = add_worker(c)[0]
        c.execute(text("DELETE FROM workers WHERE user_id = :u"), {"u": user_id})

    with pytest.raises(DBAPIError) as caught, owner.begin() as c:
        c.execute(
            text(
                "INSERT INTO workers (user_id, display_name, security_hold, security_hold_at, security_hold_version) "
                f"VALUES (:u, 'Worker', {values})"
            ),
            {"u": user_id},
        )

    assert violation(caught.value) == ("23000", GUARD, "worker_security_hold_transition")


@pytest.mark.parametrize("held", [False, True], ids=["clear", "held"])
def test_other_columns_of_a_worker_stay_writable(owner: Engine, held: bool) -> None:
    worker_id = seeded_worker(owner)
    if held:
        hold(owner, worker_id)
    before = fence(owner, worker_id)

    run(owner, f"UPDATE workers SET display_name = 'Renamed' WHERE id = '{worker_id}'")

    assert fence(owner, worker_id) == before


# --- FEN-DB-03: least privilege -----------------------------------------------------------


def test_the_fence_grants_are_exact(owner: Engine) -> None:
    assert privileges(owner, GROUP) == KEY_MATRIX | FENCE_PROVISION
    assert {entry for entry in privileges(owner, MANAGER) if entry[1] == "workers"} == MANAGER_READS


@pytest.mark.parametrize(
    ("role", "statement"),
    [
        ("gpm_api_rw", "UPDATE workers SET security_hold = true"),
        ("gpm_api_rw", "UPDATE workers SET security_hold_version = 1"),
        (
            "gpm_api_rw",
            "INSERT INTO workers (user_id, display_name, security_hold) VALUES (gen_random_uuid(), 'w', false)",
        ),
        (MANAGER, "UPDATE workers SET security_hold = true"),
        (MANAGER, "UPDATE workers SET security_hold_version = 1"),
        (MANAGER, "SELECT security_hold_at FROM workers"),
        (MANAGER, "SELECT display_name FROM workers"),
        (MANAGER, "SELECT id FROM workers FOR UPDATE"),
        (MANAGER, "SELECT id FROM workers FOR NO KEY UPDATE"),
        (MANAGER, "SELECT id FROM workers FOR SHARE"),
        (MANAGER, "SELECT id FROM workers FOR KEY SHARE"),
        (GROUP, "UPDATE workers SET display_name = 'x'"),
        (GROUP, "SELECT display_name FROM workers"),
        (GROUP, "INSERT INTO workers (user_id, display_name) VALUES (gen_random_uuid(), 'w')"),
        (GROUP, "DELETE FROM workers"),
    ],
)
def test_nobody_else_reaches_the_fence(owner: Engine, role: str, statement: str) -> None:
    seeded_worker(owner)

    assert refused(owner, role, statement) == "42501"


def test_the_runtime_reads_work_and_the_provisioning_login_sets_the_hold(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = seeded_worker(owner)
    with provisioning_login(owner, test_database) as login:
        with login.begin() as c:
            c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
            number, at = c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
    for role, columns in ((MANAGER, "id, security_hold, security_hold_version"), ("gpm_api_rw", "*")):
        with acting_as(owner, role) as c:
            assert c.execute(text(f"SELECT {columns} FROM workers WHERE id = :w"), {"w": worker_id}).one()

    assert fence(owner, worker_id) == (True, at, number) and number == 1


# --- set against set (FEN-DB-05, the statement only; no writer adapter yet) ---------------


def test_a_second_setter_waits_and_then_writes_nothing(owner: Engine) -> None:
    worker_id = seeded_worker(owner)
    first = owner.connect()
    transaction = first.begin()
    try:
        first.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        first.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()

        def second() -> Any:
            with owner.begin() as c:
                c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
                return c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one_or_none()

        thread, out = started(second)
        blocked(owner)
        transaction.commit()
        thread.join(15)
    finally:
        if transaction.is_active:
            transaction.rollback()
        first.close()

    assert out == [None]
    assert fence(owner, worker_id)[::2] == (True, 1)


# --- FEN-DB-20: the uncommitted set and foreign-key checks --------------------------------


def test_an_uncommitted_set_does_not_block_rows_that_reference_the_worker(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = seeded_worker(owner)
    with provisioning_login(owner, test_database) as login, login.connect() as setter:
        transaction = setter.begin()
        try:
            setter.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()

            with owner.begin() as c:
                c.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
                add_listing(c, worker_id)
                c.execute(
                    text(
                        "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
                        "VALUES (gen_random_uuid(), :w, :raw)"
                    ),
                    {"w": worker_id, "raw": secrets.token_bytes(32)},
                )
        finally:
            transaction.rollback()


# --- FEN-DB-17: the delete guard (defence in depth; no cleanup path exists yet) -----------


def old_job(engine: Engine) -> tuple[str, str]:
    """A terminal Job past its retention window, and its Worker."""
    with engine.begin() as c:
        job_id = make_job(c, "COMPLETED", OLD_AGE)
        worker_id = c.execute(text("SELECT worker_id::text FROM jobs WHERE id = :j"), {"j": job_id}).scalar_one()
    return job_id, worker_id


def delete(engine: Engine, job_id: str, isolation: str = "read committed") -> int:
    with engine.connect() as c, c.begin():
        c.exec_driver_sql(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        return c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job_id}).rowcount


def job_exists(engine: Engine, job_id: str) -> bool:
    with engine.connect() as c:
        return bool(c.execute(text("SELECT count(*) FROM jobs WHERE id = :j"), {"j": job_id}).scalar_one())


def test_a_held_worker_keeps_its_jobs_and_another_worker_does_not(owner: Engine) -> None:
    held_job, held_worker = old_job(owner)
    free_job, _ = old_job(owner)
    hold(owner, held_worker)

    with pytest.raises(DBAPIError) as caught:
        delete(owner, held_job)

    assert violation(caught.value) == ("23000", DELETE_GUARD, "job_delete_security_hold")
    assert delete(owner, free_job) == 1
    assert job_exists(owner, held_job) and not job_exists(owner, free_job)


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
def test_a_job_is_never_deleted_under_a_snapshot_isolation_level(owner: Engine, isolation: str) -> None:
    job_id, _ = old_job(owner)

    with pytest.raises(DBAPIError) as caught:
        delete(owner, job_id, isolation)

    assert violation(caught.value) == ("23000", DELETE_GUARD, "job_delete_needs_read_committed")
    assert job_exists(owner, job_id)


@pytest.mark.parametrize(
    ("isolation", "message"),
    [
        ("read committed", "job_delete_security_hold"),
        ("repeatable read", "job_delete_needs_read_committed"),
        ("serializable", "job_delete_needs_read_committed"),
    ],
)
def test_a_cleanup_that_waited_behind_the_setter_deletes_nothing(owner: Engine, isolation: str, message: str) -> None:
    """The snapshot of a stronger level is older than the lock wait, so its fence read would say clear."""
    job_id, worker_id = old_job(owner)
    setter = owner.connect()
    setting = setter.begin()
    try:
        setter.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        setter.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()

        def cleanup() -> None:
            with owner.connect() as c, c.begin():
                c.exec_driver_sql(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
                c.execute(text(f"SELECT {WORKER_SHARED}"), {"w": worker_id})
                c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job_id})

        thread, out = started(cleanup)
        blocked(owner)
        setting.commit()
        thread.join(15)
    finally:
        if setting.is_active:
            setting.rollback()
        setter.close()

    assert violation(out[0])[1:] == (DELETE_GUARD, message)
    assert job_exists(owner, job_id)


ATTEMPT_READS = "SELECT (job_id, settlement_state, settlement_closed_as, settlement_kind) ON execution_attempts"
WORKER_READS = "SELECT (id, security_hold) ON workers"
ALLOCATION_READS = "SELECT (job_id, state) ON allocations"  # since 0015


@pytest.mark.parametrize("missing", ["attempts", "workers", "allocations", None])
def test_a_deleting_role_needs_every_fence_read(owner: Engine, missing: str | None) -> None:
    """The guard is ``SECURITY INVOKER``: without any one read the delete fails and removes nothing."""
    job_id, worker_id = old_job(owner)
    role = f"gpm_t{secrets.token_hex(4)}_cleanup"
    with owner.connect() as c:
        transaction = c.begin()
        try:
            c.exec_driver_sql(f"CREATE ROLE {role} NOLOGIN")
            c.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {role}")
            c.exec_driver_sql(f"GRANT SELECT (id), DELETE ON jobs TO {role}")
            if missing != "attempts":
                c.exec_driver_sql(f"GRANT {ATTEMPT_READS} TO {role}")
            if missing != "workers":
                c.exec_driver_sql(f"GRANT {WORKER_READS} TO {role}")
            if missing != "allocations":
                c.exec_driver_sql(f"GRANT {ALLOCATION_READS} TO {role}")
            # Since 0015 the guard also wants the Job's Worker lock held by the deleting session.
            c.execute(
                text("SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
                {"w": str(worker_id)},
            )
            c.exec_driver_sql(f"SET LOCAL ROLE {role}")
            if missing is None:
                assert c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job_id}).rowcount == 1
            else:
                with pytest.raises(DBAPIError) as caught:
                    c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job_id})
                assert caught.value.orig.sqlstate == "42501"  # type: ignore[union-attr]
        finally:
            transaction.rollback()
    assert job_exists(owner, job_id)


# --- preconditions (fail closed, no partial change) ---------------------------------------


def unchanged(engine: Engine, delete_body: str) -> None:
    assert version(engine) == PARENT
    assert fence_columns(engine) == set()
    assert body(engine, "fn_jobs_guard_delete") == delete_body


@pytest.mark.parametrize(
    ("break_it", "mend_it", "match"),
    [
        (
            f"GRANT SELECT (display_name) ON workers TO {MANAGER}",
            f"REVOKE SELECT (display_name) ON workers FROM {MANAGER}",
            "gpm_manager",
        ),
        (
            f"GRANT SELECT (display_name) ON workers TO {GROUP}",
            f"REVOKE SELECT (display_name) ON workers FROM {GROUP}",
            "provisioning",
        ),
        (
            f"REVOKE UPDATE (retired_at) ON worker_public_keys FROM {GROUP}",
            f"GRANT UPDATE (retired_at) ON worker_public_keys TO {GROUP}",
            "provisioning",
        ),
    ],
    ids=["runtime-matrix", "provisioning-wider", "provisioning-narrower"],
)
def test_upgrade_refuses_drifted_privileges(
    at_parent: Engine, alembic_config: Config, break_it: str, mend_it: str, match: str
) -> None:
    delete_body = body(at_parent, "fn_jobs_guard_delete")
    run(at_parent, break_it)
    try:
        with pytest.raises(RuntimeError, match=match):
            command.upgrade(alembic_config, REVISION)
        unchanged(at_parent, delete_body)
    finally:
        run(at_parent, mend_it)


def test_upgrade_refuses_a_delete_guard_it_did_not_expect(at_parent: Engine, alembic_config: Config) -> None:
    run(
        at_parent,
        "CREATE OR REPLACE FUNCTION public.fn_jobs_guard_delete() RETURNS trigger LANGUAGE plpgsql "
        "SET search_path = pg_catalog AS $x$ BEGIN RETURN OLD; END $x$",
    )
    delete_body = body(at_parent, "fn_jobs_guard_delete")

    with pytest.raises(RuntimeError, match="fn_jobs_guard_delete"):
        command.upgrade(alembic_config, REVISION)

    unchanged(at_parent, delete_body)


def test_upgrade_refuses_a_connected_manager(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase
) -> None:
    delete_body = body(at_parent, "fn_jobs_guard_delete")
    with restored_login_role_credentials(at_parent):
        password = secrets.token_hex(16)
        run(at_parent, f"ALTER ROLE gpm_manager_app PASSWORD '{password}'")
        url = make_url(test_database.url).set(username="gpm_manager_app", password=password)
        manager = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
        try:
            with manager.connect() as c:
                c.execute(text("SELECT 1"))
                with pytest.raises(RuntimeError, match="gpm_manager_app"):
                    command.upgrade(alembic_config, REVISION)
        finally:
            manager.dispose()
    unchanged(at_parent, delete_body)


KEY_GUARD = "trg_worker_public_keys_guard_update"
KEY_FUNCTION = "fn_worker_public_keys_guard_update"
KEY_UNIQUE = "uq_worker_public_keys_raw"


@pytest.mark.parametrize(
    ("break_it", "named", "match"),
    [
        (
            (f"ALTER TABLE worker_public_keys DROP CONSTRAINT {KEY_UNIQUE}",),
            f"UNIQUE_KEY_MISSING:{KEY_UNIQUE}", "predecessor revision drifted",
        ),
        (
            (
                f"ALTER TABLE worker_public_keys DROP CONSTRAINT {KEY_UNIQUE}",
                f"ALTER TABLE worker_public_keys ADD CONSTRAINT {KEY_UNIQUE} UNIQUE (worker_id, public_key_raw)",
            ),
            f"UNIQUE_KEY_SHAPE:{KEY_UNIQUE}", "predecessor revision drifted",
        ),
        ((f"DROP TRIGGER {KEY_GUARD} ON worker_public_keys",), f"GUARD_MISSING:{KEY_GUARD}", "predecessor revision drifted"),
        (
            (f"ALTER TABLE worker_public_keys DISABLE TRIGGER {KEY_GUARD}",),
            f"GUARD_DISABLED:{KEY_GUARD}", "predecessor revision drifted",
        ),
        (
            (f"ALTER FUNCTION public.{KEY_FUNCTION}() SECURITY DEFINER",),
            f"GUARD_FUNCTION_ATTRIBUTES:{KEY_GUARD}", "predecessor revision drifted",
        ),
        # PUBLIC may call the guard function: the provisioning check of 0012 refuses it first.
        (
            (f"GRANT EXECUTE ON FUNCTION public.{KEY_FUNCTION}() TO PUBLIC",),
            f"can execute function public.{KEY_FUNCTION}", "provisioning privileges",
        ),
        (
            (
                f"CREATE OR REPLACE FUNCTION public.{KEY_FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
                "SET search_path = pg_catalog AS $x$ BEGIN RETURN NEW; END $x$",
            ),
            f"GUARD_FUNCTION_BODY:{KEY_GUARD}", "predecessor revision drifted",
        ),
    ],
    ids=["unique-missing", "unique-other-shape", "guard-missing", "guard-disabled", "guard-definer", "guard-public", "guard-body"],
)
def test_upgrade_refuses_a_drifted_predecessor_before_any_change(
    at_parent: Engine, alembic_config: Config, break_it: tuple[str, ...], named: str, match: str
) -> None:
    delete_body = body(at_parent, "fn_jobs_guard_delete")
    run(at_parent, *break_it)

    with pytest.raises(RuntimeError, match=match) as caught:
        command.upgrade(alembic_config, REVISION)

    assert named in str(caught.value)
    unchanged(at_parent, delete_body)


def test_upgrade_refuses_a_shadowing_temporary_table(
    at_parent: Engine, alembic_config: Config
) -> None:
    script = ScriptDirectory.from_config(alembic_config)
    module = script.get_revision(REVISION).module
    with at_parent.connect() as c:
        transaction = c.begin()
        try:
            c.exec_driver_sql("CREATE TEMPORARY TABLE workers (id uuid)")
            with pytest.raises(RuntimeError, match="search_path"):
                module.run_preflight(c, [REVISION], script)
        finally:
            transaction.rollback()


@pytest.mark.parametrize("heads", [["9999_unapproved"], [REVISION, "9999_unapproved"], [PARENT]])
def test_upgrade_refuses_an_unapproved_graph(
    at_parent: Engine, alembic_config: Config, heads: list[str]
) -> None:
    script = ScriptDirectory.from_config(alembic_config)
    module = script.get_revision(REVISION).module
    with at_parent.connect() as c, pytest.raises(RuntimeError, match="head"):
        module.run_preflight(c, heads, script)


def test_upgrade_refuses_a_database_that_is_not_at_the_parent(owner: Engine, alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)
    module = script.get_revision(REVISION).module
    with owner.connect() as c, pytest.raises(RuntimeError, match="alembic_version"):
        module.run_preflight(c, [REVISION], script)


def short_lock_wait(monkeypatch: pytest.MonkeyPatch, test_database: TestDatabase) -> None:
    monkeypatch.setenv(
        "GPU_MARKETPLACE_DATABASE_URL",
        make_url(test_database.url)
        .update_query_dict({"options": "-c lock_timeout=300ms"})
        .render_as_string(hide_password=False),
    )


@contextmanager
def reading_workers(engine: Engine) -> Iterator[None]:
    with engine.connect() as c:
        transaction = c.begin()
        try:
            c.exec_driver_sql("SELECT count(*) FROM workers")  # holds ACCESS SHARE until the end
            yield
        finally:
            transaction.rollback()


def test_upgrade_gives_up_on_a_lock_without_a_partial_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    delete_body = body(at_parent, "fn_jobs_guard_delete")
    short_lock_wait(monkeypatch, test_database)

    with reading_workers(at_parent), pytest.raises(OperationalError, match="lock timeout"):
        command.upgrade(alembic_config, REVISION)

    unchanged(at_parent, delete_body)


def test_a_session_without_a_lock_timeout_gets_one(owner: Engine, alembic_config: Config) -> None:
    module = ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module
    with owner.connect() as c:
        transaction = c.begin()
        try:
            module.run_downgrade_guard(c, ScriptDirectory.from_config(alembic_config))
            assert c.exec_driver_sql("SHOW lock_timeout").scalar_one() == "10s"
        finally:
            transaction.rollback()


def test_offline_sql_is_refused(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)
    with pytest.raises(RuntimeError, match="live connection"):
        command.downgrade(alembic_config, f"{REVISION}:{PARENT}", sql=True)


# --- FEN-DB-04: downgrade -----------------------------------------------------------------


def test_a_clean_downgrade_restores_the_parent_and_upgrade_applies_again(
    at_parent: Engine, alembic_config: Config
) -> None:
    worker_id = seeded_worker(at_parent)
    parent_body = body(at_parent, "fn_jobs_guard_delete")
    command.upgrade(alembic_config, REVISION)
    fenced_body = body(at_parent, "fn_jobs_guard_delete")

    command.downgrade(alembic_config, PARENT)

    unchanged(at_parent, parent_body)
    assert fenced_body != parent_body
    assert privileges(at_parent, GROUP) == KEY_MATRIX
    assert {entry for entry in privileges(at_parent, MANAGER) if entry[1] == "workers"} == set()
    command.upgrade(alembic_config, REVISION)
    assert (version(at_parent), fence(at_parent, worker_id)) == (REVISION, (False, None, 0))


def refused_downgrade(engine: Engine, alembic_config: Config, worker_id: str) -> None:
    with pytest.raises(RuntimeError, match="security hold"):
        command.downgrade(alembic_config, PARENT)
    assert (version(engine), fence(engine, worker_id)[::2]) == (REVISION, (True, 1))


def test_downgrade_refuses_once_a_hold_was_ever_set(at_parent: Engine, alembic_config: Config) -> None:
    command.upgrade(alembic_config, REVISION)
    worker_id = seeded_worker(at_parent)
    hold(at_parent, worker_id)

    refused_downgrade(at_parent, alembic_config, worker_id)


def test_downgrade_waits_for_a_set_in_progress_and_then_refuses(at_parent: Engine, alembic_config: Config) -> None:
    command.upgrade(alembic_config, REVISION)
    worker_id = seeded_worker(at_parent)
    setter = at_parent.connect()
    setting = setter.begin()
    try:
        setter.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        thread, out = started(lambda: command.downgrade(alembic_config, PARENT))
        blocked(at_parent)
        setting.commit()
        thread.join(15)
    finally:
        if setting.is_active:
            setting.rollback()
        setter.close()

    assert isinstance(out[0], RuntimeError) and "security hold" in str(out[0])
    assert (version(at_parent), fence(at_parent, worker_id)[::2]) == (REVISION, (True, 1))


def test_downgrade_refuses_a_connected_manager_and_changes_nothing(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase
) -> None:
    """A fenced Manager reads the columns the downgrade drops."""
    command.upgrade(alembic_config, REVISION)
    with restored_login_role_credentials(at_parent):
        password = secrets.token_hex(16)
        run(at_parent, f"ALTER ROLE gpm_manager_app PASSWORD '{password}'")
        url = make_url(test_database.url).set(username="gpm_manager_app", password=password)
        manager = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
        try:
            with manager.connect() as c:
                c.execute(text("SELECT 1"))
                with pytest.raises(RuntimeError, match="gpm_manager_app"):
                    command.downgrade(alembic_config, PARENT)
        finally:
            manager.dispose()
    assert (version(at_parent), fence_columns(at_parent)) == (REVISION, set(COLUMNS))


def test_a_setter_queued_behind_the_downgrade_finds_no_column_instead_of_a_lost_hold(
    at_parent: Engine, alembic_config: Config
) -> None:
    """The other commit order: the downgrade owns the Worker lock first, the setter arrives afterwards.

    A reader keeps the downgrade waiting for its lock; the setter queues behind the downgrade's pending request. When the
    downgrade commits, the setter must fail on the dropped column, never succeed against a table that lost the fence.
    """
    command.upgrade(alembic_config, REVISION)
    worker_id = seeded_worker(at_parent)
    reader = at_parent.connect()
    reading = reader.begin()
    setter = at_parent.connect()
    try:
        reader.execute(text("SELECT count(*) FROM workers"))
        downgrade, downgraded = started(lambda: command.downgrade(alembic_config, PARENT))
        blocked(at_parent)
        queued, outcome = started(lambda: setter.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one())
        time.sleep(1.0)
        assert queued.is_alive(), "the setter must queue behind the pending downgrade lock"
        reading.rollback()
        downgrade.join(30)
        queued.join(30)
    finally:
        if reading.is_active:
            reading.rollback()
        reader.close()
        setter.close()

    assert downgraded == [None], downgraded
    assert isinstance(outcome[0], (DBAPIError, ProgrammingError)), outcome
    assert (version(at_parent), fence_columns(at_parent)) == (PARENT, set())


def test_downgrade_gives_up_on_a_lock_without_a_partial_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(alembic_config, REVISION)
    short_lock_wait(monkeypatch, test_database)

    with reading_workers(at_parent), pytest.raises(OperationalError, match="lock timeout"):
        command.downgrade(alembic_config, PARENT)

    assert (version(at_parent), fence_columns(at_parent)) == (REVISION, set(COLUMNS))


def test_downgrade_under_a_snapshot_isolation_session_is_refused(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fixed snapshot would hide a hold set while the downgrade waits for its table lock."""
    command.upgrade(alembic_config, REVISION)
    monkeypatch.setenv(
        "GPU_MARKETPLACE_DATABASE_URL",
        make_url(test_database.url)
        .update_query_dict({"options": "-c default_transaction_isolation=serializable"})
        .render_as_string(hide_password=False),
    )

    with pytest.raises(RuntimeError, match="READ COMMITTED"):
        command.downgrade(alembic_config, PARENT)

    assert (version(at_parent), fence_columns(at_parent)) == (REVISION, set(COLUMNS))


def test_a_later_unapproved_head_is_refused(at_parent: Engine, alembic_config: Config, tmp_path: Path) -> None:
    scripts = tmp_path / "migrations"
    shutil.copytree(BACKEND_ROOT / "migrations", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "versions" / "9999_unapproved.py").write_text(
        f'revision = "9999_unapproved"\ndown_revision = "{REVISION}"\n'
        "branch_labels = None\ndepends_on = None\n\n\ndef upgrade() -> None:\n    pass\n\n\n"
        "def downgrade() -> None:\n    pass\n",
        encoding="utf-8",
    )
    forked = Config(str(BACKEND_ROOT / "alembic.ini"))
    forked.set_main_option("script_location", str(scripts))

    with pytest.raises(RuntimeError, match="head"):
        command.upgrade(forked, REVISION)

    assert version(at_parent) == PARENT
