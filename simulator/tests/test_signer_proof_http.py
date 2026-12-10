"""HTTP boundary tests for the approved G1 signer-proof contract."""
from __future__ import annotations

import asyncio
import base64
import json
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Iterator
from uuid import UUID

from fastapi import FastAPI, Request
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import SecretStr
from starlette.responses import JSONResponse

from gpu_marketplace_simulator.active_signer import (
    ActiveSignerBundle,
    ActiveSignerProvider,
    ActiveSignerUnavailable,
    ActiveSignerUnavailableCode,
    WorkerKeyBundleNotFound,
)
from gpu_marketplace_simulator.admission_executor import BoundedAdmissionExecutor
from gpu_marketplace_simulator.app import create_app
from gpu_marketplace_simulator.dispatch import AttemptAdmissionUnavailable
from gpu_marketplace_simulator.signer_proof_http import create_signer_proof_router


MANAGER_TOKEN = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
CALLBACK_TOKEN = base64.urlsafe_b64encode(bytes(reversed(range(32)))).rstrip(b"=").decode("ascii")
USER_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.signature"
WORKER_ID = "abcdefab-cdef-4abc-8def-abcdefabcdef"
NONCE = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
VALID_BODY = json.dumps({"worker_id": WORKER_ID, "nonce": NONCE}).encode()
BODY_LIMIT = 128
_VECTOR_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "g1_signer_proof_v1.json"
)
_VECTOR = json.loads(_VECTOR_PATH.read_text(encoding="utf-8"))


class _TestOnlySigner:
    def __init__(self, provider: "_TestOnlyProvider", *, return_invalid_signature: bool = False):
        self.provider = provider
        self.private_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.return_invalid_signature = return_invalid_signature
        self.messages: list[bytes] = []
        self.lease_counts_during_sign: list[int] = []
        self.public_key_raw = self.private_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    def sign(self, message: bytes) -> bytes:
        self.lease_counts_during_sign.append(self.provider.active_leases)
        self.messages.append(message)
        if self.return_invalid_signature:
            return bytes(64)
        return self.private_key.sign(message)


class _TestOnlyProvider:
    def __init__(
        self,
        *,
        failure: Exception | None = None,
        worker_id: UUID | None = None,
        return_invalid_signature: bool = False,
    ) -> None:
        self.failure = failure
        self.worker_id = worker_id or UUID(_VECTOR["worker_id"])
        self.key_id = UUID(_VECTOR["key_id"])
        self._lease_count = 0
        self._lease_lock = Lock()
        self.release_count = 0
        self.requested_worker_ids: list[UUID] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.async_sign_entered: asyncio.Event | None = None
        self.async_lease_released: asyncio.Event | None = None
        self.signer = _TestOnlySigner(self, return_invalid_signature=return_invalid_signature)
        self.bundle = ActiveSignerBundle(
            worker_id=self.worker_id,
            key_id=self.key_id,
            public_key_raw=self.signer.public_key_raw,
            signer=self.signer,
        )

    @property
    def active_leases(self) -> int:
        with self._lease_lock:
            return self._lease_count

    @contextmanager
    def acquire_active(self, *, worker_id: UUID) -> Iterator[ActiveSignerBundle]:
        self.requested_worker_ids.append(worker_id)
        if self.failure is not None:
            raise self.failure
        with self._lease_lock:
            self._lease_count += 1
        try:
            yield self.bundle
        finally:
            with self._lease_lock:
                self._lease_count -= 1
                self.release_count += 1
            if self.loop is not None and self.async_lease_released is not None:
                self.loop.call_soon_threadsafe(self.async_lease_released.set)


class _BlockingTestOnlySigner(_TestOnlySigner):
    def sign(self, message: bytes) -> bytes:
        provider = self.provider
        assert isinstance(provider, _BlockingTestOnlyProvider)
        provider.sign_entered.set()
        assert provider.loop is not None
        if provider.async_sign_entered is not None:
            provider.loop.call_soon_threadsafe(provider.async_sign_entered.set)
        provider.loop.call_soon_threadsafe(provider.loop_progress.set)
        if not provider.release_signing.wait(timeout=2):
            raise RuntimeError("test signer release gate timed out")
        return super().sign(message)


class _BlockingTestOnlyProvider(_TestOnlyProvider):
    def __init__(self) -> None:
        super().__init__()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loop_progress = Event()
        self.sign_entered = Event()
        self.release_signing = Event()
        self.progress_before_release: bool | None = None
        self.signer = _BlockingTestOnlySigner(self)
        self.bundle = ActiveSignerBundle(
            worker_id=self.worker_id,
            key_id=self.key_id,
            public_key_raw=self.signer.public_key_raw,
            signer=self.signer,
        )


class LocalASGIClient:
    def __init__(self, app: FastAPI) -> None:
        self.app = app

    def post(self, path: str, **kwargs: object) -> httpx.Response:
        async def send() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                base_url="http://simulator.test",
            ) as client:
                return await client.post(path, **kwargs)

        return asyncio.run(send())


def boundary_app(
    *, manager_token: str | None = MANAGER_TOKEN,
    max_request_body_bytes: int | None = BODY_LIMIT,
    provider: ActiveSignerProvider | None = None,
    signer_proof_executor: BoundedAdmissionExecutor | None = None,
) -> FastAPI:
    app = FastAPI()
    manager_secret = SecretStr(manager_token) if manager_token is not None else None
    if provider is None:
        router = create_signer_proof_router(
            manager_token=manager_secret,
            max_request_body_bytes=max_request_body_bytes,
        )
    else:
        router = create_signer_proof_router(
            manager_token=manager_secret,
            max_request_body_bytes=max_request_body_bytes,
            provider=provider,
            signer_proof_executor=signer_proof_executor,
        )
    app.state.signer_proof_router = router
    app.include_router(router)
    return app


@pytest.fixture
def signer_executor() -> Iterator[BoundedAdmissionExecutor]:
    executor = BoundedAdmissionExecutor(workers=2, max_outstanding=4)
    try:
        yield executor
    finally:
        asyncio.run(executor.shutdown(None, timeout_seconds=2))


def endpoint_for(app: FastAPI):
    route = next(
        route for route in app.state.signer_proof_router.routes
        if getattr(route, "path", None) == "/internal/v1/signer-proof"
    )
    return route.endpoint


def invoke_endpoint(
    app: FastAPI, *, headers: list[tuple[bytes, bytes]], body: bytes = VALID_BODY,
):
    received = 0

    async def receive() -> dict[str, object]:
        nonlocal received
        received += 1
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/internal/v1/signer-proof",
        "raw_path": b"/internal/v1/signer-proof",
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1234),
        "server": ("simulator.test", 80),
    }
    response = asyncio.run(endpoint_for(app)(Request(scope, receive)))
    return response, received


def assert_private_error(
    response: httpx.Response | JSONResponse, expected_status: int, code: str,
) -> None:
    assert response.status_code == expected_status
    if isinstance(response, httpx.Response):
        payload = response.json()
        headers = response.headers
    else:
        payload = json.loads(response.body)
        headers = response.headers
    assert payload["error"]["code"] == code
    assert payload["error"]["request_id"] == headers["x-request-id"]
    assert headers["cache-control"] == "no-store"
    assert UUID(headers["x-request-id"]).version == 4


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Bearer wrong-manager-token",
        f"Bearer {CALLBACK_TOKEN}",
        f"Bearer {USER_JWT}",
        f"Basic {MANAGER_TOKEN}",
        f"Bearer  {MANAGER_TOKEN}",
    ],
)
def test_authentication_rejects_missing_wrong_reverse_and_jwt_before_body_read(
    authorization: str | None,
) -> None:
    provider = _TestOnlyProvider()
    headers = [(b"content-type", b"application/json")]
    if authorization is not None:
        headers.append((b"authorization", authorization.encode("ascii")))

    response, receive_count = invoke_endpoint(boundary_app(provider=provider), headers=headers)

    assert_private_error(response, 401, "UNAUTHENTICATED")
    assert response.headers["www-authenticate"] == "Bearer"
    assert receive_count == 0
    assert MANAGER_TOKEN not in response.body.decode("utf-8")
    assert CALLBACK_TOKEN not in response.body.decode("utf-8")
    assert USER_JWT not in response.body.decode("utf-8")
    assert provider.requested_worker_ids == []


def test_duplicate_authorization_headers_are_rejected_before_body_read() -> None:
    response, receive_count = invoke_endpoint(
        boundary_app(),
        headers=[
            (b"authorization", f"Bearer {MANAGER_TOKEN}".encode()),
            (b"authorization", f"Bearer {MANAGER_TOKEN}".encode()),
        ],
    )

    assert_private_error(response, 401, "UNAUTHENTICATED")
    assert receive_count == 0


@pytest.mark.parametrize(
    "body",
    [
        b'{"worker_id":"' + WORKER_ID.encode() + b'","worker_id":"' + WORKER_ID.encode()
        + b'","nonce":"' + NONCE.encode() + b'"}',
        VALID_BODY[:-1] + b',"extra":"private"}',
        b'{"worker_id":"' + WORKER_ID.upper().encode() + b'","nonce":"' + NONCE.encode() + b'"}',
        b'{"worker_id":"' + WORKER_ID.encode() + b'","nonce":"' + (NONCE + "=").encode() + b'"}',
        b'{"worker_id":"' + WORKER_ID.encode() + b'","nonce":"' + base64.urlsafe_b64encode(b"short").rstrip(b"=") + b'"}',
        b'{"worker_id":"' + WORKER_ID.encode() + b'","nonce":NaN}',
        b"\xff",
        b"not-json",
    ],
)
def test_strict_request_validation_returns_redacted_422(body: bytes) -> None:
    response = LocalASGIClient(boundary_app()).post(
        "/internal/v1/signer-proof",
        content=body,
        headers={
            "Authorization": f"Bearer {MANAGER_TOKEN}",
            "Content-Type": "application/json",
        },
    )

    assert_private_error(response, 422, "VALIDATION_ERROR")
    assert "private" not in response.text
    assert MANAGER_TOKEN not in response.text
    assert response.headers.get("www-authenticate") is None


def test_wrong_content_type_is_rejected_without_parsing_body() -> None:
    response = LocalASGIClient(boundary_app()).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "text/plain"},
    )

    assert_private_error(response, 422, "VALIDATION_ERROR")


def test_declared_oversize_is_rejected_without_reading_body() -> None:
    response, receive_count = invoke_endpoint(
        boundary_app(),
        headers=[
            (b"authorization", f"Bearer {MANAGER_TOKEN}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(BODY_LIMIT + 1).encode()),
        ],
        body=b"x" * (BODY_LIMIT + 1),
    )

    assert_private_error(response, 422, "VALIDATION_ERROR")
    assert receive_count == 0
    assert b"x" * 32 not in response.body


def test_chunked_oversize_is_rejected_before_copying_oversized_chunk() -> None:
    receive_count = 0

    async def receive() -> dict[str, object]:
        nonlocal receive_count
        receive_count += 1
        return {"type": "http.request", "body": b"x" * (BODY_LIMIT + 1), "more_body": True}

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/internal/v1/signer-proof", "raw_path": b"/internal/v1/signer-proof",
        "query_string": b"", "headers": [
            (b"authorization", f"Bearer {MANAGER_TOKEN}".encode()),
            (b"content-type", b"application/json"),
        ], "client": ("127.0.0.1", 1234), "server": ("simulator.test", 80),
    }
    response = asyncio.run(endpoint_for(boundary_app())(Request(scope, receive)))

    assert_private_error(response, 422, "VALIDATION_ERROR")
    assert receive_count == 1


def test_valid_request_at_injected_body_limit_fails_closed_without_signer_provider() -> None:
    response = LocalASGIClient(
        boundary_app(max_request_body_bytes=len(VALID_BODY))
    ).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert "signature" not in response.json()
    assert MANAGER_TOKEN not in response.text


def test_unconfigured_body_limit_fails_closed_after_auth_without_body_read() -> None:
    response, receive_count = invoke_endpoint(
        boundary_app(max_request_body_bytes=None),
        headers=[(b"authorization", f"Bearer {MANAGER_TOKEN}".encode())],
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert receive_count == 0


def test_provider_without_bounded_executor_fails_closed() -> None:
    provider = _TestOnlyProvider()
    response = LocalASGIClient(boundary_app(provider=provider)).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert provider.requested_worker_ids == []
    assert provider.active_leases == 0
    assert provider.release_count == 0


def test_signer_proof_is_not_mounted_in_production_app_without_provider() -> None:
    response = LocalASGIClient(create_app()).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert response.status_code == 404


def test_application_mounts_injected_proof_provider(signer_executor: BoundedAdmissionExecutor) -> None:
    from gpu_marketplace_simulator.config import Settings

    provider = _TestOnlyProvider()
    settings = Settings(manager_dispatch_token=SecretStr(MANAGER_TOKEN), dispatch_max_body_bytes=4096,
                        shutdown_drain_timeout_seconds=1)
    app = create_app(settings, signer_proof_provider=provider, signer_proof_executor=signer_executor)
    response = LocalASGIClient(app).post(
        "/internal/v1/signer-proof", content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["key_id"] == _VECTOR["key_id"]
    assert provider.requested_worker_ids == [UUID(_VECTOR["worker_id"])]
    assert provider.active_leases == 0


def test_application_refuses_partial_proof_composition(signer_executor: BoundedAdmissionExecutor) -> None:
    with pytest.raises(ValueError, match="both provider and owned executor"):
        create_app(signer_proof_provider=_TestOnlyProvider())
    with pytest.raises(ValueError, match="both provider and owned executor"):
        create_app(signer_proof_executor=signer_executor)


def test_application_shutdown_drains_running_proof() -> None:
    from gpu_marketplace_simulator.config import Settings

    async def exercise() -> None:
        executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)
        entered, release = Event(), Event()
        app = create_app(Settings(shutdown_drain_timeout_seconds=2),
                         signer_proof_provider=_TestOnlyProvider(), signer_proof_executor=executor)
        async with app.router.lifespan_context(app):
            work = asyncio.create_task(executor.run(lambda: (entered.set(), release.wait(2))))
            assert await asyncio.to_thread(entered.wait, 1)
            asyncio.get_running_loop().call_later(0.05, release.set)
        assert work.done()

    asyncio.run(exercise())


def test_cancelled_proof_waiter_keeps_capacity_until_signer_lease_finishes() -> None:
    async def exercise() -> None:
        executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)
        entered, release = Event(), Event()
        request = asyncio.create_task(
            executor.run(lambda: (entered.set(), release.wait(2)))
        )
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

            with pytest.raises(AttemptAdmissionUnavailable):
                await executor.run(lambda: "must remain bounded")

            release.set()
            deadline = asyncio.get_running_loop().time() + 2
            while True:
                with executor._lock:
                    completed = not executor._futures
                if completed:
                    break
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.005)
            assert await asyncio.wait_for(executor.run(lambda: "next owner"), timeout=2) == "next owner"
        finally:
            release.set()
            await executor.shutdown(None, timeout_seconds=2)

    asyncio.run(exercise())


def test_application_reports_proof_shutdown_timeout() -> None:
    from gpu_marketplace_simulator.config import Settings

    async def exercise() -> None:
        executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)
        entered, release = Event(), Event()
        lifecycle_shutdowns: list[str] = []

        class Lifecycle:
            async def startup(self) -> None:
                return None

            async def shutdown(self) -> None:
                lifecycle_shutdowns.append("closed")

            @property
            def shutdown_drained(self) -> bool | None:
                return None

        app = create_app(Settings(shutdown_drain_timeout_seconds=0),
                         signer_proof_provider=_TestOnlyProvider(), signer_proof_executor=executor,
                         runtime_lifecycle=Lifecycle())
        try:
            with pytest.raises(RuntimeError, match="did not drain"):
                async with app.router.lifespan_context(app):
                    work = asyncio.create_task(executor.run(lambda: (entered.set(), release.wait(2))))
                    assert await asyncio.to_thread(entered.wait, 1)
            assert lifecycle_shutdowns == []
        finally:
            release.set()
            await work
            await executor.shutdown(None, timeout_seconds=2)

    asyncio.run(exercise())


def test_application_fails_closed_before_runtime_shutdown_when_producer_drain_fails(monkeypatch) -> None:
    from gpu_marketplace_simulator.attempt_cache_adapter import AttemptCacheAdmissionAdapter
    from gpu_marketplace_simulator.config import Settings

    async def exercise() -> None:
        class Registrar:
            def register(self, dispatch, admission, lifecycle) -> bool:
                raise AssertionError("no request should be registered")

        monkeypatch.setattr(AttemptCacheAdmissionAdapter, "drain", lambda _self, _timeout: False)
        settings = Settings(
            manager_dispatch_token=SecretStr(MANAGER_TOKEN),
            dispatch_max_body_bytes=4096,
            attempt_cache_max_entries=4,
            attempt_cache_ttl_seconds=30,
            producer_concurrency_limit=1,
            admission_executor_workers=1,
            admission_max_outstanding=1,
            shutdown_drain_timeout_seconds=1,
        )
        app = create_app(settings, producer_registrar=Registrar())

        with pytest.raises(RuntimeError, match="producer executor did not drain"):
            async with app.router.lifespan_context(app):
                pass

    asyncio.run(exercise())


def test_application_fails_closed_when_runtime_lifecycle_reports_unresolved_drain() -> None:
    from gpu_marketplace_simulator.config import Settings

    class Lifecycle:
        async def startup(self) -> None:
            return None

        async def shutdown(self) -> None:
            self.shutdown_calls += 1

        @property
        def shutdown_drained(self) -> bool | None:
            return False

        def __init__(self) -> None:
            self.shutdown_calls = 0

    lifecycle = Lifecycle()
    app = create_app(Settings(), runtime_lifecycle=lifecycle)

    async def exercise() -> None:
        with pytest.raises(RuntimeError, match="runtime lifecycle did not drain"):
            async with app.router.lifespan_context(app):
                pass
        assert lifecycle.shutdown_calls == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_router_rejects_invalid_injected_body_limit(limit: object) -> None:
    with pytest.raises(ValueError, match="max_request_body_bytes"):
        create_signer_proof_router(
            manager_token=SecretStr(MANAGER_TOKEN),
            max_request_body_bytes=limit,  # type: ignore[arg-type]
        )


def test_valid_http_proof_matches_cross_runtime_vector_and_holds_lease_until_verified(
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _TestOnlyProvider()
    response = LocalASGIClient(boundary_app(
        provider=provider, signer_proof_executor=signer_executor
    )).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert UUID(response.headers["x-request-id"]).version == 4
    body = response.json()
    assert set(body) == {"worker_id", "key_id", "signature"}
    assert body["worker_id"] == _VECTOR["worker_id"]
    assert body["key_id"] == _VECTOR["key_id"]
    signature_raw = base64.urlsafe_b64decode(body["signature"] + "==")
    assert signature_raw.hex() == _VECTOR["signature_hex"]
    message = bytes.fromhex(_VECTOR["message_hex"])
    assert provider.signer.messages == [message]
    assert provider.signer.lease_counts_during_sign == [1]
    assert provider.requested_worker_ids == [UUID(_VECTOR["worker_id"])]
    assert provider.bundle.public_key_raw.hex() == _VECTOR["public_key_raw_hex"]
    assert provider.active_leases == 0
    assert provider.release_count == 1
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(_VECTOR["public_key_raw_hex"])).verify(
        signature_raw, message
    )


def test_same_nonce_is_stateless_and_can_be_signed_repeatedly(
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _TestOnlyProvider()
    client = LocalASGIClient(boundary_app(
        provider=provider, signer_proof_executor=signer_executor
    ))
    headers = {"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"}

    first = client.post("/internal/v1/signer-proof", content=VALID_BODY, headers=headers)
    second = client.post("/internal/v1/signer-proof", content=VALID_BODY, headers=headers)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(provider.signer.messages) == 2
    assert provider.release_count == 2


def test_missing_worker_bundle_maps_to_redacted_404(
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _TestOnlyProvider(failure=WorkerKeyBundleNotFound())
    response = LocalASGIClient(boundary_app(
        provider=provider, signer_proof_executor=signer_executor
    )).post(
        "/internal/v1/signer-proof", content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 404, "WORKER_KEY_BUNDLE_NOT_FOUND")
    assert _VECTOR["worker_id"] not in response.text
    assert provider.active_leases == 0
    assert provider.release_count == 0


@pytest.mark.parametrize("code", list(ActiveSignerUnavailableCode))
def test_typed_signer_unavailability_maps_to_redacted_503(
    code: ActiveSignerUnavailableCode,
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _TestOnlyProvider(failure=ActiveSignerUnavailable(code))
    response = LocalASGIClient(boundary_app(
        provider=provider, signer_proof_executor=signer_executor
    )).post(
        "/internal/v1/signer-proof", content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert code.value not in response.text
    assert "signature" not in response.json()


def test_unexpected_provider_exception_is_redacted(
    caplog: pytest.LogCaptureFixture,
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    secret_detail = "synthetic-provider-error-marker-51c7"

    class UnexpectedProvider:
        def acquire_active(self, *, worker_id: UUID):
            raise RuntimeError(secret_detail)

    response = LocalASGIClient(boundary_app(
        provider=UnexpectedProvider(), signer_proof_executor=signer_executor
    )).post(
        "/internal/v1/signer-proof", content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert secret_detail not in response.text
    assert "RuntimeError" not in response.text
    assert secret_detail not in caplog.text
    assert "RuntimeError" not in caplog.text


@pytest.mark.parametrize(
    "provider",
    [
        _TestOnlyProvider(worker_id=UUID("11111111-1111-4111-8111-111111111111")),
        _TestOnlyProvider(return_invalid_signature=True),
    ],
    ids=["wrong-worker", "invalid-signature"],
)
def test_wrong_identity_or_signature_fails_closed_and_releases_lease(
    provider: _TestOnlyProvider,
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    response = LocalASGIClient(boundary_app(
        provider=provider, signer_proof_executor=signer_executor
    )).post(
        "/internal/v1/signer-proof", content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert_private_error(response, 503, "DEPENDENCY_UNAVAILABLE")
    assert "signature" not in response.json()
    assert provider.active_leases == 0
    assert provider.release_count == 1


def test_concurrent_http_requests_preserve_identity_and_release_each_lease(
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _TestOnlyProvider()
    app = boundary_app(provider=provider, signer_proof_executor=signer_executor)

    async def send_concurrently() -> list[httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://simulator.test"
        ) as client:
            return await asyncio.gather(*[
                client.post(
                    "/internal/v1/signer-proof", content=VALID_BODY,
                    headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
                )
                for _ in range(4)
            ])

    responses = asyncio.run(send_concurrently())

    assert [response.status_code for response in responses] == [200] * 4
    assert all(set(response.json()) == {"worker_id", "key_id", "signature"} for response in responses)
    assert all(response.json()["worker_id"] == _VECTOR["worker_id"] for response in responses)
    assert len(provider.signer.messages) == 4
    assert provider.release_count == 4
    assert provider.active_leases == 0


def test_blocked_signing_does_not_block_the_http_event_loop(
    signer_executor: BoundedAdmissionExecutor,
) -> None:
    provider = _BlockingTestOnlyProvider()

    def release_after_loop_progress() -> None:
        if not provider.sign_entered.wait(timeout=2):
            return
        provider.progress_before_release = provider.loop_progress.wait(timeout=0.5)
        provider.release_signing.set()

    release_controller = Thread(target=release_after_loop_progress)
    release_controller.start()

    async def send_request() -> httpx.Response:
        provider.loop = asyncio.get_running_loop()
        provider.async_sign_entered = asyncio.Event()
        provider.async_lease_released = asyncio.Event()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=boundary_app(
                provider=provider, signer_proof_executor=signer_executor
            )),
            base_url="http://simulator.test",
        ) as client:
            return await client.post(
                "/internal/v1/signer-proof",
                content=VALID_BODY,
                headers={
                    "Authorization": f"Bearer {MANAGER_TOKEN}",
                    "Content-Type": "application/json",
                },
            )

    try:
        response = asyncio.run(send_request())
    finally:
        provider.release_signing.set()
        release_controller.join(timeout=2)

    assert not release_controller.is_alive()
    assert response.status_code == 200
    assert provider.progress_before_release is True
    assert provider.active_leases == 0
    assert provider.release_count == 1


def test_http_cancellation_keeps_signer_lease_and_bounded_slot_until_worker_finishes() -> None:
    provider = _BlockingTestOnlyProvider()
    executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)

    async def scenario() -> None:
        provider.loop = asyncio.get_running_loop()
        provider.async_sign_entered = asyncio.Event()
        provider.async_lease_released = asyncio.Event()
        app = boundary_app(provider=provider, signer_proof_executor=executor)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://simulator.test"
        ) as client:
            request_task: asyncio.Task[httpx.Response] | None = None
            try:
                request_task = asyncio.create_task(client.post(
                    "/internal/v1/signer-proof",
                    content=VALID_BODY,
                    headers={
                        "Authorization": f"Bearer {MANAGER_TOKEN}",
                        "Content-Type": "application/json",
                    },
                ))
                await asyncio.wait_for(provider.async_sign_entered.wait(), timeout=2)
                request_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request_task

                assert provider.active_leases == 1
                saturated = await client.post(
                    "/internal/v1/signer-proof",
                    content=VALID_BODY,
                    headers={
                        "Authorization": f"Bearer {MANAGER_TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                assert_private_error(saturated, 503, "DEPENDENCY_UNAVAILABLE")
                assert provider.release_count == 0
                assert provider.requested_worker_ids == [UUID(_VECTOR["worker_id"])]

                provider.release_signing.set()
                await asyncio.wait_for(provider.async_lease_released.wait(), timeout=2)
                recovered = await client.post(
                    "/internal/v1/signer-proof",
                    content=VALID_BODY,
                    headers={
                        "Authorization": f"Bearer {MANAGER_TOKEN}",
                        "Content-Type": "application/json",
                    },
                )
                assert recovered.status_code == 200
                assert provider.release_count == 2
                assert provider.active_leases == 0
            finally:
                provider.release_signing.set()
                if request_task is not None and not request_task.done():
                    request_task.cancel()
                    await asyncio.gather(request_task, return_exceptions=True)
                await executor.shutdown(
                    lambda: provider.active_leases == 0, timeout_seconds=2
                )

    asyncio.run(scenario())


def test_shutdown_does_not_report_clean_drain_while_cancelled_signing_worker_is_active() -> None:
    provider = _BlockingTestOnlyProvider()
    executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)
    cleanup_observations: list[int] = []

    async def scenario() -> None:
        provider.loop = asyncio.get_running_loop()
        provider.async_sign_entered = asyncio.Event()
        provider.async_lease_released = asyncio.Event()
        app = boundary_app(provider=provider, signer_proof_executor=executor)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://simulator.test"
        ) as client:
            request_task: asyncio.Task[httpx.Response] | None = None
            drain_task: asyncio.Task[bool | None] | None = None
            try:
                request_task = asyncio.create_task(client.post(
                    "/internal/v1/signer-proof",
                    content=VALID_BODY,
                    headers={
                        "Authorization": f"Bearer {MANAGER_TOKEN}",
                        "Content-Type": "application/json",
                    },
                ))
                await asyncio.wait_for(provider.async_sign_entered.wait(), timeout=2)
                request_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request_task

                shutdown_started = asyncio.Event()

                def cleanup() -> bool:
                    active = provider.active_leases
                    cleanup_observations.append(active)
                    return active == 0

                async def drain() -> bool | None:
                    shutdown_started.set()
                    return await executor.shutdown(cleanup, timeout_seconds=2)

                drain_task = asyncio.create_task(drain())
                await shutdown_started.wait()
                assert not drain_task.done()
                assert provider.active_leases == 1
                assert cleanup_observations == []

                provider.release_signing.set()
                assert await drain_task is True
                assert cleanup_observations == [0]
                assert provider.release_count == 1
                assert provider.active_leases == 0
            finally:
                provider.release_signing.set()
                if request_task is not None and not request_task.done():
                    request_task.cancel()
                    await asyncio.gather(request_task, return_exceptions=True)
                if drain_task is not None and not drain_task.done():
                    await asyncio.wait_for(drain_task, timeout=2)

    asyncio.run(scenario())
