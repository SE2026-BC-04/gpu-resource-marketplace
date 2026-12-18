"""Native PostgreSQL E-ACC regression for composed Client Job/evidence reads."""

from __future__ import annotations

from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.tokens import AccessTokenCodec
from sqlalchemy import text
from test_finalization_repository_contract_postgres import finalize
from test_schema_constraints import add_user

pytest_plugins = ("test_signed_result_read_postgres",)


@pytest.fixture
def finalized_client_job(world):
    """Finish Manager work before the native API fixture changes login passwords."""
    job, candidate = world.seed()
    receipt = candidate.receipt()
    assert type(finalize(world, job, receipt)).__name__ == "Finalized"
    with world.owner.connect() as connection:
        client_id = UUID(
            str(
                connection.execute(
                    text("SELECT client_id FROM jobs WHERE id = :job_id"),
                    {"job_id": job.job_id},
                ).scalar_one()
            )
        )
    with world.owner.begin() as connection:
        foreign_client_id = UUID(str(add_user(connection, "CLIENT")))
    return world, job, client_id, foreign_client_id


@pytest.fixture
def api_sessions_after_finalization(finalized_client_job, native):
    """Avoid overlapping the Manager and API fixtures' temporary role passwords."""
    return native("gpm_api_app")


def test_production_app_composes_owned_job_and_signed_result_reads(
    finalized_client_job,
    api_sessions_after_finalization,
    signed_result_read_capability: None,
) -> None:
    _world, job, client_id, foreign_client_id = finalized_client_job

    jwt_secret = "native-jobs-result-app-jwt-secret-32-bytes"
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret=jwt_secret,
            listing_cursor_secret="native-jobs-result-listing-cursor-secret-32-bytes",
            jobs_cursor_secret="native-jobs-result-jobs-cursor-secret-32-bytes",
        ),
        database_probe=lambda: True,
        account_sessions=api_sessions_after_finalization,
    )
    codec = AccessTokenCodec(jwt_secret.encode("utf-8"))

    def bearer(user_id: UUID) -> dict[str, str]:
        return {"Authorization": "Bearer " + codec.issue(user_id).token}

    with TestClient(app) as client:
        owner_job = client.get(f"/api/v1/jobs/{job.job_id}", headers=bearer(client_id))
        owner_result = client.get(
            f"/api/v1/jobs/{job.job_id}/signed-result", headers=bearer(client_id)
        )
        foreign_job = client.get(
            f"/api/v1/jobs/{job.job_id}", headers=bearer(foreign_client_id)
        )
        foreign_result = client.get(
            f"/api/v1/jobs/{job.job_id}/signed-result",
            headers=bearer(foreign_client_id),
        )

    assert owner_job.status_code == owner_result.status_code == 200
    assert owner_job.headers["cache-control"] == "no-store"
    assert owner_result.headers["cache-control"] == "no-store"
    assert owner_job.json()["id"] == job.job_id
    assert owner_job.json()["status"] == "COMPLETED"
    assert owner_result.json()["payload"]["job_id"] == job.job_id
    assert owner_result.json()["verified"] is True
    assert owner_result.json()["signature"]
    assert "signature" not in owner_job.json()

    assert foreign_job.status_code == foreign_result.status_code == 404
    assert foreign_job.json()["error"]["code"] == "JOB_NOT_FOUND"
    assert foreign_result.json()["error"]["code"] == "SIGNED_RESULT_NOT_FOUND"
    assert foreign_job.headers["cache-control"] == "no-store"
    assert foreign_result.headers["cache-control"] == "no-store"
    assert set(foreign_job.json()["error"]) == {"code", "message", "request_id"}
    assert set(foreign_result.json()["error"]) == {"code", "message", "request_id"}
    assert not {"payload", "signature", "accepted_at"} & foreign_result.json().keys()
    assert api_sessions_after_finalization.kw["bind"].pool.checkedout() == 0
