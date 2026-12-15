"""``TX-OPEN-DISPUTE`` on real PostgreSQL under the native ``gpm_api_app`` login (B-DIS).

Needs the candidate grants of ``dispute_pg_support.CANDIDATE_G3_GRANTS`` (applied by the owner inside the disposable
database): ``0023`` gives the API no ``SELECT`` on ``signed_results (result_id)``. Only the disposable cluster
that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. Waiting is on observed lock state, never a sleep.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from dispute_pg_support import (
    API_LOGIN,
    apply_candidate_grants,
    blocked_on_lock,
    dispute_count,
    other_client,
    seed_job,
    wait_for,
    window_closed,
)
from gpu_marketplace.disputes.filing_ports import Filed, FilingRefused, FilingRequest
from gpu_marketplace.disputes.policy import DISPUTE_WINDOW, FilingRefusal
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown  # noqa: F401 - the documented raise of the port
from gpu_marketplace.repositories.dispute_filing import PostgresDisputeFiling
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    apply_candidate_grants(migrated_database_with_teardown)
    return migrated_database_with_teardown


@pytest.fixture
def filing(owner: Engine, native) -> PostgresDisputeFiling:  # noqa: F811
    return PostgresDisputeFiling(native(API_LOGIN), lock_timeout_ms=10_000, statement_timeout_ms=15_000)


def request_for(requester: str, job_id: str, reason: str = "the signed outcome is wrong") -> FilingRequest:
    return FilingRequest(requester_id=UUID(requester), job_id=UUID(job_id), reason=reason)


def test_owner_files_one_open_dispute(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner)
    outcome = filing.file(request_for(seeded.client_id, seeded.job_id))
    assert isinstance(outcome, Filed)
    with owner.connect() as c:
        row = c.execute(
            text(
                "SELECT d.id, d.client_id::text, d.signed_result_id::text, d.status, d.decision, d.resolved_at, "
                "d.next_retry_at, d.filed_at >= j.terminal_at AS after_terminal, d.reason "
                "FROM disputes AS d JOIN jobs AS j ON j.id = d.job_id WHERE d.job_id = :j"
            ),
            {"j": seeded.job_id},
        ).one()
    assert row.id == outcome.dispute_id
    assert (row.client_id, row.signed_result_id, row.status) == (seeded.client_id, seeded.result_id, "OPEN")
    assert (row.decision, row.resolved_at, row.next_retry_at, row.after_terminal) == (None, None, None, True)
    assert row.reason == "the signed outcome is wrong"


def test_stored_filing_instant_is_inside_the_window(owner: Engine, filing: PostgresDisputeFiling) -> None:
    """R291-01: the persisted evidence lies in ``[terminal_at, terminal_at + 168h)``, even for a late filing."""
    seeded = seed_job(owner, terminal_age=DISPUTE_WINDOW - timedelta(seconds=30))
    assert isinstance(filing.file(request_for(seeded.client_id, seeded.job_id)), Filed)
    with owner.connect() as c:
        inside = c.execute(
            text(
                "SELECT d.filed_at >= j.terminal_at AND d.filed_at < j.terminal_at + interval '168 hours' "
                "FROM disputes AS d JOIN jobs AS j ON j.id = d.job_id WHERE d.job_id = :j"
            ),
            {"j": seeded.job_id},
        ).scalar_one()
    assert inside is True


def test_failed_job_with_receipt_is_eligible(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner, status="FAILED", category="WORKER_FAULT")
    assert isinstance(filing.file(request_for(seeded.client_id, seeded.job_id)), Filed)


def test_other_client_gets_not_found_and_takes_no_lock(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner)
    stranger = other_client(owner)
    assert filing.file(request_for(stranger, seeded.job_id)) == FilingRefused(FilingRefusal.JOB_NOT_FOUND)
    assert dispute_count(owner, seeded.job_id) == 0


def test_unknown_job_gets_not_found(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner)
    unknown = "00000000-0000-4000-8000-000000000001"
    assert filing.file(request_for(seeded.client_id, unknown)) == FilingRefused(FilingRefusal.JOB_NOT_FOUND)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status": "RUNNING", "receipt": False},
        {"status": "QUEUED", "receipt": False},
        {"status": "CANCELLED", "receipt": False},
        {"status": "FAILED", "receipt": False},  # a Manager SYSTEM_FAULT style end: no signed receipt
        {"status": "COMPLETED", "receipt": False},
    ],
    ids=["running", "queued", "cancelled", "failed-without-receipt", "completed-without-receipt"],
)
def test_ineligible_job_is_refused_and_writes_nothing(
    owner: Engine, filing: PostgresDisputeFiling, kwargs: dict[str, object]
) -> None:
    seeded = seed_job(owner, **kwargs)  # type: ignore[arg-type]
    assert filing.file(request_for(seeded.client_id, seeded.job_id)) == FilingRefused(FilingRefusal.NOT_ELIGIBLE)
    assert dispute_count(owner, seeded.job_id) == 0


def test_window_inside_and_outside(owner: Engine, filing: PostgresDisputeFiling) -> None:
    inside = seed_job(owner, terminal_age=DISPUTE_WINDOW - timedelta(seconds=30))
    outside = seed_job(owner, terminal_age=DISPUTE_WINDOW + timedelta(seconds=30))
    assert isinstance(filing.file(request_for(inside.client_id, inside.job_id)), Filed)
    assert filing.file(request_for(outside.client_id, outside.job_id)) == FilingRefused(FilingRefusal.WINDOW_CLOSED)
    assert dispute_count(owner, outside.job_id) == 0


def test_second_filing_is_refused_as_already_filed(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner)
    assert isinstance(filing.file(request_for(seeded.client_id, seeded.job_id)), Filed)
    assert filing.file(request_for(seeded.client_id, seeded.job_id)) == FilingRefused(FilingRefusal.ALREADY_FILED)
    assert dispute_count(owner, seeded.job_id) == 1


def test_simultaneous_filings_insert_exactly_one(owner: Engine, filing: PostgresDisputeFiling) -> None:
    seeded = seed_job(owner)
    barrier = threading.Barrier(2)

    def attempt() -> object:
        barrier.wait(15)
        return filing.file(request_for(seeded.client_id, seeded.job_id))

    with ThreadPoolExecutor(2) as pool:
        results = [future.result(30) for future in [pool.submit(attempt), pool.submit(attempt)]]
    assert sum(isinstance(result, Filed) for result in results) == 1
    assert FilingRefused(FilingRefusal.ALREADY_FILED) in results
    assert dispute_count(owner, seeded.job_id) == 1


def test_the_clock_is_sampled_after_the_job_lock(owner: Engine, filing: PostgresDisputeFiling) -> None:
    """The window closes while the filing waits for the Job lock: the decision uses the instant after the wait."""
    seeded = seed_job(owner, terminal_age=DISPUTE_WINDOW - timedelta(seconds=6))
    holder = owner.connect()
    try:
        holder.exec_driver_sql("BEGIN")
        holder.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": seeded.job_id})
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(filing.file, request_for(seeded.client_id, seeded.job_id))
            wait_for(lambda: blocked_on_lock(owner, API_LOGIN), what="the filing to wait for the Job lock")
            assert not window_closed(owner, seeded.job_id), "the wait began too late"
            wait_for(lambda: window_closed(owner, seeded.job_id), what="the window to close")
            holder.rollback()
            outcome = future.result(30)
    finally:
        holder.close()
    assert outcome == FilingRefused(FilingRefusal.WINDOW_CLOSED)
    assert dispute_count(owner, seeded.job_id) == 0


def test_without_the_receipt_grant_the_filing_fails_closed(
    migrated_database_with_teardown: Engine, native  # noqa: F811
) -> None:
    """No candidate grant applied: the API cannot read the receipt id, so nothing is inserted."""
    seeded = seed_job(migrated_database_with_teardown)
    plain = PostgresDisputeFiling(native(API_LOGIN), lock_timeout_ms=10_000, statement_timeout_ms=15_000)
    with pytest.raises(DependencyUnavailable):
        plain.file(request_for(seeded.client_id, seeded.job_id))
    assert dispute_count(migrated_database_with_teardown, seeded.job_id) == 0


def test_wrong_login_is_refused(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    wrong = PostgresDisputeFiling(native("gpm_manager_app"), lock_timeout_ms=10_000, statement_timeout_ms=15_000)
    with pytest.raises(DependencyUnavailable):
        wrong.file(request_for(seeded.client_id, seeded.job_id))
    assert dispute_count(owner, seeded.job_id) == 0
