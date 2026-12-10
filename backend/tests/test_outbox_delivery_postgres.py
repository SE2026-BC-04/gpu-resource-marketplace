"""Native Manager-login PostgreSQL proofs for Outbox claim and settlement (TV2-P2B-11).

``P2B-DRT-08`` and ``RT-02`` / ``RT-05`` at the adapter level. Business time is controlled with the
T-D1 ``clock_sql`` seam; lease, retry delay and scan bound are explicit test parameters, not runtime
defaults. The final test exercises Manager's fenced locate/claim consumer over PostgreSQL; its dispatch
callback is a test observation, not an HTTP transport. Repair resend (D-19) is outside this module.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from outbox_claim_helper import claim_next, claimer
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.outbox_claim_runtime import ManagerOutboxClaimOwner
from gpu_marketplace.manager.outbox import OutboxDispatchCoordinator
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.supervisor import ManagerGroup
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    ClaimCommitUnknown,
    ClaimIdentityMismatch,
    CommitOutcomeUnknown,
    Exhausted,
    FencedClaim,
    FencedUpdated,
    FixedTestClock,
    IntendedWrite,
    OutboxDelivery,
    RetryAfter,
    SettlementDecision,
    SettlementRequest,
    StaleClaimNoop,
    reported_settlement_operation,
    settlement_operation,
)
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
    RuntimeIdentity,
)
from phase2_pg_support import (
    FINISH_DUE_AT,
    HARD_DEADLINE_AT,
    STARTED_AT,
    insert_allocation,
    insert_attempt,
    insert_outbox,
    seed_phase1,
)
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

MICROSECOND = timedelta(microseconds=1)
LEASE = timedelta(seconds=30)
T10 = STARTED_AT + timedelta(seconds=10)
T11 = STARTED_AT + timedelta(seconds=11)
BARRIER_SECONDS = 20


# -- fixtures and helpers ---------------------------------------------------------------


@pytest.fixture
def native(
    migrated_database_with_teardown: Engine, test_database: Any
) -> Iterator[Callable[..., sessionmaker[Session]]]:
    """New Session factories that really log in as a runtime role (no SET ROLE)."""
    owner = migrated_database_with_teardown
    with restored_login_role_credentials(owner):
        passwords = {role: secrets.token_hex(16) for role in RUNTIME_LOGIN_ROLES}
        with owner.begin() as connection:
            for role, password in passwords.items():
                connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
        engines: list[Engine] = []

        def factory(role: str = "gpm_manager_app") -> sessionmaker[Session]:
            url = make_url(test_database.url).set(username=role, password=passwords[role])
            engine = create_engine(url.render_as_string(hide_password=False))
            engines.append(engine)
            return sessionmaker(engine)

        try:
            yield factory
        finally:
            for engine in engines:
                engine.dispose()


@pytest.fixture
def owner_engine(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def sessions(native: Callable[..., sessionmaker[Session]]) -> sessionmaker[Session]:
    return native()


def _updated(result: Any) -> str:
    """The state a committed settlement left; anything else fails the test."""
    assert isinstance(result, FencedUpdated), result
    return result.state


def _stale(result: Any) -> bool:
    return isinstance(result, StaleClaimNoop)


def _wire_bytes(claim: FencedClaim) -> bytes:
    """The B-IF-06 serialization rule, restated here: the production function is TV1's."""
    return json.dumps(claim.payload(), sort_keys=True, separators=(",", ":")).encode("utf-8")


def _delivery(
    sessions: Any,
    at: datetime | None,
    *,
    owner: str = "manager-a",
    scan_limit: int = 1,
    lock_timeout_ms: int = 5_000,
    statement_timeout_ms: int = 10_000,
    identity: RuntimeIdentity = MANAGER_IDENTITY,
) -> OutboxDelivery:
    unit = PostgresUnitOfWork(
        sessions,
        identity=identity,
        lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    )
    options: dict[str, Any] = {} if at is None else {"test_clock": FixedTestClock(at)}
    return OutboxDelivery(unit, owner=owner, lease=LEASE, scan_limit=scan_limit, **options)


@dataclass(frozen=True)
class Seeded:
    job_id: str
    listing_id: str
    attempt_id: str
    event_id: str


def _seed(
    owner: Engine,
    *,
    job_status: str = "RUNNING",
    next_retry: datetime = STARTED_AT,
    attempt: dict[str, Any] | None = None,
    **outbox: Any,
) -> Seeded:
    with owner.begin() as connection:
        seed = seed_phase1(connection, status=job_status)
        attempt_id = insert_attempt(connection, seed.job_id, **(attempt or {}))
        insert_allocation(connection, seed.job_id, seed.listing_id)
        connection.execute(
            text("UPDATE gpu_listings SET allocated_gpu_count = 1 WHERE id = :id"),
            {"id": seed.listing_id},
        )
        event_id = insert_outbox(connection, seed, attempt_id, next_retry=next_retry, **outbox)
    return Seeded(seed.job_id, seed.listing_id, attempt_id, event_id)


def _row(owner: Engine, event_id: str) -> dict[str, Any]:
    with owner.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT event_id::text, attempt_id::text, event_type, dispatch_payload::text AS payload, "
                    "state, delivery_attempts, next_retry_at, lease_owner, lease_until, lease_version, "
                    "acked_at, created_at, updated_at FROM execution_outbox WHERE event_id = :id"
                ),
                {"id": event_id},
            )
            .mappings()
            .one()
        )


def _execution(owner: Engine, seeded: Seeded) -> dict[str, Any]:
    """Everything a delivery transaction must leave alone."""
    queries = {
        "job": "SELECT status, started_at, terminal_at, failure_reason FROM jobs WHERE id = :job",
        "listing": "SELECT status, allocated_gpu_count FROM gpu_listings WHERE id = :listing",
        "attempts": "SELECT attempt_id, started_at, finish_due_at, hard_deadline_at "
        "FROM execution_attempts WHERE job_id = :job ORDER BY attempt_id",
        "allocations": "SELECT id, state, released_at, gpu_count FROM allocations "
        "WHERE job_id = :job ORDER BY id",
        "events": "SELECT event_id FROM execution_outbox WHERE attempt_id = :attempt ORDER BY event_id",
        "results": "SELECT count(*) FROM signed_results",
    }
    parameters = {"job": seeded.job_id, "listing": seeded.listing_id, "attempt": seeded.attempt_id}
    with owner.connect() as connection:
        return {
            name: connection.execute(text(sql), parameters).all() for name, sql in queries.items()
        }


def _claim(sessions: Any, at: datetime, **options: Any) -> FencedClaim:
    claim = claim_next(_delivery(sessions, at, **options))
    assert claim is not None
    return claim


class _Pause:
    """Holds one actor's transaction open just after its UPDATE of the Outbox, before COMMIT."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()
        event.listen(sessions.kw["bind"], "after_cursor_execute", self._hook)

    def _hook(self, _conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement.lstrip().startswith("UPDATE execution_outbox") and not self.reached.is_set():
            self.reached.set()
            assert self.release.wait(BARRIER_SECONDS), "barrier timeout"


def _wait_until_blocked(owner: Engine) -> None:
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE usename = 'gpm_manager_app' "
        "AND wait_event_type = 'Lock'"
    )
    pause = threading.Event()
    for _ in range(BARRIER_SECONDS * 20):
        with owner.connect() as connection:
            if connection.execute(query).scalar_one():
                return
        pause.wait(0.05)
    raise AssertionError("no Manager session reached a lock wait")


# -- claim ------------------------------------------------------------------------------


def test_a_due_pending_row_is_claimed_with_a_fenced_lease(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    before = _row(owner_engine, seeded.event_id)
    execution = _execution(owner_engine, seeded)

    claim = _claim(sessions, T10)

    after = _row(owner_engine, seeded.event_id)
    assert (str(claim.event_id), str(claim.attempt_id)) == (seeded.event_id, seeded.attempt_id)
    assert (claim.owner, claim.lease_version, claim.delivery_attempts) == ("manager-a", 1, 0)
    assert claim.lease_until == T10 + LEASE
    assert (claim.claimed_at, claim.hard_deadline_at) == (T10, HARD_DEADLINE_AT)
    assert claim.hard_deadline_at.utcoffset() is not None
    assert claim.payload() == json.loads(before["payload"])
    assert claim.payload_json == before["payload"]
    assert after == before | {
        "state": "CLAIMED",
        "lease_owner": "manager-a",
        "lease_until": T10 + LEASE,
        "lease_version": 1,
        "updated_at": T10,
    }
    assert _execution(owner_engine, seeded) == execution


def test_the_due_instant_is_inclusive(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine, next_retry=T10)
    before = _row(owner_engine, seeded.event_id)

    assert claim_next(_delivery(sessions, T10 - MICROSECOND)) is None
    assert _row(owner_engine, seeded.event_id) == before
    assert claim_next(_delivery(sessions, T10)) is not None


def test_a_live_lease_blocks_and_an_expired_one_is_taken_over(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    first = _claim(sessions, T10)
    held = _row(owner_engine, seeded.event_id)

    assert claim_next(_delivery(sessions, T10 + LEASE - MICROSECOND, owner="manager-b")) is None
    assert _row(owner_engine, seeded.event_id) == held

    second = _claim(sessions, T10 + LEASE, owner="manager-b")

    assert (second.event_id, second.attempt_id) == (first.event_id, first.attempt_id)
    assert (second.owner, second.lease_version) == ("manager-b", 2)
    assert second.payload_json == first.payload_json


@pytest.mark.parametrize(
    "terminal",
    [{"state": "ACKED", "acked_at": T10}, {"state": "EXHAUSTED"}],
    ids=["acked", "exhausted"],
)
def test_acked_and_exhausted_rows_are_never_claimed_or_changed(
    owner_engine: Engine, sessions: sessionmaker[Session], terminal: dict[str, Any]
) -> None:
    seeded = _seed(owner_engine, **terminal)
    before = _row(owner_engine, seeded.event_id)

    assert claim_next(_delivery(sessions, FINISH_DUE_AT, scan_limit=5)) is None
    assert _row(owner_engine, seeded.event_id) == before


def test_rows_are_claimed_in_due_order(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    later = _seed(owner_engine, next_retry=STARTED_AT + timedelta(seconds=5))
    earlier = _seed(owner_engine, next_retry=STARTED_AT + timedelta(seconds=1))

    claimed = [str(_claim(sessions, T10).event_id) for _ in range(2)]

    assert claimed == [earlier.event_id, later.event_id]


def test_a_locked_row_is_skipped_without_waiting(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    locked = _seed(owner_engine, next_retry=STARTED_AT)
    free = _seed(owner_engine, next_retry=STARTED_AT + timedelta(seconds=1))

    with owner_engine.connect() as holder, holder.begin():
        holder.execute(
            text("SELECT 1 FROM execution_outbox WHERE event_id = :id FOR UPDATE"),
            {"id": locked.event_id},
        )
        claim = _claim(sessions, T10, lock_timeout_ms=200, scan_limit=2)  # a locked hint fills one slot of the page

    assert str(claim.event_id) == free.event_id


def test_a_claim_takes_no_listing_job_or_attempt_lock(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)

    with owner_engine.connect() as holder, holder.begin():
        for table, key, value in (
            ("gpu_listings", "id", seeded.listing_id),
            ("jobs", "id", seeded.job_id),
            ("execution_attempts", "attempt_id", seeded.attempt_id),
        ):
            holder.execute(
                text(f"SELECT 1 FROM {table} WHERE {key} = :value FOR UPDATE"), {"value": value}
            )
        claim = _claim(sessions, T10, lock_timeout_ms=200)
        settled = _delivery(sessions, T11, lock_timeout_ms=200).settle(claim, Acknowledged())

    assert _updated(settled) == "ACKED"


def test_two_dispatchers_cannot_claim_the_same_row(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _seed(owner_engine)
    first, second = native(), native()
    pause = _Pause(first)

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(claimer(_delivery(first, T10)))
        try:
            assert pause.reached.wait(BARRIER_SECONDS)
            loser = claim_next(_delivery(second, T10, owner="manager-b", lock_timeout_ms=200))
        finally:
            pause.release.set()
        winner = running.result(BARRIER_SECONDS)

    assert loser is None
    assert winner is not None
    assert _row(owner_engine, seeded.event_id)["lease_owner"] == "manager-a"
    assert claim_next(_delivery(second, T10, owner="manager-b")) is None


# -- deadline and terminal suppression ---------------------------------------------------


@pytest.mark.parametrize("state", ["PENDING", "CLAIMED"])
@pytest.mark.parametrize(
    ("job_status", "at"),
    [("COMPLETED", T10), ("FAILED", T10), ("RUNNING", HARD_DEADLINE_AT)],
    ids=["completed", "failed", "at-hard-deadline"],
)
def test_work_that_may_no_longer_be_dispatched_is_exhausted_not_sent(
    owner_engine: Engine, sessions: sessionmaker[Session], state: str, job_status: str, at: datetime
) -> None:
    lease = (
        {
            "state": "CLAIMED",
            "lease_owner": "manager-z",
            "lease_until": STARTED_AT,
            "lease_version": 4,
        }
        if state == "CLAIMED"
        else {}
    )
    seeded = _seed(owner_engine, job_status=job_status, **lease)
    before = _row(owner_engine, seeded.event_id)
    execution = _execution(owner_engine, seeded)

    assert claim_next(_delivery(sessions, at)) is None

    assert _row(owner_engine, seeded.event_id) == before | {
        "state": "EXHAUSTED",
        "lease_owner": None,
        "lease_until": None,
        "updated_at": at,
    }
    assert _execution(owner_engine, seeded) == execution


def test_the_last_instant_before_the_hard_deadline_is_still_dispatched(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)

    assert claim_next(_delivery(sessions, HARD_DEADLINE_AT - MICROSECOND)) is not None


def test_suppressed_rows_are_bounded_by_the_scan_limit(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    dead = [
        _seed(owner_engine, job_status="COMPLETED", next_retry=STARTED_AT + timedelta(seconds=n))
        for n in range(2)
    ]
    live = _seed(owner_engine, next_retry=STARTED_AT + timedelta(seconds=5))

    assert claim_next(_delivery(sessions, T10, scan_limit=1)) is None
    assert [_row(owner_engine, item.event_id)["state"] for item in (*dead, live)] == [
        "EXHAUSTED",
        "PENDING",
        "PENDING",
    ]

    claim = _claim(sessions, T10, scan_limit=2)

    assert str(claim.event_id) == live.event_id
    assert _row(owner_engine, dead[1].event_id)["state"] == "EXHAUSTED"


# -- settlement --------------------------------------------------------------------------


def test_an_ack_records_delivery_and_terminalizes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    claimed = _row(owner_engine, seeded.event_id)
    execution = _execution(owner_engine, seeded)

    assert _updated(_delivery(sessions, T11).settle(claim, Acknowledged())) == "ACKED"

    assert _row(owner_engine, seeded.event_id) == claimed | {
        "state": "ACKED",
        "acked_at": T11,
        "lease_owner": None,
        "lease_until": None,
        "updated_at": T11,
    }
    assert _execution(owner_engine, seeded) == execution
    assert execution["job"][0].status == "RUNNING"
    assert execution["allocations"][0].state == "ACTIVE"


def test_an_expired_lease_nobody_took_over_can_still_ack(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    claim = _claim(sessions, T10)

    late = _delivery(sessions, T10 + LEASE + timedelta(seconds=5)).settle(claim, Acknowledged())

    assert _updated(late) == "ACKED"


_DECISIONS: list[SettlementDecision] = [
    Acknowledged(),
    RetryAfter(timedelta(seconds=2)),
    Exhausted(),
]


@pytest.mark.parametrize("decision", _DECISIONS, ids=["ack", "retry", "exhausted"])
@pytest.mark.parametrize("stale", ["takeover", "owner-only", "version-only"])
def test_a_stale_settlement_updates_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session], decision: SettlementDecision, stale: str
) -> None:
    seeded = _seed(owner_engine)
    first = _claim(sessions, T10)
    current = _claim(sessions, T10 + LEASE, owner="manager-b")
    token = {
        "takeover": first,
        "owner-only": replace(current, owner="manager-a"),
        "version-only": replace(current, lease_version=1),
    }[stale]
    replacement = _row(owner_engine, seeded.event_id)

    result = _delivery(sessions, T10 + LEASE + timedelta(seconds=1)).settle(token, decision)

    assert _stale(result)
    assert _row(owner_engine, seeded.event_id) == replacement


@pytest.mark.parametrize("decision", _DECISIONS, ids=["ack", "retry", "exhausted"])
def test_a_second_settlement_of_the_same_claim_is_inert(
    owner_engine: Engine, sessions: sessionmaker[Session], decision: SettlementDecision
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    assert _updated(_delivery(sessions, T11).settle(claim, decision))
    settled = _row(owner_engine, seeded.event_id)

    for repeat in _DECISIONS:
        assert _stale(_delivery(sessions, T11 + timedelta(seconds=1)).settle(claim, repeat))

    assert _row(owner_engine, seeded.event_id) == settled


def test_a_retry_reschedules_the_same_event_and_attempt(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    claimed = _row(owner_engine, seeded.event_id)
    execution = _execution(owner_engine, seeded)
    delay = timedelta(seconds=2)

    assert _updated(_delivery(sessions, T11).settle(claim, RetryAfter(delay))) == "PENDING"

    assert _row(owner_engine, seeded.event_id) == claimed | {
        "state": "PENDING",
        "delivery_attempts": 1,
        "next_retry_at": T11 + delay,
        "lease_owner": None,
        "lease_until": None,
        "updated_at": T11,
    }
    assert claim_next(_delivery(sessions, T11 + delay - MICROSECOND)) is None
    again = _claim(sessions, T11 + delay, owner="manager-b")
    assert (again.event_id, again.attempt_id) == (claim.event_id, claim.attempt_id)
    assert (again.lease_version, again.delivery_attempts) == (2, 1)
    assert again.payload_json == claim.payload_json
    assert _execution(owner_engine, seeded) == execution


@pytest.mark.parametrize(
    ("next_retry", "state"),
    [
        (HARD_DEADLINE_AT - MICROSECOND, "PENDING"),
        (HARD_DEADLINE_AT, "EXHAUSTED"),
        (HARD_DEADLINE_AT + timedelta(seconds=30), "EXHAUSTED"),
    ],
    ids=["before", "equal", "after"],
)
def test_no_retry_is_scheduled_at_or_beyond_the_hard_deadline(
    owner_engine: Engine, sessions: sessionmaker[Session], next_retry: datetime, state: str
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)

    result = _delivery(sessions, T11).settle(claim, RetryAfter(next_retry - T11))

    row = _row(owner_engine, seeded.event_id)
    assert _updated(result) == state
    assert (row["state"], row["delivery_attempts"], row["lease_owner"]) == (state, 1, None)
    assert row["next_retry_at"] == (next_retry if state == "PENDING" else STARTED_AT)


def test_a_retry_for_a_job_that_became_terminal_is_exhausted(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    with owner_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :id"
            ),
            {"id": seeded.job_id},
        )

    result = _delivery(sessions, T11).settle(claim, RetryAfter(timedelta(seconds=2)))

    assert _updated(result) == "EXHAUSTED"


def test_an_exhausted_settlement_clears_the_lease(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    claimed = _row(owner_engine, seeded.event_id)

    assert _updated(_delivery(sessions, T11).settle(claim, Exhausted())) == "EXHAUSTED"

    assert _row(owner_engine, seeded.event_id) == claimed | {
        "state": "EXHAUSTED",
        "delivery_attempts": 1,
        "lease_owner": None,
        "lease_until": None,
        "updated_at": T11,
    }


def test_a_paused_listing_retries_the_running_attempt_without_a_new_reservation(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    first = _claim(sessions, T10)
    with owner_engine.begin() as connection:
        connection.execute(
            text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
            {"id": seeded.listing_id},
        )
    execution = _execution(owner_engine, seeded)
    delivery = _delivery(sessions, T11)

    assert _updated(delivery.settle(first, RetryAfter(timedelta(seconds=2)))) == "PENDING"
    retried = _claim(sessions, T11 + timedelta(seconds=2))

    assert (retried.event_id, retried.attempt_id) == (first.event_id, first.attempt_id)
    assert retried.payload_json == first.payload_json
    assert _execution(owner_engine, seeded) == execution
    assert execution["listing"][0].status == "PAUSED"
    assert (
        len(execution["attempts"]) == len(execution["allocations"]) == len(execution["events"]) == 1
    )


def test_a_late_ack_after_the_deadline_records_delivery_and_nothing_else(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, HARD_DEADLINE_AT - MICROSECOND)
    execution = _execution(owner_engine, seeded)
    late = _delivery(sessions, HARD_DEADLINE_AT + timedelta(seconds=5))

    assert _updated(late.settle(claim, Acknowledged())) == "ACKED"
    assert _stale(late.settle(claim, Acknowledged()))
    assert claim_next(late) is None
    assert _row(owner_engine, seeded.event_id)["delivery_attempts"] == 0
    assert _execution(owner_engine, seeded) == execution


def test_every_resend_reproduces_the_same_ten_key_request_bytes(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    _seed(owner_engine)
    first_process, second_process = native(), native()
    first = _claim(first_process, T10)
    takeover = _claim(first_process, T10 + LEASE, owner="manager-b")
    at = T10 + LEASE + timedelta(seconds=1)
    delivery = _delivery(first_process, at, owner="manager-b")
    assert _updated(delivery.settle(takeover, RetryAfter(timedelta(seconds=2)))) == "PENDING"
    restarted = _claim(second_process, at + timedelta(seconds=2), owner="manager-c")

    claims = (first, takeover, restarted)

    assert len({_wire_bytes(claim) for claim in claims}) == 1
    assert len(first.payload()) == 10
    assert {(c.event_id, c.attempt_id, c.payload()["attempt_id"]) for c in claims} == {
        (first.event_id, first.attempt_id, str(first.attempt_id))
    }


@pytest.mark.parametrize(
    "decision",
    [Acknowledged(), RetryAfter(timedelta(seconds=2)), Exhausted()],
    ids=["ack", "retry", "exhausted"],
)
def test_a_claim_naming_another_attempt_writes_nothing_and_yields_no_outcome(
    owner_engine: Engine, sessions: sessionmaker[Session], decision: SettlementDecision
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    forged = replace(claim, attempt_id=uuid.uuid4())
    before = _row(owner_engine, seeded.event_id)
    delivery = _delivery(sessions, T11)
    consumed: list[Any] = []
    operation = settlement_operation(
        delivery, decide=lambda _claim, _status: decision, consume=consumed.append
    )

    with pytest.raises(ClaimIdentityMismatch) as caught:
        operation(forged, 202)

    assert (caught.value.event_id, caught.value.claimed_attempt_id) == (
        claim.event_id,
        forged.attempt_id,
    )
    assert caught.value.held_attempt_id == claim.attempt_id
    assert consumed == []
    assert _row(owner_engine, seeded.event_id) == before
    assert isinstance(delivery.settle(claim, decision), FencedUpdated)


def test_the_test_clock_travels_as_a_bound_parameter(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    event.listen(sessions.kw["bind"], "before_cursor_execute", record)
    try:
        claim = _claim(sessions, T10)
        assert _updated(_delivery(sessions, T11).settle(claim, Acknowledged())) == "ACKED"
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", record)

    assert any("execution_outbox" in statement for statement in statements)
    assert not [s for s in statements if str(T10.year) in s or "clock_timestamp" in s]


# -- races, clocks, locks and roles ------------------------------------------------------


def test_ack_committing_first_leaves_nothing_to_take_over(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _seed(owner_engine)
    a, b = native(), native()
    claim = _claim(a, T10)
    pause = _Pause(a)
    expired = T10 + LEASE

    with ThreadPoolExecutor(max_workers=1) as pool:
        acking = pool.submit(_delivery(a, expired).settle, claim, Acknowledged())
        try:
            assert pause.reached.wait(BARRIER_SECONDS)
            during = claim_next(_delivery(b, expired, owner="manager-b", lock_timeout_ms=200))
        finally:
            pause.release.set()
        assert _updated(acking.result(BARRIER_SECONDS)) == "ACKED"

    assert during is None
    assert claim_next(_delivery(b, expired, owner="manager-b")) is None
    assert _row(owner_engine, seeded.event_id)["state"] == "ACKED"


def test_a_takeover_committing_first_turns_the_waiting_ack_stale(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _seed(owner_engine)
    a, b = native(), native()
    claim = _claim(a, T10)
    pause = _Pause(b)
    expired = T10 + LEASE

    with ThreadPoolExecutor(max_workers=2) as pool:
        taking = pool.submit(claimer(_delivery(b, expired, owner="manager-b")))
        try:
            assert pause.reached.wait(BARRIER_SECONDS)
            acking = pool.submit(
                _delivery(a, expired, lock_timeout_ms=15_000).settle, claim, Acknowledged()
            )
            _wait_until_blocked(owner_engine)
        finally:
            pause.release.set()
        replacement = taking.result(BARRIER_SECONDS)
        assert _stale(acking.result(BARRIER_SECONDS))

    row = _row(owner_engine, seeded.event_id)
    assert replacement is not None
    assert (row["state"], row["lease_owner"], row["lease_version"]) == ("CLAIMED", "manager-b", 2)
    assert row["acked_at"] is None


def test_the_settlement_time_is_read_after_the_row_lock(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    with owner_engine.connect() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one().astimezone(UTC)
    live = {
        "started": now,
        "finish": now + timedelta(seconds=600),
        "hard": now + timedelta(seconds=720),
    }
    seeded = _seed(owner_engine, next_retry=now, attempt=live)
    delivery = _delivery(sessions, None, lock_timeout_ms=15_000)
    claim = claim_next(delivery)
    assert claim is not None
    assert claim.claimed_at == _row(owner_engine, seeded.event_id)["updated_at"]
    assert claim.lease_until == claim.claimed_at + LEASE

    with ThreadPoolExecutor(max_workers=1) as pool:
        with owner_engine.connect() as holder, holder.begin():
            holder.execute(
                text("SELECT 1 FROM execution_outbox WHERE event_id = :id FOR UPDATE"),
                {"id": seeded.event_id},
            )
            acking = pool.submit(delivery.settle, claim, Acknowledged())
            _wait_until_blocked(owner_engine)
            released_after = holder.execute(text("SELECT clock_timestamp()")).scalar_one()
        assert _updated(acking.result(BARRIER_SECONDS)) == "ACKED"

    assert _row(owner_engine, seeded.event_id)["acked_at"] > released_after


def test_a_settlement_lock_wait_times_out_and_changes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    before = _row(owner_engine, seeded.event_id)

    with owner_engine.connect() as holder, holder.begin():
        holder.execute(
            text("SELECT 1 FROM execution_outbox WHERE event_id = :id FOR UPDATE"),
            {"id": seeded.event_id},
        )
        with pytest.raises(DependencyUnavailable) as caught:
            _delivery(sessions, T11, lock_timeout_ms=200).settle(claim, Acknowledged())

    assert caught.value.sqlstate == "55P03"
    assert _row(owner_engine, seeded.event_id) == before


def test_the_api_login_cannot_claim_under_either_identity(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]]
) -> None:
    seeded = _seed(owner_engine)
    before = _row(owner_engine, seeded.event_id)
    api = native("gpm_api_app")

    with pytest.raises(DependencyUnavailable):
        claim_next(_delivery(api, T10))
    with pytest.raises(DependencyUnavailable) as caught:
        claim_next(_delivery(api, T10, identity=API_IDENTITY))

    assert caught.value.sqlstate == "42501"
    assert _row(owner_engine, seeded.event_id) == before


# -- unknown COMMIT ----------------------------------------------------------------------


def _fault_next_commit(sessions: sessionmaker[Session], *, durable: bool) -> Callable[[], None]:
    """Lose the answer to the next COMMIT, before or after the server made it durable."""
    armed: list[tuple[Any, Any]] = []

    def on_checkout(driver: Any, _record: Any, _proxy: Any) -> None:
        if armed:
            return
        commit = driver.commit

        def faulty() -> None:
            if durable:
                commit()
            raise psycopg.OperationalError("acknowledgement lost")

        driver.commit = faulty
        armed.append((driver, commit))

    event.listen(sessions.kw["bind"], "checkout", on_checkout)

    def restore() -> None:
        event.remove(sessions.kw["bind"], "checkout", on_checkout)
        for driver, commit in armed:
            driver.commit = commit

    return restore


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_claim_is_never_handed_out_and_recovers_through_the_lease(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]], durable: bool
) -> None:
    seeded = _seed(owner_engine)
    sessions = native()
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        with pytest.raises(ClaimCommitUnknown):
            claim_next(_delivery(sessions, T10))
    finally:
        restore()

    assert _row(owner_engine, seeded.event_id)["state"] == ("CLAIMED" if durable else "PENDING")
    if durable:
        assert claim_next(_delivery(sessions, T11)) is None
    recovered = _claim(sessions, T10 + LEASE)
    assert recovered.lease_version == (2 if durable else 1)


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_settlement_is_reported_and_not_repeated(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]], durable: bool
) -> None:
    seeded = _seed(owner_engine)
    sessions = native()
    claim = _claim(sessions, T10)
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        result = _delivery(sessions, T11).settle(claim, Acknowledged())
    finally:
        restore()

    assert isinstance(result, CommitOutcomeUnknown)
    assert result.request == SettlementRequest(
        claim.event_id, claim.attempt_id, "manager-a", 1, Acknowledged()
    )
    assert result.intended == IntendedWrite("ACKED", T11, None)
    assert _row(owner_engine, seeded.event_id)["state"] == ("ACKED" if durable else "CLAIMED")


# -- the accepted port -------------------------------------------------------------------


def test_the_coordinator_dispatches_with_no_open_transaction_or_row_lock(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    from types import SimpleNamespace

    from test_manager_resource_admission import _admission, _budget

    seeded = _seed(owner_engine)
    delivery = _delivery(sessions, T10)
    observed: list[tuple[int, str]] = []
    completions: list[Any] = []

    consumed: list[Any] = []
    settle = reported_settlement_operation(
        delivery, decide=lambda _claim, _status: Acknowledged(), consume=consumed.append
    )

    async def run() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        adapter = OutboxExecutorAdapter(
            resource_admission=admission,
            on_outcome=completions.append,
        )

        async def dispatch(claim: FencedClaim) -> int:
            snapshot = admission.snapshot()
            assert snapshot.used.database_connections == 0
            assert snapshot.db_ownership_complete
            assert snapshot.outcome_delivery_complete
            with owner_engine.connect() as connection, connection.begin():
                state = connection.execute(
                    text("SELECT state FROM execution_outbox WHERE event_id = :id FOR UPDATE NOWAIT"),
                    {"id": claim.event_id},
                ).scalar_one()
            observed.append((sessions.kw["bind"].pool.checkedout(), state))
            return 202

        claim_owner = ManagerOutboxClaimOwner(
            operations=adapter.wrap_fenced_delivery(delivery),
            max_candidates_per_cycle=1,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: 10.0,
        )
        context = SimpleNamespace(
            group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
            claims_allowed=True,
            stop_event=asyncio.Event(),
        )
        try:
            coordinator = OutboxDispatchCoordinator(
                claim_for_context=claim_owner.claim_one,
                dispatch=dispatch,
                settle=adapter.wrap_settlement(settle),
            )
            await coordinator.run_once(context)
            await coordinator.run_once(context)
            snapshot = await admission.drain()
            assert snapshot.accepted_operations == 4
            assert snapshot.completed_operations == 4
            assert snapshot.outcome_deliveries == 4
            assert snapshot.worker_idle
            assert snapshot.db_ownership_complete
            assert snapshot.outcome_delivery_complete
            assert snapshot.registry_complete
            assert snapshot.used.executor_slots == 0
            assert snapshot.used.database_connections == 0
            assert snapshot.used.outstanding_operations == 0
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()

    asyncio.run(run())

    assert observed == [(0, "CLAIMED")]
    assert [_updated(outcome) for outcome in consumed] == ["ACKED"]
    assert _row(owner_engine, seeded.event_id)["state"] == "ACKED"
    assert len(completions) == 4
    assert all(completion.operation.lane.value == "outbox" for completion in completions)
