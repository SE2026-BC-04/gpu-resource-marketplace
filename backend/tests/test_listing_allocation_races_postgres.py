"""P2D-21 native Listing service vs TX-ALLOCATE race acceptance.

The disposable R2 fixtures provide independent API and Manager login sessions.
The test-only gate holds the API transaction after its real Listing row lock;
pg_stat_activity proves that Manager is waiting before the first commit.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.errors import ListingDependencyUnavailable
from gpu_marketplace.listings.models import ListingRecord, WorkerProfile
from gpu_marketplace.listings.service import ListingService
from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, SignerReadiness
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.audit import PostgresAuditWriter
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

from phase2_pg_support import seed_phase1
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401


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


def _manager_waits_for_listing(owner: Engine) -> bool:
    deadline = monotonic() + 6
    while monotonic() < deadline:
        # A fresh observer transaction avoids pg_stat_activity snapshot caching.
        with owner.connect() as observer:
            waiting = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND usename = 'gpm_manager_app' "
                    "AND wait_event_type = 'Lock' AND state = 'active' "
                    "AND cardinality(pg_blocking_pids(pid)) > 0"
                )
            ).scalar_one()
        if waiting:
            return True
        sleep(0.05)
    return False


def test_pause_commits_before_allocate_then_resume_admits_same_head(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-01 / P2D-TX-06,11: no allocation behind PAUSE."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        now = owner.execute(text("SELECT clock_timestamp() ")).scalar_one()
    listing_id = UUID(seed.listing_id)
    principal = WorkerPrincipal(UUID(seed.worker_user_id))
    proof = SignerReadiness(
        worker_id=UUID(seed.worker_id),
        key_id=UUID(seed.key_id),
        public_key_fingerprint=sha256(bytes(32)).hexdigest(),
        proof_expires_at=now + timedelta(minutes=5),
    )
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
            assert _manager_waits_for_listing(r2_database), "Manager did not block on the API transaction"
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
