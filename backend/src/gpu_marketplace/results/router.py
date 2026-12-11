"""Read-only Signed Result HTTP route (API Contract §9)."""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import UTC, datetime
import json
import logging
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, field_serializer
from starlette.exceptions import HTTPException

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.results.signed_result_read import (
    SignedResultReader,
    SignedResultRecord,
    SignedResultUnavailable,
)

logger = logging.getLogger(__name__)
_SIGNATURE_ENCODING = "base64url-no-padding"


class SignedResultDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    verified: Literal[True] = True
    accepted_at: datetime
    payload: dict[str, Any]
    signature: Annotated[str, Field(min_length=86, max_length=86)]
    signature_encoding: Literal["base64url-no-padding"] = _SIGNATURE_ENCODING

    @field_serializer("accepted_at", when_used="json")
    def serialize_accepted_at(self, value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Accepted result timestamp must be timezone-aware")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    @classmethod
    def from_record(cls, record: SignedResultRecord) -> SignedResultDTO:
        try:
            payload = json.loads(
                record.payload_jcs_raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_non_json_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            logger.error("signed_result_payload_invalid")
            raise SignedResultUnavailable() from None
        if (
            type(payload) is not dict
            or payload.get("job_id") != str(record.job_id)
            or len(record.signature_raw) != 64
            or record.accepted_at.tzinfo is None
            or record.accepted_at.utcoffset() is None
        ):
            logger.error("signed_result_projection_invalid")
            raise SignedResultUnavailable()
        signature = base64.urlsafe_b64encode(record.signature_raw).rstrip(b"=").decode("ascii")
        return cls(
            accepted_at=record.accepted_at,
            payload=payload,
            signature=signature,
        )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_non_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _request_id(request: Request) -> str:
    candidate = getattr(request.state, "request_id", None)
    if isinstance(candidate, str):
        try:
            parsed = UUID(candidate)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.version == 4 and str(parsed) == candidate:
            return candidate
    request.state.request_id = str(uuid4())
    return request.state.request_id


def _error(request_id: str, status: int, code: str, message: str) -> JSONResponse:
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status == 405:
        headers["Allow"] = "GET"
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
        headers=headers,
    )


class SignedResultRoute(APIRoute):
    def get_route_handler(self) -> Callable[..., Any]:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            request_id = _request_id(request)
            try:
                response = await original(request)
            except RequestValidationError:
                return _error(request_id, 422, "VALIDATION_ERROR", "Invalid request parameters.")
            except HTTPException as exc:
                code, message = {
                    401: ("UNAUTHORIZED", "Authentication required."),
                    403: ("FORBIDDEN", "This operation is not permitted."),
                    503: ("DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable."),
                }.get(exc.status_code, ("INVALID_REQUEST", "Request could not be accepted."))
                return _error(request_id, exc.status_code, code, message)
            except SignedResultUnavailable:
                return _error(
                    request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable."
                )
            except Exception as exc:  # noqa: BLE001 - suppress evidence and driver details
                logger.error(
                    "signed_result_request_failed",
                    extra={"exception_type": type(exc).__name__, "request_id": request_id},
                )
                return _error(request_id, 500, "INTERNAL_ERROR", "Internal server error.")
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


def create_signed_result_router(
    *,
    reader: SignedResultReader,
    principal_dependency: Callable[..., AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/jobs", tags=["Jobs"], route_class=SignedResultRoute)

    @router.get("/{job_id}/signed-result", response_model=SignedResultDTO)
    def get_signed_result(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),
    ) -> SignedResultDTO | JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        try:
            parsed_job_id = _parse_job_id(job_id)
        except ValueError:
            return _error(request_id, 422, "VALIDATION_ERROR", "Invalid Job ID.")
        record = reader.get_visible(principal=principal, job_id=parsed_job_id)
        if record is None:
            return _error(request_id, 404, "SIGNED_RESULT_NOT_FOUND", "Accepted result not found.")
        return SignedResultDTO.from_record(record)

    @router.api_route(
        "/{job_id}/signed-result",
        methods=["POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def reject_mutation(job_id: str, request: Request, response: Response) -> JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        return _error(request_id, 405, "METHOD_NOT_ALLOWED", "Signed Results are read-only.")

    return router


def _parse_job_id(raw: str) -> UUID:
    try:
        value = UUID(raw)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Job ID must be canonical UUIDv4") from exc
    if value.version != 4 or str(value) != raw:
        raise ValueError("Job ID must be canonical UUIDv4")
    return value
