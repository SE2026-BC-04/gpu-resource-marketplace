"""B-STORE upload, finalize, download and delete over the repository and a versioned object store.

The repository records each write before it starts; no database transaction is open during object I/O. Keys are derived
from the object id only.
* A definite refusal closes the operation. An unknown outcome leaves it open, so the object stays charged.
* Promotion copies the recorded staged version to the final key once, then verifies the final bytes by SHA-256.
* Delete removes the visible versions. The object becomes ``DELETED`` only when no operation is open.
* Only a ``CLIENT`` principal is served. Any other role is ``OBJECT_NOT_FOUND`` before the database or the store.
"""

from __future__ import annotations

import hashlib
import tempfile
from collections.abc import Iterable, Iterator
from typing import Any
from uuid import UUID

from gpu_marketplace.repositories.storage import OperationTicket, PostgresStorageRepository
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPrincipal,
    ArtifactState,
    AttachmentPin,
    AttachmentRef,
    FinalizeDisposition,
    FinalizeResult,
    ObjectManifest,
    ReserveUpload,
    UploadReservation,
)
from gpu_marketplace.storage.s3_store import StoreRejected, StoreUnknown

_IN_MEMORY = 8 * 1024 * 1024


def _staging(object_id: UUID) -> str:
    return f"staging/{object_id}"


def _final(object_id: UUID) -> str:
    return f"final/{object_id}"


def _fail(code: ArtifactErrorCode) -> ArtifactError:
    return ArtifactError(code)


def _client(principal: ArtifactPrincipal) -> UUID:
    """The owner id of a Client; B-STORE §3 gives every other role the same answer as a missing object."""
    if principal.role != "CLIENT":
        raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)
    return principal.user_id


class S3ArtifactStore:
    def __init__(
        self, repository: PostgresStorageRepository, objects: Any, *, spool_directory: str | None = None
    ) -> None:
        """``objects`` is an ``S3ObjectStore`` or anything with the same five methods.

        One upload keeps at most ``_IN_MEMORY`` bytes of its body in memory plus the chunk in hand; a larger body goes
        to one unnamed temporary file of at most the reserved size, in ``spool_directory`` (the platform default when
        ``None``), which the operating system frees when the call or the process ends. The number of concurrent uploads
        is the caller's to bound.
        """
        self._repository = repository
        self._objects = objects
        self._spool_directory = spool_directory

    def reserve_upload(self, *, principal: ArtifactPrincipal, request: ReserveUpload) -> UploadReservation:
        return self._repository.reserve(_client(principal), request)

    def upload(self, *, principal: ArtifactPrincipal, reservation_id: UUID, chunks: Iterable[bytes]) -> None:
        ticket = self._repository.begin_upload(_client(principal), reservation_id)
        with tempfile.SpooledTemporaryFile(max_size=_IN_MEMORY, dir=self._spool_directory) as body:
            self._spool(ticket, chunks, body)
            try:
                version = self._objects.put(
                    _staging(ticket.object_id),
                    body,
                    size=ticket.size_bytes,
                    sha256=ticket.sha256,
                    content_type=ticket.content_type,
                )
            except StoreRejected as error:
                self._repository.close_failed(ticket)
                raise _fail(
                    ArtifactErrorCode.DIGEST_MISMATCH
                    if error.digest_mismatch
                    else ArtifactErrorCode.STORAGE_UNAVAILABLE
                ) from None
            except StoreUnknown:
                raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
        self._repository.complete_upload(ticket, version)

    def finalize_upload(self, *, principal: ArtifactPrincipal, reservation_id: UUID) -> ObjectManifest:
        return self.finalize_upload_result(principal=principal, reservation_id=reservation_id).manifest

    def finalize_upload_result(self, *, principal: ArtifactPrincipal, reservation_id: UUID) -> FinalizeResult:
        """The manifest and whether this call created the object or found it already final.

        An object that was ``AVAILABLE`` when this call took its lock is ``REPLAYED``. Only the call that runs the
        publication and learns its commit is ``CREATED``. A live competing writer is ``UPLOAD_IN_PROGRESS`` (nothing is
        claimed); an unknown ``COMMIT`` is ``STORAGE_UNAVAILABLE`` and is never reported as created.
        """
        step = self._repository.begin_finalize(_client(principal), reservation_id)
        if isinstance(step, ObjectManifest):
            return FinalizeResult(step, FinalizeDisposition.REPLAYED)
        version = self._copy(step, _staging(step.object_id), step.staging_version_id)
        return self._repository.complete_finalize_result(step, version)

    def snapshot_to_temp(
        self, *, principal: ArtifactPrincipal, source: AttachmentRef, request_key: str
    ) -> ObjectManifest:
        step = self._repository.begin_snapshot(_client(principal), source, request_key)
        if isinstance(step, ObjectManifest):
            return step
        version = self._copy(step, _final(source.object_id), source.content_version)
        return self._repository.complete_snapshot(step, version)

    def pin_attachment(self, *, principal: ArtifactPrincipal, intent_id: UUID, ref: AttachmentRef) -> AttachmentPin:
        return self._repository.pin(_client(principal), intent_id, ref)

    def find_snapshot(
        self, *, principal: ArtifactPrincipal, source_object_id: UUID, request_key: str
    ) -> ObjectManifest | None:
        return self._repository.find_snapshot(_client(principal), source_object_id, request_key)

    def _copy(self, step: OperationTicket, source_key: str, source_version: str) -> str:
        """Create and verify the final version of ``step``'s object from one exact source version."""
        try:
            version = self._objects.copy_once(source_key, source_version, _final(step.object_id))
        except StoreRejected:
            self._repository.close_failed(step)
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
        except StoreUnknown:
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
        # The copy was answered, so this writer creates nothing more. A failed verification must close the operation,
        # otherwise the object could never be deleted.
        try:
            self._verify(step, version)
        except BaseException:
            self._repository.close_failed(step)
            raise
        return version

    def _verify(self, step: OperationTicket, version: str) -> None:
        digest = hashlib.sha256()
        try:
            for chunk in self._objects.read(_final(step.object_id), version):
                digest.update(chunk)
        except (StoreRejected, StoreUnknown):
            raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
        if digest.hexdigest() != step.sha256:  # never publish it
            raise _fail(ArtifactErrorCode.DIGEST_MISMATCH)

    def get_manifest(self, *, principal: ArtifactPrincipal, object_id: UUID) -> ObjectManifest:
        return self._repository.get_manifest(_client(principal), object_id)

    def download(self, *, principal: ArtifactPrincipal, object_id: UUID) -> Iterator[bytes]:
        """Ownership and state are checked before the first byte; the size while reading; the digest after the last.

        The object-store read starts on the first advance. Closing the returned iterator closes it explicitly, so the
        response is released at once even while something else still references the inner iterator.
        """
        manifest = self._repository.get_manifest(_client(principal), object_id)
        if manifest.state is not ArtifactState.AVAILABLE:
            raise _fail(ArtifactErrorCode.OBJECT_NOT_FOUND)

        def stream() -> Iterator[bytes]:
            digest = hashlib.sha256()
            size = 0
            source = self._objects.read(_final(object_id), manifest.ref.content_version)
            try:
                for chunk in source:
                    size += len(chunk)
                    if size > manifest.ref.size_bytes:  # stop reading; never hand out bytes past the manifest
                        raise _fail(ArtifactErrorCode.DIGEST_MISMATCH)
                    digest.update(chunk)
                    yield chunk
            except (StoreRejected, StoreUnknown):
                raise _fail(ArtifactErrorCode.STORAGE_UNAVAILABLE) from None
            finally:
                close = getattr(source, "close", None)  # a plain iterator owns nothing to release
                if callable(close):
                    close()
            if size != manifest.ref.size_bytes or digest.hexdigest() != manifest.ref.sha256:
                raise _fail(ArtifactErrorCode.DIGEST_MISMATCH)

        return stream()

    def delete(self, *, principal: ArtifactPrincipal, object_id: UUID) -> ArtifactState:
        self._repository.mark_delete(_client(principal), object_id)
        checkpoint = self._repository.delete_checkpoint(object_id)  # before the listing
        keys = (_staging(object_id), _final(object_id))
        try:
            for key in keys:
                for version in self._objects.versions(key):
                    self._objects.delete_version(key, version)
            remaining = sum(len(self._objects.versions(key)) for key in keys)
        except (StoreRejected, StoreUnknown):
            return ArtifactState.DELETE_PENDING  # recorded; a later call finishes it
        deleted = self._repository.confirm_deleted(object_id, checkpoint=checkpoint, remaining_versions=remaining)
        return ArtifactState.DELETED if deleted else ArtifactState.DELETE_PENDING

    def _spool(self, ticket: OperationTicket, chunks: Iterable[bytes], body: Any) -> None:
        """Nothing has reached the object store yet, so every failure here closes the operation."""
        digest = hashlib.sha256()
        size = 0
        try:
            for chunk in chunks:
                size += len(chunk)
                if size > ticket.size_bytes:
                    break
                digest.update(chunk)
                body.write(chunk)
        except BaseException:
            self._repository.close_failed(ticket)
            raise
        if size != ticket.size_bytes or digest.hexdigest() != ticket.sha256:
            self._repository.close_failed(ticket)
            raise _fail(ArtifactErrorCode.DIGEST_MISMATCH)
        body.seek(0)
