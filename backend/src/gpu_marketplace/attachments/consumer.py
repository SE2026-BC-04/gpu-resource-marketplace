"""TV5's provisional E-ATTACH consumer orchestration.

This module is intentionally adapter-free. ``ArtifactStore`` is a temporary
structural consumer view of the proposed PR #216 port; remove this local view
and use the canonical port/errors when that interface is accepted and present
on the base. The adapter, routes, and persistence remain owned by TV2.
It preserves the complete immutable ref for the quote consumer; it does not
define a competing fingerprint. Once available, quote construction uses
``gpu_marketplace.storage.policy.attachment_identity(ref)`` from PR #216.

All methods receive the authenticated principal. They never accept an owner ID
from a request. The caller supplies an already-created, server-owned intent ID;
this module does not create or persist intents and does not transfer pins to
Jobs. Storage owns atomic authorization, idempotency, and pin conflict checks.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import is_dataclass
from enum import StrEnum
import re
from typing import Protocol, TypeVar
from uuid import UUID

_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_KEY = re.compile(r"[ -~]{8,128}\Z")
# Temporary normalization until #216's proposed ArtifactErrorCode is on base.
_STORE_ERROR_CODES = frozenset(
    {
        "VALIDATION_ERROR",
        "QUOTA_EXCEEDED",
        "OBJECT_NOT_FOUND",
        "UPLOAD_EXPIRED",
        "DIGEST_MISMATCH",
        "OBJECT_HELD",
        "OBJECT_VERSION_CONFLICT",
        "IDEMPOTENCY_CONFLICT",
        "UPLOAD_IN_PROGRESS",
        "INTENT_NOT_FOUND",
        "INTENT_NOT_PINNABLE",
        "ATTACHMENT_TRANSFERRED",
        "ATTACHMENT_RELEASED",
        "STORAGE_UNAVAILABLE",
    }
)
_T = TypeVar("_T")


class AttachmentStoreOperation(StrEnum):
    RESERVE_UPLOAD = "reserve_upload"
    UPLOAD = "upload"
    FINALIZE_UPLOAD = "finalize_upload"
    GET_MANIFEST = "get_manifest"
    SNAPSHOT_TO_TEMP = "snapshot_to_temp"
    PIN_ATTACHMENT = "pin_attachment"
    DELETE = "delete"


class AttachmentPrincipal(Protocol):
    @property
    def user_id(self) -> UUID: ...

    @property
    def role(self) -> str: ...


class AttachmentRef(Protocol):
    """Read-only structural view of PR #216's proposed AttachmentRef."""

    @property
    def object_id(self) -> UUID: ...

    @property
    def content_version(self) -> str: ...

    @property
    def sha256(self) -> str: ...

    @property
    def size_bytes(self) -> int: ...


class ReserveUpload(Protocol):
    purpose: StrEnum
    size_bytes: int
    sha256: str
    content_type: str
    request_key: str


class UploadReservation(Protocol):
    reservation_id: UUID
    object_id: UUID


class ObjectManifest(Protocol):
    ref: AttachmentRef
    owner_id: UUID
    purpose: StrEnum
    state: object


class AttachmentPin(Protocol):
    intent_id: UUID
    ref: AttachmentRef


class ArtifactStore(Protocol):
    """Subset of the proposed port required by E04A/E04B, supplied by DI."""

    def reserve_upload(
        self, *, principal: AttachmentPrincipal, request: ReserveUpload
    ) -> UploadReservation: ...

    def upload(
        self, *, principal: AttachmentPrincipal, reservation_id: UUID, chunks: Iterable[bytes]
    ) -> None: ...

    def finalize_upload(
        self, *, principal: AttachmentPrincipal, reservation_id: UUID
    ) -> ObjectManifest: ...

    def get_manifest(
        self, *, principal: AttachmentPrincipal, object_id: UUID
    ) -> ObjectManifest: ...

    def snapshot_to_temp(
        self, *, principal: AttachmentPrincipal, source: AttachmentRef, request_key: str
    ) -> ObjectManifest: ...

    def pin_attachment(
        self, *, principal: AttachmentPrincipal, intent_id: UUID, ref: AttachmentRef
    ) -> AttachmentPin: ...

    def delete(self, *, principal: AttachmentPrincipal, object_id: UUID) -> str: ...


class AttachmentConsumerErrorCode(StrEnum):
    FORBIDDEN = "FORBIDDEN"
    INVALID_ATTACHMENT = "INVALID_ATTACHMENT"
    STORE_CONTRACT_VIOLATION = "STORE_CONTRACT_VIOLATION"


class AttachmentConsumerError(Exception):
    """Redacted local consumer failure; contains no object or credential data."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class AttachmentStoreFailure(Exception):
    """Redacted operation/code for a failed injected store call.

    Provider exception text and chaining are discarded. ``code`` is the
    proposed ArtifactErrorCode when recognized, otherwise ``None``.
    """

    def __init__(self, *, operation: AttachmentStoreOperation, code: str | None) -> None:
        self.operation = operation
        self.code = code
        super().__init__(f"{operation.value}:{code or 'UNCLASSIFIED'}")


class AttachmentConsumer:
    """Orchestrate consumer calls while leaving durable semantics to the store."""

    def __init__(self, *, store: ArtifactStore) -> None:
        self._store = store

    def prepare_upload(
        self,
        *,
        principal: AttachmentPrincipal,
        request: ReserveUpload,
        chunks: Iterable[bytes],
    ) -> AttachmentRef:
        """Reserve, stream, and finalize using the caller's stable request key.

        ``chunks`` must be the complete content. A retry resends it from the
        beginning; the store replaces staging bytes rather than appending.
        No automatic retry is attempted. The operation and recognized error
        code are returned in ``AttachmentStoreFailure`` so the caller can retry
        with the same request key and reservation identity after STORAGE_UNAVAILABLE.
        """
        self._require_client(principal)
        _validate_reserve_request(request)
        reservation = _store_call(
            AttachmentStoreOperation.RESERVE_UPLOAD,
            lambda: self._store.reserve_upload(principal=principal, request=request),
        )
        try:
            reservation_id = reservation.reservation_id
            object_id = reservation.object_id
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        if not isinstance(reservation_id, UUID) or not isinstance(object_id, UUID):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        try:
            existing = _store_call(
                AttachmentStoreOperation.GET_MANIFEST,
                lambda: self._store.get_manifest(principal=principal, object_id=object_id),
            )
        except AttachmentStoreFailure as failure:
            if failure.code != "OBJECT_VERSION_CONFLICT":
                raise
            existing = None
        if existing is not None:
            existing_ref = self._validate_manifest(
                principal=principal,
                manifest=existing,
                expected_purpose=request.purpose,
                expected_object_id=object_id,
            )
            if existing_ref.sha256 != request.sha256 or existing_ref.size_bytes != request.size_bytes:
                raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
            return existing_ref

        try:
            _store_call(
                AttachmentStoreOperation.UPLOAD,
                lambda: self._store.upload(
                    principal=principal,
                    reservation_id=reservation_id,
                    chunks=_validated_chunks(chunks),
                ),
            )
        except AttachmentStoreFailure as failure:
            if failure.code != "OBJECT_VERSION_CONFLICT":
                raise
            # A prior finalize may have reached VERIFYING before its commit
            # outcome became unknown. Upload cannot alter that recorded staged
            # version; asking finalize again lets the store reconcile it or
            # return the state-specific failure without copying another version.
            manifest = _store_call(
                AttachmentStoreOperation.FINALIZE_UPLOAD,
                lambda: self._store.finalize_upload(
                    principal=principal, reservation_id=reservation_id
                ),
            )
        else:
            manifest = _store_call(
                AttachmentStoreOperation.FINALIZE_UPLOAD,
                lambda: self._store.finalize_upload(
                    principal=principal, reservation_id=reservation_id
                ),
            )
        ref = self._validate_manifest(
            principal=principal,
            manifest=manifest,
            expected_purpose=request.purpose,
            expected_object_id=object_id,
        )
        if ref.sha256 != request.sha256 or ref.size_bytes != request.size_bytes:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        return ref

    def pin_attachment(
        self,
        *,
        principal: AttachmentPrincipal,
        server_owned_intent_id: UUID,
        ref: AttachmentRef,
    ) -> AttachmentPin:
        """Delegate pin/replay precedence to the store for this intent and ref.

        In particular, a terminal historical pin must be resolved before any
        object-manifest lookup; ADMITTED/ABORTED_NO_JOB pins are not active.
        """
        self._require_client(principal)
        _validate_intent_id(server_owned_intent_id)
        _validate_ref(ref)
        pin = _store_call(
            AttachmentStoreOperation.PIN_ATTACHMENT,
            lambda: self._store.pin_attachment(
                principal=principal, intent_id=server_owned_intent_id, ref=ref
            ),
        )
        self._validate_pin(pin, intent_id=server_owned_intent_id, ref=ref)
        return pin

    def snapshot_durable_and_pin(
        self,
        *,
        principal: AttachmentPrincipal,
        server_owned_intent_id: UUID,
        source: AttachmentRef,
        request_key: str,
    ) -> AttachmentPin:
        """Snapshot an owned DURABLE_USER ref to TEMP_JOB, then pin it.

        ``server_owned_intent_id`` must already be a stable server-owned identity.
        The store checks the owner-scoped key and full source identity before
        requiring a live source, so a committed snapshot can be replayed after
        source deletion. Never generate a new key for an uncertain snapshot.
        This method does not persist intent state or transfer/release Job pins.
        """
        self._require_client(principal)
        _validate_intent_id(server_owned_intent_id)
        _validate_ref(source)
        _validate_request_key(request_key)
        snapshot = _store_call(
            AttachmentStoreOperation.SNAPSHOT_TO_TEMP,
            lambda: self._store.snapshot_to_temp(
                principal=principal, source=source, request_key=request_key
            ),
        )
        temp_ref = self._validate_manifest(
            principal=principal,
            manifest=snapshot,
            expected_purpose_name="TEMP_JOB",
        )
        if (
            temp_ref.object_id == source.object_id
            or temp_ref.sha256 != source.sha256
            or temp_ref.size_bytes != source.size_bytes
        ):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        pin = _store_call(
            AttachmentStoreOperation.PIN_ATTACHMENT,
            lambda: self._store.pin_attachment(
                principal=principal, intent_id=server_owned_intent_id, ref=temp_ref
            ),
        )
        self._validate_pin(pin, intent_id=server_owned_intent_id, ref=temp_ref)
        return pin

    def delete_owned_attachment(
        self, *, principal: AttachmentPrincipal, object_id: UUID
    ) -> str:
        """Delegate deletion; the store remains authoritative for owner and holds."""
        self._require_client(principal)
        if not isinstance(object_id, UUID):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
        state = _store_call(
            AttachmentStoreOperation.DELETE,
            lambda: self._store.delete(principal=principal, object_id=object_id),
        )
        if not isinstance(state, str) or state not in {"DELETE_PENDING", "DELETED"}:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        return state

    @staticmethod
    def _require_client(principal: AttachmentPrincipal) -> None:
        if not isinstance(principal.user_id, UUID) or principal.role != "CLIENT":
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.FORBIDDEN)

    @staticmethod
    def _validate_manifest(
        *,
        principal: AttachmentPrincipal,
        manifest: ObjectManifest,
        expected_purpose: StrEnum | None = None,
        expected_purpose_name: str | None = None,
        expected_object_id: UUID | None = None,
        expected_ref: AttachmentRef | None = None,
    ) -> AttachmentRef:
        try:
            owner_id = manifest.owner_id
            state = manifest.state
            purpose = manifest.purpose
            ref = manifest.ref
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        if not isinstance(owner_id, UUID) or owner_id != principal.user_id:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        if expected_purpose is not None:
            purpose_matches = (
                isinstance(purpose, StrEnum)
                and type(purpose) is type(expected_purpose)
                and purpose is expected_purpose
            )
        elif expected_purpose_name is not None:
            purpose_matches = _is_purpose_member(purpose, expected_purpose_name)
        else:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        if _value(state) != "AVAILABLE" or not purpose_matches:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
        _validate_ref(ref)
        if expected_object_id is not None and ref.object_id != expected_object_id:
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        if expected_ref is not None and _ref_identity(ref) != _ref_identity(expected_ref):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
        return ref

    @staticmethod
    def _validate_pin(pin: AttachmentPin, *, intent_id: UUID, ref: AttachmentRef) -> None:
        if not _frozen_dataclass(pin):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)
        try:
            returned_intent_id = pin.intent_id
            returned_ref = pin.ref
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        _validate_ref(returned_ref)
        if returned_intent_id != intent_id or _ref_identity(returned_ref) != _ref_identity(ref):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION)


def _validate_reserve_request(request: ReserveUpload) -> None:
    if not _frozen_dataclass(request):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
    if (
        type(request.size_bytes) is not int
        or request.size_bytes <= 0
        or not isinstance(request.sha256, str)
        or _LOWER_SHA256.fullmatch(request.sha256) is None
        or not isinstance(request.content_type, str)
        or not request.content_type
    ):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
    _validate_request_key(request.request_key)
    if not (
        _is_purpose_member(request.purpose, "TEMP_JOB")
        or _is_purpose_member(request.purpose, "DURABLE_USER")
    ):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _is_purpose_member(value: object, name: str) -> bool:
    """Accept enum members with the proposed ArtifactPurpose names, never strings."""
    return isinstance(value, StrEnum) and value.name == name and value.value == name


def _validate_request_key(value: str) -> None:
    if not isinstance(value, str) or _REQUEST_KEY.fullmatch(value) is None:
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _validate_ref(ref: AttachmentRef) -> None:
    if not _frozen_dataclass(ref):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
    if (
        not isinstance(ref.object_id, UUID)
        or not isinstance(ref.content_version, str)
        or not ref.content_version
        or not isinstance(ref.sha256, str)
        or _LOWER_SHA256.fullmatch(ref.sha256) is None
        or type(ref.size_bytes) is not int
        or ref.size_bytes <= 0
    ):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _validate_intent_id(intent_id: UUID) -> None:
    if not isinstance(intent_id, UUID):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _validated_chunks(chunks: Iterable[bytes]) -> Iterable[bytes]:
    for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)
        yield chunk


def _store_call(operation: AttachmentStoreOperation, call: Callable[[], _T]) -> _T:
    try:
        return call()
    except AttachmentConsumerError:
        raise
    except Exception as exc:
        raw_code = getattr(exc, "code", None)
        raw_code = _value(raw_code)
        code = raw_code if isinstance(raw_code, str) and raw_code in _STORE_ERROR_CODES else None
        raise AttachmentStoreFailure(operation=operation, code=code) from None


def _frozen_dataclass(value: object) -> bool:
    params = getattr(type(value), "__dataclass_params__", None)
    return is_dataclass(value) and bool(params and params.frozen)


def _value(value: object) -> object:
    return getattr(value, "value", value)


def _ref_identity(ref: AttachmentRef) -> tuple[UUID, str, str, int]:
    return (ref.object_id, ref.content_version, ref.sha256, ref.size_bytes)
