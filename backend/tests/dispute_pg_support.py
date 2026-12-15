"""Native PostgreSQL support for the B-DIS transaction tests.

Only an Engine from the verified disposable fixtures (``migrated_database_with_teardown``) may be passed. Seeds commit,
so independent logins see them; teardown resets the disposable schema, which also discards the candidate grants.

``CANDIDATE_G3_GRANTS`` is the privilege matrix of section 5 of ``TV2_B_DIS_IMPLEMENTATION.md``. It is applied by the
owner inside the test database ONLY: no migration carries it yet, so a green test proves the transactions work with
exactly these grants, not that the grants are accepted or installed.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.engine import Engine

from phase2_pg_support import (
    CONTRIBUTION_INSERT,
    contribution_params,
    insert_attempt,
    insert_inbox,
    insert_signed,
    seed_phase1,
)
from test_schema_constraints import add_user, new_id

API_LOGIN = "gpm_api_app"
MANAGER_LOGIN = "gpm_manager_app"

CANDIDATE_G3_GRANTS = (
    "GRANT SELECT (result_id) ON public.signed_results TO gpm_api_rw",
    "GRANT SELECT (id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts) "
    "ON public.disputes TO gpm_manager_rw",
    "GRANT UPDATE (status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts) "
    "ON public.disputes TO gpm_manager_rw",
    "GRANT UPDATE (effective_category, correction_version, corrected_by_dispute_id, updated_at) "
    "ON public.job_reputation_contributions TO gpm_manager_rw",
)

# Candidate guards of section 5.6: a BEFORE UPDATE row guard (a correction is written once, while its Dispute is OPEN, carries its
# net aggregate delta in the same statement, and never changes again) and two DEFERRED constraint triggers that make the two-way invariant a COMMIT-time fact: a
# correction commits only with the same Dispute RESOLVED as UPHELD, and an UPHELD resolution commits only with exactly its
# correction. Like the grants they are applied by the owner inside the disposable database only.
CANDIDATE_G3_GUARDS = (
    """CREATE FUNCTION public.fn_job_reputation_contributions_guard_update() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $g$
BEGIN
    IF NEW.correction_version IS DISTINCT FROM OLD.correction_version
       OR NEW.corrected_by_dispute_id IS DISTINCT FROM OLD.corrected_by_dispute_id
       OR NEW.effective_category IS DISTINCT FROM OLD.effective_category THEN
        IF OLD.correction_version <> 0 THEN
            RAISE EXCEPTION 'contribution_correction_immutable'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
        IF NEW.correction_version <> 1 OR NOT EXISTS (
               SELECT 1 FROM public.disputes d
                WHERE d.id = NEW.corrected_by_dispute_id AND d.job_id = NEW.job_id AND d.status = 'OPEN') THEN
            RAISE EXCEPTION 'contribution_correction_without_open_dispute'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
        -- The net lifetime delta is part of the correction: the same statement moves the aggregate, once, because a
        -- correction can only be written once. The aggregate is written even for a zero delta, so that the single
        -- write per transaction below also fences a separate aggregate UPDATE next to a zero-delta correction. A missing
        -- aggregate row refuses the whole correction.
        UPDATE public.worker_reputation_aggregates a
           SET successful_jobs = a.successful_jobs
                   + (CASE WHEN NEW.effective_category = 'SUCCESS' THEN 1 ELSE 0 END)
                   - (CASE WHEN OLD.effective_category = 'SUCCESS' THEN 1 ELSE 0 END),
               worker_fault_jobs = a.worker_fault_jobs
                   + (CASE WHEN NEW.effective_category = 'WORKER_FAULT' THEN 1 ELSE 0 END)
                   - (CASE WHEN OLD.effective_category = 'WORKER_FAULT' THEN 1 ELSE 0 END),
               updated_at = clock_timestamp()
         WHERE a.worker_id = NEW.worker_id;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'contribution_correction_without_aggregate'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'trg_job_reputation_contributions_guard_update';
        END IF;
    END IF;
    RETURN NEW;
END;
$g$""",
    """CREATE TRIGGER trg_job_reputation_contributions_guard_update
    BEFORE UPDATE ON public.job_reputation_contributions
    FOR EACH ROW EXECUTE FUNCTION public.fn_job_reputation_contributions_guard_update()""",
    """CREATE FUNCTION public.fn_job_reputation_contributions_check_correction() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $g$
BEGIN
    IF NEW.correction_version = 1 AND NOT EXISTS (
           SELECT 1 FROM public.disputes d
            WHERE d.id = NEW.corrected_by_dispute_id AND d.job_id = NEW.job_id
              AND d.status = 'RESOLVED' AND d.decision = 'UPHELD') THEN
        RAISE EXCEPTION 'contribution_correction_without_upheld_dispute'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_job_reputation_contributions_check_correction';
    END IF;
    RETURN NULL;
END;
$g$""",
    """CREATE CONSTRAINT TRIGGER trg_job_reputation_contributions_check_correction
    AFTER UPDATE ON public.job_reputation_contributions
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION public.fn_job_reputation_contributions_check_correction()""",
    """CREATE FUNCTION public.fn_worker_reputation_aggregates_guard_update() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $g$
DECLARE
    writer xid8;
BEGIN
    -- One write per aggregate row per transaction. A resolution transaction writes the aggregate exactly once, through the
    -- correction; any other aggregate write in it, before or after, is a second write and is refused. Finalization writes one
    -- aggregate row once per transaction and is unchanged.
    -- ``OLD.xmin`` is the transaction that wrote the old version, and inside a SAVEPOINT that is the SUBTRANSACTION id, which
    -- never equals the top-level id of ``pg_current_xact_id()``. So the test is not an id comparison: the old version was
    -- written by this very transaction exactly when its writer is still ``in progress`` (a released savepoint stays in
    -- progress until the top-level COMMIT; a rolled-back one is aborted and leaves no visible version). A version written
    -- by another transaction that we can see has committed.
    writer := (((pg_current_xact_id()::text::bigint >> 32) << 32) | OLD.xmin::text::bigint)::text::xid8;
    IF pg_xact_status(writer) = 'in progress' THEN
        RAISE EXCEPTION 'aggregate_second_write_in_transaction'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'trg_worker_reputation_aggregates_guard_update';
    END IF;
    RETURN NEW;
END;
$g$""",
    """CREATE TRIGGER trg_worker_reputation_aggregates_guard_update
    BEFORE UPDATE ON public.worker_reputation_aggregates
    FOR EACH ROW EXECUTE FUNCTION public.fn_worker_reputation_aggregates_guard_update()""",
    """CREATE FUNCTION public.fn_disputes_check_resolution() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $g$
BEGIN
    IF NEW.decision = 'UPHELD' AND NOT EXISTS (
           SELECT 1 FROM public.job_reputation_contributions c
            WHERE c.job_id = NEW.job_id AND c.correction_version = 1 AND c.corrected_by_dispute_id = NEW.id) THEN
        RAISE EXCEPTION 'dispute_upheld_without_correction'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    IF EXISTS (SELECT 1 FROM public.retention_exceptions e WHERE e.dispute_id = NEW.id AND e.status = 'OPEN') THEN
        RAISE EXCEPTION 'dispute_resolved_with_open_marker'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    IF NEW.decision = 'REJECTED' AND EXISTS (
           SELECT 1 FROM public.job_reputation_contributions c WHERE c.corrected_by_dispute_id = NEW.id) THEN
        RAISE EXCEPTION 'dispute_rejected_with_correction'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = 'trg_disputes_check_resolution';
    END IF;
    RETURN NULL;
END;
$g$""",
    """CREATE CONSTRAINT TRIGGER trg_disputes_check_resolution
    AFTER UPDATE ON public.disputes
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (OLD.status = 'OPEN' AND NEW.status = 'RESOLVED')
    EXECUTE FUNCTION public.fn_disputes_check_resolution()""",
)


def apply_candidate_grants(engine: Engine) -> None:
    """The candidate authority: the grants, then the guards. The name is kept for the existing fixtures."""
    with engine.begin() as connection:
        for statement in CANDIDATE_G3_GRANTS + CANDIDATE_G3_GUARDS:
            connection.exec_driver_sql(statement)


@dataclass(frozen=True)
class Disputable:
    job_id: str
    client_id: str
    worker_id: str
    listing_id: str
    result_id: str | None


def seed_job(
    engine: Engine,
    *,
    status: str = "COMPLETED",
    terminal_age: timedelta = timedelta(hours=1),
    receipt: bool = True,
    category: str = "SUCCESS",
    aggregate: tuple[int, int] = (1, 0),
) -> Disputable:
    """A terminal Job of one Client, optionally with its accepted receipt, contribution and Worker aggregate.

    Triggers are skipped for the seed only: an accepted receipt needs a settlement closure the seed does not model.
    """
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        # ck_jobs_started_at_never_running: a CANCELLED Job never started, so it is seeded QUEUED and then ended.
        phase1 = seed_phase1(c, status="QUEUED" if status == "CANCELLED" else status, terminal_age=terminal_age)
        if status == "CANCELLED":
            c.execute(
                text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() - :age WHERE id = :j"),
                {"age": terminal_age, "j": phase1.job_id},
            )
        result_id: str | None = None
        if receipt:
            attempt = insert_attempt(c, phase1.job_id)
            result_id = new_id()
            insert_inbox(c, phase1.job_id, attempt, result=result_id)
            insert_signed(c, phase1, attempt, result=result_id)
            c.execute(
                text(CONTRIBUTION_INSERT),
                contribution_params(phase1, initial=category, effective=category),
            )
            c.execute(
                text(
                    "INSERT INTO worker_reputation_aggregates (worker_id, successful_jobs, worker_fault_jobs) "
                    "VALUES (:w, :s, :f) ON CONFLICT (worker_id) DO UPDATE SET successful_jobs = :s, "
                    "worker_fault_jobs = :f"
                ),
                {"w": phase1.worker_id, "s": aggregate[0], "f": aggregate[1]},
            )
    return Disputable(phase1.job_id, phase1.client_id, phase1.worker_id, phase1.listing_id, result_id)


def other_client(engine: Engine) -> str:
    with engine.begin() as c:
        return add_user(c, "CLIENT")


def insert_open_dispute(engine: Engine, seeded: Disputable, *, marker: bool = False) -> str:
    """An OPEN Dispute written by the owner, as the API would have filed it."""
    with engine.begin() as c:
        dispute = c.execute(
            text(
                "INSERT INTO disputes (job_id, signed_result_id, client_id, reason) VALUES (:j, :r, :c, 'wrong') "
                "RETURNING id"
            ),
            {"j": seeded.job_id, "r": seeded.result_id, "c": seeded.client_id},
        ).scalar_one()
        if marker:
            c.execute(
                text(
                    "INSERT INTO retention_exceptions "
                    "(job_id, dispute_id, reason_code, detected_at, warning_due_at, critical_due_at) VALUES "
                    "(:j, :d, 'UNRESOLVED_DISPUTE', now(), now() + interval '1 hour', now() + interval '24 hours')"
                ),
                {"j": seeded.job_id, "d": dispute},
            )
    return str(dispute)


def hold_worker(engine: Engine, worker_id: str) -> None:
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(), "
                "security_hold_version = security_hold_version + 1 WHERE id = :w"
            ),
            {"w": worker_id},
        )


def wait_for(predicate, *, timeout: float = 15.0, what: str = "condition") -> None:  # type: ignore[no-untyped-def]
    """Poll a condition of the database. This waits for an observed fact, it does not guess a duration."""
    deadline = time.monotonic() + timeout
    gate = threading.Event()
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        gate.wait(0.02)


def blocked_on_lock(engine: Engine, login: str, wait_event: str | None = None) -> bool:
    """True when a backend of ``login`` is waiting for a lock (optionally of one wait event, e.g. ``advisory``)."""
    with engine.connect() as c:
        return bool(
            c.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename = :u AND wait_event_type = 'Lock' "
                    "AND (CAST(:e AS text) IS NULL OR wait_event = :e)"
                ),
                {"u": login, "e": wait_event},
            ).scalar_one()
        )


def window_closed(engine: Engine, job_id: str) -> bool:
    with engine.connect() as c:
        return bool(
            c.execute(
                text("SELECT clock_timestamp() >= terminal_at + interval '168 hours' FROM jobs WHERE id = :j"),
                {"j": job_id},
            ).scalar_one()
        )


def dispute_count(engine: Engine, job_id: str) -> int:
    with engine.connect() as c:
        return c.execute(text("SELECT count(*) FROM disputes WHERE job_id = :j"), {"j": job_id}).scalar_one()
