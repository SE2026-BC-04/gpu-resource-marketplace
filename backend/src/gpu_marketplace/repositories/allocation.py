"""One Listing's fenced FIFO allocation in TV2's shared synchronous UoW.

This adapter accepts a readiness value only; TV1/TV3 own its live proof
provenance. It is not wired to the Manager runtime. No network I/O is made
under the Worker, Listing or Job locks.
"""

from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import JSONB

from gpu_marketplace.manager.allocation_dispatch_payload import build_allocation_dispatch_payload
from gpu_marketplace.manager.allocation_outcome_policy import map_fifo_no_write
from gpu_marketplace.manager.allocation_ports import (
    Allocated,
    AllocationOutcome,
    Blocked,
    CommitOutcomeUnknown,
    Noop,
    SignerReadiness,
)
from gpu_marketplace.manager.fifo_policy import JobSnapshot, ListingSnapshot, assess_fifo_head
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
    TransactionOwnershipLost,
)
from gpu_marketplace.repositories.worker_fence import lock_worker_shared, worker_is_held

_LOCATE = text("SELECT worker_id FROM gpu_listings WHERE id = :listing_id")
_LISTING_LOCK = text(
    "SELECT id, worker_id, status, total_gpu_count, allocated_gpu_count "
    "FROM gpu_listings WHERE id = :listing_id FOR UPDATE OF gpu_listings"
)
_FIFO_HEAD = text(
    "SELECT id, listing_id, worker_id, status, enqueue_seq, "
    "requested_gpu_count, duration_seconds FROM jobs "
    "WHERE listing_id = :listing_id AND status = 'QUEUED' "
    "ORDER BY enqueue_seq ASC LIMIT 1 FOR UPDATE OF jobs"
)
_ACTIVE_KEYS = text(
    "SELECT key_id, encode(sha256(public_key_raw), 'hex') AS fingerprint "
    "FROM worker_public_keys WHERE worker_id = :worker_id "
    "AND retired_at IS NULL LIMIT 2"
)
_DB_TIME = text("SELECT clock_timestamp()")
_RESERVE = text(
    "UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count + :gpu_count "
    "WHERE id = :listing_id AND status = 'ACTIVE' "
    "AND allocated_gpu_count + :gpu_count <= total_gpu_count "
    "RETURNING allocated_gpu_count"
)
_START_JOB = text(
    "UPDATE jobs SET status = 'RUNNING', started_at = :started_at "
    "WHERE id = :job_id AND listing_id = :listing_id "
    "AND worker_id = :worker_id AND status = 'QUEUED' RETURNING id"
)
_INSERT_ALLOCATION = text(
    "INSERT INTO allocations (job_id, listing_id, gpu_count, allocated_at) "
    "VALUES (:job_id, :listing_id, :gpu_count, :started_at)"
)
_INSERT_ATTEMPT = text(
    "INSERT INTO execution_attempts "
    "(attempt_id, job_id, started_at, finish_due_at, hard_deadline_at) "
    "VALUES (:attempt_id, :job_id, :started_at, :finish_due_at, :hard_deadline_at)"
)
_INSERT_OUTBOX = text(
    "INSERT INTO execution_outbox "
    "(event_id, attempt_id, event_type, dispatch_payload, next_retry_at) "
    "VALUES (:event_id, :attempt_id, 'EXECUTE_JOB', :payload, :dispatch_at)"
).bindparams(bindparam("payload", type_=JSONB))


class PostgresAllocationTransaction:
    """Allocate at most the true locked FIFO head; return after UoW cleanup."""

    def __init__(self, unit_of_work: PostgresUnitOfWork, *, local_demo_realtime_rental: bool = False) -> None:
        self._unit_of_work = unit_of_work
        self._local_demo_realtime_rental = local_demo_realtime_rental

    def allocate_one_listing(
        self, listing_id: UUID, signer: SignerReadiness
    ) -> AllocationOutcome:
        if not isinstance(listing_id, UUID) or not isinstance(signer, SignerReadiness):
            raise ValueError("listing_id and signer must have the approved types")
        # Stable even when the caller later reconciles an unknown COMMIT.
        attempt_id, event_id = uuid4(), uuid4()

        def allocate(transaction: Transaction) -> Allocated | Blocked | Noop | Abandon[Noop]:
            locator = transaction.execute(_LOCATE, {"listing_id": listing_id}).scalar_one_or_none()
            if locator is None:
                return Abandon(Noop("LISTING_NOT_FOUND"))
            lock_worker_shared(transaction, locator)
            listing = transaction.execute(
                _LISTING_LOCK, {"listing_id": listing_id}
            ).one_or_none()
            if listing is None or listing.worker_id != locator:
                return Abandon(Noop("LISTING_NOT_FOUND"))
            if listing.status != "ACTIVE":
                return Blocked("LISTING_NOT_ACTIVE")

            head = transaction.execute(_FIFO_HEAD, {"listing_id": listing_id}).one_or_none()
            snapshot = ListingSnapshot(
                listing_id, listing.status, listing.total_gpu_count, listing.allocated_gpu_count
            )
            job = None if head is None else JobSnapshot(
                head.id, head.listing_id, head.status, head.enqueue_seq, head.requested_gpu_count
            )
            assessment = assess_fifo_head(snapshot, job)
            no_write = map_fifo_no_write(
                assessment.assessment, blocked=Blocked, noop=Noop
            )
            if no_write is not None:
                return no_write
            if head is None or head.worker_id != locator:
                raise DependencyUnavailable()
            # After every lock and the locator rechecks, before the first write and whatever the signer says.
            if worker_is_held(transaction, locator):
                return Blocked("WORKER_SECURITY_HOLD")

            keys = transaction.execute(_ACTIVE_KEYS, {"worker_id": locator}).all()
            now = transaction.execute(_DB_TIME).scalar_one()
            if (
                len(keys) != 1
                or signer.worker_id != locator
                or keys[0].key_id != signer.key_id
                or keys[0].fingerprint != signer.public_key_fingerprint
                or now >= signer.proof_expires_at
            ):
                return Blocked("SIGNER_NOT_READY")

            gpu_count = head.requested_gpu_count
            if transaction.execute(
                _RESERVE,
                {"listing_id": listing_id, "gpu_count": gpu_count},
            ).scalar_one_or_none() is None:
                raise DependencyUnavailable()
            if transaction.execute(
                _START_JOB,
                {"job_id": head.id, "listing_id": listing_id,
                 "worker_id": locator, "started_at": now},
            ).scalar_one_or_none() != head.id:
                raise DependencyUnavailable()

            finish_due = now + timedelta(seconds=head.duration_seconds)
            hard_deadline = finish_due + timedelta(seconds=120)
            transaction.execute(
                _INSERT_ALLOCATION,
                {"job_id": head.id, "listing_id": listing_id,
                 "gpu_count": gpu_count, "started_at": now},
            )
            transaction.execute(
                _INSERT_ATTEMPT,
                {"attempt_id": attempt_id, "job_id": head.id, "started_at": now,
                 "finish_due_at": finish_due, "hard_deadline_at": hard_deadline},
            )
            payload = build_allocation_dispatch_payload(
                event_id=event_id, job_id=head.id, attempt_id=attempt_id,
                worker_id=locator, listing_id=listing_id,
                gpu_count=gpu_count, duration_seconds=head.duration_seconds,
                finish_due_at=finish_due, hard_deadline_at=hard_deadline,
            )
            transaction.execute(
                _INSERT_OUTBOX,
                {"event_id": event_id, "attempt_id": attempt_id,
                 "payload": payload,
                 # The local lease lives in the DB while the Simulator stays idle.
                 "dispatch_at": finish_due if self._local_demo_realtime_rental else now},
            )
            return Allocated(head.id, attempt_id, event_id)

        try:
            result = self._unit_of_work.write(allocate)
        except DependencyUnavailable as error:
            if error.sqlstate == "55P03" and error.uow_cleanup is Cleanup.CLEAN:
                return Noop("LOCK_BUSY")
            raise
        except TransactionOwnershipLost as error:
            if isinstance(error.intended, Allocated):
                return CommitOutcomeUnknown(
                    listing_id, error.intended.job_id,
                    error.intended.attempt_id, error.intended.event_id,
                )
            raise

        if isinstance(result, Abandoned):
            return result.value
        if isinstance(result, Committed) and result.cleanup is Cleanup.CLEAN:
            return result.value
        intended = result.value if isinstance(result, Committed) else result.intended
        if isinstance(intended, Allocated) and isinstance(result, (Committed, CommitUnknown)):
            return CommitOutcomeUnknown(
                listing_id, intended.job_id, intended.attempt_id, intended.event_id
            )
        if isinstance(result, CommitRolledBack) or isinstance(result, CommitUnknown):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        raise DependencyUnavailable()
