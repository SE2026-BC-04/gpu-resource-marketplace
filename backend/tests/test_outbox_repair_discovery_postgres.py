"""Native PostgreSQL proofs for D-19 repair discovery (D02, ``D-IF-05``).

``DEC-P2-D19-CLOSEOUT-01`` (PR #111 comment 7408659144). The cursor and batch contract is
TV4's ``manager/repair_discovery_ports.py``; these tests cover TV2's query and unit of work
as the native Manager login. Bounds, budgets and timeouts are explicit test values.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import test_outbox_repair_postgres as repair
from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.repositories.outbox_repair import (
    RepairCleanupReportDeliveryError,
    RepairClaimed,
    RepairNoop,
    RepairNoopReason,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from phase2_pg_support import ENVELOPE, insert_attempt, insert_outbox, insert_signed, seed_phase1
from test_outbox_delivery_postgres import native, owner_engine, sessions  # noqa: F401 - fixtures
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - autouse fixture
from test_finalization_repository_contract_postgres import World, finalize, world  # noqa: F401
from test_finalization_repository_support import manager_engine  # noqa: F401 - pytest fixture

MICROSECOND = timedelta(microseconds=1)
LOWEST = uuid.UUID(int=0)
HIGHEST = uuid.UUID(int=2**128 - 1)


def _due(owner_engine: Engine, count: int) -> list[Any]:
    """``count`` due ACKED events, ordered as PostgreSQL orders their Job ids."""
    seeded = [repair._acked(owner_engine) for _ in range(count)]
    return sorted(seeded, key=lambda item: uuid.UUID(item.job_id))


def _ids(seeded: list[Any]) -> tuple[uuid.UUID, ...]:
    return tuple(uuid.UUID(item.job_id) for item in seeded)


def _discover(
    sessions: sessionmaker[Session], *, at: Any = "late", cursor: uuid.UUID | None = None, max_jobs: int = 10,
    report: Any = None, **provider: Any,
) -> RepairDiscoveryBatch:
    at = repair.LATE_PROBE if at == "late" else at
    return repair._provider(sessions, at, **provider).discover_due_repairs(
        cursor=cursor, max_jobs=max_jobs, report=repair._Reports() if report is None else report
    )


def _set_outbox(owner_engine: Engine, event_id: str, assignments: str, **values: Any) -> None:
    """Owner-only setup of a repair fence the guard would not let the owner write directly."""
    with owner_engine.begin() as connection:
        connection.execute(text("ALTER TABLE execution_outbox DISABLE TRIGGER trg_execution_outbox_repair_guard"))
        connection.execute(
            text(f"UPDATE execution_outbox SET {assignments} WHERE event_id = :event"),
            {"event": event_id, **values},
        )
        connection.execute(text("ALTER TABLE execution_outbox ENABLE TRIGGER trg_execution_outbox_repair_guard"))


def _receipt(owner_engine: Engine, seeded: Any, state: str, received: Any) -> None:
    with owner_engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
            "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at, state, processed_at) "
            "VALUES (:id, :result, :job, :attempt, :job, :attempt, :raw, :digest, :received, :state, :processed)"
        ), {
            "id": uuid.uuid4(), "result": uuid.uuid4(), "job": seeded.job_id, "attempt": seeded.attempt_id,
            "raw": ENVELOPE, "digest": hashlib.sha256(ENVELOPE).digest(), "received": received,
            "state": state, "processed": None if state == "PENDING" else received,
        })


def _all_rows(owner_engine: Engine) -> list[Any]:
    with owner_engine.connect() as connection:
        return connection.execute(text("SELECT o::text FROM execution_outbox o ORDER BY event_id")).scalars().all()


# -- cursor, wrap and bound ----------------------------------------------------------------


def test_discovery_returns_ordered_keyset_hints_that_wrap_once_at_the_cursor(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    ordered = _ids(_due(owner_engine, 4))
    absent = uuid.UUID(int=ordered[1].int + 1)
    before = _all_rows(owner_engine)

    for cursor in (None, LOWEST, ordered[0], ordered[2], absent, ordered[3], HIGHEST):
        wanted = ordered if cursor is None else tuple(
            [i for i in ordered if i > cursor] + [i for i in ordered if i <= cursor]
        )
        for max_jobs in (1, 3, 4, 9):
            reports = repair._Reports()
            batch = _discover(sessions, cursor=cursor, max_jobs=max_jobs, report=reports)
            assert batch == RepairDiscoveryBatch(wanted[:max_jobs], starting_cursor=cursor)
            assert batch.validate_for_request(cursor=cursor, max_jobs=max_jobs) is batch
            assert [row.disposition for row in reports.rows] == [CleanupDisposition.CLEAN]

    assert _all_rows(owner_engine) == before
    assert sessions.kw["bind"].pool.checkedout() == 0


@pytest.mark.parametrize("cursor", [None, uuid.UUID(int=7)], ids=["restart", "retained-cursor"])
def test_empty_discovery_keeps_the_cursor_and_creates_no_work(
    owner_engine: Engine, sessions: sessionmaker[Session], cursor: uuid.UUID | None
) -> None:
    repair._acked(owner_engine, job_status="COMPLETED")
    before = _all_rows(owner_engine)
    reports = repair._Reports()
    batch = _discover(sessions, cursor=cursor, report=reports)
    assert batch == RepairDiscoveryBatch((), starting_cursor=cursor)
    assert batch.cursor_after(0) == cursor
    assert len(reports.rows) == 1 and reports.rows[0].disposition is CleanupDisposition.CLEAN
    assert _all_rows(owner_engine) == before


@pytest.mark.parametrize(
    "cursor,max_jobs",
    [("not-a-uuid", 1), (7, 1), (None, 0), (None, -1), (None, True), (None, 1.0), (None, None)],
)
def test_bad_arguments_are_refused_before_a_session_is_opened(cursor: Any, max_jobs: Any) -> None:
    def sessions() -> Session:
        raise AssertionError("no Session may be opened")

    reports = repair._Reports()
    with pytest.raises(ValueError):
        repair._provider(sessions, None).discover_due_repairs(cursor=cursor, max_jobs=max_jobs, report=reports)
    assert reports.rows == []


def test_discovery_requires_the_operation_cleanup_report_sink() -> None:
    def sessions() -> Session:
        raise AssertionError("no Session may be opened")

    with pytest.raises(TypeError, match="cleanup report sink"):
        repair._provider(sessions, None).discover_due_repairs(cursor=None, max_jobs=1, report=None)  # type: ignore[arg-type]


def test_cursor_over_the_inspected_prefix_reaches_every_due_job(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    ordered = _ids(_due(owner_engine, 5))
    cursor, visited = None, []
    # The consumer only ever finishes one hint of a two-hint page.
    for _ in range(len(ordered) * 2):
        batch = _discover(sessions, cursor=cursor, max_jobs=2)
        visited.append(batch.job_ids[0])
        cursor = batch.cursor_after(1)
    assert visited == list(ordered) * 2


def test_claimed_hints_leave_the_candidate_set_and_a_stable_head_cannot_starve_the_rest(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    ordered = _ids(_due(owner_engine, 5))
    provider = repair._provider(sessions, repair.LATE_PROBE)
    cursor, claimed = None, []
    for _ in range(3):
        batch = provider.discover_due_repairs(cursor=cursor, max_jobs=2, report=repair._Reports())
        for job_id in batch.job_ids:
            result = provider.claim_repair_resend(job_id, report=repair._Reports())
            assert isinstance(result, RepairClaimed)
            claimed.append(job_id)
        cursor = batch.cursor_after(len(batch.job_ids))
    assert claimed == list(ordered)
    assert _discover(sessions, cursor=cursor).job_ids == ()


# -- eligibility, consistent with the claim -------------------------------------------------


def _assert_hint_matches_claim(sessions: sessionmaker[Session], seeded: Any, at: Any, due: bool) -> None:
    hints = _discover(sessions, at=at).job_ids
    assert hints == ((uuid.UUID(seeded.job_id),) if due else ())
    claim = repair._provider(sessions, at).claim_repair_resend(seeded.job_id, report=repair._Reports())
    assert isinstance(claim, RepairClaimed) is due, claim


@pytest.mark.parametrize(
    "instant,due",
    [
        (lambda: repair.PROBE_AT - MICROSECOND, False),
        (lambda: repair.PROBE_AT, True),
        (lambda: repair.HARD_DEADLINE_AT - MICROSECOND, True),
        (lambda: repair.HARD_DEADLINE_AT, False),
    ],
    ids=["before-probe", "at-probe", "last-instant", "at-hard-deadline"],
)
def test_discovery_uses_the_claim_probe_and_hard_deadline_bounds(
    owner_engine: Engine, sessions: sessionmaker[Session], instant: Callable[[], Any], due: bool
) -> None:
    _assert_hint_matches_claim(sessions, repair._acked(owner_engine), instant(), due)


@pytest.mark.parametrize("job_status", ["QUEUED", "COMPLETED", "FAILED"])
def test_only_a_running_job_is_hinted(
    owner_engine: Engine, sessions: sessionmaker[Session], job_status: str
) -> None:
    seeded = repair._acked(owner_engine, job_status=job_status)
    _assert_hint_matches_claim(sessions, seeded, repair.LATE_PROBE, False)


def test_only_an_acknowledged_event_is_hinted(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = repair._seed_for_repair(owner_engine)
    _assert_hint_matches_claim(sessions, seeded, repair.LATE_PROBE, False)


@pytest.mark.parametrize(
    "assignments,offset,due",
    [
        ("repair_owner = 'other', repair_lease_until = :instant, repair_version = 1, repair_count = 1",
         MICROSECOND, False),
        ("repair_owner = 'other', repair_lease_until = :instant, repair_version = 1, repair_count = 1",
         timedelta(0), True),
        ("repair_next_at = :instant", MICROSECOND, False),
        ("repair_next_at = :instant", timedelta(0), True),
    ],
    ids=["live-lease", "lease-ending-now", "backoff", "backoff-due-now"],
)
def test_discovery_applies_the_claim_lease_and_backoff_fences(
    owner_engine: Engine, sessions: sessionmaker[Session], assignments: str, offset: timedelta, due: bool
) -> None:
    seeded = repair._acked(owner_engine)
    _set_outbox(owner_engine, seeded.event_id, assignments, instant=repair.LATE_PROBE + offset)
    hints = _discover(sessions).job_ids
    assert hints == ((uuid.UUID(seeded.job_id),) if due else ())
    if not due:
        claim = repair._provider(sessions, repair.LATE_PROBE).claim_repair_resend(
            seeded.job_id, report=repair._Reports()
        )
        assert isinstance(claim, RepairNoop)


@pytest.mark.parametrize("count,budget,due", [(2, 3, True), (3, 3, False), (4, 3, False), (1, 1, False)])
def test_discovery_applies_the_same_configured_repair_budget_as_the_claim(
    owner_engine: Engine, sessions: sessionmaker[Session], count: int, budget: int, due: bool
) -> None:
    seeded = repair._acked(owner_engine)
    _set_outbox(owner_engine, seeded.event_id, "repair_count = :count, repair_version = :count", count=count)
    assert _discover(sessions, budget=budget).job_ids == ((uuid.UUID(seeded.job_id),) if due else ())
    claim = repair._provider(sessions, repair.LATE_PROBE, budget=budget).claim_repair_resend(
        seeded.job_id, report=repair._Reports()
    )
    assert isinstance(claim, RepairClaimed) is due


@pytest.mark.parametrize(
    "state,received,due",
    [
        ("PENDING", lambda: repair.FINISH_DUE_AT, False),
        ("PENDING", lambda: repair.HARD_DEADLINE_AT - MICROSECOND, False),
        ("PENDING", lambda: repair.HARD_DEADLINE_AT, True),
        ("ACCEPTED", lambda: repair.HARD_DEADLINE_AT, False),
        ("REJECTED", lambda: repair.FINISH_DUE_AT, True),
    ],
    ids=["on-time-pending", "last-instant-pending", "late-pending", "accepted", "rejected"],
)
def test_discovery_applies_the_claim_receipt_gate(
    owner_engine: Engine, sessions: sessionmaker[Session], state: str, received: Callable[[], Any], due: bool
) -> None:
    seeded = repair._acked(owner_engine)
    if state == "REJECTED":
        with owner_engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
                "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at, state, processed_at, "
                "rejection_code) VALUES (:id, :result, :job, :attempt, :job, :attempt, :raw, :digest, :received, "
                "'REJECTED', :received, 'NOT_SELECTED')"
            ), {"id": uuid.uuid4(), "result": uuid.uuid4(), "job": seeded.job_id, "attempt": seeded.attempt_id,
                "raw": ENVELOPE, "digest": hashlib.sha256(ENVELOPE).digest(), "received": received()})
    else:
        _receipt(owner_engine, seeded, state, received())
    _assert_hint_matches_claim(sessions, seeded, repair.LATE_PROBE, due)


def test_a_retained_signed_result_removes_the_hint_as_it_blocks_the_claim(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    with owner_engine.begin() as connection:
        seed = seed_phase1(connection, status="RUNNING")
        attempt_id = insert_attempt(
            connection, seed.job_id, started=repair.STARTED_AT, finish=repair.FINISH_DUE_AT,
            hard=repair.HARD_DEADLINE_AT,
        )
        event_id = insert_outbox(
            connection, seed, attempt_id, state="ACKED", acked_at=repair.STARTED_AT + timedelta(seconds=1)
        )
        insert_signed(connection, seed, attempt_id)
    seeded = repair.Seeded(seed.job_id, seed.listing_id, attempt_id, event_id)
    _assert_hint_matches_claim(sessions, seeded, repair.LATE_PROBE, False)


def test_a_paused_listing_does_not_hide_a_running_job(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
                           {"id": seeded.listing_id})
    graph = repair._business_graph(owner_engine, seeded)
    assert _discover(sessions).job_ids == (uuid.UUID(seeded.job_id),)
    assert repair._business_graph(owner_engine, seeded) == graph


@pytest.mark.parametrize("finish_offset,due", [(-11, True), (-5, False)], ids=["probe-passed", "probe-ahead"])
def test_discovery_without_a_test_clock_uses_the_database_clock(
    owner_engine: Engine, sessions: sessionmaker[Session], finish_offset: int, due: bool
) -> None:
    with owner_engine.connect() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    finish = now + timedelta(seconds=finish_offset)
    seeded = repair._acked(owner_engine, attempt={
        "started": finish - timedelta(seconds=60), "finish": finish, "hard": finish + timedelta(seconds=120),
    })
    assert _discover(sessions, at=None).job_ids == ((uuid.UUID(seeded.job_id),) if due else ())


# -- one read-only unit of work without row locks -------------------------------------------


def test_wrap_runs_in_one_read_only_transaction_without_offset_or_row_locks(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    ordered = _ids(_due(owner_engine, 3))
    statements: list[str] = []
    transactions: list[tuple[Any, ...]] = []

    def trace(connection: Any, cursor: Any, statement: str, *_rest: Any) -> None:
        if "FROM jobs" in statement:
            statements.append(statement.upper())
            probe = connection.connection.dbapi_connection.cursor()
            probe.execute("SELECT current_setting('transaction_read_only'), pg_current_xact_id_if_assigned()::text, "
                          "now()::text")
            transactions.append(probe.fetchone())
            probe.close()

    event.listen(sessions.kw["bind"], "before_cursor_execute", trace)
    reports = repair._Reports()
    try:
        batch = _discover(sessions, cursor=ordered[1], max_jobs=3, report=reports)
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", trace)
    assert batch.job_ids == (ordered[2], ordered[0], ordered[1])
    assert len(statements) == 2 and len(set(transactions)) == 1 and transactions[0][0] == "on"
    assert len(reports.rows) == 1
    assert not any(word in sql for sql in statements for word in ("OFFSET", "FOR UPDATE", "FOR SHARE", "SKIP LOCKED"))


def test_rows_locked_by_a_writer_are_still_hinted_without_waiting(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    with owner_engine.connect() as holder, holder.begin():
        for table, column, value in (
            ("gpu_listings", "id", seeded.listing_id), ("jobs", "id", seeded.job_id),
            ("execution_outbox", "event_id", seeded.event_id),
        ):
            holder.execute(text(f"SELECT 1 FROM {table} WHERE {column} = :id FOR UPDATE"), {"id": value}).one()
        assert _discover(sessions, lock_timeout_ms=200).job_ids == (uuid.UUID(seeded.job_id),)


# -- stale hints against receipt, claim and finalize ----------------------------------------


@pytest.mark.parametrize("committed_before_discovery", [False, True], ids=["after-hint", "uncommitted-at-hint"])
def test_a_receipt_racing_the_hint_is_refused_by_the_claim(
    owner_engine: Engine, sessions: sessionmaker[Session], committed_before_discovery: bool
) -> None:
    seeded = repair._acked(owner_engine)
    job_id = uuid.UUID(seeded.job_id)
    insert = text(
        "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
        "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at) "
        "VALUES (:id, :result, :job, :attempt, :job, :attempt, :raw, :digest, :received)"
    )
    values = {"id": uuid.uuid4(), "result": uuid.uuid4(), "job": seeded.job_id, "attempt": seeded.attempt_id,
              "raw": ENVELOPE, "digest": hashlib.sha256(ENVELOPE).digest(), "received": repair.FINISH_DUE_AT}
    with owner_engine.connect() as writer:
        transaction = writer.begin()
        if committed_before_discovery:
            writer.execute(insert, values)
        assert _discover(sessions).job_ids == (job_id,)
        if not committed_before_discovery:
            writer.execute(insert, values)
        transaction.commit()
    claim = repair._provider(sessions, repair.LATE_PROBE).claim_repair_resend(job_id, report=repair._Reports())
    assert claim == RepairNoop(RepairNoopReason.RECEIPT_PRESENT)
    assert _discover(sessions).job_ids == ()


def test_two_managers_holding_one_hint_get_one_claim(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = repair._acked(owner_engine)
    first, second = native(), native()
    hint = _discover(second).job_ids[0]
    barrier = repair._PauseRepair(first)
    with repair.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            repair._provider(first, repair.LATE_PROBE).claim_repair_resend, hint, report=repair._Reports()
        )
        try:
            assert barrier.reached.wait(repair.BARRIER_SECONDS)
            # The claim is not committed: the hint is still visible and the loser only meets the lock.
            assert _discover(second, lock_timeout_ms=200).job_ids == (hint,)
            loser = repair._provider(second, repair.LATE_PROBE, owner="repair-b", lock_timeout_ms=250)
            assert loser.claim_repair_resend(hint, report=repair._Reports()) == RepairNoop(RepairNoopReason.LOCK_BUSY)
        finally:
            barrier.release.set()
        assert isinstance(future.result(repair.BARRIER_SECONDS), RepairClaimed)
    assert _discover(second).job_ids == ()
    late = repair._provider(second, repair.LATE_PROBE, owner="repair-b")
    assert late.claim_repair_resend(hint, report=repair._Reports()) == RepairNoop(RepairNoopReason.LEASE_ACTIVE)
    assert repair._row(owner_engine, seeded.event_id)["repair_count"] == 1


def test_a_hint_taken_before_finalization_cannot_claim(world: World) -> None:
    running, candidate = world.seed(deadline_in=timedelta(minutes=10))
    repair._insert_world_acked_outbox(world, running)
    world.run("DELETE FROM result_inbox WHERE id = :id", id=candidate.inbox_id)
    with world.owner.connect() as connection:
        finish_due = connection.execute(text(
            "SELECT finish_due_at FROM execution_attempts WHERE attempt_id = :attempt"
        ), {"attempt": running.attempt_id}).scalar_one()
    at = finish_due + timedelta(seconds=11)
    manager = sessionmaker(world.manager)
    hint = _discover(manager, at=at).job_ids
    assert hint == (uuid.UUID(running.job_id),)
    finalize(world, running, world.add(running).receipt())
    claim = repair._provider(manager, at).claim_repair_resend(hint[0], report=repair._Reports())
    assert claim == RepairNoop(RepairNoopReason.JOB_NOT_RUNNING)
    assert _discover(manager, at=at).job_ids == ()


# -- identity, failures and cleanup reports --------------------------------------------------


def test_a_session_that_is_not_the_native_manager_login_gets_no_batch(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    repair._acked(owner_engine)
    reports = repair._Reports()
    with pytest.raises(DependencyUnavailable):
        _discover(native("gpm_api_app"), report=reports)
    assert len(reports.rows) == 1


def test_a_failed_read_returns_no_partial_batch_and_reports_once(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    repair._acked(owner_engine)
    reports = repair._Reports()
    with owner_engine.connect() as holder, holder.begin():
        holder.execute(text("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(DependencyUnavailable) as failed:
            _discover(sessions, lock_timeout_ms=50, report=reports)
    assert failed.value.sqlstate == "55P03"
    assert len(reports.rows) == 1
    assert sessions.kw["bind"].pool.checkedout() == 0


@pytest.mark.parametrize("fails_read", [False, True], ids=["read-succeeded", "read-failed"])
def test_a_report_failure_withholds_the_batch(
    owner_engine: Engine, sessions: sessionmaker[Session], fails_read: bool
) -> None:
    repair._acked(owner_engine)
    sink = repair._Reports(fail=True)
    with owner_engine.connect() as holder, holder.begin():
        if fails_read:
            holder.execute(text("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(RepairCleanupReportDeliveryError) as failed:
            _discover(sessions, lock_timeout_ms=50, report=sink)
    assert len(sink.rows) == 1
    assert failed.value.event_id is None and failed.value.attempt_id is None
    assert failed.value.sqlstate == ("55P03" if fails_read else None)
