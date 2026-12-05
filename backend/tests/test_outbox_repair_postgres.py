"""Native PostgreSQL proofs for D-19 / B-IF-06R (P2B-DRT-30..36).

The test clock, lock barriers, independent Manager sessions and report sinks
are explicit. No HTTP client or production runtime is started by this provider.
"""

from __future__ import annotations

import json
import hashlib
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.repositories.outbox_delivery import Acknowledged, FixedTestClock
from gpu_marketplace.repositories.deadline_fallback import PostgresDeadlineSettlement, SystemFaultFinalized
from gpu_marketplace.repositories.outbox_repair import (
    PostgresOutboxRepair,
    RepairCleanupReportDeliveryError,
    RepairClaimCommitUnknown,
    RepairClaimed,
    RepairFinishCommitUnknown,
    RepairFinished,
    RepairNoop,
    RepairNoopReason,
    StaleRepairNoop,
)
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
)
from phase2_pg_support import (
    ENVELOPE,
    FINISH_DUE_AT as _FIXED_FINISH_DUE_AT,
    HARD_DEADLINE_AT as _FIXED_HARD_DEADLINE_AT,
    STARTED_AT as _FIXED_STARTED_AT,
    dispatch_payload,
    wire_time,
)
from test_outbox_delivery_postgres import Seeded, _delivery, _seed, _wire_bytes, native, owner_engine, sessions
from test_finalization_repository_contract_postgres import World, finalize, world  # noqa: F401 - shared native fixture
from test_finalization_repository_support import manager_engine  # noqa: F401 - pytest fixture

STARTED_AT = _FIXED_STARTED_AT
FINISH_DUE_AT = _FIXED_FINISH_DUE_AT
HARD_DEADLINE_AT = _FIXED_HARD_DEADLINE_AT
PROBE_AT = FINISH_DUE_AT + timedelta(seconds=10)
LATE_PROBE = PROBE_AT + timedelta(microseconds=1)
LEASE = timedelta(seconds=20)
BARRIER_SECONDS = 20
_TEST_CLOCK_SHIFT = timedelta(0)


@pytest.fixture(autouse=True)
def _database_aligned_fixed_clock(owner_engine: Engine) -> Any:
    """Keep the frozen test instant ahead of PostgreSQL's real trigger clock."""
    global STARTED_AT, FINISH_DUE_AT, HARD_DEADLINE_AT, PROBE_AT, LATE_PROBE, _TEST_CLOCK_SHIFT
    with owner_engine.connect() as connection:
        database_now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    STARTED_AT = database_now + timedelta(seconds=1)
    _TEST_CLOCK_SHIFT = STARTED_AT - _FIXED_STARTED_AT
    FINISH_DUE_AT = _FIXED_FINISH_DUE_AT + _TEST_CLOCK_SHIFT
    HARD_DEADLINE_AT = _FIXED_HARD_DEADLINE_AT + _TEST_CLOCK_SHIFT
    PROBE_AT = FINISH_DUE_AT + timedelta(seconds=10)
    LATE_PROBE = PROBE_AT + timedelta(microseconds=1)
    yield


class _Reports:
    def __init__(self, *, fail: bool = False) -> None:
        self.rows: list[UowCleanupReport] = []
        self.fail = fail

    def __call__(self, report: UowCleanupReport, /) -> None:
        self.rows.append(report)
        if self.fail:
            raise RuntimeError("report delivery failed")


def _provider(
    sessions: sessionmaker[Session], at: Any, *, owner: str = "repair-a", budget: int = 3,
    lease: timedelta = LEASE, lock_timeout_ms: int = 5_000,
) -> PostgresOutboxRepair:
    # Parametrize values are evaluated at import time from the historical seed
    # fixture. Translate only those values; runtime DB timestamps are already aligned.
    if at is not None and at <= _FIXED_HARD_DEADLINE_AT:
        at = at + _TEST_CLOCK_SHIFT
    unit = PostgresUnitOfWork(
        sessions, identity=MANAGER_IDENTITY, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=10_000
    )
    return PostgresOutboxRepair(
        unit, owner=owner, lease=lease, repair_budget=budget,
        test_clock=None if at is None else FixedTestClock(at),
    )


def _acked(owner_engine: Engine, *, job_status: str = "RUNNING", **kwargs: Any) -> Seeded:
    return _seed_for_repair(
        owner_engine, job_status=job_status, state="ACKED", acked_at=STARTED_AT + timedelta(seconds=1), **kwargs
    )


def _seed_for_repair(owner_engine: Engine, *, state: str = "PENDING", **kwargs: Any) -> Seeded:
    attempt = kwargs.pop(
        "attempt",
        {"started": STARTED_AT, "finish": FINISH_DUE_AT, "hard": HARD_DEADLINE_AT},
    )
    seeded = _seed(owner_engine, state=state, attempt=attempt, **kwargs)
    # The seed helper owns the shared historical fixture. Retiming this isolated
    # Attempt and its immutable payload keeps the repair deadline internally consistent.
    with owner_engine.connect() as connection:
        stored = connection.execute(
            text("SELECT dispatch_payload::text FROM execution_outbox WHERE event_id = :event"),
            {"event": seeded.event_id},
        ).scalar_one()
    payload = json.loads(stored)
    payload["finish_due_at"] = wire_time(attempt["finish"])
    payload["hard_deadline_at"] = wire_time(attempt["hard"])
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE execution_outbox SET dispatch_payload = CAST(:payload AS jsonb) WHERE event_id = :event"
            ),
            {"payload": json.dumps(payload, sort_keys=True, separators=(",", ":")), "event": seeded.event_id},
        )
    return seeded


def _row(owner_engine: Engine, event_id: str) -> dict[str, Any]:
    with owner_engine.connect() as connection:
        row = connection.execute(text(
            "SELECT event_id::text, attempt_id::text, state, dispatch_payload::text AS payload, acked_at, "
            "repair_owner, repair_lease_until, repair_version, repair_count, repair_next_at, updated_at "
            "FROM execution_outbox WHERE event_id = :event_id"
        ), {"event_id": event_id}).mappings().one()
        return dict(row)


def _business_graph(owner_engine: Engine, seeded: Seeded) -> tuple[Any, ...]:
    with owner_engine.connect() as connection:
        outbox = connection.execute(text(
            "SELECT o.event_id, o.attempt_id, o.event_type, o.dispatch_payload::text, o.state, "
            "o.delivery_attempts, o.next_retry_at, o.lease_owner, o.lease_until, o.lease_version, o.acked_at, "
            "o.created_at, a.finish_due_at, a.hard_deadline_at FROM execution_outbox o "
            "JOIN execution_attempts a USING (attempt_id) WHERE o.event_id = :event"
        ), {"event": seeded.event_id}).one()
        job_listing = connection.execute(text(
            "SELECT j.status, l.status, l.allocated_gpu_count FROM jobs j JOIN gpu_listings l ON l.id = j.listing_id "
            "WHERE j.id = :job"
        ), {"job": seeded.job_id}).one()
        allocation_state = connection.execute(text(
            "SELECT state FROM allocations WHERE job_id = :job"
        ), {"job": seeded.job_id}).scalar_one_or_none()
        counts = connection.execute(text(
            "SELECT (SELECT count(*) FROM execution_attempts WHERE job_id = :job), "
            "(SELECT count(*) FROM allocations WHERE job_id = :job), "
            "(SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt), "
            "(SELECT count(*) FROM signed_results WHERE attempt_id = :attempt), "
            "(SELECT count(*) FROM job_reputation_contributions WHERE job_id = :job)"
        ), {"job": seeded.job_id, "attempt": seeded.attempt_id}).one()
        return tuple(outbox) + tuple(job_listing) + (allocation_state,) + tuple(counts)


def test_acknowledged_event_is_claimed_only_after_probe_and_finished_by_exact_cas(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    reports = _Reports()
    before = _row(owner_engine, seeded.event_id)
    graph = _business_graph(owner_engine, seeded)
    provider = _provider(sessions, PROBE_AT)

    claim = provider.claim_repair_resend(seeded.job_id, report=reports)

    assert isinstance(claim, RepairClaimed)
    assert (str(claim.event_id), str(claim.attempt_id), claim.owner) == (
        seeded.event_id, seeded.attempt_id, "repair-a"
    )
    assert (claim.repair_version, claim.repair_count) == (1, 1)
    assert claim.claimed_at == PROBE_AT
    assert claim.lease_until == PROBE_AT + LEASE
    assert claim.hard_deadline_at == HARD_DEADLINE_AT
    assert json.loads(claim.payload_json) == json.loads(before["payload"])
    assert len(reports.rows) == 1 and reports.rows[0].disposition is CleanupDisposition.CLEAN
    assert sessions.kw["bind"].pool.checkedout() == 0
    active = _row(owner_engine, seeded.event_id)
    assert active | {"repair_owner": None, "repair_lease_until": None, "repair_version": 0, "repair_count": 0,
                     "repair_next_at": None, "updated_at": before["updated_at"]} == before
    assert (active["state"], active["acked_at"], active["repair_owner"], active["repair_version"], active["repair_count"]) == (
        "ACKED", before["acked_at"], "repair-a", 1, 1
    )

    finished = provider.finish_repair_resend(
        claim.event_id, claim.repair_version, claim.owner, None, report=_Reports()
    )
    assert isinstance(finished, RepairFinished)
    final = _row(owner_engine, seeded.event_id)
    assert (final["state"], final["acked_at"], final["repair_owner"], final["repair_lease_until"],
            final["repair_version"], final["repair_count"], final["repair_next_at"]) == (
        "ACKED", before["acked_at"], None, None, 1, 1, None
    )
    assert _business_graph(owner_engine, seeded) == graph


def test_fixed_test_clock_claim_lease_is_future_of_database_guard_clock(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    with owner_engine.connect() as connection:
        database_now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()

    claim = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())

    assert isinstance(claim, RepairClaimed)
    assert claim.lease_until > database_now


def test_last_instant_before_persisted_hard_deadline_is_claimable(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    result = _provider(sessions, HARD_DEADLINE_AT - timedelta(microseconds=1)).claim_repair_resend(
        seeded.job_id, report=_Reports()
    )
    assert isinstance(result, RepairClaimed)


@pytest.mark.parametrize(
    ("job_status", "at", "state", "expected"),
    [
        ("RUNNING", PROBE_AT - timedelta(microseconds=1), "ACKED", RepairNoopReason.NOT_YET_DUE),
        ("RUNNING", HARD_DEADLINE_AT, "ACKED", RepairNoopReason.PAST_DEADLINE),
        ("COMPLETED", LATE_PROBE, "ACKED", RepairNoopReason.JOB_NOT_RUNNING),
        ("RUNNING", LATE_PROBE, "PENDING", RepairNoopReason.OUTBOX_NOT_ACKED),
        ("RUNNING", LATE_PROBE, "CLAIMED", RepairNoopReason.OUTBOX_NOT_ACKED),
        ("RUNNING", LATE_PROBE, "EXHAUSTED", RepairNoopReason.OUTBOX_NOT_ACKED),
    ],
)
def test_probe_deadline_and_ack_running_gates_are_exact_and_write_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session],
    job_status: str, at: Any, state: str, expected: RepairNoopReason,
) -> None:
    lease = {"lease_owner": "delivery-a", "lease_until": LATE_PROBE + LEASE, "lease_version": 1} if state == "CLAIMED" else {}
    seeded = _seed_for_repair(owner_engine, job_status=job_status, state=state,
                              acked_at=FINISH_DUE_AT if state == "ACKED" else None, **lease)
    before = _row(owner_engine, seeded.event_id)
    result = _provider(sessions, at).claim_repair_resend(seeded.job_id, report=_Reports())
    assert result == RepairNoop(expected)
    assert _row(owner_engine, seeded.event_id) == before


@pytest.mark.parametrize(
    ("receipt_state", "received_offset", "blocks_repair"),
    [
        ("PENDING", timedelta(0), True),
        ("PENDING", timedelta(seconds=5), True),
        ("PENDING", timedelta(seconds=120) - timedelta(microseconds=1), True),
        ("PENDING", timedelta(seconds=120), False),
        ("ACCEPTED", timedelta(seconds=120), True),
    ],
    ids=["pending-at-finish", "pending-after-finish-before-deadline", "pending-one-us-before-deadline",
         "pending-at-hard-deadline-is-late", "accepted-receipt-always-blocks"],
)
def test_on_time_pending_or_accepted_receipt_blocks_repair(
    owner_engine: Engine, sessions: sessionmaker[Session], receipt_state: str,
    received_offset: timedelta, blocks_repair: bool,
) -> None:
    seeded = _acked(owner_engine)
    with owner_engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
            "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at, state, processed_at) "
            "VALUES (:id, :result, :job, :attempt, :job, :attempt, :raw, :digest, :received, :state, :processed)"
        ), {
            "id": uuid.uuid4(), "result": uuid.uuid4(), "job": seeded.job_id,
            "attempt": seeded.attempt_id, "raw": ENVELOPE, "digest": hashlib.sha256(ENVELOPE).digest(),
            "received": FINISH_DUE_AT + received_offset, "state": receipt_state,
            "processed": FINISH_DUE_AT + received_offset if receipt_state == "ACCEPTED" else None,
        })
    before = _row(owner_engine, seeded.event_id)
    result = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    if blocks_repair:
        assert result == RepairNoop(RepairNoopReason.RECEIPT_PRESENT)
        assert _row(owner_engine, seeded.event_id) == before
    else:
        assert isinstance(result, RepairClaimed)
        after = _row(owner_engine, seeded.event_id)
        assert after["repair_owner"] == "repair-a"
        assert after["repair_version"] == before["repair_version"] + 1


@pytest.mark.parametrize("receipt_first", [True, False], ids=["receipt-before-claim", "claim-before-receipt"])
def test_native_api_receipt_and_repair_commit_orders_preserve_one_attempt(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]], receipt_first: bool
) -> None:
    with owner_engine.connect() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    finish_due = now + timedelta(minutes=5)
    hard_deadline = finish_due + timedelta(seconds=120)
    seeded = _acked(
        owner_engine,
        attempt={"started": now, "finish": finish_due, "hard": hard_deadline},
    )
    api = native("gpm_api_app")
    provider = _provider(native(), finish_due + timedelta(seconds=10))

    def callback() -> None:
        raw = ENVELOPE
        with api.begin() as session:
            session.execute(text(
                "INSERT INTO result_inbox (result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
                "bound_attempt_id, original_envelope_raw, envelope_sha256) "
                "VALUES (:result, :job, :attempt, :job, :attempt, :raw, :digest)"
            ), {"result": uuid.uuid4(), "job": seeded.job_id, "attempt": seeded.attempt_id,
                "raw": raw, "digest": hashlib.sha256(raw).digest()})

    if receipt_first:
        callback()
        before = _row(owner_engine, seeded.event_id)
        result = provider.claim_repair_resend(seeded.job_id, report=_Reports())
        assert result == RepairNoop(RepairNoopReason.RECEIPT_PRESENT)
        assert _row(owner_engine, seeded.event_id) == before
    else:
        claim = provider.claim_repair_resend(seeded.job_id, report=_Reports())
        assert isinstance(claim, RepairClaimed)
        callback()
        assert claim.event_id.hex == seeded.event_id.replace("-", "")
        assert claim.attempt_id.hex == seeded.attempt_id.replace("-", "")
        assert _row(owner_engine, seeded.event_id)["repair_version"] == claim.repair_version
    with owner_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM execution_attempts WHERE job_id = :job"),
                                  {"job": seeded.job_id}).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt"),
                                  {"attempt": seeded.attempt_id}).scalar_one() == 1


def test_backoff_live_lease_and_budget_fences_are_non_mutating(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    future = LATE_PROBE + LEASE
    backoff = future + timedelta(minutes=1)
    seeded = _acked(owner_engine)
    with owner_engine.begin() as connection:
        connection.execute(text(
            "UPDATE execution_outbox SET repair_owner = 'repair-old', repair_lease_until = :future, "
            "repair_version = 1, repair_count = 1 WHERE event_id = :id"
        ), {"future": future, "id": seeded.event_id})
        connection.execute(text(
            "UPDATE execution_outbox SET repair_owner = NULL, repair_lease_until = NULL, "
            "repair_next_at = :backoff WHERE event_id = :id"
        ), {"backoff": backoff, "id": seeded.event_id})
        connection.execute(text(
            "UPDATE execution_outbox SET repair_owner = 'repair-old', repair_lease_until = :future, "
            "repair_version = 2, repair_count = 2 WHERE event_id = :id"
        ), {"future": future, "id": seeded.event_id})
    before = _row(owner_engine, seeded.event_id)
    assert _provider(sessions, LATE_PROBE, budget=2).claim_repair_resend(
        seeded.job_id, report=_Reports()
    ) == RepairNoop(RepairNoopReason.LEASE_ACTIVE)
    assert _row(owner_engine, seeded.event_id) == before
    expired = LATE_PROBE + LEASE + timedelta(seconds=1)
    assert _provider(sessions, expired, budget=2).claim_repair_resend(
        seeded.job_id, report=_Reports()
    ) == RepairNoop(RepairNoopReason.BACKOFF)


def test_repair_budget_is_a_monotonic_claim_count_limit(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    first = _provider(sessions, LATE_PROBE, budget=2).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(first, RepairClaimed)
    _provider(sessions, first.claimed_at).finish_repair_resend(
        first.event_id, first.repair_version, first.owner, None, report=_Reports()
    )
    second = _provider(sessions, first.lease_until, budget=2).claim_repair_resend(
        seeded.job_id, report=_Reports()
    )
    assert isinstance(second, RepairClaimed) and second.repair_count == 2
    _provider(sessions, second.claimed_at).finish_repair_resend(
        second.event_id, second.repair_version, second.owner, None, report=_Reports()
    )
    before = _row(owner_engine, seeded.event_id)
    assert _provider(sessions, second.lease_until, budget=2).claim_repair_resend(
        seeded.job_id, report=_Reports()
    ) == RepairNoop(RepairNoopReason.BUDGET_EXHAUSTED)
    assert _row(owner_engine, seeded.event_id) == before


def test_paused_listing_does_not_cancel_repair_of_running_attempt(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    with owner_engine.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
                           {"id": seeded.listing_id})
    before = _business_graph(owner_engine, seeded)
    claim = _provider(sessions, PROBE_AT).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    assert claim.attempt_id.hex == seeded.attempt_id.replace("-", "")
    after = _business_graph(owner_engine, seeded)
    # The repair lease is the only permissible delta: PAUSED must not reserve a
    # second GPU or create another execution identity for the RUNNING Job.
    assert after == before


def test_outbox_lock_timeout_is_a_typed_noop_with_no_write(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    before = _row(owner_engine, seeded.event_id)
    with owner_engine.connect() as holder, holder.begin():
        holder.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"),
                       {"id": seeded.listing_id}).one()
        result = _provider(sessions, LATE_PROBE, lock_timeout_ms=200).claim_repair_resend(
            seeded.job_id, report=_Reports()
        )
    assert result == RepairNoop(RepairNoopReason.LOCK_BUSY)
    assert _row(owner_engine, seeded.event_id) == before


class _PauseRepair:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()
        event.listen(sessions.kw["bind"], "after_cursor_execute", self._hook)

    def _hook(self, _conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.lstrip().startswith("UPDATE execution_outbox SET repair_owner"):
            self.reached.set()
            assert self.release.wait(BARRIER_SECONDS), "repair claim barrier timed out"


def test_concurrent_claimers_have_one_winner_and_one_version_increment(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _acked(owner_engine)
    first, second = native(), native()
    barrier = _PauseRepair(first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_provider(first, LATE_PROBE).claim_repair_resend, seeded.job_id, report=_Reports())
        try:
            assert barrier.reached.wait(BARRIER_SECONDS)
            loser = _provider(second, LATE_PROBE, owner="repair-b", lock_timeout_ms=250).claim_repair_resend(
                seeded.job_id, report=_Reports()
            )
        finally:
            barrier.release.set()
        winner = future.result(BARRIER_SECONDS)
    assert isinstance(winner, RepairClaimed)
    assert isinstance(loser, RepairNoop) and loser.reason is RepairNoopReason.LOCK_BUSY
    row = _row(owner_engine, seeded.event_id)
    assert (row["repair_owner"], row["repair_version"], row["repair_count"]) == ("repair-a", 1, 1)


def test_takeover_makes_old_finish_stale_and_duplicate_finish_is_a_noop(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    with owner_engine.connect() as connection:
        database_now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    finish_due = database_now - timedelta(seconds=11)
    hard_deadline = finish_due + timedelta(seconds=120)
    seeded = _acked(owner_engine, attempt={
        "started": finish_due - timedelta(seconds=60),
        "finish": finish_due,
        "hard": hard_deadline,
    })
    first = _provider(sessions, None, owner="repair-a", lease=timedelta(milliseconds=100)).claim_repair_resend(
        seeded.job_id, report=_Reports()
    )
    assert isinstance(first, RepairClaimed)
    _await_database_time(owner_engine, first.lease_until)
    second = _provider(sessions, None, owner="repair-a", lease=timedelta(milliseconds=100)).claim_repair_resend(
        seeded.job_id, report=_Reports()
    )
    assert isinstance(second, RepairClaimed) and second.repair_version == first.repair_version + 1
    stale = _provider(sessions, None).finish_repair_resend(
        first.event_id, first.repair_version, first.owner, None, report=_Reports()
    )
    assert isinstance(stale, StaleRepairNoop)
    foreign = _provider(sessions, None).finish_repair_resend(
        second.event_id, second.repair_version, "foreign-owner", None, report=_Reports()
    )
    assert isinstance(foreign, StaleRepairNoop)
    finished = _provider(sessions, None).finish_repair_resend(
        second.event_id, second.repair_version, second.owner, None, report=_Reports()
    )
    duplicate = _provider(sessions, None).finish_repair_resend(
        second.event_id, second.repair_version, second.owner, None, report=_Reports()
    )
    assert isinstance(finished, RepairFinished)
    assert isinstance(duplicate, StaleRepairNoop)
    row = _row(owner_engine, seeded.event_id)
    assert (row["repair_version"], row["repair_count"], row["repair_owner"]) == (2, 2, None)


def _await_database_time(owner_engine: Engine, instant: Any) -> None:
    """Wait on PostgreSQL's trigger clock, not a competing Python clock."""
    deadline = threading.Event()
    for _ in range(BARRIER_SECONDS * 200):
        with owner_engine.connect() as connection:
            reached = connection.execute(
                text("SELECT clock_timestamp() >= :instant"), {"instant": instant}
            ).scalar_one()
        if reached:
            return
        if deadline.wait(0.005):
            break
    raise AssertionError("database clock did not reach the repair lease deadline")


def test_current_owner_may_finish_after_lease_expiry_without_takeover(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    claim = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    result = _provider(sessions, claim.lease_until).finish_repair_resend(
        claim.event_id, claim.repair_version, claim.owner, None, report=_Reports()
    )
    assert isinstance(result, RepairFinished)
    assert _row(owner_engine, seeded.event_id)["repair_owner"] is None


def test_normal_outbox_ports_and_repair_leave_each_others_fences_untouched(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed_for_repair(owner_engine)
    delivery = _delivery(sessions, FINISH_DUE_AT)
    claim = delivery.claim_one()
    assert claim is not None
    original_wire = _wire_bytes(claim)
    delivery.settle(claim, Acknowledged())
    repair = _provider(sessions, PROBE_AT).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(repair, RepairClaimed)
    assert json.dumps(repair.payload(), sort_keys=True, separators=(",", ":")).encode("utf-8") == original_wire
    before = _row(owner_engine, seeded.event_id)
    assert delivery.claim_one() is None
    assert delivery.settle(claim, Acknowledged()).__class__.__name__ == "StaleClaimNoop"
    assert _row(owner_engine, seeded.event_id) == before


def test_normal_pending_claim_cannot_be_repaired_before_it_is_acked(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed_for_repair(owner_engine)
    normal = _delivery(sessions, FINISH_DUE_AT).claim_one()
    assert normal is not None and normal.event_id.hex == seeded.event_id.replace("-", "")
    result = _provider(sessions, PROBE_AT).claim_repair_resend(seeded.job_id, report=_Reports())
    assert result == RepairNoop(RepairNoopReason.OUTBOX_NOT_ACKED)


def test_finalization_and_repair_commit_orders_preserve_one_terminal_graph(
    world: World,
) -> None:
    # Finalization first: repair observes the committed terminal Job and performs no write.
    terminal, candidate = world.seed(deadline_in=timedelta(minutes=10))
    terminal_event_id = _insert_world_acked_outbox(world, terminal)
    finalize(world, terminal, candidate.receipt())
    with world.owner.connect() as connection:
        timing = connection.execute(text(
            "SELECT finish_due_at FROM execution_attempts WHERE attempt_id = :attempt"
        ), {"attempt": terminal.attempt_id}).scalar_one()
    terminal_event = _row(world.owner, terminal_event_id)
    refused = _provider(sessionmaker(world.manager), timing + timedelta(seconds=10)).claim_repair_resend(
        terminal.job_id, report=_Reports()
    )
    assert refused == RepairNoop(RepairNoopReason.JOB_NOT_RUNNING)
    assert _row(world.owner, terminal_event["event_id"]) == terminal_event

    # Repair first: a later verified result finalizes the same attempt exactly once.
    running, initial = world.seed(deadline_in=timedelta(minutes=10))
    event_id = _insert_world_acked_outbox(world, running)
    world.run("DELETE FROM result_inbox WHERE id = :id", id=initial.inbox_id)
    with world.owner.connect() as connection:
        timing = connection.execute(text(
            "SELECT finish_due_at FROM execution_attempts WHERE attempt_id = :attempt"
        ), {"attempt": running.attempt_id}).scalar_one()
    repair = _provider(sessionmaker(world.manager), timing + timedelta(seconds=10)).claim_repair_resend(
        running.job_id, report=_Reports()
    )
    assert isinstance(repair, RepairClaimed)
    accepted = world.add(running)
    finalized = finalize(world, running, accepted.receipt())
    assert type(finalized).__name__ == "Finalized"
    after = _row(world.owner, str(event_id))
    assert (after["state"], after["repair_owner"], after["repair_version"], after["repair_count"]) == (
        "ACKED", repair.owner, repair.repair_version, repair.repair_count
    )
    state = world.state(running)
    assert state["job"][0]["status"] == "COMPLETED"
    assert state["allocation"][0]["state"] == "RELEASED"
    assert len(state["signed"]) == 1 and len(state["contribution"]) == 1


def _insert_world_acked_outbox(world: World, job: Any) -> uuid.UUID:
    """Add the durable ACKED event missing from the finalization-only World fixture."""
    event_id = uuid.uuid4()
    with world.owner.connect() as connection:
        finish_due, hard_deadline = connection.execute(text(
            "SELECT finish_due_at, hard_deadline_at FROM execution_attempts WHERE attempt_id = :attempt"
        ), {"attempt": job.attempt_id}).one()
    payload = dispatch_payload(
        event_id=str(event_id), attempt_id=job.attempt_id, job_id=job.job_id,
        worker_id=job.worker_id, listing_id=job.listing_id,
    )
    payload["finish_due_at"] = wire_time(finish_due)
    payload["hard_deadline_at"] = wire_time(hard_deadline)
    with world.owner.begin() as connection:
        connection.execute(text(
            "INSERT INTO execution_outbox (event_id, attempt_id, event_type, dispatch_payload, state, "
            "delivery_attempts, next_retry_at, lease_owner, lease_until, lease_version, acked_at) "
            "VALUES (:event, :attempt, 'EXECUTE_JOB', CAST(:payload AS jsonb), 'ACKED', 0, "
            "clock_timestamp(), NULL, NULL, 0, clock_timestamp())"
        ), {"event": event_id, "attempt": job.attempt_id,
            "payload": json.dumps(payload, sort_keys=True, separators=(",", ":"))})
    return event_id


def test_deadline_fallback_and_repair_commit_orders_leave_one_effect(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    # Fallback first terminalizes the Job; the later repair rechecks RUNNING and does nothing.
    with owner_engine.connect() as connection:
        database_now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    past_hard_deadline = database_now - timedelta(seconds=1)
    fallback_first = _acked(owner_engine, attempt={
        "started": past_hard_deadline - timedelta(seconds=180),
        "finish": past_hard_deadline - timedelta(seconds=120),
        "hard": past_hard_deadline,
    })
    fallback = PostgresDeadlineSettlement(sessions, lock_timeout_ms=5_000, statement_timeout_ms=10_000)
    result = fallback.deadline_fallback(uuid.UUID(fallback_first.job_id))
    assert isinstance(result, SystemFaultFinalized)
    refused = _provider(sessions, LATE_PROBE).claim_repair_resend(
        fallback_first.job_id, report=_Reports()
    )
    assert refused == RepairNoop(RepairNoopReason.JOB_NOT_RUNNING)

    # Repair first commits only its own fence; fallback then writes the normal once-only terminal graph.
    future_hard_deadline = database_now + timedelta(seconds=180)
    repair_first = _acked(owner_engine, attempt={
        "started": database_now,
        "finish": database_now + timedelta(seconds=60),
        "hard": future_hard_deadline,
    })
    claim = _provider(sessions, LATE_PROBE).claim_repair_resend(repair_first.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    before = _row(owner_engine, repair_first.event_id)
    deadline_clock = f"TIMESTAMPTZ '{(future_hard_deadline + timedelta(microseconds=1)).isoformat()}'"
    after_deadline = PostgresDeadlineSettlement(
        sessions, lock_timeout_ms=5_000, statement_timeout_ms=10_000, clock_sql=deadline_clock
    )
    outcome = after_deadline.deadline_fallback(uuid.UUID(repair_first.job_id))
    assert isinstance(outcome, SystemFaultFinalized)
    after = _row(owner_engine, repair_first.event_id)
    for field in ("state", "acked_at", "repair_owner", "repair_lease_until", "repair_version", "repair_count", "repair_next_at"):
        assert after[field] == before[field]
    with owner_engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM execution_attempts WHERE job_id = :job"),
                                  {"job": repair_first.job_id}).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt"),
                                  {"attempt": repair_first.attempt_id}).scalar_one() == 1


def _fault_next_commit(sessions: sessionmaker[Session], *, durable: bool) -> Callable[[], None]:
    armed: list[tuple[Any, Any]] = []
    def on_checkout(driver: Any, _record: Any, _proxy: Any) -> None:
        if armed:
            return
        commit = driver.commit
        def faulty() -> None:
            if durable:
                commit()
            error = psycopg.OperationalError("acknowledgement lost")
            error.sqlstate = "08006"
            raise error
        driver.commit = faulty
        armed.append((driver, commit))
    event.listen(sessions.kw["bind"], "checkout", on_checkout)
    def restore() -> None:
        event.remove(sessions.kw["bind"], "checkout", on_checkout)
        for driver, commit in armed:
            driver.commit = commit
    return restore


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_unknown_claim_commit_never_returns_payload_and_reconciliation_is_read_only(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool
) -> None:
    seeded = _acked(owner_engine)
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        uncertain = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    finally:
        restore()
    assert isinstance(uncertain, RepairClaimCommitUnknown)
    assert not hasattr(uncertain, "payload_json")
    before = _row(owner_engine, seeded.event_id)
    observation = _provider(sessions, LATE_PROBE).reconcile_repair_claim(uncertain, report=_Reports())
    assert observation.durable is durable
    assert _row(owner_engine, seeded.event_id) == before


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_unknown_finish_commit_is_typed_and_never_replayed(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool
) -> None:
    seeded = _acked(owner_engine)
    provider = _provider(sessions, LATE_PROBE)
    claim = provider.claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        finish = provider.finish_repair_resend(
            claim.event_id, claim.repair_version, claim.owner, None, report=_Reports()
        )
    finally:
        restore()
    assert isinstance(finish, RepairFinishCommitUnknown)
    state = _row(owner_engine, seeded.event_id)
    assert (state["repair_owner"] is None) is durable
    assert state["state"] == "ACKED"


@pytest.mark.parametrize("durable", [True, False], ids=["commit-unknown-durable", "commit-unknown-lost"])
def test_unknown_finish_report_failure_preserves_identity_and_sqlstate(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool
) -> None:
    seeded = _acked(owner_engine)
    provider = _provider(sessions, LATE_PROBE)
    claim = provider.claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    sink = _Reports(fail=True)
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        with pytest.raises(RepairCleanupReportDeliveryError) as failed:
            provider.finish_repair_resend(
                claim.event_id, claim.repair_version, claim.owner, None, report=sink
            )
    finally:
        restore()
    assert len(sink.rows) == 1
    assert failed.value.event_id == uuid.UUID(seeded.event_id)
    assert failed.value.attempt_id == uuid.UUID(seeded.attempt_id)
    assert failed.value.repair_version == claim.repair_version
    assert failed.value.sqlstate == "08006"


def test_claim_returns_after_database_locks_are_released(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    claim = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    with owner_engine.connect() as connection, connection.begin():
        connection.execute(text("SELECT event_id FROM execution_outbox WHERE event_id = :id FOR UPDATE NOWAIT"),
                           {"id": seeded.event_id}).one()


def test_report_sink_failure_never_hands_out_a_committed_dispatch_claim(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    sink = _Reports(fail=True)
    with pytest.raises(RepairCleanupReportDeliveryError, match="cleanup report delivery failed") as failed:
        _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=sink)
    assert len(sink.rows) == 1
    assert failed.value.event_id == uuid.UUID(seeded.event_id)
    assert failed.value.attempt_id == uuid.UUID(seeded.attempt_id)
    assert failed.value.repair_version == 1
    assert not hasattr(failed.value, "payload_json")
    # The UoW committed its claim, but a failed ownership handoff yielded no dispatch payload.
    assert _row(owner_engine, seeded.event_id)["repair_owner"] == "repair-a"


@pytest.mark.parametrize("durable", [True, False], ids=["commit-unknown-durable", "commit-unknown-lost"])
def test_unknown_claim_report_failure_preserves_operation_identity_and_sqlstate(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool
) -> None:
    seeded = _acked(owner_engine)
    sink = _Reports(fail=True)
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        with pytest.raises(RepairCleanupReportDeliveryError) as failed:
            _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=sink)
    finally:
        restore()
    assert len(sink.rows) == 1
    assert failed.value.event_id == uuid.UUID(seeded.event_id)
    assert failed.value.attempt_id == uuid.UUID(seeded.attempt_id)
    assert failed.value.repair_version == 1
    assert failed.value.sqlstate == "08006"
    assert not hasattr(failed.value, "payload_json")
    assert _row(owner_engine, seeded.event_id)["repair_owner"] == ("repair-a" if durable else None)


def test_finish_lock_timeout_is_not_reported_as_stale_cas(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    provider = _provider(sessions, LATE_PROBE)
    claim = provider.claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    locker = owner_engine.connect()
    transaction = locker.begin()
    try:
        locker.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"),
                       {"id": seeded.listing_id}).one()
        finish = _provider(sessions, LATE_PROBE, lock_timeout_ms=50)
        with pytest.raises(DependencyUnavailable) as timed_out:
            finish.finish_repair_resend(
                claim.event_id, claim.repair_version, claim.owner, None, report=_Reports()
            )
        assert timed_out.value.sqlstate == "55P03"
        assert _row(owner_engine, seeded.event_id)["repair_owner"] == claim.owner
    finally:
        transaction.rollback()
        locker.close()


def test_finish_lock_timeout_report_failure_retains_identity_and_sqlstate(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    claim = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    assert isinstance(claim, RepairClaimed)
    sink = _Reports(fail=True)
    locker = owner_engine.connect()
    transaction = locker.begin()
    try:
        locker.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"),
                       {"id": seeded.listing_id}).one()
        with pytest.raises(RepairCleanupReportDeliveryError) as failed:
            _provider(sessions, LATE_PROBE, lock_timeout_ms=50).finish_repair_resend(
                claim.event_id, claim.repair_version, claim.owner, None, report=sink
            )
        assert failed.value.event_id == uuid.UUID(seeded.event_id)
        assert failed.value.attempt_id == uuid.UUID(seeded.attempt_id)
        assert failed.value.repair_version == claim.repair_version
        assert failed.value.sqlstate == "55P03"
    finally:
        transaction.rollback()
        locker.close()


def test_every_public_uow_requires_the_operation_cleanup_report_sink(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    provider = _provider(sessions, LATE_PROBE)
    with pytest.raises(TypeError, match="cleanup report sink"):
        provider.claim_repair_resend(seeded.job_id, report=None)  # type: ignore[arg-type]


def test_manager_scope_is_column_limited_and_api_cannot_repair(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _acked(owner_engine)
    api = native("gpm_api_app")
    unit = PostgresUnitOfWork(api, identity=API_IDENTITY, lock_timeout_ms=1_000, statement_timeout_ms=5_000)
    with pytest.raises(DependencyUnavailable) as denied:
        unit.write(lambda tx: tx.execute(text(
            "UPDATE execution_outbox SET repair_owner = 'api', repair_lease_until = clock_timestamp() + interval '1 second', "
            "repair_version = 1, repair_count = 1 WHERE event_id = :id"
        ), {"id": seeded.event_id}).rowcount)
    assert denied.value.sqlstate == "42501"
    assert _row(owner_engine, seeded.event_id)["repair_version"] == 0


def test_repair_guard_rejects_payload_and_counter_mutation(
    owner_engine: Engine
) -> None:
    seeded = _acked(owner_engine)
    with pytest.raises(DBAPIError) as denied:
        with owner_engine.begin() as connection:
            connection.execute(text(
                "UPDATE execution_outbox SET repair_owner = 'forged', repair_lease_until = clock_timestamp() + interval '1 minute', "
                "repair_version = 1, repair_count = 1, dispatch_payload = '{}'::jsonb WHERE event_id = :id"
            ), {"id": seeded.event_id})
    assert denied.value.orig.diag.constraint_name == "ck_execution_outbox_repair_only"
    assert _row(owner_engine, seeded.event_id)["repair_version"] == 0


@pytest.mark.parametrize(
    ("version", "count"), [(2, 1), (1, 2), (0, 1)],
    ids=["version-plus-two", "count-plus-two", "version-not-incremented"],
)
def test_repair_guard_rejects_non_unit_claim_counter_changes(
    owner_engine: Engine, version: int, count: int
) -> None:
    seeded = _acked(owner_engine)
    with pytest.raises(DBAPIError) as denied:
        with owner_engine.begin() as connection:
            connection.execute(text(
                "UPDATE execution_outbox SET repair_owner = 'bad', repair_lease_until = clock_timestamp() + interval '1 minute', "
                "repair_version = :version, repair_count = :count WHERE event_id = :id"
            ), {"version": version, "count": count, "id": seeded.event_id})
    assert denied.value.orig.diag.constraint_name == "ck_execution_outbox_repair_only"
    assert _row(owner_engine, seeded.event_id)["repair_version"] == 0


def test_runtime_grant_is_exactly_repair_columns_and_not_table_wide(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        allowed = connection.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
            "AND table_name = 'execution_outbox' AND has_column_privilege('gpm_manager_app', "
            "'public.execution_outbox', column_name, 'UPDATE') ORDER BY column_name"
        )).scalars().all()
        table_wide = connection.execute(text(
            "SELECT has_table_privilege('gpm_manager_app', 'public.execution_outbox', 'UPDATE')"
        )).scalar_one()
    assert set(allowed) == {
        "acked_at", "delivery_attempts", "lease_owner", "lease_until", "lease_version", "next_retry_at",
        "repair_count", "repair_lease_until", "repair_next_at", "repair_owner", "repair_version", "state", "updated_at",
    }
    assert not table_wide


def test_repair_lock_order_is_listing_then_job_then_outbox(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _acked(owner_engine)
    statements: list[str] = []
    def trace(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "FOR UPDATE" in statement.upper():
            statements.append(statement.upper())
    event.listen(sessions.kw["bind"], "before_cursor_execute", trace)
    try:
        result = _provider(sessions, LATE_PROBE).claim_repair_resend(seeded.job_id, report=_Reports())
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", trace)
    assert isinstance(result, RepairClaimed)
    tables = [next(table for table in ("GPU_LISTINGS", "JOBS", "EXECUTION_OUTBOX") if table in sql) for sql in statements]
    assert tables == ["GPU_LISTINGS", "JOBS", "EXECUTION_OUTBOX"]

