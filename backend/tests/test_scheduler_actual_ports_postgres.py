"""P2D-23/24: real Manager discovery and TX-ALLOCATE on disposable R2 PostgreSQL.

These are native-port acceptance cases, not production Scheduler composition or
live G1 proof acceptance. TV1 still owns the composed cycle and resource budget.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from time import monotonic, sleep
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, Noop, SignerReadiness
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.allocation_discovery import PostgresListingDiscovery
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

from phase2_pg_support import Phase1Seed, key_raw, seed_phase1
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_listing_allocation_races_postgres import _seed_two_job_listing
from test_schema_constraints import add_job


def _ports(manager: Engine, *, lock_timeout_ms: int = 8_000):
    shared_uow = PostgresUnitOfWork(
        sessionmaker(manager), identity=MANAGER_IDENTITY,
        lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=20_000,
    )
    return PostgresListingDiscovery(shared_uow), PostgresAllocationTransaction(shared_uow)


def _proof(owner, seed: Phase1Seed) -> SignerReadiness:
    now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
    return SignerReadiness(
        worker_id=UUID(seed.worker_id), key_id=UUID(seed.key_id),
        public_key_fingerprint=sha256(key_raw(seed.key_id)).hexdigest(),
        proof_expires_at=now + timedelta(minutes=5),
    )


def _role_waits_for_lock(owner: Engine, role: str) -> bool:
    deadline = monotonic() + 6
    while monotonic() < deadline:
        with owner.connect() as observer:
            blocked = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = :role "
                    "AND wait_event_type = 'Lock' AND state = 'active' "
                    "AND cardinality(pg_blocking_pids(pid)) > 0"
                ),
                {"role": role},
            ).scalar_one()
        if blocked:
            return True
        sleep(0.05)
    return False


def test_bounded_actual_ports_revisit_blocked_head_and_progress_other_listing(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-DRT-03/09, P2D-SCHED-03/05: hints never bypass a FIFO head."""
    with r2_database.begin() as owner:
        blocked, later_job = _seed_two_job_listing(owner)
        tail_job = add_job(owner, blocked.client_id, blocked.listing_id, blocked.worker_id)
        ready = seed_phase1(owner, status="QUEUED")
        paused = seed_phase1(owner, status="QUEUED")
        owner.execute(
            text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
            {"id": paused.listing_id},
        )
        seeds = (blocked, ready, paused)
        proofs = {UUID(seed.worker_id): _proof(owner, seed) for seed in seeds}

    manager = native_engines["gpm_manager_app"]
    discovery, allocation = _ports(manager)
    first = allocation.allocate_one_listing(
        UUID(blocked.listing_id), proofs[UUID(blocked.worker_id)]
    )
    assert isinstance(first, Allocated) and first.job_id == UUID(blocked.job_id)
    # DRT-03: two GPUs remain free after the first 3-GPU reservation.
    # The 4-GPU FIFO head blocks the later 1-GPU Job on this Listing.
    with r2_database.begin() as owner:
        owner.execute(
            text("UPDATE gpu_listings SET total_gpu_count = 5 WHERE id = :id"),
            {"id": blocked.listing_id},
        )
        assert owner.execute(
            text("SELECT total_gpu_count - allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": blocked.listing_id},
        ).scalar_one() == 2
    outcomes: dict[UUID, list[object]] = {UUID(seed.listing_id): [] for seed in seeds}
    cursor = None
    for _ in range(2):
        batch = discovery.discover_listings(cursor=cursor, max_listings=2)
        assert batch.starting_cursor == cursor
        assert 0 < len(batch.locators) <= 2
        for locator in batch.locators:
            outcomes[locator.listing_id].append(
                allocation.allocate_one_listing(
                    locator.listing_id, proofs[locator.worker_id]
                )
            )
        cursor = batch.cursor_after(len(batch.locators))

    assert all(outcomes.values()), "A blocked Listing cannot stop cursor progress"
    assert all(
        result == Blocked("HEAD_DOES_NOT_FIT")
        for result in outcomes[UUID(blocked.listing_id)]
    )
    assert all(
        result == Blocked("LISTING_NOT_ACTIVE")
        for result in outcomes[UUID(paused.listing_id)]
    )
    assert any(
        isinstance(result, Allocated) and result.job_id == UUID(ready.job_id)
        for result in outcomes[UUID(ready.listing_id)]
    )

    # Restart begins at the persisted database state, never a stale in-memory hint.
    restarted = discovery.discover_listings(cursor=None, max_listings=3)
    assert len(restarted.locators) == 3
    for locator in restarted.locators:
        result = allocation.allocate_one_listing(
            locator.listing_id, proofs[locator.worker_id]
        )
        if locator.listing_id == UUID(ready.listing_id):
            assert result == Noop("NO_QUEUED_HEAD")
        else:
            assert isinstance(result, Blocked)

    with r2_database.connect() as observer:
        statuses = {
            row.id: row.status for row in observer.execute(
                text("SELECT id, status FROM jobs WHERE id IN (:blocked, :later, :tail, :ready, :paused)"),
                {"blocked": blocked.job_id, "later": later_job,
                 "tail": tail_job, "ready": ready.job_id,
                 "paused": paused.job_id},
            )
        }
        assert statuses == {
            UUID(blocked.job_id): "RUNNING", later_job: "QUEUED",
            UUID(tail_job): "QUEUED",
            UUID(ready.job_id): "RUNNING", UUID(paused.job_id): "QUEUED",
        }
        for table in ("allocations", "execution_attempts", "execution_outbox"):
            assert observer.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 2
        counters = {
            row.id: row.allocated_gpu_count for row in observer.execute(
                text("SELECT id, allocated_gpu_count FROM gpu_listings")
            )
        }
        assert counters == {
            UUID(blocked.listing_id): 3, UUID(ready.listing_id): 1,
            UUID(paused.listing_id): 0,
        }
    assert manager.pool.checkedout() == 0


@pytest.mark.parametrize("held_lock", ["job", "listing"])
def test_held_head_on_one_listing_does_not_block_an_independent_actual_port(
    r2_database: Engine, native_engines: dict[str, Engine], held_lock: str,
) -> None:
    """P2D-DRT-02/03: another Listing progresses while the head is held."""
    with r2_database.begin() as owner:
        held = seed_phase1(owner, status="QUEUED")
        independent = seed_phase1(owner, status="QUEUED")
        proofs = {
            UUID(seed.listing_id): _proof(owner, seed) for seed in (held, independent)
        }

    manager = native_engines["gpm_manager_app"]
    discovery, allocation = _ports(manager, lock_timeout_ms=15_000)
    batch = discovery.discover_listings(cursor=None, max_listings=2)
    assert {locator.listing_id for locator in batch.locators} == {
        UUID(held.listing_id), UUID(independent.listing_id)
    }

    with r2_database.connect() as blocker:
        block_transaction = blocker.begin()
        try:
            if held_lock == "job":
                blocker.execute(
                    text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"),
                    {"id": held.job_id},
                ).one()
            else:
                # A PAUSE transaction holds the Listing row; rolling it back
                # lets the original FIFO head proceed after the other Listing.
                blocker.execute(
                    text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
                    {"id": held.listing_id},
                )
            with ThreadPoolExecutor(max_workers=2) as executor:
                waiting = executor.submit(
                    allocation.allocate_one_listing, UUID(held.listing_id),
                    proofs[UUID(held.listing_id)],
                )
                try:
                    assert _role_waits_for_lock(r2_database, "gpm_manager_app")
                    other = executor.submit(
                        allocation.allocate_one_listing, UUID(independent.listing_id),
                        proofs[UUID(independent.listing_id)],
                    )
                    result = other.result(timeout=10)
                    assert isinstance(result, Allocated)
                    assert result.job_id == UUID(independent.job_id)
                    assert not waiting.done()
                finally:
                    block_transaction.rollback()
                assert isinstance(waiting.result(timeout=10), Allocated)
        finally:
            if block_transaction.is_active:
                block_transaction.rollback()
    with r2_database.connect() as observer:
        assert observer.execute(text("SELECT count(*) FROM allocations")).scalar_one() == 2
        assert observer.execute(text("SELECT count(*) FROM execution_attempts")).scalar_one() == 2
        assert observer.execute(text("SELECT count(*) FROM execution_outbox")).scalar_one() == 2
    assert manager.pool.checkedout() == 0
