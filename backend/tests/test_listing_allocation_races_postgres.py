"""P2D-21 native Listing service vs TX-ALLOCATE race acceptance.

The disposable R2 fixtures provide independent API and Manager login sessions.
The test-only gate holds the API transaction after its real Listing row lock;
pg_stat_activity proves that Manager is waiting before the first commit.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.errors import ListingDependencyUnavailable
from gpu_marketplace.listings.errors import ListingError
from gpu_marketplace.listings.models import ListingRecord, WorkerProfile
from gpu_marketplace.listings.service import ListingService
from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, SignerReadiness
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.audit import PostgresAuditWriter
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

from phase2_pg_support import Phase1Seed, key_raw, seed_phase1
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_schema_constraints import add_listing, add_user, add_worker


@dataclass(frozen=True)
class WorkerPrincipal:
    user_id: UUID
    role: str = "WORKER"
    status: str = "ACTIVE"


class _LockedListingGate:
    def __init__(self, delegate, locked: Event, release: Event) -> None:
        self._delegate = delegate
        self._locked = locked
        self._release = release

    def __getattr__(self, name: str):
        return getattr(self._delegate, name)

    def get_for_update(self, listing_id: UUID):
        result = self._delegate.get_for_update(listing_id)
        self._locked.set()
        if not self._release.wait(20):
            raise TimeoutError("Listing lock gate timed out")
        return result


class _ListingUnitOfWorkGate:
    def __init__(self, delegate, locked: Event, release: Event) -> None:
        self._delegate = delegate
        self.workers = delegate.workers
        self.listings = _LockedListingGate(delegate.listings, locked, release)
        self.jobs = delegate.jobs

    def __enter__(self):
        self._delegate.__enter__()
        return self

    def __exit__(self, *args):
        return self._delegate.__exit__(*args)

    def __getattr__(self, name: str):
        return getattr(self._delegate, name)


def _listing_service(api: Engine, *, gate: tuple[Event, Event] | None = None) -> ListingService:
    sessions = sessionmaker(api, expire_on_commit=False)

    def unit_of_work():
        delegate = PostgresListingUnitOfWork(
            sessions,
            worker_record=WorkerProfile,
            listing_record=ListingRecord,
            unavailable_error=ListingDependencyUnavailable,
        )
        return delegate if gate is None else _ListingUnitOfWorkGate(delegate, *gate)

    return ListingService(
        unit_of_work,
        ListingCursorCodec(b"phase2d-listing-race-cursor-key-0123456789"),
        audit_writer=PostgresAuditWriter(sessions),
    )


def _allocator(manager: Engine) -> PostgresAllocationTransaction:
    return PostgresAllocationTransaction(
        PostgresUnitOfWork(
            sessionmaker(manager),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=8_000,
            statement_timeout_ms=12_000,
        )
    )


def _role_waits_for_lock(owner: Engine, role: str) -> bool:
    deadline = monotonic() + 6
    while monotonic() < deadline:
        # A fresh observer transaction avoids pg_stat_activity snapshot caching.
        with owner.connect() as observer:
            waiting = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = :role "
                    "AND wait_event_type = 'Lock' AND state = 'active' "
                    "AND cardinality(pg_blocking_pids(pid)) > 0"
                ),
                {"role": role},
            ).scalar_one()
        if waiting:
            return True
        sleep(0.05)
    return False


@contextmanager
def _hold_manager_listing_lock(manager: Engine, locked: Event, release: Event):
    """Test-side SQLAlchemy event: wait after the real FOR UPDATE has acquired its lock."""
    def after_execute(_connection, _cursor, statement, _parameters, _context, _many):
        if "FROM gpu_listings WHERE id =" not in statement or "FOR UPDATE OF gpu_listings" not in statement:
            return
        locked.set()
        if not release.wait(20):
            raise TimeoutError("Manager Listing lock gate timed out")

    event.listen(manager, "after_cursor_execute", after_execute)
    try:
        yield
    finally:
        event.remove(manager, "after_cursor_execute", after_execute)


def _proof(owner, seed: Phase1Seed) -> SignerReadiness:
    now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
    return SignerReadiness(
        worker_id=UUID(seed.worker_id),
        key_id=UUID(seed.key_id),
        public_key_fingerprint=sha256(key_raw(seed.key_id)).hexdigest(),
        proof_expires_at=now + timedelta(minutes=5),
    )


def _graph_snapshot(owner: Engine, seed: Phase1Seed) -> tuple[str, int, int, int, int]:
    """Committed state from an independent observer connection."""
    with owner.connect() as observer:
        listing = observer.execute(
            text("SELECT status, allocated_gpu_count, total_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).one()
        count, active = observer.execute(
            text(
                "SELECT count(*), coalesce(sum(gpu_count), 0) FROM allocations "
                "WHERE listing_id = :id AND state = 'ACTIVE'"
            ),
            {"id": seed.listing_id},
        ).one()
        assert 0 <= listing.allocated_gpu_count <= listing.total_gpu_count
        assert listing.allocated_gpu_count == active
        attempts = observer.execute(text("SELECT count(*) FROM execution_attempts")).scalar_one()
        events = observer.execute(text("SELECT count(*) FROM execution_outbox")).scalar_one()
    return listing.status, listing.allocated_gpu_count, count, attempts, events


def _seed_two_job_listing(owner) -> tuple[Phase1Seed, UUID]:
    """One 3-GPU head and a later 4-GPU head on an 8-GPU Listing."""
    client_id = add_user(owner, "CLIENT")
    worker_user_id, worker_id = add_worker(owner)
    listing_id = add_listing(owner, worker_id, total=8)
    jobs = []
    for count in (3, 4):
        job_id = uuid4()
        owner.execute(
            text(
                "INSERT INTO jobs (id, client_id, listing_id, worker_id, "
                "requested_gpu_count, duration_seconds, submitted_at, correlation_id) "
                "VALUES (:id, :client, :listing, :worker, :count, 60, "
                "clock_timestamp(), :correlation)"
            ),
            {"id": job_id, "client": client_id, "listing": listing_id,
             "worker": worker_id, "count": count, "correlation": uuid4()},
        )
        jobs.append(job_id)
    key_id = uuid4()
    owner.execute(
        text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
             "VALUES (:key, :worker, :raw)"),
        {"key": key_id, "worker": worker_id, "raw": key_raw(str(key_id))},
    )
    return Phase1Seed(client_id, worker_user_id, worker_id, listing_id,
                      str(jobs[0]), str(key_id)), jobs[1]


def test_pause_commits_before_allocate_then_resume_admits_same_head(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-01 / P2D-TX-06,11: no allocation behind PAUSE."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
    listing_id = UUID(seed.listing_id)
    principal = WorkerPrincipal(UUID(seed.worker_user_id))
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    locked, release = Event(), Event()
    listing = _listing_service(api, gate=(locked, release))

    with ThreadPoolExecutor(max_workers=2) as executor:
        pause = executor.submit(
            listing.set_status, principal, listing_id, "PAUSED", correlation_id=uuid4()
        )
        try:
            assert locked.wait(10), "API did not acquire the Listing row lock"
            allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
            assert _role_waits_for_lock(r2_database, "gpm_manager_app"), (
                "Manager did not block on the API transaction"
            )
        finally:
            release.set()
        assert pause.result(timeout=15).status == "PAUSED"
        assert allocate.result(timeout=15) == Blocked("LISTING_NOT_ACTIVE")

    with r2_database.connect() as owner:
        assert tuple(owner.execute(
            text("SELECT status, allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": listing_id},
        ).one()) == ("PAUSED", 0)
        assert owner.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}
        ).scalar_one() == "QUEUED"
        for table in ("allocations", "execution_attempts", "execution_outbox"):
            assert owner.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0

    assert _listing_service(api).set_status(
        principal, listing_id, "ACTIVE", correlation_id=uuid4()
    ).status == "ACTIVE"
    assert isinstance(_allocator(manager).allocate_one_listing(listing_id, proof), Allocated)
    with r2_database.connect() as owner:
        counter, active = owner.execute(
            text(
                "SELECT l.allocated_gpu_count, "
                "(SELECT coalesce(sum(a.gpu_count), 0) FROM allocations a "
                "WHERE a.listing_id = l.id AND a.state = 'ACTIVE') "
                "FROM gpu_listings l WHERE l.id = :id"
            ),
            {"id": listing_id},
        ).one()
        assert counter == active == 1
        assert owner.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}
        ).scalar_one() == "RUNNING"
    assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 1, 1, 1, 1)


def test_allocate_commits_before_pause_preserves_running_graph(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-02: PAUSE never invalidates an already committed attempt."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
    listing_id = UUID(seed.listing_id)
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    locked, release = Event(), Event()

    with _hold_manager_listing_lock(manager, locked, release):
        with ThreadPoolExecutor(max_workers=2) as executor:
            allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
            try:
                assert locked.wait(10), "Manager did not acquire the Listing row lock"
                pause = executor.submit(
                    _listing_service(api).set_status,
                    WorkerPrincipal(UUID(seed.worker_user_id)), listing_id, "PAUSED",
                    correlation_id=uuid4(),
                )
                assert _role_waits_for_lock(r2_database, "gpm_api_app"), "API did not block on Manager"
            finally:
                release.set()
            allocated = allocate.result(timeout=15)
            assert isinstance(allocated, Allocated)
            assert pause.result(timeout=15).status == "PAUSED"

    assert _graph_snapshot(r2_database, seed) == ("PAUSED", 1, 1, 1, 1)
    with r2_database.connect() as owner:
        assert owner.execute(
            text("SELECT status FROM jobs WHERE id = :id"), {"id": seed.job_id}
        ).scalar_one() == "RUNNING"
        assert owner.execute(
            text("SELECT attempt_id FROM execution_attempts WHERE job_id = :id"),
            {"id": seed.job_id},
        ).scalar_one() == allocated.attempt_id


@pytest.mark.parametrize("first_writer", ["resize", "allocate"])
def test_resize_and_allocate_recheck_committed_capacity_in_both_orders(
    r2_database: Engine, native_engines: dict[str, Engine], first_writer: str,
) -> None:
    """P2D-DRT-08: 8 total, 3 allocated, 4-GPU queued head, resize to 4."""
    with r2_database.begin() as owner:
        seed, second_job = _seed_two_job_listing(owner)
        proof = _proof(owner, seed)
    listing_id = UUID(seed.listing_id)
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    assert isinstance(_allocator(manager).allocate_one_listing(listing_id, proof), Allocated)
    assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 3, 1, 1, 1)
    principal = WorkerPrincipal(UUID(seed.worker_user_id))
    locked, release = Event(), Event()

    if first_writer == "resize":
        listing = _listing_service(api, gate=(locked, release))
        with ThreadPoolExecutor(max_workers=2) as executor:
            resize = executor.submit(
                listing.patch, principal, listing_id, {"total_gpu_count": 4},
                correlation_id=uuid4(),
            )
            try:
                assert locked.wait(10), "Resize did not acquire the Listing lock"
                allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
                assert _role_waits_for_lock(r2_database, "gpm_manager_app")
            finally:
                release.set()
            assert resize.result(timeout=15).total_gpu_count == 4
            assert allocate.result(timeout=15) == Blocked("HEAD_DOES_NOT_FIT")
        assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 3, 1, 1, 1)
        expected_total, expected_status = 4, "QUEUED"
    else:
        with _hold_manager_listing_lock(manager, locked, release):
            with ThreadPoolExecutor(max_workers=2) as executor:
                allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
                try:
                    assert locked.wait(10), "Allocate did not acquire the Listing lock"
                    resize = executor.submit(
                        _listing_service(api).patch, principal, listing_id,
                        {"total_gpu_count": 4}, correlation_id=uuid4(),
                    )
                    assert _role_waits_for_lock(r2_database, "gpm_api_app")
                finally:
                    release.set()
                assert isinstance(allocate.result(timeout=15), Allocated)
                with pytest.raises(ListingError) as raised:
                    resize.result(timeout=15)
                assert raised.value.code == "LISTING_CAPACITY_BELOW_ALLOCATED"
        assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 7, 2, 2, 2)
        expected_total, expected_status = 8, "RUNNING"

    with r2_database.connect() as owner:
        assert owner.execute(
            text("SELECT total_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": listing_id},
        ).scalar_one() == expected_total
        assert owner.execute(
            text("SELECT status FROM jobs WHERE id = :id"),
            {"id": second_job},
        ).scalar_one() == expected_status


@pytest.mark.parametrize("first_writer", ["hardware", "allocate"])
def test_hardware_patch_rejects_nonterminal_job_in_both_orders(
    r2_database: Engine, native_engines: dict[str, Engine], first_writer: str,
) -> None:
    """A queued or running head forbids hardware edits without partial writes."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
    listing_id = UUID(seed.listing_id)
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    principal = WorkerPrincipal(UUID(seed.worker_user_id))
    changes = {"vram_gb": 96, "mock_price_per_hour": Decimal("2.00")}
    locked, release = Event(), Event()

    if first_writer == "hardware":
        listing = _listing_service(api, gate=(locked, release))
        with ThreadPoolExecutor(max_workers=2) as executor:
            patch = executor.submit(
                listing.patch, principal, listing_id, changes, correlation_id=uuid4()
            )
            try:
                assert locked.wait(10)
                allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
                assert _role_waits_for_lock(r2_database, "gpm_manager_app")
            finally:
                release.set()
            with pytest.raises(ListingError) as raised:
                patch.result(timeout=15)
            assert isinstance(allocate.result(timeout=15), Allocated)
    else:
        with _hold_manager_listing_lock(manager, locked, release):
            with ThreadPoolExecutor(max_workers=2) as executor:
                allocate = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
                try:
                    assert locked.wait(10)
                    patch = executor.submit(
                        _listing_service(api).patch, principal, listing_id, changes,
                        correlation_id=uuid4(),
                    )
                    assert _role_waits_for_lock(r2_database, "gpm_api_app")
                finally:
                    release.set()
                assert isinstance(allocate.result(timeout=15), Allocated)
                with pytest.raises(ListingError) as raised:
                    patch.result(timeout=15)
    assert raised.value.code == "LISTING_HARDWARE_LOCKED"
    assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 1, 1, 1, 1)
    with r2_database.connect() as owner:
        assert tuple(owner.execute(
            text("SELECT vram_gb, mock_price_per_hour FROM gpu_listings WHERE id = :id"),
            {"id": listing_id},
        ).one()) == (80, None)


def test_two_active_keys_block_allocate_but_not_owner_listing_patch(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """Key quiescence fence does not disable an ordinary guarded Listing edit."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
        owner.execute(
            text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
                 "VALUES (:key, :worker, :raw)"),
            {"key": uuid4(), "worker": seed.worker_id, "raw": bytes([1]) * 32},
        )
    listing_id = UUID(seed.listing_id)
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    assert _allocator(manager).allocate_one_listing(listing_id, proof) == Blocked("SIGNER_NOT_READY")
    updated = _listing_service(api).patch(
        WorkerPrincipal(UUID(seed.worker_user_id)), listing_id,
        {"mock_price_per_hour": Decimal("2.00")}, correlation_id=uuid4(),
    )
    assert updated.mock_price_per_hour == Decimal("2.00")
    assert _graph_snapshot(r2_database, seed) == ("ACTIVE", 0, 0, 0, 0)
