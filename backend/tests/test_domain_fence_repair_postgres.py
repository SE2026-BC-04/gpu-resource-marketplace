"""Incident fence on the D-19 repair claim and its discovery (``TV3_INCIDENT_FENCE_DELTA.md`` 3.2: FEN-DB-13).

Real PostgreSQL, the native Manager login, the reserved provisioning login for the setter, deterministic barriers.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import test_outbox_repair_postgres as repair
from db_safety import TestDatabase
from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.repositories.outbox_repair import (
    RepairClaimed,
    RepairFinished,
    RepairNoop,
    RepairNoopReason,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_domain_fence_allocation_postgres import hold, paused_after
from test_ga6_provisioning_writer_postgres import (
    WORKER_HELD,
    WORKER_SHARED,
    WORKER_SHARED_WANTED,
    WORKER_WANTED,
    advisory_locks,
    backend_pid,
    wait_for_locks,
    watched,
)
from test_key_provisioning_role_postgres import provisioning_login, run
from test_outbox_delivery_postgres import Seeded, native, owner_engine, sessions  # noqa: F401 - fixtures
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - autouse fixture
from test_worker_key_unique_postgres import started
from test_worker_security_hold_postgres import SET_HOLD, WORKER_LOCK
from test_worker_security_hold_writer_postgres import setter

LOWEST = UUID(int=0)
HIGHEST = UUID(int=2**128 - 1)
_LOCATOR = "SELECT j.listing_id"
_REVOKE_FENCE = "REVOKE SELECT (security_hold) ON public.workers FROM gpm_manager_rw"


def held_noop() -> RepairNoop:
    return RepairNoop(RepairNoopReason.SECURITY_HOLD)


def worker_of(owner: Engine, seeded: Seeded) -> str:
    with owner.connect() as c:
        return c.execute(text("SELECT worker_id::text FROM jobs WHERE id = :j"), {"j": seeded.job_id}).scalar_one()


def claim(sessions: sessionmaker[Session], seeded: Seeded, *, at: Any = "late", **provider: Any) -> Any:
    at = repair.LATE_PROBE if at == "late" else at
    return repair._provider(sessions, at, **provider).claim_repair_resend(seeded.job_id, report=repair._Reports())


def state(owner: Engine, seeded: Seeded) -> tuple[Any, ...]:
    return repair._row(owner, seeded.event_id), repair._business_graph(owner, seeded)


# --- the claim --------------------------------------------------------------------


def test_a_held_worker_gets_no_repair_claim_and_nothing_is_written(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    hold(owner_engine, worker_of(owner_engine, seeded))
    before = state(owner_engine, seeded)
    reports = repair._Reports()

    result = repair._provider(sessions, repair.LATE_PROBE).claim_repair_resend(seeded.job_id, report=reports)

    assert result == held_noop()
    assert state(owner_engine, seeded) == before
    assert [row.disposition for row in reports.rows] == [CleanupDisposition.CLEAN]
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_an_unrelated_worker_still_claims(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    held, free = repair._acked(owner_engine), repair._acked(owner_engine)
    hold(owner_engine, worker_of(owner_engine, held))

    assert claim(sessions, held) == held_noop()
    assert type(claim(sessions, free)) is RepairClaimed


@pytest.mark.parametrize(
    ("job_status", "outbox", "at", "reason"),
    [
        ("COMPLETED", "ACKED", "late", RepairNoopReason.JOB_NOT_RUNNING),
        ("RUNNING", "PENDING", "late", RepairNoopReason.OUTBOX_NOT_ACKED),
        ("RUNNING", "ACKED", "early", RepairNoopReason.NOT_YET_DUE),
    ],
    ids=["terminal", "not-acked", "not-due"],
)
def test_a_refusal_that_writes_nothing_anyway_keeps_its_reason_while_held(
    owner_engine: Engine, sessions: sessionmaker[Session], job_status: str, outbox: str, at: str,
    reason: RepairNoopReason,
) -> None:
    if outbox == "ACKED":
        seeded = repair._acked(owner_engine, job_status=job_status)
    else:
        seeded = repair._seed_for_repair(owner_engine, job_status=job_status, state=outbox)
    hold(owner_engine, worker_of(owner_engine, seeded))
    instant = repair.STARTED_AT if at == "early" else at

    assert claim(sessions, seeded, at=instant) == RepairNoop(reason)


def test_a_live_lease_keeps_its_reason_while_held(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = repair._acked(owner_engine)
    assert type(claim(sessions, seeded)) is RepairClaimed
    hold(owner_engine, worker_of(owner_engine, seeded))

    assert claim(sessions, seeded, owner="repair-b") == RepairNoop(RepairNoopReason.LEASE_ACTIVE)


def test_finishing_a_claim_taken_before_the_hold_is_not_fenced_and_does_not_wait(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    provider = repair._provider(sessions, repair.LATE_PROBE, lock_timeout_ms=500)
    claimed = provider.claim_repair_resend(seeded.job_id, report=repair._Reports())
    assert type(claimed) is RepairClaimed
    worker_id = worker_of(owner_engine, seeded)
    hold(owner_engine, worker_id)

    with owner_engine.connect() as setting, setting.begin():  # a setter or key writer holds the Worker lock
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        finished = provider.finish_repair_resend(
            claimed.event_id, claimed.repair_version, claimed.owner, None, report=repair._Reports()
        )

    assert type(finished) is RepairFinished


# --- statement order, locator and fail closed --------------------------------------


def test_the_worker_lock_comes_first_and_the_fence_is_read_later_before_the_claim(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(sessions.kw["bind"], "before_cursor_execute", record)
    try:
        assert type(claim(sessions, seeded)) is RepairClaimed
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", record)

    def first(predicate: Callable[[str], bool]) -> int:
        found = [index for index, statement in enumerate(statements) if predicate(statement)]
        assert found, statements
        return found[0]

    lock = first(lambda s: "pg_advisory_xact_lock_shared" in s)
    row_lock = first(lambda s: "FOR UPDATE" in s)
    fence = first(lambda s: "security_hold" in s)
    write = first(lambda s: s.lstrip().startswith("UPDATE"))
    assert "security_hold" not in statements[lock]
    assert lock < row_lock < fence < write


def test_a_locator_that_no_longer_names_the_jobs_worker_claims_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded, other = repair._acked(owner_engine), repair._acked(owner_engine)
    other_worker = worker_of(owner_engine, other)

    with paused_after(sessions.kw["bind"], _LOCATOR) as (holding, release, _pids):
        thread, result = started(lambda: claim(sessions, seeded))
        assert holding.wait(15)
        # The guard keeps jobs.worker_id immutable; only a replica-role superuser can fake a stale locator.
        with owner_engine.begin() as c:
            c.exec_driver_sql("SET LOCAL session_replication_role = replica")
            c.execute(
                text("UPDATE jobs SET worker_id = :w WHERE id = :j"), {"w": other_worker, "j": seeded.job_id}
            )
        before = repair._row(owner_engine, seeded.event_id)
        release.set()
        thread.join(20)

    assert result[0] == RepairNoop(RepairNoopReason.STALE)
    assert repair._row(owner_engine, seeded.event_id) == before


def test_an_unreadable_fence_fails_closed(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = repair._acked(owner_engine)
    run(owner_engine, _REVOKE_FENCE)
    before = state(owner_engine, seeded)
    reports = repair._Reports()

    with pytest.raises(DependencyUnavailable) as caught:
        repair._provider(sessions, repair.LATE_PROBE).claim_repair_resend(seeded.job_id, report=reports)

    assert caught.value.sqlstate == "42501"
    assert state(owner_engine, seeded) == before
    assert len(reports.rows) == 1


# --- both commit orders -------------------------------------------------------------


def test_a_claim_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase
) -> None:
    seeded = repair._acked(owner_engine)
    worker_id, unused_key = worker_of(owner_engine, seeded), uuid.uuid4()
    before = state(owner_engine, seeded)

    with provisioning_login(owner_engine, test_database) as login, login.connect() as setting:
        transaction = setting.begin()
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        setter_pid = backend_pid(setting)
        assert advisory_locks(owner_engine, setter_pid, worker_id=worker_id, key_id=unused_key) == {WORKER_HELD}
        with watched(sessions.kw["bind"]) as calling:
            thread, result = started(lambda: claim(sessions, seeded, lock_timeout_ms=20_000))
            wait_for_locks(
                owner_engine, calling.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_SHARED_WANTED}, blockers={setter_pid},
            )
        assert not result
        transaction.commit()
        thread.join(20)

    assert result[0] == held_noop()
    assert state(owner_engine, seeded) == before


def test_a_claim_that_cannot_get_the_worker_lock_in_time_is_busy_and_writes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    worker_id = worker_of(owner_engine, seeded)
    before = state(owner_engine, seeded)

    with owner_engine.connect() as setting, setting.begin():
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        result = claim(sessions, seeded, lock_timeout_ms=200)

    assert result == RepairNoop(RepairNoopReason.LOCK_BUSY)
    assert state(owner_engine, seeded) == before


def test_a_setter_queued_behind_the_claim_commits_after_it(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase
) -> None:
    seeded = repair._acked(owner_engine)
    worker_id, unused_key = worker_of(owner_engine, seeded), uuid.uuid4()
    engine = sessions.kw["bind"]

    with provisioning_login(owner_engine, test_database) as login:
        with paused_after(engine, "security_hold") as (holding, release, pids), watched(login) as queued:
            calling, outcome = started(lambda: claim(sessions, seeded))
            assert holding.wait(15)
            assert advisory_locks(owner_engine, pids[0], worker_id=worker_id, key_id=unused_key) == {WORKER_SHARED}
            setting, held = started(lambda: setter(login.connect).set_hold(UUID(worker_id), expected_version=0))
            wait_for_locks(
                owner_engine, queued.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_WANTED}, blockers={pids[0]},
            )
            assert not held and not outcome
            release.set()
            calling.join(20)
            setting.join(20)

    assert type(outcome[0]) is RepairClaimed, outcome[0]
    assert not isinstance(held[0], BaseException), held[0]


def test_a_new_engine_sees_the_hold(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = repair._acked(owner_engine)
    hold(owner_engine, worker_of(owner_engine, seeded))
    fresh = create_engine(sessions.kw["bind"].url)
    try:
        assert claim(sessionmaker(fresh), seeded) == held_noop()
    finally:
        fresh.dispose()


# --- discovery (a hint only) ----------------------------------------------------------


def discover(sessions: sessionmaker[Session], cursor: UUID | None, max_jobs: int) -> RepairDiscoveryBatch:
    return repair._provider(sessions, repair.LATE_PROBE).discover_due_repairs(
        cursor=cursor, max_jobs=max_jobs, report=repair._Reports()
    )


def test_discovery_passes_over_held_workers_and_keeps_order_cursor_and_wrap(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = sorted((repair._acked(owner_engine) for _ in range(5)), key=lambda item: UUID(item.job_id))
    ids = [UUID(item.job_id) for item in seeded]
    for item in (seeded[0], seeded[2], seeded[4]):
        hold(owner_engine, worker_of(owner_engine, item))
    free = [ids[1], ids[3]]

    for cursor in (None, LOWEST, *ids, HIGHEST):
        wanted = free if cursor is None else [i for i in free if i > cursor] + [i for i in free if i <= cursor]
        for max_jobs in (1, 2, 9):
            batch = discover(sessions, cursor, max_jobs)
            assert batch == RepairDiscoveryBatch(tuple(wanted[:max_jobs]), starting_cursor=cursor)
            assert batch.validate_for_request(cursor=cursor, max_jobs=max_jobs) is batch


def test_discovery_does_not_see_or_wait_for_an_uncommitted_hold(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = repair._acked(owner_engine)
    worker_id = worker_of(owner_engine, seeded)

    with owner_engine.connect() as setting, setting.begin():
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        batch = discover(sessions, None, 5)

    assert batch.job_ids == (UUID(seeded.job_id),)
