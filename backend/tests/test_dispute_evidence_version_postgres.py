"""``0031_dispute_evidence_version`` (B-DIS G3, DEC-P3-BDIS-0031-DESIGN-01) on real PostgreSQL.

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. Nothing here touches a
deployed database. Seeds are written by the owner with triggers skipped (``session_replication_role = replica``) where
a settlement closure would otherwise be needed; every behaviour test of a guard runs with the triggers on.

The resolver recheck in ``dispute_resolution.py`` is covered by ``test_dispute_resolution_postgres.py``.
The real finalization, submit and purge writers race the fence in ``test_dispute_evidence_writer_races_postgres.py``, the
admission writer in ``test_dispute_evidence_admission_race_postgres.py``. Not covered (NOT_RUN until its consumer lands): the
isolated reader process. Here the fence is exercised with the owner's re-versioning and a lock-holding session.
"""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from dispute_pg_support import Disputable, blocked_on_lock, insert_open_dispute, seed_job, wait_for
from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.db_roles import role_definition_problems
from gpu_marketplace.common.rollout_readiness import ProblemCode
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins and script are fixtures
    Logins,
    blocked_with,
    catalog_snapshot,
    changed,
    logins,
    owner,
    probe,
    run,
    script,
)

REVISION = "0031_dispute_evidence_version"
PARENT = "0030_c_faucet_store"
READER = "gpm_evidence_reader"
TABLES = ("simulation_references", "signed_results")
FUNCTIONS = ("fn_simulation_references_evidence_guard", "fn_signed_results_evidence_guard")
TRIGGER_NAMES = ("trg_simulation_references_evidence_guard", "trg_signed_results_evidence_guard")
RUNTIME = ("gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app")
DIGEST = "sha256:" + "a" * 64


@pytest.fixture
def at_parent(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, PARENT)
    # reset_schema already drops it; kept so this fixture states the approved pre-install state on its own.
    run(owner, f'REVOKE CONNECT ON DATABASE "{owner.url.database}" FROM {READER}')
    return owner


@pytest.fixture
def at_head(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


def seed_with_reference(engine: Engine) -> Disputable:
    seeded = seed_job(engine)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest)"
                " VALUES (:job, 7, 'v1', 'SUCCESS', :digest)"
            ),
            {"job": seeded.job_id, "digest": DIGEST},
        )
    return seeded


def versions(engine: Engine, job_id: str) -> tuple[uuid.UUID, uuid.UUID]:
    with engine.connect() as connection:
        reference = connection.execute(
            text("SELECT evidence_version FROM simulation_references WHERE job_id = :job"), {"job": job_id}
        ).scalar_one()
        receipt = connection.execute(
            text("SELECT evidence_version FROM signed_results WHERE job_id = :job"), {"job": job_id}
        ).scalar_one()
    return reference, receipt


def refused(error: pytest.ExceptionInfo[DBAPIError], message: str) -> None:
    assert message in str(error.value)


def codes(report: readiness.RolloutReadiness) -> set[ProblemCode]:
    return {problem.code for problem in report.problems}


def fence_key(job_id: str) -> str:
    return f"hashtextextended('gpm:dispute-evidence:' || '{job_id}', 0)"


# ---------------------------------------------------------------------------------------------------------- EV-01


def test_ev01_the_revision_is_the_single_head_on_the_accepted_parent_and_earlier_revisions_name_it(script) -> None:  # noqa: ANN001, F811
    module = script.get_revision(REVISION).module

    assert script.get_heads() == [REVISION]
    assert script.get_revision(REVISION).down_revision == PARENT
    assert module.APPROVED_HEADS == (REVISION,)
    assert script.get_revision(PARENT).module.APPROVED_HEADS == (PARENT, REVISION)
    assert readiness.EVIDENCE_REVISION == REVISION
    assert module.RUNTIME_GRANTS == (("gpm_manager_rw", "SELECT", "simulation_references", ("job_id", "evidence_version")),)


def test_ev01_existing_rows_each_get_their_own_version_and_the_columns_have_the_reviewed_shape(
    at_parent: Engine, alembic_config: Config, logins: Logins, script  # noqa: F811
) -> None:
    first, second = seed_with_reference(at_parent), seed_with_reference(at_parent)
    assert probe(logins, script).ready

    command.upgrade(alembic_config, REVISION)

    seen = {versions(at_parent, seeded.job_id) for seeded in (first, second)}
    assert len(seen) == 2 and len({version for pair in seen for version in pair}) == 4  # four distinct, none shared
    with at_parent.connect() as connection:
        shapes = connection.execute(
            text(
                "SELECT c.relname, format_type(a.atttypid, a.atttypmod), a.attnotnull, pg_get_expr(d.adbin, d.adrelid)"
                " FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'evidence_version'"
                " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
                " WHERE c.relnamespace = 'public'::regnamespace AND c.relname = ANY(:tables) ORDER BY 1"
            ),
            {"tables": list(TABLES)},
        ).all()
    assert [tuple(row) for row in shapes] == [
        ("signed_results", "uuid", True, "gen_random_uuid()"),
        ("simulation_references", "uuid", True, "gen_random_uuid()"),
    ]
    assert probe(logins, script).ready


# ---------------------------------------------------------------------------------------------------------- EV-02


def test_ev02_an_insert_overwrites_a_caller_supplied_version_and_a_same_identifier_replacement_is_a_new_version(
    at_head: Engine,
) -> None:
    seeded = seed_with_reference(at_head)
    old_reference, old_receipt = versions(at_head, seeded.job_id)
    fixed = uuid.uuid4()
    with at_head.connect() as connection:
        transaction = connection.begin()
        try:
            row = connection.execute(
                text("SELECT seed_value, algorithm_version, expected_outcome, expected_digest FROM simulation_references WHERE job_id = :job"),
                {"job": seeded.job_id},
            ).one()
            connection.execute(text("DELETE FROM simulation_references WHERE job_id = :job"), {"job": seeded.job_id})
            connection.execute(
                text(
                    "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome,"
                    " expected_digest, evidence_version) VALUES (:job, :seed, :alg, :outcome, :digest, :version)"
                ),
                {"job": seeded.job_id, "seed": row.seed_value, "alg": row.algorithm_version, "outcome": row.expected_outcome,
                 "digest": row.expected_digest, "version": fixed},
            )
            replaced = connection.execute(
                text("SELECT evidence_version FROM simulation_references WHERE job_id = :job"), {"job": seeded.job_id}
            ).scalar_one()
            assert replaced not in (fixed, old_reference)
            # the receipt: same identifiers re-inserted are a different row version too
            original = connection.execute(
                text("SELECT * FROM signed_results WHERE job_id = :job"), {"job": seeded.job_id}
            ).mappings().one()
            connection.execute(text("DELETE FROM signed_results WHERE job_id = :job"), {"job": seeded.job_id})
            columns = [name for name in original if name != "evidence_version"]
            connection.execute(
                text(
                    f"INSERT INTO signed_results ({', '.join(columns)}, evidence_version)"
                    f" VALUES ({', '.join(':' + name for name in columns)}, :version)"
                ),
                {**{name: original[name] for name in columns}, "version": fixed},
            )
            again = connection.execute(
                text("SELECT evidence_version FROM signed_results WHERE job_id = :job"), {"job": seeded.job_id}
            ).scalar_one()
            assert again not in (fixed, old_receipt)
        finally:
            transaction.rollback()
    assert versions(at_head, seeded.job_id) == (old_reference, old_receipt)  # nothing leaked out of the rollback


def test_ev02_a_hostile_object_on_the_session_path_changes_nothing(at_head: Engine) -> None:
    seeded = seed_with_reference(at_head)
    hostile = uuid.uuid4()
    with at_head.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(
                text(
                    f"CREATE FUNCTION public.gen_random_uuid() RETURNS uuid LANGUAGE sql AS $$ SELECT '{hostile}'::uuid $$"
                )
            )
            connection.execute(text("SET LOCAL search_path = public, pg_catalog"))
            connection.execute(text("DELETE FROM simulation_references WHERE job_id = :job"), {"job": seeded.job_id})
            connection.execute(
                text(
                    "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest)"
                    " VALUES (:job, 7, 'v1', 'SUCCESS', :digest)"
                ),
                {"job": seeded.job_id, "digest": DIGEST},
            )
            version = connection.execute(
                text("SELECT evidence_version FROM simulation_references WHERE job_id = :job"), {"job": seeded.job_id}
            ).scalar_one()
            assert version != hostile
        finally:
            transaction.rollback()


# ---------------------------------------------------------------------------------------------------------- EV-03


def test_ev03_a_receipt_update_is_refused_for_the_owner_and_a_reference_may_only_be_reversioned(at_head: Engine) -> None:
    seeded = seed_with_reference(at_head)
    reference_before, receipt_before = versions(at_head, seeded.job_id)

    with pytest.raises(DBAPIError) as error, at_head.begin() as connection:
        connection.execute(text("UPDATE signed_results SET outcome = outcome WHERE job_id = :job"), {"job": seeded.job_id})
    refused(error, "signed_result_immutable")
    with pytest.raises(DBAPIError) as error, at_head.begin() as connection:
        connection.execute(
            text("UPDATE signed_results SET evidence_version = gen_random_uuid() WHERE job_id = :job"), {"job": seeded.job_id}
        )
    refused(error, "signed_result_immutable")
    with pytest.raises(DBAPIError) as error, at_head.begin() as connection:
        connection.execute(text("UPDATE simulation_references SET seed_value = 8 WHERE job_id = :job"), {"job": seeded.job_id})
    refused(error, "simulation_reference_immutable")
    assert versions(at_head, seeded.job_id) == (reference_before, receipt_before)

    with at_head.begin() as connection:
        connection.execute(
            text("UPDATE simulation_references SET evidence_version = evidence_version WHERE job_id = :job"),
            {"job": seeded.job_id},
        )
    reference_after, receipt_after = versions(at_head, seeded.job_id)
    assert reference_after != reference_before and receipt_after == receipt_before  # only the reference pair half moved
    with at_head.connect() as connection:
        unchanged = connection.execute(
            text("SELECT seed_value, algorithm_version, expected_outcome, expected_digest FROM simulation_references WHERE job_id = :job"),
            {"job": seeded.job_id},
        ).one()
    assert tuple(unchanged) == (7, "v1", "SUCCESS", DIGEST)


# ---------------------------------------------------------------------------------------------------------- EV-04


def column_rights(engine: Engine, roles: tuple[str, ...], tables: tuple[str, ...]) -> set[tuple[str, str, str, str]]:
    with engine.connect() as connection:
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
                {"roles": list(roles), "tables": list(tables)},
            )
        }


def test_ev04_the_runtime_matrix_gains_exactly_one_manager_column_grant_and_no_write_path(
    at_parent: Engine, alembic_config: Config
) -> None:
    before = column_rights(at_parent, RUNTIME, TABLES)

    command.upgrade(alembic_config, REVISION)

    after = column_rights(at_parent, RUNTIME, TABLES)
    added = {(role, table, column, privilege) for role, table, column, privilege in after - before}
    assert added == {
        (role, "simulation_references", column, "SELECT")
        for role in ("gpm_manager_rw", "gpm_manager_app")
        for column in ("job_id", "evidence_version")
    } | {  # the table-level SELECT of 0007 covers the new receipt column; nothing else is added
        (role, "signed_results", "evidence_version", "SELECT") for role in ("gpm_manager_rw", "gpm_manager_app")
    }
    assert before <= after
    # nobody at runtime can write the column, change either table or reach the seed
    assert not {row for row in after if row[2] == "evidence_version" and row[3] != "SELECT"}
    assert ("gpm_manager_rw", "simulation_references", "seed_value", "SELECT") not in after
    assert not {row for row in after if row[1] == "signed_results" and row[3] in ("UPDATE",)}
    with at_parent.connect() as connection:
        tables = connection.execute(
            text(
                "SELECT r.rolname, t.relname, p.privilege FROM pg_roles r CROSS JOIN unnest(CAST(:tables AS text[])) t(relname)"
                " CROSS JOIN (VALUES ('UPDATE'), ('DELETE'), ('TRUNCATE')) p(privilege)"
                " WHERE r.rolname = ANY(:roles) AND has_table_privilege(r.rolname, 'public.' || t.relname, p.privilege)"
            ),
            {"roles": list(RUNTIME), "tables": list(TABLES)},
        ).all()
    assert tables == []


def test_ev04_the_reader_group_is_inert_and_holds_exactly_the_approved_privileges(at_head: Engine, script) -> None:  # noqa: ANN001, F811
    module = script.get_revision(REVISION).module
    with at_head.connect() as connection:
        role = connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles"
                " WHERE rolname = :role"
            ),
            {"role": READER},
        ).one()
        assert tuple(role) == (False,) * 6
        assert connection.execute(
            text("SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid IN (m.roleid, m.member) WHERE r.rolname = :role"),
            {"role": READER},
        ).scalar_one() == 0
        database, schema_usage, schema_create, db_create, db_temp = connection.execute(
            text(
                "SELECT has_database_privilege(:r, current_database(), 'CONNECT'), has_schema_privilege(:r, 'public', 'USAGE'),"
                " has_schema_privilege(:r, 'public', 'CREATE'), has_database_privilege(:r, current_database(), 'CREATE'),"
                " has_database_privilege(:r, current_database(), 'TEMPORARY')"
            ),
            {"r": READER},
        ).one()
        assert (database, schema_usage, schema_create, db_create, db_temp) == (True, True, False, False, False)
        assert module.reader_findings(connection, script, granted=True) == []
    held = column_rights(at_head, (READER,), ("simulation_references", "signed_results", "disputes", "jobs", "workers"))
    expected = {
        (READER, table, column, privilege) for privilege, table, columns in module.READER_GRANTS for column in columns
    }
    assert held == expected
    assert not {row for row in held if row[2] in ("seed_value", "payload_jcs_raw", "original_envelope_raw", "signature_raw")}
    with at_head.connect() as connection:
        members = connection.execute(
            text(
                "SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member"
                " WHERE g.rolname = :reader OR u.rolname = :reader"
            ),
            {"reader": READER},
        ).scalar_one()
    assert members == 0  # nothing is a member of the reader, and the reader is a member of nothing


# ---------------------------------------------------------------------------------------------------------- EV-05


def test_ev05_upgrade_downgrade_and_reupgrade_restore_the_catalog_exactly(
    at_parent: Engine, alembic_config: Config, logins: Logins, script  # noqa: F811
) -> None:
    seeded = seed_with_reference(at_parent)
    before = catalog_snapshot(at_parent)

    command.upgrade(alembic_config, REVISION)
    assert probe(logins, script).ready
    reference, receipt = versions(at_parent, seeded.job_id)

    command.downgrade(alembic_config, PARENT)

    assert probe(logins, script).ready
    assert catalog_snapshot(at_parent) == before
    with at_parent.connect() as connection:
        assert connection.execute(
            text("SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:names)"),
            {"names": list(FUNCTIONS)},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM pg_trigger WHERE tgname = ANY(:names)"), {"names": list(TRIGGER_NAMES)}
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM pg_attribute WHERE attname = 'evidence_version' AND NOT attisdropped")
        ).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM simulation_references")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM signed_results")).scalar_one() == 1

    command.upgrade(alembic_config, REVISION)

    assert probe(logins, script).ready
    assert versions(at_parent, seeded.job_id) != (reference, receipt)  # a later upgrade issues new identities


def test_ev05_downgrade_refuses_an_open_dispute_without_changing_anything(
    at_head: Engine, alembic_config: Config, logins: Logins, script  # noqa: F811
) -> None:
    seeded = seed_with_reference(at_head)
    insert_open_dispute(at_head, seeded)
    before = catalog_snapshot(at_head)

    with pytest.raises(RuntimeError, match="an OPEN Dispute exists"):
        command.downgrade(alembic_config, PARENT)

    assert catalog_snapshot(at_head) == before
    assert probe(logins, script).ready
    with at_head.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(text("UPDATE disputes SET status = 'RESOLVED', decision = 'REJECTED', resolved_at = now() WHERE job_id = :j"), {"j": seeded.job_id})
    command.downgrade(alembic_config, PARENT)  # a resolved Dispute does not block it
    assert probe(logins, script).ready


def test_ev05_the_downgrade_fails_without_a_change_while_a_session_holds_the_disputes_table(
    at_head: Engine, alembic_config: Config
) -> None:
    seed_with_reference(at_head)
    holder = at_head.connect()
    transaction = holder.begin()
    holder.execute(text("SELECT 1 FROM disputes LIMIT 1"))  # a reader of the table in flight blocks the ACCESS EXCLUSIVE lock
    try:
        with pytest.raises(Exception, match="lock timeout|could not obtain lock|canceling statement"):
            command.downgrade(alembic_config, PARENT)
    finally:
        transaction.rollback()
        holder.close()
    with at_head.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one() == REVISION


@contextmanager
def _multi(engine: Engine, apply: str, restore: str):  # noqa: ANN201
    run(engine, *apply.split("; "))
    try:
        yield
    finally:
        run(engine, *restore.split("; "))


@pytest.mark.parametrize(
    ("apply", "restore", "message"),
    [
        (f"CREATE ROLE ev_member NOLOGIN; GRANT {READER} TO ev_member", f"DROP ROLE IF EXISTS ev_member", "member"),
        (
            f"GRANT SELECT (seed_value) ON public.simulation_references TO {READER}",
            f"REVOKE SELECT (seed_value) ON public.simulation_references FROM {READER}",
            "unexpected",
        ),
        (
            f"GRANT SELECT (id) ON public.jobs TO {READER}",
            f"REVOKE SELECT (id) ON public.jobs FROM {READER}",
            "unexpected",
        ),
        (
            f"GRANT SELECT ON public.disputes TO {READER}",
            f"REVOKE SELECT ON public.disputes FROM {READER}",
            "unexpected",
        ),
    ],
    ids=["member", "seed_value", "other_table", "whole_table"],
)
def test_ev05_downgrade_refuses_a_reader_member_or_an_extra_privilege(
    at_head: Engine, alembic_config: Config, apply: str, restore: str, message: str
) -> None:
    with _multi(at_head, apply, restore):
        snapshot = catalog_snapshot(at_head)
        with pytest.raises(RuntimeError, match=message):
            command.downgrade(alembic_config, PARENT)
        assert catalog_snapshot(at_head) == snapshot  # nothing was dropped, revoked or locked in


# ---------------------------------------------------------------------------------------------------------- EV-06


def test_ev06_readiness_is_ready_at_head_and_fails_closed_on_each_drift(at_head: Engine, logins: Logins, script) -> None:  # noqa: ANN001, F811
    assert probe(logins, script).ready

    with changed(at_head, f"ALTER TABLE public.signed_results DISABLE TRIGGER {TRIGGER_NAMES[1]}",
                 f"ALTER TABLE public.signed_results ENABLE TRIGGER {TRIGGER_NAMES[1]}"):
        blocked_with(probe(logins, script), ProblemCode.GUARD_DISABLED, TRIGGER_NAMES[1])
    with changed(at_head, f"ALTER FUNCTION public.{FUNCTIONS[0]}() SET search_path = public",
                 f"ALTER FUNCTION public.{FUNCTIONS[0]}() SET search_path = pg_catalog"):
        blocked_with(probe(logins, script), ProblemCode.GUARD_FUNCTION_CONFIG, TRIGGER_NAMES[0])
    with changed(at_head, f"GRANT EXECUTE ON FUNCTION public.{FUNCTIONS[1]}() TO PUBLIC",
                 f"REVOKE EXECUTE ON FUNCTION public.{FUNCTIONS[1]}() FROM PUBLIC"):
        blocked_with(probe(logins, script), ProblemCode.GUARD_FUNCTION_PUBLIC, TRIGGER_NAMES[1])
    with changed(at_head, f"ALTER FUNCTION public.{FUNCTIONS[1]}() SECURITY DEFINER",
                 f"ALTER FUNCTION public.{FUNCTIONS[1]}() SECURITY INVOKER"):
        blocked_with(probe(logins, script), ProblemCode.GUARD_FUNCTION_ATTRIBUTES, TRIGGER_NAMES[1])
    with changed(
        at_head,
        "CREATE TRIGGER trg_extra BEFORE UPDATE ON public.simulation_references FOR EACH ROW "
        f"EXECUTE FUNCTION public.{FUNCTIONS[0]}()",
        "DROP TRIGGER IF EXISTS trg_extra ON public.simulation_references",
    ):
        assert ProblemCode.UNEXPECTED_TRIGGER in codes(probe(logins, script))
    with changed(at_head, f"GRANT SELECT (seed_value) ON public.simulation_references TO {READER}",
                 f"REVOKE SELECT (seed_value) ON public.simulation_references FROM {READER}"):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    with changed(at_head, f"REVOKE SELECT (job_id) ON public.disputes FROM {READER}",
                 f"GRANT SELECT (job_id) ON public.disputes TO {READER}"):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    with changed(at_head, f"REVOKE CONNECT ON DATABASE \"{at_head.url.database}\" FROM {READER}",
                 f"GRANT CONNECT ON DATABASE \"{at_head.url.database}\" TO {READER}"):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    with _multi(at_head, f"CREATE ROLE ev_member NOLOGIN; GRANT {READER} TO ev_member", "DROP ROLE IF EXISTS ev_member"):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    with changed(at_head, "GRANT SELECT (seed_value) ON public.simulation_references TO gpm_manager_rw",
                 "REVOKE SELECT (seed_value) ON public.simulation_references FROM gpm_manager_rw"):
        assert ProblemCode.PRIVILEGE_MATRIX in codes(probe(logins, script))
    with changed(at_head, "GRANT UPDATE (evidence_version) ON public.simulation_references TO gpm_manager_rw",
                 "REVOKE UPDATE (evidence_version) ON public.simulation_references FROM gpm_manager_rw"):
        assert ProblemCode.PRIVILEGE_MATRIX in codes(probe(logins, script))
    assert probe(logins, script).ready


def test_ev06_a_database_at_the_parent_is_not_judged_by_the_evidence_checks(at_parent: Engine, logins: Logins, script) -> None:  # noqa: ANN001, F811
    report = probe(logins, script)
    assert report.ready, report.describe()
    assert not {problem for problem in report.problems if problem.code.value.startswith("EVIDENCE")}


# ---------------------------------------------------------------------------------------------------------- EV-07
# The per-Job fence, exercised with a session that holds it (the resolver's shared fence) and the owner's re-versioning.


def holder_reads(engine: Engine, job_id: str, entered: threading.Event, release: threading.Event, seen: list) -> None:  # noqa: ANN001
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f"SELECT pg_advisory_xact_lock_shared({fence_key(job_id)})"))
            seen.append(versions_in(connection, job_id))
            entered.set()
            release.wait(30)
            seen.append(versions_in(connection, job_id))
        finally:
            transaction.rollback()


def versions_in(connection, job_id: str) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: ANN001
    reference = connection.execute(
        text("SELECT evidence_version FROM simulation_references WHERE job_id = :job"), {"job": job_id}
    ).scalar_one()
    receipt = connection.execute(
        text("SELECT evidence_version FROM signed_results WHERE job_id = :job"), {"job": job_id}
    ).scalar_one()
    return reference, receipt


def test_ev07_a_writer_waits_for_the_shared_fence_and_commits_only_after_the_holder_ends(at_head: Engine) -> None:
    seeded = seed_with_reference(at_head)
    login = at_head.url.username
    entered, release, seen = threading.Event(), threading.Event(), []
    holder = threading.Thread(target=holder_reads, args=(at_head, seeded.job_id, entered, release, seen))
    holder.start()
    assert entered.wait(15)
    outcome: list[str] = []

    def writer() -> None:
        with at_head.begin() as connection:
            connection.execute(
                text("UPDATE simulation_references SET evidence_version = evidence_version WHERE job_id = :job"),
                {"job": seeded.job_id},
            )
        outcome.append("committed")

    thread = threading.Thread(target=writer)
    thread.start()
    wait_for(lambda: blocked_on_lock(at_head, login, "advisory"), what="the writer waiting for the fence")
    assert outcome == []  # it cannot change the evidence while the fence is held
    release.set()
    holder.join(15)
    thread.join(15)
    assert outcome == ["committed"] and not holder.is_alive()
    assert seen[0] == seen[1]  # the holder saw one stable pair for as long as it held the fence
    assert versions(at_head, seeded.job_id)[0] != seen[0][0]  # and the pair it saw is now stale


def test_ev07_a_writer_that_commits_first_makes_the_earlier_pair_stale(at_head: Engine) -> None:
    seeded = seed_with_reference(at_head)
    captured = versions(at_head, seeded.job_id)
    with at_head.begin() as connection:
        connection.execute(
            text("UPDATE simulation_references SET evidence_version = evidence_version WHERE job_id = :job"),
            {"job": seeded.job_id},
        )
    assert versions(at_head, seeded.job_id) != captured  # a pair read before the commit can never match afterwards


def test_ev07_the_fences_of_two_jobs_are_independent(at_head: Engine) -> None:
    first, second = seed_with_reference(at_head), seed_with_reference(at_head)
    entered, release, seen = threading.Event(), threading.Event(), []
    holder = threading.Thread(target=holder_reads, args=(at_head, first.job_id, entered, release, seen))
    holder.start()
    assert entered.wait(15)
    try:
        with at_head.begin() as connection:  # returns at once: another Job's fence is not held
            connection.execute(text("SET LOCAL lock_timeout = '2s'"))
            connection.execute(
                text("UPDATE simulation_references SET evidence_version = evidence_version WHERE job_id = :job"),
                {"job": second.job_id},
            )
    finally:
        release.set()
        holder.join(15)


def test_ev05_a_leftover_reader_connect_before_the_upgrade_refuses_it_atomically(
    at_parent: Engine, alembic_config: Config
) -> None:
    database = at_parent.url.database
    run(at_parent, f'GRANT CONNECT ON DATABASE "{database}" TO {READER}')
    try:
        before = catalog_snapshot(at_parent)
        with pytest.raises(RuntimeError, match="unexpected ACL entry"):
            command.upgrade(alembic_config, REVISION)
        assert catalog_snapshot(at_parent) == before  # no column, trigger or grant was created
    finally:
        run(at_parent, f'REVOKE CONNECT ON DATABASE "{database}" FROM {READER}')


def test_ev05_the_canonical_role_check_reports_a_member_of_the_reader(at_head: Engine) -> None:
    with at_head.connect() as connection:
        assert not [problem for problem in role_definition_problems(connection) if READER in problem]
    with _multi(at_head, f"CREATE ROLE ev_member NOLOGIN; GRANT {READER} TO ev_member", "DROP ROLE IF EXISTS ev_member"):
        with at_head.connect() as connection:
            assert [problem for problem in role_definition_problems(connection) if READER in problem]
