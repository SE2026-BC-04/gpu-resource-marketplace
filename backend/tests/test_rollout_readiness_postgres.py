"""Phase 2B rollout readiness probe (P2B-MIG-05) on real PostgreSQL, run as the native Manager login.

Every half-applied or drifted rollout must be reported as not ready, and the probe must only read. Drift is applied
by the owner; the probe always connects as ``gpm_manager_app``. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN. Role, database and parameter settings are cluster-wide,
so every test that changes one restores it before it ends.
"""

from __future__ import annotations

import asyncio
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
from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.db_roles import bootstrap_roles
from gpu_marketplace.common.rollout_readiness import (
    GRANT_DELTA_REVISION,
    PHASE2_ROLLOUT_REVISION,
    WIDENED_CHECK_REVISION,
    ProbeBudgets,
    Problem,
    ProblemCode,
    RolloutReadiness,
    create_probe_engine,
    probe_phase2_rollout,
)
from role_credentials import restored_login_role_credentials
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceLane,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation, RolloutNotReady

PHASE1_HEAD = "0005_listing_d7"
R1_REVISION = "0006_phase2b_schema"
R2_REVISION = "0007_phase2b_r2_grants"
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"
# Explicit test values; production budgets are not decided (PENDING_PARAMS).
BUDGETS = ProbeBudgets(
    connect_timeout_seconds=5, pool_timeout_seconds=1, statement_timeout_ms=10_000, lock_timeout_ms=5_000
)

# (table, trigger, function, event) of every guard the rollout depends on.
OTHER_IDENTITIES = (
    ProblemCode.PROVISIONING_PRIVILEGES,
    ProblemCode.RECOVERY_PRIVILEGES,
    ProblemCode.PURGE_PRIVILEGES,
)
GUARDS = (
    ("jobs", "trg_jobs_guard_update", "fn_jobs_guard_update", "UPDATE"),
    ("jobs", "trg_jobs_guard_delete", "fn_jobs_guard_delete", "DELETE"),
    ("workers", "trg_workers_security_hold_guard", "fn_workers_security_hold_guard", "INSERT_UPDATE"),
    ("gpu_listings", "trg_gpu_listings_guard_update", "fn_gpu_listings_guard_update", "UPDATE"),
    ("gpu_listings", "trg_gpu_listings_refuse_purge", "fn_gpu_listings_refuse_purge", "UPDATE"),
    ("allocations", "trg_allocations_guard_update", "fn_allocations_guard_update", "UPDATE"),
    ("result_inbox", "trg_result_inbox_guard_update", "fn_result_inbox_guard_update", "UPDATE"),
    ("execution_attempts", "trg_execution_attempts_guard_update", "fn_execution_attempts_guard_update", "UPDATE"),
    ("execution_attempts", "trg_execution_attempts_settlement_closure", "fn_settlement_closure_guard", "UPDATE"),
    ("jobs", "trg_jobs_settlement_effect", "fn_settlement_effect_guard", "UPDATE"),
    ("allocations", "trg_allocations_settlement_effect", "fn_settlement_effect_guard", "UPDATE"),
    ("result_inbox", "trg_result_inbox_settlement_effect", "fn_settlement_effect_guard", "UPDATE"),
    ("signed_results", "trg_signed_results_settlement_effect", "fn_settlement_effect_guard", "INSERT"),
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_settlement_effect",
        "fn_settlement_effect_guard",
        "INSERT",
    ),
)


@pytest.fixture
def script(alembic_config: Config) -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config)


@pytest.fixture
def owner(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


class Logins:
    """Opens probe engines for the runtime logins with one generated password."""

    def __init__(self, target: TestDatabase, password: str) -> None:
        self._target = target
        self._password = password
        self._engines: list[Engine] = []

    def url(self, login: str) -> str:
        url = make_url(self._target.url).set(username=login, password=self._password)
        return url.render_as_string(hide_password=False)

    def engine(self, login: str = MANAGER_LOGIN, budgets: ProbeBudgets = BUDGETS) -> Engine:
        engine = create_probe_engine(self.url(login), budgets)
        self._engines.append(engine)
        return engine

    def track(self, engine: Engine) -> Engine:
        self._engines.append(engine)
        return engine

    def dispose(self) -> None:
        for engine in self._engines:
            engine.dispose()


@pytest.fixture
def logins(owner: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Logins]:
    command.upgrade(alembic_config, PHASE1_HEAD)
    password = secrets.token_hex(16)
    with restored_login_role_credentials(owner):
        with owner.begin() as connection:
            bootstrap_roles(connection, password, password, rotate_password=True)
        opened = Logins(test_database, password)
        try:
            yield opened
        finally:
            opened.dispose()


@pytest.fixture
def rolled_out(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, PHASE2_ROLLOUT_REVISION)
    return owner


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


def probe(logins: Logins, script: ScriptDirectory, budgets: ProbeBudgets = BUDGETS) -> RolloutReadiness:
    # A fresh engine, so that role and database settings apply to the session that is probed.
    return probe_phase2_rollout(logins.engine(budgets=budgets), script, budgets)


def blocked_with(report: RolloutReadiness, code: ProblemCode, subject: str | None = None) -> None:
    assert not report.ready
    assert Problem(code, subject) in report.problems, report.describe()


def catalog_snapshot(engine: Engine) -> list[tuple[object, ...]]:
    """Everything a repair could touch: relations and their ACLs, triggers, functions, revision, database ACL."""
    queries = (
        "SELECT 'relation', c.relname, c.relacl::text FROM pg_class c "
        "WHERE c.relnamespace = 'public'::regnamespace ORDER BY 2",
        "SELECT 'column', c.relname || '.' || a.attname, a.attacl::text FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 2",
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


def test_the_complete_rollout_is_ready_for_the_native_manager(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    report = probe(logins, script)

    assert report.problems == ()
    assert report.ready


def test_a_database_without_any_migration_blocks(owner: Engine, logins: Logins, script: ScriptDirectory) -> None:
    reset_schema(owner, logins._target)
    run(owner, f"GRANT USAGE ON SCHEMA public TO {MANAGER_GROUP}")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.REVISION_TABLE_MISSING)
    blocked_with(report, ProblemCode.TABLE_MISSING, "allocations")
    assert report.omitted or Problem(ProblemCode.PRIVILEGES_NOT_EVALUATED) in report.problems


@pytest.mark.parametrize("revision", (PHASE1_HEAD, R1_REVISION, R2_REVISION))
def test_an_earlier_revision_blocks(
    owner: Engine, logins: Logins, alembic_config: Config, script: ScriptDirectory, revision: str
) -> None:
    command.upgrade(alembic_config, revision)

    blocked_with(probe(logins, script), ProblemCode.REVISION_UNREADABLE)


def test_a_stamped_revision_does_not_make_r1_ready(
    owner: Engine, logins: Logins, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.upgrade(alembic_config, R1_REVISION)
    command.stamp(alembic_config, PHASE2_ROLLOUT_REVISION)
    run(owner, f"GRANT SELECT (version_num) ON public.alembic_version TO {MANAGER_GROUP}")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.PRIVILEGE_MATRIX)
    blocked_with(report, ProblemCode.GUARD_MISSING, "trg_allocations_guard_update")


def test_downgrading_blocks_and_upgrading_again_is_ready(
    rolled_out: Engine, logins: Logins, alembic_config: Config, script: ScriptDirectory
) -> None:
    command.downgrade(alembic_config, R2_REVISION)
    assert not probe(logins, script).ready

    logins.dispose()  # the fence revision refuses while a Manager writer is connected
    command.upgrade(alembic_config, PHASE2_ROLLOUT_REVISION)
    assert probe(logins, script).problems == ()


@pytest.mark.parametrize(
    "statement",
    (
        "DELETE FROM public.alembic_version",
        f"UPDATE public.alembic_version SET version_num = '{R2_REVISION}'",
        "UPDATE public.alembic_version SET version_num = '9999_later'",
        "INSERT INTO public.alembic_version VALUES ('9999_second')",
    ),
    ids=("missing", "earlier", "later", "extra"),
)
def test_any_other_revision_record_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.REVISION_MISMATCH),)


@pytest.mark.parametrize("table", ("job_reputation_contributions", "simulation_references"))
def test_a_table_dropped_after_the_rollout_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, table: str
) -> None:
    run(rolled_out, f"DROP TABLE public.{table} CASCADE")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.TABLE_MISSING, table)
    blocked_with(report, ProblemCode.PRIVILEGES_NOT_EVALUATED)


def test_an_unsupported_server_version_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readiness, "SUPPORTED_SERVER_MAJOR", 15)

    blocked_with(probe(logins, script), ProblemCode.UNSUPPORTED_SERVER)


# ---------------------------------------------------------------------------------------------- identity and session


def test_the_owner_connection_is_not_accepted_as_the_manager(
    rolled_out: Engine, logins: Logins, test_database: TestDatabase, script: ScriptDirectory
) -> None:
    engine = logins.track(create_probe_engine(test_database.url, BUDGETS))

    report = probe_phase2_rollout(engine, script, BUDGETS)

    assert report.problems == (Problem(ProblemCode.IDENTITY),)


def test_the_api_login_is_not_accepted(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    report = probe_phase2_rollout(logins.engine(API_LOGIN), script, BUDGETS)

    blocked_with(report, ProblemCode.IDENTITY)
    blocked_with(report, ProblemCode.REVISION_UNREADABLE)


def test_a_manager_session_that_switched_role_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN), connect_args={"options": f"-c role={MANAGER_GROUP}"}))

    blocked_with(probe_phase2_rollout(engine, script, BUDGETS), ProblemCode.IDENTITY)


@pytest.mark.parametrize("target", (f"ROLE {MANAGER_LOGIN}", "DATABASE"), ids=("role", "database"))
def test_an_override_that_skips_ordinary_triggers_blocks(
    rolled_out: Engine, logins: Logins, test_database: TestDatabase, script: ScriptDirectory, target: str
) -> None:
    name = f"DATABASE {test_database.database}" if target == "DATABASE" else target
    with changed(
        rolled_out, f"ALTER {name} SET session_replication_role = 'replica'", f"ALTER {name} RESET session_replication_role"
    ):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.SESSION_REPLICATION_ROLE)
    blocked_with(report, ProblemCode.REPLICATION_OVERRIDE)
    assert probe(logins, script).problems == ()


@pytest.mark.parametrize(
    ("apply", "restore"),
    (
        (
            f"ALTER ROLE {API_LOGIN} SET session_replication_role = 'replica'",
            f"ALTER ROLE {API_LOGIN} RESET session_replication_role",
        ),
        (
            f"GRANT SET ON PARAMETER session_replication_role TO {MANAGER_GROUP}",
            f"REVOKE SET ON PARAMETER session_replication_role FROM {MANAGER_GROUP}",
        ),
    ),
    ids=("other-runtime-role", "set-parameter-privilege"),
)
def test_a_way_for_a_runtime_role_to_skip_guards_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, apply: str, restore: str
) -> None:
    with changed(rolled_out, apply, restore):
        report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.REPLICATION_OVERRIDE),)


# ---------------------------------------------------------------------------------------------- privilege drift


@pytest.mark.parametrize(
    "statement",
    (
        f"REVOKE UPDATE (allocated_gpu_count) ON public.gpu_listings FROM {MANAGER_GROUP}",
        f"REVOKE SELECT (key_id) ON public.worker_public_keys FROM {API_GROUP}",
        f"GRANT DELETE ON public.jobs TO {MANAGER_GROUP}",
        f"GRANT SELECT (original_envelope_raw) ON public.result_inbox TO {API_GROUP}",
        f"GRANT UPDATE (envelope_sha256) ON public.result_inbox TO {MANAGER_GROUP}",
        "GRANT SELECT ON public.signed_results TO PUBLIC",
        f"GRANT SELECT ON public.allocations TO {MANAGER_LOGIN}",
        f"GRANT SELECT ON public.allocations TO {MANAGER_GROUP} WITH GRANT OPTION",
        f"GRANT CREATE ON SCHEMA public TO {API_GROUP}",
        f"GRANT SELECT ON public.alembic_version TO {MANAGER_GROUP}",
        f"GRANT SELECT (version_num) ON public.alembic_version TO {API_GROUP}",
        f"GRANT UPDATE (version_num) ON public.alembic_version TO {MANAGER_GROUP}",
    ),
)
def test_privilege_drift_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    # What PUBLIC holds, the provisioning identity, the recovery roles and the purge roles hold too.
    also = (
        tuple(map(Problem, OTHER_IDENTITIES))
        if statement.endswith("TO PUBLIC")
        else ()
    )
    assert report.problems == (Problem(ProblemCode.PRIVILEGE_MATRIX), *also)


def test_losing_the_metadata_grant_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(rolled_out, f"REVOKE SELECT (version_num) ON public.alembic_version FROM {MANAGER_GROUP}")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.REVISION_UNREADABLE)
    blocked_with(report, ProblemCode.PRIVILEGE_MATRIX)


def test_every_column_entry_covering_its_table_blocks_when_held_on_the_whole_table(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    """Where an entry names every column of its table, a per-column comparison cannot tell the two grants apart."""
    r2 = script.get_revision(R2_REVISION).module
    delta = script.get_revision(GRANT_DELTA_REVISION).module.METADATA_GRANTS
    matrix = r2.allowed(r2.PHASE1_API_GRANTS + r2.R2_GRANTS + delta)
    covering = []
    with rolled_out.connect() as connection:
        for (group, privilege, table), columns in sorted((k, v) for k, v in matrix.items() if v is not None):
            present = connection.execute(
                text(
                    "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = CAST(:table AS regclass) "
                    "AND a.attnum > 0 AND NOT a.attisdropped"
                ),
                {"table": f"public.{table}"},
            ).scalars()
            if set(present) == columns:
                covering.append((group, privilege, table, ", ".join(sorted(columns))))

    assert (MANAGER_GROUP, "SELECT", "alembic_version", "version_num") in covering
    assert len(covering) > 1, covering
    for group, privilege, table, columns in covering:
        run(rolled_out, f"GRANT {privilege} ON public.{table} TO {group}")
        report = probe(logins, script)
        assert report.problems == (Problem(ProblemCode.PRIVILEGE_MATRIX),), (group, privilege, table)
        # Revoking the table privilege also removes the column grants, so they are granted again.
        run(
            rolled_out,
            f"REVOKE {privilege} ON public.{table} FROM {group}",
            f"GRANT {privilege} ({columns}) ON public.{table} TO {group}",
        )
        assert probe(logins, script).problems == (), (group, privilege, table)


@pytest.mark.parametrize(
    ("apply", "restore"),
    (
        (
            "GRANT TEMPORARY ON DATABASE {database} TO " + MANAGER_GROUP,
            "REVOKE TEMPORARY ON DATABASE {database} FROM " + MANAGER_GROUP,
        ),
        (
            "REVOKE CONNECT ON DATABASE {database} FROM " + API_GROUP,
            "GRANT CONNECT ON DATABASE {database} TO " + API_GROUP,
        ),
    ),
)
def test_database_privilege_drift_blocks(
    rolled_out: Engine,
    logins: Logins,
    test_database: TestDatabase,
    script: ScriptDirectory,
    apply: str,
    restore: str,
) -> None:
    names = {"database": test_database.database}
    with changed(rolled_out, apply.format(**names), restore.format(**names)):
        assert probe(logins, script).problems == (Problem(ProblemCode.PRIVILEGE_MATRIX),)

    assert probe(logins, script).problems == ()


def test_an_unexpected_role_member_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    stranger = f"gpm_t{secrets.token_hex(6)}"
    run(rolled_out, f"CREATE ROLE {stranger} NOLOGIN")
    try:
        with changed(rolled_out, f"GRANT {MANAGER_GROUP} TO {stranger}", f"REVOKE {MANAGER_GROUP} FROM {stranger}"):
            report = probe(logins, script)
    finally:
        run(rolled_out, f"DROP ROLE {stranger}")

    blocked_with(report, ProblemCode.ROLE_DEFINITION, MANAGER_GROUP)
    assert stranger not in " ".join(report.describe()) + repr(report)


def test_a_runtime_role_with_an_extra_attribute_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    with changed(rolled_out, f"ALTER ROLE {MANAGER_LOGIN} CREATEDB", f"ALTER ROLE {MANAGER_LOGIN} NOCREATEDB"):
        blocked_with(probe(logins, script), ProblemCode.ROLE_DEFINITION, MANAGER_LOGIN)


def test_a_missing_runtime_role_blocks_without_crashing(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    parked = f"gpm_t{secrets.token_hex(6)}"
    with changed(rolled_out, f"ALTER ROLE {API_LOGIN} RENAME TO {parked}", f"ALTER ROLE {parked} RENAME TO {API_LOGIN}"):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.ROLE_MISSING, API_LOGIN)
    blocked_with(report, ProblemCode.PRIVILEGES_NOT_EVALUATED)


# ---------------------------------------------------------------------------------------------- guard drift


@pytest.mark.parametrize(("table", "trigger", "function", "operation"), GUARDS, ids=[guard[1] for guard in GUARDS])
@pytest.mark.parametrize("change", ("drop", "disable", "tamper"))
def test_every_mandatory_guard_must_exist_be_enabled_and_unchanged(
    rolled_out: Engine,
    logins: Logins,
    script: ScriptDirectory,
    table: str,
    trigger: str,
    function: str,
    operation: str,
    change: str,
) -> None:
    if change == "drop":
        run(rolled_out, f"DROP TRIGGER {trigger} ON public.{table}")
        code = ProblemCode.GUARD_MISSING
    elif change == "disable":
        run(rolled_out, f"ALTER TABLE public.{table} DISABLE TRIGGER {trigger}")
        code = ProblemCode.GUARD_DISABLED
    else:
        # Same name, language, security and configuration: only the body differs.
        returned = "OLD" if operation == "DELETE" else "NEW"
        run(
            rolled_out,
            f"CREATE OR REPLACE FUNCTION public.{function}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER "
            f"SET search_path = pg_catalog AS $t$ BEGIN RETURN {returned}; END; $t$",
        )
        code = ProblemCode.GUARD_FUNCTION_BODY

    report = probe(logins, script)

    # A shared function body is reported once for every trigger that calls it.
    subjects = [g[1] for g in GUARDS if g[2] == function] if change == "tamper" else [trigger]
    assert report.problems == tuple(Problem(code, subject) for subject in subjects)


@pytest.mark.parametrize("timing", ("NOT DEFERRABLE", "DEFERRABLE INITIALLY IMMEDIATE"))
def test_a_settlement_guard_that_is_not_checked_at_commit_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, timing: str
) -> None:
    run(
        rolled_out,
        "DROP TRIGGER trg_jobs_settlement_effect ON public.jobs",
        f"CREATE CONSTRAINT TRIGGER trg_jobs_settlement_effect AFTER UPDATE ON public.jobs {timing} "
        "FOR EACH ROW EXECUTE FUNCTION public.fn_settlement_effect_guard()",
    )

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.GUARD_SHAPE, "trg_jobs_settlement_effect"),)


def test_one_extra_character_in_a_guard_body_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    with rolled_out.begin() as connection:
        definition = connection.execute(
            text("SELECT pg_get_functiondef('public.fn_jobs_guard_update()'::regprocedure)")
        ).scalar_one()
        assert "BEGIN" in definition
        connection.exec_driver_sql(definition.replace("BEGIN", "BEGIN ", 1).replace("%", "%%"))

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.GUARD_FUNCTION_BODY, "trg_jobs_guard_update"),)


def recreate(when: str, tail: str = "FOR EACH ROW", condition: str = "", call: str | None = None) -> tuple[str, ...]:
    return (
        "DROP TRIGGER trg_allocations_guard_update ON public.allocations",
        f"CREATE TRIGGER trg_allocations_guard_update {when} ON public.allocations {tail} {condition} "
        f"EXECUTE FUNCTION {call or 'public.fn_allocations_guard_update()'}",
    )


NOOP_FUNCTION = (
    "CREATE FUNCTION public.fn_t_noop() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog "
    "AS $noop$ BEGIN RETURN NEW; END; $noop$"
)
# A function PUBLIC can call is itself a provisioning finding, so the test functions are closed to PUBLIC.
NOOP_CLOSED = "REVOKE ALL ON FUNCTION public.fn_t_noop() FROM PUBLIC"
ALTER_GUARD = "ALTER FUNCTION public.fn_allocations_guard_update() "


@pytest.mark.parametrize(
    ("statements", "code"),
    (
        (("ALTER TABLE public.allocations ENABLE REPLICA TRIGGER trg_allocations_guard_update",), "GUARD_DISABLED"),
        (recreate("AFTER UPDATE"), "GUARD_SHAPE"),
        (recreate("BEFORE INSERT"), "GUARD_SHAPE"),
        (recreate("BEFORE UPDATE", tail="FOR EACH STATEMENT"), "GUARD_SHAPE"),
        (recreate("BEFORE UPDATE", condition="WHEN (false)"), "GUARD_SHAPE"),
        (recreate("BEFORE UPDATE OF gpu_count"), "GUARD_SHAPE"),
        (recreate("BEFORE UPDATE", call="public.fn_allocations_guard_update('bypass')"), "GUARD_SHAPE"),
        ((NOOP_FUNCTION, NOOP_CLOSED, *recreate("BEFORE UPDATE", call="public.fn_t_noop()")), "GUARD_FUNCTION"),
        ((ALTER_GUARD + "SECURITY DEFINER",), "GUARD_FUNCTION_ATTRIBUTES"),
        ((ALTER_GUARD + "STABLE",), "GUARD_FUNCTION_ATTRIBUTES"),
        ((ALTER_GUARD + "STRICT",), "GUARD_FUNCTION_ATTRIBUTES"),
        ((ALTER_GUARD + "LEAKPROOF",), "GUARD_FUNCTION_ATTRIBUTES"),
        ((ALTER_GUARD + "RESET search_path",), "GUARD_FUNCTION_CONFIG"),
        ((ALTER_GUARD + "SET search_path = public, pg_catalog",), "GUARD_FUNCTION_CONFIG"),
        ((ALTER_GUARD + "SET session_replication_role = 'replica'",), "GUARD_FUNCTION_CONFIG"),
        (("GRANT EXECUTE ON FUNCTION public.fn_allocations_guard_update() TO PUBLIC",), "GUARD_FUNCTION_PUBLIC"),
    ),
    ids=(
        "replica-only",
        "after",
        "wrong-event",
        "statement-level",
        "when-condition",
        "column-list",
        "trigger-argument",
        "other-function",
        "security-definer",
        "stable",
        "strict",
        "leakproof",
        "no-search-path",
        "other-search-path",
        "extra-config",
        "public-execute",
    ),
)
def test_a_weakened_guard_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statements: tuple[str, ...], code: str
) -> None:
    run(rolled_out, *statements)

    report = probe(logins, script)

    # A guard function that PUBLIC can execute is also one the provisioning, recovery and purge identities can call.
    also = (
        tuple(map(Problem, OTHER_IDENTITIES))
        if code == "GUARD_FUNCTION_PUBLIC"
        else ()
    )
    assert report.problems == (Problem(ProblemCode[code], "trg_allocations_guard_update"), *also)


@pytest.mark.parametrize("table", ("jobs", "gpu_listings", "allocations", "result_inbox"))
def test_another_trigger_on_a_guarded_table_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, table: str
) -> None:
    run(
        rolled_out,
        NOOP_FUNCTION,
        NOOP_CLOSED,
        f"CREATE TRIGGER trg_zz_rewrite BEFORE UPDATE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.fn_t_noop()",
    )

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.UNEXPECTED_TRIGGER, table),)
    assert "trg_zz_rewrite" not in " ".join(report.describe()) + repr(report)


# ---------------------------------------------------------------------------------------------- provisioning identity

PROVISION_GROUP = "gpm_provision_rw"
PROVISION_LOGIN = "gpm_provision_app"


@contextmanager
def reserved_login(engine: Engine, *, member: bool = True, attributes: str = "") -> Iterator[None]:
    """The reserved login as an operator would create it; a role is cluster-wide, so it is always dropped again."""
    run(
        engine,
        f"CREATE ROLE {PROVISION_LOGIN} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "
        f"PASSWORD '{secrets.token_hex(16)}'",
        *([f"GRANT {PROVISION_GROUP} TO {PROVISION_LOGIN}"] if member else []),
        *([f"ALTER ROLE {PROVISION_LOGIN} {attributes}"] if attributes else []),
    )
    try:
        yield
    finally:
        run(engine, f"DROP OWNED BY {PROVISION_LOGIN}", f"DROP ROLE {PROVISION_LOGIN}")


def test_a_correctly_configured_active_login_is_ready(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    with reserved_login(rolled_out):
        report = probe(logins, script)

    assert report.problems == ()


def test_an_absent_reserved_login_is_not_a_problem_while_provisioning_is_disabled(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    assert run_query(rolled_out, f"SELECT count(*) FROM pg_roles WHERE rolname = '{PROVISION_LOGIN}'") == 0

    assert probe(logins, script).problems == ()


def run_query(engine: Engine, statement: str) -> object:
    with engine.connect() as connection:
        return connection.execute(text(statement)).scalar_one()


def test_a_missing_provisioning_group_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    parked = f"gpm_t{secrets.token_hex(4)}_parked"
    with changed(
        rolled_out, f"ALTER ROLE {PROVISION_GROUP} RENAME TO {parked}", f"ALTER ROLE {parked} RENAME TO {PROVISION_GROUP}"
    ):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.ROLE_MISSING, PROVISION_GROUP)


def test_a_stranger_in_the_provisioning_group_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    stranger = f"gpm_t{secrets.token_hex(4)}_stranger"
    with changed(
        rolled_out,
        f"CREATE ROLE {stranger} NOLOGIN; GRANT {PROVISION_GROUP} TO {stranger}",
        f"DROP ROLE {stranger}",
    ):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.ROLE_DEFINITION, PROVISION_GROUP)


@pytest.mark.parametrize(
    ("kwargs", "extra"),
    [
        ({"member": False}, ("lacks",)),
        ({"attributes": "CREATEDB"}, ()),
    ],
    ids=["not-a-member-of-the-group", "created-with-an-extra-attribute"],
)
def test_an_incorrectly_configured_active_login_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, kwargs: dict[str, object], extra: tuple[str, ...]
) -> None:
    with reserved_login(rolled_out, **kwargs):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.ROLE_DEFINITION, PROVISION_LOGIN)
    if extra:
        assert Problem(ProblemCode.PROVISIONING_PRIVILEGES) in report.problems, report.describe()


DB_REVOKE = "DO $$ BEGIN EXECUTE format('REVOKE CONNECT ON DATABASE %%I FROM " + PROVISION_GROUP + "', current_database()); END $$"
DB_GRANT = "DO $$ BEGIN EXECUTE format('GRANT CONNECT ON DATABASE %%I TO " + PROVISION_GROUP + "', current_database()); END $$"


@pytest.mark.parametrize(
    ("apply", "restore"),
    [
        (f"GRANT SELECT ON public.worker_public_keys TO {PROVISION_GROUP}", f"REVOKE SELECT ON public.worker_public_keys FROM {PROVISION_GROUP}"),
        (f"GRANT DELETE ON public.worker_public_keys TO {PROVISION_GROUP}", f"REVOKE DELETE ON public.worker_public_keys FROM {PROVISION_GROUP}"),
        (f"GRANT SELECT (id) ON public.workers TO {PROVISION_GROUP} WITH GRANT OPTION", f"GRANT SELECT (id) ON public.workers TO {PROVISION_GROUP}"),
        (f"GRANT CREATE ON SCHEMA public TO {PROVISION_GROUP}", f"REVOKE CREATE ON SCHEMA public FROM {PROVISION_GROUP}"),
        (f"GRANT SELECT ON public.users TO {PROVISION_GROUP}", f"REVOKE SELECT ON public.users FROM {PROVISION_GROUP}"),
        (f"REVOKE UPDATE (retired_at) ON public.worker_public_keys FROM {PROVISION_GROUP}", f"GRANT UPDATE (retired_at) ON public.worker_public_keys TO {PROVISION_GROUP}"),
        (f"REVOKE USAGE ON SCHEMA public FROM {PROVISION_GROUP}", f"GRANT USAGE ON SCHEMA public TO {PROVISION_GROUP}"),
        (DB_REVOKE, DB_GRANT),
        (f"GRANT SET ON PARAMETER work_mem TO {PROVISION_GROUP}", f"REVOKE SET ON PARAMETER work_mem FROM {PROVISION_GROUP}"),
    ],
    ids=[
        "table-wide-select", "delete", "grant-option", "schema-create", "other-table", "absent-required-grant",
        "schema-usage-not-explicit", "database-connect-not-explicit", "parameter-grant",
    ],
)
def test_material_privilege_drift_of_the_provisioning_group_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, apply: str, restore: str
) -> None:
    with changed(rolled_out, apply, restore):
        report = probe(logins, script)

    blocked_with(report, ProblemCode.PROVISIONING_PRIVILEGES)


def test_a_function_callable_through_public_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(rolled_out, "CREATE FUNCTION public.fn_t_open() RETURNS integer LANGUAGE sql AS 'SELECT 1'")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.PROVISIONING_PRIVILEGES)


def test_an_owned_relation_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(rolled_out, "CREATE TABLE public.t_owned (id integer)", f"ALTER TABLE public.t_owned OWNER TO {PROVISION_GROUP}")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.PROVISIONING_PRIVILEGES)


def test_a_direct_grant_to_the_active_login_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    with reserved_login(rolled_out):
        run(rolled_out, f"GRANT SELECT (id) ON public.users TO {PROVISION_LOGIN}")
        report = probe(logins, script)

    blocked_with(report, ProblemCode.PROVISIONING_PRIVILEGES)


def test_the_provisioning_inspection_reads_only(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    with reserved_login(rolled_out):
        before = catalog_snapshot(rolled_out)
        probe(logins, script)
        after = catalog_snapshot(rolled_out)

    assert before == after


# ---------------------------------------------------------------------------------------------- security hold fence

HOLD_COLUMNS = ("security_hold", "security_hold_at", "security_hold_version")
HOLD_CHECKS = ("ck_workers_security_hold_version", "ck_workers_security_hold_at", "ck_workers_security_hold_state")


@pytest.mark.parametrize("column", HOLD_COLUMNS)
def test_a_missing_hold_column_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory, column: str) -> None:
    run(rolled_out, f"ALTER TABLE public.workers DROP COLUMN {column} CASCADE")

    report = probe(logins, script)

    blocked_with(report, ProblemCode.HOLD_COLUMN_MISSING, column)


@pytest.mark.parametrize(
    ("statement", "column"),
    [
        ("ALTER TABLE public.workers ALTER COLUMN security_hold DROP NOT NULL", "security_hold"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold SET DEFAULT true", "security_hold"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold DROP DEFAULT", "security_hold"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_at SET NOT NULL", "security_hold_at"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_at SET DEFAULT now()", "security_hold_at"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_at TYPE timestamp without time zone", "security_hold_at"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_version DROP NOT NULL", "security_hold_version"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_version SET DEFAULT 1", "security_hold_version"),
        ("ALTER TABLE public.workers ALTER COLUMN security_hold_version TYPE integer", "security_hold_version"),
    ],
    ids=[
        "hold-nullable", "hold-default-true", "hold-no-default", "at-not-null", "at-default", "at-no-zone",
        "version-nullable", "version-default", "version-integer",
    ],
)
def test_a_hold_column_of_another_definition_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str, column: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    blocked_with(report, ProblemCode.HOLD_COLUMN_SHAPE, column)


@pytest.mark.parametrize("check", HOLD_CHECKS)
def test_a_missing_hold_check_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory, check: str) -> None:
    run(rolled_out, f"ALTER TABLE public.workers DROP CONSTRAINT {check}")

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.HOLD_CHECK_MISSING, check),)


@pytest.mark.parametrize(
    ("check", "replacement"),
    [
        ("ck_workers_security_hold_version", "CHECK (security_hold_version >= -1)"),
        ("ck_workers_security_hold_at", "CHECK (security_hold_version >= 0)"),
        ("ck_workers_security_hold_state", "CHECK (NOT security_hold OR security_hold_version > 0) NOT VALID"),
        ("ck_workers_security_hold_state", "CHECK (true)"),
    ],
    ids=["version-weaker", "at-other-expression", "state-not-validated", "state-always-true"],
)
def test_a_hold_check_of_another_definition_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, check: str, replacement: str
) -> None:
    run(
        rolled_out,
        f"ALTER TABLE public.workers DROP CONSTRAINT {check}",
        f"ALTER TABLE public.workers ADD CONSTRAINT {check} {replacement}",
    )

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.HOLD_CHECK_SHAPE, check),)


@pytest.mark.parametrize(
    "statement",
    [
        f"REVOKE UPDATE (security_hold) ON public.workers FROM {PROVISION_GROUP}",
        f"REVOKE SELECT (security_hold_version) ON public.workers FROM {PROVISION_GROUP}",
        f"GRANT UPDATE (display_name) ON public.workers TO {PROVISION_GROUP}",
        f"GRANT UPDATE ON public.workers TO {PROVISION_GROUP}",
        f"GRANT SELECT (security_hold_at) ON public.workers TO {MANAGER_GROUP}",
    ],
    ids=["fence-update-lost", "fence-read-lost", "other-column-writable", "table-wide-update", "manager-reads-the-stamp"],
)
def test_drift_of_the_fence_grants_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    assert not report.ready
    assert {Problem(ProblemCode.PROVISIONING_PRIVILEGES), Problem(ProblemCode.PRIVILEGE_MATRIX)} & set(report.problems)


# ---------------------------------------------------------------------------------------------- key uniqueness

UNIQUE_KEY = "uq_worker_public_keys_raw"


def test_a_missing_global_unique_key_blocks_although_the_revision_pin_holds(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    run(rolled_out, f"ALTER TABLE public.worker_public_keys DROP CONSTRAINT {UNIQUE_KEY}")

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.UNIQUE_KEY_MISSING, UNIQUE_KEY),)


@pytest.mark.parametrize(
    "replacement",
    (
        "UNIQUE (worker_id, public_key_raw)",
        "UNIQUE (public_key_raw, worker_id)",
        "UNIQUE (public_key_raw) DEFERRABLE INITIALLY IMMEDIATE",
        "UNIQUE (public_key_raw) DEFERRABLE INITIALLY DEFERRED",
        "UNIQUE (public_key_raw) INCLUDE (worker_id)",
    ),
    ids=("other-column-first", "extra-column", "deferrable-immediate", "deferred", "included-column"),
)
def test_a_named_unique_key_of_another_shape_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, replacement: str
) -> None:
    run(
        rolled_out,
        f"ALTER TABLE public.worker_public_keys DROP CONSTRAINT {UNIQUE_KEY}",
        f"ALTER TABLE public.worker_public_keys ADD CONSTRAINT {UNIQUE_KEY} {replacement}",
    )

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.UNIQUE_KEY_SHAPE, UNIQUE_KEY),)


@pytest.mark.parametrize(
    "index",
    (
        f"CREATE UNIQUE INDEX {UNIQUE_KEY} ON public.worker_public_keys (public_key_raw)",
        f"CREATE UNIQUE INDEX {UNIQUE_KEY} ON public.worker_public_keys (public_key_raw) WHERE retired_at IS NULL",
        f"CREATE INDEX {UNIQUE_KEY} ON public.worker_public_keys (public_key_raw)",
    ),
    ids=("unique-index-only", "partial-unique-index", "non-unique-index"),
)
def test_an_index_of_that_name_is_not_the_constraint(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, index: str
) -> None:
    run(rolled_out, f"ALTER TABLE public.worker_public_keys DROP CONSTRAINT {UNIQUE_KEY}", index)

    report = probe(logins, script)

    assert report.problems == (Problem(ProblemCode.UNIQUE_KEY_MISSING, UNIQUE_KEY),)


def test_the_constraint_of_a_look_alike_table_in_another_schema_does_not_count(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    run(
        rolled_out,
        f"ALTER TABLE public.worker_public_keys DROP CONSTRAINT {UNIQUE_KEY}",
        "CREATE SCHEMA p2_key_lookalike",
        "CREATE TABLE p2_key_lookalike.worker_public_keys (public_key_raw bytea)",
        f"ALTER TABLE p2_key_lookalike.worker_public_keys ADD CONSTRAINT {UNIQUE_KEY} UNIQUE (public_key_raw)",
    )
    try:
        report = probe(logins, script)
    finally:
        run(rolled_out, "DROP SCHEMA p2_key_lookalike CASCADE")

    assert report.problems == (Problem(ProblemCode.UNIQUE_KEY_MISSING, UNIQUE_KEY),)


# ---------------------------------------------------------------------------------------------- settlement recovery

APPROVE_SIGNATURE = "public.settlement_approve(uuid, uuid, bigint, text, bytea, text, text, uuid)"
APPLY_SIGNATURE = "public.settlement_apply(uuid, uuid, bigint, text, bytea, uuid)"


@pytest.mark.parametrize(
    ("statement", "function"),
    [
        (f"ALTER FUNCTION {APPLY_SIGNATURE} SET search_path = public", "settlement_apply"),
        (f"ALTER FUNCTION {APPROVE_SIGNATURE} RESET search_path", "settlement_approve"),
        (f"ALTER FUNCTION {APPLY_SIGNATURE} SECURITY INVOKER", "settlement_apply"),
        (f"ALTER FUNCTION {APPROVE_SIGNATURE} OWNER TO CURRENT_USER", "settlement_approve"),
        (f"GRANT EXECUTE ON FUNCTION {APPROVE_SIGNATURE} TO PUBLIC", "settlement_approve"),
        (f"DROP FUNCTION {APPLY_SIGNATURE}", "settlement_apply"),
    ],
    ids=["search-path", "no-search-path", "invoker", "owner", "public-execute", "dropped"],
)
def test_a_recovery_function_of_another_shape_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str, function: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    blocked_with(report, ProblemCode.RECOVERY_FUNCTION, function)


def test_a_recovery_function_with_another_body_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(
        rolled_out,
        f"""
        CREATE OR REPLACE FUNCTION public.settlement_apply(
            p_job uuid, p_operation uuid, p_version bigint, p_decision text, p_digest bytea, p_request uuid
        ) RETURNS jsonb
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
        AS $$ BEGIN RETURN '{{}}'::jsonb; END; $$
        """,
    )

    report = probe(logins, script)

    blocked_with(report, ProblemCode.RECOVERY_FUNCTION, "settlement_apply")


@pytest.mark.parametrize(
    "statement",
    [
        "GRANT SELECT ON public.workers TO gpm_recovery_executor",
        "GRANT UPDATE (id) ON public.jobs TO gpm_recovery_approver",
        "GRANT SELECT (id) ON public.jobs TO gpm_recovery_owner WITH GRANT OPTION",
        "GRANT INSERT ON public.execution_attempts TO gpm_recovery_owner",
        "REVOKE SELECT (job_id) ON public.execution_attempts FROM gpm_recovery_approver",
    ],
    ids=["table-wide-read", "approver-write", "owner-grant-option", "owner-insert", "lost-read"],
)
def test_privilege_drift_of_the_recovery_roles_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    blocked_with(report, ProblemCode.RECOVERY_PRIVILEGES)


@pytest.mark.parametrize(
    ("statements", "cleanup"),
    [
        (
            (
                "CREATE FUNCTION public.fn_zz_other() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
                "GRANT EXECUTE ON FUNCTION public.fn_zz_other() TO gpm_recovery_executor",
            ),
            "DROP FUNCTION public.fn_zz_other()",
        ),
        (
            (
                "CREATE FUNCTION public.settlement_apply(p_x integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",
                "GRANT EXECUTE ON FUNCTION public.settlement_apply(integer) TO gpm_recovery_executor",
            ),
            "DROP FUNCTION public.settlement_apply(integer)",
        ),
        (
            (
                "CREATE FUNCTION public.settlement_approve(p_x integer) RETURNS integer LANGUAGE sql AS 'SELECT 1'",
                "GRANT EXECUTE ON FUNCTION public.settlement_approve(integer) TO gpm_recovery_approver",
            ),
            "DROP FUNCTION public.settlement_approve(integer)",
        ),
    ],
    ids=["unrelated-fn-prefixed", "apply-overload", "approve-overload"],
)
def test_a_recovery_role_that_can_execute_anything_beyond_its_function_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statements: tuple[str, ...], cleanup: str
) -> None:
    """The matrix is exact: role, function name, argument identity and owner. No name prefix is exempt."""
    run(rolled_out, *statements)
    try:
        report = probe(logins, script)
    finally:
        run(rolled_out, cleanup)

    blocked_with(report, ProblemCode.RECOVERY_PRIVILEGES)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [("settlement_apply", "p_x integer"), ("settlement_approve", "p_x integer"), ("fn_settlement_recovery_bounds", "p_x integer")],
)
def test_an_overload_of_a_recovery_function_blocks_even_when_nobody_may_call_it(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, name: str, arguments: str
) -> None:
    run(rolled_out, f"CREATE FUNCTION public.{name}({arguments}) RETURNS integer LANGUAGE sql AS 'SELECT 1'")
    try:
        report = probe(logins, script)
    finally:
        run(rolled_out, f"DROP FUNCTION public.{name}(integer)")

    blocked_with(report, ProblemCode.RECOVERY_FUNCTION, name)


BOUNDS_SIGNATURE = "public.fn_settlement_recovery_bounds()"
BOUNDS_COLUMNS = "max_entries integer, max_bytes integer, evidence_ref_max_length integer"


def test_bounds_installed_in_the_reviewed_shape_stay_ready(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(
        rolled_out,
        f"CREATE OR REPLACE FUNCTION {BOUNDS_SIGNATURE} RETURNS TABLE({BOUNDS_COLUMNS}) "
        "LANGUAGE sql STABLE SET search_path = pg_catalog AS $b$ SELECT 8, 65536, 64 $b$",
    )

    assert probe(logins, script).problems == ()


@pytest.mark.parametrize(
    "statements",
    [
        (f"ALTER FUNCTION {BOUNDS_SIGNATURE} VOLATILE",),  # a volatile body may write as the recovery owner
        (f"ALTER FUNCTION {BOUNDS_SIGNATURE} RESET search_path",),
        (f"ALTER FUNCTION {BOUNDS_SIGNATURE} SECURITY DEFINER",),
        (
            f"DROP FUNCTION {BOUNDS_SIGNATURE}",
            f"CREATE FUNCTION {BOUNDS_SIGNATURE} RETURNS TABLE({BOUNDS_COLUMNS}) LANGUAGE plpgsql STABLE "
            "SET search_path = pg_catalog AS $b$ BEGIN RETURN; END $b$",
            f"REVOKE ALL ON FUNCTION {BOUNDS_SIGNATURE} FROM PUBLIC",
            f"ALTER FUNCTION {BOUNDS_SIGNATURE} OWNER TO gpm_recovery_owner",
        ),
        (
            f"DROP FUNCTION {BOUNDS_SIGNATURE}",
            f"CREATE FUNCTION {BOUNDS_SIGNATURE} RETURNS TABLE(max_entries bigint, max_bytes bigint, "
            "evidence_ref_max_length bigint) LANGUAGE sql STABLE SET search_path = pg_catalog "
            "AS $b$ SELECT 8::bigint, 65536::bigint, 64::bigint $b$",
            f"REVOKE ALL ON FUNCTION {BOUNDS_SIGNATURE} FROM PUBLIC",
            f"ALTER FUNCTION {BOUNDS_SIGNATURE} OWNER TO gpm_recovery_owner",
        ),
    ],
    ids=["volatile", "no-search-path", "definer", "another-language", "another-result"],
)
def test_a_bounds_function_of_another_shape_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statements: tuple[str, ...]
) -> None:
    run(rolled_out, *statements)

    report = probe(logins, script)

    blocked_with(report, ProblemCode.RECOVERY_FUNCTION, "fn_settlement_recovery_bounds")


@pytest.mark.parametrize(
    "statement",
    [
        f"GRANT EXECUTE ON FUNCTION {APPLY_SIGNATURE} TO gpm_manager_rw",
        f"GRANT EXECUTE ON FUNCTION {APPROVE_SIGNATURE} TO gpm_api_rw",
        f"GRANT EXECUTE ON FUNCTION {BOUNDS_SIGNATURE} TO gpm_manager_rw",
        f"GRANT EXECUTE ON FUNCTION {APPLY_SIGNATURE} TO gpm_recovery_executor WITH GRANT OPTION",
    ],
    ids=["apply-to-manager", "approve-to-api", "bounds-to-manager", "grant-option"],
)
def test_an_execute_grant_outside_the_function_acl_blocks(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str
) -> None:
    run(rolled_out, statement)

    report = probe(logins, script)

    blocked_with(report, ProblemCode.RECOVERY_PRIVILEGES)


def test_a_recovery_group_with_a_stranger_blocks(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    """A member of the owner role would run the SECURITY DEFINER functions' owner privileges."""
    stranger = f"stranger_{secrets.token_hex(4)}"
    run(rolled_out, f"CREATE ROLE {stranger} NOLOGIN", f"GRANT gpm_recovery_owner TO {stranger}")
    try:
        report = probe(logins, script)
    finally:
        run(rolled_out, f"DROP ROLE {stranger}")

    blocked_with(report, ProblemCode.ROLE_DEFINITION, "gpm_recovery_owner")


def test_an_always_enabled_guard_stays_ready(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    run(rolled_out, "ALTER TABLE public.allocations ENABLE ALWAYS TRIGGER trg_allocations_guard_update")

    assert probe(logins, script).problems == ()


# ---------------------------------------------------------------------------------------------- read only and budgets


@pytest.mark.parametrize("drifted", (False, True), ids=("ready", "drifted"))
def test_the_probe_only_reads_and_repairs_nothing(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, drifted: bool
) -> None:
    if drifted:
        run(
            rolled_out,
            f"REVOKE UPDATE (state) ON public.allocations FROM {MANAGER_GROUP}",
            "ALTER TABLE public.result_inbox DISABLE TRIGGER trg_result_inbox_guard_update",
        )
    before = catalog_snapshot(rolled_out)
    engine = logins.engine()
    statements: list[str] = []
    commits: list[bool] = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, statement, *_: statements.append(statement.lstrip()))
    event.listen(engine, "commit", lambda c: commits.append(True))

    report = probe_phase2_rollout(engine, script, BUDGETS)

    assert report.ready is not drifted
    assert statements[0] == "SET TRANSACTION READ ONLY"
    assert "set_config('statement_timeout'" in statements[1] and "set_config('lock_timeout'" in statements[1]
    assert all(statement.startswith(("SELECT", "WITH")) for statement in statements[1:]), statements
    assert commits == []
    assert catalog_snapshot(rolled_out) == before
    assert engine.pool.checkedout() == 0


@pytest.mark.parametrize("isolation", ("READ COMMITTED", "AUTOCOMMIT"))
def test_the_database_refuses_a_write_from_inside_the_probe(
    rolled_out: Engine, test_database: TestDatabase, tmp_path: Path, isolation: str
) -> None:
    """A stand-in revision whose self-check tries to write as the owner: the read-only transaction must stop it."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "r2.py").write_text(
        "import sqlalchemy as sa\n"
        f"revision = {R2_REVISION!r}\n"
        "down_revision = None\n"
        "PHASE1_API_GRANTS = ()\n"
        "R2_GRANTS = ()\n"
        "RUNTIME_ROLES = ()\n"
        "def run_privilege_check(bind, grants):\n"
        "    bind.execute(sa.text('CREATE TABLE public.t_probe_write (id integer)'))\n",
        encoding="utf-8",
    )
    (versions / "widened.py").write_text(
        f"revision = {WIDENED_CHECK_REVISION!r}\ndown_revision = {R2_REVISION!r}\n"
        "def table_level_problems(bind, r2, grants):\n"
        "    return []\n",
        encoding="utf-8",
    )
    # The provisioning, fence, recovery and purge revisions only have to load; the write is stopped before their checks.
    (versions / "provisioning.py").write_text(
        f"revision = {readiness.PROVISIONING_REVISION!r}\ndown_revision = {WIDENED_CHECK_REVISION!r}\n"
        "PROVISION_GRANTS = ()\n",
        encoding="utf-8",
    )
    (versions / "delta.py").write_text(
        f"revision = {GRANT_DELTA_REVISION!r}\ndown_revision = {readiness.PROVISIONING_REVISION!r}\n"
        "METADATA_GRANTS = ()\nPROVISION_GRANTS = ()\n",
        encoding="utf-8",
    )
    (versions / "recovery.py").write_text(
        f"revision = {readiness.RECOVERY_REVISION!r}\ndown_revision = {GRANT_DELTA_REVISION!r}\n",
        encoding="utf-8",
    )
    (versions / "head.py").write_text(
        f"revision = {PHASE2_ROLLOUT_REVISION!r}\ndown_revision = {readiness.RECOVERY_REVISION!r}\n",
        encoding="utf-8",
    )
    engine = create_engine(test_database.url, isolation_level=isolation)
    try:
        report = probe_phase2_rollout(engine, ScriptDirectory(str(tmp_path)), BUDGETS)
    finally:
        engine.dispose()

    blocked_with(report, ProblemCode.DATABASE_ERROR)
    with rolled_out.connect() as connection:
        assert connection.execute(text("SELECT to_regclass('public.t_probe_write')")).scalar_one() is None


@pytest.mark.parametrize(
    "budgets",
    (
        ProbeBudgets(connect_timeout_seconds=5, pool_timeout_seconds=1, statement_timeout_ms=10_000, lock_timeout_ms=200),
        ProbeBudgets(connect_timeout_seconds=5, pool_timeout_seconds=1, statement_timeout_ms=2_000, lock_timeout_ms=60_000),
    ),
    ids=("lock", "statement"),
)
def test_a_blocked_read_times_out_rolls_back_and_releases(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, budgets: ProbeBudgets
) -> None:
    engine = logins.engine(budgets=budgets)
    rollbacks: list[bool] = []
    event.listen(engine, "rollback", lambda c: rollbacks.append(True))
    with rolled_out.connect() as holder:
        holder.exec_driver_sql("LOCK TABLE public.alembic_version IN ACCESS EXCLUSIVE MODE")
        report = probe_phase2_rollout(engine, script, budgets)
        holder.rollback()

    assert report.problems == (Problem(ProblemCode.DATABASE_TIMEOUT),)
    assert rollbacks
    assert engine.pool.checkedout() == 0
    assert probe_phase2_rollout(engine, script, budgets).problems == ()


def test_the_timeouts_do_not_outlive_the_probe_transaction(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN), pool_size=1, max_overflow=0))

    assert probe_phase2_rollout(engine, script, BUDGETS).problems == ()
    with engine.connect() as connection:
        assert connection.execute(text("SHOW statement_timeout")).scalar_one() == "0"
        assert connection.execute(text("SHOW lock_timeout")).scalar_one() == "0"


def test_an_exhausted_pool_times_out(rolled_out: Engine, logins: Logins, script: ScriptDirectory) -> None:
    engine = logins.engine()
    with engine.connect():
        report = probe_phase2_rollout(engine, script, BUDGETS)

    assert report.problems == (Problem(ProblemCode.CHECKOUT_TIMEOUT),)


@pytest.mark.parametrize("step", ("rollback", "close"))
def test_a_cleanup_failure_blocks_without_the_driver_message(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    from sqlalchemy.engine import Connection

    engine = logins.engine()
    probe_phase2_rollout(engine, script, BUDGETS)  # dialect initialisation also rolls back
    original = getattr(Connection, step)

    def failing(self: Connection) -> None:
        original(self)
        raise RuntimeError("driver detail that must stay private")

    monkeypatch.setattr(Connection, step, failing)
    report = probe_phase2_rollout(engine, script, BUDGETS)
    monkeypatch.undo()

    assert report.problems == (Problem(ProblemCode.CLEANUP_FAILED),)
    assert "private" not in " ".join(report.describe()) + repr(report)
    assert engine.pool.checkedout() == 0


# The same inspection as a Manager unit of work (#111): one operation-bound cleanup report.

CLEAN_REPORT = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)


def operation_on(engine: Engine, script: ScriptDirectory, budgets: ProbeBudgets = BUDGETS):
    return PostgresPhase2ReadinessOperation(engine, script, budgets)


def refused(engine: Engine, script: ScriptDirectory, budgets: ProbeBudgets = BUDGETS) -> tuple[RolloutNotReady, list]:
    reports: list[UowCleanupReport] = []
    with pytest.raises(RolloutNotReady) as raised:
        operation_on(engine, script, budgets)(reports.append)
    return raised.value, reports


def test_a_ready_rollout_returns_after_one_repeatable_read_only_transaction_and_a_clean_report(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = logins.engine()
    seen: list[tuple[str, str]] = []
    original = readiness._guard_checks

    def observing(connection, found, *guards) -> None:
        seen.append(
            tuple(
                connection.execute(text(f"SHOW {name}")).scalar_one()
                for name in ("transaction_isolation", "transaction_read_only")
            )
        )
        original(connection, found, *guards)

    monkeypatch.setattr(readiness, "_guard_checks", observing)
    operation = operation_on(engine, script)
    reports: list[UowCleanupReport] = []

    assert operation(reports.append) is None
    assert operation(reports.append) is None

    assert seen == [("repeatable read", "on")] * 2
    assert reports == [CLEAN_REPORT] * 2
    assert engine.pool.checkedout() == 0


def test_a_missing_rollout_raises_its_reasons_after_a_clean_report(
    owner: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    engine = logins.engine()

    error, reports = refused(engine, script)

    assert ProblemCode.REVISION_UNREADABLE in {problem.code for problem in error.readiness.problems}
    assert reports == [CLEAN_REPORT]
    assert engine.pool.checkedout() == 0


def test_a_readiness_read_that_times_out_is_not_ready_and_still_clean(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    budgets = ProbeBudgets(
        connect_timeout_seconds=5, pool_timeout_seconds=1, statement_timeout_ms=10_000, lock_timeout_ms=200
    )
    engine = logins.engine(budgets=budgets)
    with rolled_out.connect() as holder:
        holder.exec_driver_sql("LOCK TABLE public.alembic_version IN ACCESS EXCLUSIVE MODE")
        error, reports = refused(engine, script, budgets)
        holder.rollback()

    assert error.readiness.problems == (Problem(ProblemCode.DATABASE_TIMEOUT),)
    assert reports == [CLEAN_REPORT]
    assert engine.pool.checkedout() == 0


def test_a_readiness_checkout_that_times_out_stays_unresolved(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory
) -> None:
    engine = logins.engine()
    with engine.connect():
        error, reports = refused(engine, script)

    assert error.readiness.problems == (Problem(ProblemCode.CHECKOUT_TIMEOUT),)
    assert reports == [UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())]


@pytest.mark.parametrize(
    ("step", "disposition"),
    (("rollback", CleanupDisposition.INVALIDATED), ("close", CleanupDisposition.UNRESOLVED)),
)
def test_a_failed_release_is_never_ready_and_never_reported_clean(
    rolled_out: Engine,
    logins: Logins,
    script: ScriptDirectory,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    disposition: CleanupDisposition,
) -> None:
    from sqlalchemy.engine import Connection

    engine = logins.engine()
    operation_on(engine, script)(lambda report: None)  # dialect initialisation also rolls back
    original = getattr(Connection, step)

    def failing(self: Connection) -> None:
        original(self)
        raise RuntimeError("driver detail that must stay private")

    monkeypatch.setattr(Connection, step, failing)
    error, reports = refused(engine, script)
    monkeypatch.undo()

    assert error.readiness.problems == (Problem(ProblemCode.CLEANUP_FAILED),)
    assert "private" not in str(error) + repr(error)
    assert error.__suppress_context__
    assert [report.disposition for report in reports] == [disposition]
    assert engine.pool.checkedout() == 0


def test_an_interrupted_readiness_read_propagates_after_releasing_and_reporting(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = logins.engine()

    def interrupted(connection, found, *guards) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(readiness, "_guard_checks", interrupted)
    reports: list[UowCleanupReport] = []
    with pytest.raises(KeyboardInterrupt):
        operation_on(engine, script)(reports.append)

    assert reports == [CLEAN_REPORT]
    assert engine.pool.checkedout() == 0


@pytest.mark.parametrize("ready", (True, False), ids=("ready", "not-ready"))
def test_the_admission_owner_releases_what_the_readiness_operation_reports(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, ready: bool
) -> None:
    engine = logins.engine() if ready else logins.engine("gpm_api_app")
    operation = operation_on(engine, script)
    vector = ManagerResourceVector(1, 1, 1)

    async def scenario() -> None:
        executors = {lane: BoundedExecutor(max_workers=2, max_pending=0) for lane in ManagerResourceLane}
        admission = ManagerResourceAdmission(
            ManagerResourceBudget(ManagerResourceVector(8, 8, 8), {lane: vector for lane in ManagerResourceLane}),
            lane_executors=executors,
        )
        try:
            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER, vector, operation, on_outcome=lambda completion: None
            )
            if ready:
                assert await handle.wait() is None
            else:
                with pytest.raises(RolloutNotReady):
                    await handle.wait()
            await admission.wait_for_workers_idle()
            snapshot = admission.snapshot()
            assert snapshot.used.database_connections == 0
            assert snapshot.db_ownership_complete
            assert not snapshot.db_admissions_closed
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in executors.values():
                await executor.shutdown()

    asyncio.run(scenario())
