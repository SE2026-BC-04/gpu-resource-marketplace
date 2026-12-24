"""B-CLEAN: the retention exception writer on real PostgreSQL under the native ``gpm_manager_app`` login (ADR-006).

Time is moved by the owner with triggers off (the marker clocks are immutable), never by sleeping. Only the disposable
cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from dispute_pg_support import API_LOGIN, MANAGER_LOGIN
from gpu_marketplace.disputes.resolution_ports import ResolutionState
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.jobs.reputation_policy import ReputationCategory
from gpu_marketplace.jobs.retention_policy import MarkerAction
from gpu_marketplace.repositories.retention_markers import (
    MarkerOutcome,
    MarkerResult,
    PostgresRetentionMarkers,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_dispute_purge_postgres import seed
from test_dispute_resolution_postgres import (  # noqa: F401 - the fixture attests verdicts from the database
    _attested_from_the_database,
    _losing_the_ack,
    insert_open_dispute,
    mismatch,
    resolver,
    seed_job,
)
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture

EXPIRED = timedelta(hours=553)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def writer(sessions) -> PostgresRetentionMarkers:  # noqa: ANN001
    return PostgresRetentionMarkers(sessions, lock_timeout_ms=10_000, statement_timeout_ms=15_000)


@pytest.fixture
def markers(owner: Engine, native) -> PostgresRetentionMarkers:  # noqa: F811
    return writer(native(MANAGER_LOGIN))


def as_owner(engine: Engine, statement: str, **values: object) -> None:
    with engine.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(text(statement), values)


def age_marker(engine: Engine, job_id: uuid.UUID, age: timedelta) -> None:
    as_owner(
        engine,
        "UPDATE retention_exceptions SET detected_at = t.at, warning_due_at = t.at + interval '1 hour',"
        " critical_due_at = t.at + interval '24 hours' FROM (SELECT clock_timestamp() - CAST(:age AS interval) AS at) t"
        " WHERE job_id = :j",
        age=age,
        j=job_id,
    )


def rows(engine: Engine, job_id: uuid.UUID) -> list[tuple]:
    with engine.connect() as c:
        return [
            tuple(row)
            for row in c.execute(
                text(
                    "SELECT status, reason_code, warning_raised_at IS NOT NULL, critical_raised_at IS NOT NULL"
                    " FROM retention_exceptions WHERE job_id = :j"
                ),
                {"j": job_id},
            )
        ]


def test_an_expired_open_dispute_gets_one_marker(owner: Engine, markers: PostgresRetentionMarkers) -> None:
    job_id, _ = seed(owner, status="OPEN", marker=False)
    assert markers.discover(limit=10) == (job_id,)

    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.RAISED)

    assert rows(owner, job_id) == [("OPEN", "UNRESOLVED_DISPUTE", False, False)]
    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.CURRENT)
    assert markers.discover(limit=10) == ()


@pytest.mark.parametrize("case", ["not-expired", "resolved", "no-dispute"])
def test_nothing_is_owed_without_an_expired_open_dispute(
    owner: Engine, markers: PostgresRetentionMarkers, case: str
) -> None:
    job_id, _ = seed(owner, status="RESOLVED" if case == "resolved" else "OPEN", marker=False)
    if case == "not-expired":
        as_owner(
            owner, "UPDATE jobs SET terminal_at = clock_timestamp() - interval '551 hours' WHERE id = :j", j=job_id
        )
    if case == "no-dispute":
        as_owner(owner, "DELETE FROM disputes WHERE job_id = :j", j=job_id)

    assert markers.discover(limit=10) == ()
    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.NOT_OWED)
    assert rows(owner, job_id) == []


def test_each_alert_is_recorded_once(owner: Engine, markers: PostgresRetentionMarkers) -> None:
    job_id, _ = seed(owner, status="OPEN", marker=False)
    markers.advance(job_id)

    age_marker(owner, job_id, timedelta(hours=1, seconds=1))
    assert markers.discover(limit=10) == (job_id,)
    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.ESCALATED, (MarkerAction.RAISE_WARNING,))
    warned = markers.read(job_id)
    assert warned is not None and warned.warning_raised_at is not None and warned.critical_raised_at is None
    assert markers.advance(job_id).result is MarkerResult.CURRENT

    as_owner(
        owner,
        "UPDATE retention_exceptions SET detected_at = detected_at - interval '23 hours',"
        " warning_due_at = warning_due_at - interval '23 hours', critical_due_at = critical_due_at - interval '23 hours'"
        " WHERE job_id = :j",
        j=job_id,
    )
    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.ESCALATED, (MarkerAction.RAISE_CRITICAL,))
    escalated = markers.read(job_id)
    assert escalated is not None and escalated.warning_raised_at == warned.warning_raised_at
    assert markers.advance(job_id).result is MarkerResult.CURRENT
    assert rows(owner, job_id) == [("OPEN", "UNRESOLVED_DISPUTE", True, True)]


def test_a_monitor_that_was_down_for_a_day_records_both_alerts_at_once(
    owner: Engine, markers: PostgresRetentionMarkers
) -> None:
    job_id, _ = seed(owner, status="OPEN", marker=True)
    age_marker(owner, job_id, timedelta(hours=25))

    assert markers.advance(job_id) == MarkerOutcome(
        MarkerResult.ESCALATED, (MarkerAction.RAISE_WARNING, MarkerAction.RAISE_CRITICAL)
    )
    assert markers.advance(job_id).result is MarkerResult.CURRENT


def test_simultaneous_writers_store_one_marker(owner: Engine, native) -> None:  # noqa: F811
    job_id, _ = seed(owner, status="OPEN", marker=False)
    barrier = threading.Barrier(2)

    def attempt() -> MarkerResult:
        adapter = writer(native(MANAGER_LOGIN))
        barrier.wait(15)
        return adapter.advance(job_id).result

    with ThreadPoolExecutor(2) as pool:
        results = [future.result(30) for future in [pool.submit(attempt), pool.submit(attempt)]]

    assert sorted(results) == [MarkerResult.CURRENT, MarkerResult.RAISED]
    assert len(rows(owner, job_id)) == 1


def test_the_writer_and_the_resolver_never_leave_an_open_marker_behind(owner: Engine, native) -> None:  # noqa: F811
    """Either order is lawful: the marker is stored and then closed by the resolution, or it is never owed."""
    seeded = seed_job(owner, terminal_age=EXPIRED)
    dispute_id = uuid.UUID(insert_open_dispute(owner, seeded))
    job_id = uuid.UUID(seeded.job_id)
    adapter = writer(native(MANAGER_LOGIN))
    resolution = resolver(native, mismatch(ReputationCategory.WORKER_FAULT))
    barrier = threading.Barrier(2)

    def together(call, argument):  # noqa: ANN001, ANN202
        barrier.wait(15)
        return call(argument)

    with ThreadPoolExecutor(2) as pool:
        marking = pool.submit(together, adapter.advance, job_id)
        resolving = pool.submit(together, resolution.resolve, dispute_id)
        marked, resolved = marking.result(30), resolving.result(30)

    assert resolved.state is ResolutionState.RESOLVED
    if marked.result is MarkerResult.RAISED:
        assert rows(owner, job_id) == [("CLOSED", "UNRESOLVED_DISPUTE", False, False)]
        assert adapter.advance(job_id).result is MarkerResult.CURRENT
    else:
        assert marked.result is MarkerResult.NOT_OWED
        assert rows(owner, job_id) == []


def test_an_open_marker_of_a_resolved_dispute_is_closed(owner: Engine, markers: PostgresRetentionMarkers) -> None:
    job_id, _ = seed(owner, status="RESOLVED", marker=True)
    assert markers.discover(limit=10) == (job_id,)

    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.CLOSED)

    assert rows(owner, job_id) == [("CLOSED", "UNRESOLVED_DISPUTE", False, False)]
    assert markers.discover(limit=10) == ()


def test_a_closed_marker_beside_an_open_dispute_is_reported_and_kept(
    owner: Engine, markers: PostgresRetentionMarkers
) -> None:
    job_id, _ = seed(owner, status="OPEN", marker=True)
    as_owner(
        owner,
        "UPDATE retention_exceptions SET status = 'CLOSED', closed_at = clock_timestamp() WHERE job_id = :j",
        j=job_id,
    )
    before = rows(owner, job_id)

    assert markers.discover(limit=10) == (job_id,)
    assert markers.advance(job_id) == MarkerOutcome(MarkerResult.ANOMALY)
    assert rows(owner, job_id) == before


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_commit_is_settled_by_the_readback(owner: Engine, native, durable: bool) -> None:  # noqa: F811
    job_id, _ = seed(owner, status="OPEN", marker=False)
    losing = writer(_losing_the_ack(native(MANAGER_LOGIN), durable=durable))

    with pytest.raises(CommitOutcomeUnknown):
        losing.advance(job_id)

    adapter = writer(native(MANAGER_LOGIN))
    assert (adapter.read(job_id) is not None) is durable
    assert adapter.advance(job_id).result is (MarkerResult.CURRENT if durable else MarkerResult.RAISED)
    assert len(rows(owner, job_id)) == 1


def test_discovery_is_a_bounded_keyset(owner: Engine, markers: PostgresRetentionMarkers) -> None:
    jobs = sorted(seed(owner, status="OPEN", marker=False)[0] for _ in range(3))

    first = markers.discover(limit=2)
    assert first == tuple(jobs[:2])
    assert markers.discover(limit=2, after=first[-1]) == (jobs[2],)
    assert markers.discover(limit=2, after=jobs[2]) == ()
    for limit in (0, 1001, True):
        with pytest.raises(ValueError):
            markers.discover(limit=limit)


def test_an_absent_job_and_another_login(owner: Engine, markers: PostgresRetentionMarkers, native) -> None:  # noqa: F811
    job_id, _ = seed(owner, status="OPEN", marker=False)
    assert markers.advance(uuid.uuid4()) == MarkerOutcome(MarkerResult.NOT_FOUND)
    with pytest.raises(DependencyUnavailable):
        writer(native(API_LOGIN)).advance(job_id)
    assert rows(owner, job_id) == []
