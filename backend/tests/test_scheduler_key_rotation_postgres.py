"""D-18/P2D-DRT-12: native Worker key fence against TX-ALLOCATE.

Fixture-owner SQL models the approved exclusive advisory lock; it is not a
provisioning identity or evidence that TV3's G1 endpoint is implemented.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from gpu_marketplace.manager.allocation_ports import Allocated, Blocked

from phase2_pg_support import Phase1Seed, seed_phase1
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_scheduler_actual_ports_postgres import _ports, _proof, _role_waits_for_lock
from test_schema_constraints import add_job


NEW_PUBLIC_KEY = bytes([1]) * 32
_EXCLUSIVE_WORKER_LOCK = text(
    "SELECT pg_advisory_xact_lock("
    "hashtextextended('gpm:worker-key:' || CAST(:worker_id AS text), 0))"
)


def _enter_two_key_quiesce(owner, seed: Phase1Seed, new_key_id: UUID) -> None:
    owner.execute(
        text("INSERT INTO worker_public_keys "
             "(key_id, worker_id, public_key_raw) VALUES (:key_id, :worker_id, :raw)"),
        {"key_id": new_key_id, "worker_id": seed.worker_id, "raw": NEW_PUBLIC_KEY},
    )


def _active_key_count(owner: Engine, seed: Phase1Seed) -> int:
    with owner.connect() as observer:
        return observer.execute(
            text("SELECT count(*) FROM worker_public_keys "
                 "WHERE worker_id = :worker_id AND retired_at IS NULL"),
            {"worker_id": seed.worker_id},
        ).scalar_one()


def _pid_waits_for_lock(owner: Engine, pid: int) -> bool:
    deadline = monotonic() + 6
    while monotonic() < deadline:
        with owner.connect() as observer:
            blocked = observer.execute(
                text("SELECT wait_event_type = 'Lock' "
                     "AND cardinality(pg_blocking_pids(pid)) > 0 "
                     "FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
        if blocked:
            return True
        sleep(0.05)
    return False


def _graph_counts(owner: Engine, seed: Phase1Seed) -> tuple[int, int, int, int, str]:
    with owner.connect() as observer:
        allocated = observer.execute(
            text("SELECT allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).scalar_one()
        allocations = observer.execute(text("SELECT count(*) FROM allocations")).scalar_one()
        attempts = observer.execute(text("SELECT count(*) FROM execution_attempts")).scalar_one()
        outbox = observer.execute(text("SELECT count(*) FROM execution_outbox")).scalar_one()
        status = observer.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}
        ).scalar_one()
    return allocated, allocations, attempts, outbox, status


def test_two_key_quiesce_commits_first_and_blocks_new_allocation(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-07: the allocator waits for exclusive key rotation to commit."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        stale_proof = _proof(owner, seed)
    manager = native_engines["gpm_manager_app"]
    _, allocation = _ports(manager)
    new_key_id = uuid4()

    with r2_database.connect() as rotation:
        transaction = rotation.begin()
        try:
            rotation.execute(
                _EXCLUSIVE_WORKER_LOCK, {"worker_id": seed.worker_id}
            ).scalar_one()
            _enter_two_key_quiesce(rotation, seed, new_key_id)
            with ThreadPoolExecutor(max_workers=1) as executor:
                waiting = executor.submit(
                    allocation.allocate_one_listing, UUID(seed.listing_id), stale_proof
                )
                try:
                    assert _role_waits_for_lock(r2_database, "gpm_manager_app")
                    assert not waiting.done()
                finally:
                    transaction.commit()
                assert waiting.result(timeout=10) == Blocked("SIGNER_NOT_READY")
        finally:
            if transaction.is_active:
                transaction.rollback()

    assert _graph_counts(r2_database, seed) == (0, 0, 0, 0, "QUEUED")
    assert _active_key_count(r2_database, seed) == 2
    assert manager.pool.checkedout() == 0


def test_allocation_commits_first_then_two_key_quiesce_fences_later_head(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-07: an existing RUNNING graph survives the later key change."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        later_job = UUID(add_job(
            owner, seed.client_id, seed.listing_id, seed.worker_id
        ))
        old_proof = _proof(owner, seed)
    manager = native_engines["gpm_manager_app"]
    _, allocation = _ports(manager)
    new_key_id = uuid4()
    held, release = Event(), Event()

    def after_worker_lock(_connection, _cursor, statement, _parameters, _context, _many):
        if "pg_advisory_xact_lock_shared" not in statement:
            return
        held.set()
        if not release.wait(20):
            raise TimeoutError("Manager Worker-key lock gate timed out")

    def rotate() -> None:
        with r2_database.begin() as owner:
            rotation_pid.append(owner.execute(text("SELECT pg_backend_pid()")).scalar_one())
            started.set()
            owner.execute(
                _EXCLUSIVE_WORKER_LOCK, {"worker_id": seed.worker_id}
            ).scalar_one()
            _enter_two_key_quiesce(owner, seed, new_key_id)

    rotation_pid: list[int] = []
    started = Event()
    event.listen(manager, "after_cursor_execute", after_worker_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                allocation.allocate_one_listing, UUID(seed.listing_id), old_proof
            )
            try:
                assert held.wait(10), "Manager did not acquire shared Worker-key lock"
                rotation = executor.submit(rotate)
                assert started.wait(10), "Rotation did not start"
                assert _pid_waits_for_lock(r2_database, rotation_pid[0])
            finally:
                release.set()
            result = first.result(timeout=15)
            assert isinstance(result, Allocated) and result.job_id == UUID(seed.job_id)
            rotation.result(timeout=15)
    finally:
        event.remove(manager, "after_cursor_execute", after_worker_lock)

    assert _graph_counts(r2_database, seed) == (1, 1, 1, 1, "RUNNING")
    assert _active_key_count(r2_database, seed) == 2
    assert allocation.allocate_one_listing(
        UUID(seed.listing_id), old_proof
    ) == Blocked("SIGNER_NOT_READY")
    assert _graph_counts(r2_database, seed) == (1, 1, 1, 1, "RUNNING")
    with r2_database.connect() as observer:
        assert observer.execute(
            text("SELECT status FROM jobs WHERE id = :id"),
            {"id": later_job},
        ).scalar_one() == "QUEUED"
    assert manager.pool.checkedout() == 0
