"""Mounted E-ATTACH HTTP route against disposable PostgreSQL and real SeaweedFS.

These tests are opt-in through the same environment as the B-STORE SeaweedFS
gate. The API profile uses explicit test-only limits; it is never production
composition. A passing result proves this mounted route and these disposable
providers only, not production rollout or cross-process deployment budgets.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.attachments import DownloadSpoolPolicy
from gpu_marketplace.api.disposable_attachment_profile import DisposableAttachmentProfile
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    DOWNLOAD_CHUNK_BYTES,
    DOWNLOAD_PROVIDER_PEAK_BYTES,
    ArtifactPurpose,
)
from gpu_marketplace.storage.s3_store import S3ObjectStore, s3_client
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_attachment_upload_route_postgres import _settings
from test_storage_repository_postgres import LIMITS, database, ledger, new_client
from test_rollout_readiness_postgres import Logins, logins, owner  # noqa: F401 - shared disposable fixtures

_S3_ENV = ("ENDPOINT", "ACCESS_KEY", "SECRET_KEY", "BUCKET")
_TEST_CAP = 64
_ACCEPTED_CEILING = 52_428_800  # explicit 50 MiB test profile; not a production default
pytestmark = pytest.mark.skipif(
    any(f"GPM_STORAGE_TEST_S3_{name}" not in os.environ for name in _S3_ENV),
    reason="NOT_RUN: mounted route requires the pinned disposable SeaweedFS backend",
)


class _StartRecorder:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.statuses: list[int] = []

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        async def record(message) -> None:  # noqa: ANN001
            if message["type"] == "http.response.start":
                self.statuses.append(message["status"])
            await send(message)

        await self.app(scope, receive, record)


class _GeneratedBody:
    """A repeatable request stream that never stores the complete payload."""

    def __init__(self, size: int, chunk_bytes: int = DOWNLOAD_CHUNK_BYTES) -> None:
        self.size = size
        self.chunk_bytes = chunk_bytes
        self.pattern = bytes(range(256)) * 256

    def __iter__(self) -> Iterator[bytes]:
        remaining = self.size
        while remaining:
            amount = min(remaining, self.chunk_bytes)
            yield self.pattern[:amount]
            remaining -= amount


def _digest_repeated_pattern(size: int, chunk_bytes: int = DOWNLOAD_CHUNK_BYTES) -> str:
    pattern = bytes(range(256)) * 256
    digest = hashlib.sha256()
    remaining = size
    while remaining:
        amount = min(remaining, chunk_bytes)
        digest.update(pattern[:amount])
        remaining -= amount
    return digest.hexdigest()


class _FailPutClient:
    """Synthetic transport fault at the S3 client boundary; all other calls use live SeaweedFS."""

    def __init__(self, delegate: Any) -> None:
        self._delegate = delegate

    def put_object(self, **_: Any) -> None:
        raise EndpointConnectionError(endpoint_url="http://127.0.0.1:1/disposable-fault")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


def _real_s3(*, read_timeout: float = 30.0) -> tuple[Any, str]:
    values = {name: os.environ[f"GPM_STORAGE_TEST_S3_{name}"] for name in _S3_ENV}
    return (
        s3_client(
            endpoint_url=values["ENDPOINT"],
            access_key=values["ACCESS_KEY"],
            secret_key=values["SECRET_KEY"],
            connect_timeout=0.5,
            read_timeout=read_timeout,
        ),
        values["BUCKET"],
    )


def _compose(
    logins: Logins,
    client_id,
    objects: Any,
    bucket: str,
    temp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    cap: int = _TEST_CAP,
    timeout_seconds: float = 3.0,
):
    temp_dir.chmod(0o700)
    monkeypatch.setattr("tempfile.tempdir", str(temp_dir))
    api_engine = create_engine(logins.url(API_LOGIN), pool_pre_ping=True)
    sessions = sessionmaker(api_engine)
    limits = replace(
        LIMITS,
        max_file_bytes=cap,
        temp_quota_bytes=max(LIMITS.temp_quota_bytes, 2 * cap),
        durable_quota_bytes=max(LIMITS.durable_quota_bytes, 2 * cap),
        global_physical_bytes=max(LIMITS.global_physical_bytes, 4 * cap),
    )
    memory_spool_bytes = 8 * 1024 * 1024
    policy = DownloadSpoolPolicy(
        max_file_bytes=cap,
        memory_spool_bytes=memory_spool_bytes,
        total_memory_bytes=max(
            3 * cap + 2 * DOWNLOAD_CHUNK_BYTES,
            DOWNLOAD_PROVIDER_PEAK_BYTES
            + DOWNLOAD_CHUNK_BYTES
            + 2 * DOWNLOAD_CHUNK_BYTES
            + 2 * min(cap, memory_spool_bytes),
        ),
        total_disk_bytes=cap,
        max_concurrent=1,
        chunk_bytes=DOWNLOAD_CHUNK_BYTES,
        timeout_seconds=timeout_seconds,
        temp_dir=str(temp_dir),
    )
    closed = threading.Event()

    def close_storage() -> None:
        objects.close()
        closed.set()

    profile = DisposableAttachmentProfile(
        storage_limits=limits,
        object_store=S3ObjectStore(objects, bucket),
        download_policy=policy,
        lock_timeout_ms=5_000,
        statement_timeout_ms=5_000,
        close_storage=close_storage,
    )
    principals = [AuthenticatedPrincipal(client_id, "CLIENT")]
    app = create_app(
        _settings(),
        database_probe=lambda: True,
        auth_schema_probe=lambda: True,
        account_sessions=sessions,
        disposable_attachment_profile=profile,
    )
    app.dependency_overrides[app.state.require_authenticated_principal] = lambda: principals[0]
    return api_engine, app, principals, closed


def _headers(body: bytes, *, key: str | None = None, digest: str | None = None) -> dict[str, str]:
    return {
        "Idempotency-Key": key or f"seaweed-http-{uuid4().hex}",
        "X-Artifact-Purpose": ArtifactPurpose.DURABLE_USER.value,
        "X-Artifact-SHA256": digest or hashlib.sha256(body).hexdigest(),
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(body)),
    }


def _scope(headers: dict[str, str]) -> dict[str, Any]:
    path = "/api/v1/artifacts/uploads"
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }


def _storage_versions(objects: Any, bucket: str, object_id: str) -> tuple[list[str], list[str]]:
    store = S3ObjectStore(objects, bucket)
    return store.versions(f"staging/{object_id}"), store.versions(f"final/{object_id}")


def test_mounted_http_created_content_and_owner_isolation(database, logins, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    owner_id, foreign_id = new_client(database), new_client(database)
    body = b"real-seaweedfs-mounted-upload"
    objects, bucket = _real_s3()
    api_engine, app, principals, closed = _compose(
        logins, owner_id, objects, bucket, tmp_path, monkeypatch
    )
    recorder = _StartRecorder(app)
    try:
        with TestClient(recorder) as client:
            created = client.post("/api/v1/artifacts/uploads", content=body, headers=_headers(body, key=f"route-{uuid4().hex}"))
            object_id = created.json()["object_id"]
            owner_manifest = client.get(f"/api/v1/artifacts/{object_id}")
            content = client.get(f"/api/v1/artifacts/{object_id}/content")
            principals[0] = AuthenticatedPrincipal(foreign_id, "CLIENT")
            foreign_manifest = client.get(f"/api/v1/artifacts/{object_id}")
            foreign_content = client.get(f"/api/v1/artifacts/{object_id}/content")

        assert created.status_code == 201
        assert owner_manifest.status_code == 200
        assert owner_manifest.json()["state"] == "AVAILABLE"
        assert owner_manifest.json()["sha256"] == hashlib.sha256(body).hexdigest()
        assert owner_manifest.json()["size_bytes"] == len(body)
        assert content.status_code == 200 and content.content == body
        assert foreign_manifest.status_code == foreign_content.status_code == 404
        assert "owner_id" not in foreign_manifest.text
        assert ledger(database, owner_id) == (len(body), 0, 0)
        assert closed.is_set()
        assert recorder.statuses == [201, 200, 200, 404, 404]
    finally:
        api_engine.dispose()


def test_mounted_http_reports_authoritative_replay_for_exact_key(database, logins, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    owner_id = new_client(database)
    body = b"same-key replay over real providers"
    key = f"route-replay-{uuid4().hex}"
    objects, bucket = _real_s3()
    api_engine, app, _, closed = _compose(
        logins, owner_id, objects, bucket, tmp_path, monkeypatch
    )
    recorder = _StartRecorder(app)
    try:
        with TestClient(recorder) as client:
            first = client.post("/api/v1/artifacts/uploads", content=body, headers=_headers(body, key=key))
            replay = client.post("/api/v1/artifacts/uploads", content=body, headers=_headers(body, key=key))
            object_id = first.json()["object_id"]
            deleted = client.delete(f"/api/v1/artifacts/{object_id}")
            versions_after_delete = _storage_versions(objects, bucket, object_id)

        assert first.status_code == 201
        assert replay.status_code == 200
        assert replay.json() == first.json()
        assert deleted.status_code == 204
        assert versions_after_delete == ([], [])
        assert ledger(database, owner_id) == (0, 0, 0)
        assert closed.is_set()
        assert recorder.statuses == [201, 200, 204]
    finally:
        api_engine.dispose()


def test_mounted_http_digest_mismatch_has_one_422_start_and_no_s3_version(database, logins, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    owner_id = new_client(database)
    expected = b"the expected bytes"
    actual = b"the corrupted byte"
    assert len(expected) == len(actual)
    key = f"route-mismatch-{uuid4().hex}"
    objects, bucket = _real_s3()
    api_engine, app, _, closed = _compose(
        logins, owner_id, objects, bucket, tmp_path, monkeypatch
    )
    recorder = _StartRecorder(app)
    try:
        with TestClient(recorder) as client:
            response = client.post(
                "/api/v1/artifacts/uploads",
                content=actual,
                headers=_headers(actual, key=key, digest=hashlib.sha256(expected).hexdigest()),
            )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "DIGEST_MISMATCH"
        assert recorder.statuses == [422]
        with database.connect() as connection:
            object_id = connection.execute(
                text("SELECT id FROM storage_objects WHERE owner_id=:owner AND request_key=:key"),
                {"owner": owner_id, "key": key},
            ).scalar_one()
        versions = _storage_versions(objects, bucket, str(object_id))
        assert versions == ([], [])
        assert "private" not in response.text.lower()
        assert closed.is_set()
    finally:
        api_engine.dispose()


@pytest.mark.parametrize("mode", ["timeout", "disconnect"])
def test_mounted_http_incomplete_body_fails_closed_and_cleans_up(
    database, logins, tmp_path, monkeypatch, mode: str
) -> None:  # noqa: ANN001
    owner_id = new_client(database)
    body = b"incomplete-upload-body"
    key = f"route-{mode}-{uuid4().hex}"
    objects, bucket = _real_s3()
    api_engine, app, _, closed = _compose(
        logins, owner_id, objects, bucket, tmp_path, monkeypatch, timeout_seconds=0.15
    )
    messages: list[dict[str, Any]] = []
    calls = 0
    stalled = asyncio.Event()

    async def receive() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": body[:5], "more_body": True}
        if mode == "disconnect":
            return {"type": "http.disconnect"}
        stalled.set()
        await asyncio.Future()

    async def send(message: dict[str, Any]) -> None:
        messages.append(message)

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            await app(_scope(_headers(body, key=key)), receive, send)
            with database.connect() as connection:
                object_id = connection.execute(
                    text("SELECT id FROM storage_objects WHERE owner_id=:owner AND request_key=:key"),
                    {"owner": owner_id, "key": key},
                ).scalar_one()
            assert _storage_versions(objects, bucket, str(object_id)) == ([], [])

    try:
        asyncio.run(asyncio.wait_for(scenario(), timeout=5))
        starts = [message["status"] for message in messages if message["type"] == "http.response.start"]
        assert starts == [503]
        payload = b"".join(message.get("body", b"") for message in messages)
        assert json.loads(payload)["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        assert b"private" not in payload.lower()
        if mode == "timeout":
            assert stalled.is_set()
        assert closed.is_set()
    finally:
        api_engine.dispose()


def test_mounted_http_maps_synthetic_s3_transport_failure_to_redacted_503(
    database, logins, tmp_path, monkeypatch
) -> None:  # noqa: ANN001
    owner_id = new_client(database)
    body = b"synthetic transport fault at S3 boundary"
    key = f"route-outage-{uuid4().hex}"
    real_objects, bucket = _real_s3()
    objects = _FailPutClient(real_objects)
    api_engine, app, _, closed = _compose(logins, owner_id, objects, bucket, tmp_path, monkeypatch)
    recorder = _StartRecorder(app)
    try:
        with TestClient(recorder) as client:
            response = client.post("/api/v1/artifacts/uploads", content=body, headers=_headers(body, key=key))
            with database.connect() as connection:
                object_id = connection.execute(
                    text("SELECT id FROM storage_objects WHERE owner_id=:owner AND request_key=:key"),
                    {"owner": owner_id, "key": key},
                ).scalar_one()
            versions = _storage_versions(real_objects, bucket, str(object_id))
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
        assert "private" not in response.text.lower()
        assert os.environ["GPM_STORAGE_TEST_S3_SECRET_KEY"] not in response.text
    finally:
        api_engine.dispose()
        objects.close()
        real_objects.close()
    assert recorder.statuses == [503]
    assert closed.is_set()
    assert versions == ([], [])


def test_mounted_http_streams_explicit_50_mib_test_cap_and_measures_peaks(
    database, logins, tmp_path, monkeypatch
) -> None:  # noqa: ANN001
    owner_id = new_client(database)
    size = _ACCEPTED_CEILING
    digest = _digest_repeated_pattern(size)
    key = f"route-resource-{uuid4().hex}"
    objects, bucket = _real_s3()
    api_engine, app, _, closed = _compose(
        logins,
        owner_id,
        objects,
        bucket,
        tmp_path,
        monkeypatch,
        cap=size,
        timeout_seconds=120,
    )
    recorder = _StartRecorder(app)
    stop = threading.Event()
    baseline_rss = 0
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            baseline_rss = int(line.split()[1]) * 1024
            break
    samples: dict[str, int] = {"rss_bytes": baseline_rss, "spool_bytes": 0}

    def monitor() -> None:
        while not stop.wait(0.005):
            try:
                for line in Path("/proc/self/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        samples["rss_bytes"] = max(samples["rss_bytes"], int(line.split()[1]) * 1024)
                        break
                for entry in Path("/proc/self/fd").iterdir():
                    try:
                        target = os.readlink(entry)
                        if str(tmp_path) in target and "(deleted)" in target:
                            samples["spool_bytes"] = max(samples["spool_bytes"], entry.stat().st_size)
                    except (FileNotFoundError, PermissionError, OSError):
                        continue
            except (FileNotFoundError, PermissionError, OSError):
                continue

    sampler = threading.Thread(target=monitor, name="attachment-resource-sampler", daemon=True)
    sampler.start()
    try:
        with TestClient(recorder) as client:
            response = client.post(
                "/api/v1/artifacts/uploads",
                content=_GeneratedBody(size),
                headers={
                    "Idempotency-Key": key,
                    "X-Artifact-Purpose": ArtifactPurpose.DURABLE_USER.value,
                    "X-Artifact-SHA256": digest,
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                },
            )
            assert response.status_code == 201, response.text
            object_id = response.json()["object_id"]
            assert response.json()["size_bytes"] == size
            assert response.json()["sha256"] == digest
            deleted = client.delete(f"/api/v1/artifacts/{object_id}")
            assert deleted.status_code == 204
            versions_after_delete = _storage_versions(objects, bucket, object_id)
    finally:
        stop.set()
        sampler.join(timeout=2)
        api_engine.dispose()

    reserved_memory = 3 * size + 2 * DOWNLOAD_CHUNK_BYTES
    assert reserved_memory == 157_417_472
    assert samples["rss_bytes"] > 0
    assert samples["spool_bytes"] == size
    assert list(tmp_path.iterdir()) == []
    assert closed.is_set()
    assert versions_after_delete == ([], [])
    assert recorder.statuses == [201, 204]
    print(
        "ATTACHMENT_RESOURCE_EVIDENCE "
        + json.dumps(
            {
                "cap_bytes_test_only": size,
                "budget_reserved_memory_bytes": reserved_memory,
                "budget_reserved_disk_bytes": size,
                "process_rss_before_bytes": baseline_rss,
                "sampled_process_rss_peak_bytes": samples["rss_bytes"],
                "sampled_process_rss_delta_bytes": max(0, samples["rss_bytes"] - baseline_rss),
                "sampled_spool_file_peak_bytes": samples["spool_bytes"],
                "sample_interval_ms": 5,
                "scope": "pytest process hosting ASGI route plus client; not isolated production worker",
                "cleanup": "HTTP DELETE removed staging/final versions; private temp directory empty",
            },
            sort_keys=True,
        )
    )
