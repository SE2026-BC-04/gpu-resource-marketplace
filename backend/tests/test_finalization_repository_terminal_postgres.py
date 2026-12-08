"""TV2-P2B-14: terminal Job graphs (``DEC-P2B-BATCH-CLOSEOUT-02`` C2).

Real PostgreSQL, native ``gpm_manager_app`` login, TV5's canonical policy and limits. The terminal graphs are built
by the disposable-cluster owner, so contradictions that ``finalize_one`` cannot produce can be stored.
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from phase2_pg_support import SIGNATURE, insert_allocation, insert_attempt, insert_signed
from test_finalization_repository_contract_postgres import (
    World,
    assert_invariant_fault,
    finalize,
    name,
    world,  # noqa: F401 - pytest fixture
)
from test_finalization_repository_support import settle, Candidate, RunningJob, manager_engine  # noqa: F401 - pytest fixture
from test_schema_constraints import add_job, add_user

_END = "UPDATE jobs SET status = :s, failure_reason = :f, terminal_at = clock_timestamp() WHERE id = :j"
_RELEASE = "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"
_FREE = "UPDATE gpu_listings SET allocated_gpu_count = 0 WHERE id = :l"


class _Seed:
    """The identities ``phase2_pg_support`` helpers read."""

    def __init__(self, job: RunningJob) -> None:
        self.job_id, self.worker_id = job.job_id, job.worker_id
        self.listing_id, self.key_id = job.listing_id, job.key_id


def end_by_fallback(connection: Connection, job: RunningJob) -> None:
    connection.execute(text(_END), {"s": "FAILED", "f": "SYSTEM_FAULT", "j": job.job_id})
    connection.execute(text(_RELEASE), {"j": job.job_id})
    connection.execute(text(_FREE), {"l": job.listing_id})


def end_with_winner(
    connection: Connection,
    job: RunningJob,
    winner: Candidate,
    *,
    status: str,
    reason: str | None,
    category: str,
    signed_result_id: str | None = None,
    signed_raw: bytes | None = None,
) -> None:
    """The graph of one accepted result, written by the owner."""
    connection.execute(text(_END), {"s": status, "f": reason, "j": job.job_id})
    connection.execute(text(_RELEASE), {"j": job.job_id})
    connection.execute(text(_FREE), {"l": job.listing_id})
    connection.execute(
        text("UPDATE result_inbox SET state = 'ACCEPTED', processed_at = clock_timestamp() WHERE id = :i"),
        {"i": winner.inbox_id},
    )
    insert_signed(
        connection,
        _Seed(job),  # type: ignore[arg-type]
        job.attempt_id,
        result=signed_result_id or winner.payload["result_id"],
        outcome=winner.payload["outcome"],
        reason=winner.payload["failure_reason"],
        raw=signed_raw or winner.raw,
        signature=SIGNATURE,
    )
    connection.execute(
        text(
            "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
            "applied_at, updated_at) VALUES (:j, :w, :c, :c, clock_timestamp(), clock_timestamp())"
        ),
        {"j": job.job_id, "w": job.worker_id, "c": category},
    )


def cancelled_job(world: World, donor: RunningJob) -> str:  # noqa: F811
    """A Job cancelled while QUEUED on the donor's Listing: no execution graph at all."""
    with world.owner.begin() as connection:
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        return add_job(
            connection,
            add_user(connection, "CLIENT"),
            donor.listing_id,
            donor.worker_id,
            {"status": "CANCELLED", "terminal_at": now},
        )


def finalize_for(world: World, job_id: str, candidate: Candidate) -> Any:  # noqa: F811
    receipt = candidate.receipt()
    receipt = dataclasses.replace(receipt, job_id=uuid.UUID(job_id))
    return settle(world.port(), uuid.UUID(job_id), receipt)


# --- consistent terminal graphs -------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "reason", "status", "category"),
    [
        ("SUCCESS", None, "COMPLETED", "SUCCESS"),
        ("FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT"),
        ("FAILED", "JOB_FAULT", "FAILED", "NONE"),
    ],
    ids=["success", "worker-fault", "job-fault"],
)
def test_a_consistent_signed_terminal_graph_is_left_alone(
    world: World, outcome: str, reason: str | None, status: str, category: str  # noqa: F811
) -> None:
    job, winner = world.seed(candidate={"outcome": outcome, "failure_reason": reason})
    with world.owner.begin() as owner:
        end_with_winner(owner, job, winner, status=status, reason=reason, category=category)
    untouched = world.state(job)

    assert name(finalize(world, job, winner.receipt())) == "AlreadyTerminalNoop"
    assert world.state(job) == untouched


def test_a_cancelled_job_without_an_execution_graph_is_left_alone(world: World) -> None:  # noqa: F811
    donor, candidate = world.seed()
    job_id = cancelled_job(world, donor)

    assert name(finalize_for(world, job_id, candidate)) == "AlreadyTerminalNoop"


# --- contradictions fail closed -------------------------------------------------------


@pytest.mark.parametrize(
    ("signed", "ended"),
    [
        (("SUCCESS", None), ("FAILED", "WORKER_FAULT", "SUCCESS")),
        (("FAILED", "JOB_FAULT"), ("FAILED", "WORKER_FAULT", "NONE")),
        (("FAILED", "JOB_FAULT"), ("FAILED", "JOB_FAULT", "WORKER_FAULT")),
        (("FAILED", "WORKER_FAULT"), ("COMPLETED", None, "WORKER_FAULT")),
    ],
    ids=["status", "failure-reason", "category", "completed-over-a-fault"],
)
def test_a_terminal_job_that_contradicts_its_signed_claim_is_a_fault(
    world: World, signed: tuple[str, str | None], ended: tuple[str, str | None, str]  # noqa: F811
) -> None:
    job, winner = world.seed(candidate={"outcome": signed[0], "failure_reason": signed[1]})
    with world.owner.begin() as owner:
        end_with_winner(owner, job, winner, status=ended[0], reason=ended[1], category=ended[2])

    assert_invariant_fault(world, job, winner.receipt(), "TERMINAL_GRAPH_INVALID")


@pytest.mark.parametrize("broken", ["result-id", "envelope"])
def test_a_signed_result_that_is_not_the_accepted_row_is_a_fault(world: World, broken: str) -> None:  # noqa: F811
    job, winner = world.seed()
    changes: dict[str, Any] = (
        {"signed_result_id": str(uuid.uuid4())} if broken == "result-id" else {"signed_raw": winner.raw + b" "}
    )
    with world.owner.begin() as owner:
        end_with_winner(owner, job, winner, status="COMPLETED", reason=None, category="SUCCESS", **changes)

    assert_invariant_fault(world, job, winner.receipt(), "TERMINAL_GRAPH_INVALID")


@pytest.mark.parametrize("path", ["signed", "fallback"])
def test_a_released_allocation_of_another_size_is_a_fault(world: World, path: str) -> None:  # noqa: F811
    job, winner = world.seed()
    with world.owner.begin() as owner:
        if path == "signed":
            end_with_winner(owner, job, winner, status="COMPLETED", reason=None, category="SUCCESS")
        else:
            end_by_fallback(owner, job)
        owner.execute(text("DELETE FROM allocations WHERE job_id = :j"), {"j": job.job_id})
        released = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
        insert_allocation(
            owner, job.job_id, job.listing_id, gpus=2, state="RELEASED", allocated=released, released=released
        )

    assert_invariant_fault(world, job, winner.receipt(), "TERMINAL_GRAPH_INVALID")


def test_a_fallback_without_an_attempt_is_a_fault(world: World) -> None:  # noqa: F811
    donor, candidate = world.seed()
    with world.owner.begin() as owner:
        now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
        job_id = add_job(
            owner,
            add_user(owner, "CLIENT"),
            donor.listing_id,
            donor.worker_id,
            {"status": "FAILED", "failure_reason": "SYSTEM_FAULT", "started_at": now, "terminal_at": now},
        )
        insert_allocation(owner, job_id, donor.listing_id, state="RELEASED", allocated=now, released=now)

    with pytest.raises(Exception) as caught:
        finalize_for(world, job_id, candidate)

    assert getattr(caught.value, "reason", None) == "TERMINAL_GRAPH_INVALID"


@pytest.mark.parametrize("leftover", ["attempt", "released-allocation"])
def test_a_cancelled_job_with_an_execution_graph_is_a_fault(world: World, leftover: str) -> None:  # noqa: F811
    donor, candidate = world.seed()
    job_id = cancelled_job(world, donor)
    with world.owner.begin() as owner:
        if leftover == "attempt":
            insert_attempt(owner, job_id)
        else:
            now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
            insert_allocation(owner, job_id, donor.listing_id, state="RELEASED", allocated=now, released=now)

    with pytest.raises(Exception) as caught:
        finalize_for(world, job_id, candidate)

    assert getattr(caught.value, "reason", None) == "TERMINAL_GRAPH_INVALID"
