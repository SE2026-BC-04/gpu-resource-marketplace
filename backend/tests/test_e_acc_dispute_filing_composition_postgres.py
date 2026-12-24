"""Native E-DIS regression through the production API composition."""

from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from dispute_pg_support import dispute_count, other_client, seed_job
from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.tokens import AccessTokenCodec
from test_outbox_delivery_postgres import native  # noqa: F401 - shared native-role fixture

API_LOGIN = "gpm_api_app"
REASON = "The signed result differs from the expected simulation."


def test_production_app_files_and_reads_owner_scoped_dispute(
    migrated_database_with_teardown: Engine,
    native,
) -> None:
    owner = migrated_database_with_teardown
    seeded = seed_job(owner)
    stranger_id = UUID(other_client(owner))
    api_sessions: sessionmaker = native(API_LOGIN)

    jwt_secret = "native-eacc-dispute-app-jwt-secret-32-bytes"
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret=jwt_secret,
            listing_cursor_secret="native-eacc-dispute-listing-cursor-secret",
            jobs_cursor_secret="native-eacc-dispute-jobs-cursor-secret",
        ),
        database_probe=lambda: True,
        account_sessions=api_sessions,
    )
    codec = AccessTokenCodec(jwt_secret.encode("utf-8"))

    def bearer(user_id: UUID) -> dict[str, str]:
        return {"Authorization": "Bearer " + codec.issue(user_id).token}

    path = f"/api/v1/jobs/{seeded.job_id}/dispute"
    with TestClient(app) as client:
        unauthenticated = client.post(path, json={"reason": REASON})
        created = client.post(path, headers=bearer(UUID(seeded.client_id)), json={"reason": f"  {REASON}  "})
        duplicate = client.post(path, headers=bearer(UUID(seeded.client_id)), json={"reason": REASON})
        readback = client.get(path, headers=bearer(UUID(seeded.client_id)))
        foreign = client.post(path, headers=bearer(stranger_id), json={"reason": REASON})

    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error"]["code"] == "UNAUTHENTICATED"

    assert created.status_code == 201
    assert created.json()["job_id"] == seeded.job_id
    assert created.json()["status"] == "OPEN"
    assert created.json()["reason"] == REASON
    assert created.json()["filed_at"]

    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "DISPUTE_ALREADY_EXISTS"
    assert readback.status_code == 200
    assert readback.json()["status"] == "OPEN"
    assert readback.json()["reason"] == REASON

    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "JOB_NOT_FOUND"
    assert dispute_count(owner, seeded.job_id) == 1
