"""Native E-ACC regression for the composed Client Job cancellation route."""

from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.api.app import create_app
from gpu_marketplace.common.config import Settings
from gpu_marketplace.identity.tokens import AccessTokenCodec
from jobs_cancel_pg_support import (
    assert_non_job_side_effects_unchanged,
    read_persisted_snapshot,
    seed_committed_job,
)
from test_outbox_delivery_postgres import native  # noqa: F401 - shared native-role fixture
from test_schema_constraints import add_user

API_LOGIN = "gpm_api_app"


def test_production_app_cancels_only_owner_queued_job_once(
    migrated_database_with_teardown: Engine,
    native,
) -> None:
    owner = migrated_database_with_teardown
    seeded = seed_committed_job(owner)
    with owner.begin() as connection:
        foreign_client_id = UUID(add_user(connection, "CLIENT"))
    api_sessions: sessionmaker = native(API_LOGIN)

    jwt_secret = "native-eacc-cancel-app-jwt-secret-32-bytes"
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret=jwt_secret,
            listing_cursor_secret="native-eacc-cancel-listing-cursor-secret",
            jobs_cursor_secret="native-eacc-cancel-jobs-cursor-secret",
        ),
        database_probe=lambda: True,
        account_sessions=api_sessions,
    )
    codec = AccessTokenCodec(jwt_secret.encode("utf-8"))

    def bearer(user_id: UUID) -> dict[str, str]:
        return {"Authorization": "Bearer " + codec.issue(user_id).token}

    owner_id = UUID(seeded.client_user_id)
    path = f"/api/v1/jobs/{seeded.job_id}/cancel"
    before = read_persisted_snapshot(owner, seeded)
    with TestClient(app) as client:
        unauthenticated = client.post(path)
        foreign = client.post(path, headers=bearer(foreign_client_id))
        cancelled = client.post(path, headers=bearer(owner_id))
        owner_readback = client.get(
            f"/api/v1/jobs/{seeded.job_id}", headers=bearer(owner_id)
        )
        duplicate = client.post(path, headers=bearer(owner_id))
        final_readback = client.get(
            f"/api/v1/jobs/{seeded.job_id}", headers=bearer(owner_id)
        )

    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["error"]["code"] == "UNAUTHENTICATED"
    assert foreign.status_code == 404
    assert foreign.json()["error"]["code"] == "JOB_NOT_FOUND"

    assert cancelled.status_code == 200
    assert cancelled.json()["id"] == seeded.job_id
    assert cancelled.json()["status"] == "CANCELLED"
    assert owner_readback.status_code == 200
    assert owner_readback.json()["status"] == "CANCELLED"
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "JOB_NOT_CANCELLABLE"
    assert final_readback.status_code == 200
    assert final_readback.json()["status"] == "CANCELLED"

    after = read_persisted_snapshot(owner, seeded)
    assert after.job_row[6] == "CANCELLED"
    assert_non_job_side_effects_unchanged(before, after)
    assert api_sessions.kw["bind"].pool.checkedout() == 0
