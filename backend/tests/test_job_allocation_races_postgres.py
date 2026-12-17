"""P2D-22: native API TX-CANCEL vs Manager TX-ALLOCATE on disposable R2 PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.jobs.cancel import JobCancelService
from gpu_marketplace.jobs.errors import (
    IdempotencyKeyReused, JobNotCancellable, ListingPaused,
)
from gpu_marketplace.jobs.models import SubmitJobRequest
from gpu_marketplace.jobs.submit import JobSubmitService
from gpu_marketplace.manager.allocation_ports import Allocated, CommitOutcomeUnknown, Noop, SignerReadiness
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted, PostgresAllocationReconciliation,
)
from gpu_marketplace.repositories.jobs import PostgresJobCancelUnitOfWork, PostgresJobLocatorReader
from gpu_marketplace.repositories.job_submit import PostgresJobSubmissionStore
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork

from phase2_pg_support import Phase1Seed, key_raw, seed_phase1
from phase2d_job_race_support import (
    AllocationRow, AttemptRow, JobRaceSnapshot, OutboxRow,
    assert_cancel_first_snapshot, assert_head_race_snapshot,
)
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_schema_constraints import add_job, add_listing, add_user, add_worker


@dataclass(frozen=True)
class ClientPrincipal:
    user_id: UUID
    role: str = "CLIENT"


class _CancelListingGate:
    def __init__(self, transaction, locked: Event, release: Event) -> None:
        self._transaction = transaction
        self._locked = locked
        self._release = release

    def __enter__(self):
        self._transaction.__enter__()
        return self

    def __exit__(self, *args):
        return self._transaction.__exit__(*args)

    def __getattr__(self, name: str):
        return getattr(self._transaction, name)

    def lock_listing(self, *, listing_id: UUID):
        result = self._transaction.lock_listing(listing_id=listing_id)
        self._locked.set()
        if not self._release.wait(20):
            raise TimeoutError("Cancel Listing lock gate timed out")
        return result


class _CancelUowGate:
    def __init__(self, delegate, locked: Event, release: Event) -> None:
        self._delegate = delegate
        self._locked = locked
        self._release = release

    def transaction(self, *, principal: ClientPrincipal):
        return _CancelListingGate(
            self._delegate.transaction(principal=principal), self._locked, self._release
        )


def _cancel_service(api: Engine, *, gate: tuple[Event, Event] | None = None) -> JobCancelService:
    sessions = sessionmaker(api, expire_on_commit=False)
    unit = PostgresJobCancelUnitOfWork(
        sessions, lock_timeout_ms=8_000, statement_timeout_ms=12_000
    )
    return JobCancelService(
        locator_reader=PostgresJobLocatorReader(sessions),
        uow=unit if gate is None else _CancelUowGate(unit, *gate),
    )


def _allocator(manager: Engine, *, lock_timeout_ms: int = 8_000) -> PostgresAllocationTransaction:
    return PostgresAllocationTransaction(
        PostgresUnitOfWork(
            sessionmaker(manager), identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=12_000,
        )
    )


def _proof(owner, seed: Phase1Seed) -> SignerReadiness:
    now = owner.execute(text("SELECT clock_timestamp()")).scalar_one()
    return SignerReadiness(
        worker_id=UUID(seed.worker_id), key_id=UUID(seed.key_id),
        public_key_fingerprint=sha256(key_raw(seed.key_id)).hexdigest(),
        proof_expires_at=now + timedelta(minutes=5),
    )


def _seed_two_three_gpu_jobs(owner) -> tuple[Phase1Seed, UUID]:
    client_id = add_user(owner, "CLIENT")
    worker_user_id, worker_id = add_worker(owner)
    listing_id = add_listing(owner, worker_id, total=4)
    jobs = []
    for _ in range(2):
        job_id = uuid4()
        owner.execute(
            text(
                "INSERT INTO jobs (id, client_id, listing_id, worker_id, "
                "requested_gpu_count, duration_seconds, submitted_at, correlation_id) "
                "VALUES (:id, :client, :listing, :worker, 3, 60, "
                "clock_timestamp(), :correlation)"
            ),
            {"id": job_id, "client": client_id, "listing": listing_id,
             "worker": worker_id, "correlation": uuid4()},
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


def _role_waits(owner: Engine, role: str) -> bool:
    deadline = monotonic() + 6
    while monotonic() < deadline:
        with owner.connect() as observer:
            blocked = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND usename = :role AND wait_event_type = 'Lock' AND state = 'active' "
                    "AND cardinality(pg_blocking_pids(pid)) > 0"
                ),
                {"role": role},
            ).scalar_one()
        if blocked:
            return True
        sleep(0.05)
    return False


@contextmanager
def _hold_manager_listing_lock(manager: Engine, locked: Event, release: Event):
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


def _snapshot(owner: Engine, seed: Phase1Seed, job_ids: tuple[UUID, ...]) -> JobRaceSnapshot:
    """Read a complete committed graph after both independent sessions close."""
    with owner.connect() as observer:
        total, allocated = observer.execute(
            text("SELECT total_gpu_count, allocated_gpu_count FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).one()
        statuses = {
            row.id: row.status for row in observer.execute(
                text("SELECT id, status FROM jobs WHERE id = ANY(:ids)"), {"ids": list(job_ids)}
            )
        }
        allocations = tuple(
            AllocationRow(*row) for row in observer.execute(
                text("SELECT job_id, listing_id, gpu_count, state, released_at "
                     "FROM allocations WHERE listing_id = :id"),
                {"id": seed.listing_id},
            )
        )
        attempts = tuple(
            AttemptRow(*row) for row in observer.execute(
                text("SELECT job_id, attempt_id, hard_deadline_at FROM execution_attempts "
                     "WHERE job_id = ANY(:ids)"),
                {"ids": list(job_ids)},
            )
        )
        outbox = tuple(
            OutboxRow(*row) for row in observer.execute(
                text("SELECT e.attempt_id, e.event_id, e.event_type, e.state, e.lease_version "
                     "FROM execution_outbox e JOIN execution_attempts a "
                     "ON a.attempt_id = e.attempt_id WHERE a.job_id = ANY(:ids)"),
                {"ids": list(job_ids)},
            )
        )
    return JobRaceSnapshot(UUID(seed.listing_id), total, allocated,
                           statuses, allocations, attempts, outbox)


def test_cancel_commits_before_allocate_selects_the_new_fifo_head(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-03 / P2D-TX-05: the cancelled head is skipped only after commit."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        later_id = UUID(add_job(owner, seed.client_id, seed.listing_id, seed.worker_id))
        proof = _proof(owner, seed)
    head_id, listing_id = UUID(seed.job_id), UUID(seed.listing_id)
    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id, later_id)),
        head_id=head_id, head_status="QUEUED", requested_gpu_count=1,
        later_job_ids=(later_id,),
    )
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    locked, release = Event(), Event()
    cancel = _cancel_service(api, gate=(locked, release))
    principal = ClientPrincipal(UUID(seed.client_id))

    with ThreadPoolExecutor(max_workers=2) as executor:
        cancelled = executor.submit(cancel.cancel, principal=principal, job_id=head_id)
        try:
            assert locked.wait(10), "Cancel did not acquire the Listing row lock"
            allocation = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
            assert _role_waits(r2_database, "gpm_manager_app"), "Manager did not wait for Cancel"
        finally:
            release.set()
        assert cancelled.result(timeout=15).status.value == "CANCELLED"
        allocated = allocation.result(timeout=15)
        assert isinstance(allocated, Allocated) and allocated.job_id == later_id

    assert_cancel_first_snapshot(
        _snapshot(r2_database, seed, (head_id, later_id)),
        cancelled_head_id=head_id, replacement_head_id=later_id,
        requested_gpu_count=1,
    )


def test_allocate_commits_before_cancel_rejects_cancel_without_second_graph(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-04: Cancel sees committed RUNNING and returns its 409 domain error."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
    head_id, listing_id = UUID(seed.job_id), UUID(seed.listing_id)
    api, manager = native_engines["gpm_api_app"], native_engines["gpm_manager_app"]
    locked, release = Event(), Event()

    with _hold_manager_listing_lock(manager, locked, release):
        with ThreadPoolExecutor(max_workers=2) as executor:
            allocation = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
            try:
                assert locked.wait(10), "Manager did not acquire Listing lock"
                cancelled = executor.submit(
                    _cancel_service(api).cancel,
                    principal=ClientPrincipal(UUID(seed.client_id)), job_id=head_id,
                )
                assert _role_waits(r2_database, "gpm_api_app"), "Cancel did not wait for Manager"
            finally:
                release.set()
            allocated = allocation.result(timeout=15)
            assert isinstance(allocated, Allocated) and allocated.job_id == head_id
            with pytest.raises(JobNotCancellable):
                cancelled.result(timeout=15)

    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id,)),
        head_id=head_id, head_status="RUNNING", requested_gpu_count=1,
    )


def test_two_managers_keep_true_head_when_only_one_three_gpu_job_fits(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-05 / P2D-TX-04: capacity 4, two 3-GPU Jobs, one graph."""
    with r2_database.begin() as owner:
        seed, later_id = _seed_two_three_gpu_jobs(owner)
        proof = _proof(owner, seed)
    head_id, listing_id = UUID(seed.job_id), UUID(seed.listing_id)
    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id, later_id)),
        head_id=head_id, head_status="QUEUED", requested_gpu_count=3,
        later_job_ids=(later_id,),
    )
    manager = native_engines["gpm_manager_app"]
    locked, release = Event(), Event()

    with _hold_manager_listing_lock(manager, locked, release):
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
            try:
                assert locked.wait(10), "First Manager did not lock Listing"
                second = executor.submit(_allocator(manager).allocate_one_listing, listing_id, proof)
                assert _role_waits(r2_database, "gpm_manager_app"), "Second Manager did not wait"
            finally:
                release.set()
            allocated = first.result(timeout=15)
            assert isinstance(allocated, Allocated) and allocated.job_id == head_id
            assert second.result(timeout=15).reason == "HEAD_DOES_NOT_FIT"

    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id, later_id)),
        head_id=head_id, head_status="RUNNING", requested_gpu_count=3,
        later_job_ids=(later_id,),
    )


def test_locked_fifo_head_is_never_bypassed_by_a_later_job(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-DRT-02: only the real head Job is locked, so SKIP LOCKED would be wrong."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        later_id = UUID(add_job(owner, seed.client_id, seed.listing_id, seed.worker_id))
        proof = _proof(owner, seed)
    head_id, listing_id = UUID(seed.job_id), UUID(seed.listing_id)
    manager = native_engines["gpm_manager_app"]

    with r2_database.connect() as blocker, blocker.begin():
        blocker.execute(
            text("SELECT id FROM jobs WHERE id = :id FOR UPDATE"), {"id": head_id}
        ).one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            allocation = executor.submit(
                _allocator(manager, lock_timeout_ms=3_000).allocate_one_listing,
                listing_id, proof,
            )
            assert _role_waits(r2_database, "gpm_manager_app"), "Manager did not wait on FIFO head"
            assert allocation.result(timeout=8) == Noop("LOCK_BUSY")
    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id, later_id)),
        head_id=head_id, head_status="QUEUED", requested_gpu_count=1,
        later_job_ids=(later_id,),
    )
    allocated = _allocator(manager).allocate_one_listing(listing_id, proof)
    assert isinstance(allocated, Allocated) and allocated.job_id == head_id


class _AfterDurableCommitAckLoss(Session):
    """Test-only transport fault after the real PostgreSQL COMMIT succeeds."""

    def commit(self) -> None:
        super().commit()
        raise RuntimeError("synthetic lost COMMIT acknowledgement")


def test_lost_commit_ack_reconciles_exact_four_ids_without_retry(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-DRT-06 / P2D-TX-08: durable graph survives an unknown return."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = _proof(owner, seed)
    listing_id, head_id = UUID(seed.listing_id), UUID(seed.job_id)
    manager = native_engines["gpm_manager_app"]
    lost_ack = PostgresAllocationTransaction(
        PostgresUnitOfWork(
            sessionmaker(manager, class_=_AfterDurableCommitAckLoss),
            identity=MANAGER_IDENTITY, lock_timeout_ms=8_000,
            statement_timeout_ms=12_000,
        )
    )
    unknown = lost_ack.allocate_one_listing(listing_id, proof)
    assert isinstance(unknown, CommitOutcomeUnknown)
    expected = (unknown.listing_id, unknown.job_id, unknown.attempt_id, unknown.event_id)
    assert expected[0:2] == (listing_id, head_id)
    reconciler = PostgresAllocationReconciliation(
        PostgresUnitOfWork(
            sessionmaker(manager), identity=MANAGER_IDENTITY,
            lock_timeout_ms=8_000, statement_timeout_ms=12_000,
        )
    )
    assert reconciler.reconcile_allocation(expected=expected) == AllocationCommitted(
        head_id, unknown.attempt_id, unknown.event_id, "RUNNING", "ACTIVE",
    )
    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id,)),
        head_id=head_id, head_status="RUNNING", requested_gpu_count=1,
    )


def test_submit_replay_after_pause_keeps_one_job_and_no_allocation_graph(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-RACE-08: retained key replays before the PAUSED admission guard."""
    with r2_database.begin() as owner:
        client_id = add_user(owner, "CLIENT")
        _, worker_id = add_worker(owner)
        listing_id = add_listing(owner, worker_id)
    api = native_engines["gpm_api_app"]
    service = JobSubmitService(store=PostgresJobSubmissionStore(sessionmaker(api)))
    principal = ClientPrincipal(UUID(client_id))
    request = SubmitJobRequest(
        listing_id=UUID(listing_id), gpu_count=1, duration_seconds=60
    )
    first = service.submit(
        principal=principal, idempotency_key="p2d22-retained-key",
        request=request, correlation_id=uuid4(),
    )
    assert first.replayed is False

    with api.begin() as api_writer:
        assert tuple(api_writer.execute(text("SELECT current_user, session_user")).one()) == (
            "gpm_api_app", "gpm_api_app"
        )
        api_writer.execute(
            text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
            {"id": listing_id},
        )
    replay = service.submit(
        principal=principal, idempotency_key="p2d22-retained-key",
        request=request, correlation_id=uuid4(),
    )
    assert replay.replayed is True and replay.job.id == first.job.id
    with pytest.raises(ListingPaused):
        service.submit(
            principal=principal, idempotency_key="p2d22-new-key",
            request=request, correlation_id=uuid4(),
        )
    with pytest.raises(IdempotencyKeyReused):
        service.submit(
            principal=principal, idempotency_key="p2d22-retained-key",
            request=SubmitJobRequest(
                listing_id=UUID(listing_id), gpu_count=2, duration_seconds=60
            ),
            correlation_id=uuid4(),
        )

    with r2_database.connect() as observer:
        assert observer.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 1
        assert observer.execute(text("SELECT count(*) FROM simulation_references")).scalar_one() == 1
        for table in ("allocations", "execution_attempts", "execution_outbox"):
            assert observer.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0


@pytest.mark.parametrize("first_writer", ["pause", "cancel"])
def test_cancel_remains_legal_when_listing_is_paused(
    r2_database: Engine, native_engines: dict[str, Engine], first_writer: str,
) -> None:
    """P2D-TX-09: two committed orders preserve QUEUED cancellation."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
    head_id = UUID(seed.job_id)
    api = native_engines["gpm_api_app"]
    cancel = _cancel_service(api)

    def pause() -> None:
        with api.begin() as api_writer:
            api_writer.execute(
                text("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :id"),
                {"id": seed.listing_id},
            )

    if first_writer == "pause":
        pause()
    result = cancel.cancel(principal=ClientPrincipal(UUID(seed.client_id)), job_id=head_id)
    assert result.status.value == "CANCELLED"
    if first_writer == "cancel":
        pause()
    assert_head_race_snapshot(
        _snapshot(r2_database, seed, (head_id,)),
        head_id=head_id, head_status="CANCELLED", requested_gpu_count=1,
    )
    with r2_database.connect() as observer:
        assert observer.execute(
            text("SELECT status FROM gpu_listings WHERE id = :id"),
            {"id": seed.listing_id},
        ).scalar_one() == "PAUSED"


def test_tx_submit_enqueue_seq_is_fifo_when_submission_timestamp_and_uuid_order_conflict(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    """P2D-DRT-01: TX-SUBMIT enqueue order wins when timestamp and UUID disagree."""
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        owner.execute(
            text(
                "UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() "
                "WHERE id = :id"
            ),
            {"id": seed.job_id},
        )
        proof = _proof(owner, seed)

    # Correlation IDs are returned as Job IDs by a test-only trigger. Give the first
    # submission the greater UUID, so neither submitted_at nor UUID can decide FIFO.
    correlation_prefix = uuid4().int & ~0xFF
    first_correlation = UUID(int=correlation_prefix | 2)
    second_correlation = UUID(int=correlation_prefix | 1)
    with r2_database.begin() as owner:
        owner.execute(text("""
            CREATE OR REPLACE FUNCTION public.p2d_drt01_fixture_submission_order()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $function$
            BEGIN
                IF NEW.idempotency_key IN ('p2d-drt-01-first', 'p2d-drt-01-second') THEN
                    NEW.submitted_at := TIMESTAMPTZ '2026-01-01 00:00:00+00';
                    NEW.id := NEW.correlation_id;
                END IF;
                RETURN NEW;
            END;
            $function$
        """))
        owner.execute(text("DROP TRIGGER IF EXISTS p2d_drt01_fixture_submission_order ON public.jobs"))
        owner.execute(text("""
            CREATE TRIGGER p2d_drt01_fixture_submission_order
            BEFORE INSERT ON public.jobs
            FOR EACH ROW EXECUTE FUNCTION public.p2d_drt01_fixture_submission_order()
        """))

    try:
        api = native_engines["gpm_api_app"]
        service = JobSubmitService(store=PostgresJobSubmissionStore(sessionmaker(api)))
        principal = ClientPrincipal(UUID(seed.client_id))
        request = SubmitJobRequest(
            listing_id=UUID(seed.listing_id), gpu_count=1, duration_seconds=60
        )
        first = service.submit(
            principal=principal,
            idempotency_key="p2d-drt-01-first",
            request=request,
            correlation_id=first_correlation,
        )
        second = service.submit(
            principal=principal,
            idempotency_key="p2d-drt-01-second",
            request=request,
            correlation_id=second_correlation,
        )
        assert not first.replayed and not second.replayed
        assert first.job.id.int > second.job.id.int

        with r2_database.connect() as observer:
            rows = observer.execute(
                text(
                    "SELECT id, status, submitted_at, enqueue_seq FROM jobs "
                    "WHERE id = ANY(:ids)"
                ),
                {"ids": [first.job.id, second.job.id]},
            ).mappings().all()
        by_id = {row["id"]: row for row in rows}
        assert set(by_id) == {first.job.id, second.job.id}
        assert by_id[first.job.id]["submitted_at"] == by_id[second.job.id]["submitted_at"]
        assert by_id[first.job.id]["enqueue_seq"] < by_id[second.job.id]["enqueue_seq"]

        allocated = _allocator(native_engines["gpm_manager_app"]).allocate_one_listing(
            UUID(seed.listing_id), proof
        )
        assert isinstance(allocated, Allocated)
        assert allocated.job_id == first.job.id

        with r2_database.connect() as observer:
            statuses = observer.execute(
                text("SELECT id, status FROM jobs WHERE id = ANY(:ids)"),
                {"ids": [first.job.id, second.job.id]},
            ).all()
            assert {row.id: row.status for row in statuses} == {
                first.job.id: "RUNNING",
                second.job.id: "QUEUED",
            }
            assert observer.execute(
                text("SELECT job_id FROM allocations")
            ).scalars().all() == [first.job.id]
        assert native_engines["gpm_manager_app"].pool.checkedout() == 0
    finally:
        with r2_database.begin() as owner:
            owner.execute(text("DROP TRIGGER IF EXISTS p2d_drt01_fixture_submission_order ON public.jobs"))
            owner.execute(text("DROP FUNCTION IF EXISTS public.p2d_drt01_fixture_submission_order()"))
