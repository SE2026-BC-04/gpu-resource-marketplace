"""``0008_manager_revision_read`` on real PostgreSQL: the Manager may read ``alembic_version.version_num``.

The only change of the revision is that column grant (TV1 ``DEC-P2B-MIG05-01`` Q1). Only the disposable cluster
that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError

from conftest import reset_schema
from db_safety import TestDatabase
from gpu_marketplace.common.db_roles import bootstrap_roles
from role_credentials import restored_login_role_credentials

R2_REVISION = "0007_phase2b_r2_grants"
REVISION = "0008_manager_revision_read"
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"
READ = "SELECT version_num FROM public.alembic_version"
DENIED = "42501"


@pytest.fixture
def script(alembic_config: Config) -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config)


@pytest.fixture
def at_r2(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    command.upgrade(alembic_config, R2_REVISION)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


@pytest.fixture
def upgraded(at_r2: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, REVISION)
    return at_r2


def run(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(statement)


def versions(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text(READ)).scalars())


def acl_snapshot(engine: Engine) -> list[tuple[object, ...]]:
    """Every relation, column, function, schema and database ACL, plus the user triggers."""
    queries = (
        "SELECT 'relation', c.relname, c.relacl::text FROM pg_class c "
        "WHERE c.relnamespace = 'public'::regnamespace ORDER BY 2",
        "SELECT 'column', c.relname || '.' || a.attname, a.attacl::text FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "WHERE c.relnamespace = 'public'::regnamespace AND a.attacl IS NOT NULL AND a.attacl <> '{}' ORDER BY 2",
        "SELECT 'function', p.proname, p.proacl::text FROM pg_proc p "
        "WHERE p.pronamespace = 'public'::regnamespace ORDER BY 2",
        "SELECT 'trigger', t.tgname, t.tgenabled::text FROM pg_trigger t "
        "JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal "
        "ORDER BY 2",
        "SELECT 'schema', nspname, nspacl::text FROM pg_namespace WHERE nspname = 'public'",
        "SELECT 'database', datname, datacl::text FROM pg_database WHERE datname = current_database()",
    )
    with engine.connect() as connection:
        return [tuple(row) for query in queries for row in connection.execute(text(query))]


def approved(script: ScriptDirectory):
    r2 = script.get_revision(R2_REVISION).module
    return r2, r2.PHASE1_API_GRANTS + r2.R2_GRANTS + script.get_revision(REVISION).module.METADATA_GRANTS


@contextmanager
def native(engine: Engine, target: TestDatabase, login: str) -> Iterator[Engine]:
    password = secrets.token_hex(16)
    with restored_login_role_credentials(engine):
        with engine.begin() as connection:
            bootstrap_roles(connection, password, password, rotate_password=True)
        runtime = create_engine(make_url(target.url).set(username=login, password=password))
        try:
            yield runtime
        finally:
            runtime.dispose()


def refused(engine: Engine, statement: str) -> None:
    with pytest.raises(DBAPIError) as error:
        run(engine, statement)
    assert error.value.orig.sqlstate == DENIED


def test_the_revision_is_the_single_child_of_r2(script: ScriptDirectory) -> None:
    assert script.get_revision(REVISION).down_revision == R2_REVISION
    assert script.get_revision(R2_REVISION).nextrev == {REVISION}


def test_the_delta_is_exactly_one_column_grant_to_the_manager_group(script: ScriptDirectory) -> None:
    delta = script.get_revision(REVISION).module.METADATA_GRANTS

    assert delta == ((MANAGER_GROUP, "SELECT", "alembic_version", ("version_num",)),)


def test_upgrade_adds_only_that_acl_entry(at_r2: Engine, alembic_config: Config) -> None:
    before = acl_snapshot(at_r2)

    command.upgrade(alembic_config, REVISION)

    after = acl_snapshot(at_r2)
    assert versions(at_r2) == [REVISION]
    assert [row for row in before if row not in after] == []
    ((kind, name, acl),) = [row for row in after if row not in before]
    assert (kind, name) == ("column", "alembic_version.version_num")
    assert str(acl).startswith("{" + MANAGER_GROUP + "=r/") and "," not in str(acl)


def test_the_upgraded_database_equals_the_extended_matrix(upgraded: Engine, script: ScriptDirectory) -> None:
    r2, matrix = approved(script)
    with upgraded.connect() as connection:
        r2.run_privilege_check(connection, matrix)
        # Without the delta the new entry is drift: the historical check was not weakened.
        with pytest.raises(RuntimeError, match="alembic_version"):
            r2.run_privilege_check(connection)


def test_the_native_manager_reads_the_revision_and_cannot_write_it(
    upgraded: Engine, test_database: TestDatabase
) -> None:
    with native(upgraded, test_database, MANAGER_LOGIN) as manager:
        assert versions(manager) == [REVISION]
        refused(manager, "UPDATE public.alembic_version SET version_num = 'x'")
        refused(manager, "INSERT INTO public.alembic_version (version_num) VALUES ('x')")
        refused(manager, "DELETE FROM public.alembic_version")
        refused(manager, "TRUNCATE public.alembic_version")
    assert versions(upgraded) == [REVISION]


def test_the_native_api_still_cannot_read_the_revision(upgraded: Engine, test_database: TestDatabase) -> None:
    with native(upgraded, test_database, API_LOGIN) as api:
        refused(api, READ)


@pytest.mark.parametrize(
    "statement",
    (
        f"GRANT SELECT ON public.alembic_version TO {MANAGER_GROUP}",
        f"GRANT SELECT (version_num) ON public.alembic_version TO {API_GROUP}",
        f"GRANT SELECT (version_num) ON public.alembic_version TO {MANAGER_LOGIN}",
        "GRANT SELECT ON public.alembic_version TO PUBLIC",
        f"GRANT UPDATE (version_num) ON public.alembic_version TO {MANAGER_GROUP}",
        f"GRANT DELETE ON public.jobs TO {MANAGER_GROUP}",
        f"REVOKE UPDATE (allocated_gpu_count) ON public.gpu_listings FROM {MANAGER_GROUP}",
    ),
)
def test_a_drifted_r2_database_is_refused_and_left_alone(
    at_r2: Engine, alembic_config: Config, statement: str
) -> None:
    run(at_r2, statement)
    before = acl_snapshot(at_r2)

    with pytest.raises(RuntimeError, match="refused"):
        command.upgrade(alembic_config, REVISION)

    assert versions(at_r2) == [R2_REVISION]
    assert acl_snapshot(at_r2) == before


@pytest.mark.parametrize(
    ("statement", "heads"),
    (
        ("UPDATE public.alembic_version SET version_num = '0006_phase2b_schema'", [REVISION]),
        ("INSERT INTO public.alembic_version VALUES ('9999_second')", [REVISION]),
        (None, [REVISION, "9999_second"]),
        (None, ["9999_unrelated"]),
        (None, []),
    ),
)
def test_preflight_refuses_another_revision_record_or_a_second_head(
    at_r2: Engine, script: ScriptDirectory, statement: str | None, heads: list[str]
) -> None:
    if statement:
        run(at_r2, statement)
    module = script.get_revision(REVISION).module
    with at_r2.connect() as connection, pytest.raises(RuntimeError, match="refused"):
        module.run_preflight(connection, heads, script.get_revision(R2_REVISION).module)


def test_preflight_accepts_the_approved_graph(at_r2: Engine, script: ScriptDirectory) -> None:
    module = script.get_revision(REVISION).module
    assert module.APPROVED_HEADS == (
        REVISION,
        "0009_outbox_repair_fence",
        "0010_settlement_fence",
        "0011_worker_key_raw_unique",
        "0012_key_provisioning_grants",
        "0013_worker_security_hold",
        "0014_gate_b_recovery",
        "0015_job_purge",
        "0016_dispute_schema",
        "0017_admin_aggregate_grants",
        "0018_signed_result_read_grants",
        "0019_storage_schema",
        "0020_chain_index_schema",
        "0021_wallet_binding_schema",
        "0022_chain_relay_schema",
        "0023_escrow_intent_schema",
        "0024_listing_versions",
        "0025_provider_registrations",
        "0026_b_admit_admission",
        "0027_settlement_obligation",
        "0028_dispute_authority",
        "0029_provider_quarantine_guard",
        "0030_c_faucet_store",
        "0031_dispute_evidence_version",
    )
    with at_r2.connect() as connection:
        module.run_preflight(connection, [REVISION], script.get_revision(R2_REVISION).module)


def column_only_entries(script: ScriptDirectory) -> list[tuple[str, str, str]]:
    """(group, privilege, table) of every entry of the extended matrix that is granted on named columns."""
    r2, matrix = approved(script)
    return sorted(key for key, columns in r2.allowed(matrix).items() if columns is not None)


def covering_every_column(connection, script: ScriptDirectory) -> list[tuple[str, str, str]]:
    """The entries whose columns are all the columns of their table: a table-level grant looks the same per column."""
    r2, matrix = approved(script)
    found = []
    for key, columns in sorted((k, v) for k, v in r2.allowed(matrix).items() if v is not None):
        present = connection.execute(
            text(
                "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = CAST(:table AS regclass) "
                "AND a.attnum > 0 AND NOT a.attisdropped"
            ),
            {"table": f"public.{key[2]}"},
        ).scalars()
        if set(present) == columns:
            found.append(key)
    return found


def test_every_column_only_entry_refuses_the_whole_table(upgraded: Engine, script: ScriptDirectory) -> None:
    r2, matrix = approved(script)
    module = script.get_revision(REVISION).module
    with upgraded.connect() as connection:
        assert module.table_level_problems(connection, r2, matrix) == []
        connection.rollback()
        for group, privilege, table in column_only_entries(script):
            login = API_LOGIN if group == API_GROUP else MANAGER_LOGIN
            for grantee in (group, login, "PUBLIC"):
                connection.exec_driver_sql(f"GRANT {privilege} ON public.{table} TO {grantee}")
                problems = module.table_level_problems(connection, r2, matrix)
                # The login inherits what its group holds.
                assert f"{login} holds {privilege} on the whole table {table}" in problems, (grantee, problems)
                connection.rollback()


def test_the_blind_spot_exists_in_the_approved_matrix(upgraded: Engine, script: ScriptDirectory) -> None:
    r2, matrix = approved(script)
    with upgraded.connect() as connection:
        covering = covering_every_column(connection, script)
        assert (MANAGER_GROUP, "SELECT", "alembic_version") in covering
        for group, privilege, table in covering:
            connection.exec_driver_sql(f"GRANT {privilege} ON public.{table} TO {group}")
            r2.run_privilege_check(connection, matrix)  # the per-column comparison cannot see it
            assert script.get_revision(REVISION).module.table_level_problems(connection, r2, matrix)
            connection.rollback()


def test_preflight_refuses_a_widened_column_entry_of_the_r2_matrix(at_r2: Engine, alembic_config: Config, script: ScriptDirectory) -> None:
    with at_r2.connect() as connection:
        covering = covering_every_column(connection, script)
    group, privilege, table = next(key for key in covering if key[2] != "alembic_version")
    run(at_r2, f"GRANT {privilege} ON public.{table} TO {group}")
    before = acl_snapshot(at_r2)

    with pytest.raises(RuntimeError, match=f"on the whole table {table}"):
        command.upgrade(alembic_config, REVISION)

    assert versions(at_r2) == [R2_REVISION]
    assert acl_snapshot(at_r2) == before


@pytest.mark.parametrize("grantee", (MANAGER_GROUP, MANAGER_LOGIN, API_GROUP, "PUBLIC"))
def test_drift_that_appears_during_the_upgrade_rolls_it_back(
    at_r2: Engine, alembic_config: Config, grantee: str
) -> None:
    """The final check runs after the grant: widen it inside the same transaction and nothing may remain."""
    before = acl_snapshot(at_r2)
    injected: list[bool] = []

    def widen(connection, cursor, statement, parameters, context, executemany) -> None:  # type: ignore[no-untyped-def]
        if statement.startswith("GRANT SELECT (version_num)"):
            injected.append(True)
            cursor.execute(f"GRANT SELECT ON public.alembic_version TO {grantee}")

    event.listen(Engine, "after_cursor_execute", widen)
    try:
        with pytest.raises(RuntimeError, match="refused"):
            command.upgrade(alembic_config, REVISION)
    finally:
        event.remove(Engine, "after_cursor_execute", widen)

    assert injected
    assert versions(at_r2) == [R2_REVISION]
    assert acl_snapshot(at_r2) == before


def test_downgrade_removes_only_the_added_grant(at_r2: Engine, alembic_config: Config) -> None:
    before = acl_snapshot(at_r2)

    command.upgrade(alembic_config, REVISION)
    command.downgrade(alembic_config, R2_REVISION)

    assert versions(at_r2) == [R2_REVISION]
    assert acl_snapshot(at_r2) == before

    command.upgrade(alembic_config, REVISION)
    assert versions(at_r2) == [REVISION]


def test_offline_sql_generation_is_refused(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{R2_REVISION}:{REVISION}", sql=True)
