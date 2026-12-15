"""The pure retention policy against the real purge provider and the ``0016`` schema, on real PostgreSQL.

For each seeded Job the facts are read back as the owner and judged by ``evaluate_job``; the provider then runs under
its native login. The two must agree: an OPEN Dispute is ``DISPUTE_HELD`` and the provider keeps the whole graph, a
RESOLVED one is ``ELIGIBLE`` and goes. The marker row is read through its real columns. Only the disposable cluster
that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal
from gpu_marketplace.jobs.retention_policy import (
    CleanupCategory,
    JobRetentionFacts,
    MarkerAction,
    MarkerFacts,
    RetentionDecision,
    classify,
    evaluate_job,
    marker_due,
)
from test_dispute_purge_postgres import graph_rows, seed
from test_job_purge_postgres import owner, provider, purge_engine  # noqa: F401 - owner and purge_engine are fixtures


def read_facts(engine: Engine, job_id: uuid.UUID) -> tuple[JobRetentionFacts, object]:
    with engine.connect() as c:
        now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        job = c.execute(
            text(
                "SELECT j.status, j.terminal_at, w.security_hold FROM jobs j JOIN workers w ON w.id = j.worker_id "
                "WHERE j.id = :j"
            ),
            {"j": job_id},
        ).one()
        attempts = c.execute(
            text(
                "SELECT settlement_state, settlement_closed_as, settlement_kind FROM execution_attempts "
                "WHERE job_id = :j"
            ),
            {"j": job_id},
        ).all()
        unreleased = c.execute(
            text("SELECT count(*) FROM allocations WHERE job_id = :j AND state <> 'RELEASED'"), {"j": job_id}
        ).scalar_one()
        dispute = c.execute(text("SELECT status FROM disputes WHERE job_id = :j"), {"j": job_id}).scalar_one_or_none()
    settled = all(
        state == "IDLE" or (state == "CLOSED" and closed_as == "COMMITTED" and kind in ("FINALIZE", "FALLBACK"))
        for state, closed_as, kind in attempts
    )
    return (
        JobRetentionFacts(
            status=job.status,
            terminal_at=job.terminal_at,
            security_hold=job.security_hold,
            settlement_settled=settled,
            allocation_released=unreleased == 0,
            dispute_status=dispute,
        ),
        now,
    )


def test_an_open_dispute_is_held_by_the_policy_and_by_the_provider(owner: Engine, purge_engine: Engine) -> None:  # noqa: F811
    job_id, _ = seed(owner, status="OPEN", marker=True)
    before = graph_rows(owner, job_id)

    job_facts, now = read_facts(owner, job_id)
    assert evaluate_job(job_facts, now) is RetentionDecision.DISPUTE_HELD

    outcome = provider(purge_engine).purge(job_id)
    assert outcome == PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED)
    result = classify(outcome)
    assert (result.category, result.alert) == (CleanupCategory.ANOMALY, True)
    assert graph_rows(owner, job_id) == before


def test_a_resolved_dispute_is_eligible_by_the_policy_and_purged_by_the_provider(
    owner: Engine, purge_engine: Engine  # noqa: F811
) -> None:
    job_id, _ = seed(owner, status="RESOLVED", marker=True)

    job_facts, now = read_facts(owner, job_id)
    assert evaluate_job(job_facts, now) is RetentionDecision.ELIGIBLE

    outcome = provider(purge_engine).purge(job_id)
    assert classify(outcome).category is CleanupCategory.PURGED
    assert graph_rows(owner, job_id)["jobs"] == 0


def test_the_marker_row_is_judged_through_its_real_columns(owner: Engine) -> None:
    job_id, _ = seed(owner, status="OPEN", marker=True)
    with owner.connect() as c:
        row = c.execute(
            text(
                "SELECT e.status, e.detected_at, e.warning_raised_at, e.critical_raised_at, d.status AS dispute "
                "FROM retention_exceptions e JOIN disputes d ON d.id = e.dispute_id WHERE e.job_id = :j"
            ),
            {"j": job_id},
        ).one()
    open_marker = MarkerFacts(row.status, row.detected_at, row.warning_raised_at, row.critical_raised_at, row.dispute)

    assert marker_due(open_marker, row.detected_at + timedelta(minutes=59)) == ()
    assert marker_due(open_marker, row.detected_at + timedelta(hours=1)) == (MarkerAction.RAISE_WARNING,)
    assert MarkerAction.RAISE_CRITICAL in marker_due(open_marker, row.detected_at + timedelta(hours=24))

    resolved = MarkerFacts(row.status, row.detected_at, None, None, "RESOLVED")
    assert marker_due(resolved, row.detected_at) == (MarkerAction.CLOSE,)
