"""``POST /internal/v1/results/callback`` handler (TV3-P2C-10), not mounted anywhere.

The handler authenticates the Simulator service token first, then reads the body with a hard
size bound, requires JSON, strictly parses the V1 envelope (#68) and hands the ORIGINAL bytes
and the CLAIMED identifiers to the Inbox port. It maps the port's typed answer to the HTTP
contract of API Contract sections 13.2/13.3 and B-IF-02. It does not verify the
signature, change any Job state, read a clock or touch a database: a ``202`` only reports
what the port says was durably stored.

Choices that are not fixed by the contract text (``PROPOSED``, for TV1/TV2/TV5 to confirm):
a wrong media type, an oversize body, a wrong ``Content-Length`` and every parse failure are
``422 INVALID_SIGNED_ENVELOPE``; ``P2C-DRT-19`` lists them all as ``422``, unlike the public
Login route (``400``/``413``). The route is hidden from the public OpenAPI schema.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool

from gpu_marketplace.identity.request_body import (
    BodyTooLarge,
    InvalidBody,
    read_bounded_body,
    require_json_media_type,
)
from gpu_marketplace.internal_auth.callback_token import create_callback_token_dependency
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    ResultIngressPort,
    Stored,
    UntrustedContext,
)
from gpu_marketplace.result_verification.wire_v1 import (
    SignedV1WireError,
    parse_signed_envelope_v1,
)

CALLBACK_PATH = "/internal/v1/results/callback"
_LOGGER = logging.getLogger("gpu_marketplace.result_ingress.callback")


def _positive_int(value: object, name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _error(request_id: str, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


def _accepted(request_id: str, receipt_status: str, result_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=202,
        content={"receipt_status": receipt_status, "result_id": result_id},
        headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
    )


def _log(outcome: str, request_id: str, result_id: str = "-") -> None:
    # Redacted by construction: no token, header, body or signature is ever passed here.
    _LOGGER.info(
        "callback_ingress outcome=%s request_id=%s result_id=%s", outcome, request_id, result_id
    )


def make_callback_router(
    port: ResultIngressPort,
    *,
    callback_token: SecretStr | None,
    max_bytes: int,
    max_depth: int,
) -> APIRouter:
    """Build the router. ``max_bytes`` and ``max_depth`` are required: no default exists."""
    body_limit = _positive_int(max_bytes, "max_bytes")
    depth_limit = _positive_int(max_depth, "max_depth")
    guard: Callable[[Request], None] = create_callback_token_dependency(callback_token)
    router = APIRouter()

    # The guard is a route dependency, so it runs before the handler reads any body.
    @router.post(CALLBACK_PATH, include_in_schema=False, dependencies=[Depends(guard)])
    async def receive_signed_result(request: Request) -> JSONResponse:
        request_id = str(uuid4())
        invalid = _error(request_id, 422, "INVALID_SIGNED_ENVELOPE", "Invalid signed result envelope.")

        try:
            require_json_media_type(request.headers.get("content-type"))
            raw = await read_bounded_body(request, body_limit)
        except (InvalidBody, BodyTooLarge):
            _log("INVALID_REQUEST", request_id)
            return invalid
        try:
            parsed = parse_signed_envelope_v1(raw, max_bytes=body_limit, max_depth=depth_limit)
        except SignedV1WireError as error:
            _log(f"INVALID_ENVELOPE:{error.code.value}", request_id)
            return invalid

        payload = parsed.envelope.payload
        result_id = payload.result_id
        context = UntrustedContext(
            result_id=UUID(payload.result_id),
            job_id=UUID(payload.job_id),
            attempt_id=UUID(payload.attempt_id),
            worker_id=UUID(payload.worker_id),
        )
        try:
            outcome = await run_in_threadpool(
                port.ingest_signed_result, parsed.raw_envelope, context, UUID(payload.listing_id)
            )
        except Exception as error:  # noqa: BLE001 - any port fault is a 503; only its type is logged
            _log(f"PORT_FAULT:{type(error).__name__}", request_id, result_id)
            return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")

        if isinstance(outcome, Stored):
            _log("STORED", request_id, result_id)
            return _accepted(request_id, "STORED", result_id)
        if isinstance(outcome, ExactDuplicate):
            _log("DUPLICATE", request_id, result_id)
            return _accepted(request_id, "DUPLICATE", result_id)
        if isinstance(outcome, Collision):
            _log("COLLISION", request_id, result_id)
            return _error(request_id, 409, "RESULT_ID_COLLISION", "Result identifier conflict.")
        if isinstance(outcome, Ineligible):
            if outcome.reason is IneligibleReason.UNBOUND:
                _log("INELIGIBLE_UNBOUND", request_id, result_id)
                return _error(request_id, 404, "RESULT_CONTEXT_NOT_FOUND", "Result context not found.")
            _log(f"INELIGIBLE_{outcome.reason.name}", request_id, result_id)
            return _error(request_id, 409, "RESULT_NOT_ACCEPTABLE", "Result not acceptable.")
        if isinstance(outcome, (DependencyUnavailable, CommitOutcomeUnknown)):
            _log(type(outcome).__name__.upper(), request_id, result_id)
            return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")
        # An answer outside the port contract is never reported as durable success.
        _log("UNEXPECTED_PORT_RESULT", request_id, result_id)
        return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")

    return router
