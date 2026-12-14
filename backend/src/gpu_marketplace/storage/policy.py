"""Pure B-STORE rules: request bounds, quota, lifecycle and attachability.

These checks only decide. The future repository must apply them to rows it has
locked; calling them on unlocked reads gives no guarantee.
"""

from __future__ import annotations

import re
from enum import StrEnum
from uuid import UUID

from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    IntentFacts,
    IntentState,
    ObjectManifest,
    ReserveUpload,
)

_SHA256 = re.compile(r"[0-9a-f]{64}")
_REQUEST_KEY = re.compile(r"[ -~]{8,128}")  # same set as Job submission
_TOKEN = r"[A-Za-z0-9!#$&^_.+-]+"
_CONTENT_TYPE = re.compile(rf"{_TOKEN}/{_TOKEN}")  # shape only; no allowlist is decided
_MAX_CONTENT_TYPE = 127

_NEXT_STATES: dict[ArtifactState, frozenset[ArtifactState]] = {
    ArtifactState.RESERVED: frozenset({ArtifactState.STAGING, ArtifactState.DELETE_PENDING}),
    ArtifactState.STAGING: frozenset({ArtifactState.VERIFYING, ArtifactState.DELETE_PENDING}),
    ArtifactState.VERIFYING: frozenset({ArtifactState.AVAILABLE, ArtifactState.DELETE_PENDING}),
    ArtifactState.AVAILABLE: frozenset({ArtifactState.DELETE_PENDING}),
    ArtifactState.DELETE_PENDING: frozenset({ArtifactState.DELETED}),
    ArtifactState.DELETED: frozenset(),
}


def _require(condition: object) -> None:
    if not condition:
        raise ArtifactError(ArtifactErrorCode.VALIDATION_ERROR)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_request_key(request_key: object) -> None:
    _require(_matches(_REQUEST_KEY, request_key))


def validate_ref(ref: AttachmentRef) -> None:
    _require(
        isinstance(ref, AttachmentRef)
        and isinstance(ref.object_id, UUID)
        and isinstance(ref.content_version, str)
        and ref.content_version
        and _matches(_SHA256, ref.sha256)
        and type(ref.size_bytes) is int
        and ref.size_bytes > 0
    )


def validate_reserve(request: ReserveUpload, *, max_file_bytes: int) -> None:
    _require(
        isinstance(request.purpose, ArtifactPurpose)
        and type(request.size_bytes) is int
        and 0 < request.size_bytes <= max_file_bytes
        and _matches(_SHA256, request.sha256)
        and _matches(_CONTENT_TYPE, request.content_type)
        and len(request.content_type) <= _MAX_CONTENT_TYPE
    )
    validate_request_key(request.request_key)


def check_quota(*, limit: int, used: int, reserved: int, requested: int) -> None:
    if min(limit, used, reserved, requested) < 0:
        raise ValueError("quota counters must not be negative")
    if used + reserved + requested > limit:
        raise ArtifactError(ArtifactErrorCode.QUOTA_EXCEEDED)


def check_transition(current: ArtifactState, target: ArtifactState) -> None:
    if target not in _NEXT_STATES[current]:
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)


def check_attachable(manifest: ObjectManifest, *, client_id: UUID, ref: AttachmentRef) -> None:
    # Ownership first, so another user's object is indistinguishable from none.
    if manifest.owner_id != client_id or manifest.state is ArtifactState.DELETED:
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
    if (
        manifest.state is not ArtifactState.AVAILABLE
        or manifest.purpose is not ArtifactPurpose.TEMP_JOB
        or manifest.ref != ref
    ):
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)


def check_snapshot_source(manifest: ObjectManifest | None, *, ref: AttachmentRef) -> None:
    """For a new snapshot of an object already known to be the client's and not deleted."""
    if (
        manifest is None
        or manifest.state is not ArtifactState.AVAILABLE
        or manifest.purpose is not ArtifactPurpose.DURABLE_USER
        or manifest.ref != ref
    ):
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)


class FinalizeStep(StrEnum):
    PROMOTE = "PROMOTE"  # copy the recorded staged version to the final key
    RECONCILE = "RECONCILE"  # a promotion was interrupted: inspect the final key first
    REPLAY = "REPLAY"  # already final: return the stored manifest


def check_upload(state: ArtifactState, *, expired: bool, busy: bool) -> None:
    """``busy`` means another attempt holds an unexpired lease."""
    if state is ArtifactState.DELETED:
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
    if state not in (ArtifactState.RESERVED, ArtifactState.STAGING):
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    if expired:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_EXPIRED)
    if busy:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_IN_PROGRESS)


def check_finalize(
    state: ArtifactState, *, staged: bool, expired: bool, busy: bool
) -> FinalizeStep:
    """``staged`` means the exact version of a complete, verified upload is recorded."""
    if state is ArtifactState.DELETED:
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
    if state is ArtifactState.AVAILABLE:
        return FinalizeStep.REPLAY
    if state is ArtifactState.DELETE_PENDING:
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    if state is not ArtifactState.VERIFYING and expired:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_EXPIRED)
    if busy:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_IN_PROGRESS)
    if state is ArtifactState.VERIFYING:
        return FinalizeStep.RECONCILE
    if not staged:
        raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    return FinalizeStep.PROMOTE


def check_delete(state: ArtifactState, *, pinned: bool, copy_source: bool) -> None:
    """``copy_source``: a snapshot of this object is still being copied."""
    if state is ArtifactState.DELETED:
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
    if pinned or copy_source:
        raise ArtifactError(ArtifactErrorCode.OBJECT_HELD)


def check_pinnable(
    intent: IntentFacts | None,
    *,
    client_id: UUID,
    ref: AttachmentRef,
    existing: AttachmentRef | None,
) -> bool:
    """Intent side of a pin; ``True`` means the same pin exists and is active.

    ``existing`` is the recorded pin, kept as history after the intent is decided.
    The object side is ``check_attachable``, needed only for a new pin.
    """
    if intent is None or intent.client_id != client_id:
        raise ArtifactError(ArtifactErrorCode.INTENT_NOT_FOUND)
    if existing is not None:
        if existing != ref:
            raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
        if intent.state is IntentState.ADMITTED:
            raise ArtifactError(ArtifactErrorCode.ATTACHMENT_TRANSFERRED)
        if intent.state is IntentState.ABORTED_NO_JOB:
            raise ArtifactError(ArtifactErrorCode.ATTACHMENT_RELEASED)
        return True
    if (
        intent.state is not IntentState.PENDING
        or intent.quote_published
        or intent.deadline_passed
    ):
        raise ArtifactError(ArtifactErrorCode.INTENT_NOT_PINNABLE)
    return False


def attachment_identity(ref: AttachmentRef | None) -> dict[str, str | int] | None:
    """The ``attachment`` value of a quote request fingerprint; ``None`` if absent."""
    if ref is None:
        return None
    return {
        "object_id": str(ref.object_id),
        "content_version": ref.content_version,
        "sha256": ref.sha256,
        "size_bytes": ref.size_bytes,
    }


def completion_applies(
    *,
    operation_generation: int,
    object_generation: int,
    state: ArtifactState,
    expected: ArtifactState,
) -> bool:
    """Compare-and-set test for a finished write.

    ``False``: the operation was superseded or the object moved on. The caller
    changes nothing on the object and leaves the written version for cleanup.
    """
    return operation_generation == object_generation and state is expected


def may_abandon_operation(*, lease_expired: bool, writer_stopped: bool, quiesced: bool) -> bool:
    """Close a write whose writer never reported. A lease alone proves nothing."""
    return lease_expired and writer_stopped and quiesced


def may_confirm_deleted(*, open_operations: int, remaining_versions: int) -> bool:
    return open_operations == 0 and remaining_versions == 0


def may_release_bytes(*, operation_closed: bool, version_absent: bool) -> bool:
    """Physical quota follows the object store, never a database state change."""
    return operation_closed and version_absent


def reservation_physical_bytes(size_bytes: int) -> int:
    """One staging version and one final copy coexist during promotion."""
    return 2 * size_bytes


def check_attempts(*, started: int, max_attempts: int) -> None:
    if started >= max_attempts:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_EXPIRED)


class SnapshotStep(StrEnum):
    NEW = "NEW"  # check the source, then copy
    RECONCILE = "RECONCILE"  # an earlier copy did not finish
    REPLAY = "REPLAY"  # return the recorded copy; the source may be gone


def check_snapshot_replay(
    recorded_source: AttachmentRef | None,
    *,
    source: AttachmentRef,
    target: ArtifactState | None,
    expired: bool,
    busy: bool,
) -> SnapshotStep:
    """Decide by owner-scoped request key before looking at the source object."""
    if recorded_source is None:
        return SnapshotStep.NEW
    if recorded_source != source:
        raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
    if target in (ArtifactState.DELETE_PENDING, ArtifactState.DELETED):
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
    if target is ArtifactState.AVAILABLE:
        return SnapshotStep.REPLAY
    if expired:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_EXPIRED)
    if busy:
        raise ArtifactError(ArtifactErrorCode.UPLOAD_IN_PROGRESS)
    return SnapshotStep.RECONCILE
