"""Gate B fence under a dying owner, a late backend and a full scan (GBA-3..6; windows W1, W3, W6..W9, W13).

An owner "dies" because its PostgreSQL backend is really terminated at its COMMIT; a "restart" is a new set of ports
with a new owner instance. Port calls run as the native ``gpm_manager_app`` login. Without the disposable cluster
every test is NOT_RUN.
"""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.repositories.candidate_discovery import PostgresCandidateDiscovery
from gpu_marketplace.repositories.deadline_fallback import FenceAction, PostgresDeadlineSettlement
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    ContinueCandidateScan,
    FenceHeld,
    FenceLost,
    FenceState,
    Finalized,
    GraphClass,
    IntentOpened,
    NoEffectClosed,
    NotSettled,
    NotYetDue,
    RejectionProvenanceBlocked,
    SettlementKind,
    SystemFaultFinalized,
    UnresolvedReason,
)
from test_deadline_fallback_postgres import _blocked_on_lock, _in_thread
from test_finalization_repository_support import (  # noqa: F401  (fixture)
    Candidate,
    RunningJob,
    add_candidate,
    build_port,
    manager_engine,
    manager_uow,
    seed_running_job,
    snapshot,
)

FINALIZE = SettlementKind.FINALIZE
FALLBACK = SettlementKind.FALLBACK
KINDS = pytest.mark.parametrize("kind", [FINALIZE, FALLBACK], ids=["finalize", "fallback"])
# A clock far past every hard deadline: time alone must never move a held slot.
FAR_FUTURE = "CAST('2100-01-01T00:00:00+00:00' AS timestamptz)"
_LOCK_MS = 10_000
_STATEMENT_MS = 15_000


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


class Process:
    """The two settlement ports of one Manager process, on one owner instance."""

    def __init__(
        self,
        engine: Engine,
        *,
        session_class: type[Session] = Session,
        instance: uuid.UUID | None = None,
        clock_sql: str | None = None,
    ) -> None:
        self.instance = instance or uuid.uuid4()
        self.repository = build_port(
            manager_uow(engine, session_class=session_class, lock_timeout_ms=_LOCK_MS), owner_instance=self.instance
        )
        extra = {} if clock_sql is None else {"clock_sql": clock_sql}
        self.fallback = PostgresDeadlineSettlement(
            sessionmaker(engine, class_=session_class),
            lock_timeout_ms=_LOCK_MS,
            statement_timeout_ms=_STATEMENT_MS,
            owner_instance=self.instance,
            **extra,
        )

    def open(self, job: RunningJob, kind: SettlementKind, candidate: Candidate | None) -> Any:
        bound = {}
        if kind is FINALIZE:
            receipt = candidate.receipt()
            bound = {"inbox_id": receipt.inbox_id, "result_id": receipt.result_id}
        return self.repository.open_intent(_id(job), kind, uuid.uuid4(), **bound)

    def opened(self, job: RunningJob, kind: SettlementKind, candidate: Candidate | None) -> Any:
        outcome = self.open(job, kind, candidate)
        assert type(outcome) is IntentOpened, outcome
        return outcome.intent

    def settle(self, job: RunningJob, candidate: Candidate | None, intent: Any) -> Any:
        if intent.kind is FINALIZE:
            return self.repository.finalize_one(_id(job), candidate.receipt(), intent)
        return self.fallback.deadline_fallback(_id(job), intent)


def _id(job: RunningJob) -> uuid.UUID:
    return uuid.UUID(job.job_id)


def _seed(owner: Engine, kind: SettlementKind, **options: Any) -> tuple[RunningJob, Candidate | None]:
    """A Job past its hard deadline, with the on-time candidate a finalization needs."""
    with owner.begin() as c:
        job = seed_running_job(c, **options)
        return job, add_candidate(c, job) if kind is FINALIZE else None


def _slot(owner: Engine, job: RunningJob) -> tuple[str, int, str | None, str | None]:
    with owner.connect() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT settlement_state, settlement_version, settlement_closed_as, settlement_unresolved_reason "
                    "FROM execution_attempts WHERE attempt_id = :a"
                ),
                {"a": job.attempt_id},
            ).one()
        )


def _dies_at_commit(owner: Engine) -> type[Session]:
    """Sessions whose backend is terminated after their last statement and before their COMMIT."""

    class Dying(Session):
        def commit(self) -> None:
            pid = self.execute(text("SELECT pg_backend_pid()")).scalar_one()
            with owner.connect() as c:
                assert c.execute(text("SELECT pg_terminate_backend(:p, 10000)"), {"p": pid}).scalar_one()
            super().commit()

    return Dying


def _pauses_at_commit(reached: threading.Event, release: threading.Event) -> type[Session]:
    """Sessions that hold their written, uncommitted transaction until released."""

    class Paused(Session):
        def commit(self) -> None:
            reached.set()
            assert release.wait(timeout=30), "never released"
            super().commit()

    return Paused


def _assert_held_across_restarts(owner: Engine, engine: Engine, job: RunningJob, candidate: Candidate | None) -> None:
    before = snapshot(owner, job), _slot(owner, job)
    state = FenceState(before[1][0])
    for _ in range(3):
        restarted = Process(engine, clock_sql=FAR_FUTURE)
        # To this clock the Job is long past its deadline; the slot, not the time, decides.
        hint = restarted.fallback.fallback_hint(_id(job))
        assert hint is None if candidate is None else type(hint) is ContinueCandidateScan, hint
        assert restarted.open(job, FALLBACK, None) == FenceHeld(_id(job), state)
        if candidate is not None:
            assert restarted.open(job, FINALIZE, candidate) == FenceHeld(_id(job), state)
    assert (snapshot(owner, job), _slot(owner, job)) == before


# --- a dying owner --------------------------------------------------------------------


@KINDS
def test_an_owner_that_dies_at_the_opening_commit_leaves_nothing_held(
    owner: Engine, manager_engine: Engine, kind: SettlementKind
) -> None:
    job, candidate = _seed(owner, kind)
    before = snapshot(owner, job)

    with pytest.raises(CommitOutcomeUnknown):
        Process(manager_engine, session_class=_dies_at_commit(owner)).open(job, kind, candidate)

    assert (snapshot(owner, job), _slot(owner, job)) == (before, ("IDLE", 0, None, None))
    restarted = Process(manager_engine)
    assert restarted.opened(job, kind, candidate).version == 1


@KINDS
def test_an_owner_that_dies_at_the_effect_commit_leaves_neither_effect_nor_closure(
    owner: Engine, manager_engine: Engine, kind: SettlementKind
) -> None:
    job, candidate = _seed(owner, kind)
    process = Process(manager_engine)
    intent = process.opened(job, kind, candidate)
    before = snapshot(owner, job)
    dying = Process(manager_engine, session_class=_dies_at_commit(owner), instance=process.instance)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        dying.settle(job, candidate, intent)

    assert (snapshot(owner, job), _slot(owner, job)) == (before, ("OPEN", 1, None, None))
    # Another process only reads what the dead one left.
    assert Process(manager_engine).fallback.reconcile_settlement(caught.value.expected).action is FenceAction.HELD
    _assert_held_across_restarts(owner, manager_engine, job, candidate)


def test_an_owner_that_dies_before_acknowledging_leaves_a_running_job_held(
    owner: Engine, manager_engine: Engine
) -> None:
    job, _ = _seed(owner, FALLBACK, deadline_in=timedelta(hours=1))
    process = Process(manager_engine)
    outcome = process.settle(job, None, process.opened(job, FALLBACK, None))
    assert type(outcome) is NoEffectClosed and type(outcome.outcome) is NotYetDue, outcome

    assert Process(manager_engine).repository.acknowledge(outcome.closure) == FenceHeld(_id(job), FenceState.CLOSED)
    _assert_held_across_restarts(owner, manager_engine, job, None)
    assert _slot(owner, job) == ("CLOSED", 2, "NO_EFFECT", None)


# --- the verdict, the mark and a proven rollback (W6, W7, W8) ----------------------------


def _lost_effect(owner: Engine, engine: Engine, kind: SettlementKind) -> tuple[Any, ...]:
    """A live owner whose ``T2`` backend died at ``COMMIT``: it holds an unknown outcome over an ``OPEN`` slot."""
    job, candidate = _seed(owner, kind)
    process = Process(engine)
    intent = process.opened(job, kind, candidate)
    with pytest.raises(CommitOutcomeUnknown) as caught:
        Process(engine, session_class=_dies_at_commit(owner), instance=process.instance).settle(job, candidate, intent)
    assert _slot(owner, job) == ("OPEN", 1, None, None)
    return job, candidate, process, intent, caught.value.expected


def test_w6_an_owner_that_dies_after_the_verdict_changed_and_before_the_mark_leaves_the_job_held(
    owner: Engine, manager_engine: Engine
) -> None:
    job, candidate, process, _, expected = _lost_effect(owner, manager_engine, FINALIZE)
    before = snapshot(owner, job)
    # The owner reconciles and is told to tighten; a fresh verdict that now rejects lives only in its memory.
    told = process.fallback.reconcile_settlement(expected)
    assert (told.action, told.reason) == (FenceAction.TIGHTEN, UnresolvedReason.COMMIT_UNKNOWN)
    del process  # it dies here: no mark is ever sent

    successor = Process(manager_engine)
    assert successor.fallback.reconcile_settlement(expected).action is FenceAction.HELD
    with pytest.raises(RejectionProvenanceBlocked):
        successor.open(job, SettlementKind.REJECT, None)
    assert snapshot(owner, job) == before
    _assert_held_across_restarts(owner, manager_engine, job, candidate)


@pytest.mark.parametrize("durable", [False, True], ids=["mark-lost", "mark-durable"])
def test_w7_an_owner_that_dies_during_or_after_the_mark_leaves_the_job_held(
    owner: Engine, manager_engine: Engine, durable: bool
) -> None:
    job, candidate, process, intent, expected = _lost_effect(owner, manager_engine, FINALIZE)
    before = snapshot(owner, job)
    session_class = _loses_the_answer() if durable else _dies_at_commit(owner)
    marking = Process(manager_engine, session_class=session_class, instance=process.instance)

    with pytest.raises(CommitOutcomeUnknown):
        marking.repository.mark_unresolved(intent, UnresolvedReason.VERDICT_CHANGED)

    left = ("UNRESOLVED", 2, None, "VERDICT_CHANGED") if durable else ("OPEN", 1, None, None)
    assert _slot(owner, job) == left
    assert Process(manager_engine).fallback.reconcile_settlement(expected).action is FenceAction.HELD
    assert snapshot(owner, job) == before
    _assert_held_across_restarts(owner, manager_engine, job, candidate)


@KINDS
@pytest.mark.parametrize("closing", [False, True], ids=["before-the-closure", "at-the-closure-commit"])
def test_w8_an_owner_that_dies_after_a_proven_rollback_and_before_its_closure_leaves_the_job_held(
    owner: Engine, manager_engine: Engine, kind: SettlementKind, closing: bool
) -> None:
    job, candidate = _seed(owner, kind)
    process = Process(manager_engine)
    intent = process.opened(job, kind, candidate)
    before = snapshot(owner, job)
    _refuse_terminal_commits(owner)

    refused = process.settle(job, candidate, intent)

    assert refused.sqlstate == "23514", refused  # the proof: PostgreSQL reported the COMMIT rolled back
    if closing:
        dying = Process(manager_engine, session_class=_dies_at_commit(owner), instance=process.instance)
        with pytest.raises(CommitOutcomeUnknown):
            dying.repository.close_rolled_back(intent)
    # The proof dies with the process; a successor cannot close on its behalf.
    assert Process(manager_engine).repository.close_rolled_back(intent) == FenceLost(_id(job))
    assert (snapshot(owner, job), _slot(owner, job)) == (before, ("OPEN", 1, None, None))
    _assert_held_across_restarts(owner, manager_engine, job, candidate)


def test_w9_an_owner_that_dies_at_a_closure_only_commit_leaves_the_slot_open_and_held(
    owner: Engine, manager_engine: Engine
) -> None:
    job, _ = _seed(owner, FALLBACK, deadline_in=timedelta(hours=1))
    process = Process(manager_engine)
    intent = process.opened(job, FALLBACK, None)
    before = snapshot(owner, job)
    dying = Process(manager_engine, session_class=_dies_at_commit(owner), instance=process.instance)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        dying.settle(job, None, intent)

    closure = caught.value.expected.closure
    assert (snapshot(owner, job), _slot(owner, job)) == (before, ("OPEN", 1, None, None))
    assert process.repository.acknowledge(closure) == FenceHeld(_id(job), FenceState.OPEN)
    _assert_held_across_restarts(owner, manager_engine, job, None)


def _loses_the_answer() -> type[Session]:
    """Sessions whose COMMIT becomes durable and whose answer is lost."""

    class Losing(Session):
        def commit(self) -> None:
            super().commit()
            raise ConnectionError("lost")

    return Losing


def _refuse_terminal_commits(owner: Engine) -> None:
    """A deferred constraint that fails the COMMIT of any transaction which ends a Job."""
    with owner.begin() as c:
        c.execute(
            text(
                "CREATE FUNCTION public.fn_t_refuse() RETURNS trigger LANGUAGE plpgsql AS "
                "$t$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = '23514'; END; $t$"
            )
        )
        c.execute(
            text(
                "CREATE CONSTRAINT TRIGGER trg_t_refuse AFTER UPDATE ON public.jobs "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.fn_t_refuse()"
            )
        )


# --- a late backend -------------------------------------------------------------------


@KINDS
def test_a_tightening_that_meets_an_uncommitted_effect_waits_and_loses(
    owner: Engine, manager_engine: Engine, kind: SettlementKind
) -> None:
    job, candidate = _seed(owner, kind)
    process = Process(manager_engine)
    intent = process.opened(job, kind, candidate)
    before = snapshot(owner, job)
    reached, release = threading.Event(), threading.Event()
    slow = Process(manager_engine, session_class=_pauses_at_commit(reached, release), instance=process.instance)
    settled = _in_thread(lambda: slow.settle(job, candidate, intent))
    try:
        assert reached.wait(timeout=30), "the effect transaction never reached its COMMIT"
        # Neither the closure nor an effect is visible while the transaction is open.
        assert (snapshot(owner, job), _slot(owner, job)) == (before, ("OPEN", 1, None, None))
        tightened = _in_thread(lambda: process.repository.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN))
        _blocked_on_lock(owner, 1)
    finally:
        release.set()

    assert type(settled()) is (Finalized if kind is FINALIZE else SystemFaultFinalized)
    assert tightened() == FenceLost(_id(job))
    assert _slot(owner, job) == ("CLOSED", 2, "COMMITTED", None)
    after = snapshot(owner, job)
    assert [row["state"] for row in after["allocation"]] == ["RELEASED"]
    assert after["listing"][0]["allocated_gpu_count"] == before["listing"][0]["allocated_gpu_count"] - 1


def test_an_intent_that_arrives_after_a_newer_one_writes_nothing(owner: Engine, manager_engine: Engine) -> None:
    job, _ = _seed(owner, FALLBACK, deadline_in=timedelta(hours=1))
    process = Process(manager_engine)
    stale = process.opened(job, FALLBACK, None)
    closed = process.settle(job, None, stale)
    assert type(closed) is NoEffectClosed, closed
    process.repository.acknowledge(closed.closure)
    newer = process.opened(job, FALLBACK, None)
    assert newer.version > stale.version
    before = snapshot(owner, job), _slot(owner, job)

    assert process.settle(job, None, stale) == FenceLost(_id(job))
    assert process.repository.mark_unresolved(stale, UnresolvedReason.COMMIT_UNKNOWN) == FenceLost(_id(job))
    assert process.repository.close_rolled_back(stale) == FenceLost(_id(job))

    assert (snapshot(owner, job), _slot(owner, job)) == before


def test_a_read_during_an_uncommitted_fallback_sees_only_the_open_intent(
    owner: Engine, manager_engine: Engine
) -> None:
    job, _ = _seed(owner, FALLBACK)
    process = Process(manager_engine)
    intent = process.opened(job, FALLBACK, None)
    with pytest.raises(CommitOutcomeUnknown) as caught:
        Process(manager_engine, session_class=_dies_at_commit(owner), instance=process.instance).settle(
            job, None, intent
        )
    reached, release = threading.Event(), threading.Event()
    slow = Process(manager_engine, session_class=_pauses_at_commit(reached, release), instance=process.instance)
    settled = _in_thread(lambda: slow.settle(job, None, intent))
    try:
        assert reached.wait(timeout=30), "the fallback never reached its COMMIT"
        during = process.fallback.reconcile_settlement(caught.value.expected)
    finally:
        release.set()
    assert type(settled()) is SystemFaultFinalized

    assert (during.answer, during.action) == (NotSettled(GraphClass.RUNNING), FenceAction.TIGHTEN)
    assert process.fallback.reconcile_settlement(caught.value.expected).action is FenceAction.FINISHED


# --- liveness -------------------------------------------------------------------------


Pair = tuple[RunningJob, Candidate | None]


def _held_then_free(owner: Engine, engine: Engine, with_candidates: bool) -> tuple[list[Pair], list[Pair]]:
    """Three held Jobs that sort before two free ones; one free Job shares the Listing of a held one.

    A fallback never faults a Job with an on-time candidate, so the due-Job scan is seeded without any.
    """
    jobs: list[Pair] = []
    with owner.begin() as c:
        for seconds, shares_a_listing in ((-500, False), (-400, False), (-300, False), (-200, True), (-100, False)):
            neighbour = jobs[0][0] if shares_a_listing else None
            job = seed_running_job(c, deadline_in=timedelta(seconds=seconds), same_worker_as=neighbour)
            jobs.append((job, add_candidate(c, job) if with_candidates else None))
    held, free = jobs[:3], jobs[3:]
    dead = Process(engine)
    dead.opened(held[0][0], FALLBACK, None)
    dead.repository.mark_unresolved(dead.opened(held[1][0], FALLBACK, None), UnresolvedReason.COMMIT_UNKNOWN)
    dead.repository.close_rolled_back(dead.opened(held[2][0], FALLBACK, None))
    return held, free


def _discovery(engine: Engine) -> PostgresCandidateDiscovery:
    return PostgresCandidateDiscovery(sessionmaker(engine), lock_timeout_ms=_LOCK_MS, statement_timeout_ms=_STATEMENT_MS)


def _held_facts(owner: Engine, held: list[Pair]) -> list[Any]:
    return [(snapshot(owner, job)["job"], snapshot(owner, job)["allocation"], _slot(owner, job)) for job, _ in held]


@pytest.mark.parametrize("scan", ["due-jobs", "candidates"])
def test_held_jobs_ahead_in_a_scan_never_stop_the_jobs_behind_them(
    owner: Engine, manager_engine: Engine, scan: str
) -> None:
    held, free = _held_then_free(owner, manager_engine, with_candidates=scan == "candidates")
    by_id = {_id(job): (job, candidate) for job, candidate in held + free}
    before = _held_facts(owner, held)
    restarted = Process(manager_engine)
    discovery = _discovery(manager_engine)
    seen: list[uuid.UUID] = []
    answers: list[type] = []
    after = None

    for _ in range(len(by_id) + 1):
        if scan == "due-jobs":
            page = discovery.list_due_running_jobs(after, 1)
            found, kind = [item.job_id for item in page.jobs], FALLBACK
        else:
            page = discovery.list_pending_candidates(after, 1)
            found, kind = [item.job_id for item in page.candidates], FINALIZE
        for job_id in found:
            seen.append(job_id)
            job, candidate = by_id[job_id]
            first = restarted.open(job, kind, candidate)
            if type(first) is IntentOpened:
                answers.append(type(restarted.settle(job, candidate, first.intent)))
            else:
                answers.append(type(first))
        if not page.has_more:
            break
        after = page.next_after

    effect = SystemFaultFinalized if scan == "due-jobs" else Finalized
    assert seen == [_id(job) for job, _ in held + free]
    assert answers == [FenceHeld] * 3 + [effect] * 2
    assert [snapshot(owner, job)["allocation"][0]["state"] for job, _ in free] == ["RELEASED"] * 2
    assert _held_facts(owner, held) == before
