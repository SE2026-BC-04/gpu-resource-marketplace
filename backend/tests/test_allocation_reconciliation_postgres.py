"""P2D-20 durable graph read using the native Manager role on a disposable DB."""

from uuid import UUID, uuid4

import pytest
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationNotCommitted,
    AllocationUnknown,
    PostgresAllocationReconciliation,
)
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY, DependencyUnavailable, PostgresUnitOfWork,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from phase2_pg_support import (
    insert_allocation,
    insert_attempt,
    insert_outbox,
    row_counts,
    seed_phase1,
)
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401


def reader(engine: Engine) -> PostgresAllocationReconciliation:
    return PostgresAllocationReconciliation(
        PostgresUnitOfWork(
            sessionmaker(engine),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=1_500,
            statement_timeout_ms=7_000,
        )
    )


def test_native_manager_reads_complete_and_released_graph_without_writes(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner)
        attempt_id = insert_attempt(owner, seed.job_id)
        insert_allocation(owner, seed.job_id, seed.listing_id)
        event_id = insert_outbox(owner, seed, attempt_id)
        before = row_counts(owner)

    expected = tuple(UUID(value) for value in (seed.listing_id, seed.job_id, attempt_id, event_id))
    adapter = reader(native_engines["gpm_manager_app"])
    assert adapter.reconcile_allocation(expected=expected) == AllocationCommitted(
        expected[1], expected[2], expected[3], "RUNNING", "ACTIVE"
    )
    wrong_event = (*expected[:3], uuid4())
    assert adapter.reconcile_allocation(expected=wrong_event) == AllocationUnknown()
    assert adapter.reconcile_allocation(expected=(uuid4(), *expected[1:])) == AllocationUnknown()
    assert adapter.reconcile_allocation(expected=(*expected[:2], uuid4(), expected[3])) == AllocationUnknown()

    with r2_database.begin() as owner:
        owner.execute(
            text("UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :job"),
            {"job": seed.job_id},
        )
        owner.execute(
            text(
                "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() "
                "WHERE job_id = :job"
            ),
            {"job": seed.job_id},
        )
    assert adapter.reconcile_allocation(expected=expected) == AllocationCommitted(
        expected[1], expected[2], expected[3], "COMPLETED", "RELEASED"
    )
    with r2_database.connect() as owner:
        assert row_counts(owner) == before
    assert native_engines["gpm_manager_app"].pool.checkedout() == 0


def test_native_queued_absent_and_partial_graph_fail_closed(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        queued = seed_phase1(owner, status="QUEUED")
        partial = seed_phase1(owner)
        partial_attempt = insert_attempt(owner, partial.job_id)
        insert_allocation(owner, partial.job_id, partial.listing_id)
    adapter = reader(native_engines["gpm_manager_app"])
    queued_expected = (UUID(queued.listing_id), UUID(queued.job_id), uuid4(), uuid4())
    partial_expected = (UUID(partial.listing_id), UUID(partial.job_id), UUID(partial_attempt), uuid4())

    assert adapter.reconcile_allocation(expected=queued_expected) == AllocationNotCommitted()
    assert adapter.reconcile_allocation(expected=partial_expected) == AllocationUnknown()
    assert native_engines["gpm_manager_app"].pool.checkedout() == 0


def test_native_contradictory_running_released_graph_is_unknown(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner)
        attempt_id = insert_attempt(owner, seed.job_id)
        released_at = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
        insert_allocation(
            owner,
            seed.job_id,
            seed.listing_id,
            state="RELEASED",
            released=released_at,
        )
        event_id = insert_outbox(owner, seed, attempt_id)

    expected = tuple(
        UUID(value) for value in (seed.listing_id, seed.job_id, attempt_id, event_id)
    )
    manager = native_engines["gpm_manager_app"]
    assert reader(manager).reconcile_allocation(expected=expected) == AllocationUnknown()
    assert manager.pool.checkedout() == 0


def test_native_read_fault_is_sanitized_and_does_not_return_a_classification(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        queued = seed_phase1(owner, status="QUEUED")
    expected = (UUID(queued.listing_id), UUID(queued.job_id), uuid4(), uuid4())
    manager = native_engines["gpm_manager_app"]
    with r2_database.connect() as blocker, blocker.begin():
        blocker.execute(text("LOCK TABLE jobs IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(DependencyUnavailable) as caught:
            reader(manager).reconcile_allocation(expected=expected)
        assert caught.value.sqlstate == "55P03"
    assert manager.pool.checkedout() == 0
