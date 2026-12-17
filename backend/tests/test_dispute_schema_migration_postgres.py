"""``0016_dispute_schema`` on real PostgreSQL: upgrade, downgrade, fail-closed preflight and rollout readiness.

The grant matrix below is written out here on purpose: it is the review artifact, not a copy of the migration's own
constants. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import hashlib

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.rollout_readiness import ProblemCode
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

REVISION = "0016_dispute_schema"
PARENT = "0015_job_purge"
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"
PURGE_GROUP = "gpm_purge_rw"
RUNTIME = (API_GROUP, "gpm_api_app", MANAGER_GROUP, "gpm_manager_app")

DISPUTE_READ = ("id", "job_id", "signed_result_id", "client_id", "reason", "status", "decision", "filed_at",
                "resolved_at", "decision_reason")
DISPUTE_INSERT = ("job_id", "signed_result_id", "client_id", "reason")
EXCEPTION_SELECT = ("job_id", "dispute_id", "status", "reason_code", "detected_at", "warning_due_at",
                    "warning_raised_at", "critical_due_at", "critical_raised_at", "last_retry_at", "resolved_at",
                    "closed_at")
EXCEPTION_INSERT = ("job_id", "dispute_id", "reason_code", "detected_at", "warning_due_at", "critical_due_at")
EXCEPTION_UPDATE = ("status", "warning_raised_at", "critical_raised_at", "last_retry_at", "resolved_at", "closed_at")
API_NEW = (
    {("SELECT", "disputes", c) for c in DISPUTE_READ} | {("INSERT", "disputes", c) for c in DISPUTE_INSERT}
)
MANAGER_NEW = (
    {("SELECT", "retention_exceptions", c) for c in EXCEPTION_SELECT}
    | {("INSERT", "retention_exceptions", c) for c in EXCEPTION_INSERT}
    | {("UPDATE", "retention_exceptions", c) for c in EXCEPTION_UPDATE}
)
NEW_TABLES = ("disputes", "retention_exceptions")


def version(engine: Engine) -> str:
    with engine.connect() as c:
        return c.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one()


def on_new_tables(engine: Engine, role: str) -> set[tuple[str, str, str]]:
    return {entry for entry in privileges(engine, role) if entry[1] in NEW_TABLES}


def exists(engine: Engine, table: str) -> bool:
    with engine.connect() as c:
        return c.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": f"public.{table}"}).scalar_one()


def constraint_names(engine: Engine, table: str) -> set[str]:
    with engine.connect() as c:
        return set(
            c.execute(
                text("SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"), {"t": f"public.{table}"}
            ).scalars()
        )


def body(engine: Engine, function: str) -> str:
    with engine.connect() as c:
        source = c.execute(
            text("SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure(:f)"), {"f": f"public.{function}()"}
        ).scalar_one_or_none()
    return "" if source is None else hashlib.sha256(source.encode("utf-8")).hexdigest()


def seed_dispute(engine: Engine) -> None:
    """One committed Dispute. Triggers are skipped for the seed only: the receipt needs a settlement closure."""
    from phase2_pg_support import insert_attempt, insert_inbox, insert_signed, seed_phase1
    from test_schema_constraints import new_id

    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        seed = seed_phase1(c)
        attempt = insert_attempt(c, seed.job_id)
        result = new_id()
        insert_inbox(c, seed.job_id, attempt, result=result)
        insert_signed(c, seed, attempt, result=result)
        c.execute(
            text("INSERT INTO disputes (job_id, signed_result_id, client_id, reason) VALUES (:j, :r, :c, 'x')"),
            {"j": seed.job_id, "r": result, "c": seed.client_id},
        )


def test_upgrade_downgrade_and_upgrade_again(owner: Engine, alembic_config: Config) -> None:  # noqa: F811
    command.upgrade(alembic_config, PARENT)
    assert not exists(owner, "disputes") and not exists(owner, "retention_exceptions")
    transitional = "ck_job_reputation_contributions_phase2_no_correction"
    assert transitional in constraint_names(owner, "job_reputation_contributions")

    command.upgrade(alembic_config, REVISION)
    assert version(owner) == REVISION
    assert exists(owner, "disputes") and exists(owner, "retention_exceptions")
    final = constraint_names(owner, "job_reputation_contributions")
    assert transitional not in final
    assert {"ck_job_reputation_contributions_correction", "fk_job_reputation_contributions_dispute"} <= final
    assert on_new_tables(owner, API_GROUP) == API_NEW
    assert on_new_tables(owner, MANAGER_GROUP) == MANAGER_NEW
    assert body(owner, "fn_disputes_guard_update") != ""

    command.downgrade(alembic_config, PARENT)
    assert version(owner) == PARENT
    assert not exists(owner, "disputes") and not exists(owner, "retention_exceptions")
    restored = constraint_names(owner, "job_reputation_contributions")
    assert transitional in restored
    assert not {"ck_job_reputation_contributions_correction", "fk_job_reputation_contributions_dispute"} & restored
    assert body(owner, "fn_disputes_guard_update") == ""
    assert body(owner, "fn_disputes_guard_delete") == ""
    assert body(owner, "fn_retention_exceptions_guard_update") == ""

    command.upgrade(alembic_config, REVISION)
    assert on_new_tables(owner, API_GROUP) == API_NEW


def test_the_new_privileges_reach_the_runtime_roles_and_nobody_else(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)
    for role, expected in ((API_GROUP, API_NEW), ("gpm_api_app", API_NEW), (MANAGER_GROUP, MANAGER_NEW),
                           ("gpm_manager_app", MANAGER_NEW)):
        assert on_new_tables(owner, role) == expected, role
    assert on_new_tables(owner, PURGE_GROUP) == set()
    with owner.connect() as c:
        # No DELETE, TRUNCATE, REFERENCES or TRIGGER on any new table, and no new role.
        extra = c.execute(
            text(
                "SELECT r.rolname, t.relname, p.privilege FROM unnest(CAST(:roles AS text[])) AS r(rolname) "
                "CROSS JOIN unnest(CAST(:tables AS text[])) AS t(relname) "
                "CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE','REFERENCES','TRIGGER']) AS p(privilege) "
                "WHERE has_table_privilege(CAST(r.rolname AS name), 'public.' || t.relname, p.privilege)"
            ),
            {"roles": [*RUNTIME, PURGE_GROUP], "tables": list(NEW_TABLES)},
        ).all()
        assert extra == []
        roles = set(c.execute(text("SELECT rolname FROM pg_roles WHERE rolname LIKE 'gpm\\_%'")).scalars())
    # ``gpm_admission_owner`` is the dedicated NOLOGIN owner of the B-ADMIT decision functions (DEC-P3-BADMIT-G3-02);
    # the role bootstrap creates it before any revision runs and it holds nothing on the dispute tables.
    roles.discard("gpm_admission_owner")
    assert not {r for r in roles if "adjudicator" in r or "chain" in r or "admission" in r or "maintenance" in r}


def test_the_downgrade_refuses_while_a_dispute_exists(owner: Engine, alembic_config: Config) -> None:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    seed_dispute(owner)

    with pytest.raises(RuntimeError, match="refused"):
        command.downgrade(alembic_config, PARENT)

    assert version(owner) == REVISION
    assert exists(owner, "disputes")


@pytest.mark.parametrize(
    "drift",
    [
        "CREATE TABLE public.disputes (id int)",
        f"GRANT DELETE ON public.jobs TO {API_GROUP}",
        f"GRANT SELECT (job_id) ON public.simulation_references TO {MANAGER_GROUP}",
        f"GRANT SELECT (client_id) ON public.jobs TO {PURGE_GROUP}",
        "CREATE OR REPLACE FUNCTION public.fn_jobs_guard_delete() RETURNS trigger LANGUAGE plpgsql "
        "SET search_path = pg_catalog AS 'BEGIN RETURN OLD; END'",
    ],
)
def test_a_drifted_starting_point_refuses_the_revision_as_a_whole(
    owner: Engine, alembic_config: Config, drift: str  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    run(owner, drift)

    with pytest.raises(RuntimeError, match="refused"):
        command.upgrade(alembic_config, REVISION)

    assert version(owner) == PARENT
    assert body(owner, "fn_disputes_guard_update") == ""
    assert "ck_job_reputation_contributions_phase2_no_correction" in constraint_names(
        owner, "job_reputation_contributions"
    )


def test_a_contribution_that_already_names_a_dispute_refuses_the_revision(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    # The transitional CHECK makes this unreachable through the schema; only a drifted database holds such a row.
    run(owner, "ALTER TABLE public.job_reputation_contributions DROP CONSTRAINT "
               "ck_job_reputation_contributions_phase2_no_correction")
    from phase2_pg_support import contribution_params, CONTRIBUTION_INSERT, seed_phase1

    with owner.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        seed = seed_phase1(c)
        c.execute(
            text(CONTRIBUTION_INSERT),
            contribution_params(seed, effective="WORKER_FAULT", dispute=seed.job_id, version=1),
        )

    with pytest.raises(RuntimeError, match="refused"):
        command.upgrade(alembic_config, REVISION)

    assert version(owner) == PARENT


def test_the_revision_needs_a_live_connection(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)


# -- rollout readiness (decision: the Phase 2 pin and matrix stay; the approved descendant adds its own) ---------------


def test_a_phase2_database_is_still_ready_when_the_repository_head_is_the_descendant(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory  # noqa: F811
) -> None:
    assert script.get_heads() != [PARENT]
    assert probe(logins, script).ready


def test_a_database_at_the_descendant_is_ready_with_its_own_grants(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)

    report = probe(logins, script)

    assert report.ready, report.describe()


@pytest.mark.parametrize(
    "statement",
    [
        f"GRANT SELECT (next_retry_at) ON public.disputes TO {API_GROUP}",
        f"GRANT UPDATE (status) ON public.disputes TO {MANAGER_GROUP}",
        f"GRANT DELETE ON public.disputes TO {MANAGER_GROUP}",
        f"REVOKE INSERT (reason) ON public.disputes FROM {API_GROUP}",
        f"REVOKE UPDATE (closed_at) ON public.retention_exceptions FROM {MANAGER_GROUP}",
        f"GRANT SELECT (id) ON public.disputes TO {PURGE_GROUP}",
    ],
)
def test_readiness_reports_a_drift_of_the_descendant_grants(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, alembic_config: Config, statement: str  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)
    assert probe(logins, script).ready
    run(rolled_out, statement)

    report = probe(logins, script)

    assert not report.ready, statement
    assert {problem.code for problem in report.problems} & {ProblemCode.PRIVILEGE_MATRIX, ProblemCode.PURGE_PRIVILEGES}


def test_readiness_does_not_accept_the_descendant_grants_on_a_phase2_database(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory  # noqa: F811
) -> None:
    # Hand-made tables and grants at 0015 are drift, not the descendant.
    run(rolled_out, "CREATE TABLE public.disputes (id int, status text)", f"GRANT SELECT (id) ON public.disputes TO {API_GROUP}")

    blocked_with(probe(logins, script), ProblemCode.PRIVILEGE_MATRIX)


def test_an_unknown_revision_is_still_a_mismatch(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory  # noqa: F811
) -> None:
    run(rolled_out, "UPDATE public.alembic_version SET version_num = '0099_unknown'")

    blocked_with(probe(logins, script), ProblemCode.REVISION_MISMATCH)


# -- readiness attests the dispute boundary itself, not only the grants (review R206-02) ------------------------------

_RENAMED_BODY = "LANGUAGE plpgsql SET search_path = pg_catalog AS 'BEGIN RETURN OLD; END'"


@pytest.mark.parametrize(
    ("statements", "code"),
    [
        (["DROP TRIGGER trg_disputes_guard_delete ON public.disputes"], ProblemCode.GUARD_MISSING),
        (["DROP TRIGGER trg_disputes_guard_update ON public.disputes"], ProblemCode.GUARD_MISSING),
        (
            ["DROP TRIGGER trg_retention_exceptions_guard_update ON public.retention_exceptions"],
            ProblemCode.GUARD_MISSING,
        ),
        (["ALTER TABLE public.disputes DISABLE TRIGGER trg_disputes_guard_delete"], ProblemCode.GUARD_DISABLED),
        (
            [f"CREATE OR REPLACE FUNCTION public.fn_disputes_guard_delete() RETURNS trigger {_RENAMED_BODY}"],
            ProblemCode.GUARD_FUNCTION_BODY,
        ),
        (["ALTER FUNCTION public.fn_disputes_guard_delete() SECURITY DEFINER"], ProblemCode.GUARD_FUNCTION_ATTRIBUTES),
        (["ALTER FUNCTION public.fn_disputes_guard_update() RESET search_path"], ProblemCode.GUARD_FUNCTION_CONFIG),
        (
            ["GRANT EXECUTE ON FUNCTION public.fn_retention_exceptions_guard_update() TO PUBLIC"],
            ProblemCode.GUARD_FUNCTION_PUBLIC,
        ),
        (
            [
                "DROP TRIGGER trg_disputes_guard_delete ON public.disputes",
                "CREATE TRIGGER trg_disputes_guard_delete BEFORE UPDATE ON public.disputes FOR EACH ROW "
                "EXECUTE FUNCTION public.fn_disputes_guard_delete()",
            ],
            ProblemCode.GUARD_SHAPE,
        ),
        (
            [
                "CREATE TRIGGER trg_disputes_zz BEFORE UPDATE ON public.disputes FOR EACH ROW "
                "EXECUTE FUNCTION public.fn_disputes_guard_update()"
            ],
            ProblemCode.UNEXPECTED_TRIGGER,
        ),
        (["ALTER TABLE public.disputes DROP CONSTRAINT fk_disputes_signed_result"], ProblemCode.DISPUTE_CONSTRAINT_MISSING),
        (
            ["ALTER TABLE public.job_reputation_contributions DROP CONSTRAINT fk_job_reputation_contributions_dispute"],
            ProblemCode.DISPUTE_CONSTRAINT_MISSING,
        ),
        (
            [
                "ALTER TABLE public.job_reputation_contributions DROP CONSTRAINT ck_job_reputation_contributions_correction",
                "ALTER TABLE public.job_reputation_contributions ADD CONSTRAINT "
                "ck_job_reputation_contributions_correction CHECK (correction_version >= 0)",
            ],
            ProblemCode.DISPUTE_CONSTRAINT_SHAPE,
        ),
        (
            [
                "ALTER TABLE public.disputes DROP CONSTRAINT ck_disputes_state",
                "ALTER TABLE public.disputes ADD CONSTRAINT ck_disputes_state CHECK (true) NOT VALID",
            ],
            ProblemCode.DISPUTE_CONSTRAINT_SHAPE,
        ),
        (
            [
                "ALTER TABLE public.retention_exceptions DROP CONSTRAINT fk_retention_exceptions_dispute",
                "ALTER TABLE public.retention_exceptions ADD CONSTRAINT fk_retention_exceptions_dispute "
                "FOREIGN KEY (job_id, dispute_id) REFERENCES public.disputes (job_id, id)",
            ],
            ProblemCode.DISPUTE_CONSTRAINT_SHAPE,
        ),
    ],
)
def test_readiness_reports_a_weakened_dispute_boundary(
    rolled_out: Engine, logins: Logins, script: ScriptDirectory, alembic_config: Config,  # noqa: F811
    statements: list[str], code: ProblemCode,
) -> None:
    command.upgrade(alembic_config, REVISION)
    assert probe(logins, script).ready
    run(rolled_out, *statements)

    report = probe(logins, script)

    assert code in {problem.code for problem in report.problems}, report.describe()


def test_the_readback_rolls_the_revision_back_when_the_boundary_is_not_attested(
    owner: Engine, alembic_config: Config, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    monkeypatch.setattr(
        readiness, "dispute_problems", lambda bind: [readiness.Problem(ProblemCode.GUARD_MISSING, "x")]
    )

    with pytest.raises(RuntimeError, match="refused"):
        command.upgrade(alembic_config, REVISION)

    assert version(owner) == PARENT
    assert not exists(owner, "disputes")


# -- the historical Phase 2 invariant, still true at the Phase 2 revision (review R206-03) ----------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"version": 1},
        {"version": 1, "dispute": "00000000-0000-4000-8000-000000000001"},
        {"dispute": "00000000-0000-4000-8000-000000000001"},
        {"effective": "WORKER_FAULT"},
        {"initial": "WORKER_FAULT", "effective": "SUCCESS"},
        {"initial": "SUCCESS", "effective": "NONE"},
    ],
)
def test_the_phase2_revision_still_refuses_every_correction(
    owner: Engine, alembic_config: Config, overrides: dict  # noqa: F811
) -> None:
    from phase2_pg_support import CONTRIBUTION_INSERT, contribution_params, seed_phase1
    from test_schema_constraints import violated

    command.upgrade(alembic_config, PARENT)
    with owner.connect() as c, c.begin() as transaction:
        seed = seed_phase1(c)
        refused_by = violated(c, CONTRIBUTION_INSERT, **contribution_params(seed, **overrides))
        transaction.rollback()

    assert refused_by == "ck_job_reputation_contributions_phase2_no_correction"
