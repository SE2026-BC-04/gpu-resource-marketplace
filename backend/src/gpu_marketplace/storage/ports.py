"""PROPOSED B-STORE attachment port for E-ATTACH.

See docs/development/handoffs/phase3/B-STORE_attachment_port_PROPOSED.md.
Nothing implements ``ArtifactStore`` yet and no router uses it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID


class ArtifactPurpose(StrEnum):
    TEMP_JOB = "TEMP_JOB"
    DURABLE_USER = "DURABLE_USER"


class ArtifactState(StrEnum):
    RESERVED = "RESERVED"
    STAGING = "STAGING"
    VERIFYING = "VERIFYING"
    AVAILABLE = "AVAILABLE"
    DELETE_PENDING = "DELETE_PENDING"
    DELETED = "DELETED"


class IntentState(StrEnum):
    PENDING = "PENDING"
    ADMITTED = "ADMITTED"
    ABORTED_NO_JOB = "ABORTED_NO_JOB"


class ArtifactErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    OBJECT_NOT_FOUND = "OBJECT_NOT_FOUND"
    UPLOAD_EXPIRED = "UPLOAD_EXPIRED"
    DIGEST_MISMATCH = "DIGEST_MISMATCH"
    OBJECT_HELD = "OBJECT_HELD"
    OBJECT_VERSION_CONFLICT = "OBJECT_VERSION_CONFLICT"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    UPLOAD_IN_PROGRESS = "UPLOAD_IN_PROGRESS"
    INTENT_NOT_FOUND = "INTENT_NOT_FOUND"
    INTENT_NOT_PINNABLE = "INTENT_NOT_PINNABLE"
    ATTACHMENT_TRANSFERRED = "ATTACHMENT_TRANSFERRED"
    ATTACHMENT_RELEASED = "ATTACHMENT_RELEASED"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"


class ArtifactError(Exception):
    """A rejected artifact operation; carries only the code, never keys or content."""

    def __init__(self, code: ArtifactErrorCode) -> None:
        self.code = code
        super().__init__(code.value)


class ArtifactPrincipal(Protocol):
    @property
    def user_id(self) -> UUID: ...

    @property
    def role(self) -> str: ...


@dataclass(frozen=True)
class AttachmentRef:
    """Immutable content identity; ``content_version`` is opaque to consumers."""

    object_id: UUID
    content_version: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ObjectManifest:
    ref: AttachmentRef
    owner_id: UUID
    purpose: ArtifactPurpose
    state: ArtifactState
    content_type: str
    created_at: datetime


@dataclass(frozen=True)
class ReserveUpload:
    purpose: ArtifactPurpose
    size_bytes: int
    sha256: str
    content_type: str
    request_key: str


@dataclass(frozen=True)
class UploadReservation:
    reservation_id: UUID
    object_id: UUID
    expires_at: datetime


@dataclass(frozen=True)
class AttachmentPin:
    intent_id: UUID
    ref: AttachmentRef


@dataclass(frozen=True)
class IntentFacts:
    """What pinning needs to know about a server-created job intent."""

    intent_id: UUID
    client_id: UUID
    state: IntentState
    quote_published: bool
    deadline_passed: bool  # decided from database time


class PinIntentReader(Protocol):
    """Seam to the intent persistence (E-INTENT / B-ADMIT); not implemented yet.

    ``lock_intent`` locks the row inside the pin transaction, before any quota or
    object lock, so a pin cannot race quote publication, admission or abort.
    """

    def lock_intent(self, *, intent_id: UUID) -> IntentFacts | None: ...


class ArtifactStore(Protocol):
    """Owner-scoped operations; every failure raises ``ArtifactError``.

    The owner always comes from ``principal``. No database transaction stays
    open across object I/O, and no key or object-store credential is returned.
    ``STORAGE_UNAVAILABLE`` means the outcome may be unknown: repeat the call
    with the same identifiers. ``upload`` replaces the whole content, never
    appends. ``get_manifest`` needs a finalized object. ``pin_attachment`` returns
    only an active pin; a transferred or released one is a typed error.
    """

    def reserve_upload(
        self, *, principal: ArtifactPrincipal, request: ReserveUpload
    ) -> UploadReservation: ...

    def upload(
        self, *, principal: ArtifactPrincipal, reservation_id: UUID, chunks: Iterable[bytes]
    ) -> None: ...

    def finalize_upload(
        self, *, principal: ArtifactPrincipal, reservation_id: UUID
    ) -> ObjectManifest: ...

    def get_manifest(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> ObjectManifest: ...

    def download(self, *, principal: ArtifactPrincipal, object_id: UUID) -> Iterator[bytes]: ...

    def find_snapshot(
        self, *, principal: ArtifactPrincipal, source_object_id: UUID, request_key: str
    ) -> ObjectManifest | None:
        """The finished copy recorded under ``request_key``, also after its source is deleted. Read only."""
        ...

    def snapshot_to_temp(
        self, *, principal: ArtifactPrincipal, source: AttachmentRef, request_key: str
    ) -> ObjectManifest: ...

    def pin_attachment(
        self, *, principal: ArtifactPrincipal, intent_id: UUID, ref: AttachmentRef
    ) -> AttachmentPin: ...

    def delete(self, *, principal: ArtifactPrincipal, object_id: UUID) -> ArtifactState: ...
