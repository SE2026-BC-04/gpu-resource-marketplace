"""B-ADMIT reconciliation of the landed migration ``0026_b_admit_admission`` at the current Alembic head
(``DEC-P3-BADMIT-G3-RECONCILE-01``).

A fresh disposable database goes through the canonical path (role bootstrap, then ``alembic upgrade head``). Nothing from
``b_admit_candidate_sql.py`` is installed: this is the migrated schema as it ships, with the pin, freshness, cutover and
abort parameters intentionally inert. The tests read the catalog and call the adapters under the real ``gpm_api_app`` and
``gpm_manager_app`` logins. They add no SQL, no grant and no migration. Skipped with the shared NOT_RUN reason when no
disposable cluster is set.

Written, not verified: CI is the test run.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import MANAGER_LOGIN, Logins, logins, owner, script  # noqa: F401 - fixtures

from gpu_marketplace.common.admission_capability import ABORT_SIGNATURE, ADMIT_SIGNATURE, OWNER, OWNER_GRANTS
from gpu_marketplace.common.rollout_readiness import admission_problems
from gpu_marketplace.escrow_intents.admission import AbortResult, AdmitResult
from gpu_marketplace.repositories.escrow_admission import PostgresIntentAbort, PostgresIntentAdmission
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, MANAGER_IDENTITY, PostgresUnitOfWork

HEAD = "0031_dispute_evidence_version"
LANDED = "0026_b_admit_admission"

FUNCTIONS = (
    "fn_admit_intent",
    "fn_abort_intent",
    "fn_job_escrow_pin",
    "fn_registry_pin",
    "fn_registry_freshness_bound",
    "fn_funded_cutover_seq",
    "fn_intent_abort_authorized",
    "fn_escrow_intents_guard_decision",
    "fn_escrow_intents_admitted_consistency",
    "fn_jobs_funded_consistency",
)
TRIGGERS = (
    ("jobs", "trg_jobs_funded_consistency"),
    ("escrow_intents", "trg_escrow_intents_admitted_consistency"),
    ("escrow_intents", "trg_escrow_intents_guard_decision"),
)
RUNTIME_ONLY_REFUSED = (
    "public.fn_job_escrow_pin()",
    "public.fn_registry_pin()",
    "public.fn_registry_freshness_bound()",
    "public.fn_intent_abort_authorized()",
    "public.fn_escrow_intents_guard_decision()",
)


@pytest.fixture
def at_head(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, "head")
    return owner


def units(logins: Logins) -> tuple[PostgresUnitOfWork, PostgresUnitOfWork]:  # noqa: F811
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    manager = logins.track(create_engine(logins.url(MANAGER_LOGIN)))
    return (
        PostgresUnitOfWork(sessionmaker(api), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000),
        PostgresUnitOfWork(
            sessionmaker(manager), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
        ),
    )


# --- RC-01: the revision chain ----------------------------------------------------------------------------------------


def test_rc01_there_is_one_head_it_is_the_expected_one_and_the_landed_revision_is_below_it(
    at_head: Engine, script: ScriptDirectory  # noqa: F811
) -> None:
    assert script.get_heads() == [HEAD]
    assert LANDED in {revision.revision for revision in script.walk_revisions()}
    with at_head.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [HEAD]


# --- RC-02: what is installed -----------------------------------------------------------------------------------------


def test_rc02_the_functions_and_triggers_are_installed_once_the_two_capabilities_under_the_dedicated_owner(at_head: Engine) -> None:
    with at_head.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname, pg_get_userbyid(p.proowner) AS owner FROM pg_proc p"
                " WHERE p.pronamespace = 'public'::regnamespace AND p.proname = ANY(CAST(:names AS text[]))"
            ),
            {"names": list(FUNCTIONS)},
        ).all()
        triggers = {
            (row.relname, row.tgname)
            for row in connection.execute(
                text(
                    "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
                    " WHERE NOT t.tgisinternal AND t.tgname = ANY(CAST(:names AS text[]))"
                ),
                {"names": [name for _, name in TRIGGERS]},
            )
        }
    assert sorted(row.proname for row in rows) == sorted(FUNCTIONS)  # present, and no overload twice
    # Only the two capabilities belong to the dedicated owner (``OWNED_FUNCTIONS``). The pin, freshness, cutover and abort
    # gate bodies and the three trigger functions stay with the migration role: the deployment and G4 replace them, and no
    # runtime role or the admission owner may own them.
    owners = {row.proname: row.owner for row in rows}
    assert owners["fn_admit_intent"] == owners["fn_abort_intent"] == OWNER
    with at_head.connect() as connection:
        migration_role = connection.execute(text("SELECT current_user")).scalar_one()
    others = {name: who for name, who in owners.items() if name not in ("fn_admit_intent", "fn_abort_intent")}
    assert len(others) == 8 and set(others.values()) == {migration_role}
    assert migration_role not in (OWNER, "gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app")
    assert triggers == set(TRIGGERS)


def test_rc02_the_two_capabilities_are_security_definer_with_a_pinned_search_path(at_head: Engine) -> None:
    with at_head.connect() as connection:
        for signature in (ADMIT_SIGNATURE, ABORT_SIGNATURE):
            row = connection.execute(
                text("SELECT prosecdef, proconfig FROM pg_proc WHERE oid = CAST(:sig AS regprocedure)"),
                {"sig": signature},
            ).one()
            assert row.prosecdef is True and list(row.proconfig or []) == ["search_path=pg_catalog, pg_temp"]


def test_rc02_the_readiness_probe_accepts_exactly_what_is_installed(at_head: Engine) -> None:
    with at_head.connect() as connection:
        assert admission_problems(connection) == []


# --- RC-03: owner and effective ACL -----------------------------------------------------------------------------------


def test_rc03_effective_execute_is_exactly_admit_for_api_and_abort_for_manager_and_never_public(at_head: Engine) -> None:
    with at_head.connect() as connection:
        public = connection.execute(
            text(
                "SELECT count(*) FROM pg_proc p CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,"
                " acldefault('f', p.proowner))) x WHERE p.pronamespace = 'public'::regnamespace"
                " AND p.proname = ANY(CAST(:names AS text[])) AND x.grantee = 0"
            ),
            {"names": list(FUNCTIONS)},
        ).scalar_one()
        effective = {
            (role, function): connection.execute(
                text("SELECT has_function_privilege(:role, CAST(:function AS regprocedure), 'EXECUTE')"),
                {"role": role, "function": function},
            ).scalar_one()
            for role in ("gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app")
            for function in (ADMIT_SIGNATURE, ABORT_SIGNATURE, "public.fn_funded_cutover_seq()", *RUNTIME_ONLY_REFUSED)
        }
    assert public == 0
    for role in ("gpm_api_rw", "gpm_api_app"):
        assert effective[(role, ADMIT_SIGNATURE)] and not effective[(role, ABORT_SIGNATURE)]
    for role in ("gpm_manager_rw", "gpm_manager_app"):
        assert effective[(role, ABORT_SIGNATURE)] and not effective[(role, ADMIT_SIGNATURE)]
    for (role, function), allowed in effective.items():
        if function in RUNTIME_ONLY_REFUSED:
            assert not allowed, (role, function)  # the pin, freshness and gate bodies are the owner's alone
    assert effective[("gpm_api_rw", "public.fn_funded_cutover_seq()")]  # the Job trigger's WHEN needs it
    assert not effective[("gpm_manager_rw", "public.fn_funded_cutover_seq()")]


def test_rc03_the_owner_is_nologin_unlinked_and_holds_exactly_the_derived_columns_and_not_the_worker_account(
    at_head: Engine, logins: Logins  # noqa: F811
) -> None:
    expected = {(privilege, table, column) for privilege, table, columns in OWNER_GRANTS for column in columns}
    with at_head.connect() as connection:
        role = connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication,"
                " (SELECT count(*) FROM pg_auth_members WHERE roleid = r.oid OR member = r.oid) AS links"
                " FROM pg_roles r WHERE rolname = :owner"
            ),
            {"owner": OWNER},
        ).one()
        columns = {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT x.privilege_type, c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
                    " CROSS JOIN LATERAL aclexplode(a.attacl) x WHERE x.grantee = CAST(:owner AS regrole)"
                ),
                {"owner": OWNER},
            )
        }
        table_wide = connection.execute(
            text("SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x WHERE x.grantee = CAST(:owner AS regrole)"),
            {"owner": OWNER},
        ).scalar_one()
        worker_account = connection.execute(
            text("SELECT has_column_privilege(:owner, 'public.workers', 'user_id', 'SELECT')"), {"owner": OWNER}
        ).scalar_one()
    assert tuple(role) == (False, False, False, False, False, False, 0)
    assert columns == expected and table_wide == 0
    assert worker_account is False  # TV1's ACL decision: NEW funded admission stays fail-closed until a separate review
    for login in (API_LOGIN, MANAGER_LOGIN):
        engine = logins.track(create_engine(logins.url(login)))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.exec_driver_sql(f"SET ROLE {OWNER}")


# --- RC-04: the intentionally inert configuration ---------------------------------------------------------------------


def test_rc04_the_pin_freshness_cutover_and_abort_parameters_are_inert(at_head: Engine) -> None:
    with at_head.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM public.fn_job_escrow_pin()")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM public.fn_registry_pin()")).scalar_one() == 0
        assert connection.execute(text("SELECT public.fn_registry_freshness_bound()")).scalar_one() is None
        assert connection.execute(text("SELECT public.fn_funded_cutover_seq()")).scalar_one() is None
        assert connection.execute(text("SELECT public.fn_intent_abort_authorized()")).scalar_one() is False


# --- RC-05: the adapters under the real logins, with no fixture SQL ---------------------------------------------------


def test_rc05_the_adapters_run_under_the_real_logins_admit_finds_nothing_and_abort_fails_closed(
    at_head: Engine, logins: Logins  # noqa: F811
) -> None:
    api, manager = units(logins)
    assert (
        PostgresIntentAdmission(api).admit(intent_id=uuid4(), client_id=uuid4(), correlation_id=uuid4()).result
        is AdmitResult.INTENT_NOT_FOUND
    )
    # The shipped abort gate is false and is read before the intent: an abort fails closed (NOT_ELIGIBLE), even for an id
    # that does not exist. INTENT_NOT_FOUND is what the active gate would say.
    assert PostgresIntentAbort(manager).abort(intent_id=uuid4()).result is AbortResult.NOT_ELIGIBLE


@pytest.mark.parametrize(
    ("login", "statement"),
    [
        (API_LOGIN, "SELECT public.fn_job_escrow_pin()"),
        (API_LOGIN, "SELECT public.fn_registry_freshness_bound()"),
        (API_LOGIN, "SELECT public.fn_abort_intent(gen_random_uuid())"),
        (MANAGER_LOGIN, "SELECT public.fn_job_escrow_pin()"),
        (
            MANAGER_LOGIN,
            "SELECT public.fn_admit_intent(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),"
            " gen_random_uuid(), 1, 1, 1, 'x', 'x', 'x', 'x')",
        ),
        (API_LOGIN, "UPDATE public.escrow_intents SET state = 'ADMITTED'"),
        (MANAGER_LOGIN, "UPDATE public.escrow_intents SET state = 'ABORTED_NO_JOB'"),
    ],
)
def test_rc05_a_runtime_login_cannot_reach_the_other_capability_the_inert_inputs_or_the_decision_columns(
    at_head: Engine, logins: Logins, login: str, statement: str  # noqa: F811
) -> None:
    engine = logins.track(create_engine(logins.url(login)))
    with pytest.raises(DBAPIError, match="permission denied"), engine.begin() as connection:
        connection.exec_driver_sql(statement)
