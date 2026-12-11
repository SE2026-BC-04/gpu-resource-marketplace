from __future__ import annotations

from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.tokens import AccessTokenCodec
from sqlalchemy import text

from gpu_marketplace.api.dispute_read import create_dispute_read_router
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.disputes import PostgresDisputeReader
from phase2_pg_support import Graph, insert_attempt, insert_inbox, insert_signed, new_id, seed_phase1
from test_dispute_schema_postgres import file_dispute
from test_schema_constraints import add_user
from test_trusted_verification_read_postgres import native, owner


def _client(reader: PostgresDisputeReader, principal: AuthenticatedPrincipal | None) -> TestClient:
    def provide_principal() -> AuthenticatedPrincipal:
        if principal is None:
            raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return principal

    app = FastAPI()
    app.include_router(
        create_dispute_read_router(reader=reader, principal_provider=provide_principal)
    )
    return TestClient(app)


def test_dispute_route_returns_role_safe_projection_from_native_api_login(native, owner) -> None:
    reader = PostgresDisputeReader(
        native["gpm_api_app"], lock_timeout_ms=500, statement_timeout_ms=5000
    )
    with owner.begin() as connection:
        seed = seed_phase1(connection, status="COMPLETED")
        attempt_id = insert_attempt(connection, seed.job_id)
        result_id = new_id()
        inbox_id = insert_inbox(connection, seed.job_id, attempt_id, result=result_id)
        insert_signed(connection, seed, attempt_id, result=result_id)
        graph = Graph(seed, attempt_id, "", "", inbox_id, result_id)
        file_dispute(connection, graph)
        connection.execute(
            text(
                "UPDATE disputes SET status = 'RESOLVED', decision = 'REJECTED', "
                "resolved_at = clock_timestamp(), decision_reason = 'safe detail' WHERE job_id = :job"
            ),
            {"job": seed.job_id},
        )
        admin_id = add_user(connection, "ADMIN")
        unrelated_client_id = add_user(connection, "CLIENT")
        unrelated_worker_id = add_user(connection, "WORKER")

    cases = (
        (AuthenticatedPrincipal(UUID(seed.client_id), "CLIENT"), True),
        (AuthenticatedPrincipal(UUID(seed.worker_user_id), "WORKER"), False),
        (AuthenticatedPrincipal(UUID(admin_id), "ADMIN"), True),
    )
    full_fields = {
        "id", "job_id", "status", "decision", "reason", "filed_at", "resolved_at", "decision_reason"
    }
    worker_fields = full_fields - {"reason", "decision_reason"}
    for principal, private_fields_visible in cases:
        with _client(reader, principal) as client:
            response = client.get(f"/api/v1/jobs/{seed.job_id}/dispute")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert set(body) == (full_fields if private_fields_visible else worker_fields)
        assert body["status"] == "RESOLVED"
        assert body["decision"] == "REJECTED"
        assert body["id"] != result_id
        assert body["job_id"] == seed.job_id
        assert "signed_result_id" not in body
        assert "client_id" not in body
        assert "simulation_references" not in body
        if private_fields_visible:
            assert body["reason"] == "the receipt claims success but the output is wrong"
            assert body["decision_reason"] == "safe detail"

    for unrelated in (
        AuthenticatedPrincipal(UUID(unrelated_client_id), "CLIENT"),
        AuthenticatedPrincipal(UUID(unrelated_worker_id), "WORKER"),
    ):
        with _client(reader, unrelated) as client:
            response = client.get(f"/api/v1/jobs/{seed.job_id}/dispute")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "DISPUTE_NOT_FOUND"
        assert response.headers["cache-control"] == "no-store"

    with _client(reader, AuthenticatedPrincipal(UUID(admin_id), "ADMIN")) as client:
        missing = client.get(f"/api/v1/jobs/{new_id()}/dispute")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "DISPUTE_NOT_FOUND"
    assert native["gpm_api_app"].kw["bind"].pool.checkedout() == 0


def test_dispute_route_maps_auth_failure_to_sanitized_no_store_response(native) -> None:
    reader = PostgresDisputeReader(
        native["gpm_api_app"], lock_timeout_ms=500, statement_timeout_ms=5000
    )
    with _client(reader, None) as client:
        response = client.get(f"/api/v1/jobs/{new_id()}/dispute")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"
    assert "detail" not in response.json()
    assert response.headers["cache-control"] == "no-store"
    assert response.headers.get("www-authenticate") == "Bearer"


def test_dispute_route_rejects_noncanonical_or_non_v4_job_id_without_reading() -> None:
    class NoRead:
        def read_visible(self, **_kwargs):
            raise AssertionError("invalid Job identity must not reach the repository")

    principal = AuthenticatedPrincipal(UUID("11111111-1111-4111-8111-111111111111"), "ADMIN")
    with _client(NoRead(), principal) as client:  # type: ignore[arg-type]
        response = client.get("/api/v1/jobs/00000000-0000-0000-0000-000000000000/dispute")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.headers["cache-control"] == "no-store"


def test_production_app_mounts_dispute_route_with_native_jwt_authorization(native, owner) -> None:
    with owner.begin() as connection:
        seed = seed_phase1(connection, status="COMPLETED")
        attempt_id = insert_attempt(connection, seed.job_id)
        result_id = new_id()
        inbox_id = insert_inbox(connection, seed.job_id, attempt_id, result=result_id)
        insert_signed(connection, seed, attempt_id, result=result_id)
        graph = Graph(seed, attempt_id, "", "", inbox_id, result_id)
        file_dispute(connection, graph)
        admin_id = add_user(connection, "ADMIN")
        unrelated_client_id = add_user(connection, "CLIENT")

    jwt_secret = "native-dispute-app-jwt-secret-32-bytes-minimum"
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret=jwt_secret,
            listing_cursor_secret="native-dispute-listing-cursor-secret-32-bytes",
            jobs_cursor_secret="native-dispute-jobs-cursor-secret-32-bytes",
        ),
        database_probe=lambda: True,
        account_sessions=native["gpm_api_app"],
    )
    codec = AccessTokenCodec(jwt_secret.encode("utf-8"))

    def bearer(user_id: str) -> dict[str, str]:
        return {"Authorization": "Bearer " + codec.issue(UUID(user_id)).token}

    path = f"/api/v1/jobs/{seed.job_id}/dispute"
    with TestClient(app) as client:
        unauthenticated = client.get(path)
        client_read = client.get(path, headers=bearer(seed.client_id))
        worker_read = client.get(path, headers=bearer(seed.worker_user_id))
        admin_read = client.get(path, headers=bearer(admin_id))
        unrelated_read = client.get(path, headers=bearer(unrelated_client_id))

    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error"]["code"] == "UNAUTHENTICATED"
    assert client_read.status_code == 200
    assert "reason" in client_read.json()
    assert worker_read.status_code == 200
    assert "reason" not in worker_read.json()
    assert "decision_reason" not in worker_read.json()
    assert admin_read.status_code == 200
    assert "reason" in admin_read.json()
    assert unrelated_read.status_code == 404
    assert unrelated_read.json()["error"]["code"] == "DISPUTE_NOT_FOUND"
