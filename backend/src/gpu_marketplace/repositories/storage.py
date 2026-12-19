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
object conditionally, so a repeated promotion makes no second version.

A snapshot is an object of origin ``SNAPSHOT``: it has no upload reservation, is charged its size once and is copied
conditionally, so a retry charges nothing more. Its source cannot be deleted while the copy is unfinished.

A pin takes the intent row first, then the object. A pinned object cannot be deleted until its intent is
``ABORTED_NO_JOB``; the pin row stays as history. Reconciliation of silent operations is not implemented.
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
    AttachmentPin,
    AttachmentRef,
    FinalizeDisposition,
    FinalizeResult,
    IntentFacts,
    IntentState,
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
SELECT id, owner_id, purpose, origin, state, source_object_id, source_content_version, size_bytes, sha256, content_type, staging_version_id, content_version, generation,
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


def _upload_reservation(row: Any) -> Any:
    if row.origin != "UPLOAD":
        raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
    return row


def _copy_source(tx: Transaction, object_id: UUID) -> bool:
    """A snapshot of this object may still be copied: unfinished and retryable, or written under a live lease."""
    return tx.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM storage_objects s WHERE s.source_object_id = :id"
            " AND s.state IN ('RESERVED', 'STAGING', 'VERIFYING') AND (s.reserved_until > clock_timestamp()"
            " OR EXISTS (SELECT 1 FROM storage_operations o WHERE o.object_id = s.id AND o.state = 'OPEN'"
            " AND o.lease_expires_at > clock_timestamp())))"
        ),
        {"id": object_id},
    ).scalar()


def _pinned(tx: Transaction, object_id: UUID) -> bool:
    return tx.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM storage_attachment_pins p JOIN escrow_intents i ON i.intent_id = p.intent_id"
            " WHERE p.object_id = :id AND i.state <> 'ABORTED_NO_JOB')"
        ),
        {"id": object_id},
    ).scalar()


def _intent_facts(tx: Transaction, intent_id: UUID) -> tuple[IntentFacts, UUID | None] | None:
    """Lock the intent, then read it: the deadline must come from after the lock wait."""
    key = {"id": intent_id}
    locked = tx.execute(text("SELECT 1 FROM escrow_intents WHERE intent_id = :id FOR UPDATE"), key).first()
    if locked is None:
        return None
    row = tx.execute(
        text(
            "SELECT client_id, state, quote_committed_at IS NOT NULL AS quoted, clock_timestamp() >= admit_by AS late,"
            " attachment_object_id FROM escrow_intents WHERE intent_id = :id"
        ),
        key,
    ).one()
    facts = IntentFacts(intent_id, row.client_id, IntentState(row.state), row.quoted, row.late)
    return facts, row.attachment_object_id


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


def _ensure_quota_rows(tx: Transaction, owner_id: UUID, purpose: str) -> None:
    insert = (
        "INSERT INTO storage_quotas (id, scope, owner_id, purpose) VALUES (:id, :scope, :owner, :purpose)"
        " ON CONFLICT DO NOTHING"
    )
    tx.execute(text(insert), {"id": uuid4(), "scope": "OWNER", "owner": owner_id, "purpose": purpose})
    tx.execute(text(insert), {"id": uuid4(), "scope": "GLOBAL", "owner": None, "purpose": None})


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
    ) -> tuple[ObjectManifest | None, bool]:
        """``apply`` runs only for the current writer. Returns the manifest once the object has one and whether this call
        ran ``apply`` and committed it (the only case that may be reported as a creation)."""
        if not isinstance(version_id, str) or not version_id:
            raise _fail(ArtifactErrorCode.VALIDATION_ERROR)

        def body(tx: Transaction) -> tuple[bool, ObjectManifest | None, bool]:
            created = False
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
                    created = True
            current = tx.execute(text(_OBJECT), {"id": ticket.object_id}).one()
            return applied, _manifest(current) if current.content_version else None, created

        applied, manifest, created = self._write(body)  # a non-Committed answer raised STORAGE_UNAVAILABLE inside
        if not applied:  # raised after COMMIT, so the operation stays closed
            raise _fail(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
        return manifest, created

    # --- operations -----------------------------------------------------------------

    def reserve(self, owner_id: UUID, request: ReserveUpload) -> UploadReservation:
        limits = self._limits
        policy.validate_reserve(request, max_file_bytes=limits.max_file_bytes)
        purpose = request.purpose.value
        quota_limit = (
            limits.temp_quota_bytes if request.purpose is ArtifactPurpose.TEMP_JOB else limits.durable_quota_bytes
        )

        def body(tx: Transaction) -> UploadReservation:
            _ensure_quota_rows(tx, owner_id, purpose)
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
            row = _upload_reservation(_lock_object(tx, object_id, owner_id))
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
            row = _upload_reservation(_lock_object(tx, object_id, owner_id))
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

    def begin_snapshot(
        self, owner_id: UUID, source: AttachmentRef, request_key: str
    ) -> OperationTicket | ObjectManifest:
        """An ``ObjectManifest`` is the replay of a finished copy. The source is checked only for a new key."""
        policy.validate_ref(source)
        policy.validate_request_key(request_key)
        purpose = ArtifactPurpose.TEMP_JOB.value
        find = text(
            "SELECT id FROM storage_objects WHERE owner_id = :owner AND origin = 'SNAPSHOT' AND request_key = :key"
        )
        key = {"owner": owner_id, "key": request_key}

        def body(tx: Transaction) -> OperationTicket | ObjectManifest:
            _ensure_quota_rows(tx, owner_id, purpose)
            # Objects first (source, then an existing copy), then quota. The source lock serializes with its delete.
            tx.execute(text("SELECT 1 FROM storage_objects WHERE id = :id FOR UPDATE"), {"id": source.object_id})
            known = tx.execute(find, key).scalar()
            if known is not None:
                _lock_object(tx, known, owner_id)
            owner = _owner_quota(tx, owner_id, purpose)  # serializes replays of one request key
            existing = tx.execute(find, key).scalar()
            if existing is None:
                return self._new_snapshot(tx, owner, owner_id, source, request_key)
            row = tx.execute(text(_OBJECT), {"id": existing}).one()
            step = policy.check_snapshot_replay(
                AttachmentRef(row.source_object_id, row.source_content_version, row.sha256, row.size_bytes),
                source=source,
                target=ArtifactState(row.state),
                expired=row.expired,
                busy=row.busy,
            )
            if step is policy.SnapshotStep.REPLAY:
                return _manifest(row)
            return self._start(tx, row, kind="SNAPSHOT_COPY", state="VERIFYING", charged=0)

        return self._write(body)

    def _new_snapshot(
        self, tx: Transaction, owner: Any, owner_id: UUID, source: AttachmentRef, request_key: str
    ) -> OperationTicket:
        original = tx.execute(text(_OBJECT), {"id": source.object_id}).first()
        if original is None or original.owner_id != owner_id or original.state == ArtifactState.DELETED:
            raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
        policy.check_snapshot_source(_manifest(original) if original.content_version else None, ref=source)
        total = _global_quota(tx)
        policy.check_quota(
            limit=self._limits.temp_quota_bytes,
            used=owner.used_bytes,
            reserved=owner.reserved_bytes,
            requested=source.size_bytes,
        )
        policy.check_quota(
            limit=self._limits.global_physical_bytes,
            used=total.physical_bytes,
            reserved=0,
            requested=source.size_bytes,
        )
        copy_id = uuid4()
        tx.execute(
            text(
                "INSERT INTO storage_objects (id, owner_id, purpose, origin, request_key, size_bytes, sha256,"
                " content_type, source_object_id, source_content_version, reserved_until) VALUES (:id, :owner,"
                " 'TEMP_JOB', 'SNAPSHOT', :key, :size, :sha, :type, :source, :version, clock_timestamp() + :ttl)"
            ),
            {
                "id": copy_id,
                "owner": owner_id,
                "key": request_key,
                "size": source.size_bytes,
                "sha": source.sha256,
                "type": original.content_type,
                "source": source.object_id,
                "version": source.content_version,
                "ttl": self._limits.reservation_ttl,
            },
        )
        _add_logical(tx, owner.id, reserved=source.size_bytes)
        _add_physical(tx, total.id, source.size_bytes)
        row = tx.execute(text(_OBJECT), {"id": copy_id}).one()
        return self._start(tx, row, kind="SNAPSHOT_COPY", state="VERIFYING", charged=source.size_bytes)

    def find_snapshot(self, owner_id: UUID, source_object_id: UUID, request_key: str) -> ObjectManifest | None:
        """The finished copy recorded under ``request_key``, also when its source is deleted.

        ``None`` when there is no finished copy; ``snapshot_to_temp`` then decides, and an open copy still holds its
        source against delete.
        """
        policy.validate_request_key(request_key)

        def body(tx: Transaction) -> ObjectManifest | None:
            row = tx.execute(
                text(
                    "SELECT id FROM storage_objects WHERE owner_id = :owner AND origin = 'SNAPSHOT'"
                    " AND request_key = :key"
                ),
                {"owner": owner_id, "key": request_key},
            ).first()
            if row is None:
                return None
            row = tx.execute(text(_OBJECT), {"id": row.id}).one()
            if row.source_object_id != source_object_id:
                raise _fail(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
            if row.state in (ArtifactState.DELETE_PENDING, ArtifactState.DELETED):
                raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
            return _manifest(row) if row.state == ArtifactState.AVAILABLE else None

        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None

    def complete_snapshot(self, ticket: OperationTicket, content_version: str) -> ObjectManifest:
        return self._publish(ticket, content_version, kind="SNAPSHOT_COPY")[0]

    def complete_finalize(self, ticket: OperationTicket, content_version: str) -> ObjectManifest:
        return self._publish(ticket, content_version, kind="PROMOTE")[0]

    def complete_finalize_result(self, ticket: OperationTicket, content_version: str) -> FinalizeResult:
        """``CREATED`` only when this call ran the publication and its commit is known; a closed operation read back
        (the same report again after a commit whose answer was lost) is ``REPLAYED``, never a creation."""
        manifest, created = self._publish(ticket, content_version, kind="PROMOTE")
        return FinalizeResult(manifest, FinalizeDisposition.CREATED if created else FinalizeDisposition.REPLAYED)

    def _publish(self, ticket: OperationTicket, content_version: str, *, kind: str) -> tuple[ObjectManifest, bool]:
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

        manifest, created = self._complete(
            ticket,
            content_version,
            kind=kind,
            expected=ArtifactState.VERIFYING,
            replayed=lambda row: row.content_version == content_version,
            apply=publish,
        )
        assert manifest is not None
        return manifest, created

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

    def pin(self, owner_id: UUID, intent_id: UUID, ref: AttachmentRef) -> AttachmentPin:
        """Lock order: the intent, then the object. A replay of the same ``ref`` follows the intent decision.

        ``ref`` is the object chosen at create or a ``TEMP_JOB`` snapshot copied from it.
        """
        policy.validate_ref(ref)

        def body(tx: Transaction) -> AttachmentPin:
            found = _intent_facts(tx, intent_id)
            facts, chosen = found if found is not None else (None, None)
            pinned = tx.execute(
                text(
                    "SELECT object_id, content_version, sha256, size_bytes FROM storage_attachment_pins"
                    " WHERE intent_id = :id"
                ),
                {"id": intent_id},
            ).first()
            existing = (
                None
                if pinned is None
                else AttachmentRef(pinned.object_id, pinned.content_version, pinned.sha256, pinned.size_bytes)
            )
            if policy.check_pinnable(facts, client_id=owner_id, ref=ref, existing=existing):
                return AttachmentPin(intent_id, ref)
            if chosen is None:
                raise _fail(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
            row = _lock_object(tx, ref.object_id, owner_id)
            if chosen not in (row.id, row.source_object_id):
                raise _fail(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
            policy.check_attachable(_manifest(row), client_id=owner_id, ref=ref)
            # The object lock may have waited past the deadline, so read the intent again.
            facts = _intent_facts(tx, intent_id)[0]
            policy.check_pinnable(facts, client_id=owner_id, ref=ref, existing=None)
            tx.execute(
                text(
                    "INSERT INTO storage_attachment_pins (intent_id, object_id, content_version, sha256, size_bytes)"
                    " VALUES (:intent, :object, :version, :sha, :size)"
                ),
                {
                    "intent": intent_id,
                    "object": ref.object_id,
                    "version": ref.content_version,
                    "sha": ref.sha256,
                    "size": ref.size_bytes,
                },
            )
            return AttachmentPin(intent_id, ref)

        return self._write(body)

    def mark_delete(self, owner_id: UUID, object_id: UUID) -> ArtifactState:
        def body(tx: Transaction) -> ArtifactState:
            row = _lock_object(tx, object_id, owner_id)
            policy.check_delete(
                ArtifactState(row.state), pinned=_pinned(tx, object_id), copy_source=_copy_source(tx, object_id)
            )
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
            if row.origin == "SNAPSHOT":  # one conditional copy, charged once
                charged = row.size_bytes
            else:
                charged = policy.reservation_physical_bytes(row.size_bytes)
                charged += max(row.attempts - 1, 0) * row.size_bytes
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
