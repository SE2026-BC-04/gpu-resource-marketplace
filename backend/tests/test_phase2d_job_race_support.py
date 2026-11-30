"""Prove the snapshot assertion rejects broken fixtures without invoking SQL."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

import pytest

from phase2d_job_race_support import (
    AllocationRow,
    AttemptRow,
    HeadStatus,
    JobRaceSnapshot,
    OutboxRow,
    assert_cancel_first_snapshot,
    assert_head_race_snapshot,
)


LISTING, HEAD, LATER, ATTEMPT, EVENT = (UUID(int=value) for value in range(1, 6))
DEADLINE = datetime(2026, 11, 29, tzinfo=UTC)


def snapshot() -> JobRaceSnapshot:
    return JobRaceSnapshot(
        listing_id=LISTING,
        total_gpu_count=4,
        allocated_gpu_count=3,
        job_statuses={HEAD: "RUNNING", LATER: "QUEUED"},
        allocations=(AllocationRow(HEAD, LISTING, 3, "ACTIVE", None),),
        attempts=(AttemptRow(HEAD, ATTEMPT, DEADLINE),),
        outbox=(OutboxRow(ATTEMPT, EVENT, "EXECUTE_JOB", "PENDING", 0),),
    )


def check(state: JobRaceSnapshot, head_status: HeadStatus = "RUNNING") -> None:
    assert_head_race_snapshot(
        state,
        head_id=HEAD,
        head_status=head_status,
        requested_gpu_count=3,
        later_job_ids=(LATER,),
    )


def test_accepts_one_graph_for_the_original_head() -> None:
    check(snapshot())


def test_accepts_replacement_head_when_cancel_commits_before_selection() -> None:
    after_cancel = JobRaceSnapshot(
        listing_id=LISTING,
        total_gpu_count=4,
        allocated_gpu_count=3,
        job_statuses={HEAD: "CANCELLED", LATER: "RUNNING"},
        allocations=(AllocationRow(LATER, LISTING, 3, "ACTIVE", None),),
        attempts=(AttemptRow(LATER, ATTEMPT, DEADLINE),),
        outbox=(OutboxRow(ATTEMPT, EVENT, "EXECUTE_JOB", "PENDING", 0),),
    )

    assert_cancel_first_snapshot(
        after_cancel,
        cancelled_head_id=HEAD,
        replacement_head_id=LATER,
        requested_gpu_count=3,
    )

    invalid = replace(after_cancel, job_statuses={HEAD: "CANCELLED", LATER: "QUEUED"})
    with pytest.raises(AssertionError, match="unexpected Job state or FIFO bypass"):
        assert_cancel_first_snapshot(
            invalid,
            cancelled_head_id=HEAD,
            replacement_head_id=LATER,
            requested_gpu_count=3,
        )


@pytest.mark.parametrize("head_status", ["QUEUED", "CANCELLED"])
def test_no_write_paths_require_empty_graph(head_status: HeadStatus) -> None:
    settled = JobRaceSnapshot(LISTING, 4, 0, {HEAD: head_status, LATER: "QUEUED"})

    check(settled, head_status)

    leaked_attempt = replace(settled, attempts=(AttemptRow(HEAD, ATTEMPT, DEADLINE),))
    with pytest.raises(AssertionError, match="unexpected Allocation, Attempt or Outbox"):
        check(leaked_attempt, head_status)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"job_statuses": {HEAD: "RUNNING", LATER: "RUNNING"}}, "FIFO bypass", id="later-started"),
        pytest.param({"allocated_gpu_count": 2}, "ACTIVE rows differ", id="counter-drift"),
        pytest.param({"total_gpu_count": 2}, "out of bounds", id="overcommit"),
        pytest.param({"outbox": ()}, "exactly one", id="missing-outbox"),
        pytest.param(
            {
                "total_gpu_count": 8,
                "allocated_gpu_count": 6,
                "allocations": (AllocationRow(HEAD, LISTING, 3, "ACTIVE", None),) * 2,
            },
            "exactly one",
            id="duplicate-allocation",
        ),
        pytest.param(
            {
                "attempts": (
                    AttemptRow(HEAD, ATTEMPT, DEADLINE),
                    AttemptRow(HEAD, UUID(int=6), DEADLINE),
                )
            },
            "exactly one",
            id="duplicate-attempt",
        ),
        pytest.param(
            {"allocations": (AllocationRow(HEAD, UUID(int=6), 3, "ACTIVE", None),)},
            "not bound",
            id="wrong-listing",
        ),
        pytest.param(
            {"attempts": (AttemptRow(LATER, ATTEMPT, DEADLINE),)},
            "another Job",
            id="wrong-job",
        ),
        pytest.param(
            {"outbox": (OutboxRow(UUID(int=6), EVENT, "EXECUTE_JOB", "PENDING", 0),)},
            "another Attempt",
            id="wrong-attempt",
        ),
        pytest.param(
            {"outbox": (OutboxRow(ATTEMPT, EVENT, "OTHER", "PENDING", 0),)},
            "unexpected Outbox event type",
            id="wrong-event-type",
        ),
        pytest.param(
            {"allocations": (AllocationRow(HEAD, LISTING, 3, "ACTIVE", DEADLINE),)},
            "not bound",
            id="active-allocation-released",
        ),
        pytest.param(
            {"outbox": (OutboxRow(ATTEMPT, EVENT, "EXECUTE_JOB", "ACKED", 0),)},
            "not pending",
            id="wrong-outbox-state",
        ),
        pytest.param(
            {"outbox": (OutboxRow(ATTEMPT, EVENT, "EXECUTE_JOB", "PENDING", 1),)},
            "lease version",
            id="wrong-outbox-version",
        ),
    ],
)
def test_rejects_invalid_committed_snapshots(changes: dict[str, object], message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        check(replace(snapshot(), **changes))
