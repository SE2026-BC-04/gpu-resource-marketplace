from __future__ import annotations

import tempfile
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.attachments import DownloadSpoolPolicy
from gpu_marketplace.api.disposable_attachment_profile import (
    DisposableAttachmentProfile,
    DisposableAttachmentProfileError,
)
from gpu_marketplace.common.config import Settings
from gpu_marketplace.repositories.storage import StorageLimits
from gpu_marketplace.storage.s3_store import S3ObjectStore


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=SecretStr("j" * 32),
        listing_cursor_secret=SecretStr("l" * 32),
        jobs_cursor_secret=SecretStr("o" * 32),
    )


def _profile(
    temp_dir: str, *, storage_cap: int = 128, policy_cap: int = 128
) -> DisposableAttachmentProfile:
    return DisposableAttachmentProfile(
        storage_limits=StorageLimits(
            max_file_bytes=storage_cap,
            temp_quota_bytes=1024,
            durable_quota_bytes=1024,
            global_physical_bytes=4096,
            reservation_ttl=timedelta(minutes=5),
            lease=timedelta(seconds=10),
            max_attempts=2,
        ),
        object_store=S3ObjectStore(object(), "test-only"),
        download_policy=DownloadSpoolPolicy(
            max_file_bytes=policy_cap,
            memory_spool_bytes=16,
            total_memory_bytes=3 * max(storage_cap, policy_cap) + 64,
            total_disk_bytes=max(storage_cap, policy_cap),
            max_concurrent=1,
            chunk_bytes=16,
            timeout_seconds=1,
            temp_dir=temp_dir,
        ),
        lock_timeout_ms=1000,
        statement_timeout_ms=5000,
        close_storage=lambda: None,
    )


def test_attachment_routes_are_not_mounted_without_explicit_disposable_profile() -> None:
    engine = create_engine("sqlite://")
    try:
        app = create_app(
            _settings(),
            database_probe=lambda: True,
            auth_schema_probe=lambda: True,
            account_sessions=sessionmaker(engine),
        )
        with TestClient(app) as client:
            response = client.post("/api/v1/artifacts/uploads")
        assert response.status_code == 404
    finally:
        engine.dispose()


def test_disposable_profile_rejects_mismatched_attachment_caps(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    tmp_path.chmod(0o700)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    with pytest.raises(DisposableAttachmentProfileError) as raised:
        _profile(str(tmp_path), storage_cap=128, policy_cap=127)

    assert str(raised.value) == "Invalid explicit API attachment TEST_PROFILE"
