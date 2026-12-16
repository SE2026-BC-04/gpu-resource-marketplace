from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from gpu_marketplace.api.attachments import create_attachment_router
from gpu_marketplace.attachments.consumer import AttachmentConsumer
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    ObjectManifest,
)

_OWNER = UUID("11111111-1111-4111-8111-111111111111")
_OBJECT = UUID("2a222222-2222-4222-8222-222222222222")
_BODY = b"attachment-content"
_SHA256 = sha256(_BODY).hexdigest()
_CREATED = datetime(2026, 12, 16, 8, 9, 10, tzinfo=UTC)


class MemoryArtifactStore:
    def __init__(self, manifest: ObjectManifest | None = None) -> None:
        self.manifests: dict[UUID, ObjectManifest] = {}
        if manifest is not None:
            self.manifests[manifest.ref.object_id] = manifest
        self.get_error: ArtifactErrorCode | None = None
        self.download_error: ArtifactErrorCode | None = None
        self.delete_error: ArtifactErrorCode | None = None
        self.delete_state = ArtifactState.DELETED
        self.pinned: set[UUID] = set()
        self.get_calls = 0
        self.download_calls = 0
        self.delete_calls = 0
        self.stream_chunks = (_BODY[:5], _BODY[5:])

    def get_manifest(self, *, principal, object_id: UUID) -> ObjectManifest:
        self.get_calls += 1
        if self.get_error is not None:
            raise ArtifactError(self.get_error)
        manifest = self.manifests.get(object_id)
        if manifest is None or manifest.owner_id != principal.user_id:
            raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
        return manifest

    def download(self, *, principal, object_id: UUID) -> Iterator[bytes]:
        self.download_calls += 1
        manifest = self.get_manifest(principal=principal, object_id=object_id)
        if manifest.state is not ArtifactState.AVAILABLE:
            raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)

        def chunks() -> Iterator[bytes]:
            yield from self.stream_chunks
            if self.download_error is not None:
                raise ArtifactError(self.download_error)

        return chunks()

    def delete(self, *, principal, object_id: UUID) -> ArtifactState:
        self.delete_calls += 1
        if self.delete_error is not None:
            raise ArtifactError(self.delete_error)
        manifest = self.get_manifest(principal=principal, object_id=object_id)
        if object_id in self.pinned:
            raise ArtifactError(ArtifactErrorCode.OBJECT_HELD)
        assert manifest.owner_id == principal.user_id
        return self.delete_state


def _manifest(
    owner: UUID = _OWNER,
    *,
    object_id: UUID = _OBJECT,
    state: ArtifactState = ArtifactState.AVAILABLE,
    content_type: str = "application/octet-stream",
    created_at: datetime = _CREATED,
) -> ObjectManifest:
    return ObjectManifest(
        ref=AttachmentRef(object_id, "opaque-version-7", _SHA256, len(_BODY)),
        owner_id=owner,
        purpose=ArtifactPurpose.DURABLE_USER,
        state=state,
        content_type=content_type,
        created_at=created_at,
    )


def _client(
    store: MemoryArtifactStore,
    *,
    principal: AuthenticatedPrincipal | None = None,
    unauthenticated: bool = False,
    raise_stream_errors: bool = True,
) -> TestClient:
    app = FastAPI()
    identity = principal or AuthenticatedPrincipal(_OWNER, "CLIENT")

    def current_principal() -> AuthenticatedPrincipal:
        if unauthenticated:
            raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return identity

    app.include_router(
        create_attachment_router(
            consumer=AttachmentConsumer(store=store),
            principal_dependency=current_principal,
        )
    )
    return TestClient(app, raise_server_exceptions=raise_stream_errors)


def test_manifest_route_projects_exact_safe_fields_and_preserves_pending_state() -> (
    None
):
    manifest = _manifest(state=ArtifactState.DELETE_PENDING)
    store = MemoryArtifactStore(manifest)
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-request-id"]
    assert set(response.json()) == {
        "object_id",
        "content_version",
        "sha256",
        "size_bytes",
        "purpose",
        "state",
        "content_type",
        "created_at",
    }
    assert response.json() == {
        "object_id": str(_OBJECT),
        "content_version": "opaque-version-7",
        "sha256": _SHA256,
        "size_bytes": len(_BODY),
        "purpose": "DURABLE_USER",
        "state": "DELETE_PENDING",
        "content_type": "application/octet-stream",
        "created_at": "2026-12-16T08:09:10.000000Z",
    }
    assert "owner_id" not in response.text
    assert "request_key" not in response.text
    assert "bucket" not in response.text


def test_manifest_route_hides_missing_and_foreign_objects_and_rejects_noncanonical_id() -> (
    None
):
    owner = _manifest()
    store = MemoryArtifactStore(owner)
    foreign_client = _client(
        store,
        principal=AuthenticatedPrincipal(uuid4(), "CLIENT"),
    )

    foreign = foreign_client.get(f"/api/v1/artifacts/{_OBJECT}")
    missing = foreign_client.get(f"/api/v1/artifacts/{uuid4()}")
    malformed = foreign_client.get(f"/api/v1/artifacts/{str(_OBJECT).upper()}")

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["error"]["code"] == missing.json()["error"]["code"]
    assert malformed.status_code == 422
    assert store.get_calls == 2


@pytest.mark.parametrize("role", ["WORKER", "ADMIN"])
def test_wrong_role_is_rejected_before_store_access(role: str) -> None:
    store = MemoryArtifactStore(_manifest())
    response = _client(
        store,
        principal=AuthenticatedPrincipal(_OWNER, role),  # type: ignore[arg-type]
    ).get(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert store.get_calls == 0


def test_missing_authentication_is_challenged_before_store_access() -> None:
    store = MemoryArtifactStore(_manifest())
    response = _client(store, unauthenticated=True).get(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "UNAUTHORIZED"
    assert store.get_calls == 0


def test_content_route_streams_full_body_with_manifest_headers_and_no_range_support() -> (
    None
):
    manifest = _manifest(content_type="application/octet-stream")
    store = MemoryArtifactStore(manifest)
    response = _client(store).get(
        f"/api/v1/artifacts/{_OBJECT}/content",
        headers={"Range": "bytes=0-3"},
    )

    assert response.status_code == 200
    assert response.content == _BODY
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-length"] == str(len(_BODY))
    assert response.headers["content-disposition"] == "attachment"
    assert response.headers["x-content-sha256"] == _SHA256
    assert response.headers["cache-control"] == "private, no-store"
    assert "content-range" not in response.headers


def test_delete_pending_content_is_not_streamed() -> None:
    store = MemoryArtifactStore(_manifest(state=ArtifactState.DELETE_PENDING))
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}/content")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "OBJECT_NOT_FOUND"
    assert store.download_calls == 0


def test_delete_hides_foreign_and_missing_objects_with_the_same_not_found() -> None:
    store = MemoryArtifactStore(_manifest())
    foreign_client = _client(
        store,
        principal=AuthenticatedPrincipal(uuid4(), "CLIENT"),
    )

    foreign = foreign_client.delete(f"/api/v1/artifacts/{_OBJECT}")
    missing = foreign_client.delete(f"/api/v1/artifacts/{uuid4()}")

    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["error"]["code"] == missing.json()["error"]["code"]


def test_late_stream_failure_aborts_without_appending_an_error_envelope() -> None:
    store = MemoryArtifactStore(_manifest())
    store.stream_chunks = (_BODY[:5],)
    store.download_error = ArtifactErrorCode.DIGEST_MISMATCH
    response = _client(store, raise_stream_errors=False).get(
        f"/api/v1/artifacts/{_OBJECT}/content"
    )

    assert response.status_code == 200
    assert response.content == _BODY[:5]
    assert b'"error"' not in response.content


@pytest.mark.parametrize(
    ("state", "status", "body"),
    [
        (
            ArtifactState.DELETE_PENDING,
            202,
            {"state": "DELETE_PENDING"},
        ),
        (ArtifactState.DELETED, 204, b""),
    ],
)
def test_delete_route_returns_only_authoritative_pending_or_confirmed_state(
    state: ArtifactState, status: int, body: dict[str, str] | bytes
) -> None:
    store = MemoryArtifactStore(_manifest())
    store.delete_state = state
    response = _client(store).delete(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-request-id"]
    if isinstance(body, dict):
        assert response.json() == body
        assert set(response.json()) == {"state"}
    else:
        assert response.content == body


@pytest.mark.parametrize(
    ("error_code", "status", "public_code"),
    [
        (ArtifactErrorCode.VALIDATION_ERROR, 422, "VALIDATION_ERROR"),
        (ArtifactErrorCode.QUOTA_EXCEEDED, 409, "QUOTA_EXCEEDED"),
        (ArtifactErrorCode.OBJECT_NOT_FOUND, 404, "OBJECT_NOT_FOUND"),
        (ArtifactErrorCode.UPLOAD_EXPIRED, 410, "UPLOAD_EXPIRED"),
        (ArtifactErrorCode.DIGEST_MISMATCH, 422, "DIGEST_MISMATCH"),
        (ArtifactErrorCode.OBJECT_HELD, 409, "OBJECT_HELD"),
        (ArtifactErrorCode.OBJECT_VERSION_CONFLICT, 409, "OBJECT_VERSION_CONFLICT"),
        (ArtifactErrorCode.IDEMPOTENCY_CONFLICT, 409, "IDEMPOTENCY_CONFLICT"),
        (ArtifactErrorCode.UPLOAD_IN_PROGRESS, 409, "UPLOAD_IN_PROGRESS"),
        (ArtifactErrorCode.INTENT_NOT_FOUND, 404, "INTENT_NOT_FOUND"),
        (ArtifactErrorCode.INTENT_NOT_PINNABLE, 409, "INTENT_NOT_PINNABLE"),
        (ArtifactErrorCode.ATTACHMENT_TRANSFERRED, 409, "ATTACHMENT_TRANSFERRED"),
        (ArtifactErrorCode.ATTACHMENT_RELEASED, 409, "ATTACHMENT_RELEASED"),
        (ArtifactErrorCode.STORAGE_UNAVAILABLE, 503, "DEPENDENCY_UNAVAILABLE"),
    ],
)
def test_every_artifact_error_has_a_safe_public_mapping(
    error_code: ArtifactErrorCode, status: int, public_code: str
) -> None:
    store = MemoryArtifactStore(_manifest())
    store.get_error = error_code
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == status
    assert response.json()["error"]["code"] == public_code
    assert response.headers["cache-control"] == "private, no-store"
    assert "request_id" in response.json()["error"]


def test_held_delete_is_conflict_and_ambiguous_delete_is_unavailable() -> None:
    store = MemoryArtifactStore(_manifest())
    store.delete_error = ArtifactErrorCode.OBJECT_HELD
    held = _client(store).delete(f"/api/v1/artifacts/{_OBJECT}")
    assert held.status_code == 409
    assert held.json()["error"]["code"] == "OBJECT_HELD"

    store.delete_error = ArtifactErrorCode.STORAGE_UNAVAILABLE
    ambiguous = _client(store).delete(f"/api/v1/artifacts/{_OBJECT}")
    assert ambiguous.status_code == 503
    assert ambiguous.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert ambiguous.content != b""


def test_invalid_stored_content_type_fails_closed_without_header_injection() -> None:
    store = MemoryArtifactStore(
        _manifest(content_type="application/octet-stream\r\nX-Injected: yes")
    )
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}/content")

    assert response.status_code == 503
    assert response.headers["cache-control"] == "private, no-store"
    assert "x-injected" not in response.headers
    assert "X-Injected" not in response.text


def test_unclassified_store_error_is_sanitized() -> None:
    store = MemoryArtifactStore(_manifest())

    def raises_private_detail(*, principal, object_id: UUID) -> ObjectManifest:
        raise RuntimeError("private bucket credential")

    store.get_manifest = raises_private_detail  # type: ignore[method-assign]
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "private bucket credential" not in response.text
