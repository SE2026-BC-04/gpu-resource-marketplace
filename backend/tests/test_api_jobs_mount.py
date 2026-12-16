from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings

JWT_SECRET = "api-jobs-mount-jwt-secret-at-least-32-bytes"
LISTING_CURSOR_SECRET = "api-jobs-mount-listing-cursor-secret-32-bytes"
JOBS_CURSOR_SECRET = "api-jobs-mount-jobs-cursor-secret-32-bytes"
PREFIX = "/api/v1/jobs"


def _app() -> FastAPI:
    return create_app(
        Settings(
            _env_file=None,
            jwt_secret=JWT_SECRET,
            listing_cursor_secret=LISTING_CURSOR_SECRET,
            jobs_cursor_secret=JOBS_CURSOR_SECRET,
        ),
        database_probe=lambda: True,
        auth_schema_probe=lambda: True,
    )


def _job_routes(app: FastAPI) -> list[APIRoute]:
    jobs_routes = []
    for mounted_route in app.routes:
        if isinstance(mounted_route, APIRoute) and mounted_route.path.startswith(PREFIX):
            jobs_routes.append(mounted_route)
            continue
        included_router = getattr(mounted_route, "original_router", None)
        jobs_routes.extend(
            route
            for route in getattr(included_router, "routes", ())
            if isinstance(route, APIRoute) and route.path.startswith(PREFIX)
        )
    return jobs_routes


def test_create_app_mounts_signed_result_read_with_shared_principal() -> None:
    app = _app()
    jobs_routes = _job_routes(app)

    assert {
        (route.path, method)
        for route in jobs_routes
        for method in route.methods or set()
    } == {
        (PREFIX, "POST"),
        (PREFIX, "GET"),
        (f"{PREFIX}/{{job_id}}", "GET"),
        (f"{PREFIX}/{{job_id}}/cancel", "POST"),
        (f"{PREFIX}/{{job_id}}/dispute", "GET"),
        (f"{PREFIX}/{{job_id}}/dispute", "POST"),
        (f"{PREFIX}/{{job_id}}/signed-result", "GET"),
        (f"{PREFIX}/{{job_id}}/signed-result", "POST"),
        (f"{PREFIX}/{{job_id}}/signed-result", "PUT"),
        (f"{PREFIX}/{{job_id}}/signed-result", "PATCH"),
        (f"{PREFIX}/{{job_id}}/signed-result", "DELETE"),
    }
    assert jobs_routes
    assert all(
        any(
            dependency.call is app.state.require_authenticated_principal
            for dependency in route.dependant.dependencies
        )
        for route in jobs_routes
        if route.path != f"{PREFIX}/{{job_id}}/signed-result"
        or "GET" in (route.methods or set())
    )


def test_create_app_rejects_unauthenticated_job_and_signed_result_requests() -> None:
    app = _app()

    with TestClient(app) as client:
        for method, path in (
            ("GET", PREFIX),
            ("POST", PREFIX),
            ("POST", f"{PREFIX}/33333333-3333-4333-8333-333333333333/cancel"),
            ("GET", f"{PREFIX}/33333333-3333-4333-8333-333333333333/signed-result"),
        ):
            response = client.request(method, path)
            assert response.status_code == 401
            assert response.headers["WWW-Authenticate"] == "Bearer"
            assert response.headers["Cache-Control"] == "no-store"
