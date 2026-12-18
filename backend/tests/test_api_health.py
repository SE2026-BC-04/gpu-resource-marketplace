import json
import logging

from fastapi.testclient import TestClient
import pytest

from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings

JWT_SECRET = "api-health-tests-only-secret-32-bytes-minimum"
LISTING_CURSOR_SECRET = "api-health-listing-cursor-key-at-least-32-bytes"
JOBS_CURSOR_SECRET = "api-health-jobs-cursor-key-at-least-32-bytes"


@pytest.fixture(autouse=True)
def restore_root_logging():
    # create_app configures global logging; capsys streams are closed after each test.
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        yield
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=JWT_SECRET,
        listing_cursor_secret=LISTING_CURSOR_SECRET,
        jobs_cursor_secret=JOBS_CURSOR_SECRET,
    )


def test_liveness_does_not_require_database() -> None:
    app = create_app(settings(), database_probe=lambda: False)

    with TestClient(app) as client:
        response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_requires_database() -> None:
    app = create_app(settings(), database_probe=lambda: False)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "components": {"database": "unavailable"},
    }


def test_readiness_reports_database_probe_success() -> None:
    app = create_app(settings(), database_probe=lambda: True, auth_schema_probe=lambda: True)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "components": {"database": "ok"}}


def test_readiness_fails_when_auth_schema_is_missing() -> None:
    app = create_app(settings(), database_probe=lambda: True, auth_schema_probe=lambda: False)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "components": {"database": "ok", "auth_schema": "unavailable"},
    }


def test_unexpected_errors_do_not_expose_exception_details(capsys) -> None:
    app = create_app(settings(), database_probe=lambda: True)

    @app.get("/test-failure")
    def fail():
        raise RuntimeError("do-not-log-sensitive-details")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/test-failure")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "do-not-log-sensitive-details" not in capsys.readouterr().out


def test_request_latency_log_uses_route_template_not_concrete_path(capsys) -> None:
    app = create_app(settings(), database_probe=lambda: True)

    @app.get("/ops/jobs/{job_id}")
    def job(job_id: str):
        return {"ok": bool(job_id)}

    with TestClient(app) as client:
        response = client.get("/ops/jobs/private-job-id")

    assert response.status_code == 200
    lines = capsys.readouterr().out.splitlines()
    events = [json.loads(line) for line in lines if line.startswith("{")]
    observation = next(event for event in events if event["event"] == "api_request_completed")
    assert observation["http_method"] == "GET"
    assert observation["http_route"] == "/ops/jobs/{job_id}"
    assert observation["http_status"] == 200
    assert observation["duration_ms"] >= 0
    assert "private-job-id" not in json.dumps(observation)


def test_readiness_logs_only_real_dependency_states(capsys) -> None:
    app = create_app(settings(), database_probe=lambda: True, auth_schema_probe=lambda: False)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    dependencies = [event for event in events if event["event"] == "api_dependency_health"]
    assert [(event["dependency"], event["dependency_status"]) for event in dependencies] == [
        ("database", "ok"),
        ("auth_schema", "unavailable"),
    ]
