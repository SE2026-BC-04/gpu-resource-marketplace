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

_NEXT_STATES: dict[ArtifactState, frozenset[ArtifactState]] = {
    ArtifactState.RESERVED: frozenset({ArtifactState.STAGING, ArtifactState.DELETE_PENDING}),
    ArtifactState.STAGING: frozenset({ArtifactState.VERIFYING, ArtifactState.DELETE_PENDING}),
    ArtifactState.VERIFYING: frozenset({ArtifactState.AVAILABLE, ArtifactState.DELETE_PENDING}),
    ArtifactState.AVAILABLE: frozenset({ArtifactState.DELETE_PENDING}),
    ArtifactState.DELETE_PENDING: frozenset({ArtifactState.DELETED}),
    ArtifactState.DELETED: frozenset(),
}


def validate_reserve(request: ReserveUpload, *, max_file_bytes: int) -> None:
    if not (
        type(request.size_bytes) is int
        and 0 < request.size_bytes <= max_file_bytes
        and _SHA256.fullmatch(request.sha256)
        and request.content_type
        and _REQUEST_KEY.fullmatch(request.request_key)
    ):
        raise ArtifactError(ArtifactErrorCode.VALIDATION_ERROR)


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
    """Intent side of a pin; ``True`` means the same pin already exists.

    The object side is ``check_attachable``.
    """
    if intent is None or intent.client_id != client_id:
        raise ArtifactError(ArtifactErrorCode.INTENT_NOT_FOUND)
    if existing is not None:
        if existing != ref:
            raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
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
