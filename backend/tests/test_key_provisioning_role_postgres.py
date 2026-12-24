"""``0012_key_provisioning_grants``: the provisioning identity of the Worker key registry.

TV1 ``KL-D02`` / ``KL-D03`` (``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01``) and TV3 contract clauses KL-02, KL-04, KL-06
and KL-35. Roles are cluster-wide: every test that creates the reserved login drops it again. Only the disposable
cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import secrets
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.pool import NullPool

from conftest import reset_schema
from db_safety import TestDatabase
from gpu_marketplace.common.db_roles import RoleDriftError, bootstrap_roles
from test_schema_constraints import add_worker
from test_worker_key_unique_postgres import Migration, blocked, keys, register, session_options, started, version

PARENT = "0011_worker_key_raw_unique"
REVISION = "0012_key_provisioning_grants"
GROUP = "gpm_provision_rw"
LOGIN = "gpm_provision_app"
GUARD = "ck_worker_public_keys_retire_once"
RUNTIME = ("gpm_api_rw", "gpm_api_app", "gpm_manager_rw", "gpm_manager_app")

# Exactly what the provisioning group may do in schema public: (privilege, table, column).
MATRIX = {
    ("SELECT", "workers", "id"),
    ("SELECT", "jobs", "worker_id"),
    ("SELECT", "jobs", "status"),
    *(("SELECT", "worker_public_keys", name) for name in ("key_id", "worker_id", "public_key_raw", "retired_at")),
    *(("INSERT", "worker_public_keys", name) for name in ("key_id", "worker_id", "public_key_raw")),
    ("UPDATE", "worker_public_keys", "retired_at"),
}
# What revision 0013 adds on workers for the set-hold writer; the database at head carries both.
FENCE_PROVISION = {
    (privilege, "workers", name)
    for privilege in ("SELECT", "UPDATE")
    for name in ("security_hold", "security_hold_at", "security_hold_version")
}

WORKER_LOCK = "pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
WORKER_SHARED = "pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
KEY_LOCK = "pg_advisory_xact_lock(hashtext('gpm:worker-key-id'), hashtext(CAST(:k AS text)))"
KEY_TRY_SHARED = "pg_try_advisory_xact_lock_shared(hashtext('gpm:worker-key-id'), hashtext(CAST(:k AS text)))"
RETIRE = (
    "UPDATE worker_public_keys SET retired_at = clock_timestamp() "
    "WHERE key_id = :k AND retired_at IS NULL RETURNING key_id"
)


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


def run(engine: Engine, *statements: str) -> None:
    with engine.begin() as c:
        for statement in statements:
            c.exec_driver_sql(statement)


@contextmanager
def provisioning_login(owner: Engine, test_database: TestDatabase) -> Iterator[Engine]:
    """The reserved login as an operator would create it, with a random password; always dropped again."""
    password = secrets.token_hex(16)
    run(
        owner,
        f"CREATE ROLE {LOGIN} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT "
        f"PASSWORD '{password}'",
        f"GRANT {GROUP} TO {LOGIN}",
    )
    url = make_url(test_database.url).set(username=LOGIN, password=password)
    engine = create_engine(url.render_as_string(hide_password=False), poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()
        run(
            owner,
            f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{LOGIN}'",
            f"DROP ROLE {LOGIN}",
        )


@contextmanager
def acting_as(owner: Engine, role: str) -> Iterator[Connection]:
    """One rolled-back transaction under ``role``."""
    with owner.connect() as c:
        transaction = c.begin()
        try:
            c.exec_driver_sql(f"SET LOCAL ROLE {role}")
            yield c
        finally:
            transaction.rollback()


def refused(owner: Engine, role: str, statement: str, **values: Any) -> str:
    with acting_as(owner, role) as c, pytest.raises(DBAPIError) as caught:
        c.execute(text(statement), values)
    return str(caught.value.orig.sqlstate)  # type: ignore[union-attr]


def privileges(owner: Engine, role: str) -> set[tuple[str, str, str]]:
    with owner.connect() as c:
        rows = c.execute(
            text(
                "SELECT p.privilege, c.relname, a.attname FROM pg_class c "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
                "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege) "
                "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','v','m','f') "
                "AND has_column_privilege(CAST(:r AS name), c.oid, a.attnum, p.privilege)"
            ),
            {"r": role},
        )
        return {tuple(row) for row in rows}


def broader(owner: Engine, role: str) -> list[str]:
    """Table, sequence, schema and database privileges the role must not have."""
    with owner.connect() as c:
        found = [
            f"{privilege} {name}"
            for privilege, name in c.execute(
                text(
                    "SELECT p.privilege, c.relname FROM pg_class c "
                    "CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege) "
                    "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','v','m','f') "
                    "AND has_table_privilege(CAST(:r AS name), c.oid, p.privilege) "
                    "UNION ALL SELECT 'SEQUENCE', c.relname FROM pg_class c "
                    # CASE: the planner may otherwise ask for a sequence privilege on a relation that is none.
                    "WHERE c.relnamespace = 'public'::regnamespace AND CASE WHEN c.relkind = 'S' "
                    "THEN has_sequence_privilege(CAST(:r AS name), c.oid, 'USAGE, SELECT, UPDATE') ELSE false END"
                ),
                {"r": role},
            )
        ]
        schema_create, database_create, temporary = c.execute(
            text(
                "SELECT has_schema_privilege(CAST(:r AS name), 'public', 'CREATE'), "
                "has_database_privilege(CAST(:r AS name), current_database(), 'CREATE'), "
                "has_database_privilege(CAST(:r AS name), current_database(), 'TEMPORARY')"
            ),
            {"r": role},
        ).one()
    return found + [
        label
        for label, held in (("schema CREATE", schema_create), ("database CREATE", database_create), ("TEMP", temporary))
        if held
    ]


def guard_exists(engine: Engine) -> bool:
    with engine.connect() as c:
        return bool(
            c.execute(
                text("SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_worker_public_keys_guard_update'")
            ).scalar_one()
        )


def seeded_key(owner: Engine) -> tuple[str, uuid.UUID]:
    with owner.begin() as c:
        worker_id = add_worker(c)[1]
    return worker_id, register(owner, worker_id, secrets.token_bytes(32))


# --- the roles ------------------------------------------------------------------------


def test_bootstrap_creates_the_group_and_never_the_login(owner: Engine) -> None:
    with owner.connect() as c:
        rows = dict(
            c.execute(
                text("SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(:n)"), {"n": [GROUP, LOGIN]}
            ).all()
        )

    assert rows == {GROUP: False}


def test_the_reserved_login_is_the_only_accepted_member(owner: Engine, test_database: TestDatabase) -> None:
    with provisioning_login(owner, test_database):
        with owner.begin() as c:
            bootstrap_roles(c, secrets.token_hex(16), secrets.token_hex(16))
    stranger = f"gpm_t{secrets.token_hex(4)}_stranger"
    with owner.connect() as c:
        transaction = c.begin()
        c.exec_driver_sql(f"CREATE ROLE {stranger} NOLOGIN")
        c.exec_driver_sql(f"GRANT {GROUP} TO {stranger}")
        with pytest.raises(RoleDriftError, match="unexpected member"):
            bootstrap_roles(c, secrets.token_hex(16), secrets.token_hex(16))
        transaction.rollback()


@pytest.mark.parametrize("runtime_group", ["gpm_api_rw", "gpm_manager_rw"])
def test_a_provisioning_login_in_a_runtime_group_is_drift(
    owner: Engine, test_database: TestDatabase, runtime_group: str
) -> None:
    with provisioning_login(owner, test_database):
        with owner.connect() as c:
            transaction = c.begin()
            c.exec_driver_sql(f"GRANT {runtime_group} TO {LOGIN}")
            with pytest.raises(RoleDriftError, match=LOGIN):
                bootstrap_roles(c, secrets.token_hex(16), secrets.token_hex(16))
            transaction.rollback()


# --- the grants -----------------------------------------------------------------------


def test_the_group_holds_exactly_the_matrix_and_the_fence_columns(owner: Engine, test_database: TestDatabase) -> None:
    with provisioning_login(owner, test_database):
        for role in (GROUP, LOGIN):
            assert privileges(owner, role) == MATRIX | FENCE_PROVISION, role
            assert broader(owner, role) == [], role


def test_the_login_writes_the_lifecycle_statements_as_itself(owner: Engine, test_database: TestDatabase) -> None:
    worker_id, first = seeded_key(owner)
    second = uuid.uuid4()
    with provisioning_login(owner, test_database) as login:
        with login.begin() as c:
            assert tuple(c.execute(text("SELECT current_user, session_user")).one()) == (LOGIN, LOGIN)
            c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
            c.execute(text(f"SELECT {KEY_LOCK}"), {"k": str(second)})
            assert c.execute(text("SELECT id FROM workers WHERE id = :w"), {"w": worker_id}).one()
            c.execute(text("SELECT count(*) FROM jobs WHERE worker_id = :w AND status = 'RUNNING'"), {"w": worker_id})
            c.execute(
                text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :w, :r)"),
                {"k": second, "w": worker_id, "r": secrets.token_bytes(32)},
            )
        with login.begin() as c:
            assert c.execute(text(RETIRE), {"k": first}).scalar_one() == first

    rows = {row[0]: row for row in keys(owner)}
    assert rows[first][4] is not None and rows[second][4] is None


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM worker_public_keys",
        "TRUNCATE worker_public_keys",
        "UPDATE worker_public_keys SET key_id = gen_random_uuid()",
        "UPDATE worker_public_keys SET worker_id = gen_random_uuid()",
        "UPDATE worker_public_keys SET public_key_raw = decode(repeat('00', 32), 'hex')",
        "UPDATE worker_public_keys SET registered_at = clock_timestamp()",
        "SELECT registered_at FROM worker_public_keys",
        "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw, registered_at) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), decode(repeat('00', 32), 'hex'), clock_timestamp())",
        "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw, retired_at) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), decode(repeat('00', 32), 'hex'), clock_timestamp())",
        "SELECT * FROM workers",
        "SELECT id FROM jobs",
        "UPDATE jobs SET status = 'CANCELLED'",
        "SELECT id FROM users",
        "SELECT job_id FROM simulation_references",
        "SELECT id FROM result_inbox",
        "INSERT INTO audit_events (actor_kind) VALUES ('x')",
        "CREATE TABLE provisioning_probe (x int)",
        "CREATE TEMPORARY TABLE provisioning_probe (x int)",
    ],
)
def test_the_provisioning_group_is_refused_everything_else(owner: Engine, statement: str) -> None:
    assert refused(owner, GROUP, statement) == "42501"


def test_the_fence_update_grant_also_lets_the_group_lock_a_worker_row(owner: Engine) -> None:
    """PostgreSQL has no narrower grant: accepted residual risk of ``DEC-P2C-FENCE-FINAL-04``."""
    with acting_as(owner, GROUP) as c:
        c.exec_driver_sql("SELECT id FROM workers FOR UPDATE")


@pytest.mark.parametrize("role", RUNTIME)
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
        "VALUES (gen_random_uuid(), gen_random_uuid(), decode(repeat('00', 32), 'hex'))",
        "UPDATE worker_public_keys SET retired_at = clock_timestamp()",
        "DELETE FROM worker_public_keys",
        "TRUNCATE worker_public_keys",
    ],
)
def test_no_runtime_identity_writes_the_registry(owner: Engine, role: str, statement: str) -> None:
    assert refused(owner, role, statement) == "42501"


# --- the guard ------------------------------------------------------------------------


def test_retirement_stores_database_time_whatever_the_writer_sends(owner: Engine) -> None:
    _, key_id = seeded_key(owner)
    with owner.begin() as c:
        before = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        c.execute(
            text("UPDATE worker_public_keys SET retired_at = 'infinity' WHERE key_id = :k"), {"k": key_id}
        )
        after = c.execute(text("SELECT clock_timestamp()")).scalar_one()

    assert before <= keys(owner)[0][4] <= after


@pytest.mark.parametrize(
    "change",
    [
        "retired_at = NULL",
        "retired_at = clock_timestamp()",
        "retired_at = retired_at",
    ],
    ids=["clear", "rewrite", "no-op"],
)
def test_a_retired_key_is_never_updated_again(owner: Engine, change: str) -> None:
    _, key_id = seeded_key(owner)
    run(owner, f"UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = '{key_id}'")
    before = keys(owner)

    with pytest.raises(DBAPIError) as caught:
        run(owner, f"UPDATE worker_public_keys SET {change} WHERE key_id = '{key_id}'")

    assert caught.value.orig.diag.constraint_name == GUARD  # type: ignore[union-attr]
    assert keys(owner) == before


@pytest.mark.parametrize(
    "change",
    [
        "key_id = gen_random_uuid()",
        "public_key_raw = sha256('other')",
        "registered_at = registered_at - interval '1 second'",
        "registered_at = registered_at",
        "retired_at = clock_timestamp(), public_key_raw = sha256('other')",
        "retired_at = clock_timestamp(), registered_at = registered_at - interval '1 second'",
    ],
)
def test_key_facts_are_immutable_even_for_the_owner(owner: Engine, change: str) -> None:
    _, key_id = seeded_key(owner)
    before = keys(owner)

    with pytest.raises(DBAPIError) as caught:
        run(owner, f"UPDATE worker_public_keys SET {change} WHERE key_id = '{key_id}'")

    assert caught.value.orig.diag.constraint_name == GUARD  # type: ignore[union-attr]
    assert keys(owner) == before


def test_a_key_never_moves_to_another_worker(owner: Engine) -> None:
    _, key_id = seeded_key(owner)
    with owner.begin() as c:
        other = add_worker(c)[1]

    with pytest.raises(DBAPIError) as caught:
        run(owner, f"UPDATE worker_public_keys SET worker_id = '{other}' WHERE key_id = '{key_id}'")

    assert caught.value.orig.diag.constraint_name == GUARD  # type: ignore[union-attr]


# --- serialization under the provisioning login -----------------------------------------


def test_the_approved_retire_order_waits_for_an_allocation_lock_and_blocks_the_next_one(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id, key_id = seeded_key(owner)
    values = {"w": worker_id, "k": str(key_id)}

    with provisioning_login(owner, test_database) as login:

        def retire() -> Any:
            with login.begin() as c:
                c.execute(text(f"SELECT {WORKER_LOCK}"), values)
                c.execute(text(f"SELECT {KEY_LOCK}"), values)
                return c.execute(text(RETIRE), {"k": key_id}).scalar_one()

        # The allocation holds the shared Worker lock first: retirement waits for it.
        with owner.connect() as allocating:
            transaction = allocating.begin()
            allocating.execute(text(f"SELECT {WORKER_SHARED}"), values)
            thread, out = started(retire)
            blocked(owner)
            assert not out and keys(owner)[0][4] is None
            transaction.commit()
        thread.join(timeout=15)
        assert out == [key_id]

        # The writer holds both locks first: allocation waits and a rejection's key try-lock fails.
        with login.connect() as writing:
            transaction = writing.begin()
            writing.execute(text(f"SELECT {WORKER_LOCK}"), values)
            writing.execute(text(f"SELECT {KEY_LOCK}"), values)
            with owner.begin() as c:
                assert c.execute(text(f"SELECT {KEY_TRY_SHARED}"), values).scalar_one() is False

            def allocate() -> str:
                with owner.begin() as c:
                    c.execute(text(f"SELECT {WORKER_SHARED}"), values)
                return "allocated"

            thread, out = started(allocate)
            blocked(owner)
            assert not out
            transaction.commit()
        thread.join(timeout=15)
        assert out == ["allocated"]


# --- the revision ---------------------------------------------------------------------


def test_the_earlier_revisions_name_the_new_head(alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)

    assert script.get_heads() == ["0031_dispute_evidence_version"]
    for revision in (
        "0008_manager_revision_read", "0009_outbox_repair_fence", "0010_settlement_fence", PARENT, REVISION,
    ):
        assert {REVISION, "0013_worker_security_hold", "0014_gate_b_recovery", "0015_job_purge", "0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version"} <= set(script.get_revision(revision).module.APPROVED_HEADS), revision


def test_downgrade_removes_the_grants_and_the_guard_and_upgrade_restores_them(
    owner: Engine, alembic_config: Config
) -> None:
    _, key_id = seeded_key(owner)
    before = keys(owner)

    command.downgrade(alembic_config, PARENT)
    assert (version(owner), guard_exists(owner), privileges(owner, GROUP), keys(owner)) == (PARENT, False, set(), before)
    assert direct_database_entries(owner, GROUP) == 0

    command.upgrade(alembic_config, REVISION)
    assert (version(owner), guard_exists(owner), privileges(owner, GROUP)) == (REVISION, True, MATRIX)


def direct_database_entries(engine: Engine, role: str) -> int:
    with engine.connect() as c:
        return int(
            c.execute(
                text(
                    "SELECT count(*) FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) a "
                    "WHERE d.datname = current_database() AND a.grantee = to_regrole(:r)"
                ),
                {"r": role},
            ).scalar_one()
        )


def test_a_database_connect_that_is_already_there_is_accepted_and_leaves_with_the_downgrade(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase
) -> None:
    run(at_parent, f'GRANT CONNECT ON DATABASE "{make_url(test_database.url).database}" TO {GROUP}')

    command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == REVISION
    # No state records who granted it first, so the downgrade takes it away: access never widens.
    command.downgrade(alembic_config, PARENT)
    assert (version(at_parent), direct_database_entries(at_parent, GROUP)) == (PARENT, 0)


def _unchanged(engine: Engine) -> None:
    assert (version(engine), guard_exists(engine)) == (PARENT, False)


def test_upgrade_refuses_a_missing_provisioning_group(at_parent: Engine, alembic_config: Config) -> None:
    parked = f"gpm_t{secrets.token_hex(4)}_parked"
    run(at_parent, f"ALTER ROLE {GROUP} RENAME TO {parked}")
    try:
        with pytest.raises(RuntimeError, match="role bootstrap"):
            command.upgrade(alembic_config, REVISION)
        _unchanged(at_parent)
    finally:
        run(at_parent, f"ALTER ROLE {parked} RENAME TO {GROUP}")


def test_upgrade_refuses_a_drifted_provisioning_group(at_parent: Engine, alembic_config: Config) -> None:
    stranger = f"gpm_t{secrets.token_hex(4)}_stranger"
    run(at_parent, f"CREATE ROLE {stranger} NOLOGIN", f"GRANT {GROUP} TO {stranger}")
    try:
        with pytest.raises(RuntimeError, match="unexpected member"):
            command.upgrade(alembic_config, REVISION)
        _unchanged(at_parent)
    finally:
        run(at_parent, f"DROP ROLE {stranger}")


@pytest.mark.parametrize(
    "grant",
    [
        f"GRANT SELECT ON users TO {GROUP}",
        f"GRANT DELETE ON worker_public_keys TO {GROUP}",
        f"GRANT SELECT (id) ON workers TO {GROUP} WITH GRANT OPTION",
        f"GRANT CREATE ON SCHEMA public TO {GROUP}",
    ],
    ids=["other-table", "delete", "grant-option", "schema-create"],
)
def test_upgrade_refuses_privileges_the_group_already_holds(
    at_parent: Engine, alembic_config: Config, grant: str
) -> None:
    run(at_parent, grant)

    with pytest.raises(RuntimeError, match="provisioning"):
        command.upgrade(alembic_config, REVISION)

    _unchanged(at_parent)


@pytest.mark.parametrize(
    "grant",
    [
        f"GRANT SELECT ON users TO {LOGIN}",
        f"GRANT SELECT (id) ON workers TO {LOGIN}",
        f"GRANT SET ON PARAMETER session_replication_role TO {LOGIN}",
    ],
    ids=["table", "direct-column", "replication-role"],
)
def test_upgrade_refuses_privileges_given_to_the_login_itself(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, grant: str
) -> None:
    with provisioning_login(at_parent, test_database):
        run(at_parent, grant)
        try:
            with pytest.raises(RuntimeError, match="provisioning"):
                command.upgrade(alembic_config, REVISION)
            _unchanged(at_parent)
        finally:
            run(at_parent, f"DROP OWNED BY {LOGIN}")


OTHER_SCHEMA = "gpm_t_provision_other"


@pytest.mark.parametrize(
    ("grant", "named"),
    [
        (f"GRANT EXECUTE ON FUNCTION public.fn_t_probe() TO {GROUP}", "fn_t_probe"),
        (f"GRANT EXECUTE ON FUNCTION public.fn_t_probe() TO {LOGIN}", "fn_t_probe"),
        (f"GRANT USAGE ON SCHEMA {OTHER_SCHEMA} TO {GROUP}", OTHER_SCHEMA),
        (f"GRANT SELECT ON {OTHER_SCHEMA}.t TO {GROUP}", OTHER_SCHEMA),
        (f"GRANT SELECT (id) ON {OTHER_SCHEMA}.t TO {LOGIN}", OTHER_SCHEMA),
        (f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {GROUP}", "default privileges"),
    ],
    ids=["group-function", "login-function", "other-schema", "other-schema-table", "login-other-column", "default-acl"],
)
def test_upgrade_refuses_explicit_grants_beyond_the_public_relations(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, grant: str, named: str
) -> None:
    with provisioning_login(at_parent, test_database):
        run(
            at_parent,
            f"DROP SCHEMA IF EXISTS {OTHER_SCHEMA} CASCADE",
            f"CREATE SCHEMA {OTHER_SCHEMA}",
            f"CREATE TABLE {OTHER_SCHEMA}.t (id integer)",
            "CREATE FUNCTION public.fn_t_probe() RETURNS integer LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
            "REVOKE ALL ON FUNCTION public.fn_t_probe() FROM PUBLIC",
        )
        try:
            run(at_parent, grant)
            with pytest.raises(RuntimeError, match="provisioning privileges") as caught:
                command.upgrade(alembic_config, REVISION)
            assert named in str(caught.value)
            _unchanged(at_parent)
        finally:
            run(at_parent, f"DROP SCHEMA {OTHER_SCHEMA} CASCADE", f"DROP OWNED BY {LOGIN}")
            reset_schema(at_parent, test_database)


def test_upgrade_refuses_a_runtime_matrix_that_drifted(at_parent: Engine, alembic_config: Config) -> None:
    run(at_parent, "GRANT INSERT (key_id) ON worker_public_keys TO gpm_manager_rw")

    with pytest.raises(RuntimeError, match="gpm_manager"):
        command.upgrade(alembic_config, REVISION)

    _unchanged(at_parent)


def test_offline_sql_is_refused(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)
    with pytest.raises(RuntimeError, match="live connection"):
        command.downgrade(alembic_config, f"{REVISION}:{PARENT}", sql=True)


# --- R172-02: bounded lock waits and public resolution, both directions ----------------------------------------------

THREAD_SECONDS = 40.0
READ_TABLES = ("alembic_version", "workers", "jobs", "worker_public_keys")


def provisioning_module(alembic_config: Config) -> Any:
    return ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module


def state(engine: Engine) -> tuple[Any, ...]:
    return (version(engine), guard_exists(engine), privileges(engine, GROUP), direct_database_entries(engine, GROUP))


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
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run_command, target = command.downgrade, PARENT
    else:
        run_command, target = command.upgrade, REVISION
    before = state(at_parent)
    if options is not None:
        session_options(monkeypatch, test_database, options)
    blocker = at_parent.connect()
    blocking = blocker.begin()
    try:
        # ROW EXCLUSIVE conflicts with the SHARE ROW EXCLUSIVE of CREATE TRIGGER and the ACCESS EXCLUSIVE of DROP TRIGGER.
        blocker.execute(text("LOCK TABLE public.worker_public_keys IN ROW EXCLUSIVE MODE"))
        started_at = time.monotonic()
        migration = Migration(run_command, alembic_config, target)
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
    assert state(at_parent) == before


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_shadowing_search_path_is_refused_before_any_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    direction: str,
) -> None:
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run_command, target = command.downgrade, PARENT
    else:
        run_command, target = command.upgrade, REVISION
    before = state(at_parent)
    run(at_parent, "CREATE SCHEMA p2_prov_scratch")
    try:
        session_options(monkeypatch, test_database, "-c search_path=p2_prov_scratch,public")
        with pytest.raises(RuntimeError, match="search_path"):
            run_command(alembic_config, target)
        assert state(at_parent) == before
    finally:
        run(at_parent, "DROP SCHEMA p2_prov_scratch CASCADE")


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
@pytest.mark.parametrize("shadowed", READ_TABLES)
def test_a_temporary_table_shadowing_a_read_table_is_refused_without_a_lock(
    at_parent: Engine, alembic_config: Config, direction: str, shadowed: str
) -> None:
    command.upgrade(alembic_config, REVISION)
    module = provisioning_module(alembic_config)
    script = ScriptDirectory.from_config(alembic_config)
    if direction == "upgrade":
        command.downgrade(alembic_config, PARENT)
    with at_parent.connect() as c:
        transaction = c.begin()
        try:
            c.execute(text(f"CREATE TEMPORARY TABLE {shadowed} (squatter integer)"))
            with pytest.raises(RuntimeError, match="search_path"):
                if direction == "upgrade":
                    module.run_preflight(
                        c, [REVISION], script.get_revision(module.MATRIX).module,
                        script.get_revision(module.READER).module, script.get_revision(module.RUNTIME_DELTA).module,
                    )
                else:
                    module.run_downgrade_guard(c)
            assert c.execute(text(
                "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock' "
                "AND relation = to_regclass('public.worker_public_keys')"
            )).scalar_one() == 0
        finally:
            transaction.rollback()


# --- R172-03: exact effective privilege verification -----------------------------------------------------------------


@contextmanager
def drifted(owner: Engine, *statements: str) -> Iterator[Connection]:
    """One rolled-back transaction in which the drift is applied; nothing outlives it, roles included."""
    with owner.connect() as c:
        transaction = c.begin()
        try:
            for statement in statements:
                c.exec_driver_sql(statement)
            yield c
        finally:
            transaction.rollback()


RESERVED_LOGIN = (
    f"CREATE ROLE {LOGIN} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT",
    f"GRANT {GROUP} TO {LOGIN}",
)
REVOKE_CONNECT = (
    "DO $$ BEGIN EXECUTE format('REVOKE CONNECT ON DATABASE %%I FROM " + GROUP + "', current_database()); END $$"
)


def final_problems(owner: Engine, alembic_config: Config, *statements: str) -> list[str]:
    module = provisioning_module(alembic_config)
    script = ScriptDirectory.from_config(alembic_config)
    # A later revision adds grants of its own (the fence columns of 0013): the group holds all of them at the head.
    grants = module.PROVISION_GRANTS + sum(
        (
            revision.module.PROVISION_GRANTS
            for revision in script.walk_revisions(base=REVISION, head=script.get_current_head())
            if revision.revision != REVISION and hasattr(revision.module, "PROVISION_GRANTS")
        ),
        (),
    )
    with drifted(owner, *statements) as c:
        return module.provisioning_problems(c, grants, granted=True)


def test_the_final_state_has_no_finding_with_or_without_the_reserved_login(
    owner: Engine, alembic_config: Config
) -> None:
    assert final_problems(owner, alembic_config) == []
    assert final_problems(owner, alembic_config, *RESERVED_LOGIN) == []


@pytest.mark.parametrize(
    ("statements", "named"),
    [
        ((f"GRANT SELECT ON worker_public_keys TO {GROUP}",), "table-wide"),
        ((f"GRANT SELECT ON worker_public_keys TO {GROUP} WITH GRANT OPTION",), "grant option"),
        ((f"GRANT SELECT (id) ON workers TO {GROUP} WITH GRANT OPTION",), "grant option"),
        ((f"GRANT DELETE ON worker_public_keys TO {GROUP}",), "DELETE"),
        ((f"GRANT CREATE ON SCHEMA public TO {GROUP}",), "CREATE"),
        ((f"GRANT SELECT ON users TO {GROUP}",), "users"),
        ((f"GRANT USAGE ON SCHEMA public TO {GROUP} WITH GRANT OPTION",), "grant option"),
        (
            (f"REVOKE SELECT (id) ON workers FROM {GROUP}", "GRANT SELECT (id) ON workers TO PUBLIC"),
            "explicit SELECT on workers(id)",
        ),
        ((f"REVOKE UPDATE (retired_at) ON worker_public_keys FROM {GROUP}",), "lacks UPDATE on worker_public_keys"),
        ((f"REVOKE USAGE ON SCHEMA public FROM {GROUP}",), "explicit USAGE on schema public"),
        ((REVOKE_CONNECT,), "explicit CONNECT on this database"),
        (
            ("CREATE FUNCTION public.fn_t_open() RETURNS integer LANGUAGE sql AS 'SELECT 1'",),
            "can execute function public.fn_t_open",
        ),
        (
            ("CREATE TABLE public.t_owned (id integer)", f"ALTER TABLE public.t_owned OWNER TO {GROUP}"),
            "owns t_owned",
        ),
        ((f"ALTER SCHEMA public OWNER TO {GROUP}",), "owns schema public"),
        ((f"GRANT CREATE ON TABLESPACE pg_default TO {GROUP}",), "tablespace pg_default"),
        ((f"GRANT SET ON PARAMETER work_mem TO {GROUP}",), "work_mem"),
    ],
    ids=[
        "table-wide-select", "table-wide-grant-option", "column-grant-option", "delete", "schema-create",
        "other-table", "usage-grant-option", "public-grant-masks-a-missing-one", "absent-required-grant",
        "schema-usage-not-explicit", "database-connect-not-explicit", "function-callable-through-public",
        "owned-relation", "owned-schema", "tablespace-create", "parameter-grant",
    ],
)
def test_the_final_state_reports_every_drift_of_the_group(
    owner: Engine, alembic_config: Config, statements: tuple[str, ...], named: str
) -> None:
    found = final_problems(owner, alembic_config, *statements)

    assert any(named in line for line in found), found


@pytest.mark.parametrize(
    ("statements", "named"),
    [
        ((f"GRANT SELECT (id) ON workers TO {LOGIN}",), f"to {LOGIN}"),
        ((f"GRANT SELECT ON worker_public_keys TO {LOGIN}",), f"to {LOGIN}"),
        ((f"GRANT CREATE ON SCHEMA public TO {LOGIN}",), f"to {LOGIN}"),
        (("CREATE FUNCTION public.fn_t_open() RETURNS integer LANGUAGE sql AS 'SELECT 1'",), "fn_t_open"),
        ((f"GRANT SET ON PARAMETER work_mem TO {LOGIN}",), "work_mem"),
        ((f"REVOKE {GROUP} FROM {LOGIN}",), f"{LOGIN} lacks"),
    ],
    ids=["direct-column", "direct-table", "direct-schema", "function-callable-through-public", "parameter", "no-group"],
)
def test_the_final_state_reports_a_misconfigured_active_login(
    owner: Engine, alembic_config: Config, statements: tuple[str, ...], named: str
) -> None:
    found = final_problems(owner, alembic_config, *RESERVED_LOGIN, *statements)

    assert any(named in line for line in found), found


@pytest.mark.parametrize(
    ("grant", "named"),
    [
        (f"GRANT USAGE ON SCHEMA public TO {GROUP}", "USAGE"),
        ("CREATE FUNCTION public.fn_t_open() RETURNS integer LANGUAGE sql AS 'SELECT 1'", "fn_t_open"),
        (f"CREATE TABLE public.t_owned (id integer); ALTER TABLE public.t_owned OWNER TO {GROUP}", "t_owned"),
        (f"GRANT SELECT ON worker_public_keys TO {GROUP}", "worker_public_keys"),
    ],
    ids=["schema-usage", "function-callable-through-public", "owned-relation", "table-wide"],
)
def test_upgrade_refuses_what_the_final_state_would_report_too(
    at_parent: Engine, alembic_config: Config, grant: str, named: str
) -> None:
    run(at_parent, *grant.split("; "))

    with pytest.raises(RuntimeError, match="provisioning privileges") as caught:
        command.upgrade(alembic_config, REVISION)

    assert named in str(caught.value)
    _unchanged(at_parent)
