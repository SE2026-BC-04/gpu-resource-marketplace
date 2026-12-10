from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import json
import pytest

from gpu_marketplace.api.__main__ import _application
from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.disposable_callback_profile import DisposableCallbackProfile
from gpu_marketplace.result_ingress.callback_router import CALLBACK_PATH
from gpu_marketplace.common.config import Settings


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=SecretStr("j" * 32),
        listing_cursor_secret=SecretStr("l" * 32),
        jobs_cursor_secret=SecretStr("o" * 32),
        simulator_callback_token=SecretStr("A" * 42 + "Q"),
    )


def _sessions():
    engine = create_engine("sqlite://")
    return engine, sessionmaker(bind=engine)


def test_callback_route_mount_is_explicit_and_authenticated() -> None:
    engine, sessions = _sessions()
    try:
        normal = create_app(
            _settings(),
            database_probe=lambda: True,
            auth_schema_probe=lambda: True,
            account_sessions=sessions,
        )
        assert not any(getattr(route, "path", None) == CALLBACK_PATH for route in normal.routes)

        callback = create_app(
            _settings(),
            database_probe=lambda: True,
            auth_schema_probe=lambda: True,
            account_sessions=sessions,
            disposable_callback_profile=DisposableCallbackProfile(
                max_bytes=16384,
                max_depth=8,
                lock_timeout_ms=1000,
                statement_timeout_ms=5000,
                max_in_flight=2,
                shutdown_timeout_seconds=2.0,
            ),
        )
        with TestClient(callback) as client:
            assert client.get("/health/ready").json() == {
                "status": "ready",
                "components": {"database": "ok", "callback_cleanup": "ok"},
            }
            response = client.post(
                CALLBACK_PATH,
                content=b"",
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    finally:
        engine.dispose()


def test_api_entrypoint_refuses_partial_callback_profile_and_mounts_only_authorized_test(
    tmp_path, monkeypatch
) -> None:
    engine, sessions = _sessions()
    try:
        settings = _settings()
        monkeypatch.delenv("GPU_MARKETPLACE_API_CALLBACK_PROFILE", raising=False)
        monkeypatch.delenv("GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE", raising=False)
        ordinary = _application(settings)
        assert not any(
            getattr(route, "path", None) == CALLBACK_PATH for route in ordinary.routes
        )

        profile_path = tmp_path / "callback.test-profile.json"
        profile_path.write_text(
            json.dumps(
                {
                    "profile": "TEST_PROFILE",
                    "callback": {
                        "max_bytes": 16384,
                        "max_depth": 8,
                        "lock_timeout_ms": 1000,
                        "statement_timeout_ms": 5000,
                        "max_in_flight": 2,
                        "shutdown_timeout_seconds": 2.0,
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("GPU_MARKETPLACE_API_CALLBACK_PROFILE", str(profile_path))
        with pytest.raises(RuntimeError, match="incomplete or unauthorized"):
            _application(settings)
        monkeypatch.setenv("GPU_MARKETPLACE_API_DISPOSABLE_TEST_PROFILE", "1")
        mounted = _application(settings)
        with TestClient(mounted) as client:
            response = client.post(
                CALLBACK_PATH,
                content=b"",
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 401
    finally:
        engine.dispose()
