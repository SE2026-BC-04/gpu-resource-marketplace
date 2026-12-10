"""Incident fence on settlement (``TV3_INCIDENT_FENCE_DELTA.md`` 3.2: FEN-DB-07, -08, -09, -11, -13, -15).

``open_intent`` (``T1``), both ``T2`` calls, terminal housekeeping and their discovery. Real PostgreSQL, the native
Manager login, the reserved provisioning login for the setter, deterministic barriers.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from db_safety import TestDatabase
from gpu_marketplace.repositories.candidate_discovery import PostgresCandidateDiscovery
from gpu_marketplace.repositories.deadline_fallback import PostgresDeadlineSettlement
from gpu_marketplace.repositories.finalization_contract import (
    AlreadyTerminalNoop,
    ClosedAs,
    ClosedFence,
    ClosureExpectation,
    CommitOutcomeUnknown,
    FenceAcknowledged,
    FenceHeld,
    FenceLost,
    FenceMarked,
    FenceState,
    Finalized,
    HousekeepingNotTerminal,
    HousekeepingNoWork,
    HousekeepingSettled,
    IntentAlreadyOpen,
    IntentOpened,
    NoEffectClosed,
    RejectionProvenanceBlocked,
    SecurityHeld,
    SettlementInvariantBroken,
    SettlementKind,
    SystemFaultFinalized,
    UnresolvedReason,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_domain_fence_allocation_postgres import hold, paused_after
from test_finalization_repository_support import (  # noqa: F401 - pytest fixture
    Candidate,
    RunningJob,
    add_candidate,
    build_port,
    manager_engine,
    manager_uow,
    seed_running_job,
    snapshot,
)
from test_finalization_repository_terminal_postgres import end_by_fallback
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
from test_worker_key_unique_postgres import started
from test_worker_security_hold_postgres import SET_HOLD, WORKER_LOCK
from test_worker_security_hold_writer_postgres import setter

FINALIZE, FALLBACK = SettlementKind.FINALIZE, SettlementKind.FALLBACK
PATHS = ("open_intent", "finalize_one", "deadline_fallback", "settle_terminal_pending")
LOCK_WAIT_MS = 20_000
_LOCATOR = "FROM jobs WHERE id = "
_REVOKE_FENCE = "REVOKE SELECT (security_hold) ON public.workers FROM gpm_manager_rw"


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def port_for(
    engine: Engine,
    instance: UUID,
    *,
    session_class: type[Session] = Session,
    lock_timeout_ms: int = LOCK_WAIT_MS,
    statement_timeout_ms: int = 15_000,
) -> Any:
    unit = manager_uow(
        engine,
        session_class=session_class,
        lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    )
    return build_port(unit, owner_instance=instance)


def fallback_for(
    engine: Engine,
    instance: UUID,
    *,
    session_class: type[Session] = Session,
    lock_timeout_ms: int = LOCK_WAIT_MS,
    statement_timeout_ms: int = 25_000,
) -> Any:
    return PostgresDeadlineSettlement(
        sessionmaker(engine, class_=session_class),
        lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
        owner_instance=instance,
    )


def slot(owner: Engine, job: RunningJob) -> tuple[Any, ...]:
    with owner.connect() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT settlement_state, settlement_version, settlement_closed_as "
                    "FROM execution_attempts WHERE attempt_id = :a"
                ),
                {"a": job.attempt_id},
            ).one()
        )


@dataclass
class Arranged:
    """One settlement call, ready to run on any engine of the native Manager login."""

    job: RunningJob
    candidates: list[Candidate]
    instance: UUID
    call: Callable[[Engine], Any]
    effect: type

    @property
    def job_id(self) -> UUID:
        return UUID(self.job.job_id)

    def is_held(self, result: Any) -> bool:
        if isinstance(result, NoEffectClosed):
            result = result.outcome
        return result == SecurityHeld(self.job_id)


def arrange(
    owner: Engine,
    manager: Engine,
    path: str,
    *,
    lock_timeout_ms: int = LOCK_WAIT_MS,
    statement_timeout_ms: int | None = None,
) -> Arranged:
    """The Job and, for a ``T2``, the intent that ``T1`` opened before any hold."""
    with owner.begin() as c:
        job = seed_running_job(c)
        candidates = [] if path == "deadline_fallback" else [add_candidate(c, job)]
        if path == "settle_terminal_pending":
            end_by_fallback(c, job)
    job_id, instance = UUID(job.job_id), uuid.uuid4()
    if path == "settle_terminal_pending":
        return Arranged(
            job, candidates, instance,
            lambda e: port_for(
                e, instance,
                lock_timeout_ms=lock_timeout_ms,
                statement_timeout_ms=15_000 if statement_timeout_ms is None else statement_timeout_ms,
            ).settle_terminal_pending(job_id, limit=10),
            HousekeepingSettled,
        )
    if path == "deadline_fallback":
        intent = port_for(
            manager, instance,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=15_000 if statement_timeout_ms is None else statement_timeout_ms,
        ).open_intent(job_id, FALLBACK, uuid.uuid4()).intent
        return Arranged(
            job, candidates, instance,
            lambda e: fallback_for(
                e, instance,
                lock_timeout_ms=lock_timeout_ms,
                statement_timeout_ms=25_000 if statement_timeout_ms is None else statement_timeout_ms,
            ).deadline_fallback(job_id, intent),
            SystemFaultFinalized,
        )
    receipt = candidates[0].receipt()
    identity = {"inbox_id": receipt.inbox_id, "result_id": receipt.result_id}
    operation = uuid.uuid4()

    def open_intent(e: Engine) -> Any:
        return port_for(
            e, instance,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=15_000 if statement_timeout_ms is None else statement_timeout_ms,
        ).open_intent(job_id, FINALIZE, operation, **identity)

    if path == "open_intent":
        return Arranged(job, candidates, instance, open_intent, IntentOpened)
    first = open_intent(manager)
    assert type(first) is IntentOpened, first
    return Arranged(
        job, candidates, instance,
        lambda e: port_for(
            e, instance,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=15_000 if statement_timeout_ms is None else statement_timeout_ms,
        ).finalize_one(job_id, receipt, first.intent),
        Finalized,
    )


def expected_slot(path: str) -> tuple[Any, ...]:
    """What a held call leaves in the slot: a ``T2`` closes its own intent, the others touch nothing."""
    if path in ("finalize_one", "deadline_fallback"):
        return ("CLOSED", 2, "NO_EFFECT")
    return ("IDLE", 0, None)


# --- held: no business effect -----------------------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_a_held_worker_gets_no_settlement_effect(owner: Engine, manager_engine: Engine, path: str) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)
    before = snapshot(owner, arranged.job)

    result = arranged.call(manager_engine)

    assert arranged.is_held(result), result
    assert snapshot(owner, arranged.job) == before
    assert slot(owner, arranged.job) == expected_slot(path)
    assert manager_engine.pool.checkedout() == 0


@pytest.mark.parametrize("path", PATHS)
def test_an_unrelated_worker_still_settles(owner: Engine, manager_engine: Engine, path: str) -> None:
    held, free = arrange(owner, manager_engine, path), arrange(owner, manager_engine, path)
    hold(owner, held.job.worker_id)

    assert held.is_held(held.call(manager_engine))
    assert type(free.call(manager_engine)) is free.effect


@pytest.mark.parametrize("path", ["finalize_one", "deadline_fallback"])
def test_a_held_t2_closure_is_acknowledged_and_the_next_t1_opens_nothing(
    owner: Engine, manager_engine: Engine, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)

    result = arranged.call(manager_engine)

    assert type(result) is NoEffectClosed and result.closure.closed_as is ClosedAs.NO_EFFECT
    port = port_for(manager_engine, arranged.instance)
    assert port.acknowledge(result.closure) == FenceAcknowledged(arranged.job_id)
    assert port.open_intent(arranged.job_id, FALLBACK, uuid.uuid4()) == SecurityHeld(arranged.job_id)
    assert slot(owner, arranged.job) == ("IDLE", 3, "NO_EFFECT")


@pytest.mark.parametrize("path", ["finalize_one", "deadline_fallback"])
def test_a_held_t2_closes_only_its_own_open_intent(owner: Engine, manager_engine: Engine, path: str) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)
    # A restarted process owns nothing: same identity, another owner instance.
    other = Arranged(arranged.job, arranged.candidates, uuid.uuid4(), arranged.call, arranged.effect)
    if path == "deadline_fallback":
        intent = _open_slot_intent(owner, arranged, FALLBACK)
        result = fallback_for(manager_engine, other.instance).deadline_fallback(arranged.job_id, intent)
    else:
        intent = _open_slot_intent(owner, arranged, FINALIZE)
        receipt = arranged.candidates[0].receipt()
        result = port_for(manager_engine, other.instance).finalize_one(arranged.job_id, receipt, intent)

    assert result == FenceLost(arranged.job_id)
    assert slot(owner, arranged.job) == ("OPEN", 1, None)


def _open_slot_intent(owner: Engine, arranged: Arranged, kind: SettlementKind) -> Any:
    """The intent the slot currently carries, as its owner would hold it."""
    from gpu_marketplace.repositories.finalization_contract import FenceIntent

    with owner.connect() as c:
        row = c.execute(
            text(
                "SELECT attempt_id, settlement_operation_id, settlement_inbox_id, settlement_result_id, "
                "settlement_version FROM execution_attempts WHERE attempt_id = :a"
            ),
            {"a": arranged.job.attempt_id},
        ).one()
    return FenceIntent(
        arranged.job_id, row.attempt_id, row.settlement_operation_id, kind,
        row.settlement_inbox_id, row.settlement_result_id, None, row.settlement_version,
    )


def test_a_held_fallback_before_its_deadline_answers_the_hold(owner: Engine, manager_engine: Engine) -> None:
    from datetime import timedelta

    with owner.begin() as c:
        job = seed_running_job(c, deadline_in=timedelta(hours=1))
    job_id, instance = UUID(job.job_id), uuid.uuid4()
    intent = port_for(manager_engine, instance).open_intent(job_id, FALLBACK, uuid.uuid4()).intent
    hold(owner, job.worker_id)

    result = fallback_for(manager_engine, instance).deadline_fallback(job_id, intent)

    assert type(result) is NoEffectClosed and result.outcome == SecurityHeld(job_id)


# --- precedence kept --------------------------------------------------------------


@pytest.mark.parametrize("kind", [FINALIZE, FALLBACK])
def test_a_consistent_terminal_job_keeps_its_noop_while_held(
    owner: Engine, manager_engine: Engine, kind: SettlementKind
) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
        candidate = add_candidate(c, job)
        end_by_fallback(c, job)
    hold(owner, job.worker_id)
    receipt = candidate.receipt()
    identity = {"inbox_id": receipt.inbox_id, "result_id": receipt.result_id} if kind is FINALIZE else {}

    answer = port_for(manager_engine, uuid.uuid4()).open_intent(UUID(job.job_id), kind, uuid.uuid4(), **identity)

    assert answer == AlreadyTerminalNoop(UUID(job.job_id))


def test_slot_answers_that_write_nothing_keep_their_codes_while_held(owner: Engine, manager_engine: Engine) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
    job_id, instance, operation = UUID(job.job_id), uuid.uuid4(), uuid.uuid4()
    port = port_for(manager_engine, instance)
    intent = port.open_intent(job_id, FALLBACK, operation).intent
    hold(owner, job.worker_id)

    assert port.open_intent(job_id, FALLBACK, operation) == IntentAlreadyOpen(intent)
    other = port_for(manager_engine, uuid.uuid4())
    assert other.open_intent(job_id, FALLBACK, uuid.uuid4()) == FenceHeld(job_id, FenceState.OPEN)
    with pytest.raises(RejectionProvenanceBlocked):
        port.open_intent(job_id, SettlementKind.REJECT, uuid.uuid4())


def test_housekeeping_of_a_running_job_keeps_its_answer_while_held(owner: Engine, manager_engine: Engine) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
    hold(owner, job.worker_id)

    answer = port_for(manager_engine, uuid.uuid4()).settle_terminal_pending(UUID(job.job_id), limit=5)

    assert answer == HousekeepingNotTerminal(UUID(job.job_id))


def test_housekeeping_with_nothing_pending_keeps_its_answer_while_held(owner: Engine, manager_engine: Engine) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
        end_by_fallback(c, job)
    hold(owner, job.worker_id)

    answer = port_for(manager_engine, uuid.uuid4()).settle_terminal_pending(UUID(job.job_id), limit=5)

    assert answer == HousekeepingNoWork(UUID(job.job_id))


@pytest.mark.parametrize("call", ["acknowledge", "close_rolled_back", "mark_unresolved"])
def test_slot_housekeeping_takes_no_worker_lock(owner: Engine, manager_engine: Engine, call: str) -> None:
    arranged = arrange(owner, manager_engine, "deadline_fallback")
    port = port_for(manager_engine, arranged.instance)
    intent = _open_slot_intent(owner, arranged, FALLBACK)
    if call == "acknowledge":
        hold(owner, arranged.job.worker_id)
        closure = arranged.call(manager_engine).closure
    with owner.connect() as setting, setting.begin():  # an open setter holds the Worker lock exclusively
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": arranged.job.worker_id})
        thread, result = started(
            {
                "acknowledge": lambda: port.acknowledge(closure),
                "close_rolled_back": lambda: port.close_rolled_back(intent),
                "mark_unresolved": lambda: port.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN),
            }[call]
        )
        thread.join(8)
        assert not thread.is_alive(), "slot housekeeping waited for the Worker lock"

    expected = {"acknowledge": FenceAcknowledged, "mark_unresolved": FenceMarked}.get(call)
    assert not isinstance(result[0], BaseException), result[0]
    if expected:
        assert type(result[0]) is expected


# --- a lost COMMIT of the held closure ---------------------------------------------


class _LostCommitAck(Session):
    """The COMMIT becomes durable and its answer is lost."""

    def commit(self) -> None:
        super().commit()
        raise ConnectionError("lost")


class _LostBeforeCommit(Session):
    """The COMMIT never reaches the database and the caller cannot tell."""

    def commit(self) -> None:
        super().rollback()
        raise ConnectionError("lost")


def _lose_the_held_closure(
    owner: Engine, manager: Engine, arranged: Arranged, path: str, session_class: type[Session]
) -> ClosedFence:
    """Run the held ``T2`` once and return the closure it could not confirm. ``T2`` is never sent again."""
    intent = _open_slot_intent(owner, arranged, FINALIZE if path == "finalize_one" else FALLBACK)
    with pytest.raises(CommitOutcomeUnknown) as caught:
        if path == "deadline_fallback":
            losing = fallback_for(manager, arranged.instance, session_class=session_class)
            losing.deadline_fallback(arranged.job_id, intent)
        else:
            losing = port_for(manager, arranged.instance, session_class=session_class)
            losing.finalize_one(arranged.job_id, arranged.candidates[0].receipt(), intent)
    expected = caught.value.expected
    assert type(expected) is ClosureExpectation and expected.closure.closed_as is ClosedAs.NO_EFFECT
    return expected.closure


@pytest.mark.parametrize("path", ["finalize_one", "deadline_fallback"])
def test_a_durable_held_closure_is_confirmed_in_the_slot_and_only_its_owner_acknowledges_it(
    owner: Engine, manager_engine: Engine, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)
    before = snapshot(owner, arranged.job)
    closure = _lose_the_held_closure(owner, manager_engine, arranged, path, _LostCommitAck)
    port = port_for(manager_engine, arranged.instance)

    seen = port.read_fence(arranged.job_id)  # the closure is known only from the durable slot

    assert (seen.state, seen.operation_id, seen.version, seen.closed_as, seen.owner_instance) == (
        FenceState.CLOSED, closure.intent.operation_id, closure.version, ClosedAs.NO_EFFECT, arranged.instance,
    )
    stranger = port_for(manager_engine, uuid.uuid4())
    assert stranger.acknowledge(closure) == FenceHeld(arranged.job_id, FenceState.CLOSED)
    assert slot(owner, arranged.job) == ("CLOSED", 2, "NO_EFFECT")
    assert port.acknowledge(closure) == FenceAcknowledged(arranged.job_id)
    assert slot(owner, arranged.job) == ("IDLE", 3, "NO_EFFECT")
    assert snapshot(owner, arranged.job) == before


@pytest.mark.parametrize("path", ["finalize_one", "deadline_fallback"])
def test_a_held_closure_that_never_committed_is_not_acknowledged_and_is_tightened(
    owner: Engine, manager_engine: Engine, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)
    before = snapshot(owner, arranged.job)
    closure = _lose_the_held_closure(owner, manager_engine, arranged, path, _LostBeforeCommit)
    port = port_for(manager_engine, arranged.instance)

    seen = port.read_fence(arranged.job_id)

    assert (seen.state, seen.version, seen.closed_as) == (FenceState.OPEN, closure.intent.version, None)
    assert port.acknowledge(closure) == FenceHeld(arranged.job_id, FenceState.OPEN)
    assert slot(owner, arranged.job) == ("OPEN", 1, None)
    # An OPEN slot is not proof of a rollback: it is tightened, never closed or settled again.
    assert type(port.mark_unresolved(closure.intent, UnresolvedReason.COMMIT_UNKNOWN)) is FenceMarked
    assert port.acknowledge(closure) == FenceHeld(arranged.job_id, FenceState.UNRESOLVED)
    assert slot(owner, arranged.job) == ("UNRESOLVED", 2, None)
    assert snapshot(owner, arranged.job) == before


# --- statement order, locator and fail closed --------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_the_worker_lock_comes_first_and_the_fence_is_read_later_before_any_write(
    owner: Engine, manager_engine: Engine, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:  # noqa: ANN001
        statements.append(statement)

    event.listen(manager_engine, "before_cursor_execute", record)
    try:
        assert type(arranged.call(manager_engine)) is arranged.effect
    finally:
        event.remove(manager_engine, "before_cursor_execute", record)

    def first(predicate: Callable[[str], bool]) -> int:
        found = [index for index, statement in enumerate(statements) if predicate(statement)]
        assert found, statements
        return found[0]

    lock = first(lambda s: "pg_advisory_xact_lock_shared" in s)
    row_lock = first(lambda s: "FOR UPDATE" in s)
    fence = first(lambda s: "security_hold" in s)
    write = first(lambda s: s.lstrip().startswith(("UPDATE", "INSERT")))
    assert "security_hold" not in statements[lock]
    assert lock < row_lock < fence < write


@pytest.mark.parametrize("path", PATHS)
def test_a_locator_that_no_longer_names_the_jobs_worker_writes_nothing(
    owner: Engine, manager_engine: Engine, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    with owner.begin() as c:
        other = seed_running_job(c)
    slot_before = slot(owner, arranged.job)

    with paused_after(manager_engine, _LOCATOR) as (holding, release, _pids):
        thread, result = started(lambda: arranged.call(manager_engine))
        assert holding.wait(15)
        # The guard keeps jobs.worker_id immutable; only a replica-role superuser can fake a stale locator.
        with owner.begin() as c:
            c.exec_driver_sql("SET LOCAL session_replication_role = replica")
            c.execute(
                text("UPDATE jobs SET worker_id = :w WHERE id = :j"),
                {"w": other.worker_id, "j": arranged.job.job_id},
            )
        before = snapshot(owner, arranged.job)
        release.set()
        thread.join(20)

    assert isinstance(result[0], SettlementInvariantBroken), result[0]
    assert result[0].reason == "WORKER_LOCATOR_CHANGED"
    assert snapshot(owner, arranged.job) == before
    assert slot(owner, arranged.job) == slot_before


@pytest.mark.parametrize("path", PATHS)
def test_an_unreadable_fence_fails_closed(owner: Engine, manager_engine: Engine, path: str) -> None:
    arranged = arrange(owner, manager_engine, path)
    run(owner, _REVOKE_FENCE)
    before, slot_before = snapshot(owner, arranged.job), slot(owner, arranged.job)

    with pytest.raises(DependencyUnavailable) as caught:
        arranged.call(manager_engine)

    assert caught.value.sqlstate == "42501"
    assert snapshot(owner, arranged.job) == before
    assert slot(owner, arranged.job) == slot_before


# --- both commit orders ------------------------------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_a_call_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner: Engine, manager_engine: Engine, test_database: TestDatabase, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    before = snapshot(owner, arranged.job)
    unused_key = uuid.uuid4()
    worker_id = arranged.job.worker_id
    with provisioning_login(owner, test_database) as login, login.connect() as setting:
        transaction = setting.begin()
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        setter_pid = backend_pid(setting)
        assert advisory_locks(owner, setter_pid, worker_id=worker_id, key_id=unused_key) == {WORKER_HELD}
        with watched(manager_engine) as calling:
            thread, result = started(lambda: arranged.call(manager_engine))
            wait_for_locks(
                owner, calling.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_SHARED_WANTED}, blockers={setter_pid},
            )
        assert not result
        transaction.commit()
        thread.join(20)

    assert arranged.is_held(result[0]), result[0]
    assert snapshot(owner, arranged.job) == before
    assert slot(owner, arranged.job) == expected_slot(path)


@pytest.mark.parametrize("path", PATHS)
def test_a_setter_queued_behind_the_call_commits_after_it(
    owner: Engine, manager_engine: Engine, test_database: TestDatabase, path: str
) -> None:
    arranged = arrange(owner, manager_engine, path)
    unused_key = uuid.uuid4()
    worker_id = arranged.job.worker_id
    with provisioning_login(owner, test_database) as login:
        with paused_after(manager_engine, "security_hold") as (holding, release, pids), watched(login) as queued:
            calling, outcome = started(lambda: arranged.call(manager_engine))
            assert holding.wait(15)
            assert advisory_locks(owner, pids[0], worker_id=worker_id, key_id=unused_key) == {WORKER_SHARED}
            setting, held = started(lambda: setter(login.connect).set_hold(UUID(worker_id), expected_version=0))
            wait_for_locks(
                owner, queued.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_WANTED}, blockers={pids[0]},
            )
            assert not held and not outcome
            release.set()
            calling.join(20)
            setting.join(20)

    assert type(outcome[0]) is arranged.effect, outcome[0]
    assert not isinstance(held[0], BaseException), held[0]


# --- restart ------------------------------------------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_a_new_engine_and_a_new_process_see_the_hold(owner: Engine, manager_engine: Engine, path: str) -> None:
    arranged = arrange(owner, manager_engine, path)
    hold(owner, arranged.job.worker_id)
    before = snapshot(owner, arranged.job)
    fresh = create_engine(manager_engine.url)
    try:
        result = arranged.call(fresh)
    finally:
        fresh.dispose()

    assert arranged.is_held(result), result
    assert snapshot(owner, arranged.job) == before


# --- discovery (a hint only) ---------------------------------------------------------


def discovery(engine: Engine) -> PostgresCandidateDiscovery:
    return PostgresCandidateDiscovery(sessionmaker(engine), lock_timeout_ms=1_500, statement_timeout_ms=7_000)


def pages(read: Callable[[Any, int], Any], items: str) -> list[Any]:
    """Every item, one page of one at a time."""
    seen: list[Any] = []
    cursor = None
    while True:
        batch = read(cursor, 1)
        seen += getattr(batch, items)
        if not batch.has_more:
            return seen
        cursor = batch.next_after


def test_discovery_passes_over_held_workers_without_starving_the_others(
    owner: Engine, manager_engine: Engine
) -> None:
    with owner.begin() as c:
        held_running, held_terminal = seed_running_job(c), seed_running_job(c)
        for _ in range(3):
            add_candidate(c, held_running)
        add_candidate(c, held_terminal)
        end_by_fallback(c, held_terminal)
        free_running, free_terminal = seed_running_job(c), seed_running_job(c)
        pending = add_candidate(c, free_running)
        left_over = add_candidate(c, free_terminal)
        end_by_fallback(c, free_terminal)
    for job in (held_running, held_terminal):
        hold(owner, job.worker_id)
    reads = discovery(manager_engine)

    assert [str(i.inbox_id) for i in pages(reads.list_pending_candidates, "candidates")] == [pending.inbox_id]
    assert [str(i.inbox_id) for i in pages(reads.list_terminal_pending_rows, "candidates")] == [left_over.inbox_id]
    assert [str(i.job_id) for i in pages(reads.list_due_running_jobs, "jobs")] == [free_running.job_id]
    # The per-Job scan cannot starve another Job, so it is not filtered: the locked calls decide.
    assert len(reads.iter_eligible_inbox(UUID(held_running.job_id), None, 10).candidates) == 3
