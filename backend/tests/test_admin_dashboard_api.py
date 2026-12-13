from __future__ import annotations

import json
import logging
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.admin_dashboard import create_admin_dashboard_router
from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.identity.tokens import AccessTokenCodec
from gpu_marketplace.repositories.admin_dashboard import AdminDashboardCounts, AdminDashboardReadUnavailable
from test_schema_constraints import add_user
from test_trusted_verification_read_postgres import native, owner

JWT_SECRET = "admin-dashboard-api-tests-secret-at-least-32-bytes"
LISTING_SECRET = "admin-dashboard-listing-tests-secret-32-bytes"
JOBS_SECRET = "admin-dashboard-jobs-tests-secret-32-bytes"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret=JWT_SECRET,
        listing_cursor_secret=LISTING_SECRET,
        jobs_cursor_secret=JOBS_SECRET,
    )


class _Reader:
    def __init__(self, counts: AdminDashboardCounts | None = None, error: Exception | None = None) -> None:
        self.counts = counts or AdminDashboardCounts(147, 600, 30, 8, 12000, 0, 11900, 2, 1)
        self.error = error
        self.calls = 0

    def read_counts(self, *, report=None) -> AdminDashboardCounts:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.counts


def _client(reader: _Reader, principal: AuthenticatedPrincipal | None) -> TestClient:
    def provide_principal() -> AuthenticatedPrincipal:
        if principal is None:
            raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return principal

    app = FastAPI()
    app.include_router(create_admin_dashboard_router(reader=reader, principal_dependency=provide_principal))
    return TestClient(app)


def test_admin_dashboard_returns_exact_nine_field_snapshot() -> None:
    reader = _Reader()
    principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), "ADMIN")

    with _client(reader, principal) as client:
        response = client.get("/api/v1/dashboard/admin")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {
        "worker_count", "listing_count", "queued_jobs", "running_jobs", "completed_jobs", "failed_jobs",
        "accepted_signed_results", "rejected_inbox_results", "open_disputes",
    }
    assert response.json() == {
        "worker_count": 147,
        "listing_count": 600,
        "queued_jobs": 30,
        "running_jobs": 8,
        "completed_jobs": 12000,
        "failed_jobs": 0,
        "accepted_signed_results": 11900,
        "rejected_inbox_results": 2,
        "open_disputes": 1,
    }
    assert reader.calls == 1


def test_admin_dashboard_emits_only_aggregate_job_state_metrics(caplog) -> None:
    reader = _Reader(AdminDashboardCounts(147, 600, 30, 8, 12000, 2, 11900, 3, 1))
    principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), "ADMIN")

    with caplog.at_level(logging.INFO, logger="gpu_marketplace.api.admin_dashboard"):
        with _client(reader, principal) as client:
            response = client.get("/api/v1/dashboard/admin")

    assert response.status_code == 200
    event = next(record for record in caplog.records if record.getMessage() == "admin_job_state_snapshot")
    assert event.queued_jobs == 30
    assert event.running_jobs == 8
    assert event.completed_jobs == 12000
    assert event.failed_jobs == 2
    assert not hasattr(event, "job_id")
    assert not hasattr(event, "worker_id")
    assert "cancelled_jobs" not in event.__dict__


def test_non_admin_roles_receive_403_without_reading_global_counts() -> None:
    for role in ("CLIENT", "WORKER"):
        reader = _Reader()
        principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), role)
        with _client(reader, principal) as client:
            response = client.get("/api/v1/dashboard/admin")
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"
        assert reader.calls == 0


def test_anonymous_dashboard_request_is_unauthenticated_and_does_not_read() -> None:
    reader = _Reader()
    with _client(reader, None) as client:
        response = client.get("/api/v1/dashboard/admin")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert reader.calls == 0


def test_unavailable_aggregate_is_sanitized_as_dependency_failure() -> None:
    reader = _Reader(error=AdminDashboardReadUnavailable("private database detail"))
    principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), "ADMIN")
    with _client(reader, principal) as client:
        response = client.get("/api/v1/dashboard/admin")

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert "private database detail" not in response.text
    assert "detail" not in response.json()
    assert reader.calls == 1


def test_admin_dashboard_is_read_only() -> None:
    reader = _Reader()
    principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), "ADMIN")
    with _client(reader, principal) as client:
        response = client.post("/api/v1/dashboard/admin")

    assert response.status_code == 405
    assert response.headers["allow"] == "GET"
    assert response.headers["cache-control"] == "no-store"
    assert reader.calls == 0


def test_production_app_mounts_admin_dashboard_without_database_io() -> None:
    app = create_app(
        _settings(),
        database_probe=lambda: True,
        account_sessions=sessionmaker(),
    )

    methods_by_path = {
        (route.path, method)
        for route in app.routes
        for method in getattr(route, "methods", ())
    }
    for included in app.routes:
        effective = getattr(included, "effective_route_contexts", None)
        if effective is None:
            continue
        for context in effective():
            route = getattr(context, "original_route", None)
            path = getattr(context, "path_format", None) or getattr(route, "path", None)
            if route is None or path is None:
                continue
            methods_by_path.update((path, method) for method in getattr(route, "methods", ()))

    assert ("/api/v1/dashboard/admin", "GET") in methods_by_path
    assert ("/api/v1/jobs/{job_id}/dispute", "GET") in methods_by_path
    assert ("/api/v1/workers/{worker_id}/reputation", "GET") in methods_by_path


def test_production_app_mounts_admin_dashboard_with_jwt_role_and_preserves_other_read_routes(native, owner) -> None:
    with owner.begin() as connection:
        admin_id = add_user(connection, "ADMIN")
        client_id = add_user(connection, "CLIENT")

    app = create_app(
        _settings(),
        database_probe=lambda: True,
        account_sessions=native["gpm_api_app"],
    )
    methods_by_path = {
        (route.path, method)
        for route in app.routes
        for method in getattr(route, "methods", ())
    }
    # FastAPI >=0.156 keeps included routers as lazy ``_IncludedRouter``
    # entries; inspect their effective contexts without weakening the route
    # registration assertion used by older versions.
    for included in app.routes:
        effective = getattr(included, "effective_route_contexts", None)
        if effective is None:
            continue
        for context in effective():
            route = getattr(context, "original_route", None)
            path = getattr(context, "path_format", None) or getattr(route, "path", None)
            if route is None or path is None:
                continue
            for method in getattr(route, "methods", ()):
                methods_by_path.add((path, method))
    assert ("/api/v1/dashboard/admin", "GET") in methods_by_path
    assert ("/api/v1/jobs/{job_id}/dispute", "GET") in methods_by_path
    assert ("/api/v1/workers/{worker_id}/reputation", "GET") in methods_by_path

    codec = AccessTokenCodec(JWT_SECRET.encode("utf-8"))
    with TestClient(app) as client:
        anonymous = client.get("/api/v1/dashboard/admin")
        non_admin = client.get(
            "/api/v1/dashboard/admin",
            headers={"Authorization": f"Bearer {codec.issue(UUID(client_id)).token}"},
        )
        admin = client.get(
            "/api/v1/dashboard/admin",
            headers={"Authorization": f"Bearer {codec.issue(UUID(admin_id)).token}"},
        )

    assert anonymous.status_code == 401
    assert anonymous.headers["cache-control"] == "no-store"
    assert non_admin.status_code == 403
    assert non_admin.headers["cache-control"] == "no-store"
    assert admin.status_code == 200
    assert admin.headers["cache-control"] == "no-store"
    assert set(admin.json()) == {
        "worker_count", "listing_count", "queued_jobs", "running_jobs", "completed_jobs", "failed_jobs",
        "accepted_signed_results", "rejected_inbox_results", "open_disputes",
    }
