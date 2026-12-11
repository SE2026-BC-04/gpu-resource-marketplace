from __future__ import annotations

from datetime import UTC, datetime
import base64
import json
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.jobs.models import JobRole
from gpu_marketplace.results.router import SignedResultDTO, create_signed_result_router
from gpu_marketplace.results.signed_result_read import (
    PostgresSignedResultReader,
    SignedResultRecord,
    SignedResultUnavailable,
    _visibility,
)

JOB_ID = UUID("33333333-3333-4333-8333-333333333333")
CLIENT_ID = UUID("11111111-1111-4111-8111-111111111111")
WORKER_USER_ID = UUID("22222222-2222-4222-8222-222222222222")
ACCEPTED_AT = datetime(2026, 12, 11, 8, 2, 3, 4, tzinfo=UTC)
PAYLOAD = (
    b'{"attempt_id":"44444444-4444-4444-8444-444444444444",'
    b'"failure_reason":null,"finished_at":"2026-10-18T08:00:00.000000Z",'
    b'"job_id":"33333333-3333-4333-8333-333333333333",'
    b'"key_id":"66666666-6666-4666-8666-666666666666",'
    b'"listing_id":"55555555-5555-4555-8555-555555555555",'
    b'"outcome":"SUCCESS",'
    b'"result_digest":"sha256:09f2515ffa28dcb5b292d813bab12b968bcad73292ef2a98d63ca3ed77e2af38",'
    b'"result_id":"11111111-1111-4111-8111-111111111111",'
    b'"schema_version":"1",'
    b'"worker_id":"44444444-4444-4444-8444-444444444444"}'
)
SIGNATURE = bytes(range(64))


def record(**changes: object) -> SignedResultRecord:
    values: dict[str, object] = {
        "job_id": JOB_ID,
        "payload_jcs_raw": PAYLOAD,
        "signature_raw": SIGNATURE,
        "accepted_at": ACCEPTED_AT,
    }
    values.update(changes)
    return SignedResultRecord(**values)  # type: ignore[arg-type]


def test_dto_returns_exact_payload_signature_and_accepted_timestamp() -> None:
    dto = SignedResultDTO.from_record(record())

    assert dto.verified is True
    assert dto.payload == json.loads(PAYLOAD)
    assert len(dto.payload) == 11
    assert not {"original_envelope_raw", "simulation_references", "private_key"} & dto.payload.keys()
    assert dto.signature == base64.urlsafe_b64encode(SIGNATURE).rstrip(b"=").decode("ascii")
    assert dto.signature_encoding == "base64url-no-padding"
    assert dto.model_dump(mode="json")["accepted_at"] == "2026-12-11T08:02:03.000004Z"
    assert set(dto.model_dump()) == {"verified", "accepted_at", "payload", "signature", "signature_encoding"}


@pytest.mark.parametrize(
    "raw",
    [
        b'{"job_id":"33333333-3333-4333-8333-333333333333","job_id":"x"}',
        b'{"job_id":"33333333-3333-4333-8333-333333333333","x":NaN}',
        b"not-json",
    ],
)
def test_dto_fails_closed_for_invalid_stored_payload(raw: bytes) -> None:
    with pytest.raises(SignedResultUnavailable):
        SignedResultDTO.from_record(record(payload_jcs_raw=raw))


def test_dto_fails_closed_if_payload_job_binding_or_signature_is_invalid() -> None:
    with pytest.raises(SignedResultUnavailable):
        SignedResultDTO.from_record(record(payload_jcs_raw=b'{"job_id":"other"}'))
    with pytest.raises(SignedResultUnavailable):
        SignedResultDTO.from_record(record(signature_raw=b"short"))


class RecordingReader:
    def __init__(self, result: SignedResultRecord | None = None) -> None:
        self.result = result
        self.calls: list[tuple[AuthenticatedPrincipal, UUID]] = []

    def get_visible(self, *, principal: AuthenticatedPrincipal, job_id: UUID) -> SignedResultRecord | None:
        self.calls.append((principal, job_id))
        return self.result


def make_client(principal: AuthenticatedPrincipal, reader: RecordingReader) -> TestClient:
    app = FastAPI()

    def current_principal() -> AuthenticatedPrincipal:
        return principal

    app.include_router(create_signed_result_router(reader=reader, principal_dependency=current_principal))
    return TestClient(app)


@pytest.mark.parametrize("role", ["CLIENT", "WORKER", "ADMIN"])
def test_route_forwards_trusted_principal_and_projects_only_approved_dto(role: str) -> None:
    principal = AuthenticatedPrincipal(
        user_id=CLIENT_ID if role == "CLIENT" else WORKER_USER_ID,
        role=role,  # type: ignore[arg-type]
    )
    reader = RecordingReader(record())
    response = make_client(principal, reader).get(f"/api/v1/jobs/{JOB_ID}/signed-result")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    assert set(response.json()) == {"verified", "accepted_at", "payload", "signature", "signature_encoding"}
    assert response.json()["payload"] == json.loads(PAYLOAD)
    assert not {"original_envelope_raw", "simulation_references", "private_key"} & response.json().keys()
    assert response.json()["signature"] == base64.urlsafe_b64encode(SIGNATURE).rstrip(b"=").decode("ascii")
    assert reader.calls == [(principal, JOB_ID)]


def test_route_conceals_missing_or_unowned_receipt_with_same_404() -> None:
    reader = RecordingReader(None)
    client = make_client(AuthenticatedPrincipal(CLIENT_ID, "CLIENT"), reader)

    for job_id in (str(JOB_ID), "44444444-4444-4444-8444-444444444444"):
        response = client.get(f"/api/v1/jobs/{job_id}/signed-result")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "SIGNED_RESULT_NOT_FOUND"
        assert set(response.json()["error"]) == {"code", "message", "request_id"}


def test_route_rejects_invalid_id_auth_and_mutation_without_reading() -> None:
    reader = RecordingReader(record())
    client = make_client(AuthenticatedPrincipal(CLIENT_ID, "CLIENT"), reader)
    invalid = client.get("/api/v1/jobs/not-a-uuid/signed-result")
    mutations = (
        client.post(f"/api/v1/jobs/{JOB_ID}/signed-result"),
        client.patch(f"/api/v1/jobs/{JOB_ID}/signed-result"),
    )

    assert invalid.status_code == 422
    assert all(response.status_code == 405 for response in mutations)
    assert all(response.headers["allow"] == "GET" for response in mutations)
    assert reader.calls == []

    app = FastAPI()

    def no_auth() -> AuthenticatedPrincipal:
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})

    app.include_router(create_signed_result_router(reader=reader, principal_dependency=no_auth))
    unauthenticated = TestClient(app).get(f"/api/v1/jobs/{JOB_ID}/signed-result")
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["www-authenticate"] == "Bearer"
    assert reader.calls == []


def test_visibility_sql_is_role_specific_and_binds_authenticated_owner() -> None:
    client_sql, client_params = _visibility(JobRole.CLIENT, CLIENT_ID)
    worker_sql, worker_params = _visibility(JobRole.WORKER, WORKER_USER_ID)
    admin_sql, admin_params = _visibility(JobRole.ADMIN, CLIENT_ID)

    assert client_sql == "j.client_id = :principal_id"
    assert client_params == {"principal_id": CLIENT_ID}
    assert "EXISTS (SELECT 1 FROM public.workers AS w" in worker_sql
    assert "w.id = j.worker_id AND w.user_id = :principal_id" in worker_sql
    assert worker_params == {"principal_id": WORKER_USER_ID}
    assert admin_sql == "TRUE" and admin_params == {}


class FakeResult:
    def __init__(self, value: object) -> None:
        self.value = value

    def one(self) -> tuple[str, str]:
        return self.value  # type: ignore[return-value]

    def mappings(self) -> FakeResult:
        return self

    def one_or_none(self) -> object:
        return self.value


class FakeSession:
    def __init__(self, *, identity: tuple[str, str], row: object) -> None:
        self.identity = identity
        self.row = row
        self.statements: list[tuple[str, dict[str, object] | None]] = []
        self._identity_read = False

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, statement: object, params: dict[str, object] | None = None) -> FakeResult:
        sql = str(statement)
        self.statements.append((sql, params))
        if "current_user" in sql:
            self._identity_read = True
            return FakeResult(self.identity)
        return FakeResult(self.row)


@pytest.mark.parametrize(
    ("role", "principal_id", "required_predicate"),
    [
        ("CLIENT", CLIENT_ID, "j.client_id = :principal_id"),
        ("WORKER", WORKER_USER_ID, "w.id = j.worker_id AND w.user_id = :principal_id"),
        ("ADMIN", CLIENT_ID, "AND (TRUE)"),
    ],
)
def test_reader_builds_four_column_query_with_server_side_visibility(
    role: str, principal_id: UUID, required_predicate: str
) -> None:
    row = {
        "job_id": JOB_ID,
        "payload_jcs_raw": PAYLOAD,
        "signature_raw": SIGNATURE,
        "accepted_at": ACCEPTED_AT,
    }
    session = FakeSession(identity=("gpm_api_app", "gpm_api_app"), row=row)
    reader = PostgresSignedResultReader(lambda: session)  # type: ignore[arg-type]

    result = reader.get_visible(
        principal=AuthenticatedPrincipal(principal_id, role),  # type: ignore[arg-type]
        job_id=JOB_ID,
    )

    assert result == record()
    assert len(session.statements) == 2
    query, params = session.statements[1]
    assert query.startswith(
        "SELECT sr.job_id, sr.payload_jcs_raw, sr.signature_raw, sr.accepted_at "
        "FROM public.signed_results AS sr"
    )
    assert "JOIN public.jobs AS j ON j.id = sr.job_id" in query
    assert "j.status IN ('COMPLETED', 'FAILED')" in query
    assert required_predicate in query
    assert "original_envelope_raw" not in query
    assert "verified_at" not in query and "key_id" not in query
    assert "result_inbox" not in query and "simulation_references" not in query
    assert params is not None and params["job_id"] == JOB_ID
    if role != "ADMIN":
        assert params["principal_id"] == principal_id


def test_reader_rejects_owner_set_role_spoof_before_any_evidence_query() -> None:
    session = FakeSession(identity=("gpm_api_app", "database_owner"), row=None)
    reader = PostgresSignedResultReader(lambda: session)  # type: ignore[arg-type]

    with pytest.raises(SignedResultUnavailable):
        reader.get_visible(principal=AuthenticatedPrincipal(CLIENT_ID, "CLIENT"), job_id=JOB_ID)

    assert len(session.statements) == 1
