import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.api.admin_dashboard import create_admin_dashboard_router
from gpu_marketplace.api.attachments import DownloadSpoolBudget, create_attachment_router
from gpu_marketplace.api.callback_cleanup_owner import CallbackCleanupOwner
from gpu_marketplace.api.disposable_callback_profile import DisposableCallbackProfile
from gpu_marketplace.api.disposable_attachment_profile import DisposableAttachmentProfile
from gpu_marketplace.api.dispute_filing import create_dispute_filing_router
from gpu_marketplace.api.dispute_read import create_dispute_read_router
from gpu_marketplace.api.network_explorer import create_network_explorer_router
from gpu_marketplace.api.deployment_context import ValidatedDeploymentContext, validated_funded_cap
from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.database import (
    authentication_schema_is_ready,
    create_engine,
    database_is_ready,
)
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.identity.dependencies import create_principal_dependency
from gpu_marketplace.identity.passwords import ScryptPasswordHasher
from gpu_marketplace.identity.router import create_auth_router
from gpu_marketplace.identity.service import AuthService
from gpu_marketplace.identity.tokens import AccessTokenCodec
from gpu_marketplace.jobs.cancel import JobCancelService
from gpu_marketplace.jobs.cursor import HmacCursorCodec
from gpu_marketplace.jobs.router import create_jobs_router
from gpu_marketplace.jobs.service import JobsReadService
from gpu_marketplace.jobs.submit import JobSubmitService
from gpu_marketplace.listings.cursors import ListingCursorCodec
from gpu_marketplace.listings.errors import ListingDependencyUnavailable
from gpu_marketplace.listings.models import ListingRecord, WorkerProfile
from gpu_marketplace.listings.router import create_listing_router
from gpu_marketplace.listings.service import ListingService
from gpu_marketplace.network_explorer import FreshnessCheck, PublicNetworkManifest
from gpu_marketplace.repositories.accounts import PostgresAccountReader
from gpu_marketplace.repositories.admin_dashboard import PostgresAdminDashboardReader
from gpu_marketplace.repositories.audit import PostgresAuditWriter
from gpu_marketplace.repositories.dispute_filing import PostgresDisputeFiling
from gpu_marketplace.repositories.disputes import PostgresDisputeReader
from gpu_marketplace.repositories.job_submit import PostgresJobSubmissionStore
from gpu_marketplace.repositories.jobs import (
    PostgresJobCancelUnitOfWork,
    PostgresJobLocatorReader,
    PostgresJobReader,
)
from gpu_marketplace.repositories.listings import PostgresListingUnitOfWork
from gpu_marketplace.repositories.network_explorer import PostgresNetworkExplorerReader
from gpu_marketplace.repositories.result_ingress import PostgresResultIngress
from gpu_marketplace.repositories.worker_reputation import (
    PostgresWorkerReputationReader,
)
from gpu_marketplace.result_ingress.callback_router import make_callback_router
from gpu_marketplace.results.router import create_signed_result_router
from gpu_marketplace.results.signed_result_read import PostgresSignedResultReader
from gpu_marketplace.workers import create_worker_reputation_router

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    database_probe: Callable[[], bool] | None = None,
    auth_schema_probe: Callable[[], bool] | None = None,
    account_sessions: sessionmaker[Session] | None = None,
    disposable_callback_profile: DisposableCallbackProfile | None = None,
    deployment_manifest_context: ValidatedDeploymentContext | None = None,
    network_explorer_manifest: PublicNetworkManifest | None = None,
    network_explorer_freshness_check: FreshnessCheck | None = None,
    disposable_attachment_profile: DisposableAttachmentProfile | None = None,
) -> FastAPI:
    resolved_settings = settings or Settings()
    if resolved_settings.jwt_secret is None:
        raise ValueError("GPU_MARKETPLACE_JWT_SECRET must be configured for the API")
    if resolved_settings.listing_cursor_secret is None:
        raise ValueError(
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET must be configured for Listings"
        )
    if resolved_settings.jobs_cursor_secret is None:
        raise ValueError("GPU_MARKETPLACE_JOBS_CURSOR_SECRET must be configured for Jobs")
    signing_keys = {
        resolved_settings.jwt_secret.get_secret_value(),
        resolved_settings.listing_cursor_secret.get_secret_value(),
        resolved_settings.jobs_cursor_secret.get_secret_value(),
    }
    if len(signing_keys) != 3:
        raise ValueError("JWT, Listing cursor, and Jobs cursor secrets must be distinct")
    if disposable_attachment_profile is not None and type(
        disposable_attachment_profile
    ) is not DisposableAttachmentProfile:
        raise TypeError("disposable_attachment_profile must be a validated TEST_PROFILE")
    configure_logging(resolved_settings.log_level)

    engine: Engine | None = None
    if account_sessions is None:
        engine = create_engine(resolved_settings.database_url)
        account_sessions = sessionmaker(bind=engine)
    elif database_probe is None:
        raise ValueError("database_probe is required when injecting account_sessions")
    if database_probe is None:
        assert engine is not None
        database_probe = lambda: database_is_ready(engine)
    if auth_schema_probe is None:
        auth_schema_probe = (
            (lambda: authentication_schema_is_ready(engine)) if engine is not None else (lambda: True)
        )
    assert account_sessions is not None

    callback_owner: CallbackCleanupOwner | None = None
    if disposable_callback_profile is not None:
        if type(disposable_callback_profile) is not DisposableCallbackProfile:
            raise TypeError("disposable_callback_profile must be a validated TEST_PROFILE")
        if resolved_settings.simulator_callback_token is None:
            raise ValueError("disposable callback TEST_PROFILE requires the Simulator callback token")
        callback_provider = PostgresResultIngress(
            account_sessions,
            lock_timeout_ms=disposable_callback_profile.lock_timeout_ms,
            statement_timeout_ms=disposable_callback_profile.statement_timeout_ms,
        )
        callback_owner = CallbackCleanupOwner(
            callback_provider,
            max_in_flight=disposable_callback_profile.max_in_flight,
        )

    attachment_consumer = (
        disposable_attachment_profile.make_consumer(account_sessions)
        if disposable_attachment_profile is not None
        else None
    )
    attachment_budget = (
        DownloadSpoolBudget(disposable_attachment_profile.download_policy)
        if disposable_attachment_profile is not None
        else None
    )

    auth_service = AuthService(
        PostgresAccountReader(account_sessions),
        AccessTokenCodec(resolved_settings.jwt_secret.get_secret_value().encode("utf-8")),
        ScryptPasswordHasher(),
    )
    principal_dependency = create_principal_dependency(auth_service)
    audit_writer = PostgresAuditWriter(account_sessions)
    listing_service = ListingService(
        lambda: PostgresListingUnitOfWork(
            account_sessions,
            worker_record=WorkerProfile,
            listing_record=ListingRecord,
            unavailable_error=ListingDependencyUnavailable,
            funded_projection=True,
        ),
        ListingCursorCodec(
            resolved_settings.listing_cursor_secret.get_secret_value().encode("utf-8")
        ),
        audit_writer=audit_writer,
        funded_token_cap_base_units=validated_funded_cap(deployment_manifest_context),
    )
    jobs_read_service = JobsReadService(
        reader=PostgresJobReader(account_sessions),
        cursor_codec=HmacCursorCodec(
            resolved_settings.jobs_cursor_secret.get_secret_value().encode("utf-8")
        ),
    )
    jobs_cancel_service = JobCancelService(
        locator_reader=PostgresJobLocatorReader(account_sessions),
        uow=PostgresJobCancelUnitOfWork(account_sessions),
        audit_writer=audit_writer,
    )
    jobs_submit_service = JobSubmitService(
        store=PostgresJobSubmissionStore(account_sessions), audit_writer=audit_writer
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logger.info("api_started")
        try:
            yield
        finally:
            logger.info("api_stopped")
            try:
                if callback_owner is not None:
                    clean = await callback_owner.close_and_drain(
                        disposable_callback_profile.shutdown_timeout_seconds
                    )
                    if not clean:
                        logger.error("api_callback_cleanup_unresolved")
                        raise RuntimeError("API callback cleanup ownership is unresolved")
            finally:
                try:
                    if disposable_attachment_profile is not None:
                        try:
                            disposable_attachment_profile.close_storage()
                        except Exception:  # noqa: BLE001 -- do not log provider detail.
                            logger.error("api_attachment_storage_cleanup_unresolved")
                            raise RuntimeError(
                                "API attachment storage cleanup is unresolved"
                            ) from None
                finally:
                    if engine is not None:
                        engine.dispose()

    app = FastAPI(
        title="GPU Resource Marketplace API",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.auth_service = auth_service
    app.state.require_authenticated_principal = principal_dependency
    app.state.jobs_read_service = jobs_read_service
    app.state.jobs_cancel_service = jobs_cancel_service
    app.state.jobs_submit_service = jobs_submit_service
    app.state.callback_cleanup_owner = callback_owner
    app.state.attachment_consumer = attachment_consumer
    app.include_router(create_auth_router(service=auth_service))
    app.include_router(
        create_network_explorer_router(
            PostgresNetworkExplorerReader(
                account_sessions, freshness_check=network_explorer_freshness_check
            ),
            manifest=network_explorer_manifest,
        )
    )
    app.include_router(
        create_admin_dashboard_router(
            reader=PostgresAdminDashboardReader(
                account_sessions,
                # Reuse the explicit bounded API read window already used by Dispute reads.
                lock_timeout_ms=5_000,
                statement_timeout_ms=10_000,
            ),
            principal_dependency=principal_dependency,
        )
    )
    # Reuse the bounded transaction budget and persisted projection for both Dispute routes.
    dispute_reader = PostgresDisputeReader(
        account_sessions,
        lock_timeout_ms=5_000,
        statement_timeout_ms=10_000,
    )
    app.include_router(
        create_dispute_read_router(
            reader=dispute_reader,
            principal_provider=principal_dependency,
        )
    )
    app.include_router(
        create_dispute_filing_router(
            filer=PostgresDisputeFiling(
                account_sessions,
                lock_timeout_ms=5_000,
                statement_timeout_ms=10_000,
            ),
            reader=dispute_reader,
            principal_provider=principal_dependency,
        )
    )
    app.include_router(
        create_worker_reputation_router(
            reader=PostgresWorkerReputationReader(account_sessions),
            principal_dependency=principal_dependency,
        )
    )
    app.include_router(
        create_listing_router(
            service=listing_service,
            principal_dependency=principal_dependency,
        )
    )
    app.include_router(
        create_jobs_router(
            service=jobs_read_service,
            cancel_service=jobs_cancel_service,
            submit_service=jobs_submit_service,
            principal_provider=principal_dependency,
        )
    )
    app.include_router(
        create_signed_result_router(
            reader=PostgresSignedResultReader(account_sessions),
            principal_dependency=principal_dependency,
        )
    )
    if disposable_callback_profile is not None:
        app.include_router(
            make_callback_router(
                callback_owner,
                callback_token=resolved_settings.simulator_callback_token,
                max_bytes=disposable_callback_profile.max_bytes,
                max_depth=disposable_callback_profile.max_depth,
            )
        )
    if disposable_attachment_profile is not None:
        assert attachment_consumer is not None
        assert attachment_budget is not None
        app.include_router(
            create_attachment_router(
                consumer=attachment_consumer,
                principal_dependency=principal_dependency,
                download_budget=attachment_budget,
                max_file_bytes=disposable_attachment_profile.storage_limits.max_file_bytes,
            )
        )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Artifact-Purpose",
            "X-Artifact-SHA256",
            "X-Request-ID",
        ],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def restrict_cors_exposure_to_allowed_origins(request: Request, call_next):
        # Starlette emits expose_headers even when the Origin is not allowlisted. The
        # browser will still block that response, but remove the header as well so the
        # response itself never advertises access to an untrusted origin.
        response = await call_next(request)
        if (
            request.headers.get("origin") not in resolved_settings.cors_origins
            and "Access-Control-Expose-Headers" in response.headers
        ):
            del response.headers["Access-Control-Expose-Headers"]
        return response

    @app.middleware("http")
    async def observe_request_latency(request: Request, call_next):
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route_template = getattr(request.scope.get("route"), "path", None)
            if not isinstance(route_template, str) or not route_template.startswith("/"):
                route_template = "unmatched"
            method = request.method.upper()
            if method not in {"GET", "POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS"}:
                method = "OTHER"
            logger.info(
                "api_request_completed",
                extra={
                    "http_method": method,
                    "http_route": route_template,
                    "http_status": status,
                    "duration_ms": (time.perf_counter() - started) * 1000,
                },
            )

    @app.get("/health/live", include_in_schema=False)
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False, response_model=None)
    def ready() -> JSONResponse | dict[str, Any]:
        if not database_probe():
            logger.info(
                "api_dependency_health",
                extra={"dependency": "database", "dependency_status": "unavailable"},
            )
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "components": {"database": "unavailable"}},
            )
        logger.info(
            "api_dependency_health",
            extra={"dependency": "database", "dependency_status": "ok"},
        )
        if not auth_schema_probe():
            logger.info(
                "api_dependency_health",
                extra={"dependency": "auth_schema", "dependency_status": "unavailable"},
            )
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "components": {"database": "ok", "auth_schema": "unavailable"}},
            )
        logger.info(
            "api_dependency_health",
            extra={"dependency": "auth_schema", "dependency_status": "ok"},
        )
        if callback_owner is not None and not callback_owner.is_ready():
            logger.info(
                "api_dependency_health",
                extra={"dependency": "callback_cleanup", "dependency_status": "unresolved"},
            )
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "components": {"database": "ok", "callback_cleanup": "unresolved"}},
            )
        components = {"database": "ok"}
        if callback_owner is not None:
            components["callback_cleanup"] = "ok"
            logger.info(
                "api_dependency_health",
                extra={"dependency": "callback_cleanup", "dependency_status": "ok"},
            )
        return {"status": "ready", "components": components}

    @app.exception_handler(Exception)
    async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
        # Keep response and log fields free of exception text, which can contain secrets.
        if request.url.path.startswith("/api/v1/auth/"):
            request_id = getattr(request.state, "request_id", None)
            if not isinstance(request_id, str):
                request_id = str(uuid4())
            logger.error(
                "unhandled_api_exception",
                extra={"exception_type": type(exc).__name__, "request_id": request_id},
            )
            headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
            origin = request.headers.get("origin")
            if origin in resolved_settings.cors_origins:
                headers["Access-Control-Allow-Origin"] = origin
                headers["Access-Control-Expose-Headers"] = "X-Request-ID"
                headers["Vary"] = "Origin"
            return JSONResponse(
                status_code=500,
                content={
                    "error": {
                        "code": "INTERNAL_ERROR",
                        "message": "Internal server error.",
                        "request_id": request_id,
                    }
                },
                headers=headers,
            )
        logger.error("unhandled_api_exception", extra={"exception_type": type(exc).__name__})
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
        )

    return app
