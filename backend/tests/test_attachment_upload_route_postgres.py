"""Upload path over native PostgreSQL and a test-only low-level S3 client.

The explicit cap is a test value. Both tests mount the disposable app profile
and exercise the production S3 adapter over an in-memory boto surface, with one
injecting an unknown COMMIT after the real PostgreSQL commit. Neither is
SeaweedFS or production acceptance.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.attachments import DownloadSpoolPolicy
from gpu_marketplace.api import disposable_attachment_profile as disposable_profile_module
from gpu_marketplace.api.disposable_attachment_profile import DisposableAttachmentProfile
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.unit_of_work import (
    CommitUnknown,
    Committed,
    PostgresUnitOfWork,
)
from gpu_marketplace.storage.ports import ArtifactPurpose
from gpu_marketplace.storage.s3_store import S3ObjectStore
from test_storage_repository_postgres import (
    LIMITS,
    database,
    ledger,
    logins,
    new_client,
    owner,
    rolled_out,
    script,
)
from test_admin_aggregate_grants_postgres import API_LOGIN

_BODY = b"native-http-upload"
_SHA256 = hashlib.sha256(_BODY).hexdigest()
_TEST_UPLOAD_CAP_BYTES = 64


class _MemoryBody:
    def __init__(self, body: bytes) -> None:
        self._body = body
        self._offset = 0
        self.close_calls = 0

    def read(self, size: int) -> bytes:
        chunk = self._body[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk

    def close(self) -> None:
        self.close_calls += 1


class _MemoryS3Client:
    """Test-only boto S3 surface; PostgreSQL and the production S3 adapter are real."""

    def __init__(self) -> None:
        self._objects: dict[str, dict[str, bytes]] = {}
        self._version = 0
        self.put_calls = 0
        self.copy_calls = 0
        self.close_calls = 0
        self.before_copy = None

    def _put(self, key: str, body: bytes) -> str:
        self._version += 1
        version = f"test-version-{self._version}"
        self._objects.setdefault(key, {})[version] = body
        return version

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: BinaryIO,
        ContentLength: int,
        ContentType: str,
        ChecksumSHA256: str,
    ) -> dict[str, str]:
        content = Body.read()
        assert len(content) == ContentLength
        assert base64.b64encode(hashlib.sha256(content).digest()).decode("ascii") == ChecksumSHA256
        self.put_calls += 1
        return {"VersionId": self._put(Key, content)}

    def copy_object(
        self,
        *,
        Bucket: str,
        Key: str,
        CopySource: dict[str, str],
        IfNoneMatch: str,
    ) -> dict[str, str]:
        self.copy_calls += 1
        if self.before_copy is not None:
            callback, self.before_copy = self.before_copy, None
            callback()
        source_key = CopySource["Key"]
        source_version = CopySource["VersionId"]
        existing = self.versions(Key)
        if existing:
            return {"VersionId": existing[0]}
        return {"VersionId": self._put(Key, self._objects[source_key][source_version])}

    def versions(self, key: str) -> list[str]:
        return list(self._objects.get(key, {}))

    def get_object(self, *, Bucket: str, Key: str, VersionId: str) -> dict[str, _MemoryBody]:
        return {"Body": _MemoryBody(self._objects[Key][VersionId])}

    def close(self) -> None:
        self.close_calls += 1


class _LoseNextCommit:
    """Run the real UoW and then report one durable COMMIT as unknown."""

    def __init__(self, unit) -> None:  # noqa: ANN001
        self._unit = unit
        self.lose_next = False

    def read(self, work, **kwargs):  # noqa: ANN001, ANN003, ANN201
        return self._unit.read(work, **kwargs)

    def write(self, work, **kwargs):  # noqa: ANN001, ANN003, ANN201
        result = self._unit.write(work, **kwargs)
        if not self.lose_next:
            return result
        self.lose_next = False
        assert isinstance(result, Committed)
        return CommitUnknown(None, result.value)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=SecretStr("j" * 32),
        listing_cursor_secret=SecretStr("l" * 32),
        jobs_cursor_secret=SecretStr("o" * 32),
    )


def _composed_client(
    database,
    logins,
    principal,
    objects,
    temp_dir: Path,
    *,
    monkeypatch=None,
):  # noqa: ANN001
    api_engine = create_engine(logins.url(API_LOGIN))
    sessions = sessionmaker(api_engine)
    limits = replace(LIMITS, max_file_bytes=_TEST_UPLOAD_CAP_BYTES)
    budget = DownloadSpoolPolicy(
        max_file_bytes=limits.max_file_bytes,
        memory_spool_bytes=16,
        total_memory_bytes=256 * 1024,
        total_disk_bytes=4096,
        max_concurrent=2,
        chunk_bytes=64,
        timeout_seconds=2,
        temp_dir=str(temp_dir),
    )

    if monkeypatch is not None:
        wrapped_units = []
        original_unit_type = PostgresUnitOfWork

        def lossy_unit(sessions, **kwargs):  # noqa: ANN001, ANN003
            unit = _LoseNextCommit(original_unit_type(sessions, **kwargs))
            wrapped_units.append(unit)
            return unit

        monkeypatch.setattr(disposable_profile_module, "PostgresUnitOfWork", lossy_unit)
        objects.before_copy = lambda: setattr(wrapped_units[0], "lose_next", True)

    profile = DisposableAttachmentProfile(
        storage_limits=limits,
        object_store=S3ObjectStore(objects, "disposable-test-bucket"),
        download_policy=budget,
        lock_timeout_ms=5000,
        statement_timeout_ms=5000,
        close_storage=objects.close,
    )
    app = create_app(
        _settings(),
        database_probe=lambda: True,
        auth_schema_probe=lambda: True,
        account_sessions=sessions,
        disposable_attachment_profile=profile,
    )
    app.dependency_overrides[app.state.require_authenticated_principal] = lambda: principal
    return api_engine, app


def _headers() -> dict[str, str]:
    return {
        "Idempotency-Key": "native-http-upload-001",
        "X-Artifact-Purpose": ArtifactPurpose.DURABLE_USER.value,
        "X-Artifact-SHA256": _SHA256,
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(_BODY)),
    }


def test_http_upload_returns_created_then_authoritative_replay(database, logins, tmp_path, monkeypatch) -> None:  # noqa: ANN001
    client_id = new_client(database)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    objects = _MemoryS3Client()
    api_engine, app = _composed_client(
        database,
        logins,
        AuthenticatedPrincipal(client_id, "CLIENT"),
        objects,
        tmp_path,
    )
    try:
        with TestClient(app) as client:
            created = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_headers())
            replayed = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_headers())

        assert created.status_code == 201
        assert replayed.status_code == 200
        assert replayed.json() == created.json()
        assert objects.put_calls == objects.copy_calls == 1
        assert ledger(database, client_id) == (len(_BODY), 0, 0)
        assert objects.close_calls == 1
    finally:
        api_engine.dispose()


def test_http_upload_unknown_finalize_commit_fails_closed_then_replays(
    database, logins, tmp_path, monkeypatch
) -> None:  # noqa: ANN001
    client_id = new_client(database)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    objects = _MemoryS3Client()
    api_engine, app = _composed_client(
        database,
        logins,
        AuthenticatedPrincipal(client_id, "CLIENT"),
        objects,
        tmp_path,
        monkeypatch=monkeypatch,
    )

    try:
        with TestClient(app) as client:
            uncertain = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_headers())
            replayed = client.post("/api/v1/artifacts/uploads", content=_BODY, headers=_headers())
    finally:
        api_engine.dispose()

    assert uncertain.status_code == 503
    assert uncertain.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "test-version" not in uncertain.text
    assert objects.put_calls == objects.copy_calls == 1
    with database.connect() as connection:
        state = connection.execute(
            text(
                "SELECT state, content_version FROM storage_objects "
                "WHERE owner_id = :owner AND request_key = :request_key"
            ),
            {"owner": client_id, "request_key": "native-http-upload-001"},
        ).one()
    assert state.state == "AVAILABLE" and state.content_version
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["sha256"] == _SHA256
    assert objects.put_calls == objects.copy_calls == 1
    assert ledger(database, client_id) == (len(_BODY), 0, 0)
