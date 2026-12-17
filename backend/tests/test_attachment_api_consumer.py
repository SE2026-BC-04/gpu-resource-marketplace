from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentStoreFailure,
    AttachmentStoreOperation,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    ObjectManifest,
)

_BODY = b"attachment bytes"
_DIGEST = sha256(_BODY).hexdigest()
_CREATED = datetime(2026, 12, 16, tzinfo=UTC)


class BrokenIterable:
    def __iter__(self) -> Iterator[bytes]:
        raise RuntimeError("private-storage-detail")


class MemoryArtifactStore:
    def __init__(self) -> None:
        self.manifests: dict[UUID, ObjectManifest] = {}
        self.download_error: ArtifactError | Exception | None = None
        self.download_chunks = (_BODY[:5], _BODY[5:])
        self.download_result: object | None = None
        self.delete_state = ArtifactState.DELETED
        self.delete_error: ArtifactError | None = None
        self.pinned: set[UUID] = set()
        self.download_calls = 0
        self.delete_calls = 0
        self.seen_principals: list[AuthenticatedPrincipal] = []

    def get_manifest(
        self, *, principal: AuthenticatedPrincipal, object_id: UUID
    ) -> ObjectManifest:
        self.seen_principals.append(principal)
        manifest = self.manifests.get(object_id)
        if manifest is None or manifest.owner_id != principal.user_id:
            raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
        return manifest

    def download(
        self, *, principal: AuthenticatedPrincipal, object_id: UUID
    ) -> Iterator[bytes]:
        self.seen_principals.append(principal)
        self.download_calls += 1
        self.get_manifest(principal=principal, object_id=object_id)

        def stream() -> Iterator[bytes]:
            yield from self.download_chunks
            if self.download_error is not None:
                raise self.download_error

        return self.download_result if self.download_result is not None else stream()  # type: ignore[return-value]

    def delete(
        self, *, principal: AuthenticatedPrincipal, object_id: UUID
    ) -> ArtifactState:
        self.seen_principals.append(principal)
        self.delete_calls += 1
        if self.delete_error is not None:
            raise self.delete_error
        self.get_manifest(principal=principal, object_id=object_id)
        if object_id in self.pinned:
            raise ArtifactError(ArtifactErrorCode.OBJECT_HELD)
        if self.delete_state is ArtifactState.DELETED:
            self.manifests.pop(object_id, None)
        return self.delete_state


def _principal(*, role: str = "CLIENT") -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(user_id=uuid4(), role=role)  # type: ignore[arg-type]


def _manifest(
    principal: AuthenticatedPrincipal,
    *,
    object_id: UUID | None = None,
    state: ArtifactState = ArtifactState.AVAILABLE,
) -> ObjectManifest:
    ref = AttachmentRef(object_id or uuid4(), "content-v1", _DIGEST, len(_BODY))
    return ObjectManifest(
        ref,
        principal.user_id,
        ArtifactPurpose.DURABLE_USER,
        state,
        "application/octet-stream",
        _CREATED,
    )


def test_read_returns_authoritative_owned_manifest_and_denies_other_roles() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    consumer = AttachmentConsumer(store=store)

    assert (
        consumer.read_owned_attachment(
            principal=principal, object_id=manifest.ref.object_id
        )
        == manifest
    )

    calls = len(store.seen_principals)
    with pytest.raises(AttachmentConsumerError) as raised:
        consumer.read_owned_attachment(
            principal=_principal(role="WORKER"), object_id=manifest.ref.object_id
        )
    assert raised.value.code == "FORBIDDEN"
    assert len(store.seen_principals) == calls


def test_foreign_object_read_and_delete_fail_without_success_state() -> None:
    owner = _principal()
    foreign = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(owner)
    store.manifests[manifest.ref.object_id] = manifest
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as read_error:
        consumer.read_owned_attachment(
            principal=foreign, object_id=manifest.ref.object_id
        )
    with pytest.raises(AttachmentStoreFailure) as delete_error:
        consumer.delete_owned_attachment(
            principal=foreign, object_id=manifest.ref.object_id
        )

    assert read_error.value.code is ArtifactErrorCode.OBJECT_NOT_FOUND
    assert delete_error.value.code is ArtifactErrorCode.OBJECT_NOT_FOUND


def test_download_stream_is_lazy_and_preserves_manifest_identity() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    returned_manifest, chunks = AttachmentConsumer(
        store=store
    ).download_owned_attachment(principal=principal, object_id=manifest.ref.object_id)

    assert returned_manifest == manifest
    assert b"".join(chunks) == _BODY
    assert store.download_calls == 1


def test_download_late_store_error_is_typed_redacted_and_stops_after_partial_body() -> (
    None
):
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.download_error = ArtifactError(ArtifactErrorCode.DIGEST_MISMATCH)
    _, chunks = AttachmentConsumer(store=store).download_owned_attachment(
        principal=principal, object_id=manifest.ref.object_id
    )
    iterator = iter(chunks)

    assert next(iterator) == store.download_chunks[0]
    assert next(iterator) == store.download_chunks[1]
    with pytest.raises(AttachmentStoreFailure) as raised:
        next(iterator)

    assert raised.value.operation is AttachmentStoreOperation.DOWNLOAD
    assert raised.value.code is ArtifactErrorCode.DIGEST_MISMATCH
    assert "attachment bytes" not in str(raised.value)


def test_download_iterator_initialization_error_is_typed_and_redacted() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.download_result = BrokenIterable()

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).download_owned_attachment(
            principal=principal, object_id=manifest.ref.object_id
        )

    assert raised.value.operation is AttachmentStoreOperation.DOWNLOAD
    assert raised.value.code is None
    assert "private-storage-detail" not in str(raised.value)


def test_download_rejects_non_byte_chunks() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.download_chunks = ("not-bytes",)  # type: ignore[assignment]
    _, chunks = AttachmentConsumer(store=store).download_owned_attachment(
        principal=principal, object_id=manifest.ref.object_id
    )

    with pytest.raises(AttachmentConsumerError) as raised:
        next(iter(chunks))

    assert raised.value.code == "STORE_CONTRACT_VIOLATION"


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (ArtifactState.DELETE_PENDING, ArtifactState.DELETE_PENDING),
        (ArtifactState.DELETED, ArtifactState.DELETED),
    ],
)
def test_delete_returns_only_authoritative_pending_or_confirmed_state(
    state: ArtifactState, expected: ArtifactState
) -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.delete_state = state

    result = AttachmentConsumer(store=store).delete_owned_attachment(
        principal=principal, object_id=manifest.ref.object_id
    )

    assert result is expected
    assert store.delete_calls == 1


def test_delete_preserves_pin_guard_and_ambiguous_failure() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.pinned.add(manifest.ref.object_id)
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as held:
        consumer.delete_owned_attachment(
            principal=principal, object_id=manifest.ref.object_id
        )
    assert held.value.code is ArtifactErrorCode.OBJECT_HELD

    store.pinned.clear()
    store.delete_error = ArtifactError(ArtifactErrorCode.STORAGE_UNAVAILABLE)
    with pytest.raises(AttachmentStoreFailure) as ambiguous:
        consumer.delete_owned_attachment(
            principal=principal, object_id=manifest.ref.object_id
        )
    assert ambiguous.value.code is ArtifactErrorCode.STORAGE_UNAVAILABLE
    assert ambiguous.value.operation is AttachmentStoreOperation.DELETE


def test_delete_rejects_unrecognized_state_as_store_contract_violation() -> None:
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest
    store.delete_state = ArtifactState.AVAILABLE

    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).delete_owned_attachment(
            principal=principal, object_id=manifest.ref.object_id
        )

    assert raised.value.code == "STORE_CONTRACT_VIOLATION"


@pytest.mark.parametrize("advance", [False, True])
def test_download_explicit_close_releases_provider_once(advance):
    principal = _principal()
    store = MemoryArtifactStore()
    manifest = _manifest(principal)
    store.manifests[manifest.ref.object_id] = manifest

    class CloseTrackingIterator:
        closed = 0

        def __iter__(self):
            return self

        def __next__(self):
            return _BODY

        def close(self):
            self.closed += 1

    source = CloseTrackingIterator()
    store.download_result = source
    _, chunks = AttachmentConsumer(store=store).download_owned_attachment(
        principal=principal, object_id=manifest.ref.object_id
    )
    if advance:
        assert next(chunks) == _BODY
    chunks.close()
    chunks.close()
    assert source.closed == 1
    with pytest.raises(StopIteration):
        next(chunks)
