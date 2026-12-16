"""C-WALLET HTTP layer over the STUB store of ``test_wallet_service``.

``FixtureTransport`` is test data, not a contract: no wallet path, DTO, success status or refusal code is approved, so
its ``/api/v1/test-only/...`` paths, field names and ``FIXTURE_*`` codes exist in this file only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from test_wallet_service import (
    ADDRESS,
    CONFIG,
    OTHER_KEY,
    RECOVERY,
    Clock,
    StubWalletStore,
    _sign,
)

from gpu_marketplace.chain_accounts.ports import Binding, BindResult, IssuedChallenge
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal
from gpu_marketplace.chain_accounts.wallet_router import (
    Refusal,
    WalletOperation,
    WalletProof,
    WalletRequestRefused,
    create_wallet_router,
)
from gpu_marketplace.chain_accounts.wallet_service import ProofOutcome
from gpu_marketplace.identity.principal import AuthenticatedPrincipal

CHALLENGE_PATH = "/api/v1/test-only/challenge"
PROOF_PATH = "/api/v1/test-only/proof"
BODY_LIMIT = 4096
MARKER = "SECRET-MARKER-7f3a"


class FixtureTransport:
    challenge_path = CHALLENGE_PATH
    proof_path = PROOF_PATH
    challenge_status = 201
    bound_status = 200
    unauthenticated_code = "FIXTURE_UNAUTHENTICATED"

    def parse_challenge(self, body: dict[str, Any]) -> bytes:
        if set(body) != {"a"}:
            raise WalletRequestRefused(Refusal(422, "VALIDATION_ERROR", "Invalid."))
        return bytes.fromhex(body["a"])

    def parse_proof(self, body: dict[str, Any]) -> WalletProof:
        return WalletProof(UUID(body["c"]), body["m"], bytes.fromhex(body["s"]))

    def render_challenge(self, issued: IssuedChallenge) -> dict[str, Any]:
        return {"c": str(issued.challenge_id), "m": issued.message}

    def render_bound(self, outcome: ProofOutcome) -> dict[str, Any]:
        return {"v": outcome.version}

    def refuse_outcome(self, status: BindResult | ProofRefusal) -> Refusal:
        return Refusal(409, f"FIXTURE_{status.value}", "Refused.")

    def refuse_rate_limited(self) -> Refusal:
        return Refusal(418, "FIXTURE_LIMITED", "Limited.")


class Limiter:
    def __init__(self) -> None:
        self.answer: object = True
        self.failure: Exception | None = None
        self.calls: list[tuple[UUID, WalletOperation]] = []

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        self.calls.append((user_id, operation))
        if self.failure is not None:
            raise self.failure
        return self.answer  # type: ignore[return-value]


class Harness:
    def __init__(self) -> None:
        self.clock = Clock()
        self.store = StubWalletStore(self.clock)
        self.limiter = Limiter()
        self.principal = AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT")
        self.auth_status: int | None = None
        app = FastAPI()
        app.include_router(create_wallet_router(**self.arguments()))
        self.client = TestClient(app)

    def arguments(self, **changes: Any) -> dict[str, Any]:
        def authenticate(request: Request) -> AuthenticatedPrincipal:
            if self.auth_status is not None:
                headers = {"WWW-Authenticate": "Bearer"} if self.auth_status == 401 else None
                raise HTTPException(status_code=self.auth_status, headers=headers)
            return self.principal

        return {
            "wallets": self.store,
            "config": CONFIG,
            "recovery": RECOVERY,
            "clock": self.clock,
            "principal_dependency": authenticate,
            "rate_limit": self.limiter,
            "transport": FixtureTransport(),
            "max_body_bytes": BODY_LIMIT,
        } | changes

    def challenge(self) -> dict[str, str]:
        response = self.client.post(CHALLENGE_PATH, json={"a": ADDRESS.hex()})
        assert response.status_code == 201, response.text
        return response.json()

    def prove(self, issued: dict[str, str], signature: bytes, message: str | None = None):
        body = {"c": issued["c"], "m": issued["m"] if message is None else message, "s": signature.hex()}
        return self.client.post(PROOF_PATH, json=body)


@pytest.fixture
def harness() -> Iterator[Harness]:
    built = Harness()
    with built.client:
        yield built


def _assert_error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert set(error) == {"code", "message", "request_id"}
    assert error["code"] == code
    assert response.headers["X-Request-ID"] == error["request_id"]
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("role", ["CLIENT", "WORKER"])
def test_challenge_and_proof_bind_the_wallet_of_the_principal(harness: Harness, role: str) -> None:
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role=role)  # type: ignore[arg-type]
    issued = harness.challenge()

    response = harness.prove(issued, _sign(issued["m"]))

    assert (response.status_code, response.json()) == (200, {"v": 1})
    assert response.headers["Cache-Control"] == "no-store"
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert harness.store.requests[0].user_id == harness.principal.user_id
    assert harness.limiter.calls == [
        (harness.principal.user_id, WalletOperation.CHALLENGE),
        (harness.principal.user_id, WalletOperation.PROOF),
    ]


@pytest.mark.parametrize("path", [CHALLENGE_PATH, PROOF_PATH])
def test_admin_is_forbidden_before_limit_body_and_store(harness: Harness, path: str) -> None:
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="ADMIN")

    _assert_error(harness.client.post(path, content=b"not json"), 403, "FORBIDDEN")

    assert harness.limiter.calls == harness.store.calls == []


@pytest.mark.parametrize(("status", "code"), [(401, "FIXTURE_UNAUTHENTICATED"), (503, "DEPENDENCY_UNAVAILABLE")])
def test_authentication_failure_is_mapped_and_reaches_nothing(harness: Harness, status: int, code: str) -> None:
    harness.auth_status = status

    response = harness.client.post(CHALLENGE_PATH, content=b"not json")

    _assert_error(response, status, code)
    assert response.headers.get("WWW-Authenticate") == ("Bearer" if status == 401 else None)
    assert harness.limiter.calls == harness.store.calls == []


@pytest.mark.parametrize("path", [CHALLENGE_PATH, PROOF_PATH])
def test_a_refusing_limiter_answers_the_transport_refusal_and_writes_nothing(harness: Harness, path: str) -> None:
    harness.limiter.answer = False

    _assert_error(harness.client.post(path, json={}), 418, "FIXTURE_LIMITED")

    assert harness.store.calls == []


@pytest.mark.parametrize("answer", [None, 1, RuntimeError(MARKER)])
def test_a_limiter_without_a_boolean_answer_fails_closed(harness: Harness, answer: object) -> None:
    if isinstance(answer, Exception):
        harness.limiter.failure = answer
    else:
        harness.limiter.answer = answer

    response = harness.client.post(CHALLENGE_PATH, json={"a": ADDRESS.hex()})

    _assert_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert MARKER not in response.text
    assert harness.store.calls == []


@pytest.mark.parametrize(
    ("content", "content_type", "status", "code"),
    [
        (b"{}", "text/plain", 400, "INVALID_JSON"),
        (b"{", "application/json", 400, "INVALID_JSON"),
        (b'{"a":"01","a":"02"}', "application/json", 400, "INVALID_JSON"),
        (b" " * (BODY_LIMIT + 1), "application/json", 413, "PAYLOAD_TOO_LARGE"),
        (b"[]", "application/json", 422, "VALIDATION_ERROR"),
        (b'{"x":1}', "application/json", 422, "VALIDATION_ERROR"),
        (b'{"a":"0102"}', "application/json", 422, "VALIDATION_ERROR"),
        (json.dumps({"a": "00" * 20}).encode(), "application/json", 422, "VALIDATION_ERROR"),
    ],
)
def test_a_bad_body_is_refused_before_the_store(
    harness: Harness, content: bytes, content_type: str, status: int, code: str
) -> None:
    response = harness.client.post(CHALLENGE_PATH, content=content, headers={"Content-Type": content_type})

    _assert_error(response, status, code)
    assert harness.store.calls == []


def test_a_proof_refusal_and_a_store_refusal_use_the_transport_code(harness: Harness) -> None:
    issued = harness.challenge()

    _assert_error(harness.prove(issued, _sign(issued["m"], OTHER_KEY)), 409, "FIXTURE_SIGNER_MISMATCH")
    assert harness.prove(issued, _sign(issued["m"])).status_code == 200
    _assert_error(harness.prove(issued, _sign(issued["m"])), 409, "FIXTURE_CONSUMED")


def test_expiry_follows_the_injected_clock(harness: Harness) -> None:
    issued = harness.challenge()
    harness.clock.now += CONFIG.challenge_ttl

    _assert_error(harness.prove(issued, _sign(issued["m"])), 409, "FIXTURE_CHALLENGE_EXPIRED")


@pytest.mark.parametrize("operation", ["read_binding", "issue_challenge"])
def test_an_unavailable_store_is_503_without_detail(harness: Harness, operation: str) -> None:
    harness.store.failures[operation] = RuntimeError(MARKER)

    response = harness.client.post(CHALLENGE_PATH, json={"a": ADDRESS.hex()})

    _assert_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert MARKER not in response.text


def test_no_log_or_answer_carries_the_message_signature_or_exception(
    harness: Harness, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    issued = harness.challenge()
    signature = _sign(issued["m"])

    def explode(self: FixtureTransport, outcome: ProofOutcome) -> dict[str, Any]:
        raise RuntimeError(MARKER)

    monkeypatch.setattr(FixtureTransport, "render_bound", explode)
    mismatch = harness.prove(issued, signature, message=MARKER)
    fault = harness.prove(issued, signature)

    _assert_error(mismatch, 409, "FIXTURE_MESSAGE_MISMATCH")
    _assert_error(fault, 500, "INTERNAL_ERROR")
    records = [repr(record.__dict__) for record in caplog.records]
    assert any("wallet_request_failed" in record for record in records)
    for text in (mismatch.text, fault.text, *records):
        for secret in (MARKER, signature.hex(), issued["m"].splitlines()[-1]):
            assert secret not in text


@pytest.mark.parametrize(
    "missing",
    ["wallets", "config", "recovery", "clock", "principal_dependency", "rate_limit", "transport", "max_body_bytes"],
)
def test_every_dependency_is_required(missing: str) -> None:
    arguments = Harness().arguments()
    del arguments[missing]

    with pytest.raises(TypeError):
        create_wallet_router(**arguments)


@pytest.mark.parametrize("limit", [0, -1, True, 1.5, None])
def test_the_body_limit_must_be_a_positive_integer(limit: object) -> None:
    with pytest.raises(ValueError):
        create_wallet_router(**Harness().arguments(max_body_bytes=limit))


@pytest.mark.parametrize("name", ["challenge_path", "proof_path"])
def test_a_path_outside_the_public_base_is_refused(name: str) -> None:
    transport = FixtureTransport()
    setattr(transport, name, "/wallet")

    with pytest.raises(ValueError):
        create_wallet_router(**Harness().arguments(transport=transport))


def test_a_transport_that_leaves_an_outcome_unmapped_is_refused_at_build_time() -> None:
    class Partial(FixtureTransport):
        def refuse_outcome(self, status: BindResult | ProofRefusal) -> Refusal:
            if status is ProofRefusal.SIGNER_MISMATCH:
                return None  # type: ignore[return-value]
            return super().refuse_outcome(status)

    with pytest.raises(TypeError):
        create_wallet_router(**Harness().arguments(transport=Partial()))


def test_another_account_cannot_use_a_challenge(harness: Harness) -> None:
    issued = harness.challenge()
    signature = _sign(issued["m"])
    owner = harness.principal
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT")

    _assert_error(harness.prove(issued, signature), 409, "FIXTURE_NOT_FOUND")

    assert "consume_and_bind" not in harness.store.calls
    harness.principal = owner
    assert harness.prove(issued, signature).status_code == 200


def test_a_stale_version_from_the_store_uses_the_transport_code(harness: Harness) -> None:
    # The STUB does not compare versions: this is the mapping only, the comparison is the real store's.
    issued = harness.challenge()
    harness.store.answer = Binding(BindResult.STALE_VERSION, None, None)

    _assert_error(harness.prove(issued, _sign(issued["m"])), 409, "FIXTURE_STALE_VERSION")


@pytest.mark.parametrize("path", [CHALLENGE_PATH, PROOF_PATH])
def test_both_routes_require_authentication(harness: Harness, path: str) -> None:
    harness.auth_status = 401

    response = harness.client.post(path, json={})

    _assert_error(response, 401, "FIXTURE_UNAUTHENTICATED")
    assert harness.limiter.calls == harness.store.calls == []


@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        (b"{", 400, "INVALID_JSON"),
        (b'{"c":1,"c":2}', 400, "INVALID_JSON"),
        (b" " * (BODY_LIMIT + 1), 413, "PAYLOAD_TOO_LARGE"),
        (b"[]", 422, "VALIDATION_ERROR"),
    ],
)
def test_a_bad_proof_body_is_refused_before_the_store(harness: Harness, content: bytes, status: int, code: str) -> None:
    response = harness.client.post(PROOF_PATH, content=content, headers={"Content-Type": "application/json"})

    _assert_error(response, status, code)
    assert harness.store.calls == []


def test_a_malformed_signature_consumes_nothing(harness: Harness) -> None:
    issued = harness.challenge()

    response = harness.prove(issued, b"\x01" * 64)

    assert response.status_code == 409, response.text
    assert "consume_and_bind" not in harness.store.calls
    assert harness.prove(issued, _sign(issued["m"])).status_code == 200


class TestOnlyInMemoryLimiter:
    """TEST ONLY. One call per account and operation, for ever: not a proposed algorithm, key or number."""

    __test__ = False

    def __init__(self) -> None:
        self.seen: set[tuple[UUID, WalletOperation]] = set()

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        first = (user_id, operation) not in self.seen
        self.seen.add((user_id, operation))
        return first


def test_the_limiter_is_asked_per_account_and_operation() -> None:
    harness = Harness()
    app = FastAPI()
    app.include_router(create_wallet_router(**harness.arguments(rate_limit=TestOnlyInMemoryLimiter())))
    with TestClient(app) as client:
        harness.client = client
        issued = harness.challenge()

        _assert_error(client.post(CHALLENGE_PATH, json={"a": ADDRESS.hex()}), 418, "FIXTURE_LIMITED")
        assert harness.store.calls.count("issue_challenge") == 1
        assert harness.prove(issued, _sign(issued["m"])).status_code == 200

        harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="WORKER")
        harness.challenge()


def test_the_api_application_does_not_mount_the_wallet_router() -> None:
    from pathlib import Path

    import gpu_marketplace.api.app as app_module

    assert "wallet_router" not in Path(app_module.__file__).read_text(encoding="utf-8")
