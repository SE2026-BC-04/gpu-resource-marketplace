"""Deterministic properties of the Phase 2D FIFO policy.

These are unit oracles for pure snapshots, not evidence that runtime SQL
selected the authoritative locked head.  TX-ALLOCATE PostgreSQL tests own that
database/lock proof.
"""

from dataclasses import replace
from itertools import permutations
from uuid import UUID

import pytest

from gpu_marketplace.manager.fifo_policy import (
    JobSnapshot,
    ListingSnapshot,
    PolicyAssessment,
    assess_fifo,
    assess_fifo_head,
)


LISTING = UUID(int=100)
# The newest Job deliberately has the smallest UUID. The queue sequence has gaps.
FIRST = JobSnapshot(UUID(int=9), LISTING, "QUEUED", 10, 4)
SECOND = JobSnapshot(UUID(int=4), LISTING, "QUEUED", 40, 1)
THIRD = JobSnapshot(UUID(int=1), LISTING, "QUEUED", 90, 2)
JOB_ORDERS = tuple(permutations((FIRST, SECOND, THIRD)))


@pytest.mark.parametrize("jobs", JOB_ORDERS, ids=lambda jobs: "-".join(str(j.enqueue_seq) for j in jobs))
@pytest.mark.parametrize("free", range(7))
def test_permutation_and_capacity_cannot_change_the_fifo_head(
    jobs: tuple[JobSnapshot, ...], free: int,
) -> None:
    listing = ListingSnapshot(LISTING, "ACTIVE", 6, 6 - free)
    decision = assess_fifo(listing, jobs)

    assert decision.head is FIRST
    assert decision.available_gpu_count == free
    assert decision == assess_fifo_head(listing, FIRST)
    if free < 4:
        assert decision.assessment is PolicyAssessment.HEAD_DOES_NOT_FIT
    else:
        assert decision.assessment is PolicyAssessment.ELIGIBLE


@pytest.mark.parametrize("jobs", JOB_ORDERS, ids=lambda jobs: "-".join(str(j.enqueue_seq) for j in jobs))
@pytest.mark.parametrize("cancelled_count", range(4))
def test_cancelling_a_prefix_advances_to_the_first_remaining_head(
    jobs: tuple[JobSnapshot, ...], cancelled_count: int,
) -> None:
    ordered = (FIRST, SECOND, THIRD)
    cancelled_ids = {job.job_id for job in ordered[:cancelled_count]}
    snapshots = tuple(replace(job, status="CANCELLED") if job.job_id in cancelled_ids else job
                      for job in jobs)
    listing = ListingSnapshot(LISTING, "ACTIVE", 6, 0)

    result = assess_fifo(listing, snapshots)

    if cancelled_count == len(ordered):
        assert result.head is None
        assert result.assessment is PolicyAssessment.EMPTY
    else:
        assert result.head is ordered[cancelled_count]
        assert result.assessment is PolicyAssessment.ELIGIBLE


@pytest.mark.parametrize("free", range(7))
def test_pausing_overrides_both_empty_and_fitting_fifo_cases(free: int) -> None:
    listing = ListingSnapshot(LISTING, "PAUSED", 6, 6 - free)

    for jobs in ((), (SECOND, FIRST, THIRD)):
        result = assess_fifo(listing, jobs)
        assert result.assessment is PolicyAssessment.LISTING_NOT_ACTIVE
        assert result.head is None
        assert result.available_gpu_count == free


def test_running_and_terminal_rows_with_smaller_sequences_are_ignored() -> None:
    jobs = (
        JobSnapshot(UUID(int=20), LISTING, "RUNNING", -10, 1),
        JobSnapshot(UUID(int=21), LISTING, "COMPLETED", -9, 1),
        JobSnapshot(UUID(int=22), LISTING, "FAILED", -8, 1),
        JobSnapshot(UUID(int=23), LISTING, "CANCELLED", -7, 1),
        FIRST,
    )

    result = assess_fifo(ListingSnapshot(LISTING, "ACTIVE", 6, 0), jobs)

    assert result.head is FIRST
    assert result.assessment is PolicyAssessment.ELIGIBLE


def test_signed_bigint_enqueue_sequence_boundaries_keep_fifo_order() -> None:
    minimum = JobSnapshot(UUID(int=30), LISTING, "QUEUED", -(2**63), 1)
    maximum = JobSnapshot(UUID(int=31), LISTING, "QUEUED", 2**63 - 1, 1)

    result = assess_fifo(
        ListingSnapshot(LISTING, "ACTIVE", 2, 0),
        (maximum, minimum),
    )

    assert result.head is minimum


@pytest.mark.parametrize("sequence", [-(2**63) - 1, 2**63])
def test_enqueue_sequence_outside_signed_bigint_is_rejected(sequence: int) -> None:
    with pytest.raises(ValueError, match="enqueue_seq"):
        JobSnapshot(UUID(int=32), LISTING, "QUEUED", sequence, 1)
