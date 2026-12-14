"""TV5 E-BASE R02-06 evidence: native finalize/allocation commit-order races.

Both operations use their production PostgreSQL transaction boundaries and the
repository's guarded disposable-database fixtures. Barriers are placed after
the real Listing row lock; the competing Manager transaction is observed in
PostgreSQL waiting on that lock. No production code is changed here.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event, local
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, SignerReadiness
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from test_finalization_repository_contract_postgres import World, finalize, name
from test_finalization_repository_support import (
    build_port,
    manager_engine,  # noqa: F401 - pytest fixture
    manager_uow,
    open_for,
    public_raw,
    seed_running_job,
)
from test_schema_constraints import add_user

_WAIT_SECONDS = 15


class _ListingLockGate:
    """Pause one operation immediately after it acquires the Listing row lock."""

    def __init__(self, operation: str) -> None:
        self.operation = operation
        self.reached = Event()
        self.release = Event()
        self._thread_state = local()

    def invoke(self, operation: str, call):
        self._thread_state.operation = operation
        try:
            return call()
        finally:
            self._thread_state.operation = None

    def after_cursor_execute(self, _conn, _cursor, statement, _params, _context, _many) -> None:
        if getattr(self._thread_state, "operation", None) != self.operation or self.reached.is_set():
            return
        normalized = " ".join(statement.lower().split())
        if "gpu_listings" not in normalized or "for update" not in normalized:
            return
        self.reached.set()
        if not self.release.wait(_WAIT_SECONDS):
            raise TimeoutError("TV5 E-BASE Listing lock gate timed out")


def _wait_for_manager_lock_wait(owner: Engine, competing) -> None:
    """Observe the competing native Manager session waiting on a PostgreSQL lock."""
    deadline = monotonic() + 10
    observed: list[tuple[str, str, str | None, str | None]] = []
    while monotonic() < deadline:
        with owner.connect() as observer:
            observed = observer.execute(
                text(
                    "SELECT usename, state, wait_event_type, wait_event FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename LIKE 'gpm_%' "
                    "AND pid <> pg_backend_pid()"
                )
            ).all()
            blocked = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = 'gpm_manager_app' "
                    "AND state = 'active' AND wait_event_type = 'Lock' "
                    "AND cardinality(pg_blocking_pids(pid)) > 0"
                )
            ).scalar_one()
        if blocked >= 1:
            return
        if competing.done():
            try:
                outcome = competing.result()
            except BaseException as error:  # re-raised after recording only a safe type label
                detail = type(error).__name__
                if isinstance(error, AttributeError) and error.args:
                    detail += f": {error.args[0]}"
            else:
                detail = type(outcome).__name__
                reason = getattr(outcome, "reason", None)
                if reason is not None:
                    detail += f"({reason})"
            pytest.fail(f"competing Manager operation completed before lock wait: {detail}; sessions={observed}")
        sleep(0.02)
    pytest.fail(f"the competing native Manager transaction did not wait on the Listing lock; sessions={observed}")


def _queued_job(owner: Engine, *, client_id: str, listing_id: str, worker_id: str, gpu_count: int) -> UUID:
    job_id = uuid4()
    with owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO jobs (id, client_id, listing_id, worker_id, requested_gpu_count, "
                "duration_seconds, submitted_at, correlation_id) "
                "VALUES (:job, :client, :listing, :worker, :gpus, 60, clock_timestamp(), :correlation)"
            ),
            {
                "job": job_id,
                "client": client_id,
                "listing": listing_id,
                "worker": worker_id,
                "gpus": gpu_count,
                "correlation": uuid4(),
            },
        )
    return job_id


def _allocator(manager: Engine) -> PostgresAllocationTransaction:
    return PostgresAllocationTransaction(
        PostgresUnitOfWork(
            sessionmaker(manager),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=20_000,
            statement_timeout_ms=30_000,
        )
    )


def _signer(owner: Engine, worker_id: str, key_id: str) -> SignerReadiness:
    with owner.connect() as connection:
        expires = connection.execute(text("SELECT clock_timestamp() + interval '5 minutes'")).scalar_one()
    return SignerReadiness(
        worker_id=UUID(worker_id),
        key_id=UUID(key_id),
        public_key_fingerprint=sha256(public_raw(key_id)).hexdigest(),
        proof_expires_at=expires,
    )


@pytest.mark.parametrize("first_commit", ["finalization", "allocation"], ids=["finalize-first", "allocate-first"])
def test_native_finalize_and_allocate_commit_orders_preserve_fifo_and_once_only_effects(
    migrated_database_with_teardown: Engine,
    manager_engine: Engine,
    first_commit: str,
) -> None:
    owner = migrated_database_with_teardown
    world = World(owner, manager_engine)
    running, candidate = world.seed()
    with owner.begin() as connection:
        connection.execute(
            text("UPDATE gpu_listings SET total_gpu_count = 3 WHERE id = :listing"),
            {"listing": running.listing_id},
        )
        client_id = add_user(connection, "CLIENT")
    # The FIFO head needs all three GPUs. While the original Job is RUNNING,
    # its one-GPU allocation leaves only two free; after finalization it fits.
    head_id = _queued_job(
        owner, client_id=client_id, listing_id=running.listing_id,
        worker_id=running.worker_id, gpu_count=3,
    )
    tail_id = _queued_job(
        owner, client_id=client_id, listing_id=running.listing_id,
        worker_id=running.worker_id, gpu_count=1,
    )

    with owner.connect() as observer:
        fifo = observer.execute(
            text("SELECT id, enqueue_seq FROM jobs WHERE id IN (:head, :tail) ORDER BY enqueue_seq"),
            {"head": head_id, "tail": tail_id},
        ).all()
    assert [row.id for row in fifo] == [head_id, tail_id]

    port = build_port(manager_uow(manager_engine, lock_timeout_ms=20_000, statement_timeout_ms=30_000))
    intent = open_for(port, UUID(running.job_id), candidate.receipt())
    proof = _signer(owner, running.worker_id, running.key_id)
    allocator = _allocator(manager_engine)
    gate = _ListingLockGate(first_commit)
    event.listen(manager_engine, "after_cursor_execute", gate.after_cursor_execute)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            if first_commit == "finalization":
                first = executor.submit(
                    gate.invoke,
                    "finalization",
                    lambda: port.finalize_one(UUID(running.job_id), candidate.receipt(), intent),
                )
                try:
                    assert gate.reached.wait(10), "finalizer did not reach its Listing lock"
                    second = executor.submit(allocator.allocate_one_listing, UUID(running.listing_id), proof)
                    _wait_for_manager_lock_wait(owner, second)
                finally:
                    gate.release.set()
                finalization_result = first.result(timeout=35)
                allocation_result = second.result(timeout=35)
                assert name(finalization_result) == "Finalized"
                assert isinstance(allocation_result, Allocated) and allocation_result.job_id == head_id
            else:
                first = executor.submit(
                    gate.invoke,
                    "allocation",
                    lambda: allocator.allocate_one_listing(UUID(running.listing_id), proof),
                )
                try:
                    assert gate.reached.wait(10), "allocator did not reach its Listing lock"
                    second = executor.submit(
                        port.finalize_one, UUID(running.job_id), candidate.receipt(), intent
                    )
                    _wait_for_manager_lock_wait(owner, second)
                finally:
                    gate.release.set()
                allocation_before_finalize = first.result(timeout=35)
                finalization_result = second.result(timeout=35)
                assert allocation_before_finalize == Blocked("HEAD_DOES_NOT_FIT")
                assert name(finalization_result) == "Finalized"
                allocation_result = allocator.allocate_one_listing(UUID(running.listing_id), proof)
                assert isinstance(allocation_result, Allocated) and allocation_result.job_id == head_id
    finally:
        gate.release.set()
        event.remove(manager_engine, "after_cursor_execute", gate.after_cursor_execute)

    # A second allocation cannot bypass the now-running FIFO head or duplicate
    # its allocation graph. The original terminal/release/reputation effects
    # also remain unchanged when the same receipt is replayed.
    assert allocator.allocate_one_listing(UUID(running.listing_id), proof) == Blocked("HEAD_DOES_NOT_FIT")
    before_replay = world.state(running)
    assert name(finalize(world, running, candidate.receipt())) == "AlreadyTerminalNoop"
    assert world.state(running) == before_replay

    with owner.connect() as observer:
        listing = observer.execute(
            text("SELECT total_gpu_count, allocated_gpu_count FROM gpu_listings WHERE id = :listing"),
            {"listing": running.listing_id},
        ).one()
        jobs = observer.execute(
            text("SELECT id, status, terminal_at FROM jobs WHERE id = ANY(:ids)"),
            {"ids": [UUID(running.job_id), head_id, tail_id]},
        ).all()
        allocations = observer.execute(
            text(
                "SELECT job_id, gpu_count, state, released_at FROM allocations "
                "WHERE listing_id = :listing ORDER BY job_id"
            ),
            {"listing": running.listing_id},
        ).all()
        original_effects = observer.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM signed_results WHERE job_id = :job), "
                "(SELECT count(*) FROM job_reputation_contributions WHERE job_id = :job), "
                "(SELECT count(*) FROM worker_reputation_aggregates WHERE worker_id = :worker), "
                "(SELECT count(*) FROM execution_attempts WHERE job_id = :job), "
                "(SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt), "
                "(SELECT count(*) FROM result_inbox WHERE id = :inbox AND state = 'ACCEPTED')"
            ),
            {
                "job": running.job_id,
                "worker": running.worker_id,
                "attempt": running.attempt_id,
                "inbox": candidate.inbox_id,
            },
        ).one()
        head_effects = observer.execute(
            text(
                "SELECT "
                "(SELECT count(*) FROM allocations WHERE job_id = :job AND state = 'ACTIVE'), "
                "(SELECT count(*) FROM execution_attempts WHERE job_id = :job), "
                "(SELECT count(*) FROM execution_outbox o JOIN execution_attempts a "
                "ON a.attempt_id = o.attempt_id WHERE a.job_id = :job)"
            ),
            {"job": head_id},
        ).one()

    by_id = {row.id: row for row in jobs}
    assert (listing.total_gpu_count, listing.allocated_gpu_count) == (3, 3)
    assert (by_id[UUID(running.job_id)].status, by_id[UUID(running.job_id)].terminal_at is not None) == (
        "COMPLETED", True
    )
    assert (by_id[head_id].status, by_id[head_id].terminal_at) == ("RUNNING", None)
    assert (by_id[tail_id].status, by_id[tail_id].terminal_at) == ("QUEUED", None)
    assert len(allocations) == 2
    original_allocation = next(row for row in allocations if row.job_id == UUID(running.job_id))
    head_allocation = next(row for row in allocations if row.job_id == head_id)
    assert (original_allocation.gpu_count, original_allocation.state, original_allocation.released_at is not None) == (
        1, "RELEASED", True
    )
    assert (head_allocation.gpu_count, head_allocation.state, head_allocation.released_at) == (3, "ACTIVE", None)
    # This finalization fixture seeds a running Attempt without an Outbox row;
    # the newly allocated FIFO head must, however, have exactly one Outbox row.
    assert tuple(original_effects) == (1, 1, 1, 1, 0, 1)
    assert tuple(head_effects) == (1, 1, 1)
    assert sum(row.gpu_count for row in allocations if row.state == "ACTIVE") == listing.allocated_gpu_count
