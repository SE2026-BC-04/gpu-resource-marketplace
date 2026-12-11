"""Native Manager-login PostgreSQL proofs for the discovery reads (TV2-P2B-13).

The reads need the Manager's Phase 2 column grants, which belong to the R2 revision
``0007_phase2b_r2_grants`` (TV2-P2B-08). While that revision is not in the migration
chain every test here is skipped as NOT_RUN. No test grants a runtime role anything.

Test IDs are those of ``P2B_TEST_MATRIX.md``. Only the read-port part of each is covered:
the parts that need ``finalize_one``, ``deadline_fallback``, ``reconcile_settlement`` or the
Manager cycle are not run here. Rows are seeded by the disposable cluster's owner.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from conftest import BACKEND_ROOT
from gpu_marketplace.repositories.candidate_discovery import PostgresCandidateDiscovery
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.repositories.finalization_contract import PendingCursor
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from phase2_pg_support import inbox_params, insert_attempt, new_id, row_counts, seed_phase1
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials

R2_REVISION = "0007_phase2b_r2_grants"
TIMEOUTS = {"lock_timeout_ms": 500, "statement_timeout_ms": 5_000}

INSERT_AT = (
    "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, bound_attempt_id, "
    "original_envelope_raw, envelope_sha256, state, rejection_code, processed_at, received_at) "
    "VALUES (:id, :result, :claimed_job, :claimed_attempt, :bound_job, :bound_attempt, :raw, :sha, :state, :code, "
    ":processed, :received)"
)


def _r2_in_chain() -> bool:
    try:
        return ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini"))).get_revision(R2_REVISION) is not None
    except CommandError:
        return False


pytestmark = pytest.mark.skipif(
    not _r2_in_chain(),
    reason=f"NOT_RUN: needs the Manager Phase 2 grants of {R2_REVISION} (TV2-P2B-08, not merged)",
)


@dataclass(frozen=True)
class Job:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    listing_id: uuid.UUID
    deadline: datetime


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def native(owner: Engine, test_database: Any) -> Iterator[dict[str, sessionmaker[Session]]]:
    """Session factories that really log in as the runtime roles (no SET ROLE)."""
    with restored_login_role_credentials(owner):
        engines: list[Engine] = []
        factories: dict[str, sessionmaker[Session]] = {}
        try:
            for role in RUNTIME_LOGIN_ROLES:
                password = secrets.token_hex(16)
                with owner.begin() as connection:
                    connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
                url = make_url(test_database.url).set(username=role, password=password)
                engine = create_engine(url.render_as_string(hide_password=False))
                engines.append(engine)
                factories[role] = sessionmaker(engine)
            yield factories
        finally:
            for engine in engines:
                engine.dispose()


@pytest.fixture
def port(native: dict[str, sessionmaker[Session]]) -> PostgresCandidateDiscovery:
    return PostgresCandidateDiscovery(native["gpm_manager_app"], **TIMEOUTS)


def _now(owner: Engine) -> datetime:
    with owner.connect() as connection:
        return connection.execute(text("SELECT clock_timestamp()")).scalar_one()


def _job(owner: Engine, deadline: datetime, *, status: str = "RUNNING") -> Job:
    """One Job with its attempt, due at ``deadline``."""
    with owner.begin() as connection:
        seed = seed_phase1(connection, status=status)
        attempt = insert_attempt(
            connection,
            seed.job_id,
            started=deadline - timedelta(seconds=180),
            finish=deadline - timedelta(seconds=120),
            hard=deadline,
        )
    return Job(uuid.UUID(seed.job_id), uuid.UUID(attempt), uuid.UUID(seed.listing_id), deadline)


def _inbox(owner: Engine, job: Job, received: datetime, **over: object) -> uuid.UUID:
    params = inbox_params(str(job.job_id), str(job.attempt_id), **over)
    params["received"] = received
    with owner.begin() as connection:
        connection.execute(text(INSERT_AT), params)
    return uuid.UUID(str(params["id"]))


def _rejected(received: datetime) -> dict[str, object]:
    return {"state": "REJECTED", "code": "INVALID_SIGNATURE", "processed": received}


def _ids(candidates: tuple[Any, ...]) -> list[uuid.UUID]:
    return [candidate.inbox_id for candidate in candidates]


def _pages(read: Any, bound: int) -> list[Any]:
    """Every item of one pass, following the page cursor."""
    found: list[Any] = []
    after = None
    for _ in range(100):
        batch = read(after, bound)
        jobs = hasattr(batch, "jobs")
        page = batch.jobs if jobs else batch.candidates
        assert len(page) <= bound
        found.extend(page)
        if not batch.has_more:
            assert batch.next_after is None
            return found
        last = page[-1]
        assert batch.next_after == ((last.hard_deadline_at, last.job_id) if jobs else (last.received_at, last.inbox_id))
        after = batch.next_after
    raise AssertionError("the pass did not end")


@dataclass(frozen=True)
class Interleaved:
    """P2B-DRT-39 data: three Jobs, interleaved rows, one terminal Job."""

    first: Job
    second: Job
    terminal: Job
    expected: list[uuid.UUID]
    of_first: list[uuid.UUID]
    of_terminal: uuid.UUID


@pytest.fixture
def interleaved(owner: Engine) -> Interleaved:
    deadline = _now(owner) + timedelta(hours=1)
    first, second = _job(owner, deadline), _job(owner, deadline)
    terminal = _job(owner, deadline, status="COMPLETED")
    base = deadline - timedelta(seconds=100)

    def at(seconds: int) -> datetime:
        return base + timedelta(seconds=seconds)

    of_terminal = _inbox(owner, terminal, at(0))
    a = _inbox(owner, first, at(1))
    b = _inbox(owner, second, at(2))
    tied = sorted([str(uuid.uuid4()), str(uuid.uuid4())])
    c = _inbox(owner, first, at(3), id=tied[1])
    d = _inbox(owner, second, at(3), id=tied[0])
    _inbox(owner, second, at(4), **_rejected(at(4)))
    _inbox(owner, terminal, at(5), state="ACCEPTED", processed=at(5))
    on_time = _inbox(owner, first, deadline - timedelta(microseconds=1))
    _inbox(owner, first, deadline)
    _inbox(owner, second, deadline + timedelta(seconds=1))
    return Interleaved(first, second, terminal, [a, b, d, c, on_time], [a, c, on_time], of_terminal)


def test_pending_candidates_are_on_time_rows_of_running_jobs_in_global_order(
    port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    """P2B-DRT-39: state, on-time and Job filters, ties by id, identifiers only."""
    batch = port.list_pending_candidates(None, 50)

    assert _ids(batch.candidates) == interleaved.expected
    assert (batch.has_more, batch.next_after) == (False, None)
    head = batch.candidates[0]
    assert (head.job_id, head.attempt_id) == (interleaved.first.job_id, interleaved.first.attempt_id)


@pytest.mark.parametrize("bound", [1, 2, 4, 5, 6])
def test_pages_cover_the_pending_order_without_loss_or_repeat(
    port: PostgresCandidateDiscovery, interleaved: Interleaved, bound: int
) -> None:
    assert _ids(tuple(_pages(port.list_pending_candidates, bound))) == interleaved.expected


def test_a_pass_can_continue_from_the_last_examined_item(
    port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    """Port part of P2B-DRT-51: a partly examined page is continued, nothing is skipped."""
    page = port.list_pending_candidates(None, 5)
    examined = page.candidates[1]

    rest = port.list_pending_candidates((examined.received_at, examined.inbox_id), 5)

    assert _ids(rest.candidates) == interleaved.expected[2:]


def test_a_row_committed_after_the_read_is_found_by_a_later_pass(
    owner: Engine, port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    """Port part of P2B-DRT-52: an exhausted cursor proves nothing; ``None`` rescans."""
    whole = port.list_pending_candidates(None, 50)
    end = (whole.candidates[-1].received_at, whole.candidates[-1].inbox_id)
    late_commit = _inbox(owner, interleaved.second, interleaved.second.deadline - timedelta(seconds=99, microseconds=500))

    assert port.list_pending_candidates(end, 50).candidates == ()
    assert late_commit in _ids(port.list_pending_candidates(None, 50).candidates)


def test_a_new_process_rescans_durable_state_and_skips_settled_rows(
    owner: Engine, native: dict[str, sessionmaker[Session]], interleaved: Interleaved
) -> None:
    """P2B-DRT-37, read part: nothing in memory is needed for progress."""
    first = PostgresCandidateDiscovery(native["gpm_manager_app"], **TIMEOUTS)
    job_id = interleaved.first.job_id
    seen = _ids(first.iter_eligible_inbox(job_id, None, 1).candidates)
    with owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'INVALID_SIGNATURE', "
                "processed_at = clock_timestamp() WHERE id = :id"
            ),
            {"id": interleaved.of_first[1]},
        )

    restarted = PostgresCandidateDiscovery(native["gpm_manager_app"], **TIMEOUTS)
    again = restarted.iter_eligible_inbox(job_id, None, 50)

    assert seen == interleaved.of_first[:1]
    assert _ids(again.candidates) == [interleaved.of_first[0], interleaved.of_first[2]]


@pytest.mark.parametrize("bound", [1, 2, 3, 4])
def test_the_job_read_returns_only_that_jobs_on_time_pending_rows(
    port: PostgresCandidateDiscovery, interleaved: Interleaved, bound: int
) -> None:
    found: list[uuid.UUID] = []
    cursor = None
    for _ in range(len(interleaved.of_first) + 1):
        batch = port.iter_eligible_inbox(interleaved.first.job_id, cursor, bound)
        found.extend(_ids(batch.candidates))
        if not batch.has_more:
            break
        cursor = batch.scanned_through

    assert (found, batch.has_more) == (interleaved.of_first, False)


def test_the_job_read_does_not_filter_the_job_status(
    port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    """B-IF-05 names only the row state and the deadline; B-IF-07A hides terminal Jobs."""
    batch = port.iter_eligible_inbox(interleaved.terminal.job_id, None, 5)

    assert _ids(batch.candidates) == [interleaved.of_terminal]


def test_an_unknown_job_has_no_candidates(port: PostgresCandidateDiscovery, interleaved: Interleaved) -> None:
    batch = port.iter_eligible_inbox(uuid.UUID(new_id()), None, 5)

    assert (batch.candidates, batch.has_more, batch.scanned_through) == ((), False, None)


@pytest.mark.parametrize("bound", [1, 2, 3, 10])
def test_due_jobs_are_running_jobs_past_their_deadline_in_order(
    owner: Engine, port: PostgresCandidateDiscovery, bound: int
) -> None:
    """P2B-DRT-41, listing part: filter, order, ties, a PAUSED Listing, both cursor fields."""
    now = _now(owner)
    older, tie = now - timedelta(hours=2), now - timedelta(hours=1)
    oldest = _job(owner, older)
    tied = [_job(owner, tie), _job(owner, tie)]
    _job(owner, now + timedelta(hours=1))
    _job(owner, older, status="COMPLETED")
    _job(owner, older, status="FAILED")
    with owner.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"), {"id": oldest.listing_id})
    _inbox(owner, tied[0], tie - timedelta(seconds=1))

    found = _pages(port.list_due_running_jobs, bound)

    expected = [oldest, *sorted(tied, key=lambda job: job.job_id)]
    assert [(job.job_id, job.hard_deadline_at) for job in found] == [(job.job_id, job.deadline) for job in expected]


def test_a_job_becomes_due_only_at_its_deadline(owner: Engine, port: PostgresCandidateDiscovery) -> None:
    job = _job(owner, _now(owner) + timedelta(seconds=2))

    assert port.list_due_running_jobs(None, 5).jobs == ()
    with owner.connect() as connection:
        connection.execute(text("SELECT pg_sleep_until(CAST(:t AS timestamptz))"), {"t": job.deadline})

    assert [due.job_id for due in port.list_due_running_jobs(None, 5).jobs] == [job.job_id]


def _read_all(port: PostgresCandidateDiscovery, job_id: uuid.UUID) -> None:
    port.iter_eligible_inbox(job_id, None, 5)
    port.list_pending_candidates(None, 5)
    port.list_due_running_jobs(None, 5)


def test_the_reads_wait_for_no_row_lock_of_a_writer(
    owner: Engine, port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    with owner.connect() as writer, writer.begin():
        for table in ("gpu_listings", "jobs", "execution_attempts", "result_inbox"):
            writer.execute(text(f"SELECT 1 FROM {table} FOR UPDATE")).all()

        assert _ids(port.list_pending_candidates(None, 50).candidates) == interleaved.expected
        _read_all(port, interleaved.first.job_id)


def test_the_native_manager_reads_without_raw_bytes_and_writes_nothing(
    owner: Engine, native: dict[str, sessionmaker[Session]], interleaved: Interleaved
) -> None:
    """P2B-DRT-40, discovery part: existing grants, explicit columns, no write."""
    sessions = native["gpm_manager_app"]
    sent: list[str] = []
    event.listen(sessions.kw["bind"], "before_cursor_execute", lambda _c, _k, statement, *_a: sent.append(statement))
    with owner.connect() as connection:
        before = row_counts(connection)
        versions = connection.execute(text("SELECT id, xmin::text FROM result_inbox ORDER BY id")).all()

    _read_all(PostgresCandidateDiscovery(sessions, **TIMEOUTS), interleaved.first.job_id)

    data = [statement for statement in sent if "execution_attempts" in statement]
    assert len(data) == 3
    assert all("*" not in statement and "original_envelope_raw" not in statement for statement in data)
    with owner.connect() as connection:
        assert row_counts(connection) == before
        assert connection.execute(text("SELECT id, xmin::text FROM result_inbox ORDER BY id")).all() == versions


def test_the_api_login_is_refused_by_the_port(
    native: dict[str, sessionmaker[Session]], interleaved: Interleaved
) -> None:
    api = PostgresCandidateDiscovery(native["gpm_api_app"], **TIMEOUTS)

    with pytest.raises(DependencyUnavailable):
        api.iter_eligible_inbox(interleaved.first.job_id, None, 5)
    with pytest.raises(DependencyUnavailable):
        api.list_pending_candidates(None, 5)
    with pytest.raises(DependencyUnavailable):
        api.list_due_running_jobs(None, 5)


def _sent_by_the_manager(sessions: sessionmaker[Session], job_id: uuid.UUID) -> list[tuple[str, Any]]:
    """The three data statements, with their parameters, as the port sends them."""
    sent: list[tuple[str, Any]] = []
    event.listen(
        sessions.kw["bind"], "before_cursor_execute", lambda _c, _k, statement, params, *_a: sent.append((statement, params))
    )
    _read_all(PostgresCandidateDiscovery(sessions, **TIMEOUTS), job_id)
    data = [(statement, params) for statement, params in sent if "execution_attempts" in statement]
    assert len(data) == 3
    return data


def test_the_api_grants_no_longer_refuse_the_candidate_statements(
    native: dict[str, sessionmaker[Session]], interleaved: Interleaved
) -> None:
    """P2B-DRT-40 after ``0017_admin_aggregate_grants``: the API may read ``state``, so PostgreSQL answers locators.

    What still refuses the API login is the port's identity check. The envelope bytes stay unreadable.
    """
    for statement, params in _sent_by_the_manager(native["gpm_manager_app"], interleaved.first.job_id)[:2]:
        assert "result_inbox" in statement and "original_envelope_raw" not in statement
        with native["gpm_api_app"]() as session:
            session.connection().exec_driver_sql(statement, params).all()
    with native["gpm_api_app"]() as session, pytest.raises(DBAPIError) as refused:
        session.connection().exec_driver_sql("SELECT original_envelope_raw FROM result_inbox")
    assert getattr(refused.value.orig, "sqlstate", None) == "42501"


def test_the_api_grants_alone_do_not_refuse_the_due_job_statement(
    owner: Engine, native: dict[str, sessionmaker[Session]]
) -> None:
    """P2B-DRT-40, due-Job read (B1 of DEC-P2B-BATCH-CLOSEOUT-02): the refusal is the identity check.

    The statement uses only ``jobs`` and ``execution_attempts`` columns that the R2 matrix
    also gives the API, so PostgreSQL does not answer ``42501``. The grants are not narrowed.
    """
    job = _job(owner, _now(owner) - timedelta(minutes=1))
    statement, params = _sent_by_the_manager(native["gpm_manager_app"], job.job_id)[2]

    assert "result_inbox" not in statement
    with native["gpm_api_app"]() as session:
        rows = session.connection().exec_driver_sql(statement, params).all()
    assert [row.job_id for row in rows] == [job.job_id]


def test_the_shared_pending_cursor_round_trips_through_the_candidate_reads(
    port: PostgresCandidateDiscovery, interleaved: Interleaved
) -> None:
    """The cursor handed out, and the same value rebuilt as the shared type, continue in strict key order."""
    first = port.list_pending_candidates(None, 3)
    assert type(first.next_after) is PendingCursor

    rest = port.list_pending_candidates(PendingCursor(*first.next_after), 50)
    of_job = port.iter_eligible_inbox(interleaved.first.job_id, None, 1)
    after_head = port.iter_eligible_inbox(interleaved.first.job_id, PendingCursor(*of_job.scanned_through), 50)

    assert _ids(first.candidates) + _ids(rest.candidates) == interleaved.expected
    assert _ids(of_job.candidates) + _ids(after_head.candidates) == interleaved.of_first
    keys = [(c.received_at, c.inbox_id) for c in first.candidates + rest.candidates]
    assert keys == sorted(set(keys))


@dataclass(frozen=True)
class Leftover:
    """PENDING rows left behind on terminal Jobs, in global key order."""

    expected: list[uuid.UUID]
    completed: Job


@pytest.fixture
def leftover(owner: Engine) -> Leftover:
    deadline = _now(owner) + timedelta(hours=1)
    completed = _job(owner, deadline, status="COMPLETED")
    failed = _job(owner, deadline, status="FAILED")
    running = _job(owner, deadline)
    base = deadline - timedelta(seconds=100)
    tied = sorted([str(uuid.uuid4()), str(uuid.uuid4())])
    a = _inbox(owner, completed, base)
    c = _inbox(owner, completed, base + timedelta(seconds=2), id=tied[1])
    b = _inbox(owner, failed, base + timedelta(seconds=2), id=tied[0])
    late = _inbox(owner, failed, deadline + timedelta(seconds=1))
    _inbox(owner, running, base)
    _inbox(owner, completed, base + timedelta(seconds=3), **_rejected(base + timedelta(seconds=3)))
    _inbox(owner, failed, base + timedelta(seconds=4), state="ACCEPTED", processed=base + timedelta(seconds=4))
    return Leftover([a, b, c, late], completed)


@pytest.mark.parametrize("bound", [1, 2, 3, 4, 5])
def test_terminal_job_rows_left_pending_are_found_in_order_whatever_their_receive_time(
    port: PostgresCandidateDiscovery, leftover: Leftover, bound: int
) -> None:
    """A3 of DEC-P2B-BATCH-CLOSEOUT-02: PENDING rows of terminal Jobs, on time or late."""
    assert _ids(tuple(_pages(port.list_terminal_pending_rows, bound))) == leftover.expected


def test_a_pending_row_on_a_cancelled_job_is_surfaced_and_a_running_one_is_not(
    owner: Engine, port: PostgresCandidateDiscovery
) -> None:
    """A CANCELLED Job with an attempt contradicts the consistent graph (C2); the write port judges it, not this read."""
    deadline = _now(owner) + timedelta(hours=1)
    _inbox(owner, _job(owner, deadline), deadline - timedelta(seconds=5))
    queued = _job(owner, deadline, status="QUEUED")
    with owner.begin() as connection:
        connection.execute(
            text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": queued.job_id},
        )
    left = _inbox(owner, queued, deadline - timedelta(seconds=5))

    assert _ids(port.list_terminal_pending_rows(None, 5).candidates) == [left]


def test_the_terminal_read_writes_nothing_waits_for_no_lock_and_the_port_refuses_the_api(
    owner: Engine, native: dict[str, sessionmaker[Session]], leftover: Leftover
) -> None:
    sessions = native["gpm_manager_app"]
    sent: list[tuple[str, Any]] = []
    event.listen(
        sessions.kw["bind"], "before_cursor_execute", lambda _c, _k, statement, params, *_a: sent.append((statement, params))
    )
    with owner.connect() as connection:
        before = row_counts(connection)
    with owner.connect() as writer, writer.begin():
        for table in ("jobs", "result_inbox"):
            writer.execute(text(f"SELECT 1 FROM {table} FOR UPDATE")).all()
        found = PostgresCandidateDiscovery(sessions, **TIMEOUTS).list_terminal_pending_rows(None, 50)

    assert _ids(found.candidates) == leftover.expected
    with owner.connect() as connection:
        assert row_counts(connection) == before
    with pytest.raises(DependencyUnavailable):
        PostgresCandidateDiscovery(native["gpm_api_app"], **TIMEOUTS).list_terminal_pending_rows(None, 5)
    ((statement, params),) = [(s, p) for s, p in sent if "result_inbox" in s]
    assert "original_envelope_raw" not in statement
    # Since 0017 the grants alone allow this statement to the API login; the port above is what refuses it.
    with native["gpm_api_app"]() as session:
        session.connection().exec_driver_sql(statement, params).all()


def test_every_native_read_attests_its_own_checkout(
    native: dict[str, sessionmaker[Session]], interleaved: Interleaved
) -> None:
    """#123 forwarding: one report per call, from the real pool check-in; a refused login reports too."""
    published: list[Any] = []
    port = PostgresCandidateDiscovery(native["gpm_manager_app"], **TIMEOUTS)

    port.iter_eligible_inbox(interleaved.first.job_id, None, 5, report=published.append)
    port.list_pending_candidates(None, 5, report=published.append)
    port.list_terminal_pending_rows(None, 5, report=published.append)
    port.list_due_running_jobs(None, 5, report=published.append)
    with pytest.raises(DependencyUnavailable):
        PostgresCandidateDiscovery(native["gpm_api_app"], **TIMEOUTS).list_pending_candidates(None, 5, report=published.append)

    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN] * 5
    assert all(CleanupEvidence.CHECKOUT_ENDED in report.evidence for report in published)
    assert native["gpm_manager_app"].kw["bind"].pool.checkedout() == 0
