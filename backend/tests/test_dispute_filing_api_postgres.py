"""Native API-to-B-DIS filing integration using the disposable PostgreSQL fixtures."""

from __future__ import annotations

from uuid import UUID

from dispute_pg_support import dispute_count, other_client, seed_job
from fastapi import FastAPI
from fastapi.testclient import TestClient
from gpu_marketplace.api.dispute_filing import create_dispute_filing_router
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.dispute_filing import PostgresDisputeFiling
from gpu_marketplace.repositories.disputes import PostgresDisputeReader
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from test_outbox_delivery_postgres import native  # noqa: F401 - shared native-role fixture

REASON = "The signed result differs from the expected simulation."
API_LOGIN = "gpm_api_app"


def _client(sessions: sessionmaker, principal: AuthenticatedPrincipal) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_dispute_filing_router(
            filer=PostgresDisputeFiling(
                sessions,
                lock_timeout_ms=10_000,
                statement_timeout_ms=15_000,
            ),
            reader=PostgresDisputeReader(
                sessions,
                lock_timeout_ms=10_000,
                statement_timeout_ms=15_000,
            ),
            principal_provider=lambda: principal,
        )
    )
    return TestClient(app)


def test_client_filing_is_committed_read_back_and_duplicate_refused(
    migrated_database_with_teardown: Engine,
    native,  # noqa: F811
) -> None:
    owner = migrated_database_with_teardown
    seeded = seed_job(owner)
    principal = AuthenticatedPrincipal(UUID(seeded.client_id), "CLIENT")

    with _client(native(API_LOGIN), principal) as client:
        created = client.post(
            f"/api/v1/jobs/{seeded.job_id}/dispute", json={"reason": f"  {REASON}  "}
        )
        replay = client.post(
            f"/api/v1/jobs/{seeded.job_id}/dispute", json={"reason": REASON}
        )

    assert created.status_code == 201
    body = created.json()
    assert body["job_id"] == seeded.job_id
    assert body["status"] == "OPEN"
    assert body["reason"] == REASON
    assert body["filed_at"]
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "DISPUTE_ALREADY_EXISTS"
    assert dispute_count(owner, seeded.job_id) == 1


def test_other_authenticated_client_cannot_file_against_foreign_job(
    migrated_database_with_teardown: Engine,
    native,  # noqa: F811
) -> None:
    owner = migrated_database_with_teardown
    seeded = seed_job(owner)
    stranger = UUID(other_client(owner))

    with _client(
        native(API_LOGIN), AuthenticatedPrincipal(stranger, "CLIENT")
    ) as client:
        response = client.post(
            f"/api/v1/jobs/{seeded.job_id}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "JOB_NOT_FOUND"
    assert dispute_count(owner, seeded.job_id) == 0
