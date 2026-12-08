"""R180-07: the Worker key writer binds to schema ``public`` and to the approved provisioning identity.

TV1 #180 comment 7482156136; reproduced by TV2 on the landed writer (#180 comment 7481485905): under a hostile
``search_path`` ``register`` reported ``REGISTERED`` while ``public.worker_public_keys`` stayed empty, and the writer
accepted a login holding extra roles.

The real writer runs through the reserved login ``gpm_provision_app``, created for one test and dropped again (roles
are cluster-wide). Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from db_safety import TestDatabase
from gpu_marketplace.key_provisioning.security_hold import WorkerSecurityHoldV1
from gpu_marketplace.key_provisioning.service import (
    KeyLifecycleError,
    KeyMaterialV1,
    WorkerKeyLifecycleV1,
)
from key_lifecycle_fakes import material
from key_lifecycle_roles import temporary_role, writer_connect
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.pool import NullPool
from test_key_provisioning_role_postgres import GROUP, LOGIN, provisioning_login, run
from test_schema_constraints import add_job, add_listing, add_user, add_worker

BUDGETS = {"lock_timeout_ms": 5000, "statement_timeout_ms": 5000}
UNRELATED = "gpm_t_unrelated"
SHADOW_TABLES = (
    "CREATE {kind} workers (id uuid PRIMARY KEY)",
    "CREATE {kind} jobs (id uuid, worker_id uuid, status text)",
    (
        "CREATE {kind} worker_public_keys (key_id uuid PRIMARY KEY, worker_id uuid, public_key_raw bytea, "
        "retired_at timestamptz)"
    ),
)
OPERATIONS = ("register", "rotate", "complete_rotation", "retire")


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def writer(connect: Callable, role: str = LOGIN) -> WorkerKeyLifecycleV1:
    return WorkerKeyLifecycleV1(connect, expected_db_role=role, **BUDGETS)


def new_worker(owner: Engine) -> UUID:
    with owner.begin() as connection:
        return UUID(add_worker(connection)[1])


def running_job(owner: Engine, worker_id: UUID) -> None:
    with owner.begin() as connection:
        listing_id = add_listing(connection, str(worker_id))
        job_id = add_job(connection, add_user(connection, "CLIENT"), listing_id, str(worker_id))
        connection.execute(
            text("UPDATE jobs SET status = 'RUNNING', started_at = clock_timestamp() WHERE id = :j"), {"j": job_id}
        )


def public_keys(owner: Engine, worker_id: UUID) -> dict[UUID, bool]:
    """``key_id -> active`` as ``public.worker_public_keys`` has it."""
    with owner.connect() as connection:
        rows = connection.execute(
            text("SELECT key_id, retired_at IS NULL FROM public.worker_public_keys WHERE worker_id = :w"),
            {"w": worker_id},
        )
        return {UUID(str(key)): active for key, active in rows}


def prepare(login: Engine, worker_id: UUID, operation: str) -> tuple[Callable, dict[UUID, bool]]:
    """The key state ``operation`` starts from, the call, and what ``public`` must hold afterwards."""
    k1, k2 = material(worker_id), material(worker_id)
    keys = writer(login.connect)
    if operation == "register":
        return (lambda w: w.register(k1)), {k1.key_id: True}
    keys.register(k1)
    if operation == "rotate":
        return (lambda w: w.rotate(k2, expected_active_key_id=k1.key_id)), {k1.key_id: True, k2.key_id: True}
    if operation == "retire":
        return (lambda w: w.retire(worker_id, k1.key_id)), {k1.key_id: False}
    keys.rotate(k2, expected_active_key_id=k1.key_id)
    return (
        lambda w: w.complete_rotation(worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True)
    ), {k1.key_id: False, k2.key_id: True}


# --- namespace ---------------------------------------------------------------------------------


@contextmanager
def shadow_schema(owner: Engine, search_path: str) -> Iterator[None]:
    """Tables with the same names in another schema, put first for the login by its role setting."""
    run(
        owner,
        "CREATE SCHEMA shadow",
        *(statement.format(kind="TABLE").replace("TABLE ", "TABLE shadow.") for statement in SHADOW_TABLES),
        f"GRANT USAGE ON SCHEMA shadow TO {LOGIN}",
        f"GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA shadow TO {LOGIN}",
        f"ALTER ROLE {LOGIN} SET search_path = {search_path}",
    )
    try:
        yield
    finally:
        run(owner, "DROP SCHEMA shadow CASCADE")


def shadow_rows(owner: Engine) -> set[tuple]:
    """Every shadow key row, so that an added row and a retirement are both visible."""
    with owner.connect() as connection:
        return {
            tuple(row) for row in connection.execute(
                text("SELECT key_id, worker_id, retired_at FROM shadow.worker_public_keys")
            )
        }


@pytest.mark.parametrize("operation", OPERATIONS)
def test_a_shadow_schema_first_in_the_search_path_is_not_read_or_written(
    owner: Engine, test_database: TestDatabase, operation: str
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        call, expected = prepare(login, worker_id, operation)
        with shadow_schema(owner, "shadow, public"):
            run(owner, f"INSERT INTO shadow.workers VALUES ('{worker_id}')")
            if operation != "register":  # the shadow believes the same keys exist
                run(
                    owner,
                    "INSERT INTO shadow.worker_public_keys SELECT key_id, worker_id, public_key_raw, retired_at "
                    "FROM public.worker_public_keys",
                )
            before = shadow_rows(owner)
            call(writer(login.connect))
            assert shadow_rows(owner) == before
    assert public_keys(owner, worker_id) == expected


@pytest.mark.parametrize("operation", OPERATIONS)
def test_temporary_tables_of_the_same_names_are_not_read_or_written(
    owner: Engine, test_database: TestDatabase, operation: str
) -> None:
    worker_id = new_worker(owner)
    database = f'"{test_database.database}"'
    with provisioning_login(owner, test_database) as login:
        call, expected = prepare(login, worker_id, operation)

        def shadowed() -> Connection:
            connection = login.connect()
            for statement in SHADOW_TABLES:
                connection.exec_driver_sql(statement.format(kind="TEMPORARY TABLE"))
            connection.commit()
            return connection

        run(owner, f"GRANT TEMPORARY ON DATABASE {database} TO {LOGIN}")  # the login has none by default
        try:
            call(writer(shadowed))
        finally:
            run(owner, f"REVOKE TEMPORARY ON DATABASE {database} FROM {LOGIN}")
    assert public_keys(owner, worker_id) == expected


@pytest.mark.parametrize("operation", ["retire", "complete_rotation"])
def test_a_shadow_jobs_table_cannot_hide_a_running_job(
    owner: Engine, test_database: TestDatabase, operation: str
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        call, _ = prepare(login, worker_id, operation)
        before = public_keys(owner, worker_id)
        running_job(owner, worker_id)
        with shadow_schema(owner, "shadow, public"):
            run(
                owner,
                f"INSERT INTO shadow.workers VALUES ('{worker_id}')",
                "INSERT INTO shadow.worker_public_keys SELECT key_id, worker_id, public_key_raw, retired_at "
                "FROM public.worker_public_keys",
            )
            run(owner, "DROP TABLE shadow.worker_public_keys")  # only jobs and workers shadow
            with pytest.raises(KeyLifecycleError) as refused:
                call(writer(login.connect))
    assert refused.value.code == "JOB_RUNNING" and public_keys(owner, worker_id) == before


def test_shadow_functions_ahead_of_pg_catalog_are_not_called(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        call, _ = prepare(login, worker_id, "retire")
        with shadow_schema(owner, "shadow, pg_catalog, public"):
            run(
                owner,
                "CREATE FUNCTION shadow.clock_timestamp() RETURNS timestamptz LANGUAGE sql "
                "AS $$ SELECT timestamptz '1999-01-01' $$",
                "CREATE FUNCTION shadow.set_config(text, text, boolean) RETURNS text LANGUAGE plpgsql "
                "AS $$ BEGIN RAISE EXCEPTION 'shadow'; END $$",
                "CREATE FUNCTION shadow.pg_has_role(name, oid, text) RETURNS boolean LANGUAGE sql "
                "AS $$ SELECT false $$",
                f"GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA shadow TO {LOGIN}",
            )
            call(writer(login.connect))
    with owner.connect() as connection:
        years = connection.execute(
            text("SELECT extract(year FROM retired_at) FROM public.worker_public_keys WHERE worker_id = :w"),
            {"w": worker_id},
        ).scalars().all()
    assert len(years) == 1 and years[0] > 1999


# --- identity ----------------------------------------------------------------------------------


def refused_identity(connect: Callable, role: str, owner: Engine, item: KeyMaterialV1) -> None:
    with pytest.raises(KeyLifecycleError) as refused:
        writer(connect, role).register(item)
    assert refused.value.code == "IDENTITY_NOT_ALLOWED"
    assert public_keys(owner, item.worker_id) == {}


def test_the_group_is_refused_even_when_named_as_the_expected_role(owner: Engine) -> None:
    item = material(new_worker(owner))
    refused_identity(writer_connect(owner, GROUP), GROUP, owner, item)


@pytest.mark.parametrize("member", [True, False], ids=["member_of_the_group", "direct_grants_only"])
def test_another_login_is_refused_under_its_own_name(
    owner: Engine, test_database: TestDatabase, member: bool
) -> None:
    item = material(new_worker(owner))
    name, password = f"gpm_t_{uuid4().hex[:10]}", secrets.token_hex(16)
    grants = [f"GRANT {GROUP} TO {name}"] if member else [
        f"GRANT USAGE ON SCHEMA public TO {name}",
        f"GRANT CONNECT ON DATABASE \"{test_database.database}\" TO {name}",
        f"GRANT SELECT (id) ON workers TO {name}",
        f"GRANT SELECT (worker_id, status) ON jobs TO {name}",
        f"GRANT SELECT, INSERT ON worker_public_keys TO {name}",
    ]
    run(owner, f"CREATE ROLE {name} LOGIN PASSWORD '{password}'", *grants)
    engine = create_engine(
        make_url(test_database.url).set(username=name, password=password).render_as_string(hide_password=False),
        poolclass=NullPool,
    )
    try:
        refused_identity(engine.connect, name, owner, item)
    finally:
        engine.dispose()
        run(owner, f"DROP OWNED BY {name}", f"DROP ROLE {name}")


DRIFTS = {
    "pg_write_all_data": ([f"GRANT pg_write_all_data TO {LOGIN}"], []),
    "recovery_executor": ([f"GRANT gpm_recovery_executor TO {LOGIN}"], []),
    "recovery_owner": ([f"GRANT gpm_recovery_owner TO {LOGIN}"], []),
    "unrelated_role": ([f"GRANT {UNRELATED} TO {LOGIN}"], []),
    "role_inherited_through_the_group": ([f"GRANT {UNRELATED} TO {GROUP}"], [f"REVOKE {UNRELATED} FROM {GROUP}"]),
    "intermediate_role_beside_the_group": ([f"GRANT {GROUP} TO {UNRELATED}", f"GRANT {UNRELATED} TO {LOGIN}"], []),
    "group_only_through_an_intermediate_role": (
        [f"REVOKE {GROUP} FROM {LOGIN}", f"GRANT {GROUP} TO {UNRELATED}", f"GRANT {UNRELATED} TO {LOGIN}"], [],
    ),
    "admin_option_on_the_group": ([f"GRANT {GROUP} TO {LOGIN} WITH ADMIN OPTION"], []),
    "set_false_on_the_group": ([f"GRANT {GROUP} TO {LOGIN} WITH SET FALSE"], []),
    "inherit_false_on_the_group": ([f"GRANT {GROUP} TO {LOGIN} WITH INHERIT FALSE"], []),
    "no_direct_membership": ([f"REVOKE {GROUP} FROM {LOGIN}"], []),
}
# Without the inherited membership the login cannot even reach the identity check: give it the plain access directly.
LOSES_CONNECT = ("inherit_false_on_the_group", "no_direct_membership")


@pytest.mark.parametrize("drift", list(DRIFTS))
def test_any_membership_beyond_the_approved_one_is_refused(
    owner: Engine, test_database: TestDatabase, drift: str
) -> None:
    grants, revokes = DRIFTS[drift]
    worker_id = new_worker(owner)
    item = material(worker_id)
    database = f'"{test_database.database}"'
    if drift in LOSES_CONNECT:
        direct = [f"GRANT CONNECT ON DATABASE {database} TO {{}}", "GRANT USAGE ON SCHEMA public TO {}",
                  "GRANT SELECT (security_hold, security_hold_at, security_hold_version, id) ON workers TO {}"]
        grants = grants + [statement.format(LOGIN) for statement in direct]
        revokes = [statement.format(LOGIN).replace("GRANT", "REVOKE", 1).replace(" TO ", " FROM ")
                   for statement in direct]
    run(owner, f"CREATE ROLE {UNRELATED} NOLOGIN")
    try:
        with provisioning_login(owner, test_database) as login:
            try:
                run(owner, *grants)
                refused_identity(login.connect, LOGIN, owner, item)
                with pytest.raises(KeyLifecycleError) as hold:  # the set-hold writer draws the same boundary
                    WorkerSecurityHoldV1(login.connect, expected_db_role=LOGIN, **BUDGETS).set_hold(
                        worker_id, expected_version=0
                    )
                assert hold.value.code == "IDENTITY_NOT_ALLOWED"
            finally:
                if revokes:
                    run(owner, *revokes)
    finally:
        run(owner, f"DROP ROLE {UNRELATED}")


@pytest.mark.parametrize("named", ["itself", "the_reserved_login"])
def test_a_nologin_role_entered_by_a_superuser_is_refused(owner: Engine, named: str) -> None:
    """R186-01: no identity exception for a role that cannot log in, whatever grants it holds."""
    item = material(new_worker(owner))
    with temporary_role(owner) as role:
        refused_identity(writer_connect(owner, role), role if named == "itself" else LOGIN, owner, item)


def test_a_superuser_session_authorized_as_the_login_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    item = material(new_worker(owner))
    with provisioning_login(owner, test_database):
        refused_identity(writer_connect(owner, LOGIN), LOGIN, owner, item)


def test_the_login_under_set_role_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    item = material(new_worker(owner))
    with provisioning_login(owner, test_database) as login:
        def connect() -> Connection:
            connection = login.connect()
            connection.exec_driver_sql(f"SET ROLE {GROUP}")
            connection.commit()
            return connection

        refused_identity(connect, LOGIN, owner, item)
        refused_identity(connect, GROUP, owner, item)


def test_the_login_as_the_bootstrap_defines_it_runs_the_whole_lifecycle(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        call, expected = prepare(login, worker_id, "complete_rotation")
        assert call(writer(login.connect)).outcome == "RETIRED"
    assert public_keys(owner, worker_id) == expected
