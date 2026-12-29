"""C-WALLET HTTP layer over the STUB store of ``test_wallet_service``.

The paths, DTOs, statuses and codes are those of the production ``WalletHttpTransport``, the contract approved in
DEC-P3-CWALLET-HTTP-01.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from test_wallet_service import (
    ADDRESS,
    CONFIG,
    OTHER_ADDRESS,
    OTHER_KEY,
    RECOVERY,
    Clock,
    StubWalletStore,
    _sign,
)
from wallet_doubles import CHALLENGE_PATH, CURRENT_PATH, PROOF_PATH, CountingLimiter

from gpu_marketplace.chain_accounts.ports import Binding, BindResult, CurrentBinding
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, to_eip55
from gpu_marketplace.chain_accounts.wallet_limiter import InProcessWalletRateLimit
from gpu_marketplace.chain_accounts.wallet_router import (
    Refusal,
    WalletOperation,
    create_wallet_router,
)
from gpu_marketplace.chain_accounts.wallet_service import ProofOutcome
from gpu_marketplace.chain_accounts.wallet_transport import WalletHttpTransport
from gpu_marketplace.identity.principal import AuthenticatedPrincipal

BODY_LIMIT = 4096
MARKER = "SECRET-MARKER-7f3a"
WALLET = {"address": to_eip55(ADDRESS)}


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
            "transport": WalletHttpTransport(),
            "max_body_bytes": BODY_LIMIT,
        } | changes

    def challenge_for(self, address: bytes) -> dict[str, str]:
        response = self.client.post(CHALLENGE_PATH, json={"address": to_eip55(address)})
        assert response.status_code == 201, response.text
        return response.json()

    def challenge(self) -> dict[str, str]:
        response = self.client.post(CHALLENGE_PATH, json=WALLET)
        assert response.status_code == 201, response.text
        return response.json()

    def prove(self, issued: dict[str, str], signature: bytes, message: str | None = None):
        body = {
            "challenge_id": issued["challenge_id"],
            "message": issued["message"] if message is None else message,
            "signature": "0x" + signature.hex(),
        }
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

    response = harness.prove(issued, _sign(issued["message"]))

    assert response.status_code == 200, response.text
    bound = response.json()
    assert set(bound) == {"binding_id", "version", "purpose"}
    assert (bound["version"], bound["purpose"]) == (1, "BIND")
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


@pytest.mark.parametrize(("status", "code"), [(401, "UNAUTHORIZED"), (503, "DEPENDENCY_UNAVAILABLE")])
def test_authentication_failure_is_mapped_and_reaches_nothing(harness: Harness, status: int, code: str) -> None:
    harness.auth_status = status

    response = harness.client.post(CHALLENGE_PATH, content=b"not json")

    _assert_error(response, status, code)
    assert response.headers.get("WWW-Authenticate") == ("Bearer" if status == 401 else None)
    assert harness.limiter.calls == harness.store.calls == []


@pytest.mark.parametrize("path", [CHALLENGE_PATH, PROOF_PATH])
def test_a_refusing_limiter_answers_the_transport_refusal_and_writes_nothing(harness: Harness, path: str) -> None:
    harness.limiter.answer = False

    _assert_error(harness.client.post(path, json={}), 429, "RATE_LIMITED")

    assert harness.store.calls == []


@pytest.mark.parametrize("answer", [None, 1, RuntimeError(MARKER)])
def test_a_limiter_without_a_boolean_answer_fails_closed(harness: Harness, answer: object) -> None:
    if isinstance(answer, Exception):
        harness.limiter.failure = answer
    else:
        harness.limiter.answer = answer

    response = harness.client.post(CHALLENGE_PATH, json=WALLET)

    _assert_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert MARKER not in response.text
    assert harness.store.calls == []


@pytest.mark.parametrize(
    ("content", "content_type", "status", "code"),
    [
        (b"{}", "text/plain", 400, "INVALID_JSON"),
        (b"{", "application/json", 400, "INVALID_JSON"),
        (b'{"address":"01","address":"02"}', "application/json", 400, "INVALID_JSON"),
        (b" " * (BODY_LIMIT + 1), "application/json", 413, "PAYLOAD_TOO_LARGE"),
        (b"[]", "application/json", 422, "VALIDATION_ERROR"),
        (b'{"x":1}', "application/json", 400, "UNKNOWN_FIELD"),
        (b"{}", "application/json", 422, "VALIDATION_ERROR"),
        (b'{"address":"0x0102"}', "application/json", 422, "VALIDATION_ERROR"),
        (json.dumps({"address": "0x" + "00" * 20}).encode(), "application/json", 422, "VALIDATION_ERROR"),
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

    _assert_error(harness.prove(issued, _sign(issued["message"], OTHER_KEY)), 422, "WALLET_PROOF_INVALID")
    assert harness.prove(issued, _sign(issued["message"])).status_code == 200
    _assert_error(harness.prove(issued, _sign(issued["message"])), 409, "WALLET_CHALLENGE_CONSUMED")


def test_expiry_follows_the_injected_clock(harness: Harness) -> None:
    issued = harness.challenge()
    harness.clock.now += CONFIG.challenge_ttl

    _assert_error(harness.prove(issued, _sign(issued["message"])), 409, "WALLET_CHALLENGE_EXPIRED")


@pytest.mark.parametrize("operation", ["read_binding", "issue_challenge"])
def test_an_unavailable_store_is_503_without_detail(harness: Harness, operation: str) -> None:
    harness.store.failures[operation] = RuntimeError(MARKER)

    response = harness.client.post(CHALLENGE_PATH, json=WALLET)

    _assert_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert MARKER not in response.text


def test_no_log_or_answer_carries_the_message_signature_or_exception(
    harness: Harness, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    issued = harness.challenge()
    signature = _sign(issued["message"])

    def explode(self: WalletHttpTransport, outcome: ProofOutcome) -> dict[str, Any]:
        raise RuntimeError(MARKER)

    monkeypatch.setattr(WalletHttpTransport, "render_bound", explode)
    mismatch = harness.prove(issued, signature, message=MARKER)
    fault = harness.prove(issued, signature)

    _assert_error(mismatch, 422, "WALLET_PROOF_INVALID")
    _assert_error(fault, 500, "INTERNAL_ERROR")
    records = [repr(record.__dict__) for record in caplog.records]
    assert any("wallet_request_failed" in record for record in records)
    for text in (mismatch.text, fault.text, *records):
        for secret in (MARKER, signature.hex(), issued["message"].splitlines()[-1]):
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
    transport = WalletHttpTransport()
    setattr(transport, name, "/wallet")

    with pytest.raises(ValueError):
        create_wallet_router(**Harness().arguments(transport=transport))


def test_a_transport_that_leaves_an_outcome_unmapped_is_refused_at_build_time() -> None:
    class Partial(WalletHttpTransport):
        def refuse_outcome(self, status: BindResult | ProofRefusal) -> Refusal:
            if status is ProofRefusal.SIGNER_MISMATCH:
                return None  # type: ignore[return-value]
            return super().refuse_outcome(status)

    with pytest.raises(TypeError):
        create_wallet_router(**Harness().arguments(transport=Partial()))


def test_another_account_cannot_use_a_challenge(harness: Harness) -> None:
    issued = harness.challenge()
    signature = _sign(issued["message"])
    owner = harness.principal
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT")

    _assert_error(harness.prove(issued, signature), 404, "WALLET_CHALLENGE_NOT_FOUND")

    assert "consume_and_bind" not in harness.store.calls
    harness.principal = owner
    assert harness.prove(issued, signature).status_code == 200


def test_a_stale_version_from_the_store_uses_the_transport_code(harness: Harness) -> None:
    # The STUB does not compare versions: this is the mapping only, the comparison is the real store's.
    issued = harness.challenge()
    harness.store.answer = Binding(BindResult.STALE_VERSION, None, None)

    _assert_error(harness.prove(issued, _sign(issued["message"])), 409, "WALLET_BINDING_STALE")


@pytest.mark.parametrize("path", [CHALLENGE_PATH, PROOF_PATH])
def test_both_routes_require_authentication(harness: Harness, path: str) -> None:
    harness.auth_status = 401

    response = harness.client.post(path, json={})

    _assert_error(response, 401, "UNAUTHORIZED")
    assert harness.limiter.calls == harness.store.calls == []


@pytest.mark.parametrize(
    ("content", "status", "code"),
    [
        (b"{", 400, "INVALID_JSON"),
        (b'{"message":1,"message":2}', 400, "INVALID_JSON"),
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

    _assert_error(response, 422, "VALIDATION_ERROR")  # the DTO refuses 64 bytes before the service
    assert "consume_and_bind" not in harness.store.calls
    assert harness.prove(issued, _sign(issued["message"])).status_code == 200


def test_the_limiter_is_asked_per_account_and_operation() -> None:
    harness = Harness()
    app = FastAPI()
    app.include_router(create_wallet_router(**harness.arguments(rate_limit=CountingLimiter(1))))
    with TestClient(app) as client:
        harness.client = client
        issued = harness.challenge()

        _assert_error(client.post(CHALLENGE_PATH, json=WALLET), 429, "RATE_LIMITED")
        assert harness.store.calls.count("issue_challenge") == 1
        assert harness.prove(issued, _sign(issued["message"])).status_code == 200

        harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="WORKER")
        harness.challenge()


def _bound(harness: Harness) -> dict[str, str]:
    issued = harness.challenge()
    assert harness.prove(issued, _sign(issued["message"])).status_code == 200
    return issued


@pytest.mark.parametrize("role", ["CLIENT", "WORKER"])
def test_the_current_binding_is_the_owners_with_four_fields(harness: Harness, role: str) -> None:
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role=role)  # type: ignore[arg-type]
    _bound(harness)

    response = harness.client.get(CURRENT_PATH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"binding_id", "version", "address", "chain_id"}
    assert (body["version"], body["address"], body["chain_id"]) == (1, to_eip55(ADDRESS), CONFIG.chain_id)
    assert UUID(body["binding_id"]).version == 4
    assert response.headers["Cache-Control"] == "no-store"
    assert UUID(response.headers["X-Request-ID"]).version == 4
    assert harness.store.calls[-1] == "read_binding"


def test_there_is_no_current_binding_before_a_bind(harness: Harness) -> None:
    _assert_error(harness.client.get(CURRENT_PATH), 404, "NOT_FOUND")


def test_the_current_binding_follows_a_rebind(harness: Harness) -> None:
    _bound(harness)
    issued = harness.challenge_for(OTHER_ADDRESS)
    assert harness.prove(issued, _sign(issued["message"], OTHER_KEY)).status_code == 200

    body = harness.client.get(CURRENT_PATH).json()

    assert (body["version"], body["address"]) == (2, to_eip55(OTHER_ADDRESS))


def test_another_account_never_reads_the_current_binding_of_the_owner(harness: Harness) -> None:
    _bound(harness)
    harness.principal = AuthenticatedPrincipal(user_id=uuid4(), role="CLIENT")

    response = harness.client.get(CURRENT_PATH)

    _assert_error(response, 404, "NOT_FOUND")
    assert to_eip55(ADDRESS) not in response.text


def test_the_current_binding_needs_authentication_and_a_wallet_role(harness: Harness) -> None:
    _bound(harness)
    harness.auth_status = 401
    _assert_error(harness.client.get(CURRENT_PATH), 401, "UNAUTHORIZED")
    harness.auth_status = None
    harness.principal = AuthenticatedPrincipal(user_id=harness.principal.user_id, role="ADMIN")
    calls = list(harness.store.calls)

    _assert_error(harness.client.get(CURRENT_PATH), 403, "FORBIDDEN")

    assert harness.store.calls == calls


def test_reading_the_current_binding_is_not_a_limited_operation(harness: Harness) -> None:
    _bound(harness)
    harness.limiter.answer = False
    before = list(harness.limiter.calls)

    assert harness.client.get(CURRENT_PATH).status_code == 200
    assert harness.limiter.calls == before


@pytest.mark.parametrize("fault", ["raises", "short_address", "wrong_type"])
def test_a_failing_or_malformed_read_is_503_without_detail(harness: Harness, fault: str) -> None:
    _bound(harness)
    if fault == "raises":
        harness.store.failures["read_binding"] = RuntimeError(MARKER)
    elif fault == "short_address":
        harness.store.bindings[harness.principal.user_id, CONFIG.chain_id] = CurrentBinding(uuid4(), b"\x01" * 19, 1)
    else:
        harness.store.bindings[harness.principal.user_id, CONFIG.chain_id] = "binding"  # type: ignore[assignment]

    response = harness.client.get(CURRENT_PATH)

    _assert_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert MARKER not in response.text


def test_after_a_lost_commit_answer_the_binding_is_read_not_assumed(harness: Harness) -> None:
    issued = harness.challenge()
    harness.store.lost["consume_and_bind"] = "rolled_back"
    _assert_error(harness.prove(issued, _sign(issued["message"])), 503, "DEPENDENCY_UNAVAILABLE")

    _assert_error(harness.client.get(CURRENT_PATH), 404, "NOT_FOUND")  # nothing was written


def test_the_in_process_limiter_answers_429_without_a_retry_hint_and_without_a_write() -> None:
    harness, now = Harness(), [100.0]
    limiter = InProcessWalletRateLimit(
        window=timedelta(seconds=30), max_requests=1, max_entries=4, monotonic=lambda: now[0]
    )
    app = FastAPI()
    app.include_router(create_wallet_router(**harness.arguments(rate_limit=limiter)))
    with TestClient(app) as client:
        harness.client = client
        harness.challenge()

        response = client.post(CHALLENGE_PATH, json=WALLET)

        _assert_error(response, 429, "RATE_LIMITED")
        assert "Retry-After" not in response.headers
        assert harness.store.calls.count("issue_challenge") == 1
        now[0] += 30
        assert client.post(CHALLENGE_PATH, json=WALLET).status_code == 201


def test_a_limiter_that_fails_closed_is_503_not_an_admission() -> None:
    harness, now = Harness(), [100.0]
    limiter = InProcessWalletRateLimit(
        window=timedelta(seconds=30), max_requests=5, max_entries=4, monotonic=lambda: now[0]
    )
    app = FastAPI()
    app.include_router(create_wallet_router(**harness.arguments(rate_limit=limiter)))
    with TestClient(app) as client:
        harness.client = client
        harness.challenge()
        now[0] -= 1  # a clock that goes backwards

        _assert_error(client.post(CHALLENGE_PATH, json=WALLET), 503, "DEPENDENCY_UNAVAILABLE")
        assert harness.store.calls.count("issue_challenge") == 1


def test_the_current_path_must_be_under_the_public_base() -> None:
    transport = WalletHttpTransport()
    transport.current_path = "/wallet/current"

    with pytest.raises(ValueError):
        create_wallet_router(**Harness().arguments(transport=transport))


def test_a_transport_without_a_current_binding_renderer_is_refused() -> None:
    class NoCurrent(WalletHttpTransport):
        render_current = None  # type: ignore[assignment]

    with pytest.raises(TypeError):
        create_wallet_router(**Harness().arguments(transport=NoCurrent()))


def test_the_api_application_does_not_mount_the_wallet_router() -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker

    from gpu_marketplace.api.app import create_app
    from gpu_marketplace.common.config import Settings

    settings = Settings(
        jwt_secret="a" * 64,
        listing_cursor_secret="b" * 64,
        jobs_cursor_secret="c" * 64,
    )
    app = create_app(settings, account_sessions=sessionmaker(), database_probe=lambda: True,
                     auth_schema_probe=lambda: True)
    with TestClient(app) as client:
        assert client.post("/api/v1/wallet/challenges", json={}).status_code == 404
        assert client.get("/api/v1/wallet/bindings/current").status_code == 404
        assert client.post("/api/test-profile/wallet-payment/quote", json={}).status_code == 404
