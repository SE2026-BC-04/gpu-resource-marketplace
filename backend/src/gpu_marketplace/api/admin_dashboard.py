"""Admin-only read endpoint for the approved nine-field Dashboard snapshot."""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.admin_dashboard import (
    AdminDashboardCounts,
    AdminDashboardReadUnavailable,
    PostgresAdminDashboardReader,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

logger = logging.getLogger(__name__)
PrincipalDependency = Callable[..., AuthenticatedPrincipal]


class AdminDashboardResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    worker_count: int = Field(ge=0)
    listing_count: int = Field(ge=0)
    queued_jobs: int = Field(ge=0)
    running_jobs: int = Field(ge=0)
    completed_jobs: int = Field(ge=0)
    failed_jobs: int = Field(ge=0)
    accepted_signed_results: int = Field(ge=0)
    rejected_inbox_results: int = Field(ge=0)
    open_disputes: int = Field(ge=0)

    @classmethod
    def from_counts(cls, counts: AdminDashboardCounts) -> AdminDashboardResponse:
        return cls(
            worker_count=counts.worker_count,
            listing_count=counts.listing_count,
            queued_jobs=counts.queued_jobs,
            running_jobs=counts.running_jobs,
            completed_jobs=counts.completed_jobs,
            failed_jobs=counts.failed_jobs,
            accepted_signed_results=counts.accepted_signed_results,
            rejected_inbox_results=counts.rejected_inbox_results,
            open_disputes=counts.open_disputes,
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


class AdminDashboardRoute(APIRoute):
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
                    401: ("UNAUTHENTICATED", "Authentication is required."),
                    403: ("FORBIDDEN", "This operation is not permitted."),
                    503: ("DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable."),
                }.get(exc.status_code, ("INVALID_REQUEST", "Request could not be accepted."))
                return _error(request_id, exc.status_code, code, message)
            except (AdminDashboardReadUnavailable, DependencyUnavailable):
                return _error(request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")
            except Exception as exc:  # noqa: BLE001 - do not expose SQL, role, or driver details
                logger.error(
                    "admin_dashboard_request_failed",
                    extra={"exception_type": type(exc).__name__, "request_id": request_id},
                )
                return _error(request_id, 500, "INTERNAL_ERROR", "Internal server error.")
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "no-store"
            return response

        return handler


def create_admin_dashboard_router(
    *,
    reader: PostgresAdminDashboardReader,
    principal_dependency: PrincipalDependency,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/dashboard", tags=["Dashboard"], route_class=AdminDashboardRoute)

    @router.get("/admin", response_model=AdminDashboardResponse)
    def get_admin_dashboard(
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),
    ) -> AdminDashboardResponse | JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        if type(principal) is not AuthenticatedPrincipal:
            return _error(request_id, 401, "UNAUTHENTICATED", "Authentication is required.")
        if principal.role != "ADMIN":
            return _error(request_id, 403, "FORBIDDEN", "This operation is not permitted.")
        counts = reader.read_counts()
        logger.info(
            "admin_job_state_snapshot",
            extra={
                "queued_jobs": counts.queued_jobs,
                "running_jobs": counts.running_jobs,
                "completed_jobs": counts.completed_jobs,
                "failed_jobs": counts.failed_jobs,
            },
        )
        return AdminDashboardResponse.from_counts(counts)

    @router.api_route(
        "/admin",
        methods=["POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    def reject_mutation(request: Request, response: Response) -> JSONResponse:
        request_id = _request_id(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        return _error(request_id, 405, "METHOD_NOT_ALLOWED", "The Admin Dashboard is read-only.")

    return router
