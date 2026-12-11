"""Pure B-STORE rules: request bounds, quota, lifecycle and attachability.

These checks only decide. The future repository must apply them to rows it has
locked; calling them on unlocked reads gives no guarantee.
"""

from __future__ import annotations

import re
from uuid import UUID

from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    ObjectManifest,
    ReserveUpload,
)

_SHA256 = re.compile(r"[0-9a-f]{64}")
_REQUEST_KEY = re.compile(r"[!-~]{8,128}")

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
