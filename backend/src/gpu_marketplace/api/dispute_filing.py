"""Client-only API route for opening one eligible Dispute on a Job."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from gpu_marketplace.api.dispute_read import DisputeReadResponse
from gpu_marketplace.disputes.filing_ports import (
    DisputeFiling,
    Filed,
    FilingRefused,
    FilingRequest,
)
from gpu_marketplace.disputes.policy import FilingRefusal
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.identity.request_body import (
    BodyTooLarge,
    InvalidBody,
    parse_json,
    read_bounded_body,
    require_json_media_type,
)
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.repositories.disputes import (
    DisputeReadRecord,
    DisputeReadUnavailable,
    PostgresDisputeReader,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

logger = logging.getLogger(__name__)
PrincipalProvider = Callable[..., AuthenticatedPrincipal]
MAX_DISPUTE_BODY_BYTES = 16_384
MAX_REASON_CHARACTERS = 1_000


class DisputeFilingAPIRoute(APIRoute):
    """Keep storage, commit ambiguity and dependency failures inside the public error envelope."""

    def get_route_handler(self):
        original_handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except HTTPException as exc:
                if exc.status_code == 401:
                    return _error(
                        request,
                        status_code=401,
                        code="UNAUTHENTICATED",
                        message="Authentication is required.",
                        challenge=(exc.headers or {}).get("WWW-Authenticate"),
                    )
                if exc.status_code == 403:
                    return _error(
                        request,
                        status_code=403,
                        code="FORBIDDEN",
                        message="This operation is not permitted.",
                    )
                if exc.status_code == 503:
                    return _dependency_error(request)
                raise
            except (
                CommitOutcomeUnknown,
                DependencyUnavailable,
                DisputeReadUnavailable,
            ):
                return _dependency_error(request)
            except Exception as exc:  # noqa: BLE001 - never return storage or driver details
                request_id = _request_id(request)
                logger.error(
                    "dispute_filing_api_failed",
                    extra={
                        "exception_type": type(exc).__name__,
                        "request_id": request_id,
                    },
                )
                return _error(
                    request,
                    status_code=500,
                    code="INTERNAL_ERROR",
                    message="Internal server error.",
                )

        return route_handler


def create_dispute_filing_router(
    *,
    filer: DisputeFiling,
    reader: PostgresDisputeReader,
    principal_provider: PrincipalProvider,
) -> APIRouter:
    """Build the approved Client filing endpoint around the typed filing port."""
    router = APIRouter(
        prefix="/api/v1/jobs",
        tags=["disputes"],
        route_class=DisputeFilingAPIRoute,
    )

    @router.post(
        "/{job_id}/dispute",
        status_code=201,
        response_model=DisputeReadResponse,
        response_model_exclude_unset=True,
    )
    async def file_dispute(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> DisputeReadResponse | JSONResponse:
        request_id = _request_id(request)
        request.state.request_id = request_id
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"

        if (
            type(principal) is not AuthenticatedPrincipal
            or principal.status != "ACTIVE"
        ):
            return _error(
                request,
                status_code=401,
                code="UNAUTHENTICATED",
                message="Authentication is required.",
            )
        if principal.role != "CLIENT":
            return _error(
                request,
                status_code=403,
                code="FORBIDDEN",
                message="This operation is not permitted.",
            )

        parsed_job_id = _parse_job_id(job_id)
        if parsed_job_id is None:
            return _error(
                request,
                status_code=422,
                code="VALIDATION_ERROR",
                message="The request contains invalid values.",
            )

        try:
            require_json_media_type(request.headers.get("content-type"))
            body = parse_json(await read_bounded_body(request, MAX_DISPUTE_BODY_BYTES))
        except BodyTooLarge:
            return _error(
                request,
                status_code=413,
                code="PAYLOAD_TOO_LARGE",
                message="Request body exceeds the allowed size.",
            )
        except (InvalidBody, ClientDisconnect):
            return _error(
                request,
                status_code=400,
                code="INVALID_JSON",
                message="The request body is not valid JSON.",
            )

        if not isinstance(body, dict):
            return _error(
                request,
                status_code=422,
                code="VALIDATION_ERROR",
                message="The request contains invalid values.",
            )
        if set(body) - {"reason"}:
            return _error(
                request,
                status_code=400,
                code="UNKNOWN_FIELD",
                message="The request contains an unsupported field.",
            )
        reason = body.get("reason")
        if not _valid_reason(reason):
            return _error(
                request,
                status_code=422,
                code="VALIDATION_ERROR",
                message="The request contains invalid values.",
            )

        normalized_reason = reason.strip()
        outcome = await run_in_threadpool(
            filer.file,
            FilingRequest(
                requester_id=principal.user_id,
                job_id=parsed_job_id,
                reason=normalized_reason,
            ),
        )
        if type(outcome) is FilingRefused:
            refusal = outcome.reason
            mapping = {
                FilingRefusal.JOB_NOT_FOUND: (
                    404,
                    "JOB_NOT_FOUND",
                    "The Job was not found.",
                ),
                FilingRefusal.NOT_ELIGIBLE: (
                    409,
                    "DISPUTE_NOT_ELIGIBLE",
                    "The Job is not eligible for a Dispute.",
                ),
                FilingRefusal.ALREADY_FILED: (
                    409,
                    "DISPUTE_ALREADY_EXISTS",
                    "A Dispute has already been filed for this Job.",
                ),
                FilingRefusal.WINDOW_CLOSED: (
                    409,
                    "DISPUTE_WINDOW_CLOSED",
                    "The Dispute filing window is closed.",
                ),
            }
            refusal_response = mapping.get(refusal)
            if refusal_response is None:
                raise RuntimeError("unknown typed Dispute filing refusal")
            status_code, code, message = refusal_response
            return _error(request, status_code=status_code, code=code, message=message)
        if type(outcome) is not Filed:
            raise RuntimeError("Dispute filing port returned an unknown outcome")

        # Filed intentionally omits the database timestamp. Read the authoritative row after
        # commit; a missing, mismatched or unavailable row must never become a fabricated 201.
        record = await run_in_threadpool(
            reader.read_visible,
            job_id=parsed_job_id,
            principal=principal,
        )
        if not _is_filed_readback(record, outcome, normalized_reason):
            return _dependency_error(request)

        response.headers["Location"] = f"/api/v1/jobs/{job_id}/dispute"
        return DisputeReadResponse(
            id=record.id,
            job_id=record.job_id,
            status=record.status,
            decision=record.decision,
            reason=record.reason,
            filed_at=record.filed_at,
            resolved_at=record.resolved_at,
            decision_reason=record.decision_reason,
        )

    return router


def _parse_job_id(value: str) -> UUID | None:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None
    if parsed.version != 4 or str(parsed) != value:
        return None
    return parsed


def _valid_reason(value: object) -> bool:
    if type(value) is not str:
        return False
    if any(
        ord(character) == 0 or 0xD800 <= ord(character) <= 0xDFFF for character in value
    ):
        return False
    normalized = value.strip()
    return bool(normalized) and len(normalized) <= MAX_REASON_CHARACTERS


def _timezone_aware(value: object) -> bool:
    return (
        isinstance(value, datetime)
        and value.tzinfo is not None
        and value.utcoffset() is not None
    )


def _is_filed_readback(record: object, outcome: Filed, reason: str) -> bool:
    if type(record) is not DisputeReadRecord:
        return False

    state_is_consistent = (
        record.status == "OPEN"
        and record.decision is None
        and record.resolved_at is None
    ) or (
        record.status == "RESOLVED"
        and record.decision in {"UPHELD", "REJECTED"}
        and _timezone_aware(record.resolved_at)
    )
    return (
        state_is_consistent
        and _timezone_aware(record.filed_at)
        and record.id == outcome.dispute_id
        and record.job_id == outcome.job_id
        and record.reason == reason
    )


def _request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    if isinstance(value, str):
        try:
            parsed = UUID(value)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.version == 4 and str(parsed) == value:
            return value
    return str(uuid4())


def _error(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    challenge: str | None = None,
) -> JSONResponse:
    request_id = _request_id(request)
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if (
        status_code == 401
        and isinstance(challenge, str)
        and challenge.lower().startswith("bearer")
    ):
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
        headers=headers,
    )


def _dependency_error(request: Request) -> JSONResponse:
    return _error(
        request,
        status_code=503,
        code="DEPENDENCY_UNAVAILABLE",
        message="A required dependency is unavailable.",
    )
