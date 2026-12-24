"""The one permitted member of the protected reader group (B-DIS 0031, TV1 decision 8031686563) on real PostgreSQL.

The rollout inspection accepts an empty group or exactly the reserved login ``gpm_evidence_app``, and nothing else. The
login is created by the test on the disposable cluster only: no migration or bootstrap creates it. The reader here is a
SQL session of that login, not TV3's reader process; the comparison itself is a fake.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters
from __future__ import annotations

from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker

from dispute_pg_support import MANAGER_LOGIN, insert_open_dispute
from evidence_reader_support import ATTRIBUTES, READER, READER_LOGIN, provisioned_reader
from gpu_marketplace.common.db_roles import RoleDriftError, bootstrap_roles, role_definition_problems
from gpu_marketplace.common.rollout_readiness import ProblemCode
from gpu_marketplace.disputes.comparison_ports import DisputeSubject
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
from test_dispute_evidence_version_postgres import (  # noqa: F401 - fixtures
    PARENT,
    REVISION,
    at_head,
    at_parent,
    column_rights,
    seed_with_reference,
)
from test_dispute_resolution_postgres import C, FakeVerdicts, mismatch, retry_state, snapshot
from test_rollout_readiness_postgres import (  # noqa: F401 - fixtures
    BUDGETS,
    Logins,
    blocked_with,
    catalog_snapshot,
    logins,
    owner,
    probe,
    run,
    script,
)

OTHER = "ev_other_member"
TABLES = ("simulation_references", "signed_results", "disputes", "jobs", "workers")


def drop_role(engine: Engine, name: str) -> None:
    with engine.begin() as connection:
        if connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": name}).first():
            connection.exec_driver_sql(f"DROP OWNED BY {name}")
            connection.exec_driver_sql(f"DROP ROLE {name}")


def gated(logins: Logins, script: ScriptDirectory, verdicts) -> PostgresDisputeResolution:  # noqa: ANN001
    return PostgresDisputeResolution(
        sessionmaker(logins.track(create_engine(logins.url(MANAGER_LOGIN)))),
        verdicts,
        lock_timeout_ms=10_000,
        statement_timeout_ms=15_000,
        readiness=PostgresPhase2ReadinessOperation(logins.engine(), script, BUDGETS),
    )


# ------------------------------------------------------------------------------------------------- permitted states


def test_an_empty_group_and_the_exact_login_are_both_ready(at_head: Engine, logins: Logins, script) -> None:  # noqa: ANN001
    assert probe(logins, script).ready
    with provisioned_reader(at_head):
        report = probe(logins, script)
        assert report.ready, report.describe()
        with at_head.connect() as connection:
            assert role_definition_problems(connection) == []
    assert probe(logins, script).ready


def test_the_login_has_the_privileges_of_the_group_and_no_other(at_head: Engine, script) -> None:  # noqa: ANN001
    grants = script.get_revision(REVISION).module.READER_GRANTS
    with provisioned_reader(at_head) as reader:
        assert column_rights(at_head, (READER_LOGIN,), TABLES) == {
            (READER_LOGIN, table, column, privilege) for privilege, table, columns in grants for column in columns
        }
        with reader.connect() as connection:
            who = connection.execute(text("SELECT session_user, current_user")).one()
            assert tuple(who) == (READER_LOGIN, READER_LOGIN)
            for _, table, columns in grants:
                connection.execute(text(f"SELECT {', '.join(columns)} FROM public.{table}")).all()
        for statement in (
            "SELECT seed_value FROM public.simulation_references",
            "SELECT payload_jcs_raw FROM public.signed_results",
            "SELECT signature_raw FROM public.signed_results",
            "SELECT reason FROM public.disputes",
            "SELECT id FROM public.jobs",
            "UPDATE public.simulation_references SET evidence_version = evidence_version",
            "DELETE FROM public.signed_results",
            "UPDATE public.disputes SET status = 'RESOLVED'",
        ):
            with reader.connect() as connection, pytest.raises(ProgrammingError) as error:
                connection.execute(text(statement))
            assert error.value.orig.sqlstate == "42501", statement


# ----------------------------------------------------------------------------------------------------------- drift


@pytest.mark.parametrize(
    "attributes",
    [ATTRIBUTES.replace(f"NO{flag}", flag) for flag in ("CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS", "SUPERUSER")]
    + [ATTRIBUTES.replace("INHERIT ", "NOINHERIT ", 1)],
    ids=["createdb", "createrole", "replication", "bypassrls", "superuser", "noinherit"],
)
def test_a_login_with_another_attribute_is_drift(at_head: Engine, logins: Logins, script, attributes: str) -> None:  # noqa: ANN001
    with provisioned_reader(at_head, attributes=attributes):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    assert probe(logins, script).ready


@pytest.mark.parametrize(
    "membership",
    [
        "",
        f"GRANT {READER} TO {READER_LOGIN} WITH ADMIN TRUE",
        f"GRANT {READER} TO {READER_LOGIN} WITH INHERIT FALSE",
        f"GRANT {READER} TO {READER_LOGIN} WITH SET FALSE",
    ],
    ids=["not-a-member", "admin", "no-inherit", "no-set"],
)
def test_another_membership_shape_is_drift(at_head: Engine, logins: Logins, script, membership: str) -> None:  # noqa: ANN001
    with provisioned_reader(at_head, membership=membership):
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    assert probe(logins, script).ready


@pytest.mark.parametrize(
    "statements",
    [
        (f"GRANT {READER} TO {OTHER}",),
        (f"GRANT {READER_LOGIN} TO {OTHER}",),  # an indirect member through the login
        (f"GRANT {OTHER} TO {READER_LOGIN}",),
        (f"GRANT gpm_manager_rw TO {READER_LOGIN}",),
        (f"GRANT SELECT (seed_value) ON public.simulation_references TO {READER_LOGIN}",),
        (f"GRANT SELECT (job_id) ON public.simulation_references TO {READER_LOGIN}",),  # held anyway, but its own entry
        (f"GRANT USAGE ON SCHEMA public TO {READER_LOGIN}",),
        (f"CREATE SCHEMA ev_private AUTHORIZATION {READER_LOGIN}",),
        ("CREATE SCHEMA ev_private", f"GRANT USAGE ON SCHEMA ev_private TO {READER_LOGIN}"),
        ("CREATE TABLE public.ev_owned (id int)", f"ALTER TABLE public.ev_owned OWNER TO {READER_LOGIN}"),
        (f"GRANT SET ON PARAMETER session_replication_role TO {READER_LOGIN}",),
    ],
    ids=[
        "second-member",
        "indirect-member",
        "extra-membership",
        "manager-membership",
        "seed-grant",
        "own-copy-of-a-group-grant",
        "own-schema-usage",
        "owned-schema",
        "grant-outside-public",
        "owned-table",
        "parameter-grant",
    ],
)
def test_any_other_member_privilege_or_ownership_is_drift(
    at_head: Engine, logins: Logins, script, statements: tuple[str, ...]  # noqa: ANN001
) -> None:
    drop_role(at_head, OTHER)
    run(at_head, f"CREATE ROLE {OTHER} NOLOGIN")
    try:
        with provisioned_reader(at_head):
            assert probe(logins, script).ready
            run(at_head, *statements)
            blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    finally:
        drop_role(at_head, OTHER)
        run(at_head, "DROP TABLE IF EXISTS public.ev_owned", "DROP SCHEMA IF EXISTS ev_private")
    assert probe(logins, script).ready


def test_a_stranger_alone_in_the_group_is_drift(at_head: Engine, logins: Logins, script) -> None:  # noqa: ANN001
    drop_role(at_head, OTHER)
    run(at_head, f"CREATE ROLE {OTHER} LOGIN {ATTRIBUTES}", f"GRANT {READER} TO {OTHER}")
    try:
        blocked_with(probe(logins, script), ProblemCode.EVIDENCE_READER, READER)
    finally:
        drop_role(at_head, OTHER)


# -------------------------------------------------------------------------------------------- bootstrap and migration


def test_the_bootstrap_never_creates_the_login_and_accepts_only_the_exact_one(at_head: Engine) -> None:
    def bootstrap() -> None:
        with at_head.connect() as connection, connection.begin() as transaction:
            bootstrap_roles(connection, "unused-a", "unused-b")  # existing roles keep their passwords
            assert found(connection) == before
            transaction.rollback()

    def found(connection) -> int:  # noqa: ANN001
        return connection.execute(
            text("SELECT count(*) FROM pg_roles WHERE rolname = :name"), {"name": READER_LOGIN}
        ).scalar_one()

    before = 0
    bootstrap()
    with provisioned_reader(at_head):
        before = 1
        bootstrap()
    with provisioned_reader(at_head, membership=""):
        with pytest.raises(RoleDriftError, match=READER_LOGIN):
            bootstrap()


def test_the_upgrade_refuses_even_the_exact_login(at_parent: Engine, alembic_config: Config) -> None:
    before = catalog_snapshot(at_parent)
    with provisioned_reader(at_parent):
        with pytest.raises(RuntimeError, match="member"):
            command.upgrade(alembic_config, REVISION)
        assert catalog_snapshot(at_parent) == before
    command.upgrade(alembic_config, REVISION)


def test_the_downgrade_refuses_even_the_exact_login(at_head: Engine, alembic_config: Config) -> None:
    before = catalog_snapshot(at_head)
    with provisioned_reader(at_head):
        with pytest.raises(RuntimeError, match="drop the reader login first"):
            command.downgrade(alembic_config, PARENT)
        assert catalog_snapshot(at_head) == before
    command.downgrade(alembic_config, PARENT)


# --------------------------------------------------------------------------------------------------------- resolver


def test_a_dispute_resolves_on_evidence_read_by_the_provisioned_login(
    at_head: Engine, logins: Logins, script, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    seeded = seed_with_reference(at_head)
    dispute_id = UUID(insert_open_dispute(at_head, seeded))
    verdicts = mismatch(C.WORKER_FAULT)
    with provisioned_reader(at_head) as reader:
        monkeypatch.setattr(FakeVerdicts, "source", reader)  # the version pair is read by the native reader login
        resolved = gated(logins, script, verdicts).resolve(dispute_id)
    assert verdicts.calls == 1
    assert (resolved.state, resolved.decision, resolved.correction_applied) == (ResolutionState.RESOLVED, "UPHELD", True)


@pytest.mark.parametrize("when", ["before", "during"])
def test_reader_drift_defers_and_the_restored_login_resolves(
    at_head: Engine, logins: Logins, script, monkeypatch: pytest.MonkeyPatch, when: str  # noqa: ANN001
) -> None:
    seeded = seed_with_reference(at_head)
    dispute_id = UUID(insert_open_dispute(at_head, seeded))
    before = snapshot(at_head, seeded)
    inner = mismatch(C.WORKER_FAULT)
    widen = f"GRANT SELECT (id) ON public.jobs TO {READER_LOGIN}"
    drifted = when == "before"

    class Verdicts:
        def verdict(self, subject: DisputeSubject):  # noqa: ANN201
            nonlocal drifted
            answer = inner.verdict(subject)
            if not drifted:
                run(at_head, widen)
                drifted = True
            return answer

    with provisioned_reader(at_head) as reader:
        monkeypatch.setattr(FakeVerdicts, "source", reader)
        if when == "before":
            run(at_head, widen)
        adapter = gated(logins, script, Verdicts())
        assert adapter.resolve(dispute_id) == Resolution(ResolutionState.DEFERRED_NOT_READY, dispute_id)
        assert inner.calls == (0 if when == "before" else 1)
        assert snapshot(at_head, seeded) == before
        assert retry_state(at_head, str(dispute_id)).resolution_attempts == 0
        run(at_head, f"REVOKE SELECT (id) ON public.jobs FROM {READER_LOGIN}")
        assert adapter.resolve(dispute_id).state is ResolutionState.RESOLVED


def test_a_readiness_database_error_defers_without_asking_for_a_verdict(
    at_head: Engine, logins: Logins, script  # noqa: ANN001
) -> None:
    seeded = seed_with_reference(at_head)
    dispute_id = UUID(insert_open_dispute(at_head, seeded))
    before = snapshot(at_head, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    unreachable = logins.track(create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 2}))
    adapter = PostgresDisputeResolution(
        sessionmaker(logins.track(create_engine(logins.url(MANAGER_LOGIN)))),
        verdicts,
        lock_timeout_ms=10_000,
        statement_timeout_ms=15_000,
        readiness=PostgresPhase2ReadinessOperation(unreachable, script, BUDGETS),
    )
    assert adapter.resolve(dispute_id) == Resolution(ResolutionState.DEFERRED_NOT_READY, dispute_id)
    assert verdicts.calls == 0
    assert snapshot(at_head, seeded) == before
    assert retry_state(at_head, str(dispute_id)).resolution_attempts == 0
