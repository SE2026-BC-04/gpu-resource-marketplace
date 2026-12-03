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
from sqlalchemy import create_engine, text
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
    (head,) = script.get_heads()
    assert script.get_revision(head).down_revision == REVISION  # the settlement fence follows it
    assert script.get_revision(REVISION).down_revision == R2_REVISION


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
