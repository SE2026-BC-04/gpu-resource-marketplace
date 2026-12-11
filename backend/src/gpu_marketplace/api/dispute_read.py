"""Composable role-safe read endpoint for one Job's persisted Dispute."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.disputes import (
    DisputeReadUnavailable,
    PostgresDisputeReader,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

logger = logging.getLogger(__name__)
PrincipalProvider = Callable[..., AuthenticatedPrincipal]


class DisputeReadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    job_id: UUID
    status: Literal["OPEN", "RESOLVED"]
    decision: Literal["UPHELD", "REJECTED"] | None
    reason: str | None = None
    filed_at: datetime
    resolved_at: datetime | None
    decision_reason: str | None = None


class DisputeReadAPIRoute(APIRoute):
    """Translate auth and storage failures into the standard sanitized API envelope."""

    def get_route_handler(self):
        original_handler = super().get_route_handler()

        async def route_handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except HTTPException as exc:
                if exc.status_code == 401:
                    return _error_response(
                        request,
                        status_code=401,
                        code="UNAUTHENTICATED",
                        message="Authentication is required.",
                        challenge=(exc.headers or {}).get("WWW-Authenticate"),
                    )
                if exc.status_code == 403:
                    return _error_response(
                        request,
                        status_code=403,
                        code="FORBIDDEN",
                        message="This operation is not permitted.",
                    )
                if exc.status_code == 503:
                    return _dependency_error(request)
                raise
            except (DependencyUnavailable, DisputeReadUnavailable):
                return _dependency_error(request)
            except Exception as exc:  # noqa: BLE001 - never return database or driver detail
                request_id = _request_id(request)
                logger.error(
                    "dispute_read_api_failed",
                    extra={"exception_type": type(exc).__name__, "request_id": request_id},
                )
                return _error_response(
                    request,
                    status_code=500,
                    code="INTERNAL_ERROR",
                    message="Internal server error.",
                )

        return route_handler


def create_dispute_read_router(
    *,
    reader: PostgresDisputeReader,
    principal_provider: PrincipalProvider,
) -> APIRouter:
    """Build the read route without registering or mounting it in the production app."""
    router = APIRouter(
        prefix="/api/v1/jobs",
        tags=["disputes"],
        route_class=DisputeReadAPIRoute,
    )

    @router.get(
        "/{job_id}/dispute",
        response_model=DisputeReadResponse,
        response_model_exclude_unset=True,
    )
    def get_dispute(
        job_id: str,
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_provider),
    ) -> DisputeReadResponse | JSONResponse:
        request_id = _request_id(request)
        request.state.request_id = request_id
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        try:
            parsed_job_id = UUID(job_id)
        except (TypeError, ValueError, AttributeError):
            parsed_job_id = None
        if parsed_job_id is None or parsed_job_id.version != 4 or str(parsed_job_id) != job_id:
            return _error_response(
                request,
                status_code=422,
                code="VALIDATION_ERROR",
                message="The request contains invalid values.",
            )
        if type(principal) is not AuthenticatedPrincipal:
            return _error_response(
                request,
                status_code=401,
                code="UNAUTHENTICATED",
                message="Authentication is required.",
            )

        record = reader.read_visible(job_id=parsed_job_id, principal=principal)
        if record is None:
            return _error_response(
                request,
                status_code=404,
                code="DISPUTE_NOT_FOUND",
                message="The Dispute was not found.",
            )
        values: dict[str, object] = {
            "id": record.id,
            "job_id": record.job_id,
            "status": record.status,
            "decision": record.decision,
            "filed_at": record.filed_at,
            "resolved_at": record.resolved_at,
        }
        if principal.role != "WORKER":
            values["reason"] = record.reason
            values["decision_reason"] = record.decision_reason
        return DisputeReadResponse(**values)

    return router


def _dependency_error(request: Request) -> JSONResponse:
    return _error_response(
        request,
        status_code=503,
        code="DEPENDENCY_UNAVAILABLE",
        message="A required dependency is unavailable.",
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


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    challenge: str | None = None,
) -> JSONResponse:
    request_id = _request_id(request)
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if status_code == 401 and challenge and challenge.lower().startswith("bearer"):
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "request_id": request_id,
            }
        },
        headers=headers,
    )
