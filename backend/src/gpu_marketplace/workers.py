"""Read-only Worker Reputation API (API Contract §11)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal, localcontext
import logging
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import UUID4, BaseModel, ConfigDict, Field, field_serializer
from starlette.exceptions import HTTPException

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.worker_reputation import (
    PostgresWorkerReputationReader,
    WorkerReputationRecord,
    WorkerReputationUnavailable,
)

logger = logging.getLogger(__name__)


class WorkerReputationDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    worker_id: UUID4
    successful_jobs: Annotated[int, Field(ge=0)]
    worker_fault_jobs: Annotated[int, Field(ge=0)]
    success_rate: str | None
    updated_at: datetime

    @field_serializer("updated_at", when_used="json")
    def serialize_updated_at(self, value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Worker reputation timestamp must be timezone-aware")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    @classmethod
    def from_record(cls, record: WorkerReputationRecord) -> WorkerReputationDTO:
        denominator = record.successful_jobs + record.worker_fault_jobs
        with localcontext() as context:
            context.prec = 40
            rate = format(Decimal(record.successful_jobs) / denominator, ".4f") if denominator else None
        return cls(
            worker_id=record.worker_id,
            successful_jobs=record.successful_jobs,
            worker_fault_jobs=record.worker_fault_jobs,
            success_rate=rate,
            updated_at=record.updated_at,
        )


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


class WorkerReputationRoute(APIRoute):
    def get_route_handler(self) -> Callable:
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
            except WorkerReputationUnavailable:
                return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")
            except Exception as exc:  # noqa: BLE001 - sanitize adapter/serialization failures
                logger.error(
                    "worker_reputation_request_failed",
                    extra={"exception_type": type(exc).__name__, "request_id": request_id},
                )
                return _error(request_id, 500, "INTERNAL_ERROR", "Internal server error.")
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


def _parse_worker_id(raw: str) -> UUID:
    try:
        value = UUID(raw)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Worker ID must be canonical UUIDv4") from exc
    if value.version != 4 or str(value) != raw:
        raise ValueError("Worker ID must be canonical UUIDv4")
    return value


def create_worker_reputation_router(
    *,
    reader: PostgresWorkerReputationReader,
    principal_dependency: Callable[..., AuthenticatedPrincipal],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/workers", tags=["Workers"], route_class=WorkerReputationRoute)

    @router.get("/{worker_id}/reputation", response_model=WorkerReputationDTO)
    def get_reputation(
        worker_id: str,
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),
    ) -> WorkerReputationDTO | JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        try:
            parsed_worker_id = _parse_worker_id(worker_id)
        except ValueError:
            return _error(request_id, 422, "VALIDATION_ERROR", "Invalid Worker ID.")
        record = reader.get(parsed_worker_id)
        if record is None:
            return _error(request_id, 404, "WORKER_NOT_FOUND", "Worker not found.")
        return WorkerReputationDTO.from_record(record)

    @router.api_route(
        "/{worker_id}/reputation",
        methods=["POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def reject_mutation(worker_id: str, request: Request, response: Response) -> JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        return _error(request_id, 405, "METHOD_NOT_ALLOWED", "Worker Reputation is read-only.")

    return router
