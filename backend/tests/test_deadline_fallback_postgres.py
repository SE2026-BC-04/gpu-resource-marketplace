"""Native ``gpm_manager_app`` proofs for TV2-P2B-15 on a disposable PostgreSQL 16 cluster at R2.

``P2B-DRT-21`` and the fallback parts of ``-50`` and ``-55``: ``TX-DEADLINE-FALLBACK`` and the read-only
``reconcile_settlement``. Graphs are seeded by the test-cluster owner; the port under test only ever logs in
as the native Manager role with the R2 grants. Finalization and ingress are stood in for by owner
transactions that follow the Listing then Job lock order, so nothing here proves those ports.

Nothing here selects the Gate B restart rule: no test re-drives after ``NotSettled``.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.repositories.deadline_fallback import (
    AlreadyTerminalNoop,
    CommitOutcomeUnknown,
    ContinueCandidateScan,
    FallbackExpectation,
    FallbackRolledBack,
    FinalizeExpectation,
    GraphClass,
    NotSettled,
    NotYetDue,
    PendingCursor,
    PostgresDeadlineSettlement,
    RejectExpectation,
    Settled,
    SettledOther,
    SettlementInvariantBroken,
    SettlementUnknown,
    SystemFaultFinalized,
)
from gpu_marketplace.repositories.finalization_contract import (
    FenceAcknowledged,
    IntentOpened,
    NoEffectClosed,
    SettlementKind,
)
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    Cleanup,
    DependencyUnavailable,
    PostgresUnitOfWork,
)
from phase2_pg_support import (
    ENVELOPE,
    Phase1Seed,
    insert_allocation,
    insert_attempt,
    insert_contribution,
    insert_outbox,
    insert_signed,
    inbox_params,
    seed_phase1,
)
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from test_finalization_repository_support import build_port
from test_schema_constraints import new_id

_WAIT = 15.0  # a missed barrier fails the test instead of hanging the suite
_INBOX_AT = (
    "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
    "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at, state, rejection_code, processed_at) "
    "VALUES (:id, :result, :claimed_job, :claimed_attempt, :bound_job, :bound_attempt, :raw, :sha, :received, "
    ":state, :code, :processed)"
)
_TABLES = (
    "gpu_listings",
    "jobs",
    "execution_attempts",
    "allocations",
    "execution_outbox",
    "result_inbox",
    "signed_results",
    "job_reputation_contributions",
    "worker_reputation_aggregates",
    "audit_events",
)
_SLOT = [
    f"settlement_{name}"
    for name in (
        "state version operation_id kind inbox_id result_id rejection_code opened_at owner_instance "
        "unresolved_reason closed_as closed_xid recovery_log"
    ).split()
]
_OPERATION = uuid.UUID(int=0x2B15)


@dataclass(frozen=True)
class Due:
    """One RUNNING Job holding one GPU of a Listing that has two allocated."""

    seed: Phase1Seed
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    deadline: datetime


def _due(owner: Engine, *, deadline_in: timedelta = timedelta(seconds=-5), allocated: int = 2) -> Due:
    with owner.begin() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        hard = now + deadline_in
        finish = hard - timedelta(seconds=120)
        started = finish - timedelta(seconds=60)
        seed = seed_phase1(connection)
        attempt = insert_attempt(connection, seed.job_id, started=started, finish=finish, hard=hard)
        insert_allocation(connection, seed.job_id, seed.listing_id, allocated=started)
        insert_outbox(connection, seed, attempt)
        connection.execute(
            text("UPDATE gpu_listings SET allocated_gpu_count = :n WHERE id = :id"),
            {"n": allocated, "id": seed.listing_id},
        )
    return Due(seed, uuid.UUID(seed.job_id), uuid.UUID(attempt), hard)


def _receipt(
    connection: Connection,
    due: Due,
    *,
    received: datetime,
    state: str = "PENDING",
    code: str | None = None,
    **overrides: object,
) -> tuple[uuid.UUID, uuid.UUID]:
    params = inbox_params(str(due.job_id), str(due.attempt_id), state=state, code=code, **overrides)
    params["received"] = received
    params["processed"] = None if state == "PENDING" else received
    connection.execute(text(_INBOX_AT), params)
    return uuid.UUID(str(params["id"])), params["result"] and uuid.UUID(str(params["result"]))


def _on_time(due: Due, before: timedelta = timedelta(seconds=30)) -> datetime:
    return due.deadline - before


def _finalize_as_owner(connection: Connection, due: Due) -> tuple[uuid.UUID, uuid.UUID]:
    """A stand-in for ``TX-FINALIZE`` (a SUCCESS settlement) under the Listing then Job locks."""
    _lock(connection, due)
    inbox, result = _receipt(connection, due, received=_on_time(due), state="ACCEPTED")
    insert_signed(connection, due.seed, str(due.attempt_id), result=str(result), raw=ENVELOPE)
    insert_contribution(connection, due.seed)
    connection.execute(
        text("UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :id"),
        {"id": due.job_id},
    )
    connection.execute(
        text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :id"),
        {"id": due.job_id},
    )
    connection.execute(
        text("UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count - 1 WHERE id = :id"),
        {"id": due.seed.listing_id},
    )
    return inbox, result


def _lock(connection: Connection, due: Due) -> None:
    connection.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"), {"id": due.seed.listing_id})
    connection.execute(text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"), {"id": due.job_id})


def _snapshot(owner: Engine) -> dict[str, list[str]]:
    """Every row of every table the settlement could touch, as text."""
    with owner.connect() as connection:
        return {
            table: sorted(
                connection.execute(  # noqa: S608
                    text(f"SELECT (to_jsonb(t) - CAST(:slot AS text[]))::text FROM {table} t"), {"slot": _SLOT}
                ).scalars()
            )
            for table in _TABLES
        }


def _facts(owner: Engine, due: Due) -> dict[str, Any]:
    with owner.connect() as connection:
        return dict(
            connection.execute(
                text(
                    "SELECT j.status, j.failure_reason, j.terminal_at, al.state AS allocation, al.released_at, "
                    "l.allocated_gpu_count AS allocated, "
                    "(SELECT count(*) FROM signed_results s WHERE s.job_id = j.id) AS signed, "
                    "(SELECT count(*) FROM job_reputation_contributions c WHERE c.job_id = j.id) AS contributions, "
                    "(SELECT count(*) FROM worker_reputation_aggregates w WHERE w.worker_id = j.worker_id) AS aggregates "
                    "FROM jobs j JOIN allocations al ON al.job_id = j.id JOIN gpu_listings l ON l.id = j.listing_id "
                    "WHERE j.id = :id"
                ),
                {"id": due.job_id},
            ).mappings().one()
        )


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


def _port(
    sessions: Any,
    *,
    lock_timeout_ms: int = 10_000,
    clock: datetime | None = None,
    opener: Any = None,
    owner_instance: uuid.UUID | None = None,
) -> Fenced:
    """``opener`` runs ``T1`` and the acknowledgement when ``sessions`` is built to fail the ``T2`` COMMIT."""
    instance = owner_instance or uuid.uuid4()
    extra = {} if clock is None else {"clock_sql": f"CAST('{clock.isoformat()}' AS timestamptz)"}
    settlement = PostgresDeadlineSettlement(
        sessions, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=15_000, owner_instance=instance, **extra
    )
    unit = PostgresUnitOfWork(
        opener or sessions, identity=MANAGER_IDENTITY, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=15_000
    )
    return Fenced(settlement, build_port(unit, owner_instance=instance), instance)


class Fenced:
    """One conforming process: ``T1``, ``T2`` and, after a closure without effect, its acknowledgement."""

    def __init__(self, settlement: PostgresDeadlineSettlement, repository: Any, instance: uuid.UUID) -> None:
        self.settlement = settlement
        self.repository = repository
        self.instance = instance

    def open(self, job_id: uuid.UUID) -> Any:
        first = self.repository.open_intent(job_id, SettlementKind.FALLBACK, uuid.uuid4())
        assert type(first) is IntentOpened, first
        return first.intent

    def deadline_fallback(self, job_id: uuid.UUID, *, report: Any = None) -> Any:
        first = self.repository.open_intent(job_id, SettlementKind.FALLBACK, uuid.uuid4())
        if type(first) is not IntentOpened:
            return first
        outcome = self.settlement.deadline_fallback(job_id, first.intent, report=report)
        if type(outcome) is not NoEffectClosed:
            return outcome
        assert type(self.repository.acknowledge(outcome.closure)) is FenceAcknowledged
        return outcome.outcome

    def reconcile_settlement(self, expected: Any, *, report: Any = None) -> Any:
        """The graph answer alone; the slot action has its own tests."""
        return self.settlement.reconcile_settlement(expected, report=report).answer


def _fallback(job_id: uuid.UUID, attempt_id: uuid.UUID) -> FallbackExpectation:
    return FallbackExpectation(job_id, attempt_id, _OPERATION, 1)


def _finalized(job_id: uuid.UUID, attempt_id: uuid.UUID, inbox: uuid.UUID, result: uuid.UUID) -> FinalizeExpectation:
    return FinalizeExpectation(job_id, attempt_id, inbox, result, _OPERATION, 1)


def _rejected(
    job_id: uuid.UUID, attempt_id: uuid.UUID, inbox: uuid.UUID, result: uuid.UUID, code: str
) -> RejectExpectation:
    return RejectExpectation(job_id, attempt_id, inbox, result, code, _OPERATION, 1)


@pytest.fixture
def manager(native: dict[str, sessionmaker[Session]]) -> sessionmaker[Session]:
    return native["gpm_manager_app"]


# -- TX-DEADLINE-FALLBACK -------------------------------------------------------------


def test_a_due_job_without_any_receipt_becomes_one_system_fault(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    before = _snapshot(owner)

    outcome = _port(manager).deadline_fallback(due.job_id)

    after = _facts(owner, due)
    assert outcome == SystemFaultFinalized(
        due.job_id, due.attempt_id, after["terminal_at"], had_rejected_receipt=False, cleanup=Cleanup.CLEAN
    )
    assert (after["status"], after["failure_reason"], after["allocation"], after["allocated"]) == (
        "FAILED", "SYSTEM_FAULT", "RELEASED", 1,
    )
    assert after["released_at"] == after["terminal_at"] >= due.deadline
    assert (after["signed"], after["contributions"], after["aggregates"]) == (0, 0, 0)
    changed = {table for table, rows in _snapshot(owner).items() if rows != before[table]}
    assert changed == {"gpu_listings", "jobs", "allocations"}


def test_definitively_rejected_receipts_are_told_apart_from_a_missing_one(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        _receipt(connection, due, received=_on_time(due), state="REJECTED", code="INVALID_SIGNATURE")
    inbox = _snapshot(owner)["result_inbox"]

    outcome = _port(manager).deadline_fallback(due.job_id)

    assert isinstance(outcome, SystemFaultFinalized) and outcome.had_rejected_receipt
    assert _snapshot(owner)["result_inbox"] == inbox
    assert _facts(owner, due)["contributions"] == 0


def test_a_committed_on_time_pending_receipt_blocks_fallback_with_no_write(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        _receipt(connection, due, received=_on_time(due, timedelta(seconds=10)))
        earliest, _ = _receipt(connection, due, received=due.deadline - timedelta(seconds=20))
        _receipt(connection, due, received=_on_time(due, timedelta(seconds=40)), state="REJECTED", code="UNKNOWN_KEY")
    before = _snapshot(owner)

    outcome = _port(manager).deadline_fallback(due.job_id)

    assert outcome == ContinueCandidateScan(due.job_id, PendingCursor(due.deadline - timedelta(seconds=20), earliest))
    assert _snapshot(owner) == before


@pytest.mark.parametrize(
    ("offset", "blocks"),
    [(timedelta(microseconds=-1), True), (timedelta(0), False), (timedelta(microseconds=1), False)],
    ids=["deadline-1us", "deadline", "deadline+1us"],
)
def test_only_a_receipt_stored_before_the_hard_deadline_blocks(
    owner: Engine, manager: sessionmaker[Session], offset: timedelta, blocks: bool
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        _receipt(connection, due, received=due.deadline + offset)
    inbox = _snapshot(owner)["result_inbox"]

    outcome = _port(manager).deadline_fallback(due.job_id)

    assert isinstance(outcome, ContinueCandidateScan if blocks else SystemFaultFinalized)
    assert _snapshot(owner)["result_inbox"] == inbox


@pytest.mark.parametrize(
    ("offset", "due_now"),
    [(timedelta(microseconds=-1), False), (timedelta(0), True)],
    ids=["deadline-1us", "deadline"],
)
def test_the_job_is_due_exactly_at_the_hard_deadline(
    owner: Engine, manager: sessionmaker[Session], offset: timedelta, due_now: bool
) -> None:
    due = _due(owner, deadline_in=timedelta(hours=1))

    outcome = _port(manager, clock=due.deadline + offset).deadline_fallback(due.job_id)

    if due_now:
        assert isinstance(outcome, SystemFaultFinalized) and outcome.terminal_at == due.deadline
    else:
        assert outcome == NotYetDue(due.job_id, due.deadline)


def test_the_default_clock_is_the_database_clock(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner, deadline_in=timedelta(hours=1))
    before = _snapshot(owner)

    assert _port(manager).deadline_fallback(due.job_id) == NotYetDue(due.job_id, due.deadline)
    assert _snapshot(owner) == before


def test_a_second_fallback_and_a_finalized_job_are_no_ops(owner: Engine, manager: sessionmaker[Session]) -> None:
    fallen = _due(owner)
    won = _due(owner)
    with owner.begin() as connection:
        _finalize_as_owner(connection, won)
    port = _port(manager)
    assert isinstance(port.deadline_fallback(fallen.job_id), SystemFaultFinalized)
    before = _snapshot(owner)

    assert port.deadline_fallback(fallen.job_id) == AlreadyTerminalNoop(fallen.job_id)
    assert port.deadline_fallback(won.job_id) == AlreadyTerminalNoop(won.job_id)
    assert _snapshot(owner) == before


def _blocked_on_lock(owner: Engine, count: int) -> None:
    """Wait until ``count`` Manager backends are really waiting for a lock."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE usename = 'gpm_manager_app' AND wait_event_type = 'Lock'"
    )
    with owner.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        deadline = connection.execute(text("SELECT clock_timestamp() + interval '10 seconds'")).scalar_one()
        while connection.execute(query).scalar_one() < count:
            assert connection.execute(text("SELECT clock_timestamp()")).scalar_one() < deadline, "no lock waiter"
            connection.execute(text("SELECT pg_sleep(0.02)"))


def _in_thread(call: Callable[[], Any]) -> Callable[[], Any]:
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["value"] = call()
        except BaseException as error:  # noqa: BLE001 - re-raised by the joiner
            box["error"] = error

    thread = threading.Thread(target=run)
    thread.start()

    def join() -> Any:
        thread.join(_WAIT)
        assert not thread.is_alive(), "worker did not finish"
        if "error" in box:
            raise box["error"]
        return box["value"]

    return join


def test_two_concurrent_fallbacks_release_the_gpu_once(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner)
    port = _port(manager)

    with owner.connect() as holder:
        with holder.begin():
            _lock(holder, due)
            first = _in_thread(lambda: port.deadline_fallback(due.job_id))
            second = _in_thread(lambda: port.deadline_fallback(due.job_id))
            _blocked_on_lock(owner, 2)
    outcomes = [first(), second()]

    names = sorted(type(outcome).__name__ for outcome in outcomes)
    assert names[1] == "SystemFaultFinalized" and names[0] in ("AlreadyTerminalNoop", "FenceHeld")
    assert _facts(owner, due)["allocated"] == 1


def test_a_finalization_holding_the_locks_is_never_overwritten(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)

    with owner.connect() as holder:
        with holder.begin():
            _finalize_as_owner(holder, due)
            fallback = _in_thread(lambda: _port(manager).deadline_fallback(due.job_id))
            _blocked_on_lock(owner, 1)
    outcome = fallback()

    after = _facts(owner, due)
    assert outcome == AlreadyTerminalNoop(due.job_id)
    assert (after["status"], after["failure_reason"], after["allocated"]) == ("COMPLETED", None, 1)
    assert (after["signed"], after["contributions"]) == (1, 1)


def test_an_ingress_commit_that_held_the_job_lock_is_seen(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner)

    with owner.connect() as holder:
        with holder.begin():
            _lock(holder, due)
            inbox, _ = _receipt(holder, due, received=_on_time(due))
            fallback = _in_thread(lambda: _port(manager).deadline_fallback(due.job_id))
            _blocked_on_lock(owner, 1)
    outcome = fallback()

    assert outcome == ContinueCandidateScan(due.job_id, PendingCursor(_on_time(due), inbox))
    assert _facts(owner, due)["status"] == "RUNNING"


@pytest.mark.parametrize("table", ["gpu_listings", "jobs"])
def test_a_busy_lock_is_a_transient_with_no_write(owner: Engine, manager: sessionmaker[Session], table: str) -> None:
    due = _due(owner)
    key = due.seed.listing_id if table == "gpu_listings" else due.job_id
    before = _snapshot(owner)

    with owner.connect() as holder, holder.begin():
        holder.execute(text(f"SELECT id FROM {table} WHERE id = :id FOR UPDATE"), {"id": key})  # noqa: S608
        with pytest.raises(DependencyUnavailable) as caught:
            _port(manager, lock_timeout_ms=200).deadline_fallback(due.job_id)

    assert caught.value.sqlstate == "55P03"
    assert _snapshot(owner) == before


def _broken(owner: Engine, due: Due, case: str) -> None:
    with owner.begin() as connection:
        if case == "running-with-accepted":
            _receipt(connection, due, received=_on_time(due), state="ACCEPTED")
        elif case == "running-with-signed":
            insert_signed(connection, due.seed, str(due.attempt_id))
        elif case == "running-with-contribution":
            insert_contribution(connection, due.seed)
        elif case == "running-housekeeping-rejection":
            _receipt(connection, due, received=_on_time(due), state="REJECTED", code="NOT_SELECTED")
        elif case == "pending-without-result-id":
            _receipt(connection, due, received=_on_time(due), result=None)
        elif case == "rejected-without-result-id":
            _receipt(connection, due, received=_on_time(due), state="REJECTED", code="CONTEXT_MISMATCH", result=None)
        elif case == "allocation-released":
            connection.execute(
                text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :id"),
                {"id": due.job_id},
            )
        elif case == "allocation-missing":
            connection.execute(text("DELETE FROM allocations WHERE job_id = :id"), {"id": due.job_id})
        else:
            raise AssertionError(case)


BROKEN = (
    "running-with-accepted",
    "running-with-signed",
    "running-with-contribution",
    "running-housekeeping-rejection",
    "pending-without-result-id",
    "rejected-without-result-id",
    "allocation-released",
    "allocation-missing",
)


@pytest.mark.parametrize("case", BROKEN)
def test_a_contradictory_graph_fails_closed(owner: Engine, manager: sessionmaker[Session], case: str) -> None:
    due = _due(owner)
    port = _port(manager)
    intent = port.open(due.job_id)
    _broken(owner, due, case)
    before = _snapshot(owner)

    with pytest.raises(SettlementInvariantBroken) as caught:
        port.settlement.deadline_fallback(due.job_id, intent)

    assert (caught.value.job_id, caught.value.reason) == (due.job_id, "GRAPH_INVALID")
    assert port.reconcile_settlement(_fallback(due.job_id, due.attempt_id)) == SettlementUnknown(
        GraphClass.INVALID
    )
    assert _snapshot(owner) == before


def test_a_counter_that_cannot_cover_the_release_fails_closed(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner, allocated=0)
    before = _snapshot(owner)

    with pytest.raises(SettlementInvariantBroken) as caught:
        _port(manager).deadline_fallback(due.job_id)

    assert caught.value.reason == "COUNTER_MISMATCH"
    assert _snapshot(owner) == before


def _broken_terminal(owner: Engine, due: Due, case: str) -> None:
    status, reason = ("COMPLETED", None) if case == "completed-without-evidence" else ("FAILED", "SYSTEM_FAULT")
    with owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE jobs SET status = :status, failure_reason = :reason, terminal_at = clock_timestamp() "
                "WHERE id = :id"
            ),
            {"status": status, "reason": reason, "id": due.job_id},
        )
        if case == "allocation-missing":
            connection.execute(text("DELETE FROM allocations WHERE job_id = :id"), {"id": due.job_id})
        elif case != "allocation-still-active":
            connection.execute(
                text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :id"),
                {"id": due.job_id},
            )
        if case == "system-fault-with-contribution":
            insert_contribution(connection, due.seed)


@pytest.mark.parametrize(
    "case",
    ["completed-without-evidence", "allocation-still-active", "allocation-missing", "system-fault-with-contribution"],
)
def test_a_contradictory_terminal_graph_is_never_a_silent_no_op(
    owner: Engine, manager: sessionmaker[Session], case: str
) -> None:
    """``DEC-P2B-GATE-A-SCOPED-01`` IF-6."""
    due = _due(owner)
    _broken_terminal(owner, due, case)
    before = _snapshot(owner)

    with pytest.raises(SettlementInvariantBroken) as caught:
        _port(manager).deadline_fallback(due.job_id)

    assert (caught.value.job_id, caught.value.reason) == (due.job_id, "TERMINAL_GRAPH_INVALID")
    assert _snapshot(owner) == before


@pytest.mark.parametrize("case", ["attempt", "released-allocation"])
def test_a_cancelled_job_that_holds_an_execution_graph_fails_closed(
    owner: Engine, manager: sessionmaker[Session], case: str
) -> None:
    """``DEC-P2B-BATCH-CLOSEOUT-02`` C2: ``CANCELLED`` only follows ``QUEUED``."""
    with owner.begin() as connection:
        seed = seed_phase1(connection, status="QUEUED")
        if case == "attempt":
            insert_attempt(connection, seed.job_id)
        else:
            insert_allocation(connection, seed.job_id, seed.listing_id)
            connection.execute(
                text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :id"),
                {"id": seed.job_id},
            )
        connection.execute(
            text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": seed.job_id},
        )
    before = _snapshot(owner)

    with pytest.raises(SettlementInvariantBroken) as caught:
        _port(manager).deadline_fallback(uuid.UUID(seed.job_id))

    assert caught.value.reason == "TERMINAL_GRAPH_INVALID"
    assert _snapshot(owner) == before


def test_an_accepted_row_that_is_not_the_signed_bytes_is_never_a_finalized_graph(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        raw = b'{"other":"bytes"}'
        _, result = _receipt(
            connection, due, received=_on_time(due), state="ACCEPTED", raw=raw, sha=hashlib.sha256(raw).digest()
        )
        insert_signed(connection, due.seed, str(due.attempt_id), result=str(result), raw=ENVELOPE)
        insert_contribution(connection, due.seed)
        connection.execute(
            text("UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": due.job_id},
        )
        connection.execute(
            text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :id"),
            {"id": due.job_id},
        )
    port = _port(manager)

    assert port.reconcile_settlement(_fallback(due.job_id, due.attempt_id)) == SettlementUnknown(
        GraphClass.INVALID
    )
    with pytest.raises(SettlementInvariantBroken) as caught:
        port.deadline_fallback(due.job_id)
    assert caught.value.reason == "TERMINAL_GRAPH_INVALID"


@pytest.mark.parametrize("case", ["settled", "not-due", "invariant"])
def test_each_operation_publishes_its_one_cleanup_report(
    owner: Engine, manager: sessionmaker[Session], case: str
) -> None:
    """``DEC-P2A-DB-OWNERSHIP-01``: the owner's one-shot sink is forwarded to the unit of work."""
    due = _due(owner, deadline_in=timedelta(hours=1) if case == "not-due" else timedelta(seconds=-5),
               allocated=0 if case == "invariant" else 2)
    reports: list[UowCleanupReport] = []
    port = _port(manager)

    if case == "invariant":
        with pytest.raises(SettlementInvariantBroken):
            port.deadline_fallback(due.job_id, report=reports.append)
    else:
        port.deadline_fallback(due.job_id, report=reports.append)

    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN]
    port.reconcile_settlement(_fallback(due.job_id, due.attempt_id), report=reports.append)
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN] * 2


def test_an_unknown_commit_still_publishes_its_report(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner)
    reports: list[UowCleanupReport] = []

    with pytest.raises(CommitOutcomeUnknown):
        _port(_losing_the_ack(manager, durable=True), opener=manager).deadline_fallback(
            due.job_id, report=reports.append
        )

    assert len(reports) == 1


def test_a_cancelled_job_that_never_ran_is_a_no_op(owner: Engine, manager: sessionmaker[Session]) -> None:
    with owner.begin() as connection:
        job_id = uuid.UUID(seed_phase1(connection, status="QUEUED").job_id)
        connection.execute(
            text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": job_id},
        )
    before = _snapshot(owner)

    assert _port(manager).deadline_fallback(job_id) == AlreadyTerminalNoop(job_id)
    assert _snapshot(owner) == before


@pytest.mark.parametrize(("state", "code"), [("ACCEPTED", None), ("REJECTED", "INVALID_SIGNATURE")])
def test_an_unbound_settled_row_that_claims_the_job_is_not_attributed_to_it(
    owner: Engine, manager: sessionmaker[Session], state: str, code: str | None
) -> None:
    """``DEC-P2B-GATE-B-DIRECTION-01`` IF-4: only the trusted ``bound_job_id`` attributes a row."""
    due = _due(owner)
    with owner.begin() as connection:
        inbox, result = _receipt(
            connection, due, received=_on_time(due), state=state, code=code, bound_job=None, bound_attempt=None
        )
    port = _port(manager)

    expected = _rejected(due.job_id, due.attempt_id, inbox, result, "INVALID_SIGNATURE")
    assert port.reconcile_settlement(expected) == SettlementUnknown(GraphClass.RUNNING)
    outcome = port.deadline_fallback(due.job_id)

    assert isinstance(outcome, SystemFaultFinalized) and not outcome.had_rejected_receipt
    assert port.reconcile_settlement(expected) == SettlementUnknown(GraphClass.FALLBACK)


@pytest.mark.parametrize(("case", "reason"), [("unknown", "JOB_NOT_FOUND"), ("queued", "JOB_NOT_ALLOCATED")])
def test_a_job_that_was_never_allocated_is_a_caller_fault(
    owner: Engine, manager: sessionmaker[Session], case: str, reason: str
) -> None:
    job_id = uuid.UUID(new_id())
    if case == "queued":
        with owner.begin() as connection:
            job_id = uuid.UUID(seed_phase1(connection, status="QUEUED").job_id)

    with pytest.raises(SettlementInvariantBroken) as caught:
        _port(manager).deadline_fallback(job_id)

    assert caught.value.reason == reason


@pytest.mark.parametrize("table", ["gpu_listings", "jobs", "allocations"])
def test_a_failure_in_any_write_leaves_nothing_behind(
    owner: Engine, manager: sessionmaker[Session], table: str
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        connection.execute(
            text("CREATE FUNCTION fn_p2b15_fail() RETURNS trigger LANGUAGE plpgsql AS "
                 "$$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '23514'; END $$")
        )
        connection.execute(
            text(f"CREATE TRIGGER trg_p2b15_fail AFTER UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION fn_p2b15_fail()")
        )
    before = _snapshot(owner)

    with pytest.raises(DependencyUnavailable) as caught:
        _port(manager).deadline_fallback(due.job_id)

    assert caught.value.sqlstate == "23514"
    assert _snapshot(owner) == before


def test_a_failure_postgresql_reports_at_commit_is_a_definite_rollback(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        connection.execute(
            text("CREATE FUNCTION fn_p2b15_defer() RETURNS trigger LANGUAGE plpgsql AS "
                 "$$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '40001'; END $$")
        )
        connection.execute(
            text("CREATE CONSTRAINT TRIGGER trg_p2b15_defer AFTER UPDATE ON jobs DEFERRABLE INITIALLY DEFERRED "
                 "FOR EACH ROW EXECUTE FUNCTION fn_p2b15_defer()")
        )
    before = _snapshot(owner)

    outcome = _port(manager).deadline_fallback(due.job_id)

    assert outcome == FallbackRolledBack(due.job_id, due.attempt_id, "40001", Cleanup.CLEAN)
    assert _snapshot(owner) == before


def _losing_the_ack(sessions: sessionmaker[Session], *, durable: bool) -> Callable[[], Session]:
    """Sessions whose COMMIT answer is lost, after or instead of the real COMMIT."""

    class LostAck(Session):
        def commit(self) -> None:
            if durable:
                super().commit()
            raise OperationalError(None, None, ConnectionError("lost"))

    return sessionmaker(sessions.kw["bind"], class_=LostAck)


@pytest.mark.parametrize(("durable", "answer"), [(True, Settled), (False, NotSettled)], ids=["committed", "lost"])
def test_an_unknown_commit_is_raised_and_reconciled_from_the_database(
    owner: Engine, manager: sessionmaker[Session], durable: bool, answer: type
) -> None:
    due = _due(owner)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        _port(_losing_the_ack(manager, durable=durable), opener=manager).deadline_fallback(due.job_id)

    expected = caught.value.expected
    assert (type(expected), expected.job_id, expected.attempt_id) == (
        FallbackExpectation, due.job_id, due.attempt_id,
    )
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    after = _snapshot(owner)
    graph = GraphClass.FALLBACK if durable else GraphClass.RUNNING
    assert _port(manager).reconcile_settlement(caught.value.expected) == answer(graph)
    assert _snapshot(owner) == after
    assert _facts(owner, due)["allocated"] == (1 if durable else 2)


def test_a_backend_killed_at_commit_is_unknown_and_changes_nothing(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    before = _snapshot(owner)

    def kill(session: Session) -> None:
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        with owner.begin() as connection:
            assert connection.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}).scalar_one()

    sessions = sessionmaker(manager.kw["bind"])
    event.listen(sessions, "before_commit", kill)

    with pytest.raises(CommitOutcomeUnknown):
        _port(sessions, opener=manager).deadline_fallback(due.job_id)

    assert _snapshot(owner) == before


@pytest.mark.parametrize("login", ["gpm_api_app", "owner"])
def test_only_the_native_manager_login_may_settle(
    owner: Engine, native: dict[str, sessionmaker[Session]], login: str
) -> None:
    due = _due(owner)
    sessions = sessionmaker(owner) if login == "owner" else native[login]
    before = _snapshot(owner)

    with pytest.raises(DependencyUnavailable):
        _port(sessions).deadline_fallback(due.job_id)
    with pytest.raises(DependencyUnavailable):
        _port(sessions).reconcile_settlement(_fallback(due.job_id, due.attempt_id))

    assert _snapshot(owner) == before


# -- reconcile_settlement -------------------------------------------------------------


def test_a_running_job_without_a_receipt_is_not_settled(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner)

    answer = _port(manager).reconcile_settlement(_fallback(due.job_id, due.attempt_id))

    assert answer == NotSettled(GraphClass.RUNNING)


def test_a_finalized_graph_answers_each_kind(owner: Engine, manager: sessionmaker[Session]) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        loser, loser_result = _receipt(connection, due, received=_on_time(due, timedelta(seconds=10)))
        winner, result = _finalize_as_owner(connection, due)
    port = _port(manager)
    before = _snapshot(owner)

    def finalize(inbox: uuid.UUID, result_id: uuid.UUID) -> Any:
        return port.reconcile_settlement(_finalized(due.job_id, due.attempt_id, inbox, result_id))

    def reject(inbox: uuid.UUID, result_id: uuid.UUID) -> Any:
        expected = _rejected(due.job_id, due.attempt_id, inbox, result_id, "INVALID_SIGNATURE")
        return port.reconcile_settlement(expected)

    assert port.reconcile_settlement(_fallback(due.job_id, due.attempt_id)) == SettledOther(
        GraphClass.FINALIZED
    )
    assert finalize(winner, result) == Settled(GraphClass.FINALIZED)
    assert finalize(loser, loser_result) == SettledOther(GraphClass.FINALIZED)
    assert reject(loser, loser_result) == SettledOther(GraphClass.FINALIZED)
    assert reject(winner, result) == SettlementUnknown(GraphClass.FINALIZED)
    assert finalize(winner, loser_result) == SettlementUnknown(GraphClass.FINALIZED)
    assert finalize(uuid.uuid4(), result) == SettlementUnknown(GraphClass.FINALIZED)
    assert _snapshot(owner) == before


def test_a_definitive_rejection_is_settled_only_with_its_own_code(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    with owner.begin() as connection:
        inbox, result = _receipt(connection, due, received=_on_time(due), state="REJECTED", code="UNKNOWN_KEY")
    port = _port(manager)

    def reject(code: str) -> Any:
        return port.reconcile_settlement(_rejected(due.job_id, due.attempt_id, inbox, result, code))

    assert reject("UNKNOWN_KEY") == Settled(GraphClass.RUNNING)
    assert reject("INVALID_SIGNATURE") == SettlementUnknown(GraphClass.RUNNING)


def test_a_receipt_of_another_job_is_never_the_expected_row(owner: Engine, manager: sessionmaker[Session]) -> None:
    due, other = _due(owner), _due(owner)
    with owner.begin() as connection:
        inbox, result = _receipt(connection, other, received=_on_time(other))

    answer = _port(manager).reconcile_settlement(_finalized(due.job_id, due.attempt_id, inbox, result))

    assert answer == SettlementUnknown(GraphClass.RUNNING)


def test_an_unknown_job_is_never_not_settled(owner: Engine, manager: sessionmaker[Session]) -> None:
    answer = _port(manager).reconcile_settlement(_fallback(uuid.uuid4(), uuid.uuid4()))

    assert answer == SettlementUnknown(GraphClass.INVALID)


def test_reconcile_reads_one_snapshot_in_one_read_only_statement(
    owner: Engine, manager: sessionmaker[Session]
) -> None:
    due = _due(owner)
    port = _port(manager)
    domain: list[str] = []

    def watch(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if " jobs " in statement or "result_inbox" in statement:
            domain.append(statement)

    expected = _fallback(due.job_id, due.attempt_id)
    event.listen(manager.kw["bind"], "before_cursor_execute", watch)
    try:
        with owner.connect() as holder:
            with holder.begin():
                _finalize_as_owner(holder, due)
                # Uncommitted settlement: no lock is taken and the snapshot is the earlier graph.
                assert port.reconcile_settlement(expected) == NotSettled(GraphClass.RUNNING)
        assert len(domain) == 1
        assert port.reconcile_settlement(expected) == SettledOther(GraphClass.FINALIZED)
    finally:
        event.remove(manager.kw["bind"], "before_cursor_execute", watch)
    assert len(domain) == 2
