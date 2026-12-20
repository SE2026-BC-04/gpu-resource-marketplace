"""Approved, unmounted HTTP composition for canonical funded admission.

This implements the TV1 funded-admission HTTP contract. Runtime composition
must inject an ``AdmissionConsumer`` built with ``PostgresIntentAdmission``
and the same API-owned intent store used for authoritative readback. The
router remains intentionally unmounted from production ``create_app``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.escrow_intents.admission import AdmitResult
from gpu_marketplace.escrow_intents.admission_consumer import (
    AdmissionConsumer,
    AdmissionContractViolation,
    AdmissionForbidden,
)
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.identity.request_body import InvalidBody, UnexpectedBody, require_empty_body
from gpu_marketplace.jobs.errors import JobNotFound
from gpu_marketplace.jobs.models import ClientJobResponse
from gpu_marketplace.jobs.service import JobsReadService
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

logger = logging.getLogger(__name__)
PrincipalProvider = Callable[..., AuthenticatedPrincipal]
_BEARER_AUTH_DOCS = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="An active Client Bearer session. The principal dependency performs authentication.",
)


class AdmissionDisposition(StrEnum):
    """Public contract discriminant so Clients need not infer outcome from status."""

    ADMITTED = "ADMITTED"
    ALREADY_ADMITTED = "ALREADY_ADMITTED"


class FundedAdmissionResponse(BaseModel):
    """Approved response wrapper around the existing owner-scoped Client Job DTO."""

    model_config = ConfigDict(extra="forbid", strict=True)

    admission_disposition: AdmissionDisposition
    job: ClientJobResponse


class FundedAdmissionErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    code: str
    message: str
    request_id: str


class FundedAdmissionError(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    error: FundedAdmissionErrorDetail


_REFUSAL_STATUS: dict[AdmitResult, int] = {
    AdmitResult.INTENT_NOT_FOUND: 404,
    AdmitResult.ALREADY_ABORTED: 409,
    AdmitResult.DEADLINE_PASSED: 409,
    AdmitResult.PAYER_BINDING_STALE: 409,
    AdmitResult.NOT_COMMITTED: 409,
    AdmitResult.NOT_PUBLISHED: 409,
    AdmitResult.LISTING_UNAVAILABLE: 409,
    AdmitResult.LISTING_CHANGED: 409,
    AdmitResult.PROVIDER_STALE: 409,
    AdmitResult.PIN_MISMATCH: 409,
    AdmitResult.ESCROW_NOT_FINALIZED: 409,
}


class FundedAdmissionAPIRoute(APIRoute):
    """Keep provider, DB and unresolved-COMMIT details out of public responses."""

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
                AdmissionContractViolation,
                CommitOutcomeUnknown,
                DependencyUnavailable,
                IntentStoreUnavailable,
            ):
                return _dependency_error(request)
            except Exception as exc:  # noqa: BLE001 -- do not expose adapter details
                logger.error(
                    "funded_admission_api_failed",
                    extra={
                        "exception_type": type(exc).__name__,
                        "request_id": _request_id(request),
                    },
                )
                return _error(
                    request,
                    status_code=500,
                    code="INTERNAL_ERROR",
                    message="Internal server error.",
                )

        return route_handler


def create_funded_admission_router(
    *,
    consumer: AdmissionConsumer,
    jobs: JobsReadService,
    principal_provider: PrincipalProvider,
) -> APIRouter:
    """Build the approved bodyless admission route without mounting it in ``create_app``.

    Route: ``POST /api/v1/escrow-intents/{intent_id}/admit``.
    The response wrapper carries ``admission_disposition`` alongside the
    existing owner-scoped ``ClientJobResponse``. A newly committed ``ADMITTED``
    decision is 201; durable ``ALREADY_ADMITTED``, including verified
    unknown-COMMIT readback, is 200.
    """
    router = APIRouter(
        prefix="/api/v1/escrow-intents",
        tags=["funded admission (approved; unmounted)"],
        route_class=FundedAdmissionAPIRoute,
    )

    @router.post(
        "/{intent_id}/admit",
        status_code=201,
        response_model=FundedAdmissionResponse,
        dependencies=[Depends(_BEARER_AUTH_DOCS)],
        responses={
            200: {
                "model": FundedAdmissionResponse,
                "description": "The existing committed admission was confirmed by readback.",
                "headers": {
                    "Location": {
                        "description": "Canonical owner-scoped Job resource.",
                        "schema": {"type": "string"},
                    }
                },
            },
            201: {
                "description": "A new admission and Job were committed.",
                "headers": {
                    "Location": {
                        "description": "Canonical owner-scoped Job resource.",
                        "schema": {"type": "string"},
                    }
                },
            },
            400: {"model": FundedAdmissionError, "description": "The request body must be empty."},
            401: {"model": FundedAdmissionError, "description": "A valid Bearer Client session is required."},
            403: {"model": FundedAdmissionError, "description": "The caller is not permitted to admit this intent."},
            404: {"model": FundedAdmissionError, "description": "The intent is missing or not owned by the caller."},
            409: {"model": FundedAdmissionError, "description": "A typed business refusal prevented admission."},
            422: {"model": FundedAdmissionError, "description": "The intent identifier is invalid."},
            500: {"model": FundedAdmissionError, "description": "An internal request failure occurred."},
            503: {
                "model": FundedAdmissionError,
                "description": "A dependency, trusted-state, or unresolved commit readback failed.",
            },
        },
        description=(
            "Admits the authenticated Client's existing escrow intent. The request has no body; "
            "identity, quote, price, and funding state are not accepted from request data. "
            "A 409 ESCROW_NOT_FINALIZED may be retried with the same intent while it remains eligible."
        ),
    )
    async def admit_intent(
        intent_id: str,
        request: Request,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> FundedAdmissionResponse | JSONResponse:
        request_id = _request_id(request)
        request.state.request_id = request_id
        response.headers["X-Request-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"

        if type(principal) is not AuthenticatedPrincipal or principal.status != "ACTIVE":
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

        parsed_intent_id = _canonical_uuid4(intent_id)
        if parsed_intent_id is None:
            return _error(
                request,
                status_code=422,
                code="VALIDATION_ERROR",
                message="The request contains invalid values.",
            )
        try:
            await require_empty_body(request)
        except (InvalidBody, UnexpectedBody):
            return _error(
                request,
                status_code=400,
                code="INVALID_REQUEST_BODY",
                message="This operation does not accept a request body.",
            )

        try:
            outcome = await run_in_threadpool(
                consumer.admit,
                principal=principal,
                intent_id=parsed_intent_id,
            )
        except AdmissionForbidden:
            return _error(
                request,
                status_code=403,
                code="FORBIDDEN",
                message="This operation is not permitted.",
            )

        success = {
            AdmitResult.ADMITTED: (201, AdmissionDisposition.ADMITTED),
            AdmitResult.ALREADY_ADMITTED: (200, AdmissionDisposition.ALREADY_ADMITTED),
        }.get(outcome.result)
        if success is None:
            refusal_status = _REFUSAL_STATUS.get(outcome.result)
            if refusal_status is None:
                raise AdmissionContractViolation("unmapped admission disposition")
            return _error(
                request,
                status_code=refusal_status,
                code=outcome.result.value,
                message="The funded Job could not be admitted.",
            )
        status_code, disposition = success
        if outcome.job_id is None:
            raise AdmissionContractViolation("admitted outcome omitted Job identity")

        try:
            job = await run_in_threadpool(
                jobs.get_job,
                principal=principal,
                job_id=outcome.job_id,
            )
        except JobNotFound as exc:
            # Admission reported a durable Job but the authoritative owner-scoped
            # Job projection cannot find it. Never manufacture a QUEUED response.
            raise DependencyUnavailable from exc
        if type(job) is not ClientJobResponse or job.id != outcome.job_id:
            raise DependencyUnavailable

        response.status_code = status_code
        response.headers["Location"] = f"/api/v1/jobs/{outcome.job_id}"
        return FundedAdmissionResponse(
            admission_disposition=disposition,
            job=job,
        )

    return router


def _canonical_uuid4(value: str) -> UUID | None:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError):
        return None
    if parsed.version != 4 or str(parsed) != value:
        return None
    return parsed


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


def _dependency_error(request: Request) -> JSONResponse:
    return _error(
        request,
        status_code=503,
        code="DEPENDENCY_UNAVAILABLE",
        message="A required dependency is unavailable.",
    )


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
    if status_code == 401 and challenge and challenge.lower().startswith("bearer"):
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
        headers=headers,
    )
