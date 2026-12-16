"""Native row-authorization tests for the API Signed Result read adapter.

The positive cases remain NOT_RUN until TV2's scoped ACL-B capability is present.
They use the existing disposable PostgreSQL fixtures and the real gpm_api_app login.
"""

from __future__ import annotations

import base64
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.results.router import create_signed_result_router
from gpu_marketplace.results.signed_result_read import PostgresSignedResultReader
from jobs_cancel_pg_support import seed_committed_job
from test_finalization_repository_support import manager_engine  # noqa: F401
from test_finalization_repository_contract_postgres import finalize, world  # noqa: F401
from test_outbox_delivery_postgres import native  # noqa: F401
from test_schema_constraints import add_user

API_GROUP = "gpm_api_rw"
API_LOGIN = "gpm_api_app"
# ``result_id`` joins them from 0025_dispute_authority (DEC-P3-BDIS-G3-01): filing a Dispute reads the receipt id and nothing more.
RESULT_COLUMNS = frozenset(
    {"result_id", "job_id", "payload_jcs_raw", "signature_raw", "accepted_at"}
)
ACL_B_COLUMNS = frozenset({"payload_jcs_raw", "signature_raw", "accepted_at"})
ALL_RESULT_COLUMNS = frozenset(
    {
        "result_id",
        "job_id",
        "attempt_id",
        "worker_id",
        "listing_id",
        "key_id",
        "schema_version",
        "outcome",
        "failure_reason",
        "result_digest",
        "finished_at_wire",
        "payload_jcs_raw",
        "original_envelope_raw",
        "signature_raw",
        "verified_at",
        "accepted_at",
    }
)


def _has_select(engine: Engine, role: str, table: str, column: str) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.execute(
                text("SELECT has_column_privilege(:role, :table, :column, 'SELECT')"),
                {"role": role, "table": f"public.{table}", "column": column},
            ).scalar_one()
        )


@pytest.fixture
def signed_result_read_capability(migrated_database_with_teardown: Engine) -> None:
    """Skip as NOT_RUN while ACL-B is absent; reject partial or overbroad grants."""
    for table, columns in {
        "jobs": {"id", "client_id", "worker_id", "status"},
        "workers": {"id", "user_id"},
    }.items():
        for column in columns:
            assert _has_select(migrated_database_with_teardown, API_LOGIN, table, column)
            assert _has_select(migrated_database_with_teardown, API_GROUP, table, column)

    evidence_grants = {
        role: {
            column
            for column in ACL_B_COLUMNS
            if _has_select(migrated_database_with_teardown, role, "signed_results", column)
        }
        for role in (API_GROUP, API_LOGIN)
    }
    if not any(evidence_grants.values()):
        pytest.skip("NOT_RUN: TV2 ACL-B signed-result evidence columns have not landed")
    assert all(
        granted == ACL_B_COLUMNS for granted in evidence_grants.values()
    ), "ACL-B must grant all three evidence columns together to the API group and login"

    for role in (API_GROUP, API_LOGIN):
        granted = {
            column
            for column in ALL_RESULT_COLUMNS
            if _has_select(migrated_database_with_teardown, role, "signed_results", column)
        }
        assert granted == RESULT_COLUMNS, f"{role} has an overbroad or incomplete signed_results SELECT grant"


@pytest.fixture
def api_reader(signed_result_read_capability: None, native) -> PostgresSignedResultReader:
    """Use a PostgreSQL session whose native login is gpm_api_app, not SET ROLE."""
    return PostgresSignedResultReader(native(API_LOGIN))


def _client(principal: AuthenticatedPrincipal, reader: PostgresSignedResultReader) -> TestClient:
    app = FastAPI()

    def trusted_principal() -> AuthenticatedPrincipal:
        return principal

    app.include_router(
        create_signed_result_router(reader=reader, principal_dependency=trusted_principal)
    )
    return TestClient(app)


def _identities(world, job_id: UUID) -> tuple[UUID, UUID]:
    with world.owner.connect() as connection:
        row = connection.execute(
            text(
                "SELECT j.client_id, w.user_id "
                "FROM public.jobs AS j JOIN public.workers AS w ON w.id = j.worker_id "
                "WHERE j.id = :job_id"
            ),
            {"job_id": job_id},
        ).one()
    return UUID(str(row[0])), UUID(str(row[1]))


def test_native_api_login_allows_owner_assigned_worker_and_admin(
    api_reader: PostgresSignedResultReader,
    world,
    signed_result_read_capability: None,
) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    assert type(finalize(world, job, receipt)).__name__ == "Finalized"
    client_id, worker_user_id = _identities(world, UUID(job.job_id))
    with world.owner.begin() as connection:
        admin_id = UUID(str(add_user(connection, "ADMIN")))

    for role, principal_id in (
        ("CLIENT", client_id),
        ("WORKER", worker_user_id),
        ("ADMIN", admin_id),
    ):
        response = _client(
            AuthenticatedPrincipal(principal_id, role),  # type: ignore[arg-type]
            api_reader,
        ).get(f"/api/v1/jobs/{job.job_id}/signed-result")

        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"verified", "accepted_at", "payload", "signature", "signature_encoding"}
        assert body["verified"] is True
        assert body["payload"] == candidate.payload
        assert body["payload"]["result_digest"] == candidate.payload["result_digest"]
        assert body["signature"] == base64.urlsafe_b64encode(receipt.signature_raw).rstrip(b"=").decode("ascii")
        assert body["signature_encoding"] == "base64url-no-padding"
        assert body["accepted_at"].endswith("Z")
        assert response.headers["cache-control"] == "no-store"
        assert not {"original_envelope_raw", "simulation_references", "private_key"} & body.keys()


def test_native_api_login_conceals_cross_owner_and_unassigned_worker(
    api_reader: PostgresSignedResultReader,
    world,
    signed_result_read_capability: None,
) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    assert type(finalize(world, job, receipt)).__name__ == "Finalized"
    other_job, _ = world.seed()
    other_client_id, other_worker_user_id = _identities(world, UUID(other_job.job_id))
    accepted_job_id = UUID(job.job_id)

    for role, principal_id in (
        ("CLIENT", other_client_id),
        ("WORKER", other_worker_user_id),
    ):
        response = _client(
            AuthenticatedPrincipal(principal_id, role),  # type: ignore[arg-type]
            api_reader,
        ).get(f"/api/v1/jobs/{job.job_id}/signed-result")
        absent = _client(
            AuthenticatedPrincipal(principal_id, role),  # type: ignore[arg-type]
            api_reader,
        ).get(f"/api/v1/jobs/{uuid4()}/signed-result")

        assert response.status_code == absent.status_code == 404
        assert response.json()["error"]["code"] == absent.json()["error"]["code"] == "SIGNED_RESULT_NOT_FOUND"
        assert set(response.json()["error"]) == {"code", "message", "request_id"}
        assert response.json()["error"]["request_id"] != ""
        assert not {"payload", "signature", "accepted_at"} & response.json().keys()

    with world.owner.connect() as connection:
        stored = connection.execute(
            text(
                "SELECT job_id, payload_jcs_raw, signature_raw "
                "FROM public.signed_results WHERE job_id = :job_id"
            ),
            {"job_id": accepted_job_id},
        ).one()
    assert UUID(str(stored[0])) == accepted_job_id
    assert bytes(stored[1]) == receipt.payload_jcs_raw
    assert bytes(stored[2]) == receipt.signature_raw


def test_native_api_login_returns_not_found_for_job_without_accepted_result(
    api_reader: PostgresSignedResultReader,
    world,
    signed_result_read_capability: None,
) -> None:
    job, _candidate = world.seed()
    client_id, _worker_user_id = _identities(world, UUID(job.job_id))

    response = _client(
        AuthenticatedPrincipal(client_id, "CLIENT"),
        api_reader,
    ).get(f"/api/v1/jobs/{job.job_id}/signed-result")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SIGNED_RESULT_NOT_FOUND"
    assert set(response.json()["error"]) == {"code", "message", "request_id"}


@pytest.mark.parametrize(
    ("status", "failure_reason"),
    [
        pytest.param("FAILED", "SYSTEM_FAULT", id="system-fault"),
        pytest.param("CANCELLED", None, id="cancelled"),
    ],
)
def test_native_api_login_hides_jobs_without_worker_receipt(
    api_reader: PostgresSignedResultReader,
    world,
    native,
    signed_result_read_capability: None,
    status: str,
    failure_reason: str | None,
) -> None:
    if status == "CANCELLED":
        # Cancellation is a QUEUED -> CANCELLED API transition. Seed that
        # legal starting state instead of forcing RUNNING -> CANCELLED.
        job = seed_committed_job(world.owner)
        with world.owner.connect() as connection:
            queued_status = connection.execute(
                text("SELECT status FROM jobs WHERE id = :job_id"), {"job_id": job.job_id}
            ).scalar_one()
        assert queued_status == "QUEUED"
        with world.owner.begin() as connection:
            connection.execute(text('SET LOCAL ROLE "gpm_api_app"'))
            connection.execute(
                text(
                    "UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() "
                    "WHERE id = :job_id"
                ),
                {"job_id": job.job_id},
            )
        job_id = UUID(job.job_id)
        client_id = UUID(job.client_user_id)
        with world.owner.connect() as connection:
            before_get = connection.execute(
                text(
                    "SELECT status, started_at, terminal_at FROM jobs WHERE id = :job_id"
                ),
                {"job_id": job.job_id},
            ).one()
        assert before_get[0] == "CANCELLED"
        assert before_get[1] is None and before_get[2] is not None
    else:
        job, _candidate = world.seed()
        with world.owner.begin() as connection:
            connection.execute(
                text(
                    "UPDATE jobs SET status = :status, failure_reason = :reason, "
                    "terminal_at = clock_timestamp() WHERE id = :job_id"
                ),
                {"status": status, "reason": failure_reason, "job_id": job.job_id},
            )
            connection.execute(
                text(
                    "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() "
                    "WHERE job_id = :job_id"
                ),
                {"job_id": job.job_id},
            )
            connection.execute(
                text("UPDATE gpu_listings SET allocated_gpu_count = 0 WHERE id = :listing_id"),
                {"listing_id": job.listing_id},
            )
        job_id = UUID(job.job_id)
        client_id, _worker_user_id = _identities(world, job_id)
        before = world.state(job)

    response = _client(
        AuthenticatedPrincipal(client_id, "CLIENT"),
        api_reader,
    ).get(f"/api/v1/jobs/{job_id}/signed-result")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SIGNED_RESULT_NOT_FOUND"
    assert set(response.json()["error"]) == {"code", "message", "request_id"}
    assert not {"payload", "signature", "accepted_at"} & response.json().keys()
    if status == "CANCELLED":
        with world.owner.connect() as connection:
            after_get = connection.execute(
                text(
                    "SELECT status, started_at, terminal_at FROM jobs WHERE id = :job_id"
                ),
                {"job_id": job.job_id},
            ).one()
        assert after_get == before_get
    else:
        assert world.state(job) == before
