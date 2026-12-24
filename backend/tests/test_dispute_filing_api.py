from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from gpu_marketplace.api.app import create_app
from gpu_marketplace.api.dispute_filing import _valid_reason, create_dispute_filing_router
from gpu_marketplace.common.config import Settings
from gpu_marketplace.disputes.filing_ports import Filed, FilingRefused, FilingRequest
from gpu_marketplace.disputes.policy import FilingRefusal
from http_test_support import loopback_http_client
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.repositories.disputes import (
    DisputeReadRecord,
    DisputeReadUnavailable,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from sqlalchemy.orm import sessionmaker

CLIENT_ID = UUID("11111111-1111-4111-8111-111111111111")
JOB_ID = UUID("22222222-2222-4222-8222-222222222222")
DISPUTE_ID = UUID("33333333-3333-4333-8333-333333333333")
REASON = "The signed result differs from the expected simulation."
FILED_AT = datetime(2026, 12, 10, 10, 5, 0, 123456, tzinfo=UTC)
_DEFAULT_RECORD = object()
_DEFAULT_PRINCIPAL = AuthenticatedPrincipal(CLIENT_ID, "CLIENT")


class FakeFiler:
    def __init__(
        self,
        outcome: object = Filed(DISPUTE_ID, JOB_ID),
        error: Exception | None = None,
    ):
        self.outcome = outcome
        self.error = error
        self.calls: list[FilingRequest] = []

    def file(self, request: FilingRequest) -> object:
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.outcome


class FakeReader:
    def __init__(
        self, record: object = _DEFAULT_RECORD, error: Exception | None = None
    ):
        self.record = (
            DisputeReadRecord(
                id=DISPUTE_ID,
                job_id=JOB_ID,
                status="OPEN",
                decision=None,
                reason=REASON,
                filed_at=FILED_AT,
                resolved_at=None,
                decision_reason=None,
            )
            if record is _DEFAULT_RECORD
            else record
        )
        self.error = error
        self.calls: list[tuple[UUID, AuthenticatedPrincipal]] = []

    def read_visible(
        self, *, job_id: UUID, principal: AuthenticatedPrincipal
    ) -> DisputeReadRecord | None:
        self.calls.append((job_id, principal))
        if self.error is not None:
            raise self.error
        return self.record  # type: ignore[return-value]


def app_for(
    filer: FakeFiler,
    reader: FakeReader,
    principal: AuthenticatedPrincipal | None = _DEFAULT_PRINCIPAL,
) -> FastAPI:
    def provide_principal() -> AuthenticatedPrincipal:
        if principal is None:
            raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return principal

    app = FastAPI()
    app.include_router(
        create_dispute_filing_router(
            filer=filer,  # type: ignore[arg-type]
            reader=reader,  # type: ignore[arg-type]
            principal_provider=provide_principal,
        )
    )
    return app


def client_for(
    filer: FakeFiler,
    reader: FakeReader,
    principal: AuthenticatedPrincipal | None = _DEFAULT_PRINCIPAL,
) -> TestClient:
    return TestClient(app_for(filer, reader, principal))


def test_filing_uses_authenticated_owner_and_returns_authoritative_readback() -> None:
    filer = FakeFiler()
    reader = FakeReader()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute",
            json={"reason": f"  {REASON} \n"},
        )

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["location"] == f"/api/v1/jobs/{JOB_ID}/dispute"
    body = response.json()
    assert body == {
        "id": str(DISPUTE_ID),
        "job_id": str(JOB_ID),
        "status": "OPEN",
        "decision": None,
        "reason": REASON,
        "filed_at": FILED_AT.isoformat().replace("+00:00", "Z"),
        "resolved_at": None,
        "decision_reason": None,
    }
    assert len(filer.calls) == 1
    assert filer.calls[0] == FilingRequest(CLIENT_ID, JOB_ID, REASON)
    assert reader.calls == [(JOB_ID, AuthenticatedPrincipal(CLIENT_ID, "CLIENT"))]


@pytest.mark.parametrize(
    ("refusal", "status_code", "error_code"),
    [
        (FilingRefusal.JOB_NOT_FOUND, 404, "JOB_NOT_FOUND"),
        (FilingRefusal.NOT_ELIGIBLE, 409, "DISPUTE_NOT_ELIGIBLE"),
        (FilingRefusal.ALREADY_FILED, 409, "DISPUTE_ALREADY_EXISTS"),
        (FilingRefusal.WINDOW_CLOSED, 409, "DISPUTE_WINDOW_CLOSED"),
    ],
)
def test_typed_refusals_map_to_public_contract_without_readback(
    refusal: FilingRefusal, status_code: int, error_code: str
) -> None:
    filer = FakeFiler(FilingRefused(refusal))
    reader = FakeReader()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == status_code
    assert response.json()["error"]["code"] == error_code
    assert len(filer.calls) == 1
    assert reader.calls == []


def test_nonowner_client_is_hidden_by_the_provider_refusal() -> None:
    other_client = AuthenticatedPrincipal(uuid4(), "CLIENT")
    filer = FakeFiler(FilingRefused(FilingRefusal.JOB_NOT_FOUND))
    reader = FakeReader()

    with client_for(filer, reader, other_client) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "JOB_NOT_FOUND"
    assert filer.calls[0].requester_id == other_client.user_id
    assert reader.calls == []


@pytest.mark.parametrize(
    ("body", "status_code", "error_code"),
    [
        (b"{", 400, "INVALID_JSON"),
        (b"[]", 422, "VALIDATION_ERROR"),
        (b"{}", 422, "VALIDATION_ERROR"),
        (b'{"reason":"ok","filed_at":"2026-12-01T00:00:00Z"}', 400, "UNKNOWN_FIELD"),
        (b'{"reason":"first","reason":"second"}', 400, "INVALID_JSON"),
        (b'{"reason":"   "}', 422, "VALIDATION_ERROR"),
        ((b'{"reason":"' + b"a" * 1001 + b'"}'), 422, "VALIDATION_ERROR"),
        ((b'{"reason":"' + "🙂".encode() * 1_001 + b'"}'), 422, "VALIDATION_ERROR"),
        ((b'{"reason":"' + b"a" * 16_384 + b'"}'), 413, "PAYLOAD_TOO_LARGE"),
        (b'{"reason":"\\ud800"}', 422, "VALIDATION_ERROR"),
    ],
)
def test_invalid_or_untrusted_filing_body_never_reaches_port(
    body: bytes, status_code: int, error_code: str
) -> None:
    filer = FakeFiler()
    reader = FakeReader()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute",
            content=body,
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == status_code
    assert response.json()["error"]["code"] == error_code
    assert filer.calls == []
    assert reader.calls == []


@pytest.mark.parametrize("content_type", [None, "text/plain"])
def test_filing_requires_json_media_type(content_type: str | None) -> None:
    filer = FakeFiler()
    reader = FakeReader()
    headers = {} if content_type is None else {"Content-Type": content_type}

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute",
            content=b'{"reason":"not consumed"}',
            headers=headers,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_JSON"
    assert filer.calls == []
    assert reader.calls == []


def test_unauthenticated_and_wrong_role_requests_do_not_file() -> None:
    filer = FakeFiler()
    reader = FakeReader()
    worker = AuthenticatedPrincipal(CLIENT_ID, "WORKER")
    admin = AuthenticatedPrincipal(CLIENT_ID, "ADMIN")

    with client_for(filer, reader, None) as client:
        unauthenticated = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )
    with client_for(filer, reader, worker) as client:
        forbidden = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute",
            content=b"not json",
            headers={"Content-Type": "application/json"},
        )
    with client_for(filer, reader, admin) as client:
        admin_forbidden = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["www-authenticate"] == "Bearer"
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "FORBIDDEN"
    assert admin_forbidden.status_code == 403
    assert admin_forbidden.json()["error"]["code"] == "FORBIDDEN"
    assert filer.calls == []
    assert reader.calls == []


def test_noncanonical_job_id_is_rejected_before_filing() -> None:
    filer = FakeFiler()
    reader = FakeReader()

    with client_for(filer, reader) as client:
        response = client.post(
            "/api/v1/jobs/00000000-0000-0000-0000-000000000000/dispute",
            json={"reason": REASON},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert filer.calls == []


def test_production_app_mounts_the_dispute_filing_route() -> None:
    app = create_app(
        Settings(
            _env_file=None,
            jwt_secret="dispute-api-jwt-secret-that-is-long-enough-32-bytes",
            listing_cursor_secret="dispute-api-listing-cursor-secret-32-bytes",
            jobs_cursor_secret="dispute-api-jobs-cursor-secret-32-bytes",
        ),
        account_sessions=sessionmaker(),
        database_probe=lambda: True,
    )

    app.dependency_overrides[app.state.require_authenticated_principal] = lambda: (
        AuthenticatedPrincipal(CLIENT_ID, "WORKER")
    )
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute",
            content=b"not json",
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_reason_limit_accepts_1000_unicode_codepoints() -> None:
    reason = "é" * 1_000
    filer = FakeFiler()
    reader = FakeReader(
        record=DisputeReadRecord(
            id=DISPUTE_ID,
            job_id=JOB_ID,
            status="OPEN",
            decision=None,
            reason=reason,
            filed_at=FILED_AT,
            resolved_at=None,
            decision_reason=None,
        )
    )

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": reason}
        )

    assert response.status_code == 201
    assert response.json()["reason"] == reason
    assert filer.calls[0].reason == reason


def test_reason_limit_counts_astral_emoji_as_unicode_codepoints() -> None:
    assert _valid_reason("🙂" * 600)
    assert not _valid_reason("🙂" * 1_001)


def test_http_route_enforces_1000_unicode_codepoints_for_emoji() -> None:
    reason = "🙂" * 600
    too_long = "🙂" * 1_001
    filer = FakeFiler()
    reader = FakeReader(
        record=DisputeReadRecord(
            id=DISPUTE_ID,
            job_id=JOB_ID,
            status="OPEN",
            decision=None,
            reason=reason,
            filed_at=FILED_AT,
            resolved_at=None,
            decision_reason=None,
        )
    )

    with loopback_http_client(app_for(filer, reader)) as client:
        response = client.post(f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": reason})
        rejected = client.post(f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": too_long})

    assert response.status_code == 201
    assert response.json()["reason"] == reason
    assert filer.calls[0].reason == reason
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "VALIDATION_ERROR"
    assert len(filer.calls) == 1


@pytest.mark.parametrize("error", [CommitOutcomeUnknown(), DependencyUnavailable()])
def test_commit_ambiguity_or_storage_failure_returns_503_without_retry(
    error: Exception,
) -> None:
    filer = FakeFiler(error=error)
    reader = FakeReader()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert len(filer.calls) == 1
    assert reader.calls == []


@pytest.mark.parametrize(
    "reader",
    [
        FakeReader(record=None),
        FakeReader(
            record=DisputeReadRecord(
                id=uuid4(),
                job_id=JOB_ID,
                status="OPEN",
                decision=None,
                reason=REASON,
                filed_at=FILED_AT,
                resolved_at=None,
                decision_reason=None,
            )
        ),
        FakeReader(error=DisputeReadUnavailable()),
        FakeReader(error=DependencyUnavailable()),
    ],
)
def test_missing_or_mismatched_postcommit_readback_never_claims_success(
    reader: FakeReader,
) -> None:
    filer = FakeFiler()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert len(filer.calls) == 1
    assert len(reader.calls) == 1


@pytest.mark.parametrize(
    ("status", "decision", "resolved_at"),
    [
        ("OPEN", "UPHELD", None),
        ("OPEN", None, FILED_AT),
        ("RESOLVED", None, FILED_AT),
        ("RESOLVED", "REJECTED", None),
    ],
)
def test_inconsistent_state_readback_never_claims_success(
    status: str, decision: str | None, resolved_at: datetime | None
) -> None:
    reader = FakeReader(
        record=DisputeReadRecord(
            id=DISPUTE_ID,
            job_id=JOB_ID,
            status=status,  # type: ignore[arg-type]
            decision=decision,  # type: ignore[arg-type]
            reason=REASON,
            filed_at=FILED_AT,
            resolved_at=resolved_at,
            decision_reason=None,
        )
    )
    filer = FakeFiler()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert len(filer.calls) == 1
    assert len(reader.calls) == 1

@pytest.mark.parametrize(
    ("status", "decision", "filed_at", "resolved_at"),
    [
        ("OPEN", None, datetime(2026, 12, 10, 10, 5), None),
        ("RESOLVED", "UPHELD", FILED_AT, datetime(2026, 12, 10, 12, 0)),
    ],
)
def test_naive_authoritative_timestamps_never_claim_success(
    status: str,
    decision: str | None,
    filed_at: datetime,
    resolved_at: datetime | None,
) -> None:
    reader = FakeReader(
        record=DisputeReadRecord(
            id=DISPUTE_ID,
            job_id=JOB_ID,
            status=status,  # type: ignore[arg-type]
            decision=decision,  # type: ignore[arg-type]
            reason=REASON,
            filed_at=filed_at,
            resolved_at=resolved_at,
            decision_reason=None,
        )
    )
    filer = FakeFiler()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert len(filer.calls) == 1
    assert len(reader.calls) == 1


def test_resolved_postcommit_readback_preserves_authoritative_state() -> None:
    resolved_at = datetime(2026, 12, 10, 12, 0, 0, 654321, tzinfo=UTC)
    reader = FakeReader(
        record=DisputeReadRecord(
            id=DISPUTE_ID,
            job_id=JOB_ID,
            status="RESOLVED",
            decision="UPHELD",
            reason=REASON,
            filed_at=FILED_AT,
            resolved_at=resolved_at,
            decision_reason="The signed result was upheld.",
        )
    )
    filer = FakeFiler()

    with client_for(filer, reader) as client:
        response = client.post(
            f"/api/v1/jobs/{JOB_ID}/dispute", json={"reason": REASON}
        )

    assert response.status_code == 201
    assert response.json()["status"] == "RESOLVED"
    assert response.json()["decision"] == "UPHELD"
    assert response.json()["resolved_at"] == resolved_at.isoformat().replace("+00:00", "Z")
    assert len(filer.calls) == 1
    assert len(reader.calls) == 1
