from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect, Request
from gpu_marketplace.api.attachments import (
    DownloadSpoolBudget,
    DownloadSpoolPolicy,
    create_attachment_router,
    _raise_upload_failure,
)
from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentConsumerErrorCode,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from http_test_support import loopback_http_client
from gpu_marketplace.storage.ports import (
    DOWNLOAD_CHUNK_BYTES,
    DOWNLOAD_PROVIDER_PEAK_BYTES,
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    FinalizeDisposition,
    FinalizeResult,
    ObjectManifest,
    ReserveUpload,
    UploadReservation,
)
from gpu_marketplace.storage.s3_store import S3ObjectStore

_OWNER = UUID("11111111-1111-4111-8111-111111111111")
_OBJECT = UUID("2a222222-2222-4222-8222-222222222222")
_BODY = b"attachment-content"
_SHA256 = sha256(_BODY).hexdigest()
_CREATED = datetime(2026, 12, 16, 8, 9, 10, tzinfo=UTC)
_UPLOAD_MAX_BYTES = 1024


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


class UploadMemoryArtifactStore(MemoryArtifactStore):
    def __init__(self) -> None:
        super().__init__()
        self.reservations: dict[tuple[UUID, str], tuple[ReserveUpload, UploadReservation]] = {}
        self.requests: dict[UUID, ReserveUpload] = {}
        self.staged: dict[UUID, bytes] = {}
        self.reserve_calls = 0
        self.upload_calls = 0
        self.finalize_calls = 0
        self.unknown_finalize_once = False
        self.upload_chunk_sizes: list[int] = []

    def reserve_upload(self, *, principal, request: ReserveUpload) -> UploadReservation:
        self.reserve_calls = getattr(self, "reserve_calls", 0) + 1
        key = (principal.user_id, request.request_key)
        prior = self.reservations.get(key)
        if prior is not None:
            old_request, reservation = prior
            if old_request != request:
                raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
            return reservation
        reservation = UploadReservation(uuid4(), uuid4(), datetime.now(UTC) + timedelta(minutes=1))
        self.reservations[key] = (request, reservation)
        self.requests[reservation.reservation_id] = request
        return reservation

    def get_manifest(self, *, principal, object_id: UUID) -> ObjectManifest:
        self.get_calls += 1
        manifest = self.manifests.get(object_id)
        if manifest is not None and manifest.owner_id == principal.user_id:
            return manifest
        if any(
            owner == principal.user_id and reservation.object_id == object_id
            for (owner, _), (_, reservation) in self.reservations.items()
        ):
            raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
        raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)

    def upload(self, *, principal, reservation_id: UUID, chunks) -> None:
        self.upload_calls += 1
        parts = tuple(chunks)
        self.upload_chunk_sizes.extend(len(chunk) for chunk in parts)
        content = b"".join(parts)
        request = self.requests[reservation_id]
        if (
            len(content) != request.size_bytes
            or sha256(content).hexdigest() != request.sha256
        ):
            raise ArtifactError(ArtifactErrorCode.DIGEST_MISMATCH)
        self.staged[reservation_id] = content

    def finalize_upload_result(self, *, principal, reservation_id: UUID) -> FinalizeResult:
        self.finalize_calls += 1
        request = self.requests[reservation_id]
        reservation = next(
            reservation
            for (_, _), (stored_request, reservation) in self.reservations.items()
            if stored_request.request_key == request.request_key
            and reservation.reservation_id == reservation_id
        )
        prior = self.manifests.get(reservation.object_id)
        if prior is not None:
            result = FinalizeResult(prior, FinalizeDisposition.REPLAYED)
        else:
            content = self.staged[reservation_id]
            manifest = _manifest(
                principal.user_id,
                object_id=reservation.object_id,
                content_type=request.content_type,
                body=content,
            )
            manifest = replace(manifest, purpose=request.purpose)
            self.manifests[reservation.object_id] = manifest
            result = FinalizeResult(manifest, FinalizeDisposition.CREATED)
        if self.unknown_finalize_once:
            self.unknown_finalize_once = False
            raise ArtifactError(ArtifactErrorCode.STORAGE_UNAVAILABLE)
        return result


def _manifest(
    owner: UUID = _OWNER,
    *,
    object_id: UUID = _OBJECT,
    state: ArtifactState = ArtifactState.AVAILABLE,
    content_type: str = "application/octet-stream",
    created_at: datetime = _CREATED,
    body: bytes = _BODY,
) -> ObjectManifest:
    return ObjectManifest(
        ref=AttachmentRef(
            object_id, "opaque-version-7", sha256(body).hexdigest(), len(body)
        ),
        owner_id=owner,
        purpose=ArtifactPurpose.DURABLE_USER,
        state=state,
        content_type=content_type,
        created_at=created_at,
    )


def _budget(**overrides) -> DownloadSpoolBudget:
    # Test-only small limits; production composition must supply approved values.
    return DownloadSpoolBudget(
        replace(
            DownloadSpoolPolicy(
                max_file_bytes=1024,
                memory_spool_bytes=8,
                total_memory_bytes=256 * 1024,
                total_disk_bytes=2048,
                max_concurrent=2,
                chunk_bytes=64,
                timeout_seconds=5,
                temp_dir=tempfile.gettempdir(),
            ),
            **overrides,
        )
    )


def _app(
    store: MemoryArtifactStore,
    *,
    principal: AuthenticatedPrincipal | None = None,
    unauthenticated: bool = False,
    budget: DownloadSpoolBudget | None = None,
    max_file_bytes: int = _UPLOAD_MAX_BYTES,
) -> FastAPI:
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
            download_budget=budget or _budget(),
            max_file_bytes=max_file_bytes,
        )
    )
    return app


def _client(
    store: MemoryArtifactStore,
    *,
    principal: AuthenticatedPrincipal | None = None,
    unauthenticated: bool = False,
    raise_stream_errors: bool = True,
    budget: DownloadSpoolBudget | None = None,
    max_file_bytes: int = _UPLOAD_MAX_BYTES,
) -> TestClient:
    return TestClient(
        _app(
            store,
            principal=principal,
            unauthenticated=unauthenticated,
            budget=budget,
            max_file_bytes=max_file_bytes,
        ),
        raise_server_exceptions=raise_stream_errors,
    )


def _upload_headers(*, content: bytes = _BODY, digest: str = _SHA256) -> dict[str, str]:
    return {
        "Idempotency-Key": "upload-key-01",
        "X-Artifact-Purpose": "DURABLE_USER",
        "X-Artifact-SHA256": digest,
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(content)),
    }


def test_upload_route_returns_created_then_authoritative_exact_replay() -> None:
    store = UploadMemoryArtifactStore()
    client = _client(store)

    created = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers())
    replayed = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers())

    assert created.status_code == 201
    assert replayed.status_code == 200
    assert replayed.json() == created.json()
    assert set(created.json()) == {
        "object_id",
        "content_version",
        "sha256",
        "size_bytes",
        "purpose",
        "state",
        "content_type",
        "created_at",
    }
    assert store.upload_calls == 1
    assert store.finalize_calls == 2


def test_upload_route_fails_closed_on_unknown_finalize_then_replays_authoritatively() -> None:
    store = UploadMemoryArtifactStore()
    store.unknown_finalize_once = True
    client = _client(store)

    uncertain = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers())
    replayed = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers())

    assert uncertain.status_code == 503
    assert uncertain.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "private" not in uncertain.text
    assert replayed.status_code == 200
    assert replayed.json()["sha256"] == _SHA256
    assert store.upload_calls == 1
    assert store.finalize_calls == 2


def test_upload_route_rejects_mismatched_bytes_on_idempotent_replay() -> None:
    store = UploadMemoryArtifactStore()
    client = _client(store)

    created = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers())
    mismatch = client.post(
        "/api/v1/artifacts/uploads",
        content=b"evil" + b"attachment-content"[4:],
        headers=_upload_headers(),
    )

    assert created.status_code == 201
    assert mismatch.status_code == 422
    assert mismatch.json()["error"]["code"] == "VALIDATION_ERROR"
    assert store.upload_calls == 1
    assert store.finalize_calls == 1


def test_upload_length_validation_failure_is_not_overridden_by_stream_error_status() -> None:
    failure = AttachmentConsumerError(AttachmentConsumerErrorCode.INVALID_ATTACHMENT)

    with pytest.raises(AttachmentConsumerError) as raised:
        _raise_upload_failure([failure], "STREAM_UNAVAILABLE")

    assert raised.value is failure


def test_upload_short_body_with_content_length_mismatch_keeps_validation_error(
    monkeypatch,
) -> None:
    store = UploadMemoryArtifactStore()
    async def truncated_stream(_request):
        yield _BODY[:5]
        raise ClientDisconnect()

    monkeypatch.setattr(Request, "stream", truncated_stream)
    with loopback_http_client(_app(store)) as client:
        response = client.post(
            "/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers()
        )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert store.finalize_calls == 0


def test_upload_route_rejects_declared_oversize_before_store_access() -> None:
    store = UploadMemoryArtifactStore()
    response = _client(store, max_file_bytes=len(_BODY) - 1).post(
        "/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers()
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert store.reserve_calls == 0
    assert store.upload_calls == 0
    assert store.finalize_calls == 0


def test_upload_route_enforces_cap_while_streaming_even_if_declared_size_is_smaller() -> None:
    store = UploadMemoryArtifactStore()
    body = b"x" * 65
    headers = _upload_headers(content=b"x", digest=sha256(b"x").hexdigest())
    response = _client(store, max_file_bytes=64).post(
        "/api/v1/artifacts/uploads", content=body, headers=headers
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert store.reserve_calls == 1
    assert store.finalize_calls == 0


@pytest.mark.parametrize("exhausted_resource", ["memory", "disk"])
def test_upload_route_rejects_when_shared_budget_is_full_before_store_access(
    exhausted_resource: str,
) -> None:
    store = UploadMemoryArtifactStore()
    size = len(_BODY)
    required_memory = 3 * size + 2 * _budget().policy.chunk_bytes
    if exhausted_resource == "memory":
        budget = _budget(total_memory_bytes=required_memory - 1)
    else:
        budget = _budget(total_disk_bytes=size - 1)

    response = _client(store, budget=budget).post(
        "/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers()
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert store.reserve_calls == store.upload_calls == store.finalize_calls == 0
    assert budget._active == budget._memory == budget._disk == 0


def test_upload_admission_remains_reserved_until_synchronous_provider_returns() -> None:
    entered = Event()
    release = Event()

    class BlockingUploadStore(UploadMemoryArtifactStore):
        def upload(self, *, principal, reservation_id: UUID, chunks) -> None:
            entered.set()
            if not release.wait(timeout=5):
                raise RuntimeError("bounded test barrier expired")
            super().upload(principal=principal, reservation_id=reservation_id, chunks=chunks)

    store = BlockingUploadStore()
    budget = _budget(max_concurrent=1)
    first = _client(store, budget=budget)
    second = _client(store, budget=budget)
    headers = _upload_headers()

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            first_result = executor.submit(
                first.post, "/api/v1/artifacts/uploads", content=_BODY, headers=headers
            )
            assert entered.wait(timeout=5)
            refused = second.post(
                "/api/v1/artifacts/uploads", content=_BODY, headers=headers
            )
            assert refused.status_code == 503
            assert refused.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
            assert store.reserve_calls == 1
            release.set()
            accepted = first_result.result(timeout=5)

        assert accepted.status_code == 201
        assert budget._active == budget._memory == budget._disk == 0
    finally:
        release.set()
        first.close()
        second.close()


def test_upload_timeout_cancels_stalled_body_and_releases_admission() -> None:
    store = UploadMemoryArtifactStore()
    budget = _budget(timeout_seconds=0.1)
    app = _client(store, budget=budget).app
    messages = []
    stalled = asyncio.Event()
    request_started = False

    async def receive():
        nonlocal request_started
        if not request_started:
            request_started = True
            return {
                "type": "http.request",
                "body": _BODY[:5],
                "more_body": True,
            }
        stalled.set()
        await asyncio.Future()

    async def send(message):
        messages.append(message)

    async def scenario():
        await app(_upload_scope(), receive, send)

    asyncio.run(scenario())

    assert stalled.is_set()
    starts = [message for message in messages if message["type"] == "http.response.start"]
    assert [message["status"] for message in starts] == [503]
    assert store.reserve_calls == 1
    assert store.upload_calls == 1
    assert store.finalize_calls == 0
    assert budget._active == budget._memory == budget._disk == 0


def test_upload_route_splits_provider_chunks_to_shared_budget_bound() -> None:
    body = b"x" * 200
    store = UploadMemoryArtifactStore()
    budget = _budget(chunk_bytes=64, max_file_bytes=200, total_disk_bytes=2048)
    response = _client(
        store, budget=budget, max_file_bytes=len(body)
    ).post(
        "/api/v1/artifacts/uploads",
        content=body,
        headers=_upload_headers(content=body, digest=sha256(body).hexdigest()),
    )

    assert response.status_code == 201
    assert store.upload_chunk_sizes
    assert max(store.upload_chunk_sizes) <= budget.policy.chunk_bytes
    assert sum(store.upload_chunk_sizes) == len(body)
    assert budget._active == budget._memory == budget._disk == 0


def test_upload_route_rejects_unauthenticated_client_before_storage_access() -> None:
    store = UploadMemoryArtifactStore()
    response = _client(store, unauthenticated=True).post(
        "/api/v1/artifacts/uploads", content=_BODY, headers=_upload_headers()
    )

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert store.reserve_calls == 0


def test_upload_route_rejects_malformed_content_length_without_storage_access() -> None:
    store = UploadMemoryArtifactStore()
    headers = _upload_headers()
    headers["Content-Length"] = "4x"
    response = _client(store).post(
        "/api/v1/artifacts/uploads", content=_BODY, headers=headers
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert store.reserve_calls == 0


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


def test_late_provider_digest_failure_is_503_before_content() -> None:
    store = MemoryArtifactStore(_manifest())
    store.stream_chunks = (_BODY[:5],)
    store.download_error = ArtifactErrorCode.DIGEST_MISMATCH
    response = _client(store).get(f"/api/v1/artifacts/{_OBJECT}/content")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert _BODY[:5] not in response.content
    assert "x-content-sha256" not in response.headers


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


class _TrackingIterator:
    def __init__(self, chunks, *, error=None, block=False):
        self.chunks = iter(chunks)
        self.error = error
        self.entered = Event()
        self.release = Event()
        self.closed = Event()
        self.close_calls = 0
        self.block = block

    def __iter__(self):
        return self

    def __next__(self):
        self.entered.set()
        if self.block:
            assert self.release.wait(5)
        try:
            return next(self.chunks)
        except StopIteration:
            if self.error is not None:
                raise self.error
            raise

    def close(self):
        self.close_calls += 1
        self.closed.set()


def _tracking_store(source, manifest: ObjectManifest | None = None):
    store = MemoryArtifactStore(manifest or _manifest())

    def download(**kwargs):
        store.download_calls += 1
        return source

    store.download = download
    return store


def _scope():
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/api/v1/artifacts/{_OBJECT}/content",
        "raw_path": f"/api/v1/artifacts/{_OBJECT}/content".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }


def _upload_scope():
    scope = _scope()
    path = "/api/v1/artifacts/uploads"
    scope.update(
        method="POST",
        path=path,
        raw_path=path.encode(),
        headers=[(name.lower().encode(), value.encode()) for name, value in _upload_headers().items()],
    )
    return scope


async def _capture(app, messages, *, disconnect=None, send_hook=None):
    async def receive():
        if disconnect is None:
            await asyncio.Future()
        else:
            await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if send_hook is not None:
            await send_hook(message)

    await app(_scope(), receive, send)


def _assert_503(messages):
    starts = [x for x in messages if x["type"] == "http.response.start"]
    assert [x["status"] for x in starts] == [503]
    headers = dict(starts[0]["headers"])
    assert b"x-content-sha256" not in headers
    assert headers[b"cache-control"] == b"private, no-store"
    body = b"".join(x.get("body", b"") for x in messages)
    assert json.loads(body)["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert _BODY not in body
    assert b"private-provider-detail" not in body


@pytest.mark.parametrize(
    "chunks,error",
    [
        ([b"x" * len(_BODY)], None),
        ([_BODY[:-1]], None),
        ([_BODY, b"x"], None),
        ([_BODY], ArtifactError(ArtifactErrorCode.DIGEST_MISMATCH)),
        ([_BODY[:5]], RuntimeError("private-provider-detail")),
        ([b"x" * 65], None),
    ],
)
def test_integrity_failures_never_send_200_or_artifact_bytes(chunks, error):
    source = _TrackingIterator(chunks, error=error)
    store = _tracking_store(source)
    messages = []
    asyncio.run(_capture(_client(store).app, messages))

    _assert_503(messages)
    assert source.close_calls == 1
    assert store.download_calls == 1


@pytest.mark.parametrize(
    "limit",
    [
        {"max_file_bytes": len(_BODY) - 1},
        {"total_disk_bytes": len(_BODY) - 1},
        {"total_memory_bytes": 127},
    ],
)
def test_spool_resource_exhaustion_is_503_without_content(limit):
    source = _TrackingIterator([_BODY])
    messages = []
    asyncio.run(
        _capture(
            _client(_tracking_store(source), budget=_budget(**limit)).app, messages
        )
    )
    _assert_503(messages)
    assert not source.entered.is_set()
    # Admission may fail before even asking the canonical store for an iterator.
    if "total_memory_bytes" not in limit:
        assert source.close_calls == 1


def test_provider_peak_is_reserved_before_the_first_read():
    source = _TrackingIterator([_BODY])
    store = _tracking_store(source)
    per_download = (
        DOWNLOAD_PROVIDER_PEAK_BYTES
        + DOWNLOAD_CHUNK_BYTES
        + 2 * _budget().policy.chunk_bytes
    )
    messages = []

    asyncio.run(
        _capture(
            _client(
                store,
                budget=_budget(total_memory_bytes=per_download - 1),
            ).app,
            messages,
        )
    )

    _assert_503(messages)
    assert store.download_calls == 0
    assert not source.entered.is_set()


def test_aggregate_provider_peak_reservation_blocks_a_second_read():
    policy = _budget().policy
    per_download = (
        DOWNLOAD_PROVIDER_PEAK_BYTES + DOWNLOAD_CHUNK_BYTES + 2 * policy.chunk_bytes
    )
    budget = _budget(
        max_concurrent=2,
        total_memory_bytes=2 * per_download - 1,
    )
    first = _TrackingIterator([_BODY], block=True)
    second = _TrackingIterator([_BODY])
    first_store = _tracking_store(first)
    second_store = _tracking_store(second)

    async def scenario():
        first_messages = []
        first_task = asyncio.create_task(
            _capture(
                _client(first_store, budget=budget).app,
                first_messages,
            )
        )
        await _wait_for_event(first.entered)
        second_messages = []
        try:
            await _capture(
                _client(second_store, budget=budget).app,
                second_messages,
            )
            _assert_503(second_messages)
            assert second_store.download_calls == 0
            assert not second.entered.is_set()
        finally:
            first.release.set()
            await asyncio.wait_for(first_task, 2)
        assert [
            message["status"]
            for message in first_messages
            if message["type"] == "http.response.start"
        ] == [200]
        assert first.close_calls == 1

    asyncio.run(scenario())


def test_provider_chunk_limit_is_independent_of_spool_send_size():
    body = b"z" * DOWNLOAD_CHUNK_BYTES
    manifest = _manifest(body=body)
    source = _TrackingIterator([body])
    store = _tracking_store(source, manifest)
    budget = _budget(
        max_file_bytes=len(body) + 1,
        total_disk_bytes=len(body) + 1,
        total_memory_bytes=2
        * (DOWNLOAD_PROVIDER_PEAK_BYTES + DOWNLOAD_CHUNK_BYTES + 2 * 16 * 1024),
        chunk_bytes=16 * 1024,
    )
    messages = []

    asyncio.run(
        _capture(
            _client(store, budget=budget).app,
            messages,
        )
    )

    assert [
        message["status"]
        for message in messages
        if message["type"] == "http.response.start"
    ] == [200]
    assert (
        b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        == body
    )
    assert source.close_calls == 1


def test_disk_spool_budget_reserves_both_overlapping_send_buffers():
    policy = _budget().policy
    two_send_buffer_charge = (
        DOWNLOAD_PROVIDER_PEAK_BYTES
        + DOWNLOAD_CHUNK_BYTES
        + 2 * policy.chunk_bytes
    )
    budget = _budget(total_memory_bytes=two_send_buffer_charge)
    payload = b"x" * (2 * policy.chunk_bytes + 1)

    with budget.admit():
        with tempfile.SpooledTemporaryFile(max_size=1, mode="w+b") as spool:
            spool.rollover()
            spool.write(payload)
            spool.seek(0)

            # The production loop evaluates the next read before replacing its
            # previous `body` local, so both send buffers overlap at this point.
            body = spool.read(policy.chunk_bytes)
            next_body = spool.read(policy.chunk_bytes)
            peak_send_bytes = len(body) + len(next_body)

            assert peak_send_bytes == 2 * policy.chunk_bytes
            assert budget._memory >= (
                DOWNLOAD_PROVIDER_PEAK_BYTES
                + DOWNLOAD_CHUNK_BYTES
                + peak_send_bytes
            )


def test_temporary_spool_creation_failure_is_503_and_closes_iterator(monkeypatch):
    source = _TrackingIterator([_BODY])

    def unavailable(**kwargs):
        raise OSError("private-provider-detail")

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", unavailable)
    messages = []
    asyncio.run(_capture(_client(_tracking_store(source)).app, messages))
    _assert_503(messages)
    assert source.close_calls == 1


@pytest.mark.parametrize("memory_spool_bytes", [8, 64])
def test_verified_spool_is_the_only_source_and_closes_on_send_failure(
    monkeypatch, memory_spool_bytes
):
    source = _TrackingIterator([_BODY[:5], _BODY[5:]])
    store = _tracking_store(source)
    spools = []
    original = tempfile.SpooledTemporaryFile

    def track(**kwargs):
        spool = original(**kwargs)
        spools.append(spool)
        return spool

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", track)

    async def send_hook(message):
        if message["type"] == "http.response.start":
            assert source.closed.is_set()
            assert spools[0]._rolled == (len(_BODY) > memory_spool_bytes)
        else:
            raise OSError("client disconnected")

    messages = []
    with pytest.raises(OSError):
        asyncio.run(
            _capture(
                _client(
                    store,
                    budget=_budget(
                        memory_spool_bytes=memory_spool_bytes,
                        total_memory_bytes=256 * 1024,
                    ),
                ).app,
                messages,
                send_hook=send_hook,
            )
        )
    assert [x["status"] for x in messages if x["type"] == "http.response.start"] == [
        200
    ]
    assert source.close_calls == store.download_calls == 1
    assert spools[0].closed


async def _wait_for_event(event):
    deadline = monotonic() + 3
    while not event.is_set():
        assert monotonic() < deadline
        await asyncio.sleep(0.005)


@pytest.mark.parametrize("cancel", [False, True])
def test_disconnect_or_cancellation_during_verification_closes_when_provider_returns(
    cancel,
):
    source = _TrackingIterator([_BODY], block=True)
    budget = _budget(max_concurrent=1)
    messages = []

    async def scenario():
        disconnect = asyncio.Event()
        task = asyncio.create_task(
            _capture(
                _client(_tracking_store(source), budget=budget).app,
                messages,
                disconnect=disconnect,
            )
        )
        await _wait_for_event(source.entered)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            disconnect.set()
            await asyncio.wait_for(task, 1)
        assert messages == []
        assert not source.closed.is_set()
        # Abandoned synchronous worker still owns the sole budget slot.
        rejected = []
        await _capture(
            _client(MemoryArtifactStore(_manifest()), budget=budget).app, rejected
        )
        _assert_503(rejected)
        source.release.set()
        await _wait_for_event(source.closed)
        assert messages == []
        assert source.close_calls == 1

    asyncio.run(scenario())


def test_deadline_returns_503_and_holds_budget_until_provider_cleanup():
    source = _TrackingIterator([_BODY], block=True)
    budget = _budget(max_concurrent=1, timeout_seconds=0.3)
    messages = []

    async def scenario():
        task = asyncio.create_task(
            _capture(_client(_tracking_store(source), budget=budget).app, messages)
        )
        await _wait_for_event(source.entered)
        await asyncio.wait_for(task, 2)
        _assert_503(messages)
        assert not source.closed.is_set()
        charged = (budget._memory, budget._disk)
        assert budget._active == 1
        assert charged != (0, 0)

        rejected = []
        await _capture(
            _client(MemoryArtifactStore(_manifest()), budget=budget).app, rejected
        )
        _assert_503(rejected)
        assert budget._active == 1
        assert (budget._memory, budget._disk) == charged

        source.release.set()
        await _wait_for_event(source.closed)
        assert source.close_calls == 1
        assert len([x for x in messages if x["type"] == "http.response.start"]) == 1
        deadline = monotonic() + 2
        while budget._active:
            assert monotonic() < deadline
            await asyncio.sleep(0.005)
        assert budget._active == budget._memory == budget._disk == 0

        later = []
        await _capture(
            _client(MemoryArtifactStore(_manifest()), budget=budget).app, later
        )
        assert [m["status"] for m in later if m["type"] == "http.response.start"] == [
            200
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("resource", ["disk", "memory"])
def test_aggregate_spool_reservation_stays_charged_through_transmission(resource):
    # Two requests fit the active-count limit, but not the selected byte budget.
    limits = (
        {
            "total_disk_bytes": len(_BODY),
            "total_memory_bytes": 2
            * (
                DOWNLOAD_PROVIDER_PEAK_BYTES
                + DOWNLOAD_CHUNK_BYTES
                + _budget().policy.chunk_bytes
                + _budget().policy.chunk_bytes
            ),
        }
        if resource == "disk"
        else {
            "memory_spool_bytes": 64,
            "total_memory_bytes": 2
            * (
                DOWNLOAD_PROVIDER_PEAK_BYTES
                + DOWNLOAD_CHUNK_BYTES
                + 64
                + 64
                + 2 * len(_BODY)
            )
            - 1,
        }
    )
    # For disk, leave RAM for two independent worker chunk reservations.
    budget = _budget(**limits)
    first = _TrackingIterator([_BODY])
    second = _TrackingIterator([_BODY])

    async def scenario():
        sent_start = asyncio.Event()
        finish = asyncio.Event()
        messages = []

        async def send_hook(message):
            if message["type"] == "http.response.start":
                sent_start.set()
                await finish.wait()

        task = asyncio.create_task(
            _capture(
                _client(_tracking_store(first), budget=budget).app,
                messages,
                send_hook=send_hook,
            )
        )
        await asyncio.wait_for(sent_start.wait(), 2)
        rejected = []
        await _capture(_client(_tracking_store(second), budget=budget).app, rejected)
        _assert_503(rejected)
        assert not second.entered.is_set()
        assert second.closed.is_set()
        finish.set()
        await asyncio.wait_for(task, 2)
        assert b"".join(m.get("body", b"") for m in messages) == _BODY
        # The reservation is released after the spool closes.
        later = []
        await _capture(
            _client(MemoryArtifactStore(_manifest()), budget=budget).app, later
        )
        assert [m["status"] for m in later if m["type"] == "http.response.start"] == [
            200
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [True, False])
def test_stream_cancellation_or_disconnect_releases_verified_spool(monkeypatch, cancel):
    spools = []
    original = tempfile.SpooledTemporaryFile

    def track(**kwargs):
        spool = original(**kwargs)
        spools.append(spool)
        return spool

    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", track)
    source = _TrackingIterator([_BODY])
    budget = _budget(max_concurrent=1)

    async def scenario():
        sending = asyncio.Event()
        disconnect = asyncio.Event()

        async def send_hook(message):
            if message["type"] == "http.response.start":
                sending.set()
                await asyncio.Future()

        messages = []
        task = asyncio.create_task(
            _capture(
                _client(_tracking_store(source), budget=budget).app,
                messages,
                send_hook=send_hook,
                disconnect=disconnect,
            )
        )
        await asyncio.wait_for(sending.wait(), 2)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            disconnect.set()
            await asyncio.wait_for(task, 2)
        deadline = monotonic() + 2
        while not spools[0].closed:
            assert monotonic() < deadline
            await asyncio.sleep(0.005)
        assert source.close_calls == 1
        assert [m["status"] for m in messages] == [200]

    asyncio.run(scenario())


def test_canonical_b_store_iterator_cleanup_on_oversize():
    closed = Event()
    calls = []

    class Repository:
        def get_manifest(self, owner, object_id):
            assert owner == _OWNER
            assert object_id == _OBJECT
            return _manifest()

    class Objects:
        def read(self, key, version):
            calls.append((key, version))
            try:
                yield _BODY
                yield b"x"
            finally:
                closed.set()

    store = S3ArtifactStore(Repository(), Objects())
    messages = []
    asyncio.run(_capture(_client(store).app, messages))
    _assert_503(messages)
    assert closed.is_set()
    assert len(calls) == 1


def test_real_s3_body_stays_charged_until_disconnect_cleanup_finishes():
    body_bytes = b"x" * (3 * DOWNLOAD_CHUNK_BYTES)
    manifest = _manifest(body=body_bytes)
    second_read = Event()
    release_read = Event()
    body_closed = Event()

    class Body:
        def __init__(self):
            self.offset = 0
            self.read_calls = 0
            self.close_calls = 0

        def read(self, amount):
            self.read_calls += 1
            if self.read_calls == 2:
                second_read.set()
                assert release_read.wait(5)
            chunk = body_bytes[self.offset : self.offset + amount]
            self.offset += len(chunk)
            return chunk

        def close(self):
            self.close_calls += 1
            body_closed.set()

    response_body = Body()

    class S3Client:
        def get_object(self, **kwargs):
            assert kwargs["Bucket"] == "attachments"
            return {"Body": response_body}

    class Repository:
        def get_manifest(self, owner_id, object_id):
            assert owner_id == _OWNER
            assert object_id == _OBJECT
            return manifest

    store = S3ArtifactStore(Repository(), S3ObjectStore(S3Client(), "attachments"))
    budget = _budget(
        max_file_bytes=len(body_bytes) + 1,
        total_disk_bytes=len(body_bytes) + 1,
        total_memory_bytes=256 * 1024,
        max_concurrent=1,
    )

    async def scenario():
        disconnect = asyncio.Event()
        messages = []
        task = asyncio.create_task(
            _capture(
                _client(store, budget=budget).app,
                messages,
                disconnect=disconnect,
            )
        )
        await _wait_for_event(second_read)
        disconnect.set()
        await asyncio.wait_for(task, 1)

        assert messages == []
        assert not body_closed.is_set()
        assert budget._active == 1
        assert budget._memory == (
            DOWNLOAD_PROVIDER_PEAK_BYTES
            + DOWNLOAD_CHUNK_BYTES
            + budget.policy.chunk_bytes
            + budget.policy.chunk_bytes
        )

        release_read.set()
        await _wait_for_event(body_closed)
        assert response_body.close_calls == 1
        deadline = monotonic() + 2
        while budget._active:
            assert monotonic() < deadline
            await asyncio.sleep(0.005)
        assert budget._active == budget._memory == budget._disk == 0

    asyncio.run(scenario())
