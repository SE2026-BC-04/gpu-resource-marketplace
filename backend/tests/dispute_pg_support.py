"""Native PostgreSQL support for the B-DIS transaction tests.

Only an Engine from the verified disposable fixtures (``migrated_database_with_teardown``) may be passed. Seeds commit,
so independent logins see them; teardown resets the disposable schema.

The grants and the four guards are installed by the migration ``0025_dispute_authority`` itself; nothing is applied here.
``AUTHORITY_GRANTS`` only lists them so a test can revoke them as the owner.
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

AUTHORITY_GRANTS = (
    ("SELECT (result_id)", "signed_results", "gpm_api_rw"),
    (
        "SELECT (id, job_id, signed_result_id, status, decision, resolved_at, next_retry_at, resolution_attempts)",
        "disputes",
        "gpm_manager_rw",
    ),
    (
        "UPDATE (status, decision, resolved_at, decision_reason, next_retry_at, resolution_attempts)",
        "disputes",
        "gpm_manager_rw",
    ),
    (
        "UPDATE (effective_category, correction_version, corrected_by_dispute_id, updated_at)",
        "job_reputation_contributions",
        "gpm_manager_rw",
    ),
)


def revoke_authority_grants(engine: Engine) -> None:
    """Take the 0025 grants away again as the owner, for the tests that prove the adapters fail closed without them."""
    with engine.begin() as connection:
        for privilege, table, group in AUTHORITY_GRANTS:
            connection.exec_driver_sql(f"REVOKE {privilege} ON public.{table} FROM {group}")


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
