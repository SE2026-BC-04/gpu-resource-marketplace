"""TV3-P2C-10: Simulator -> API callback route handler (not mounted).

API-level tests with an in-memory fake of the proposed Inbox port (B-IF-02). They are NOT
PostgreSQL evidence: no database, no Inbox row, no lock, no clock and no signature check
is involved, and the router is never mounted into ``create_app`` (that is TV1's task).
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from gpu_marketplace.result_ingress import callback_router as router_module
from gpu_marketplace.result_ingress.callback_router import (
    CALLBACK_PATH,
    make_callback_router,
)
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    Stored,
    UntrustedContext,
)
from service_token_fixtures import new_service_token

MAX_BYTES = 4096
MAX_DEPTH = 4
RESULT_ID = "77777777-7777-4777-8777-777777777777"
JOB_ID = "33333333-3333-4333-8333-333333333333"
ATTEMPT_ID = "44444444-4444-4444-8444-444444444444"
WORKER_ID = "11111111-1111-4111-8111-111111111111"
LISTING_ID = "22222222-2222-4222-8222-222222222222"
KEY_ID = "66666666-6666-4666-8666-666666666666"
SIGNATURE = "A" * 86
MARKER = "SECRET-MARKER-9f3a"


def payload_dict() -> dict[str, object]:
    return {
        "schema_version": "1",
        "result_id": RESULT_ID,
        "job_id": JOB_ID,
        "attempt_id": ATTEMPT_ID,
        "worker_id": WORKER_ID,
        "listing_id": LISTING_ID,
        "outcome": "SUCCESS",
        "failure_reason": None,
        "result_digest": "sha256:" + "0" * 64,
        "finished_at": "2026-11-29T08:00:59.000000Z",
        "key_id": KEY_ID,
    }


def envelope_dict() -> dict[str, object]:
    return {
        "payload": payload_dict(),
        "signature": SIGNATURE,
        "signature_encoding": "base64url-no-padding",
    }


def envelope_bytes() -> bytes:
    return json.dumps(envelope_dict(), separators=(",", ":")).encode()


def pad_to(raw: bytes, size: int) -> bytes:
    assert len(raw) <= size
    return raw + b" " * (size - len(raw))


class FakePort:
    """In-memory stand-in for the future TV2 Inbox adapter (test only)."""

    def __init__(self, outcome: object = None) -> None:
        self.outcome = outcome if outcome is not None else Stored(uuid4(), datetime.now(timezone.utc))
        self.calls: list[tuple[bytes, UntrustedContext, UUID]] = []
        self.error: BaseException | None = None

    def ingest_signed_result(self, raw: bytes, ctx: UntrustedContext, listing_hint: UUID) -> object:
        self.calls.append((raw, ctx, listing_hint))
        if self.error is not None:
            raise self.error
        return self.outcome


@pytest.fixture
def token() -> str:
    return new_service_token()


def build(port: FakePort, token: str | None, *, max_bytes: int = MAX_BYTES, max_depth: int = MAX_DEPTH):
    app = FastAPI()
    secret = SecretStr(token) if token is not None else None
    app.include_router(make_callback_router(port, callback_token=secret, max_bytes=max_bytes, max_depth=max_depth))
    return TestClient(app)


def post(client: TestClient, token: str, body: bytes | object, **overrides):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    headers.update(overrides.pop("headers", {}))
    return client.post(CALLBACK_PATH, content=body, headers=headers, **overrides)


def error_code(response) -> str:
    return response.json()["error"]["code"]


# ------------------------------------------------------------- port result mapping


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        (ExactDuplicate(), 202, None),
        (Collision(), 409, "RESULT_ID_COLLISION"),
        (Ineligible(IneligibleReason.UNBOUND), 404, "RESULT_CONTEXT_NOT_FOUND"),
        (Ineligible(IneligibleReason.NOT_RUNNING), 409, "RESULT_NOT_ACCEPTABLE"),
        (Ineligible(IneligibleReason.LATE), 409, "RESULT_NOT_ACCEPTABLE"),
        (DependencyUnavailable(), 503, "DEPENDENCY_UNAVAILABLE"),
        (CommitOutcomeUnknown(), 503, "DEPENDENCY_UNAVAILABLE"),
    ],
    ids=["duplicate", "collision", "unbound", "not-running", "late", "dependency", "commit-unknown"],
)
def test_port_result_maps_to_the_contract_status(token, outcome, status, code) -> None:
    port = FakePort(outcome)
    response = post(build(port, token), token, envelope_bytes())
    assert response.status_code == status
    if status == 202:
        assert response.json() == {"receipt_status": "DUPLICATE", "result_id": RESULT_ID}
    else:
        assert error_code(response) == code
        assert set(response.json()["error"]) == {"code", "message", "request_id"}


def test_stored_is_202_stored_with_the_claimed_result_id(token) -> None:
    response = post(build(FakePort(), token), token, envelope_bytes())
    assert response.status_code == 202
    assert response.json() == {"receipt_status": "STORED", "result_id": RESULT_ID}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("outcome", [DependencyUnavailable(), CommitOutcomeUnknown()])
def test_uncertain_outcomes_are_never_202(token, outcome) -> None:
    response = post(build(FakePort(outcome), token), token, envelope_bytes())
    assert response.status_code == 503 and "receipt_status" not in response.text


def test_unexpected_port_return_value_fails_closed(token) -> None:
    class Weird:
        pass

    response = post(build(FakePort(Weird()), token), token, envelope_bytes())
    assert response.status_code == 503 and "receipt_status" not in response.text


def test_port_receives_the_original_bytes_and_untrusted_claims(token) -> None:
    # Pretty-printed with a different member order: any re-serialization would change it.
    envelope = envelope_dict()
    reordered = {k: envelope[k] for k in ("signature_encoding", "signature", "payload")}
    raw = json.dumps(reordered, indent=3).encode() + b"\n"
    port = FakePort()
    response = post(build(port, token), token, raw)
    assert response.status_code == 202
    (received, ctx, hint), = port.calls
    assert received == raw
    assert ctx == UntrustedContext(
        result_id=UUID(RESULT_ID), job_id=UUID(JOB_ID), attempt_id=UUID(ATTEMPT_ID), worker_id=UUID(WORKER_ID)
    )
    assert hint == UUID(LISTING_ID)
    assert type(received) is bytes


def test_port_is_called_once_and_signature_is_not_verified(token) -> None:
    # API-INT-11: a schema-valid envelope with a meaningless signature still reaches the port.
    port = FakePort()
    response = post(build(port, token), token, envelope_bytes())
    assert response.status_code == 202 and len(port.calls) == 1


# ------------------------------------------------------------------ authentication


@pytest.mark.parametrize("variant", ["missing", "wrong", "opposite"])
def test_bad_credentials_are_401_and_never_reach_the_port(token, variant) -> None:
    port = FakePort()
    client = build(port, token)
    headers = {"Content-Type": "application/json"}
    if variant == "wrong":
        headers["Authorization"] = f"Bearer {new_service_token()}"
    if variant == "opposite":
        headers["Authorization"] = f"Bearer {new_service_token()}"
    response = client.post(CALLBACK_PATH, content=envelope_bytes(), headers=headers)
    assert response.status_code == 401 and port.calls == []
    assert response.headers["www-authenticate"] == "Bearer"


def test_unset_token_fails_closed(token) -> None:
    port = FakePort()
    response = post(build(port, None), token, envelope_bytes())
    assert response.status_code == 401 and port.calls == []


def test_authentication_precedes_every_body_check(token) -> None:
    port = FakePort()
    client = build(port, token)
    hostile = b"\xff" * (MAX_BYTES * 4)
    response = client.post(
        CALLBACK_PATH,
        content=hostile,
        headers={"Authorization": f"Bearer {new_service_token()}", "Content-Type": "text/plain"},
    )
    assert response.status_code == 401 and port.calls == []


# --------------------------------------------------------------------- body bounds


def test_body_of_exactly_max_bytes_is_accepted_and_one_more_is_not(token) -> None:
    port = FakePort()
    client = build(port, token, max_bytes=MAX_BYTES)
    exact = pad_to(envelope_bytes(), MAX_BYTES)
    assert post(client, token, exact).status_code == 202
    assert port.calls[-1][0] == exact
    port.calls.clear()
    over = pad_to(envelope_bytes(), MAX_BYTES + 1)
    response = post(client, token, over)
    assert response.status_code == 422 and error_code(response) == "INVALID_SIGNED_ENVELOPE"
    assert port.calls == []


def test_depth_at_the_limit_is_accepted_and_one_deeper_is_not(token) -> None:
    port = FakePort()
    assert post(build(port, token, max_depth=2), token, envelope_bytes()).status_code == 202
    port.calls.clear()
    response = post(build(port, token, max_depth=1), token, envelope_bytes())
    assert response.status_code == 422 and error_code(response) == "INVALID_SIGNED_ENVELOPE"
    assert port.calls == []


def test_declared_length_over_the_limit_is_refused_without_reading(token) -> None:
    port = FakePort()
    response = post(build(port, token), token, envelope_bytes(), headers={"Content-Length": str(MAX_BYTES + 1)})
    assert response.status_code == 422 and port.calls == []


def test_misleading_small_content_length_does_not_bypass_the_stream_bound(token) -> None:
    port = FakePort()
    over = pad_to(envelope_bytes(), MAX_BYTES + 1)
    response = post(build(port, token), token, over, headers={"Content-Length": "5"})
    assert response.status_code == 422 and port.calls == []


def test_chunked_body_is_bounded_while_it_is_received(token) -> None:
    port = FakePort()
    client = build(port, token)
    over = pad_to(envelope_bytes(), MAX_BYTES + 1)

    def chunks(data: bytes):
        for index in range(0, len(data), 97):
            yield data[index : index + 97]

    refused = post(client, token, chunks(over))
    assert refused.status_code == 422 and port.calls == []
    accepted = post(client, token, chunks(envelope_bytes()))
    assert accepted.status_code == 202 and port.calls[-1][0] == envelope_bytes()


def test_non_numeric_content_length_is_refused(token) -> None:
    port = FakePort()
    response = post(build(port, token), token, envelope_bytes(), headers={"Content-Length": "12x"})
    assert response.status_code == 422 and port.calls == []


@pytest.mark.parametrize(
    "content_type",
    [None, "text/plain", "application/jsonx", "application/json; charset=latin-1"],
)
def test_content_type_must_be_json_utf8(token, content_type) -> None:
    port = FakePort()
    client = build(port, token)
    headers = {"Authorization": f"Bearer {token}"}
    if content_type is not None:
        headers["Content-Type"] = content_type
    response = client.post(CALLBACK_PATH, content=envelope_bytes(), headers=headers)
    assert response.status_code == 422 and error_code(response) == "INVALID_SIGNED_ENVELOPE"
    assert port.calls == []


def test_json_content_type_with_utf8_charset_is_accepted(token) -> None:
    port = FakePort()
    response = post(
        build(port, token), token, envelope_bytes(), headers={"Content-Type": "application/json; charset=UTF-8"}
    )
    assert response.status_code == 202


# ------------------------------------------------------------------ parse failures


def mutated(change) -> bytes:
    envelope = envelope_dict()
    change(envelope)
    return json.dumps(envelope).encode()


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"\xff\xfe\x00", id="not-utf8"),
        pytest.param(b"not json", id="not-json"),
        pytest.param(b"[]", id="array"),
        pytest.param(
            envelope_bytes().replace(b'"signature":', b'"signature":"x","signature":', 1), id="duplicate-member"
        ),
        pytest.param(mutated(lambda e: e.__setitem__("extra", 1)), id="extra-field"),
        pytest.param(mutated(lambda e: e["payload"].pop("key_id")), id="missing-payload-field"),
        pytest.param(mutated(lambda e: e["payload"].__setitem__("job_id", "not-a-uuid")), id="bad-uuid"),
        pytest.param(mutated(lambda e: e.__setitem__("signature", "short")), id="bad-signature"),
        pytest.param(envelope_bytes().replace(b'"1"', b"NaN", 1), id="nan-constant"),
    ],
)
def test_parse_failures_are_422_before_the_port(token, raw) -> None:
    port = FakePort()
    response = post(build(port, token), token, raw)
    assert response.status_code == 422
    assert error_code(response) == "INVALID_SIGNED_ENVELOPE"
    assert port.calls == []


def test_error_body_and_logs_never_echo_the_input(token, caplog) -> None:
    raw = mutated(lambda e: e["payload"].__setitem__("job_id", MARKER))
    with caplog.at_level(logging.DEBUG):
        response = post(build(FakePort(), token), token, raw)
    assert response.status_code == 422
    assert MARKER not in response.text
    assert MARKER not in caplog.text


# ------------------------------------------------------------- faults and redaction


def test_unexpected_port_exception_is_503_and_only_its_type_is_logged(token, caplog) -> None:
    port = FakePort()
    port.error = RuntimeError(f"driver said {MARKER} postgres://user:pw@host/db")
    with caplog.at_level(logging.DEBUG):
        response = post(build(port, token), token, envelope_bytes())
    assert response.status_code == 503 and error_code(response) == "DEPENDENCY_UNAVAILABLE"
    assert MARKER not in response.text and MARKER not in caplog.text
    assert "postgres://" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_logs_contain_no_token_body_or_signature(token, caplog) -> None:
    raw = envelope_bytes()
    with caplog.at_level(logging.DEBUG):
        post(build(FakePort(), token), token, raw)
        post(build(FakePort(Collision()), token), token, raw)
        post(build(FakePort(), token), token, raw, headers={"Authorization": f"Bearer {new_service_token()}"})
    for secret in (token, raw.decode(), SIGNATURE, f"Bearer {token}"):
        assert secret not in caplog.text
    assert RESULT_ID in caplog.text


def test_every_response_has_a_server_generated_request_id(token) -> None:
    client = build(FakePort(), token)
    forced = "00000000-0000-4000-8000-000000000000"
    ok = post(client, token, envelope_bytes(), headers={"X-Request-ID": forced})
    bad = post(client, token, b"nope", headers={"X-Request-ID": forced})
    denied = client.post(CALLBACK_PATH, content=b"", headers={"X-Request-ID": forced})
    for response in (ok, bad):
        value = response.headers["x-request-id"]
        assert value != forced and UUID(value).version == 4
    assert bad.json()["error"]["request_id"] == bad.headers["x-request-id"]
    assert denied.status_code == 401


# ----------------------------------------------------------------- shape and scope


def test_only_one_post_route_and_it_is_not_in_the_public_schema(token) -> None:
    router = make_callback_router(FakePort(), callback_token=SecretStr(token), max_bytes=MAX_BYTES, max_depth=MAX_DEPTH)
    routes = [route for route in router.routes]
    assert len(routes) == 1
    route = routes[0]
    assert route.path == "/internal/v1/results/callback" == CALLBACK_PATH
    assert route.methods == {"POST"}
    assert route.include_in_schema is False
    assert post(build(FakePort(), token), token, b"").status_code == 422
    assert build(FakePort(), token).get(CALLBACK_PATH).status_code == 405


def test_limits_are_required_and_validated(token) -> None:
    secret = SecretStr(token)
    with pytest.raises(TypeError):
        make_callback_router(FakePort(), callback_token=secret)  # type: ignore[call-arg]
    for bad in (0, -1, True, 1.5, None):
        with pytest.raises(ValueError):
            make_callback_router(FakePort(), callback_token=secret, max_bytes=bad, max_depth=MAX_DEPTH)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            make_callback_router(FakePort(), callback_token=secret, max_bytes=MAX_BYTES, max_depth=bad)  # type: ignore[arg-type]


def test_result_types_are_frozen_dataclasses() -> None:
    for value in (
        Stored(uuid4(), datetime.now(timezone.utc)),
        ExactDuplicate(),
        Collision(),
        Ineligible(IneligibleReason.LATE),
        DependencyUnavailable(),
        CommitOutcomeUnknown(),
        UntrustedContext(uuid4(), uuid4(), uuid4(), uuid4()),
    ):
        assert dataclasses.is_dataclass(value)
        assert type(value).__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert {reason.value for reason in IneligibleReason} == {"unbound", "not_running", "late"}


def test_modules_have_no_database_clock_or_signature_code() -> None:
    package = Path(router_module.__file__).parent
    for name in ("callback_router.py", "ports.py"):
        text = (package / name).read_text(encoding="utf-8")
        for forbidden in (
            "sqlalchemy",
            "psycopg",
            "Session",
            "repositories",
            "datetime.now",
            "time.time",
            "time.monotonic",
            "clock_timestamp",
            "verify_signed_result",
            "Ed25519",
            "cryptography",
            "json.dumps",
            "rfc8785",
        ):
            assert forbidden not in text, (name, forbidden)


def test_app_factory_does_not_mount_the_callback_route() -> None:
    import gpu_marketplace.api.app as app_module

    text = Path(app_module.__file__).read_text(encoding="utf-8")
    for name in ("result_ingress", "callback_router", "make_callback_router", "internal/v1"):
        assert name not in text, name
