"""Phase 2B rollout readiness probe (P2B-MIG-05) on real PostgreSQL, pinned to ``0007_phase2b_r2_grants``.

Every half-applied or drifted rollout must be reported as not ready, and the probe must only read. Only the
disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. Role and database
privileges are cluster-wide, so every test that changes one restores it before it ends.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url

from conftest import reset_schema
from db_safety import TestDatabase
from gpu_marketplace.common.db_roles import bootstrap_roles
from gpu_marketplace.common.rollout_readiness import (
    PHASE2_ROLLOUT_REVISION,
    RolloutReadiness,
    probe_phase2_rollout,
)
from role_credentials import restored_login_role_credentials

PHASE1_HEAD = "0005_listing_d7"
R1_REVISION = "0006_phase2b_schema"
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"

# (table, trigger, function, event) of every guard the rollout depends on.
GUARDS = (
    ("jobs", "trg_jobs_guard_update", "fn_jobs_guard_update", "UPDATE"),
    ("jobs", "trg_jobs_guard_delete", "fn_jobs_guard_delete", "DELETE"),
    ("gpu_listings", "trg_gpu_listings_guard_update", "fn_gpu_listings_guard_update", "UPDATE"),
    ("allocations", "trg_allocations_guard_update", "fn_allocations_guard_update", "UPDATE"),
    ("result_inbox", "trg_result_inbox_guard_update", "fn_result_inbox_guard_update", "UPDATE"),
)


@pytest.fixture
def script(alembic_config: Config) -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config)


@pytest.fixture
def empty(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


@pytest.fixture
def rolled_out(empty: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, PHASE2_ROLLOUT_REVISION)
    return empty


def run(engine: Engine, *statements: str) -> None:
    with engine.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


@contextmanager
def changed(engine: Engine, apply: str, restore: str) -> Iterator[None]:
    """Change a cluster-wide object that a schema reset does not undo, and put it back."""
    run(engine, apply)
    try:
        yield
    finally:
        run(engine, restore)


def blocked_with(report: RolloutReadiness, fragment: str) -> None:
    assert not report.ready
    assert any(fragment in problem for problem in report.problems), report.problems


def catalog_snapshot(engine: Engine) -> list[tuple[object, ...]]:
    """Everything a repair could touch: relations and their ACLs, triggers, functions, revision, database ACL."""
    queries = (
        "SELECT 'relation', c.relname, c.relacl::text FROM pg_class c "
        "WHERE c.relnamespace = 'public'::regnamespace ORDER BY 2",
        "SELECT 'column', c.relname || '.' || a.attname, a.attacl::text FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0 ORDER BY 2",
        "SELECT 'trigger', t.tgname, t.tgenabled::text || pg_get_triggerdef(t.oid) FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal "
        "ORDER BY 2",
        "SELECT 'function', p.proname, pg_get_functiondef(p.oid) || coalesce(p.proacl::text, '') FROM pg_proc p "
        "WHERE p.pronamespace = 'public'::regnamespace ORDER BY 2",
        "SELECT 'revision', version_num, '' FROM public.alembic_version ORDER BY 2",
        "SELECT 'database', datname, datacl::text FROM pg_database WHERE datname = current_database()",
        "SELECT 'schema', nspname, nspacl::text FROM pg_namespace WHERE nspname = 'public'",
    )
    with engine.connect() as connection:
        return [tuple(row) for query in queries for row in connection.execute(text(query))]


# ---------------------------------------------------------------------------------------------- rollout state


def test_the_complete_r2_rollout_is_ready(rolled_out: Engine, script: ScriptDirectory) -> None:
    report = probe_phase2_rollout(rolled_out, script)

    assert report.problems == ()
    assert report.ready


def test_a_database_without_any_migration_blocks(empty: Engine, script: ScriptDirectory) -> None:
    report = probe_phase2_rollout(empty, script)

    blocked_with(report, "revision: public.alembic_version does not exist")
    blocked_with(report, "schema: table public.allocations is missing")
    blocked_with(report, "privileges: not evaluated")


def test_the_phase1_head_blocks_and_names_the_missing_tables(
    empty: Engine, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.upgrade(alembic_config, PHASE1_HEAD)

    report = probe_phase2_rollout(empty, script)

    blocked_with(report, f"found ['{PHASE1_HEAD}']")
    for table in ("execution_attempts", "allocations", "execution_outbox", "result_inbox"):
        blocked_with(report, f"schema: table public.{table} is missing")


def test_r1_without_r2_blocks_on_revision_privileges_and_triggers(
    empty: Engine, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.upgrade(alembic_config, R1_REVISION)

    report = probe_phase2_rollout(empty, script)

    blocked_with(report, f"found ['{R1_REVISION}']")
    blocked_with(report, "gpm_manager_rw lacks")
    blocked_with(report, "trigger: trg_allocations_guard_update on public.allocations is missing")
    blocked_with(report, "trigger: trg_result_inbox_guard_update on public.result_inbox is missing")


def test_a_stamped_revision_does_not_make_r1_ready(
    empty: Engine, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.upgrade(alembic_config, R1_REVISION)
    command.stamp(alembic_config, PHASE2_ROLLOUT_REVISION)

    report = probe_phase2_rollout(empty, script)

    assert not any(problem.startswith("revision:") for problem in report.problems), report.problems
    blocked_with(report, "gpm_manager_rw lacks")
    blocked_with(report, "trg_allocations_guard_update on public.allocations is missing")


def test_downgrading_r2_blocks_and_upgrading_again_is_ready(
    rolled_out: Engine, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.downgrade(alembic_config, R1_REVISION)
    assert not probe_phase2_rollout(rolled_out, script).ready

    command.upgrade(alembic_config, PHASE2_ROLLOUT_REVISION)
    assert probe_phase2_rollout(rolled_out, script).problems == ()


@pytest.mark.parametrize(
    ("statement", "found"),
    (
        ("DELETE FROM public.alembic_version", "found []"),
        ("UPDATE public.alembic_version SET version_num = '9999_later'", "found ['9999_later']"),
        ("INSERT INTO public.alembic_version VALUES ('9999_second')", f"found ['{PHASE2_ROLLOUT_REVISION}', '9999_second']"),
    ),
)
def test_any_other_revision_record_blocks(
    rolled_out: Engine, script: ScriptDirectory, statement: str, found: str
) -> None:
    run(rolled_out, statement)

    blocked_with(probe_phase2_rollout(rolled_out, script), found)


@pytest.mark.parametrize("table", ("job_reputation_contributions", "simulation_references"))
def test_a_table_dropped_after_the_rollout_blocks(rolled_out: Engine, script: ScriptDirectory, table: str) -> None:
    run(rolled_out, f"DROP TABLE public.{table} CASCADE")

    report = probe_phase2_rollout(rolled_out, script)

    blocked_with(report, f"schema: table public.{table} is missing")
    blocked_with(report, "privileges: not evaluated")


# ---------------------------------------------------------------------------------------------- privilege drift


@pytest.mark.parametrize(
    ("statement", "finding"),
    (
        (
            f"REVOKE UPDATE (allocated_gpu_count) ON public.gpu_listings FROM {MANAGER_GROUP}",
            "gpm_manager_rw lacks UPDATE on gpu_listings(allocated_gpu_count)",
        ),
        (
            f"REVOKE SELECT (key_id) ON public.worker_public_keys FROM {API_GROUP}",
            "gpm_api_rw lacks SELECT on worker_public_keys(key_id)",
        ),
        (f"GRANT DELETE ON public.jobs TO {MANAGER_GROUP}", "gpm_manager_rw has DELETE on table jobs"),
        (
            f"GRANT SELECT (original_envelope_raw) ON public.result_inbox TO {API_GROUP}",
            "gpm_api_rw has unexpected SELECT on result_inbox(original_envelope_raw)",
        ),
        (
            f"GRANT UPDATE (envelope_sha256) ON public.result_inbox TO {MANAGER_GROUP}",
            "gpm_manager_rw has unexpected UPDATE on result_inbox(envelope_sha256)",
        ),
        ("GRANT SELECT ON public.signed_results TO PUBLIC", "to PUBLIC on signed_results"),
        (f"GRANT SELECT ON public.allocations TO {MANAGER_LOGIN}", "to gpm_manager_app on allocations"),
        (
            f"GRANT SELECT ON public.allocations TO {MANAGER_GROUP} WITH GRANT OPTION",
            "with grant option to gpm_manager_rw on allocations",
        ),
        (f"GRANT CREATE ON SCHEMA public TO {API_GROUP}", "gpm_api_rw has CREATE on schema public"),
        (f"REVOKE USAGE ON SCHEMA public FROM {MANAGER_GROUP}", "gpm_manager_rw has no explicit USAGE on schema public"),
    ),
)
def test_privilege_drift_blocks(rolled_out: Engine, script: ScriptDirectory, statement: str, finding: str) -> None:
    run(rolled_out, statement)

    blocked_with(probe_phase2_rollout(rolled_out, script), finding)


@pytest.mark.parametrize(
    ("apply", "restore", "finding"),
    (
        (
            "GRANT TEMPORARY ON DATABASE {database} TO " + MANAGER_GROUP,
            "REVOKE TEMPORARY ON DATABASE {database} FROM " + MANAGER_GROUP,
            "gpm_manager_rw has TEMPORARY on this database",
        ),
        (
            "REVOKE CONNECT ON DATABASE {database} FROM " + API_GROUP,
            "GRANT CONNECT ON DATABASE {database} TO " + API_GROUP,
            "gpm_api_rw has no explicit CONNECT on this database",
        ),
    ),
)
def test_database_privilege_drift_blocks(
    rolled_out: Engine, test_database: TestDatabase, script: ScriptDirectory, apply: str, restore: str, finding: str
) -> None:
    names = {"database": test_database.database}
    with changed(rolled_out, apply.format(**names), restore.format(**names)):
        blocked_with(probe_phase2_rollout(rolled_out, script), finding)

    assert probe_phase2_rollout(rolled_out, script).problems == ()


def test_an_unexpected_role_member_blocks(rolled_out: Engine, script: ScriptDirectory) -> None:
    stranger = f"gpm_t{secrets.token_hex(6)}"
    run(rolled_out, f"CREATE ROLE {stranger} NOLOGIN")
    try:
        with changed(rolled_out, f"GRANT {MANAGER_GROUP} TO {stranger}", f"REVOKE {MANAGER_GROUP} FROM {stranger}"):
            blocked_with(probe_phase2_rollout(rolled_out, script), f"roles: {MANAGER_GROUP}: unexpected member(s)")
    finally:
        run(rolled_out, f"DROP ROLE {stranger}")


def test_a_runtime_role_with_an_extra_attribute_blocks(rolled_out: Engine, script: ScriptDirectory) -> None:
    with changed(rolled_out, f"ALTER ROLE {MANAGER_LOGIN} CREATEDB", f"ALTER ROLE {MANAGER_LOGIN} NOCREATEDB"):
        blocked_with(probe_phase2_rollout(rolled_out, script), f"roles: {MANAGER_LOGIN}: CREATEDB is set")


def test_a_missing_runtime_role_blocks_without_crashing(rolled_out: Engine, script: ScriptDirectory) -> None:
    parked = f"gpm_t{secrets.token_hex(6)}"
    with changed(
        rolled_out, f"ALTER ROLE {MANAGER_LOGIN} RENAME TO {parked}", f"ALTER ROLE {parked} RENAME TO {MANAGER_LOGIN}"
    ):
        report = probe_phase2_rollout(rolled_out, script)

    blocked_with(report, f"roles: {MANAGER_LOGIN} does not exist")
    blocked_with(report, "privileges: not evaluated")


# ---------------------------------------------------------------------------------------------- trigger drift


@pytest.mark.parametrize(("table", "trigger", "function", "operation"), GUARDS, ids=[guard[1] for guard in GUARDS])
@pytest.mark.parametrize("change", ("drop", "disable"))
def test_every_mandatory_guard_must_exist_and_be_enabled(
    rolled_out: Engine, script: ScriptDirectory, table: str, trigger: str, function: str, operation: str, change: str
) -> None:
    if change == "drop":
        run(rolled_out, f"DROP TRIGGER {trigger} ON public.{table}")
        expected = f"trigger: {trigger} on public.{table} is missing"
    else:
        run(rolled_out, f"ALTER TABLE public.{table} DISABLE TRIGGER {trigger}")
        expected = f"trigger: {trigger} on public.{table} is not enabled for ordinary sessions"

    report = probe_phase2_rollout(rolled_out, script)

    blocked_with(report, expected)
    assert len(report.problems) == 1, report.problems


def recreate(when: str, tail: str = "FOR EACH ROW", condition: str = "", target: str | None = None) -> tuple[str, ...]:
    function = target or "public.fn_allocations_guard_update"
    return (
        "DROP TRIGGER trg_allocations_guard_update ON public.allocations",
        f"CREATE TRIGGER trg_allocations_guard_update {when} ON public.allocations {tail} {condition} "
        f"EXECUTE FUNCTION {function}()",
    )


NOOP_FUNCTION = (
    "CREATE FUNCTION public.fn_t_noop() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog "
    "AS $noop$ BEGIN RETURN NEW; END; $noop$"
)


@pytest.mark.parametrize(
    ("statements", "finding"),
    (
        (("ALTER TABLE public.allocations ENABLE REPLICA TRIGGER trg_allocations_guard_update",), "not enabled for ordinary"),
        (recreate("AFTER UPDATE"), "is not BEFORE UPDATE FOR EACH ROW"),
        (recreate("BEFORE INSERT"), "is not BEFORE UPDATE FOR EACH ROW"),
        (recreate("BEFORE UPDATE", tail="FOR EACH STATEMENT"), "is not BEFORE UPDATE FOR EACH ROW"),
        (recreate("BEFORE UPDATE", condition="WHEN (false)"), "has a WHEN condition"),
        (recreate("BEFORE UPDATE OF gpu_count"), "is limited to some columns"),
        ((NOOP_FUNCTION, *recreate("BEFORE UPDATE", target="public.fn_t_noop")), "does not execute public.fn_allocations"),
        (("ALTER FUNCTION public.fn_allocations_guard_update() SECURITY DEFINER",), "is SECURITY DEFINER"),
        (("ALTER FUNCTION public.fn_allocations_guard_update() RESET search_path",), "does not pin search_path"),
        (
            ("GRANT EXECUTE ON FUNCTION public.fn_allocations_guard_update() TO PUBLIC",),
            "is executable by PUBLIC",
        ),
    ),
    ids=(
        "replica-only",
        "after",
        "wrong-event",
        "statement-level",
        "when-condition",
        "column-list",
        "other-function",
        "security-definer",
        "search-path",
        "public-execute",
    ),
)
def test_a_weakened_guard_blocks(
    rolled_out: Engine, script: ScriptDirectory, statements: tuple[str, ...], finding: str
) -> None:
    run(rolled_out, *statements)

    report = probe_phase2_rollout(rolled_out, script)

    blocked_with(report, finding)
    assert all("trg_allocations_guard_update" in problem for problem in report.problems), report.problems


def test_an_always_enabled_guard_stays_ready(rolled_out: Engine, script: ScriptDirectory) -> None:
    run(rolled_out, "ALTER TABLE public.allocations ENABLE ALWAYS TRIGGER trg_allocations_guard_update")

    assert probe_phase2_rollout(rolled_out, script).problems == ()


def test_a_session_that_skips_ordinary_triggers_blocks(
    rolled_out: Engine, test_database: TestDatabase, script: ScriptDirectory
) -> None:
    engine = create_engine(test_database.url, connect_args={"options": "-c session_replication_role=replica"})
    try:
        report = probe_phase2_rollout(engine, script)
    finally:
        engine.dispose()

    blocked_with(report, "trigger: session_replication_role is 'replica'")


# ---------------------------------------------------------------------------------------------- read only


@pytest.mark.parametrize("drifted", (False, True), ids=("ready", "drifted"))
def test_the_probe_only_reads_and_repairs_nothing(rolled_out: Engine, script: ScriptDirectory, drifted: bool) -> None:
    if drifted:
        run(
            rolled_out,
            f"REVOKE UPDATE (state) ON public.allocations FROM {MANAGER_GROUP}",
            "ALTER TABLE public.result_inbox DISABLE TRIGGER trg_result_inbox_guard_update",
        )
    before = catalog_snapshot(rolled_out)
    statements: list[str] = []
    commits: list[bool] = []

    def record(conn, cursor, statement, parameters, context, executemany) -> None:  # type: ignore[no-untyped-def]
        statements.append(statement.lstrip())

    def committed(conn) -> None:  # type: ignore[no-untyped-def]
        commits.append(True)

    event.listen(rolled_out, "before_cursor_execute", record)
    event.listen(rolled_out, "commit", committed)
    try:
        report = probe_phase2_rollout(rolled_out, script)
    finally:
        event.remove(rolled_out, "before_cursor_execute", record)
        event.remove(rolled_out, "commit", committed)

    assert report.ready is not drifted
    assert statements[0] == "SET TRANSACTION READ ONLY"
    assert all(statement.startswith(("SELECT", "WITH")) for statement in statements[1:]), statements
    assert commits == []
    assert catalog_snapshot(rolled_out) == before


@pytest.mark.parametrize("isolation", ("READ COMMITTED", "AUTOCOMMIT"))
def test_the_database_refuses_a_write_from_inside_the_probe(
    rolled_out: Engine, test_database: TestDatabase, script: ScriptDirectory, tmp_path: Path, isolation: str
) -> None:
    """A stand-in revision whose self-check tries to write: the read-only transaction must stop it."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "writes.py").write_text(
        "import sqlalchemy as sa\n"
        f"revision = {PHASE2_ROLLOUT_REVISION!r}\n"
        "down_revision = None\n"
        "PHASE1_API_GRANTS = ()\n"
        "R2_GRANTS = ()\n"
        "RUNTIME_ROLES = ()\n"
        "def run_privilege_check(bind):\n"
        "    bind.execute(sa.text('CREATE TABLE public.t_probe_write (id integer)'))\n",
        encoding="utf-8",
    )
    engine = create_engine(test_database.url, isolation_level=isolation)
    try:
        report = probe_phase2_rollout(engine, ScriptDirectory(str(tmp_path)))
    finally:
        engine.dispose()

    blocked_with(report, "database: readiness check failed (InternalError)")
    with rolled_out.connect() as connection:
        assert connection.execute(text("SELECT to_regclass('public.t_probe_write')")).scalar_one() is None


# ---------------------------------------------------------------------------------------------- runtime identity


@pytest.mark.parametrize("login", (API_LOGIN, MANAGER_LOGIN))
def test_a_runtime_login_cannot_prove_the_revision_so_it_stays_blocked(
    rolled_out: Engine, test_database: TestDatabase, script: ScriptDirectory, login: str
) -> None:
    """No runtime role may read ``alembic_version`` (the approved matrix). Every catalog check still passes."""
    password = secrets.token_hex(16)
    with restored_login_role_credentials(rolled_out):
        with rolled_out.begin() as connection:
            bootstrap_roles(connection, password, password, rotate_password=True)
        engine = create_engine(make_url(test_database.url).set(username=login, password=password))
        try:
            report = probe_phase2_rollout(engine, script)
        finally:
            engine.dispose()

    assert report.problems == (
        f"revision: public.alembic_version is not readable by {login}; the applied revision is unverified",
    )
