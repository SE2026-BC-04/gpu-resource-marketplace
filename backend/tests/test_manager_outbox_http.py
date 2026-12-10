import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed
from gpu_marketplace.manager.outbox_http import (
    DispatchObservationKind,
    SimulatorDispatchHttpAdapter,
    decide_dispatch_observation,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    Exhausted,
    FencedClaim,
    RetryAfter,
)
from gpu_marketplace.repositories.outbox_repair import (
    RepairClaimed,
    RepairClaimCommitUnknown,
)


TOKEN = "A" * 43
BASE_URL = "http://simulator:8080"


def _config() -> ManagerPhase2Config:
    return ManagerPhase2Config(
        dispatch_token=TOKEN,
        database_url="postgresql+psycopg://gpm_manager_app:test@localhost/marketplace",
    )


def _claim(*, delivery_attempts: int = 1, payload_json: str | None = None) -> FencedClaim:
    now = datetime(2026, 12, 3, tzinfo=timezone.utc)
    attempt_id = uuid4()
    payload = {
        "outbox_event_id": str(uuid4()),
        "job_id": str(uuid4()),
        "attempt_id": str(attempt_id),
        "worker_id": str(uuid4()),
        "listing_id": str(uuid4()),
        "gpu_count": 1,
        "duration_seconds": 5,
        "simulation_input": {"workload_profile": "demo-v1"},
        "finish_due_at": "2026-12-03T00:00:05.000000Z",
        "hard_deadline_at": "2026-12-03T00:02:05.000000Z",
    }
    return FencedClaim(
        event_id=uuid4(),
        attempt_id=attempt_id,
        owner="manager-test-owner",
        lease_version=1,
        delivery_attempts=delivery_attempts,
        lease_until=now + timedelta(seconds=30),
        claimed_at=now,
        hard_deadline_at=now + timedelta(seconds=120),
        payload_json=payload_json or json.dumps(payload),
    )


def _adapter(handler, *, max_request_bytes: int = 4096, max_response_bytes: int = 256):
    return SimulatorDispatchHttpAdapter(
        base_url=BASE_URL,
        config=_config(),
        max_request_bytes=max_request_bytes,
        max_response_bytes=max_response_bytes,
        transport=httpx.MockTransport(handler),
        isolated_test_only=True,
    )


def test_dispatch_http_accepts_only_matching_202_and_sends_immutable_payload() -> None:
    claim = _claim()
    received: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(
            202,
            json={"attempt_id": str(claim.attempt_id), "accepted": True},
        )

    async def scenario() -> None:
        result = await _adapter(handler)(claim)
        assert result.kind is DispatchObservationKind.ACCEPTED
        assert result.status_code == 202

    asyncio.run(scenario())
    request = received[0]
    assert request.method == "POST"
    assert str(request.url) == f"{BASE_URL}/internal/v1/executions"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    payload = json.loads(request.content)
    assert set(payload) == {
        "outbox_event_id",
        "job_id",
        "attempt_id",
        "worker_id",
        "listing_id",
        "gpu_count",
        "duration_seconds",
        "simulation_input",
        "finish_due_at",
        "hard_deadline_at",
    }
    assert payload["simulation_input"] == {"workload_profile": "demo-v1"}


def test_d19_dispatch_uses_committed_repair_payload_and_same_attempt_identity() -> None:
    base_claim = _claim()
    payload = json.loads(base_claim.payload_json)
    payload["outbox_event_id"] = str(base_claim.event_id)
    payload["hard_deadline_at"] = (
        base_claim.hard_deadline_at.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        )
    )
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    claim = RepairClaimed(
        event_id=base_claim.event_id,
        attempt_id=base_claim.attempt_id,
        owner="manager-test-owner",
        repair_version=1,
        repair_count=1,
        lease_until=base_claim.lease_until,
        claimed_at=base_claim.claimed_at,
        hard_deadline_at=base_claim.hard_deadline_at,
        payload_json=payload_json,
    )
    received: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(
            202,
            json={"attempt_id": str(claim.attempt_id), "accepted": True},
        )

    async def scenario() -> None:
        dispatch = _adapter(handler)
        result = await dispatch(claim)
        assert result.kind is DispatchObservationKind.ACCEPTED
        stale_deadline = replace(
            claim,
            hard_deadline_at=claim.hard_deadline_at + timedelta(seconds=1),
        )
        stale_event = replace(claim, event_id=uuid4())
        assert (await dispatch(stale_deadline)).kind is DispatchObservationKind.PERMANENT
        assert (await dispatch(stale_event)).kind is DispatchObservationKind.PERMANENT

    asyncio.run(scenario())
    assert len(received) == 1
    assert received[0].content == payload_json.encode("utf-8")


def test_unknown_d19_claim_is_not_dispatchable() -> None:
    uncertain = RepairClaimCommitUnknown(
        event_id=uuid4(),
        attempt_id=uuid4(),
        owner="manager-test-owner",
        repair_version=1,
        sqlstate="08006",
    )
    received: list[httpx.Request] = []

    async def scenario() -> None:
        with pytest.raises(TypeError, match="committed claim"):
            await _adapter(lambda request: received.append(request) or httpx.Response(202))(uncertain)

    asyncio.run(scenario())
    assert received == []


@pytest.mark.parametrize(
    ("status", "kind", "decision_type", "seconds"),
    [
        (401, DispatchObservationKind.AUTH_RECOVERY, RetryAfter, 30),
        (403, DispatchObservationKind.AUTH_RECOVERY, RetryAfter, 30),
        (408, DispatchObservationKind.RETRYABLE, RetryAfter, 8),
        (429, DispatchObservationKind.RETRYABLE, RetryAfter, 8),
        (503, DispatchObservationKind.RETRYABLE, RetryAfter, 8),
        (409, DispatchObservationKind.PERMANENT, Exhausted, None),
        (422, DispatchObservationKind.PERMANENT, Exhausted, None),
    ],
)
def test_dispatch_http_maps_status_to_approved_retry_or_exhaustion(
    status: int,
    kind: DispatchObservationKind,
    decision_type: type,
    seconds: int | None,
) -> None:
    claim = _claim(delivery_attempts=3)

    async def scenario() -> None:
        result = await _adapter(
            lambda _request: httpx.Response(status, content=b"private response")
        )(claim)
        assert result.kind is kind
        decision = decide_dispatch_observation(claim, result)
        assert isinstance(decision, decision_type)
        if seconds is not None:
            assert isinstance(decision, RetryAfter)
            assert decision.delay == timedelta(seconds=seconds)
        assert "private response" not in repr(result)

    asyncio.run(scenario())


def test_dispatch_http_retries_unknown_202_acceptance_without_exposing_body() -> None:
    claim = _claim()

    async def scenario() -> None:
        result = await _adapter(
            lambda _request: httpx.Response(
                202,
                json={"attempt_id": str(uuid4()), "accepted": True, "secret": "redacted"},
            )
        )(claim)
        assert result.kind is DispatchObservationKind.UNKNOWN_ACCEPTANCE
        assert isinstance(decide_dispatch_observation(claim, result), RetryAfter)
        assert "redacted" not in repr(result)

    asyncio.run(scenario())


def test_dispatch_http_never_sends_oversized_or_invalid_stored_payload() -> None:
    claim = _claim()
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(202, json={"attempt_id": str(claim.attempt_id), "accepted": True})

    async def scenario() -> None:
        oversized = await _adapter(handler, max_request_bytes=8)(claim)
        assert oversized.kind is DispatchObservationKind.PERMANENT
        invalid = await _adapter(
            handler,
            max_request_bytes=4096,
        )(_claim(payload_json='{"attempt_id":"different"}'))
        assert invalid.kind is DispatchObservationKind.PERMANENT

    asyncio.run(scenario())
    assert called is False


def test_dispatch_http_test_transport_is_forbidden_outside_isolated_tests() -> None:
    with pytest.raises(ValueError, match="isolated_test_only"):
        SimulatorDispatchHttpAdapter(
            base_url=BASE_URL,
            config=_config(),
            max_request_bytes=4096,
            max_response_bytes=256,
            transport=httpx.MockTransport(lambda _request: httpx.Response(202)),
        )


def test_dispatch_deadline_is_exhausted_without_http() -> None:
    claim = _claim()
    decision = decide_dispatch_observation(claim, DispatchDeadlineElapsed())
    assert isinstance(decision, Exhausted)


def test_dispatch_does_not_use_ambient_proxy(monkeypatch):
    seen = []
    original = httpx.AsyncClient
    def client(*args, **kwargs):
        seen.append(kwargs.get('trust_env'))
        return original(*args, **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', client)
    asyncio.run(_adapter(lambda _: httpx.Response(503))(_claim()))
    assert seen == [False]
