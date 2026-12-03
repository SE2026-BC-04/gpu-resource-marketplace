"""TV2-P2B-14: post-terminal housekeeping (``IF-7``, ``DEC-P2B-BATCH-CLOSEOUT-02`` A1/A2).

Real PostgreSQL and native ``gpm_manager_app`` login; parser limits and transaction bounds are test values.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    HousekeepingExpectation,
    HousekeepingRolledBack,
    SettlementInvariantBroken,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_finalization_repository_contract_postgres import (
    World,
    _LostCommitAck,
    finalize,
    name,
    world,  # noqa: F401 - pytest fixture
)
from test_finalization_repository_support import (  # noqa: F401 - pytest fixture
    Candidate,
    RunningJob,
    inbox_row,
    manager_engine,
    seed_running_job,
    settle_rejected,
)
from test_finalization_repository_terminal_postgres import cancelled_job, end_by_fallback, end_with_winner

SECONDS = (50, 40, 30, 20)


def settle(world: World, job_id: str, *, limit: int = 10, **uow: Any) -> Any:  # noqa: F811
    return world.port(**uow).settle_terminal_pending(uuid.UUID(job_id), limit=limit)


def won(world: World, others: int = 2) -> tuple[RunningJob, Candidate, list[Candidate]]:  # noqa: F811
    """A Job finalized by its earliest candidate, with ``others`` later rows still pending (oldest first)."""
    from datetime import timedelta

    job, winner = world.seed(candidate={"before_deadline": timedelta(seconds=SECONDS[0])})
    rest = [world.add(job, before_deadline=timedelta(seconds=s)) for s in SECONDS[1 : others + 1]]
    assert name(finalize(world, job, winner.receipt())) == "Finalized"
    return job, winner, rest


def business(state: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in state.items() if key != "inbox"}


def settled(state: dict[str, Any], candidate: Candidate) -> tuple[str, str | None]:
    row = inbox_row(state, candidate.inbox_id)
    return row["state"], row["rejection_code"]


def test_the_nonwinners_of_a_verified_result_are_not_selected(world: World) -> None:  # noqa: F811
    job, winner, rest = won(world)
    before = world.state(job)

    result = settle(world, job.job_id)

    assert name(result) == "HousekeepingSettled"
    assert (str(result.job_id), result.count, result.rejection_code, result.has_more) == (
        job.job_id, 2, "NOT_SELECTED", False,
    )
    state = world.state(job)
    assert [settled(state, c) for c in rest] == [("REJECTED", "NOT_SELECTED")] * 2
    instants = {inbox_row(state, c.inbox_id)["processed_at"] for c in rest}
    assert len(instants) == 1
    assert instants.pop() > state["job"][0]["terminal_at"]
    assert business(state) == business(before)
    assert inbox_row(state, winner.inbox_id) == inbox_row(before, winner.inbox_id)


def test_native_terminal_housekeeping_forwards_checkout_cleanup_report(world: World) -> None:  # noqa: F811
    job, _ = world.seed()
    with world.owner.begin() as owner:
        end_by_fallback(owner, job)
    reports = []

    result = world.port().settle_terminal_pending(
        uuid.UUID(job.job_id), limit=10, report=reports.append
    )

    assert name(result) == "HousekeepingSettled"
    assert len(reports) == 1
    assert reports[0].disposition is CleanupDisposition.CLEAN
    assert reports[0].evidence == frozenset(
        {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
    )


def test_a_fallback_leaves_its_rows_already_terminal(world: World) -> None:  # noqa: F811
    job, candidate = world.seed()
    with world.owner.begin() as owner:
        end_by_fallback(owner, job)
    before = world.state(job)

    result = settle(world, job.job_id)

    assert (name(result), result.count, result.rejection_code) == ("HousekeepingSettled", 1, "ALREADY_TERMINAL")
    state = world.state(job)
    assert settled(state, candidate) == ("REJECTED", "ALREADY_TERMINAL")
    assert business(state) == business(before)


def test_one_call_settles_at_most_the_bound_oldest_first(world: World) -> None:  # noqa: F811
    job, _, rest = won(world, others=3)

    first = settle(world, job.job_id, limit=2)

    assert (first.count, first.has_more) == (2, True)
    state = world.state(job)
    assert [settled(state, c)[0] for c in rest] == ["REJECTED", "REJECTED", "PENDING"]
    second = settle(world, job.job_id, limit=1)
    assert (second.count, second.has_more) == (1, False)
    assert name(settle(world, job.job_id)) == "HousekeepingNoWork"


def test_existing_codes_are_preserved(world: World) -> None:  # noqa: F811
    job, _, (decided, pending) = won(world)
    with world.owner.begin() as owner:
        settle_rejected(owner, decided.inbox_id, "INVALID_SIGNATURE")
    before = world.state(job)

    assert settle(world, job.job_id).count == 1

    state = world.state(job)
    assert inbox_row(state, decided.inbox_id) == inbox_row(before, decided.inbox_id)
    assert settled(state, pending) == ("REJECTED", "NOT_SELECTED")


def test_a_late_row_of_a_terminal_job_is_settled_too(world: World) -> None:  # noqa: F811
    from datetime import timedelta

    job, _, _ = won(world, others=0)
    late = world.add(job, before_deadline=timedelta(seconds=-5))

    assert settle(world, job.job_id).count == 1
    assert settled(world.state(job), late) == ("REJECTED", "NOT_SELECTED")


def test_a_running_job_is_not_touched(world: World) -> None:  # noqa: F811
    job, _ = world.seed()
    untouched = world.state(job)

    assert name(settle(world, job.job_id)) == "HousekeepingNotTerminal"
    assert world.state(job) == untouched


def test_a_cancelled_job_has_no_work(world: World) -> None:  # noqa: F811
    donor, _ = world.seed()

    assert name(settle(world, cancelled_job(world, donor))) == "HousekeepingNoWork"


def test_an_unknown_job_is_a_fault(world: World) -> None:  # noqa: F811
    world.seed()

    with pytest.raises(SettlementInvariantBroken) as caught:
        settle(world, str(uuid.uuid4()))

    assert caught.value.reason == "JOB_NOT_FOUND"


def test_a_pending_row_without_result_id_blocks_the_whole_batch(world: World) -> None:  # noqa: F811
    """Even beyond the bound: nothing of the Job is written."""
    from datetime import timedelta

    job, _, _ = won(world, others=1)
    world.add(job, before_deadline=timedelta(seconds=5), null_result_id=True)
    untouched = world.state(job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        settle(world, job.job_id, limit=1)

    assert caught.value.reason == "PENDING_ROW_WITHOUT_RESULT_ID"
    assert world.state(job) == untouched


def test_a_contradictory_terminal_graph_writes_nothing(world: World) -> None:  # noqa: F811
    job, winner = world.seed()
    with world.owner.begin() as owner:
        end_with_winner(owner, job, winner, status="COMPLETED", reason=None, category="NONE")
    world.add(job)
    untouched = world.state(job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        settle(world, job.job_id)

    assert caught.value.reason == "TERMINAL_GRAPH_INVALID"
    assert world.state(job) == untouched


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, None])
def test_the_bound_is_a_required_positive_integer(world: World, limit: object) -> None:  # noqa: F811
    job, _, _ = won(world, others=1)
    untouched = world.state(job)

    with pytest.raises(ValueError):
        settle(world, job.job_id, limit=limit)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        world.port().settle_terminal_pending(uuid.UUID(job.job_id))

    assert world.state(job) == untouched


def test_the_listing_lock_is_taken_first(world: World) -> None:  # noqa: F811
    job, _, _ = won(world, others=1)
    untouched = world.state(job)

    with world.owner.connect() as holder:
        transaction = holder.begin()
        try:
            holder.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": job.listing_id})
            with pytest.raises(DependencyUnavailable) as caught:
                settle(world, job.job_id, lock_timeout_ms=200)
        finally:
            transaction.rollback()

    assert caught.value.sqlstate == "55P03"
    assert world.state(job) == untouched


def test_a_commit_postgresql_refuses_is_reported_rolled_back(world: World) -> None:  # noqa: F811
    job, _, (row,) = won(world, others=1)
    world.run(
        "CREATE FUNCTION public.fn_p2b14_defer() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '23514'; END $$"
    )
    world.run(
        "CREATE CONSTRAINT TRIGGER trg_p2b14_defer AFTER UPDATE ON public.result_inbox "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.fn_p2b14_defer()"
    )
    untouched = world.state(job)

    result = settle(world, job.job_id)

    assert type(result) is HousekeepingRolledBack
    assert result.sqlstate == "23514"
    assert result.expected == HousekeepingExpectation(uuid.UUID(job.job_id), (uuid.UUID(row.inbox_id),), "NOT_SELECTED")
    assert world.state(job) == untouched


def test_a_lost_commit_acknowledgement_carries_the_batch_identity(world: World) -> None:  # noqa: F811
    job, _, (row,) = won(world, others=1)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        settle(world, job.job_id, session_class=_LostCommitAck)

    assert caught.value.__suppress_context__
    assert caught.value.expected == HousekeepingExpectation(
        uuid.UUID(job.job_id), (uuid.UUID(row.inbox_id),), "NOT_SELECTED"
    )
    assert settled(world.state(job), row) == ("REJECTED", "NOT_SELECTED")
    assert world.manager.pool.checkedout() == 0
