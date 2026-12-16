"""The Phase 2 Job purge against the Dispute hold of ``0016_dispute_schema``, on real PostgreSQL.

The provider runs under its own native login with the grants of ``0015_job_purge`` and nothing more. An OPEN Dispute
keeps the whole Job graph and is a typed refusal; a RESOLVED one goes with the Job, atomically, and the Worker
aggregate stays. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeState
from gpu_marketplace.manager.job_purge_runtime import JobPurgeCandidateBatch, ManagerJobPurgeOwner
from gpu_marketplace.repositories.job_purge import PostgresJobPurge
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from phase2_pg_support import (
    CONTRIBUTION_INSERT,
    contribution_params,
    insert_attempt,
    insert_inbox,
    insert_signed,
    seed_phase1,
)
from test_job_purge_postgres import owner, provider, purge_engine  # noqa: F401 - owner and purge_engine are fixtures
from test_jobs_guard_delete import add_reference
from test_schema_constraints import new_id
from test_worker_security_hold_postgres import OLD_AGE

GRAPH_TABLES = (
    "jobs",
    "simulation_references",
    "execution_attempts",
    "result_inbox",
    "signed_results",
    "disputes",
    "retention_exceptions",
    "job_reputation_contributions",
)


def seed(engine: Engine, *, status: str, marker: bool, corrected: bool = False) -> tuple[uuid.UUID, str]:
    """One expired Job with a Dispute in ``status``; returns the Job and its Worker.

    Triggers are skipped for the seed only: an accepted receipt needs a settlement closure.
    """
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        phase1 = seed_phase1(c, status="COMPLETED", terminal_age=OLD_AGE)
        attempt = insert_attempt(c, phase1.job_id)
        result = new_id()
        insert_inbox(c, phase1.job_id, attempt, result=result)
        insert_signed(c, phase1, attempt, result=result)
        add_reference(c, phase1.job_id)
        resolution = "'UPHELD', clock_timestamp()" if status == "RESOLVED" else "NULL, NULL"
        dispute = c.execute(
            text(
                "INSERT INTO disputes (job_id, signed_result_id, client_id, reason, status, decision, resolved_at) "
                f"VALUES (:j, :r, :c, 'x', :s, {resolution}) RETURNING id"
            ),
            {"j": phase1.job_id, "r": result, "c": phase1.client_id, "s": status},
        ).scalar_one()
        if marker:
            c.execute(
                text(
                    "INSERT INTO retention_exceptions "
                    "(job_id, dispute_id, reason_code, detected_at, warning_due_at, critical_due_at) VALUES "
                    "(:j, :d, 'UNRESOLVED_DISPUTE', now(), now() + interval '1 hour', now() + interval '24 hours')"
                ),
                {"j": phase1.job_id, "d": dispute},
            )
        overrides = {"effective": "WORKER_FAULT", "dispute": dispute, "version": 1} if corrected else {}
        c.execute(text(CONTRIBUTION_INSERT), contribution_params(phase1, **overrides))
        c.execute(
            text(
                "INSERT INTO worker_reputation_aggregates (worker_id, successful_jobs, worker_fault_jobs) "
                "VALUES (:w, 3, 1) ON CONFLICT (worker_id) DO UPDATE SET successful_jobs = 3, worker_fault_jobs = 1"
            ),
            {"w": phase1.worker_id},
        )
    return uuid.UUID(phase1.job_id), phase1.worker_id


def graph_rows(engine: Engine, job_id: uuid.UUID) -> dict[str, int]:
    column = {"jobs": "id", "result_inbox": "bound_job_id"}
    with engine.connect() as c:
        return {
            table: c.execute(
                text(f"SELECT count(*) FROM {table} WHERE {column.get(table, 'job_id')} = :j"), {"j": job_id}
            ).scalar_one()
            for table in GRAPH_TABLES
        }


def aggregate(engine: Engine, worker_id: str) -> tuple:
    with engine.connect() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT successful_jobs, worker_fault_jobs, updated_at FROM worker_reputation_aggregates "
                    "WHERE worker_id = :w"
                ),
                {"w": worker_id},
            ).one()
        )


@pytest.mark.parametrize("marker", [False, True], ids=["no_marker", "marker"])
def test_an_open_dispute_keeps_the_whole_graph_and_is_a_typed_refusal(
    owner: Engine, purge_engine: Engine, marker: bool  # noqa: F811
) -> None:
    job_id, worker_id = seed(owner, status="OPEN", marker=marker)
    other_id, _ = seed(owner, status="OPEN", marker=True)
    before, other, kept = graph_rows(owner, job_id), graph_rows(owner, other_id), aggregate(owner, worker_id)
    assert before["jobs"] == before["disputes"] == before["job_reputation_contributions"] == 1
    reports: list[object] = []
    subject = provider(purge_engine)

    outcome = subject.purge(job_id, report=reports.append)

    assert outcome == PurgeOutcome.refused(PurgeRefusal.DISPUTE_HELD)
    assert len(reports) == 1
    assert graph_rows(owner, job_id) == before
    assert graph_rows(owner, other_id) == other
    assert aggregate(owner, worker_id) == kept
    assert subject.reconcile(job_id) is PurgeState.PRESENT


@pytest.mark.parametrize("corrected", [False, True], ids=["uncorrected", "corrected"])
def test_a_resolved_dispute_is_purged_with_its_job_and_the_aggregate_stays(
    owner: Engine, purge_engine: Engine, corrected: bool  # noqa: F811
) -> None:
    job_id, worker_id = seed(owner, status="RESOLVED", marker=True, corrected=corrected)
    other_id, _ = seed(owner, status="OPEN", marker=True)
    other, kept = graph_rows(owner, other_id), aggregate(owner, worker_id)

    outcome = provider(purge_engine).purge(job_id)

    assert outcome == PurgeOutcome.purged()
    assert graph_rows(owner, job_id) == dict.fromkeys(GRAPH_TABLES, 0)
    assert graph_rows(owner, other_id) == other
    assert aggregate(owner, worker_id) == kept


class _Direct:
    """The managed consumer's three ports over the native provider, without the Scheduler."""

    admission = None

    def __init__(self, subject: PostgresJobPurge, job_ids: tuple[uuid.UUID, ...]) -> None:
        self.subject = subject
        self.job_ids = job_ids
        self.outcomes: dict[uuid.UUID, PurgeOutcome] = {}

    async def discover(self, *, cursor, max_jobs):  # noqa: ANN001, ANN201
        return JobPurgeCandidateBatch(self.job_ids, cursor)

    async def purge(self, job_id: uuid.UUID) -> PurgeOutcome:
        self.outcomes[job_id] = self.subject.purge(job_id)
        return self.outcomes[job_id]

    async def reconcile(self, job_id: uuid.UUID) -> PurgeState:
        raise AssertionError("a refusal is a settled outcome and is never reconciled")


def test_the_managed_consumer_takes_the_refusal_and_goes_on(owner: Engine, purge_engine: Engine) -> None:  # noqa: F811
    held, _ = seed(owner, status="OPEN", marker=False)
    due, _ = seed(owner, status="RESOLVED", marker=False)
    job_ids = tuple(sorted((held, due)))
    operations = _Direct(provider(purge_engine), job_ids)
    consumer = ManagerJobPurgeOwner(operations, max_scan=2, max_per_cycle=2, owner_capacity=2)

    async def scenario() -> None:
        await consumer.run_once()
        await consumer.drain()

    asyncio.run(scenario())

    assert operations.outcomes == {
        held: PurgeOutcome.refused(PurgeRefusal.DISPUTE_HELD),
        due: PurgeOutcome.purged(),
    }
    assert graph_rows(owner, held)["jobs"] == 1 and graph_rows(owner, due)["jobs"] == 0


@pytest.mark.parametrize(
    ("constraint", "refusal"),
    [("trg_disputes_guard_delete", PurgeRefusal.DISPUTE_HELD), ("trg_jobs_guard_delete", PurgeRefusal.GUARD_REFUSED)],
)
def test_each_delete_guard_has_its_own_refusal(constraint: str, refusal: PurgeRefusal) -> None:
    class Failing:
        def write(self, operation, *, report=None):  # noqa: ANN001, ANN201
            raise DependencyUnavailable(sqlstate="23000", constraint=constraint)

    subject = PostgresJobPurge(Session, lock_timeout_ms=1_000, statement_timeout_ms=1_000)
    subject._uow = Failing()  # noqa: SLF001

    assert subject.purge(uuid.uuid4()) == PurgeOutcome.refused(refusal)


@pytest.mark.parametrize("constraint", [None, "fk_disputes_job_id", "trg_disputes_guard_update"])
def test_another_constraint_is_not_taken_for_a_guard_refusal(constraint: str | None) -> None:
    """Only the two delete guards are a refusal (``DISPUTE_HELD``, ``GUARD_REFUSED``); every other failure stays
    ``UNAVAILABLE`` and is not retried."""
    calls: list[int] = []

    class Failing:
        def write(self, operation, *, report=None):  # noqa: ANN001, ANN201
            calls.append(1)
            raise DependencyUnavailable(sqlstate="23000", constraint=constraint)

    subject = PostgresJobPurge(Session, lock_timeout_ms=1_000, statement_timeout_ms=1_000)
    subject._uow = Failing()  # noqa: SLF001

    assert subject.purge(uuid.uuid4()) == PurgeOutcome.unavailable()
    assert calls == [1]
