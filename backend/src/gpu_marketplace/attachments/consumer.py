"""TV5's adapter-free E-ATTACH consumer orchestration.

The consumer uses the canonical ArtifactStore value types and protocol from
``gpu_marketplace.storage.ports``. Store adapters and persistence remain owned
by TV2. The TV5 HTTP route factory is intentionally unmounted until validated
application composition is available.
It preserves the complete immutable ref for the quote consumer; it does not
define a competing fingerprint. Quote construction uses
``gpu_marketplace.storage.policy.attachment_identity(ref)``.

All methods receive the authenticated principal. They never accept an owner ID
from a request. The caller supplies an already-created, server-owned intent ID;
this module does not create or persist intents and does not transfer pins to
Jobs. Storage owns atomic authorization, idempotency, and pin conflict checks.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import is_dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPrincipal,
    ArtifactPurpose,
    ArtifactState,
    ArtifactStore,
    AttachmentPin,
    AttachmentRef,
    FinalizeDisposition,
    FinalizeResult,
    ObjectManifest,
    ReserveUpload,
    UploadReservation,
)

_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_REQUEST_KEY = re.compile(r"[ -~]{8,128}\Z")


class AttachmentStoreOperation(StrEnum):
    RESERVE_UPLOAD = "reserve_upload"
    UPLOAD = "upload"
    FINALIZE_UPLOAD = "finalize_upload"
    GET_MANIFEST = "get_manifest"
    DOWNLOAD = "download"
    FIND_SNAPSHOT = "find_snapshot"
    SNAPSHOT_TO_TEMP = "snapshot_to_temp"
    PIN_ATTACHMENT = "pin_attachment"
    DELETE = "delete"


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

    Provider exception text and chaining are discarded. ``code`` retains the
    canonical ArtifactErrorCode when supplied by the store, otherwise ``None``.
    """

    def __init__(
        self, *, operation: AttachmentStoreOperation, code: ArtifactErrorCode | None
    ) -> None:
        self.operation = operation
        self.code = code
        code_value = code.value if isinstance(code, ArtifactErrorCode) else code
        super().__init__(f"{operation.value}:{code_value or 'UNCLASSIFIED'}")


class AttachmentConsumer:
    """Orchestrate consumer calls while leaving durable semantics to the store."""

    def __init__(self, *, store: ArtifactStore) -> None:
        self._store = store

    def prepare_upload(
        self,
        *,
        principal: ArtifactPrincipal,
        request: ReserveUpload,
        chunks: Iterable[bytes],
    ) -> AttachmentRef:
        """Legacy ref-only wrapper for callers that do not expose HTTP status.

        Status-sensitive API code should call :meth:`prepare_upload_result` and
        preserve the store's authoritative CREATED/REPLAYED disposition.
        """
        return self.prepare_upload_result(
            principal=principal, request=request, chunks=chunks
        ).manifest.ref

    def prepare_upload_result(
        self,
        *,
        principal: ArtifactPrincipal,
        request: ReserveUpload,
        chunks: Iterable[bytes],
    ) -> FinalizeResult:
        """Reserve, stream, and finalize without discarding authoritative disposition.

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
        if not isinstance(reservation, UploadReservation):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        try:
            reservation_id = reservation.reservation_id
            object_id = reservation.object_id
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        if not isinstance(reservation_id, UUID) or not isinstance(object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        try:
            existing = _store_call(
                AttachmentStoreOperation.GET_MANIFEST,
                lambda: self._store.get_manifest(
                    principal=principal, object_id=object_id
                ),
            )
        except AttachmentStoreFailure as failure:
            if failure.code is not ArtifactErrorCode.OBJECT_VERSION_CONFLICT:
                raise
            existing = None
        if existing is not None:
            existing_ref = self._validate_manifest(
                principal=principal,
                manifest=existing,
                expected_purpose=request.purpose,
                expected_object_id=object_id,
            )
            if (
                existing_ref.sha256 != request.sha256
                or existing_ref.size_bytes != request.size_bytes
            ):
                raise AttachmentConsumerError(
                    AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
                )
            _validate_replayed_upload_content(chunks, request)
            result = self._finalize_upload_result(
                principal=principal,
                reservation_id=reservation_id,
                request=request,
                object_id=object_id,
            )
            if (
                result.disposition is not FinalizeDisposition.REPLAYED
                or result.manifest.ref != existing_ref
            ):
                raise AttachmentConsumerError(
                    AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
                )
            return result

        validated_chunks = _CompleteUploadContent(chunks, request)
        try:
            _store_call(
                AttachmentStoreOperation.UPLOAD,
                lambda: self._store.upload(
                    principal=principal,
                    reservation_id=reservation_id,
                    chunks=validated_chunks,
                ),
            )
        except AttachmentConsumerError as failure:
            validated_chunks.close()
            if validated_chunks.digest_mismatch:
                raise AttachmentStoreFailure(
                    operation=AttachmentStoreOperation.UPLOAD,
                    code=ArtifactErrorCode.DIGEST_MISMATCH,
                ) from None
            raise
        except AttachmentStoreFailure as failure:
            if failure.code is not ArtifactErrorCode.OBJECT_VERSION_CONFLICT:
                validated_chunks.close()
                raise
            # A prior finalize may have reached VERIFYING before its commit
            # outcome became unknown, or another request may have published
            # the object after our manifest read. An untouched or partially
            # consumed body is still a replay and must be validated exactly once
            # before asking the store for its authoritative finalize outcome.
            validated_chunks.validate_complete()
        if not validated_chunks.complete:
            validated_chunks.close()
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        result = self._finalize_upload_result(
            principal=principal,
            reservation_id=reservation_id,
            request=request,
            object_id=object_id,
        )
        return result

    def _finalize_upload_result(
        self,
        *,
        principal: ArtifactPrincipal,
        reservation_id: UUID,
        request: ReserveUpload,
        object_id: UUID,
    ) -> FinalizeResult:
        result = _store_call(
            AttachmentStoreOperation.FINALIZE_UPLOAD,
            lambda: self._store.finalize_upload_result(
                principal=principal, reservation_id=reservation_id
            ),
        )
        if (
            not isinstance(result, FinalizeResult)
            or not isinstance(result.disposition, FinalizeDisposition)
        ):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        self._validate_manifest(
            principal=principal,
            manifest=result.manifest,
            expected_purpose=request.purpose,
            expected_object_id=object_id,
        )
        if (
            result.manifest.ref.sha256 != request.sha256
            or result.manifest.ref.size_bytes != request.size_bytes
        ):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        return result

    def pin_attachment(
        self,
        *,
        principal: ArtifactPrincipal,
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

    def read_owned_durable_attachment(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> AttachmentRef:
        """Resolve an owned durable object ID to its authoritative immutable ref.

        This is the server-side lookup used before intent snapshot/pin. Callers
        supply only the selected object ID; owner, purpose, state and complete
        content identity are verified from the store manifest.
        """
        self._require_client(principal)
        if not isinstance(object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        manifest = _store_call(
            AttachmentStoreOperation.GET_MANIFEST,
            lambda: self._store.get_manifest(principal=principal, object_id=object_id),
        )
        return self._validate_manifest(
            principal=principal,
            manifest=manifest,
            expected_purpose=ArtifactPurpose.DURABLE_USER,
            expected_object_id=object_id,
        )

    def read_owned_attachment(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> ObjectManifest:
        """Return an authoritative, owner-checked manifest for public reads."""
        self._require_client(principal)
        if not isinstance(object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        manifest = _store_call(
            AttachmentStoreOperation.GET_MANIFEST,
            lambda: self._store.get_manifest(principal=principal, object_id=object_id),
        )
        if not isinstance(manifest, ObjectManifest):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        try:
            purpose = manifest.purpose
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        if not isinstance(purpose, ArtifactPurpose):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        self._validate_manifest(
            principal=principal,
            manifest=manifest,
            expected_purpose=purpose,
            expected_object_id=object_id,
            require_available=False,
        )
        return manifest

    def download_owned_attachment(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> tuple[ObjectManifest, _ValidatedDownloadChunks]:
        """Return a closeable, owner-checked canonical stream.

        HTTP consumers must exhaust and verify the stream before response-start.
        The caller owns closing the iterator even if it is never advanced.
        """
        manifest = self.read_owned_attachment(principal=principal, object_id=object_id)
        if manifest.state is not ArtifactState.AVAILABLE:
            # Match the canonical store's hidden-object refusal before opening a
            # stream. The provider repeats this state check to fence a race.
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.DOWNLOAD,
                code=ArtifactErrorCode.OBJECT_NOT_FOUND,
            )
        chunks = _store_call(
            AttachmentStoreOperation.DOWNLOAD,
            lambda: self._store.download(principal=principal, object_id=object_id),
        )
        try:
            iterator = iter(chunks)
        except BaseException:  # noqa: BLE001 -- close even on cancellation.
            # The returned object may own resources even if iter() fails.
            _close_download_source(chunks, suppress=True)
            try:
                raise
            except TypeError:
                raise AttachmentConsumerError(
                    AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
                ) from None
            except ArtifactError as error:
                raise AttachmentStoreFailure(
                    operation=AttachmentStoreOperation.DOWNLOAD,
                    code=error.code
                    if isinstance(error.code, ArtifactErrorCode)
                    else None,
                ) from None
            except Exception:  # noqa: BLE001 -- redact unknown iterator-provider details.
                raise AttachmentStoreFailure(
                    operation=AttachmentStoreOperation.DOWNLOAD,
                    code=None,
                ) from None
        if iterator is not chunks:
            _close_download_source(iterator, suppress=True)
            _close_download_source(chunks, suppress=True)
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        return manifest, _ValidatedDownloadChunks(iterator)

    def read_owned_intent_attachment(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> ObjectManifest:
        """Read an owned durable source or an already-temporary Job attachment.

        A selected ``TEMP_JOB`` object is already in the immutable attachment
        form required by ``pin_attachment``; copying it again would create an
        unnecessary second snapshot. Durable objects still go through the
        snapshot path. Other purposes, owners, states and malformed refs fail
        closed.
        """
        self._require_client(principal)
        if not isinstance(object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        manifest = _store_call(
            AttachmentStoreOperation.GET_MANIFEST,
            lambda: self._store.get_manifest(principal=principal, object_id=object_id),
        )
        if not isinstance(manifest, ObjectManifest):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        try:
            purpose = manifest.purpose
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        if not isinstance(purpose, ArtifactPurpose):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        if purpose not in {ArtifactPurpose.DURABLE_USER, ArtifactPurpose.TEMP_JOB}:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        self._validate_manifest(
            principal=principal,
            manifest=manifest,
            expected_purpose=purpose,
            expected_object_id=object_id,
        )
        return manifest

    def find_snapshot(
        self,
        *,
        principal: ArtifactPrincipal,
        source_object_id: UUID,
        request_key: str,
    ) -> AttachmentRef | None:
        """Resolve the completed TEMP_JOB copy recorded for this source and key.

        The storage port is supplied by the accepted B-STORE snapshot slice. A
        missing method fails closed; this adapter does not create a fallback
        lookup or a second persistence contract.
        """
        self._require_client(principal)
        if not isinstance(source_object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        _validate_request_key(request_key)
        finder = getattr(self._store, "find_snapshot", None)
        if not callable(finder):
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.FIND_SNAPSHOT, code=None
            )
        manifest = _store_call(
            AttachmentStoreOperation.FIND_SNAPSHOT,
            lambda: finder(
                principal=principal,
                source_object_id=source_object_id,
                request_key=request_key,
            ),
        )
        if manifest is None:
            return None
        ref = self._validate_manifest(
            principal=principal,
            manifest=manifest,
            expected_purpose=ArtifactPurpose.TEMP_JOB,
        )
        if ref.object_id == source_object_id:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        return ref

    def validate_reference(self, ref: AttachmentRef) -> AttachmentRef:
        """Validate the complete immutable reference shape from authoritative readback."""
        _validate_ref(ref)
        return ref

    def snapshot_durable_and_pin(
        self,
        *,
        principal: ArtifactPrincipal,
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
            expected_purpose=ArtifactPurpose.TEMP_JOB,
        )
        if (
            temp_ref.object_id == source.object_id
            or temp_ref.sha256 != source.sha256
            or temp_ref.size_bytes != source.size_bytes
        ):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        pin = _store_call(
            AttachmentStoreOperation.PIN_ATTACHMENT,
            lambda: self._store.pin_attachment(
                principal=principal, intent_id=server_owned_intent_id, ref=temp_ref
            ),
        )
        self._validate_pin(pin, intent_id=server_owned_intent_id, ref=temp_ref)
        return pin

    def delete_owned_attachment(
        self, *, principal: ArtifactPrincipal, object_id: UUID
    ) -> ArtifactState:
        """Delegate deletion; the store remains authoritative for owner and holds."""
        self._require_client(principal)
        if not isinstance(object_id, UUID):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        state = _store_call(
            AttachmentStoreOperation.DELETE,
            lambda: self._store.delete(principal=principal, object_id=object_id),
        )
        if not isinstance(state, ArtifactState) or state not in {
            ArtifactState.DELETE_PENDING,
            ArtifactState.DELETED,
        }:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        return state

    @staticmethod
    def _require_client(principal: ArtifactPrincipal) -> None:
        if not isinstance(principal.user_id, UUID) or principal.role != "CLIENT":
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.FORBIDDEN)

    @staticmethod
    def _validate_manifest(
        *,
        principal: ArtifactPrincipal,
        manifest: ObjectManifest,
        expected_purpose: ArtifactPurpose,
        expected_object_id: UUID | None = None,
        expected_ref: AttachmentRef | None = None,
        require_available: bool = True,
    ) -> AttachmentRef:
        if not isinstance(manifest, ObjectManifest):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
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
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        if not isinstance(state, ArtifactState) or not isinstance(
            purpose, ArtifactPurpose
        ):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        if (
            require_available and state is not ArtifactState.AVAILABLE
        ) or purpose is not expected_purpose:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        _validate_ref(ref)
        if expected_object_id is not None and ref.object_id != expected_object_id:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        if expected_ref is not None and _ref_identity(ref) != _ref_identity(
            expected_ref
        ):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        return ref

    @staticmethod
    def _validate_pin(
        pin: AttachmentPin, *, intent_id: UUID, ref: AttachmentRef
    ) -> None:
        if not isinstance(pin, AttachmentPin) or not _frozen_dataclass(pin):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )
        try:
            returned_intent_id = pin.intent_id
            returned_ref = pin.ref
        except AttributeError:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            ) from None
        _validate_ref(returned_ref)
        if returned_intent_id != intent_id or _ref_identity(
            returned_ref
        ) != _ref_identity(ref):
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
            )


def _validate_reserve_request(request: ReserveUpload) -> None:
    if not isinstance(request, ReserveUpload) or not _frozen_dataclass(request):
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
    if not isinstance(request.purpose, ArtifactPurpose):
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _validate_request_key(value: str) -> None:
    if not isinstance(value, str) or _REQUEST_KEY.fullmatch(value) is None:
        raise AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)


def _validate_ref(ref: AttachmentRef) -> None:
    if not isinstance(ref, AttachmentRef) or not _frozen_dataclass(ref):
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


class _CompleteUploadContent(Iterator[bytes]):
    """Hash one upload stream as the store consumes it; never replay the iterator."""

    def __init__(self, chunks: Iterable[bytes], request: ReserveUpload) -> None:
        self._source = iter(chunks)
        self._request = request
        self._digest = sha256()
        self._size = 0
        self._complete = False
        self._closed = False
        self._digest_mismatch = False

    def __iter__(self) -> _CompleteUploadContent:
        return self

    def __next__(self) -> bytes:
        if self._complete or self._closed:
            raise StopIteration
        try:
            chunk = next(self._source)
        except StopIteration:
            self._complete = True
            if (
                self._size != self._request.size_bytes
                or self._digest.hexdigest() != self._request.sha256
            ):
                self._digest_mismatch = True
                self.close()
                raise AttachmentConsumerError(
                    AttachmentConsumerErrorCode.INVALID_ATTACHMENT
                )
            raise
        except AttachmentConsumerError:
            self.close()
            raise
        except Exception:  # noqa: BLE001 -- redact request stream details.
            self.close()
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.UPLOAD, code=None
            ) from None
        if not isinstance(chunk, bytes):
            self.close()
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        self._size += len(chunk)
        if self._size > self._request.size_bytes:
            self._digest_mismatch = True
            self.close()
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )
        self._digest.update(chunk)
        return chunk

    @property
    def complete(self) -> bool:
        return self._complete

    @property
    def digest_mismatch(self) -> bool:
        return self._digest_mismatch

    def validate_complete(self) -> None:
        for _ in self:
            pass
        if self._digest_mismatch:
            raise AttachmentConsumerError(
                AttachmentConsumerErrorCode.INVALID_ATTACHMENT
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            close = getattr(self._source, "close", None)
            if callable(close):
                close()
        except Exception:  # noqa: BLE001 -- do not leak request-stream details.
            pass


def _validate_replayed_upload_content(
    chunks: Iterable[bytes], request: ReserveUpload
) -> None:
    """Require the complete retry body to match its immutable declared identity."""
    _CompleteUploadContent(chunks, request).validate_complete()


def _close_download_source(source: object, *, suppress: bool = False) -> None:
    try:
        close = getattr(source, "close", None)
        if callable(close):
            close()
    except Exception:  # noqa: BLE001 -- never leak provider cleanup details.
        if not suppress:
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.DOWNLOAD, code=None
            ) from None


class _ValidatedDownloadChunks(Iterator[bytes]):
    """Close the canonical iterator exactly once, including before first next()."""

    def __init__(self, source: Iterator[bytes]) -> None:
        self._source = source
        self._closed = False

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        try:
            chunk = next(self._source)
            if not isinstance(chunk, bytes):
                raise AttachmentConsumerError(
                    AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
                )
        except StopIteration:
            self.close()
            raise
        except BaseException:  # noqa: BLE001 -- close even on cancellation.
            self._close(suppress=True)
            try:
                raise
            except AttachmentConsumerError:
                raise
            except ArtifactError as error:
                raise AttachmentStoreFailure(
                    operation=AttachmentStoreOperation.DOWNLOAD,
                    code=error.code
                    if isinstance(error.code, ArtifactErrorCode)
                    else None,
                ) from None
            except Exception:  # noqa: BLE001 -- redact provider details.
                raise AttachmentStoreFailure(
                    operation=AttachmentStoreOperation.DOWNLOAD, code=None
                ) from None
        return chunk

    def close(self) -> None:
        self._close(suppress=False)

    def _close(self, *, suppress: bool) -> None:
        if not self._closed:
            self._closed = True
            _close_download_source(self._source, suppress=suppress)


def _store_call[T](operation: AttachmentStoreOperation, call: Callable[[], T]) -> T:
    try:
        return call()
    except AttachmentConsumerError:
        raise
    except ArtifactError as exc:
        code = exc.code if isinstance(exc.code, ArtifactErrorCode) else None
        raise AttachmentStoreFailure(operation=operation, code=code) from None
    except Exception:  # noqa: BLE001 -- redact provider exception details at this boundary.
        raise AttachmentStoreFailure(operation=operation, code=None) from None


def _frozen_dataclass(value: object) -> bool:
    params = getattr(type(value), "__dataclass_params__", None)
    return is_dataclass(value) and bool(params and params.frozen)


def _ref_identity(ref: AttachmentRef) -> tuple[UUID, str, str, int]:
    return (ref.object_id, ref.content_version, ref.sha256, ref.size_bytes)
