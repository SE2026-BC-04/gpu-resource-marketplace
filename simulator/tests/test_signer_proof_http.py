"""HTTP boundary tests for the approved G1 signer-proof contract."""
from __future__ import annotations

import asyncio
import base64
import json
from uuid import UUID

from fastapi import FastAPI, Request
import httpx
import pytest
from pydantic import SecretStr
from starlette.responses import JSONResponse

from gpu_marketplace_simulator.app import create_app
from gpu_marketplace_simulator.signer_proof_http import create_signer_proof_router


MANAGER_TOKEN = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
CALLBACK_TOKEN = base64.urlsafe_b64encode(bytes(reversed(range(32)))).rstrip(b"=").decode("ascii")
USER_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.signature"
WORKER_ID = "abcdefab-cdef-4abc-8def-abcdefabcdef"
NONCE = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
VALID_BODY = json.dumps({"worker_id": WORKER_ID, "nonce": NONCE}).encode()
BODY_LIMIT = 128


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
) -> FastAPI:
    app = FastAPI()
    router = create_signer_proof_router(
        manager_token=SecretStr(manager_token) if manager_token is not None else None,
        max_request_body_bytes=max_request_body_bytes,
    )
    app.state.signer_proof_router = router
    app.include_router(router)
    return app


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
    headers = [(b"content-type", b"application/json")]
    if authorization is not None:
        headers.append((b"authorization", authorization.encode("ascii")))

    response, receive_count = invoke_endpoint(boundary_app(), headers=headers)

    assert_private_error(response, 401, "UNAUTHENTICATED")
    assert response.headers["www-authenticate"] == "Bearer"
    assert receive_count == 0
    assert MANAGER_TOKEN not in response.body.decode("utf-8")
    assert CALLBACK_TOKEN not in response.body.decode("utf-8")
    assert USER_JWT not in response.body.decode("utf-8")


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


def test_signer_proof_is_not_mounted_in_production_app_without_provider() -> None:
    response = LocalASGIClient(create_app()).post(
        "/internal/v1/signer-proof",
        content=VALID_BODY,
        headers={"Authorization": f"Bearer {MANAGER_TOKEN}", "Content-Type": "application/json"},
    )

    assert response.status_code == 404


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_router_rejects_invalid_injected_body_limit(limit: object) -> None:
    with pytest.raises(ValueError, match="max_request_body_bytes"):
        create_signer_proof_router(
            manager_token=SecretStr(MANAGER_TOKEN),
            max_request_body_bytes=limit,  # type: ignore[arg-type]
        )
