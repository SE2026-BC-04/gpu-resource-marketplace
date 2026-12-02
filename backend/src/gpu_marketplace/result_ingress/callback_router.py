"""``POST /internal/v1/results/callback`` handler (TV3-P2C-10), not mounted anywhere.

The handler authenticates the Simulator service token first, then reads the body with a hard
size bound while it streams, requires JSON, strictly parses the V1 envelope (#68) and hands
the ORIGINAL bytes and the CLAIMED identifiers to the Inbox port. It maps the port's typed
answer to the HTTP contract of API Contract section 13.2 and B-IF-02. It does not verify the
signature, change any Job state, read a clock or touch a database: a ``202`` only reports
what the port says was durably stored.

A wrong media type, an oversize body, a wrong ``Content-Length`` (malformed or different
from the received body), a repeated ``Content-Type`` or ``Content-Length``, a client that
goes away mid-body and every parse failure are ``422 INVALID_SIGNED_ENVELOPE`` (API Contract section 13.2, Phase 2C section 6.2, B-IF-02).
The size and depth limits are required arguments: the ``PROPOSED_*`` values of the parser
are ``PENDING_PARAMS`` and are not a default here. The route is hidden from the public
OpenAPI schema.

Redaction (findings F1/F2 of PR #105): ``repr()`` of a parsed envelope carries the raw bytes
and the signature, and a parser exception keeps the input in its ``__context__``. This module
therefore never logs, returns or re-raises the body, a parsed object or an exception object.
A log record holds a fixed outcome code and the server request id only: no exception class
name, text or traceback.
"""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from gpu_marketplace.identity.request_body import (
    BodyTooLarge,
    InvalidBody,
    read_bounded_body,
    require_json_media_type,
)
from gpu_marketplace.internal_auth.callback_token import check_callback_token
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


async def _read_envelope_bytes(request: Request, limit: int) -> bytes:
    """Read the bounded JSON body, refusing ambiguous or untruthful framing."""
    content_types = request.headers.getlist("content-type")
    lengths = request.headers.getlist("content-length")
    if len(content_types) > 1 or len(lengths) > 1:
        raise InvalidBody()
    require_json_media_type(content_types[0] if content_types else None)
    raw = await read_bounded_body(request, limit)
    # ``read_bounded_body`` has checked the syntax and the bound of a declared length.
    if lengths and int(lengths[0].lstrip("0") or "0") != len(raw):
        raise InvalidBody()
    return raw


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


def _log(outcome: str, request_id: str) -> None:
    # Redacted by construction: nothing that came from the request is ever passed here.
    _LOGGER.info("callback_ingress outcome=%s request_id=%s", outcome, request_id)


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
    router = APIRouter()

    # The handler takes the Request only, so FastAPI reads no body on its behalf.
    @router.post(CALLBACK_PATH, include_in_schema=False)
    async def receive_signed_result(request: Request) -> JSONResponse:
        request_id = str(uuid4())
        refused = check_callback_token(request, callback_token)
        if refused is not None:
            _log(refused.code, request_id)
            response = _error(request_id, refused.status_code, refused.code, refused.message)
            response.headers.update(refused.headers)
            return response
        invalid = _error(request_id, 422, "INVALID_SIGNED_ENVELOPE", "Invalid signed result envelope.")

        try:
            raw = await _read_envelope_bytes(request, body_limit)
        except (InvalidBody, BodyTooLarge, ClientDisconnect):
            _log("INVALID_REQUEST", request_id)
            return invalid
        try:
            parsed = parse_signed_envelope_v1(raw, max_bytes=body_limit, max_depth=depth_limit)
        except SignedV1WireError as error:
            _log(f"INVALID_ENVELOPE:{error.code.value}", request_id)
            return invalid
        except Exception:  # noqa: BLE001 - a parser fault is not a verdict and is never re-raised
            _log("PARSER_FAULT", request_id)
            return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")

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
        except Exception:  # noqa: BLE001 - any port fault is a 503; nothing of it is logged
            _log("PORT_FAULT", request_id)
            return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")

        if isinstance(outcome, Stored):
            _log("STORED", request_id)
            return _accepted(request_id, "STORED", result_id)
        if isinstance(outcome, ExactDuplicate):
            _log("DUPLICATE", request_id)
            return _accepted(request_id, "DUPLICATE", result_id)
        if isinstance(outcome, Collision):
            _log("COLLISION", request_id)
            return _error(request_id, 409, "RESULT_ID_COLLISION", "Result identifier conflict.")
        if isinstance(outcome, Ineligible) and isinstance(outcome.reason, IneligibleReason):
            if outcome.reason is IneligibleReason.UNBOUND:
                _log("INELIGIBLE_UNBOUND", request_id)
                return _error(request_id, 404, "RESULT_CONTEXT_NOT_FOUND", "Result context not found.")
            _log(f"INELIGIBLE_{outcome.reason.name}", request_id)
            return _error(request_id, 409, "RESULT_NOT_ACCEPTABLE", "Result not acceptable.")
        if isinstance(outcome, (DependencyUnavailable, CommitOutcomeUnknown)):
            _log(type(outcome).__name__.upper(), request_id)
            return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")
        # An answer outside the port contract is never reported as durable success.
        _log("UNEXPECTED_PORT_RESULT", request_id)
        return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")

    return router
