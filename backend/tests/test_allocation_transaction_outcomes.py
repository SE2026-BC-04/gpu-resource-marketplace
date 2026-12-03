"""P2D-19 UoW result mapping; no outcome may imply an unknown COMMIT rolled back."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from gpu_marketplace.manager.allocation_ports import (
    Allocated, Blocked, CommitOutcomeUnknown, Noop, SignerReadiness,
)
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.unit_of_work import (
    Cleanup, Committed, CommitRolledBack, CommitUnknown, DependencyUnavailable,
)


class FakeUnit:
    def __init__(self, result: object) -> None:
        self.result = result
        self.calls = 0

    def write(self, _work):  # type: ignore[no-untyped-def]
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def inputs():  # type: ignore[no-untyped-def]
    listing_id = uuid4()
    signer = SignerReadiness(
        uuid4(), uuid4(), "a" * 64,
        datetime.now(timezone.utc) + timedelta(minutes=5),
    )
    return listing_id, signer


def test_known_commit_returns_allocated_only_after_clean_release() -> None:
    listing_id, signer = inputs()
    committed = Allocated(uuid4(), uuid4(), uuid4())
    unit = FakeUnit(Committed(committed, Cleanup.CLEAN))
    assert PostgresAllocationTransaction(unit).allocate_one_listing(listing_id, signer) == committed
    assert unit.calls == 1


def test_unknown_commit_carries_the_original_graph_ids() -> None:
    listing_id, signer = inputs()
    intended = Allocated(uuid4(), uuid4(), uuid4())
    unit = FakeUnit(CommitUnknown(None, intended, Cleanup.CLEAN))
    assert PostgresAllocationTransaction(unit).allocate_one_listing(listing_id, signer) == (
        CommitOutcomeUnknown(listing_id, intended.job_id, intended.attempt_id, intended.event_id)
    )


def test_known_commit_with_unclean_release_requires_reconciliation() -> None:
    listing_id, signer = inputs()
    intended = Allocated(uuid4(), uuid4(), uuid4())
    unit = FakeUnit(Committed(intended, Cleanup.UNRESOLVED))
    assert PostgresAllocationTransaction(unit).allocate_one_listing(listing_id, signer) == (
        CommitOutcomeUnknown(listing_id, intended.job_id, intended.attempt_id, intended.event_id)
    )


def test_definite_commit_rollback_is_not_reported_as_allocated() -> None:
    listing_id, signer = inputs()
    unit = FakeUnit(CommitRolledBack("40001", Allocated(uuid4(), uuid4(), uuid4())))
    with pytest.raises(DependencyUnavailable):
        PostgresAllocationTransaction(unit).allocate_one_listing(listing_id, signer)


def test_lock_timeout_is_noop_only_after_clean_rollback() -> None:
    listing_id, signer = inputs()
    clean = FakeUnit(DependencyUnavailable(sqlstate="55P03"))
    assert PostgresAllocationTransaction(clean).allocate_one_listing(listing_id, signer) == Noop("LOCK_BUSY")
    unclean_error = DependencyUnavailable(sqlstate="55P03")
    unclean_error.uow_cleanup = Cleanup.UNRESOLVED
    with pytest.raises(DependencyUnavailable):
        PostgresAllocationTransaction(FakeUnit(unclean_error)).allocate_one_listing(
            listing_id, signer
        )


def test_no_write_with_unknown_cleanup_is_not_reported_clean() -> None:
    listing_id, signer = inputs()
    unit = FakeUnit(Committed(Blocked("SIGNER_NOT_READY"), Cleanup.UNRESOLVED))
    with pytest.raises(DependencyUnavailable):
        PostgresAllocationTransaction(unit).allocate_one_listing(listing_id, signer)
