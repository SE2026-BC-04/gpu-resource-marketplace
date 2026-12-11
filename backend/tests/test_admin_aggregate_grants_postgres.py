"""``0017_admin_aggregate_grants`` on real PostgreSQL: one column read and one count-only view for the API role.

The two grants are written out here on purpose: they are the review artifact, not a copy of the migration's
constants. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from gpu_marketplace.common.rollout_readiness import ProblemCode
from test_key_provisioning_role_postgres import privileges
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    blocked_with,
    logins,
    owner,
    probe,
    rolled_out,
    script,
)

REVISION = "0017_admin_aggregate_grants"
PARENT = "0016_dispute_schema"
API_GROUP = "gpm_api_rw"
API_LOGIN = "gpm_api_app"
OTHER_ROLES = ("gpm_manager_rw", "gpm_manager_app", "gpm_provision_rw", "gpm_purge_rw")
VIEW = "admin_rejected_inbox_count"
NEW = {("SELECT", "signed_results", "job_id"), ("SELECT", VIEW, "rejected_inbox_results")}

ALLOWED = (
    "SELECT count(job_id) FROM signed_results",
    f"SELECT rejected_inbox_results FROM {VIEW}",
)
REFUSED = (
    "SELECT * FROM signed_results",
    "SELECT result_id FROM signed_results",
    "SELECT payload_jcs_raw FROM signed_results",
    "SELECT original_envelope_raw FROM signed_results",
    "SELECT signature_raw FROM signed_results",
    "SELECT * FROM result_inbox",
    "SELECT state FROM result_inbox",
    "SELECT count(*) FROM result_inbox WHERE state = 'REJECTED'",
    "SELECT original_envelope_raw FROM result_inbox",
    "SELECT rejection_code FROM result_inbox",
    "SELECT claimed_job_id FROM result_inbox",
    "UPDATE result_inbox SET state = state",
    "DELETE FROM result_inbox",
    "UPDATE signed_results SET job_id = job_id",
    "DELETE FROM signed_results",
)


@pytest.fixture
def granted(rolled_out: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return rolled_out


def api_privileges(engine: Engine) -> set:
    return privileges(engine, API_GROUP)


def run_as_api(logins: Logins, statement: str) -> None:  # noqa: F811
    with logins.engine(API_LOGIN).connect() as connection:
        connection.execute(text(statement)).close()
        connection.rollback()


def test_upgrade_adds_one_column_and_the_count_view_and_downgrade_removes_them(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    before = api_privileges(owner)
    others = {role: privileges(owner, role) for role in OTHER_ROLES}
    assert not NEW & before

    command.upgrade(alembic_config, REVISION)
    assert api_privileges(owner) == before | NEW
    assert {role: privileges(owner, role) for role in OTHER_ROLES} == others

    command.downgrade(alembic_config, PARENT)
    assert api_privileges(owner) == before


def test_a_database_that_already_holds_a_wider_read_is_refused_unchanged(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    with owner.begin() as c:
        c.execute(text(f"GRANT SELECT ON public.result_inbox TO {API_GROUP}"))
    drifted = api_privileges(owner)

    with pytest.raises(RuntimeError):
        command.upgrade(alembic_config, REVISION)

    assert api_privileges(owner) == drifted


@pytest.mark.parametrize("statement", ALLOWED)
def test_the_api_login_reads_the_column_and_the_count(granted: Engine, logins: Logins, statement: str) -> None:  # noqa: F811
    run_as_api(logins, statement)


@pytest.mark.parametrize("statement", REFUSED)
def test_the_api_login_is_refused_everything_else(granted: Engine, logins: Logins, statement: str) -> None:  # noqa: F811
    with pytest.raises(DBAPIError) as refused:
        run_as_api(logins, statement)

    assert getattr(refused.value.orig, "sqlstate", None) == "42501"


def test_neither_public_nor_the_api_login_holds_a_direct_grant(granted: Engine) -> None:
    with granted.connect() as c:
        direct = c.execute(
            text(
                "SELECT count(*) FROM pg_attribute a JOIN pg_class t ON t.oid = a.attrelid "
                "CROSS JOIN LATERAL aclexplode(a.attacl) AS x "
                "WHERE t.relnamespace = 'public'::regnamespace AND t.relname IN ('signed_results','result_inbox','admin_rejected_inbox_count') "
                "AND x.grantee IN (0, to_regrole(:login)::oid)"
            ),
            {"login": API_LOGIN},
        ).scalar_one()
    assert direct == 0


def test_the_readiness_probe_accepts_the_new_head_and_reports_a_wider_grant(
    granted: Engine, logins: Logins, script  # noqa: ANN001, F811
) -> None:
    assert probe(logins, script).ready
    with granted.begin() as c:
        c.execute(text(f"GRANT SELECT (signature_raw) ON public.signed_results TO {API_GROUP}"))

    assert ProblemCode.PRIVILEGE_MATRIX in {problem.code for problem in probe(logins, script).problems}


def test_the_view_returns_one_count_of_the_rejected_rows_only(granted: Engine, logins: Logins) -> None:  # noqa: F811
    from phase2_pg_support import insert_attempt, insert_inbox, seed_phase1

    with granted.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        seed = seed_phase1(c)
        attempt = insert_attempt(c, seed.job_id)
        insert_inbox(c, seed.job_id, attempt)
        for _ in range(2):
            rejected = insert_inbox(c, seed.job_id, attempt)
            c.execute(
                text(
                    "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'INVALID_SIGNATURE', "
                    "processed_at = clock_timestamp() WHERE id = :id"
                ),
                {"id": rejected},
            )

    with logins.engine(API_LOGIN).connect() as c:
        rows = c.execute(text(f"SELECT * FROM {VIEW}")).mappings().all()

    assert [dict(row) for row in rows] == [{"rejected_inbox_results": 2}]


@pytest.mark.parametrize(
    "statement",
    [
        f"CREATE OR REPLACE VIEW public.{VIEW} AS SELECT count(*) AS rejected_inbox_results FROM public.result_inbox",
        f"ALTER VIEW public.{VIEW} SET (security_invoker = true)",
    ],
)
def test_the_readiness_probe_reports_a_changed_view(
    granted: Engine, logins: Logins, script, statement: str  # noqa: ANN001, F811
) -> None:
    with granted.begin() as c:
        c.execute(text(statement))

    assert ProblemCode.ADMIN_VIEW_SHAPE in {problem.code for problem in probe(logins, script).problems}
