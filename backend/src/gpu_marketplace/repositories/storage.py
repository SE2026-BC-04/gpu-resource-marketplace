"""B-STORE persistence: reservations, write operations and the two quota ledgers (``0019_storage_schema``).

Every method is one ``READ COMMITTED`` unit of work as ``gpm_api_app``. No object-store call happens here: the adapter
calls ``begin_*``, performs the write outside any transaction and reports the result with ``complete_*``.

* Lock order: the object row, then the owner quota row, then the global quota row.
* A completion must name the ``generation`` and kind that its operation recorded, else nothing changes. It is then a
  compare-and-set on the object's ``generation``: a superseded or late writer closes its own operation and gets
  ``OBJECT_VERSION_CONFLICT``; the object does not change.
* An operation is never closed because its lease expired. ``close_failed`` is only for a definite result. A silent
  operation stays open, so its object stays ``DELETE_PENDING`` and charged (``DEC-P3-BSTORE-INTERFACE-03`` D2).
* Physical bytes are released only by ``confirm_deleted``: ``delete_checkpoint`` first proves that no operation is
  open, then the adapter lists the keys and sees no version. A listing taken while a writer was open proves nothing.
* Any failed or unconfirmed commit is ``STORAGE_UNAVAILABLE``: repeat the call with the same identifiers.

Promotion is not charged again: the reservation already holds the final copy, and the adapter must create the final
object conditionally, so a repeated promotion makes no second version. Snapshot, pin and reconciliation of silent
operations are not implemented.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import text

from gpu_marketplace.repositories.unit_of_work import (
    Committed,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)
from gpu_marketplace.storage import policy
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    ObjectManifest,
    ReserveUpload,
    UploadReservation,
)

T = TypeVar("T")


@dataclass(frozen=True)
class StorageLimits:
    """Deployment configuration. There are deliberately no defaults."""

    max_file_bytes: int
    temp_quota_bytes: int
    durable_quota_bytes: int
    global_physical_bytes: int
    reservation_ttl: timedelta
    lease: timedelta
    max_attempts: int


@dataclass(frozen=True)
class OperationTicket:
    """One recorded write. ``generation`` fences its completion."""

    operation_id: UUID
    object_id: UUID
    generation: int
    size_bytes: int
    sha256: str
    content_type: str
    staging_version_id: str | None  # what a promotion copies


_OBJECT = """
SELECT id, owner_id, purpose, state, size_bytes, sha256, content_type, staging_version_id, content_version, generation,
       attempts, created_at, available_at, reserved_until <= clock_timestamp() AS expired,
       EXISTS (SELECT 1 FROM storage_operations o WHERE o.object_id = storage_objects.id AND o.state = 'OPEN'
               AND o.lease_expires_at > clock_timestamp()) AS busy
  FROM storage_objects WHERE id = :id
"""


def _fail(code: ArtifactErrorCode) -> ArtifactError:
    return ArtifactError(code)


def _lock_object(tx: Transaction, object_id: UUID, owner_id: UUID | None = None) -> Any:
    """Lock first, then read: the lease and deadline flags must come from after the lock wait."""
    locked = tx.execute(text("SELECT owner_id FROM storage_objects WHERE id = :id FOR UPDATE"), {"id": object_id}).first()
    if locked is None or (owner_id is not None and locked.owner_id != owner_id):
        raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
    return tx.execute(text(_OBJECT), {"id": object_id}).one()


def _operation_counts(tx: Transaction, object_id: UUID) -> Any:
    return tx.execute(
        text(
            "SELECT count(*) AS total, count(*) FILTER (WHERE state = 'OPEN') AS open"
            " FROM storage_operations WHERE object_id = :id"
        ),
        {"id": object_id},
    ).one()


def _owner_quota(tx: Transaction, owner_id: UUID, purpose: str) -> Any:
    return tx.execute(
        text(
            "SELECT id, used_bytes, reserved_bytes FROM storage_quotas"
            " WHERE scope = 'OWNER' AND owner_id = :owner AND purpose = :purpose FOR UPDATE"
        ),
        {"owner": owner_id, "purpose": purpose},
    ).one()


def _global_quota(tx: Transaction) -> Any:
    return tx.execute(text("SELECT id, physical_bytes FROM storage_quotas WHERE scope = 'GLOBAL' FOR UPDATE")).one()


def _add_logical(tx: Transaction, quota_id: UUID, *, used: int = 0, reserved: int = 0) -> None:
    tx.execute(
        text(
            "UPDATE storage_quotas SET used_bytes = used_bytes + :used, reserved_bytes = reserved_bytes + :reserved,"
            " updated_at = clock_timestamp() WHERE id = :id"
        ),
        {"id": quota_id, "used": used, "reserved": reserved},
    )


def _add_physical(tx: Transaction, quota_id: UUID, delta: int) -> None:
    tx.execute(
        text(
            "UPDATE storage_quotas SET physical_bytes = physical_bytes + :delta, updated_at = clock_timestamp()"
            " WHERE id = :id"
        ),
        {"id": quota_id, "delta": delta},
    )


def _manifest(row: Any) -> ObjectManifest:
    return ObjectManifest(
        ref=AttachmentRef(row.id, row.content_version, row.sha256, row.size_bytes),
        owner_id=row.owner_id,
        purpose=ArtifactPurpose(row.purpose),
        state=ArtifactState(row.state),
        content_type=row.content_type,
        created_at=row.created_at,
    )


class PostgresStorageRepository:
    def __init__(self, unit_of_work: PostgresUnitOfWork, limits: StorageLimits) -> None:
        self._unit = unit_of_work
        self._limits = limits

    # --- units of work --------------------------------------------------------------

    def _write(self, body: Callable[[Transaction], T]) -> T:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable:
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
        if not isinstance(result, Committed):
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE)
        return result.value

    def _start(self, tx: Transaction, row: Any, *, kind: str, state: str, charged: int) -> OperationTicket:
        ticket = OperationTicket(
            uuid4(), row.id, row.generation + 1, row.size_bytes, row.sha256, row.content_type, row.staging_version_id
        )
        tx.execute(
            text(
                "INSERT INTO storage_operations (id, object_id, generation, kind, lease_expires_at, charged_bytes)"
                " VALUES (:id, :object, :generation, :kind, clock_timestamp() + :lease, :charged)"
            ),
            {
                "id": ticket.operation_id,
                "object": row.id,
                "generation": ticket.generation,
                "kind": kind,
                "lease": self._limits.lease,
                "charged": charged,
            },
        )
        tx.execute(
            text(
                "UPDATE storage_objects SET generation = :generation, state = :state,"
                " attempts = attempts + :attempt, updated_at = clock_timestamp() WHERE id = :id"
            ),
            {"id": row.id, "generation": ticket.generation, "state": state, "attempt": int(kind == "UPLOAD")},
        )
        return ticket

    def _complete(
        self,
        ticket: OperationTicket,
        version_id: str,
        *,
        kind: str,
        expected: ArtifactState,
        replayed: Callable[[Any], bool],
        apply: Callable[[Transaction, Any], None],
    ) -> ObjectManifest | None:
        """``apply`` runs only for the current writer. Returns the manifest once the object has one."""
        if not isinstance(version_id, str) or not version_id:
            raise _fail(ArtifactErrorCode.VALIDATION_ERROR)

        def body(tx: Transaction) -> tuple[bool, ObjectManifest | None]:
            row = _lock_object(tx, ticket.object_id)
            operation = tx.execute(
                text(
                    "SELECT state, version_id, generation, kind FROM storage_operations"
                    " WHERE id = :id AND object_id = :object"
                ),
                {"id": ticket.operation_id, "object": ticket.object_id},
            ).one()
            # The ticket is only a claim; the recorded operation decides what it may complete.
            if (operation.generation, operation.kind) != (ticket.generation, kind):
                raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            if operation.state == "CLOSED":
                # the same report again, after a commit whose answer was lost
                applied = operation.version_id == version_id and replayed(row)
            else:
                tx.execute(
                    text(
                        "UPDATE storage_operations SET state = 'CLOSED', version_id = :version,"
                        " closed_at = clock_timestamp() WHERE id = :id"
                    ),
                    {"id": ticket.operation_id, "version": version_id},
                )
                applied = policy.completion_applies(
                    operation_generation=operation.generation,
                    object_generation=row.generation,
                    state=ArtifactState(row.state),
                    expected=expected,
                )
                if applied:
                    apply(tx, row)
            current = tx.execute(text(_OBJECT), {"id": ticket.object_id}).one()
            return applied, _manifest(current) if current.content_version else None

        applied, manifest = self._write(body)
        if not applied:  # raised after COMMIT, so the operation stays closed
            raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
        return manifest

    # --- operations -----------------------------------------------------------------

    def reserve(self, owner_id: UUID, request: ReserveUpload) -> UploadReservation:
        limits = self._limits
        policy.validate_reserve(request, max_file_bytes=limits.max_file_bytes)
        purpose = request.purpose.value
        quota_limit = (
            limits.temp_quota_bytes if request.purpose is ArtifactPurpose.TEMP_JOB else limits.durable_quota_bytes
        )

        def body(tx: Transaction) -> UploadReservation:
            insert_quota = (
                "INSERT INTO storage_quotas (id, scope, owner_id, purpose) VALUES (:id, :scope, :owner, :purpose)"
                " ON CONFLICT DO NOTHING"
            )
            tx.execute(text(insert_quota), {"id": uuid4(), "scope": "OWNER", "owner": owner_id, "purpose": purpose})
            tx.execute(text(insert_quota), {"id": uuid4(), "scope": "GLOBAL", "owner": None, "purpose": None})
            # The owner row serializes replays of one request key.
            owner = _owner_quota(tx, owner_id, purpose)
            existing = tx.execute(
                text(
                    "SELECT id, purpose, state, size_bytes, sha256, content_type, reserved_until FROM storage_objects"
                    " WHERE owner_id = :owner AND origin = 'UPLOAD' AND request_key = :key"
                ),
                {"owner": owner_id, "key": request.request_key},
            ).first()
            if existing is not None:
                same = (existing.purpose, existing.size_bytes, existing.sha256, existing.content_type) == (
                    purpose,
                    request.size_bytes,
                    request.sha256,
                    request.content_type,
                )
                if not same:
                    raise _fail(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
                if existing.state == ArtifactState.DELETED:
                    raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
                return UploadReservation(existing.id, existing.id, existing.reserved_until)
            total = _global_quota(tx)
            physical = policy.reservation_physical_bytes(request.size_bytes)
            policy.check_quota(
                limit=quota_limit, used=owner.used_bytes, reserved=owner.reserved_bytes, requested=request.size_bytes
            )
            policy.check_quota(
                limit=limits.global_physical_bytes, used=total.physical_bytes, reserved=0, requested=physical
            )
            row = tx.execute(
                text(
                    "INSERT INTO storage_objects (id, owner_id, purpose, origin, request_key, size_bytes, sha256,"
                    " content_type, reserved_until) VALUES (:id, :owner, :purpose, 'UPLOAD', :key, :size, :sha, :type,"
                    " clock_timestamp() + :ttl) RETURNING id, reserved_until"
                ),
                {
                    "id": uuid4(),
                    "owner": owner_id,
                    "purpose": purpose,
                    "key": request.request_key,
                    "size": request.size_bytes,
                    "sha": request.sha256,
                    "type": request.content_type,
                    "ttl": limits.reservation_ttl,
                },
            ).one()
            _add_logical(tx, owner.id, reserved=request.size_bytes)
            _add_physical(tx, total.id, physical)
            return UploadReservation(row.id, row.id, row.reserved_until)

        return self._write(body)

    def begin_upload(self, owner_id: UUID, object_id: UUID) -> OperationTicket:
        def body(tx: Transaction) -> OperationTicket:
            row = _lock_object(tx, object_id, owner_id)
            policy.check_upload(ArtifactState(row.state), expired=row.expired, busy=row.busy)
            policy.check_attempts(started=row.attempts, max_attempts=self._limits.max_attempts)
            if row.attempts:  # the reservation covers the first staged version
                total = _global_quota(tx)
                policy.check_quota(
                    limit=self._limits.global_physical_bytes,
                    used=total.physical_bytes,
                    reserved=0,
                    requested=row.size_bytes,
                )
                _add_physical(tx, total.id, row.size_bytes)
            return self._start(tx, row, kind="UPLOAD", state="STAGING", charged=row.size_bytes)

        return self._write(body)

    def complete_upload(self, ticket: OperationTicket, version_id: str) -> None:
        def record(tx: Transaction, row: Any) -> None:
            tx.execute(
                text(
                    "UPDATE storage_objects SET staging_version_id = :version, updated_at = clock_timestamp()"
                    " WHERE id = :id"
                ),
                {"id": row.id, "version": version_id},
            )

        self._complete(
            ticket,
            version_id,
            kind="UPLOAD",
            expected=ArtifactState.STAGING,
            replayed=lambda row: row.staging_version_id == version_id,
            apply=record,
        )

    def begin_finalize(self, owner_id: UUID, object_id: UUID) -> OperationTicket | ObjectManifest:
        """An ``ObjectManifest`` is the replay of a finished finalize."""

        def body(tx: Transaction) -> OperationTicket | ObjectManifest:
            row = _lock_object(tx, object_id, owner_id)
            step = policy.check_finalize(
                ArtifactState(row.state),
                staged=row.staging_version_id is not None,
                expired=row.expired,
                busy=row.busy,
            )
            if step is policy.FinalizeStep.REPLAY:
                return _manifest(row)
            return self._start(tx, row, kind="PROMOTE", state="VERIFYING", charged=0)

        return self._write(body)

    def complete_finalize(self, ticket: OperationTicket, content_version: str) -> ObjectManifest:
        def publish(tx: Transaction, row: Any) -> None:
            tx.execute(
                text(
                    "UPDATE storage_objects SET state = 'AVAILABLE', content_version = :version,"
                    " available_at = clock_timestamp(), updated_at = clock_timestamp() WHERE id = :id"
                ),
                {"id": row.id, "version": content_version},
            )
            owner = _owner_quota(tx, row.owner_id, row.purpose)
            _add_logical(tx, owner.id, used=row.size_bytes, reserved=-row.size_bytes)

        manifest = self._complete(
            ticket,
            content_version,
            kind="PROMOTE",
            expected=ArtifactState.VERIFYING,
            replayed=lambda row: row.content_version == content_version,
            apply=publish,
        )
        assert manifest is not None
        return manifest

    def close_failed(self, ticket: OperationTicket) -> None:
        """Only for a definite result: the store answered the write, and this writer will create nothing more."""

        def body(tx: Transaction) -> None:
            _lock_object(tx, ticket.object_id)
            tx.execute(
                text(
                    "UPDATE storage_operations SET state = 'CLOSED', closed_at = clock_timestamp()"
                    " WHERE id = :id AND object_id = :object AND state = 'OPEN'"
                ),
                {"id": ticket.operation_id, "object": ticket.object_id},
            )

        self._write(body)

    def mark_delete(self, owner_id: UUID, object_id: UUID) -> ArtifactState:
        def body(tx: Transaction) -> ArtifactState:
            row = _lock_object(tx, object_id, owner_id)
            # No pin or snapshot writer exists yet; the revision that adds pins must check them here.
            policy.check_delete(ArtifactState(row.state), pinned=False, copy_source=False)
            tx.execute(
                text(
                    "UPDATE storage_objects SET state = 'DELETE_PENDING',"
                    " delete_requested_at = COALESCE(delete_requested_at, clock_timestamp()),"
                    " updated_at = clock_timestamp() WHERE id = :id"
                ),
                {"id": object_id},
            )
            return ArtifactState.DELETE_PENDING

        return self._write(body)

    def delete_checkpoint(self, object_id: UUID) -> int | None:
        """Take this **before** listing the object's keys. ``None`` while any operation is open.

        ``DELETE_PENDING`` starts no operation, so once all are closed no further version can appear.
        """

        def body(tx: Transaction) -> int | None:
            row = _lock_object(tx, object_id)
            if ArtifactState(row.state) not in (ArtifactState.DELETE_PENDING, ArtifactState.DELETED):
                raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            counts = _operation_counts(tx, object_id)
            return None if counts.open else counts.total

        return self._write(body)

    def confirm_deleted(self, object_id: UUID, *, checkpoint: int | None, remaining_versions: int) -> bool:
        """``remaining_versions``: what a listing of the object's keys showed, taken after ``delete_checkpoint``."""
        if type(remaining_versions) is not int or remaining_versions < 0:
            raise _fail(ArtifactErrorCode.VALIDATION_ERROR)

        def body(tx: Transaction) -> bool:
            row = _lock_object(tx, object_id)
            state = ArtifactState(row.state)
            if state is ArtifactState.DELETED:
                return True
            if state is not ArtifactState.DELETE_PENDING:
                raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            counts = _operation_counts(tx, object_id)
            if checkpoint != counts.total or not policy.may_confirm_deleted(
                open_operations=counts.open, remaining_versions=remaining_versions
            ):
                return False
            tx.execute(
                text(
                    "UPDATE storage_objects SET state = 'DELETED', deleted_at = clock_timestamp(),"
                    " updated_at = clock_timestamp() WHERE id = :id"
                ),
                {"id": object_id},
            )
            owner = _owner_quota(tx, row.owner_id, row.purpose)
            total = _global_quota(tx)
            if row.available_at is None:
                _add_logical(tx, owner.id, reserved=-row.size_bytes)
            else:
                _add_logical(tx, owner.id, used=-row.size_bytes)
            charged = policy.reservation_physical_bytes(row.size_bytes) + max(row.attempts - 1, 0) * row.size_bytes
            _add_physical(tx, total.id, -charged)
            return True

        return self._write(body)

    def get_manifest(self, owner_id: UUID, object_id: UUID) -> ObjectManifest:
        def body(tx: Transaction) -> ObjectManifest:
            row = tx.execute(text(_OBJECT + " AND owner_id = :owner"), {"id": object_id, "owner": owner_id}).first()
            if row is None or row.state == ArtifactState.DELETED:
                raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
            if row.content_version is None:
                raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            return _manifest(row)

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
