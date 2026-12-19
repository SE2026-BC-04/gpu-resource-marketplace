"""PROPOSED B-STORE attachment port for E-ATTACH.

See docs/development/handoffs/phase3/B-STORE_attachment_port_PROPOSED.md.
Nothing implements ``ArtifactStore`` yet and no router uses it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol
from uuid import UUID

DOWNLOAD_CHUNK_BYTES: Final = 64 * 1024
"""Upper bound on every chunk ``ArtifactStore.download()`` yields and on every provider read behind it."""

DOWNLOAD_PROVIDER_PEAK_BYTES: Final = 2 * DOWNLOAD_CHUNK_BYTES
"""Upper bound on what one advance of a ``download()`` iterator allocates inside the provider and its S3 client.

Chunks the caller still holds are not included; a caller that keeps the previous chunk while it advances must reserve
it on top. Checked against the pinned botocore and urllib3 in ``tests/test_storage_download_contract.py``.
"""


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


class FinalizeDisposition(StrEnum):
    """What one ``finalize_upload_result`` call did, decided from the database and never inferred from timestamps.

    * ``CREATED``: this call published the object (it ran the promotion's commit and the commit is known).
    * ``REPLAYED``: the object was already ``AVAILABLE`` when this call took its lock, or another writer's completion of the
      same promotion was found closed. The stored manifest is returned and nothing was created by this call.

    An unknown ``COMMIT`` is never reported as ``CREATED``: the call raises ``STORAGE_UNAVAILABLE`` and a later call with the
    same reservation reads the outcome back as ``REPLAYED`` (API 200).
    """

    CREATED = "CREATED"
    REPLAYED = "REPLAYED"


@dataclass(frozen=True)
class FinalizeResult:
    manifest: ObjectManifest
    disposition: FinalizeDisposition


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

    def finalize_upload_result(
        self, *, principal: ArtifactPrincipal, reservation_id: UUID
    ) -> FinalizeResult:
        """Same as ``finalize_upload`` plus the authoritative ``FinalizeDisposition`` (API 201 CREATED, 200 REPLAYED).

        ``finalize_upload`` stays and returns this result's manifest, so existing callers keep working.
        """
        ...

    def get_manifest(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> ObjectManifest: ...

    def download(self, *, principal: ArtifactPrincipal, object_id: UUID) -> Iterator[bytes]:
        """The content of an ``AVAILABLE`` object, as a lazy iterator the caller must close.

        * Owner and state are checked before this returns; nothing is read from the object store before the first
          advance, so closing an unadvanced iterator releases nothing and needs nothing.
        * Every chunk is at most ``DOWNLOAD_CHUNK_BYTES``; one advance allocates at most
          ``DOWNLOAD_PROVIDER_PEAK_BYTES`` in the provider.
        * Closing the iterator at any point, including after an error, closes the object-store response at once.
        * Never more than the recorded ``size_bytes`` is yielded: the first byte past it, or a wrong SHA-256 at the
          end, raises ``DIGEST_MISMATCH``. A store failure raises ``STORAGE_UNAVAILABLE``.
        * Each object-store request is sent once, with the client's connect and read timeouts. There is no total
          deadline inside the provider: a caller that needs one checks it between advances.
        """
        ...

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
