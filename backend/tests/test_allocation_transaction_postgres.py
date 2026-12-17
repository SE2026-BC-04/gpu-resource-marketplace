"""P2D-19 restricted-Manager TX-ALLOCATE against disposable PostgreSQL."""

from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, Noop, SignerReadiness
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationUnknown,
    PostgresAllocationReconciliation,
)
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.unit_of_work import (
    Cleanup,
    DependencyUnavailable,
    MANAGER_IDENTITY,
    PostgresUnitOfWork,
)
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from phase2_pg_support import key_raw, seed_phase1
from test_schema_constraints import add_job


def adapter(
    engine: Engine, *, lock_timeout_ms: int = 1_500, statement_timeout_ms: int = 7_000
) -> PostgresAllocationTransaction:
    return PostgresAllocationTransaction(
        PostgresUnitOfWork(
            sessionmaker(engine),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
    )


def reconciliation_adapter(engine: Engine) -> PostgresAllocationReconciliation:
    return PostgresAllocationReconciliation(
        PostgresUnitOfWork(
            sessionmaker(engine),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=1_500,
            statement_timeout_ms=7_000,
        )
    )


def signer(owner, seed, *, key_id=None) -> SignerReadiness:  # type: ignore[no-untyped-def]
    now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
    return SignerReadiness(
        worker_id=UUID(seed.worker_id),
        key_id=key_id or UUID(seed.key_id),
        public_key_fingerprint=sha256(key_raw(seed.key_id)).hexdigest(),
        proof_expires_at=now + timedelta(minutes=5),
    )


def add_large_job(owner, seed) -> str:  # type: ignore[no-untyped-def]
    job_id = uuid4()
    owner.execute(
        text(
            "INSERT INTO jobs (id, client_id, listing_id, worker_id, "
            "requested_gpu_count, duration_seconds, submitted_at, correlation_id) "
            "VALUES (:id, :client_id, :listing_id, :worker_id, "
            "100, 60, clock_timestamp(), :correlation_id)"
        ),
        {
            "id": job_id,
            "client_id": seed.client_id,
            "listing_id": seed.listing_id,
            "worker_id": seed.worker_id,
            "correlation_id": uuid4(),
        },
    )
    return str(job_id)


def test_native_allocate_writes_one_complete_graph_and_fixed_payload(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)
    result = adapter(native_engines["gpm_manager_app"]).allocate_one_listing(
        UUID(seed.listing_id), proof
    )
    assert isinstance(result, Allocated)
    assert result.job_id == UUID(seed.job_id)
    with r2_database.connect() as owner:
        listing = owner.execute(
            text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).one()
        job = owner.execute(
            text("SELECT status, started_at FROM jobs WHERE id = :id"), {"id": seed.job_id}
        ).one()
        allocation = owner.execute(
            text("SELECT job_id, listing_id, gpu_count, state FROM allocations WHERE job_id = :id"),
            {"id": seed.job_id},
        ).one()
        attempt = owner.execute(
            text("SELECT attempt_id, started_at, finish_due_at, hard_deadline_at FROM execution_attempts WHERE job_id = :id"),
            {"id": seed.job_id},
        ).one()
        event = owner.execute(
            text("SELECT event_id, attempt_id, state, dispatch_payload FROM execution_outbox WHERE attempt_id = :id"),
            {"id": result.attempt_id},
        ).one()
    assert listing.allocated_gpu_count == 1
    assert job.status == "RUNNING" and job.started_at == attempt.started_at
    assert tuple(allocation) == (UUID(seed.job_id), UUID(seed.listing_id), 1, "ACTIVE")
    assert attempt.attempt_id == result.attempt_id
    assert attempt.hard_deadline_at == attempt.finish_due_at + timedelta(seconds=120)
    assert event.event_id == result.event_id and event.attempt_id == result.attempt_id
    assert event.state == "PENDING"
    assert set(event.dispatch_payload) == {
        "outbox_event_id", "job_id", "attempt_id", "worker_id", "listing_id",
        "gpu_count", "duration_seconds", "simulation_input", "finish_due_at", "hard_deadline_at",
    }
    assert event.dispatch_payload["simulation_input"] == {"workload_profile": "demo-v1"}
    assert native_engines["gpm_manager_app"].pool.checkedout() == 0


def test_native_allocate_ids_reconcile_and_cannot_create_a_second_graph(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)

    manager = native_engines["gpm_manager_app"]
    allocated = adapter(manager).allocate_one_listing(UUID(seed.listing_id), proof)
    assert isinstance(allocated, Allocated)
    assert allocated.job_id == UUID(seed.job_id)

    expected = (
        UUID(seed.listing_id),
        allocated.job_id,
        allocated.attempt_id,
        allocated.event_id,
    )
    reconcile = reconciliation_adapter(manager)
    assert reconcile.reconcile_allocation(expected=expected) == AllocationCommitted(
        allocated.job_id,
        allocated.attempt_id,
        allocated.event_id,
        "RUNNING",
        "ACTIVE",
    )

    for index in range(4):
        wrong_identity = list(expected)
        wrong_identity[index] = uuid4()
        assert reconcile.reconcile_allocation(
            expected=tuple(wrong_identity)  # type: ignore[arg-type]
        ) == AllocationUnknown()

    assert adapter(manager).allocate_one_listing(UUID(seed.listing_id), proof) == Noop(
        "NO_QUEUED_HEAD"
    )
    with r2_database.connect() as owner:
        graph_counts = owner.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM allocations WHERE job_id = :job_id), "
                "(SELECT count(*) FROM execution_attempts WHERE job_id = :job_id), "
                "(SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt_id "
                "AND event_id = :event_id)"
            ),
            {
                "job_id": allocated.job_id,
                "attempt_id": allocated.attempt_id,
                "event_id": allocated.event_id,
            },
        ).one()
        assert tuple(graph_counts) == (1, 1, 1)
        assert owner.execute(
            text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).scalar_one() == 1
    assert manager.pool.checkedout() == 0


def test_native_missing_listing_returns_noop_without_a_write(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)
    result = adapter(native_engines["gpm_manager_app"]).allocate_one_listing(uuid4(), proof)
    assert result == Noop("LISTING_NOT_FOUND")
    with r2_database.connect() as owner:
        assert owner.execute(text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}).scalar_one() == "QUEUED"
        assert owner.execute(text("SELECT count(*) FROM allocations")).scalar_one() == 0


def test_native_blocked_head_does_not_allocate_smaller_later_job(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        owner.execute(
            text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": seed.job_id},
        )
        large = add_large_job(owner, seed)
        later = add_job(owner, seed.client_id, seed.listing_id, seed.worker_id)
        proof = signer(owner, seed)
    result = adapter(native_engines["gpm_manager_app"]).allocate_one_listing(UUID(seed.listing_id), proof)
    assert result == Blocked("HEAD_DOES_NOT_FIT")
    with r2_database.connect() as owner:
        statuses = owner.execute(
            text("SELECT id, status FROM jobs WHERE id IN (:first, :later)"),
            {"first": large, "later": later},
        ).all()
        assert {row.id: row.status for row in statuses} == {
            UUID(large): "QUEUED", UUID(later): "QUEUED",
        }
        assert owner.execute(text("SELECT count(*) FROM allocations")).scalar_one() == 0


@pytest.mark.parametrize("held_lock", ["worker", "listing"])
def test_native_lock_timeout_rolls_back_without_a_graph(
    r2_database: Engine, native_engines: dict[str, Engine], held_lock: str,
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)
    manager = native_engines["gpm_manager_app"]
    with r2_database.connect() as blocker, blocker.begin():
        if held_lock == "worker":
            blocker.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:worker AS text), 0))"),
                {"worker": seed.worker_id},
            )
        else:
            blocker.execute(
                text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"),
                {"id": seed.listing_id},
            )
        assert adapter(manager).allocate_one_listing(UUID(seed.listing_id), proof) == Noop("LOCK_BUSY")
    with r2_database.connect() as owner:
        assert owner.execute(text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"), {"id": seed.listing_id}).scalar_one() == 0
        assert owner.execute(text("SELECT count(*) FROM allocations")).scalar_one() == 0
    assert manager.pool.checkedout() == 0


def test_native_two_managers_reserve_the_head_once(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)
    manager = native_engines["gpm_manager_app"]
    barrier = Barrier(2)

    def run_one():  # type: ignore[no-untyped-def]
        barrier.wait(timeout=10)
        return adapter(manager).allocate_one_listing(UUID(seed.listing_id), proof)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run_one)
        second = executor.submit(run_one)
        outcomes = (first.result(timeout=15), second.result(timeout=15))
    assert sum(isinstance(outcome, Allocated) for outcome in outcomes) == 1
    assert sum(isinstance(outcome, Noop) for outcome in outcomes) == 1
    with r2_database.connect() as owner:
        assert owner.execute(text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"), {"id": seed.listing_id}).scalar_one() == 1
        for table in ("allocations", "execution_attempts", "execution_outbox"):
            assert owner.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 1
    assert manager.pool.checkedout() == 0


@pytest.mark.parametrize(
    ("setup", "expected_type", "reason"),
    [
        ("paused", Blocked, "LISTING_NOT_ACTIVE"),
        ("empty", Noop, "NO_QUEUED_HEAD"),
        ("too_large", Blocked, "HEAD_DOES_NOT_FIT"),
        ("bad_signer", Blocked, "SIGNER_NOT_READY"),
        ("wrong_worker", Blocked, "SIGNER_NOT_READY"),
        ("wrong_fingerprint", Blocked, "SIGNER_NOT_READY"),
        ("two_keys", Blocked, "SIGNER_NOT_READY"),
        ("expired", Blocked, "SIGNER_NOT_READY"),
    ],
)
def test_native_precedence_keeps_queued_job_and_no_graph(
    r2_database: Engine, native_engines: dict[str, Engine],
    setup: str, expected_type: type, reason: str,
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(
            owner, seed,
            key_id=uuid4() if setup in {"paused", "empty", "too_large", "bad_signer"} else None,
        )
        if setup == "paused":
            owner.execute(text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"), {"id": seed.listing_id})
        elif setup == "empty":
            owner.execute(
                text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
                {"id": seed.job_id},
            )
        elif setup == "too_large":
            owner.execute(
                text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
                {"id": seed.job_id},
            )
            large = add_large_job(owner, seed)
        elif setup == "two_keys":
            owner.execute(
                text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
                     "VALUES (:key_id, :worker_id, :raw)"),
                {"key_id": uuid4(), "worker_id": seed.worker_id, "raw": bytes([1]) * 32},
            )
        elif setup == "expired":
            proof = replace(
                proof,
                proof_expires_at=owner.execute(text("SELECT clock_timestamp() - interval '1 second'")).scalar_one(),
            )
        elif setup == "wrong_worker":
            proof = replace(proof, worker_id=uuid4())
        elif setup == "wrong_fingerprint":
            proof = replace(proof, public_key_fingerprint=sha256(bytes([1]) * 32).hexdigest())
    result = adapter(native_engines["gpm_manager_app"]).allocate_one_listing(
        UUID(seed.listing_id), proof
    )
    assert isinstance(result, expected_type) and result.reason == reason
    with r2_database.connect() as owner:
        assert owner.execute(text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"), {"id": seed.listing_id}).scalar_one() == 0
        for table in ("allocations", "execution_attempts", "execution_outbox"):
            assert owner.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        status = owner.execute(text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}).scalar_one()
        assert status == ("CANCELLED" if setup in {"empty", "too_large"} else "QUEUED")
        if setup == "too_large":
            assert owner.execute(
                text("SELECT status FROM jobs WHERE id = :id"), {"id": large}
            ).scalar_one() == "QUEUED"
    assert native_engines["gpm_manager_app"].pool.checkedout() == 0


def test_native_constraint_failure_after_allocation_writes_rolls_back_every_effect(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-DRT-05: a failed allocation insert rolls back prior counter and Job writes."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)
        owner.execute(text(
            "ALTER TABLE allocations DROP CONSTRAINT IF EXISTS p2d_drt05_reject_allocation"
        ))
        owner.execute(
            text(
                "ALTER TABLE allocations ADD CONSTRAINT "
                "p2d_drt05_reject_allocation CHECK (false) NOT VALID"
            )
        )

    manager = native_engines["gpm_manager_app"]
    try:
        with pytest.raises(DependencyUnavailable) as caught:
            adapter(manager).allocate_one_listing(UUID(seed.listing_id), proof)

        assert caught.value.sqlstate == "23514"
        assert caught.value.uow_cleanup is Cleanup.CLEAN
        with r2_database.connect() as observer:
            assert observer.execute(
                text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"),
                {"id": seed.listing_id},
            ).scalar_one() == 0
            assert observer.execute(
                text("SELECT status FROM jobs WHERE id = :id"),
                {"id": seed.job_id},
            ).scalar_one() == "QUEUED"
            for table in ("allocations", "execution_attempts", "execution_outbox"):
                assert observer.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        assert manager.pool.checkedout() == 0
    finally:
        with r2_database.begin() as owner:
            owner.execute(
                text(
                    "ALTER TABLE allocations DROP CONSTRAINT IF EXISTS "
                    "p2d_drt05_reject_allocation"
                )
            )
