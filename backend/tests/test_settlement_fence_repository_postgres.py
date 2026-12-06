"""The ``T1`` / ``T2`` / acknowledgement protocol of the Gate B fence over real PostgreSQL (GBA-2..5, GBA-8, GBA-10).

Port calls run as the native ``gpm_manager_app`` login on the shared unit of work. Without the disposable cluster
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
from sqlalchemy.orm import Session

from gpu_marketplace.repositories.finalization_contract import (
    AlreadyDecidedNoop,
    AlreadyTerminalNoop,
    ClosedAs,
    CommitOutcomeUnknown,
    Finalized,
    FinalizeRolledBack,
    FenceAcknowledged,
    FenceContradiction,
    FenceHeld,
    FenceLost,
    FenceMarked,
    FenceState,
    HousekeepingDeferred,
    HousekeepingSettled,
    IntentAlreadyClosed,
    IntentAlreadyOpen,
    IntentOpened,
    NoEffectClosed,
    OperationIdReused,
    PrecedingPending,
    RejectedCandidate,
    SettlementKind,
    UnresolvedReason,
)
from test_finalization_repository_support import (  # noqa: F401  (fixture)
    Candidate,
    RunningJob,
    add_candidate,
    build_port,
    manager_engine,
    manager_uow,
    seed_running_job,
    settle_rejected,
    snapshot,
)

FINALIZE = SettlementKind.FINALIZE


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


class _LostCommitAck(Session):
    """The COMMIT becomes durable and its answer is lost."""

    def commit(self) -> None:
        super().commit()
        raise ConnectionError("lost")


def seed(owner: Engine, **options: Any) -> tuple[RunningJob, Candidate]:
    with owner.begin() as c:
        job = seed_running_job(c)
        return job, add_candidate(c, job, **options)


def slot(owner: Engine, job: RunningJob) -> tuple[str, int, str | None, str | None]:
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


def job_id(job: RunningJob) -> uuid.UUID:
    return uuid.UUID(job.job_id)


def open_finalize(port: Any, job: RunningJob, candidate: Candidate, operation: uuid.UUID | None = None) -> Any:
    receipt = candidate.receipt()
    return port.open_intent(
        job_id(job), FINALIZE, operation or uuid.uuid4(), inbox_id=receipt.inbox_id, result_id=receipt.result_id
    )


def opened(port: Any, job: RunningJob, candidate: Candidate) -> Any:
    outcome = open_finalize(port, job, candidate)
    assert type(outcome) is IntentOpened, outcome
    return outcome.intent


def no_effect(port: Any, owner: Engine) -> tuple[RunningJob, Any]:
    """A closure without effect: a candidate with an earlier pending row."""
    with owner.begin() as c:
        job = seed_running_job(c)
        add_candidate(c, job, before_deadline=timedelta(seconds=90))
        later = add_candidate(c, job, before_deadline=timedelta(seconds=30))
    intent = opened(port, job, later)
    outcome = port.finalize_one(job_id(job), later.receipt(), intent)
    assert type(outcome) is NoEffectClosed, outcome
    return job, outcome


# --- T1 ---------------------------------------------------------------------------------


def test_opening_makes_the_intent_durable_and_changes_no_business_row(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    before = snapshot(owner, job)

    intent = opened(build_port(manager_uow(manager_engine)), job, candidate)

    assert (intent.version, intent.kind, str(intent.attempt_id)) == (1, FINALIZE, job.attempt_id)
    assert slot(owner, job) == ("OPEN", 1, None, None)
    assert snapshot(owner, job) == before


def test_the_same_identity_resumes_and_every_other_caller_is_held(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)

    assert open_finalize(port, job, candidate, intent.operation_id) == IntentAlreadyOpen(intent)
    assert open_finalize(port, job, candidate) == FenceHeld(job_id(job), FenceState.OPEN)
    other_process = build_port(manager_uow(manager_engine))
    assert open_finalize(other_process, job, candidate, intent.operation_id) == FenceHeld(job_id(job), FenceState.OPEN)
    reused = port.open_intent(job_id(job), SettlementKind.FALLBACK, intent.operation_id)
    assert reused == OperationIdReused(job_id(job))
    assert slot(owner, job) == ("OPEN", 1, None, None)


def test_a_terminal_job_and_a_settled_row_open_no_intent(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    with owner.begin() as c:
        settle_rejected(c, candidate.inbox_id)

    assert open_finalize(port, job, candidate) == AlreadyDecidedNoop(job_id(job), uuid.UUID(candidate.inbox_id))
    assert slot(owner, job) == ("IDLE", 0, None, None)

    finished, winner = seed(owner)
    intent = opened(port, finished, winner)
    port.finalize_one(job_id(finished), winner.receipt(), intent)
    assert open_finalize(port, finished, winner) == AlreadyTerminalNoop(job_id(finished))
    assert slot(owner, finished) == ("CLOSED", 2, "COMMITTED", None)


def test_two_openers_get_one_intent(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    ports = [build_port(manager_uow(manager_engine, lock_timeout_ms=10_000)) for _ in range(2)]
    barrier = threading.Barrier(2)
    results: list[Any] = []

    def attempt(port: Any) -> None:
        barrier.wait(timeout=10)
        results.append(open_finalize(port, job, candidate))

    threads = [threading.Thread(target=attempt, args=(port,)) for port in ports]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert sorted(type(r).__name__ for r in results) == ["FenceHeld", "IntentOpened"]


# --- T2 ---------------------------------------------------------------------------------


def test_finalize_commits_effects_and_closure_together(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)

    assert port.finalize_one(job_id(job), candidate.receipt(), intent) == Finalized(job_id(job))

    assert slot(owner, job) == ("CLOSED", 2, "COMMITTED", None)
    assert snapshot(owner, job)["job"][0]["status"] == "COMPLETED"


@pytest.mark.parametrize("change", ["version", "operation"])
def test_a_stale_intent_writes_nothing(owner: Engine, manager_engine: Engine, change: str) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)
    stale = intent._replace(version=0) if change == "version" else intent._replace(operation_id=uuid.uuid4())
    before = snapshot(owner, job), slot(owner, job)

    assert port.finalize_one(job_id(job), candidate.receipt(), stale) == FenceLost(job_id(job))

    assert (snapshot(owner, job), slot(owner, job)) == before


def test_an_intent_for_another_candidate_is_not_used(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        other = add_candidate(c, job)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)

    with pytest.raises(ValueError, match="intent"):
        port.finalize_one(job_id(job), other.receipt(), intent)


def test_a_decision_without_a_write_closes_no_effect_and_needs_acknowledgement(
    owner: Engine, manager_engine: Engine
) -> None:
    port = build_port(manager_uow(manager_engine))

    job, outcome = no_effect(port, owner)

    assert type(outcome.outcome) is PrecedingPending
    assert outcome.closure.closed_as is ClosedAs.NO_EFFECT
    assert slot(owner, job) == ("CLOSED", 2, "NO_EFFECT", None)
    assert port.acknowledge(outcome.closure) == FenceAcknowledged(job_id(job))
    assert slot(owner, job) == ("IDLE", 3, "NO_EFFECT", None)
    # The answer of the first acknowledgement may be lost: the same one is repeated without a second write.
    assert port.acknowledge(outcome.closure) == FenceAcknowledged(job_id(job))
    assert slot(owner, job) == ("IDLE", 3, "NO_EFFECT", None)


def test_another_process_cannot_acknowledge(owner: Engine, manager_engine: Engine) -> None:
    job, outcome = no_effect(build_port(manager_uow(manager_engine)), owner)

    refused = build_port(manager_uow(manager_engine)).acknowledge(outcome.closure)

    assert refused == FenceHeld(job_id(job), FenceState.CLOSED)
    assert slot(owner, job) == ("CLOSED", 2, "NO_EFFECT", None)


def test_a_closure_the_graph_contradicts_is_tightened_not_acknowledged(
    owner: Engine, manager_engine: Engine
) -> None:
    port = build_port(manager_uow(manager_engine))
    job, outcome = no_effect(port, owner)
    with owner.begin() as c:  # only the owner can do this: it models a write the guards cannot see
        c.execute(
            text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"),
            {"j": job.job_id},
        )

    assert port.acknowledge(outcome.closure) == FenceContradiction(job_id(job))
    assert slot(owner, job) == ("UNRESOLVED", 3, "NO_EFFECT", "CONTRADICTION")


def test_a_binding_mismatch_after_the_intent_stays_held(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)
    receipt = candidate.receipt()
    object.__setattr__(receipt, "result_digest", "sha256:" + "0" * 64)
    outcome = port.finalize_one(job_id(job), receipt, intent)

    assert outcome == RejectedCandidate(job_id(job))
    assert slot(owner, job) == ("UNRESOLVED", 2, None, "CONTRADICTION")


def test_a_lost_commit_answer_names_the_operation(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    instance = uuid.uuid4()
    port = build_port(manager_uow(manager_engine), owner_instance=instance)
    intent = opened(port, job, candidate)
    losing = build_port(manager_uow(manager_engine, session_class=_LostCommitAck), owner_instance=instance)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        losing.finalize_one(job_id(job), candidate.receipt(), intent)

    assert (caught.value.expected.operation_id, caught.value.expected.version) == (intent.operation_id, 1)
    assert slot(owner, job) == ("CLOSED", 2, "COMMITTED", None)


def test_a_lost_answer_of_the_opening_is_read_back(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine, session_class=_LostCommitAck))

    with pytest.raises(CommitOutcomeUnknown) as caught:
        open_finalize(port, job, candidate)

    seen = build_port(manager_uow(manager_engine)).read_fence(job_id(job))
    assert (seen.state, seen.operation_id, seen.version) == (
        FenceState.OPEN,
        caught.value.expected.intent.operation_id,
        1,
    )


def test_only_a_proven_rollback_is_closed_as_rolled_back(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)

    closed = port.close_rolled_back(intent)

    assert closed.closed_as is ClosedAs.ROLLED_BACK
    assert slot(owner, job) == ("CLOSED", 2, "ROLLED_BACK", None)
    assert port.close_rolled_back(intent) == FenceLost(job_id(job))
    assert port.acknowledge(closed) == FenceAcknowledged(job_id(job))
    reopened = port.open_intent(
        job_id(job),
        FINALIZE,
        intent.operation_id,
        inbox_id=intent.inbox_id,
        result_id=intent.result_id,
    )
    assert reopened == IntentAlreadyClosed(job_id(job), ClosedAs.ROLLED_BACK)


def test_an_unresolved_slot_has_no_way_out_in_the_port(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)

    assert port.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN) == FenceMarked(job_id(job))

    assert slot(owner, job) == ("UNRESOLVED", 2, None, "COMMIT_UNKNOWN")
    assert open_finalize(port, job, candidate) == FenceHeld(job_id(job), FenceState.UNRESOLVED)
    assert port.finalize_one(job_id(job), candidate.receipt(), intent) == FenceLost(job_id(job))
    assert port.close_rolled_back(intent) == FenceLost(job_id(job))
    assert port.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN) == FenceLost(job_id(job))


# --- housekeeping and reports -------------------------------------------------------------


def test_housekeeping_defers_a_held_terminal_job(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        add_candidate(c, job, before_deadline=timedelta(seconds=10))
    port = build_port(manager_uow(manager_engine))
    intent = opened(port, job, candidate)
    port.finalize_one(job_id(job), candidate.receipt(), intent)
    with owner.begin() as c:
        c.execute(
            text(
                "UPDATE execution_attempts SET settlement_state = 'UNRESOLVED', "
                "settlement_unresolved_reason = 'CONTRADICTION' WHERE attempt_id = :a"
            ),
            {"a": job.attempt_id},
        )

    assert port.settle_terminal_pending(job_id(job), limit=5) == HousekeepingDeferred(
        job_id(job), FenceState.UNRESOLVED
    )


def test_housekeeping_runs_on_a_finished_terminal_closure(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        add_candidate(c, job, before_deadline=timedelta(seconds=10))
    port = build_port(manager_uow(manager_engine))
    port.finalize_one(job_id(job), candidate.receipt(), opened(port, job, candidate))

    outcome = port.settle_terminal_pending(job_id(job), limit=5)

    assert type(outcome) is HousekeepingSettled and outcome.count == 1


def test_every_call_publishes_its_own_cleanup_report(owner: Engine, manager_engine: Engine) -> None:
    port = build_port(manager_uow(manager_engine))
    with owner.begin() as c:
        job = seed_running_job(c)
        add_candidate(c, job, before_deadline=timedelta(seconds=90))
        later = add_candidate(c, job, before_deadline=timedelta(seconds=30))
    receipt = later.receipt()
    reports: list[Any] = []

    intent = port.open_intent(
        job_id(job), FINALIZE, uuid.uuid4(), inbox_id=receipt.inbox_id, result_id=receipt.result_id,
        report=reports.append,
    ).intent
    closure = port.finalize_one(job_id(job), receipt, intent, report=reports.append).closure
    port.acknowledge(closure, report=reports.append)
    port.read_fence(job_id(job), report=reports.append)

    assert len(reports) == 4


def test_a_refused_commit_of_the_effects_is_a_definite_rollback(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    instance = uuid.uuid4()
    port = build_port(manager_uow(manager_engine), owner_instance=instance)
    intent = opened(port, job, candidate)
    with owner.begin() as c:
        c.execute(
            text(
                "CREATE FUNCTION public.fn_t_refuse() RETURNS trigger LANGUAGE plpgsql AS "
                "$t$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = '23514'; END; $t$"
            )
        )
        c.execute(
            text(
                "CREATE CONSTRAINT TRIGGER trg_t_refuse AFTER INSERT ON public.signed_results "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.fn_t_refuse()"
            )
        )

    outcome = port.finalize_one(job_id(job), candidate.receipt(), intent)

    assert type(outcome) is FinalizeRolledBack and outcome.sqlstate == "23514"
    assert slot(owner, job) == ("OPEN", 1, None, None)
