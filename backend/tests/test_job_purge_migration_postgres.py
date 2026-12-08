"""``0015_job_purge`` on real PostgreSQL: upgrade, downgrade, fail-closed preflight and rollout readiness."""

from __future__ import annotations

import hashlib

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.common.rollout_readiness import GUARD_FINGERPRINTS, ProblemCode
from test_job_purge_postgres import GROUP, PURGE_GRANTS
from test_key_provisioning_role_postgres import privileges, run
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    blocked_with,
    logins,
    owner,
    probe,
    rolled_out,
    script,
)

REVISION = "0015_job_purge"
PARENT = "0014_gate_b_recovery"
EXPECTED = {(privilege, table, column) for privilege, table, columns in PURGE_GRANTS for column in columns}


def body(engine: Engine, function: str) -> str:
    with engine.connect() as c:
        source = c.execute(
            text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:f)"), {"f": f"public.{function}()"}
        ).scalar_one_or_none()
    return "" if source is None else hashlib.sha256(source.encode("utf-8")).hexdigest()


def reach(engine: Engine) -> tuple[bool, bool, bool]:
    """(own CONNECT entry, USAGE on schema public, DELETE on jobs)"""
    with engine.connect() as c:
        connect = c.execute(
            text(
                "SELECT count(*) FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee WHERE d.datname = current_database() AND r.rolname = :g"
            ),
            {"g": GROUP},
        ).scalar_one()
        usage = c.execute(
            text(
                "SELECT count(*) FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee WHERE n.nspname = 'public' AND r.rolname = :g"
            ),
            {"g": GROUP},
        ).scalar_one()
        delete = c.execute(
            text("SELECT has_table_privilege(CAST(:g AS name), 'public.jobs', 'DELETE')"), {"g": GROUP}
        ).scalar_one()
    return bool(connect), bool(usage), bool(delete)


def version(engine: Engine) -> str:
    with engine.connect() as c:
        return c.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one()


def test_upgrade_downgrade_and_upgrade_again(owner: Engine, alembic_config: Config) -> None:  # noqa: F811
    command.upgrade(alembic_config, PARENT)
    delete_guard = body(owner, "fn_jobs_guard_delete")
    assert privileges(owner, GROUP) == set()

    command.upgrade(alembic_config, REVISION)
    assert privileges(owner, GROUP) == EXPECTED
    assert reach(owner) == (True, True, True)
    assert body(owner, "fn_jobs_guard_delete") == GUARD_FINGERPRINTS["fn_jobs_guard_delete"] != delete_guard
    assert body(owner, "fn_gpu_listings_refuse_purge") == GUARD_FINGERPRINTS["fn_gpu_listings_refuse_purge"]

    command.downgrade(alembic_config, PARENT)
    assert version(owner) == PARENT
    assert privileges(owner, GROUP) == set()
    assert reach(owner) == (False, False, False)
    assert body(owner, "fn_jobs_guard_delete") == delete_guard
    assert body(owner, "fn_gpu_listings_refuse_purge") == ""

    command.upgrade(alembic_config, REVISION)
    assert privileges(owner, GROUP) == EXPECTED


@pytest.mark.parametrize(
    ("drift", "message"),
    [
        (f"GRANT SELECT (id) ON public.jobs TO {GROUP}", "purge roles hold privileges before the revision"),
        (f"GRANT DELETE ON public.jobs TO {GROUP}", "purge roles hold privileges before the revision"),
        (
            "CREATE OR REPLACE FUNCTION public.fn_jobs_guard_delete() RETURNS trigger LANGUAGE plpgsql "
            "SET search_path = pg_catalog AS 'BEGIN RETURN OLD; END'",
            "a predecessor revision drifted",
        ),
    ],
)
def test_a_drifted_starting_point_refuses_the_revision_as_a_whole(
    owner: Engine, alembic_config: Config, drift: str, message: str  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    run(owner, drift)

    with pytest.raises(RuntimeError, match=message):
        command.upgrade(alembic_config, REVISION)

    assert version(owner) == PARENT
    assert body(owner, "fn_gpu_listings_refuse_purge") == ""


@pytest.mark.parametrize(
    "statement",
    [
        f"GRANT SELECT (client_id) ON public.jobs TO {GROUP}",
        f"REVOKE SELECT (state) ON public.allocations FROM {GROUP}",
        f"REVOKE DELETE ON public.jobs FROM {GROUP}",
        f"GRANT DELETE ON public.workers TO {GROUP}",
    ],
)
def test_readiness_reports_a_purge_privilege_drift(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, statement: str  # noqa: F811
) -> None:
    assert probe(logins, script).ready
    run(rolled_out, statement)

    blocked_with(probe(logins, script), ProblemCode.PURGE_PRIVILEGES)


def test_readiness_reports_a_missing_listing_refusal(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory  # noqa: F811
) -> None:
    run(rolled_out, "DROP TRIGGER trg_gpu_listings_refuse_purge ON public.gpu_listings")

    blocked_with(probe(logins, script), ProblemCode.GUARD_MISSING, "trg_gpu_listings_refuse_purge")
