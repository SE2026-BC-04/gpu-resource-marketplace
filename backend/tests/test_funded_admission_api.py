"""UNIT/CONTRACT ONLY tests for the approved, production-unmounted admission API."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException

import gpu_marketplace.api.funded_admission as funded_api
from gpu_marketplace.api.funded_admission import create_funded_admission_router
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.escrow_intents.admission import AdmitOutcome, AdmitResult
from gpu_marketplace.escrow_intents.admission_consumer import AdmissionConsumer
from gpu_marketplace.escrow_intents.ports import (
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.jobs.cursor import HmacCursorCodec
from gpu_marketplace.jobs.models import JobStatus
from gpu_marketplace.jobs.ports import JobRecord
from gpu_marketplace.jobs.service import JobsReadService
from gpu_marketplace.repositories.unit_of_work import Committed
from gpu_marketplace.storage.ports import IntentState

CLIENT_ID = UUID("11111111-1111-4111-8111-111111111111")
OTHER_CLIENT_ID = UUID("12121212-1212-4212-8212-121212121212")
INTENT_ID = UUID("22222222-2222-4222-8222-222222222222")
JOB_ID = UUID("33333333-3333-4333-8333-333333333333")
LISTING_ID = UUID("44444444-4444-4444-8444-444444444444")
WORKER_ID = UUID("55555555-5555-4555-8555-555555555555")
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
PATH = f"/api/v1/escrow-intents/{INTENT_ID}/admit"


def _record(
    state: IntentState = IntentState.PENDING,
    *,
    job_id: UUID | None = None,
) -> IntentRecord:
    decided_at = NOW if state is not IntentState.PENDING else None
    return IntentRecord(
        intent=Intent(
            intent_id=INTENT_ID,
            request=NewIntent(
                client_id=CLIENT_ID,
                request_key="request-key-0001",
                listing_id=LISTING_ID,
                requested_gpu_count=2,
                duration_seconds=90,
                attachment_object_id=None,
            ),
            state=state,
            created_at=NOW - timedelta(minutes=2),
            admit_by=NOW + timedelta(minutes=10),
            decided_at=decided_at,
            job_id=job_id if state is IntentState.ADMITTED else None,
        ),
        pinned=None,
        quote=None,
    )


class IntentStoreDouble:
    """Owner-scoped read double; each queued value models one locked readback."""

    def __init__(self, *reads: IntentRecord | None) -> None:
        self.reads = deque(reads)
        self.calls: list[tuple[UUID, UUID]] = []
        self.failure: Exception | None = None

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        self.calls.append((intent_id, client_id))
        if self.failure is not None:
            raise self.failure
        if client_id != CLIENT_ID:
            return None
        if self.reads:
            return self.reads.popleft()
        return None


class AdmissionPortDouble:
    def __init__(self, *outcomes: object) -> None:
        self.outcomes = deque(outcomes)
        self.calls: list[dict[str, object]] = []

    def admit(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        outcome = self.outcomes.popleft()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class JobReaderDouble:
    def __init__(self) -> None:
        self.calls: list[tuple[object, UUID]] = []
        self.return_missing = False
        self.return_wrong_id = False

    def list_visible(self, **_: object) -> object:
        raise AssertionError("list endpoint is not part of the admission request")

    def get_visible(self, *, principal: object, job_id: UUID) -> JobRecord | None:
        self.calls.append((principal, job_id))
        if self.return_missing or getattr(principal, "user_id", None) != CLIENT_ID:
            return None
        return JobRecord(
            id=UUID("66666666-6666-4666-8666-666666666666") if self.return_wrong_id else job_id,
            client_id=CLIENT_ID,
            worker_id=WORKER_ID,
            listing_id=LISTING_ID,
            requested_gpu_count=2,
            duration_seconds=90,
            status=JobStatus.QUEUED,
            failure_reason=None,
            submitted_at=NOW,
            started_at=None,
            terminal_at=None,
        )


def _request(
    consumer: AdmissionConsumer,
    reader: JobReaderDouble,
    principal: AuthenticatedPrincipal | None = AuthenticatedPrincipal(CLIENT_ID, "CLIENT"),
    *,
    content: bytes | None = None,
) -> httpx.Response:
    async def provide_principal() -> AuthenticatedPrincipal:
        if principal is None:
            raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return principal

    app = FastAPI()
    app.include_router(
        create_funded_admission_router(
            consumer=consumer,
            jobs=JobsReadService(
                reader=reader,  # type: ignore[arg-type]
                cursor_codec=HmacCursorCodec(b"funded-admission-test-cursor-key-01"),
            ),
            principal_provider=provide_principal,
        )
    )
    async def send() -> httpx.Response:
        # This sandbox cannot start AnyIO worker threads. The route's synchronous
        # ports are invoked inline for these contract tests; threadpool scheduling
        # remains unverified and is exercised by the real hosted integration job.
        async def inline(func, *args, **kwargs):
            return func(*args, **kwargs)

        with patch.object(funded_api, "run_in_threadpool", inline):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test.invalid",
            ) as client:
                return await client.post(PATH, content=content)

    return asyncio.run(send())


def test_new_committed_admission_returns_201_with_existing_owner_job_dto() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble(AdmitOutcome(AdmitResult.ADMITTED, JOB_ID))
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 201
    assert response.headers["location"] == f"/api/v1/jobs/{JOB_ID}"
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "admission_disposition": "ADMITTED",
        "job": {
            "id": str(JOB_ID),
            "listing_id": str(LISTING_ID),
            "worker_id": str(WORKER_ID),
            "gpu_count": 2,
            "duration_seconds": 90,
            "status": "QUEUED",
            "failure_reason": None,
            "submitted_at": "2026-12-20T09:00:00.000000Z",
            "started_at": None,
            "terminal_at": None,
        },
    }
    assert len(port.calls) == 1
    assert store.calls == [(INTENT_ID, CLIENT_ID)]
    assert reader.calls[0][1] == JOB_ID


def test_durable_already_admitted_replay_returns_200_without_new_admission() -> None:
    store = IntentStoreDouble(_record(IntentState.ADMITTED, job_id=JOB_ID))
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 200
    assert response.json()["admission_disposition"] == "ALREADY_ADMITTED"
    assert response.json()["job"]["id"] == str(JOB_ID)
    assert response.headers["location"] == f"/api/v1/jobs/{JOB_ID}"
    assert port.calls == []
    assert len(reader.calls) == 1


def test_unknown_commit_with_admitted_readback_returns_200() -> None:
    store = IntentStoreDouble(
        _record(),
        _record(IntentState.ADMITTED, job_id=JOB_ID),
    )
    port = AdmissionPortDouble(CommitOutcomeUnknown())
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 200
    assert response.json()["admission_disposition"] == "ALREADY_ADMITTED"
    assert response.json()["job"]["id"] == str(JOB_ID)
    assert len(port.calls) == 1
    assert len(store.calls) == 2
    assert len(reader.calls) == 1


def test_unresolved_commit_returns_503_without_job_read_or_success_body() -> None:
    store = IntentStoreDouble(_record(), _record(), _record())
    port = AdmissionPortDouble(CommitOutcomeUnknown(), CommitOutcomeUnknown())
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert len(port.calls) == 2
    assert len(store.calls) == 3
    assert reader.calls == []


def test_foreign_intent_is_hidden_and_never_admitted() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(
        consumer,
        reader,
        AuthenticatedPrincipal(OTHER_CLIENT_ID, "CLIENT"),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "INTENT_NOT_FOUND"
    assert port.calls == []
    assert reader.calls == []


def test_missing_authentication_is_refused_before_store_access() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader, None)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert store.calls == []
    assert port.calls == []
    assert reader.calls == []


def test_non_client_is_refused_before_store_or_admission() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(
        consumer,
        reader,
        AuthenticatedPrincipal(OTHER_CLIENT_ID, "WORKER"),
        content=b"ignored until authorized",
    )

    assert response.status_code == 403
    assert store.calls == []
    assert port.calls == []
    assert reader.calls == []


def test_request_body_is_rejected_before_admission() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader, content=f'{{"job_id":"{JOB_ID}"}}'.encode())

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST_BODY"
    assert store.calls == []
    assert port.calls == []


@pytest.mark.parametrize(
    "result",
    [
        AdmitResult.ALREADY_ABORTED,
        AdmitResult.DEADLINE_PASSED,
        AdmitResult.PAYER_BINDING_STALE,
        AdmitResult.NOT_COMMITTED,
        AdmitResult.NOT_PUBLISHED,
        AdmitResult.LISTING_UNAVAILABLE,
        AdmitResult.LISTING_CHANGED,
        AdmitResult.PROVIDER_STALE,
        AdmitResult.PIN_MISMATCH,
        AdmitResult.ESCROW_NOT_FINALIZED,
    ],
)
def test_typed_refusal_never_returns_job_or_reads_job_projection(result: AdmitResult) -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble(AdmitOutcome(result, None))
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == result.value
    assert "job" not in response.json()
    assert reader.calls == []


def test_committed_admission_without_visible_job_projection_is_503() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble(AdmitOutcome(AdmitResult.ADMITTED, JOB_ID))
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()
    reader.return_missing = True

    response = _request(consumer, reader)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "QUEUED" not in response.text


def test_committed_admission_with_mismatched_job_projection_is_503() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble(AdmitOutcome(AdmitResult.ADMITTED, JOB_ID))
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()
    reader.return_wrong_id = True

    response = _request(consumer, reader)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert response.headers.get("location") is None


def test_intent_store_failure_is_redacted_and_never_returns_success() -> None:
    store = IntentStoreDouble(_record())
    store.failure = IntentStoreUnavailable("sensitive database detail")
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    assert "sensitive database detail" not in response.text
    assert port.calls == []
    assert reader.calls == []


class _Result:
    def __init__(self, row: object) -> None:
        self.row = row

    def first(self) -> object:
        return self.row

    def one(self) -> object:
        return self.row


class _AdmissionTransactionDouble:
    def __init__(self, result: AdmitResult) -> None:
        self.result = result
        self.calls: list[object] = []

    def execute(self, statement: object, params: object = None) -> _Result:
        self.calls.append((statement, params))
        sql = getattr(statement, "text", "")
        if "JOIN gpu_listings" in sql:
            return _Result(
                SimpleNamespace(
                    listing_id=LISTING_ID,
                    requested_gpu_count=2,
                    duration_seconds=90,
                    worker_id=WORKER_ID,
                )
            )
        if "fn_admit_intent" in sql:
            return _Result(SimpleNamespace(r_result=self.result.value, r_job=JOB_ID))
        raise AssertionError("unexpected SQL for PostgresIntentAdmission contract test")


class _AdmissionUowDouble:
    def __init__(self, result: AdmitResult) -> None:
        self.tx = _AdmissionTransactionDouble(result)

    def write(self, body):
        return Committed(body(self.tx))


@pytest.mark.parametrize(
    ("result", "expected_status"),
    [(AdmitResult.ADMITTED, 201), (AdmitResult.ALREADY_ADMITTED, 200)],
)
def test_postgres_admission_adapter_disposition_controls_http_status(
    result: AdmitResult, expected_status: int
) -> None:
    from gpu_marketplace.repositories.escrow_admission import PostgresIntentAdmission

    store = IntentStoreDouble(_record())
    uow = _AdmissionUowDouble(result)
    consumer = AdmissionConsumer(
        store=store, admission=PostgresIntentAdmission(uow)  # type: ignore[arg-type]
    )
    reader = JobReaderDouble()

    response = _request(consumer, reader)

    assert response.status_code == expected_status
    assert response.json()["admission_disposition"] == result.value
    assert response.json()["job"]["id"] == str(JOB_ID)
    assert len(uow.tx.calls) == 2
    called_sql = [getattr(statement, "text", "") for statement, _ in uow.tx.calls]
    assert "JOIN gpu_listings" in called_sql[0]
    assert "fn_admit_intent" in called_sql[1]


def test_openapi_documents_empty_request_typed_responses_and_job_location() -> None:
    store = IntentStoreDouble(_record())
    port = AdmissionPortDouble()
    consumer = AdmissionConsumer(store=store, admission=port)  # type: ignore[arg-type]
    reader = JobReaderDouble()

    async def provide_principal() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(CLIENT_ID, "CLIENT")

    app = FastAPI()
    app.include_router(
        create_funded_admission_router(
            consumer=consumer,
            jobs=JobsReadService(
                reader=reader,  # type: ignore[arg-type]
                cursor_codec=HmacCursorCodec(b"funded-admission-test-cursor-key-01"),
            ),
            principal_provider=provide_principal,
        )
    )

    operation = app.openapi()["paths"]["/api/v1/escrow-intents/{intent_id}/admit"]["post"]
    responses = operation["responses"]
    schemas = app.openapi()["components"]["schemas"]

    assert "requestBody" not in operation
    assert operation["security"] == [{"BearerAuth": []}]
    assert app.openapi()["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"
    assert {"200", "201", "400", "401", "403", "404", "409", "422", "500", "503"} <= set(responses)
    assert "Location" in responses["200"]["headers"]
    assert "Location" in responses["201"]["headers"]
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/FundedAdmissionResponse"
    )
    assert responses["201"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/FundedAdmissionResponse"
    )
    assert schemas["AdmissionDisposition"]["enum"] == ["ADMITTED", "ALREADY_ADMITTED"]
    assert schemas["FundedAdmissionError"]["properties"]["error"]
