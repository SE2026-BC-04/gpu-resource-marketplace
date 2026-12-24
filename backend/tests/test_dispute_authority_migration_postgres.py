"""``0028_dispute_authority`` (B-DIS G3) on real PostgreSQL: upgrade, downgrade, effective ACL, guards, readiness.

Scoped by ``DEC-P3-BDIS-G3-01``. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are
NOT_RUN. The revision is exercised on a disposable database only; nothing here touches a deployed database.
"""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine

from dispute_pg_support import AUTHORITY_GRANTS, insert_open_dispute, seed_job
from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.rollout_readiness import ProblemCode
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins and script are fixtures
    Logins,
    blocked_with,
    logins,
    owner,
    probe,
    run,
    script,
)

REVISION = "0028_dispute_authority"
PARENT = "0027_settlement_obligation"
ROLES = ("gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app", "gpm_purge_rw")
TABLES = ("signed_results", "disputes", "job_reputation_contributions", "worker_reputation_aggregates", "retention_exceptions")
TRIGGERS = (
    ("job_reputation_contributions", "trg_job_reputation_contributions_guard_update", 19, False),
    ("job_reputation_contributions", "trg_job_reputation_contributions_check_correction", 17, True),
    ("disputes", "trg_disputes_check_resolution", 17, True),
    ("worker_reputation_aggregates", "trg_worker_reputation_aggregates_guard_update", 19, False),
)


def column_rights(owner: Engine) -> set[tuple[str, str, str, str]]:
    """(role, table, column, privilege) of every column privilege the runtime roles hold, inherited ones included."""
    with owner.connect() as connection:
        return {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT r.rolname, c.relname, a.attname, p.privilege FROM pg_roles r"
                    " CROSS JOIN pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped"
                    " CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('REFERENCES')) AS p(privilege)"
                    " WHERE r.rolname = ANY(:roles) AND c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:tables)"
                    " AND has_column_privilege(r.rolname, c.oid, a.attnum, p.privilege)"
                ),
                {"roles": list(ROLES), "tables": list(TABLES)},
            )
        }


def table_rights(owner: Engine) -> set[tuple[str, str, str]]:
    with owner.connect() as connection:
        return {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT r.rolname, t.relname, p.privilege FROM pg_roles r CROSS JOIN (VALUES"
                    + ",".join(f"('{table}')" for table in TABLES)
                    + ") AS t(relname) CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE'),"
                    " ('REFERENCES'), ('TRIGGER')) AS p(privilege) WHERE r.rolname = ANY(:roles)"
                    " AND has_table_privilege(r.rolname, 'public.' || t.relname, p.privilege)"
                ),
                {"roles": list(ROLES)},
            )
        }


def expected_delta() -> set[tuple[str, str, str, str]]:
    delta = set()
    for privilege, table, group in AUTHORITY_GRANTS:
        verb, columns = privilege.split(" ", 1)
        for column in (name.strip() for name in columns.strip("()").split(",")):
            delta.add((group, table, column, verb))
            delta.add((group.replace("_rw", "_app"), table, column, verb))  # the login inherits its group
    return delta


def triggers(owner: Engine) -> dict[str, tuple[object, ...]]:
    with owner.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT t.tgname, c.relname, t.tgtype, t.tgenabled, t.tgdeferrable AND t.tginitdeferred, t.tgqual IS NOT NULL,"
                " p.proname, p.prosecdef, p.proconfig, p.proowner = c.relowner, p.prosrc,"
                " p.proacl IS NOT NULL AND NOT EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0)"
                " FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_proc p ON p.oid = t.tgfoid"
                " WHERE NOT t.tgisinternal AND t.tgname = ANY(:names)"
            ),
            {"names": [name for _, name, _, _ in TRIGGERS]},
        )
        return {row[0]: tuple(row[1:]) for row in rows}


@pytest.fixture
def at_parent(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, PARENT)
    return owner


def test_the_revision_is_the_single_head_on_the_accepted_parent(script) -> None:  # noqa: ANN001, F811
    module = script.get_revision(REVISION).module

    assert script.get_heads() == ["0031_dispute_evidence_version"]
    assert script.get_revision(REVISION).down_revision == PARENT
    assert module.APPROVED_HEADS == (REVISION, "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
    assert readiness.AUTHORITY_REVISION == REVISION


def test_the_upgrade_adds_exactly_the_four_grants_and_the_four_guards(
    at_parent: Engine, alembic_config: Config
) -> None:
    columns, tables = column_rights(at_parent), table_rights(at_parent)
    assert triggers(at_parent) == {}

    command.upgrade(alembic_config, REVISION)

    assert column_rights(at_parent) - columns == expected_delta()
    assert columns - column_rights(at_parent) == set()
    assert table_rights(at_parent) == tables  # no table-level privilege, no INSERT or DELETE, nothing for the purge group
    found = triggers(at_parent)
    assert set(found) == {name for _, name, _, _ in TRIGGERS}


def test_the_guards_are_pinned_exactly(at_parent: Engine, alembic_config: Config, script) -> None:  # noqa: ANN001, F811
    command.upgrade(alembic_config, REVISION)
    bodies = {name: body for name, (_, body) in script.get_revision(REVISION).module.BODIES.items()}
    found = triggers(at_parent)

    for table, name, kind, deferred in TRIGGERS:
        (relation, tgtype, enabled, is_deferred, _when, function, definer, config, owned, source, no_public) = found[name]
        assert (relation, tgtype, enabled, is_deferred) == (table, kind, "O", deferred), name
        assert definer is False and config == ["search_path=pg_catalog"], name  # SECURITY INVOKER, fixed search_path
        assert owned is True and no_public is True, name  # owned by the table owner, no PUBLIC EXECUTE
        assert source == bodies[function], name
    # only the resolution guard is conditional
    assert [name for name, row in found.items() if row[4]] == ["trg_disputes_check_resolution"]


def test_the_next_retry_column_keeps_its_null_first_due_contract(at_parent: Engine, alembic_config: Config) -> None:
    seeded = seed_job(at_parent)
    dispute = insert_open_dispute(at_parent, seeded)

    command.upgrade(alembic_config, REVISION)

    with at_parent.connect() as connection:
        default = connection.execute(
            text(
                "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a ON a.attrelid = d.adrelid"
                " AND a.attnum = d.adnum WHERE d.adrelid = 'public.disputes'::regclass AND a.attname = 'next_retry_at'"
            )
        ).scalar_one_or_none()
        row = connection.execute(
            text("SELECT status, next_retry_at, resolution_attempts FROM disputes WHERE id = :d"), {"d": dispute}
        ).one()
    assert default is None  # no default
    assert tuple(row) == ("OPEN", None, 0)  # no backfill: the existing row is untouched and due


def test_the_downgrade_removes_only_its_own_rights_and_guards_and_keeps_every_row(
    at_parent: Engine, alembic_config: Config, logins: Logins  # noqa: F811
) -> None:
    columns, tables = column_rights(at_parent), table_rights(at_parent)
    inherited = {(role, "disputes", column, "SELECT") for role in ("gpm_manager_rw", "gpm_manager_app")
                 for column in ("id", "job_id", "status", "decision")}
    assert inherited <= columns  # 0027 owns these; 0028 must not revoke them.
    command.upgrade(alembic_config, REVISION)
    seeded = seed_job(at_parent)
    dispute = insert_open_dispute(at_parent, seeded)
    logins.dispose()

    command.downgrade(alembic_config, PARENT)

    assert column_rights(at_parent) == columns  # every inherited grant stays, the four increments are gone
    assert inherited <= column_rights(at_parent)
    assert table_rights(at_parent) == tables
    assert triggers(at_parent) == {}
    with at_parent.connect() as connection:
        functions = connection.execute(
            text("SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:n)"),
            {"n": list(readiness.AUTHORITY_FINGERPRINTS)},
        ).scalar_one()
        stored = connection.execute(text("SELECT count(*) FROM disputes WHERE id = :d"), {"d": dispute}).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert (functions, stored, version) == (0, 1, PARENT)

    command.upgrade(alembic_config, REVISION)  # and up again
    assert column_rights(at_parent) - columns == expected_delta()


@pytest.mark.parametrize("planted", ("function", "wrong_revision"))
def test_a_drifted_starting_point_refuses_the_revision_as_a_whole(
    at_parent: Engine, alembic_config: Config, planted: str
) -> None:
    if planted == "function":
        run(
            at_parent,
            "CREATE FUNCTION public.fn_disputes_check_resolution() RETURNS trigger LANGUAGE plpgsql AS"
            " $$ BEGIN RETURN NULL; END; $$",
        )
    else:
        run(at_parent, "UPDATE public.alembic_version SET version_num = '0023_escrow_intent_schema'")
    before = column_rights(at_parent)

    with pytest.raises(Exception):  # noqa: B017, PT011 - any refusal; the assertions below prove nothing changed
        command.upgrade(alembic_config, REVISION)

    assert column_rights(at_parent) == before
    assert set(triggers(at_parent)) == set()


def test_the_revision_needs_a_live_connection(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)


# ---------------------------------------------------------------------------------------------- readiness


@pytest.fixture
def at_head(at_parent: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, REVISION)
    return at_parent


def test_a_database_at_the_revision_is_ready_and_the_parent_is_still_ready(
    owner: Engine, logins: Logins, alembic_config: Config, script  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    assert probe(logins, script).problems == ()
    command.upgrade(alembic_config, REVISION)
    assert probe(logins, script).problems == ()


@pytest.mark.parametrize(
    ("table", "trigger"),
    [(table, name) for table, name, _, _ in TRIGGERS],
)
def test_readiness_reports_a_disabled_or_missing_guard(
    at_head: Engine, logins: Logins, script, table: str, trigger: str  # noqa: F811
) -> None:
    run(at_head, f"ALTER TABLE public.{table} DISABLE TRIGGER {trigger}")
    blocked_with(probe(logins, script), ProblemCode.GUARD_DISABLED, trigger)
    run(at_head, f"ALTER TABLE public.{table} ENABLE TRIGGER {trigger}")
    assert probe(logins, script).problems == ()
    run(at_head, f"DROP TRIGGER {trigger} ON public.{table}")
    blocked_with(probe(logins, script), ProblemCode.GUARD_MISSING, trigger)


def test_readiness_reports_a_rewritten_guard_function_and_a_bystander_trigger(
    at_head: Engine, logins: Logins, script  # noqa: F811
) -> None:
    run(
        at_head,
        "CREATE OR REPLACE FUNCTION public.fn_worker_reputation_aggregates_guard_update() RETURNS trigger"
        " LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$ BEGIN RETURN NEW; END; $$",
    )
    blocked_with(probe(logins, script), ProblemCode.GUARD_FUNCTION_BODY, "trg_worker_reputation_aggregates_guard_update")

    run(
        at_head,
        "CREATE FUNCTION public.fn_bystander() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$",
        "CREATE TRIGGER trg_bystander BEFORE UPDATE ON public.worker_reputation_aggregates"
        " FOR EACH ROW EXECUTE FUNCTION public.fn_bystander()",
    )
    blocked_with(probe(logins, script), ProblemCode.UNEXPECTED_TRIGGER, "worker_reputation_aggregates")


def test_readiness_reports_a_widened_runtime_grant(at_head: Engine, logins: Logins, script) -> None:  # noqa: F811
    run(at_head, "GRANT SELECT (reason) ON public.disputes TO gpm_manager_rw")

    assert not probe(logins, script).ready
