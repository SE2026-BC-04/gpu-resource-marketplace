from contextlib import asynccontextmanager
import logging
from collections.abc import Callable
from typing import Protocol

from fastapi import FastAPI

from gpu_marketplace_simulator.admission_executor import BoundedAdmissionExecutor
from gpu_marketplace_simulator.active_signer import ActiveSignerProvider
from gpu_marketplace_simulator.attempt_cache import AttemptCache
from gpu_marketplace_simulator.attempt_cache_adapter import (
    AttemptCacheAdmissionAdapter,
    ProducerRegistrationPort,
)
from gpu_marketplace_simulator.config import Settings
from gpu_marketplace_simulator.dispatch import AttemptAdmissionPort, RetainedReplayPort, create_dispatch_router
from gpu_marketplace_simulator.logging import configure_logging
from gpu_marketplace_simulator.signer_proof_http import create_signer_proof_router


class RuntimeLifecycle(Protocol):
    """Optional Simulator-local resource owner; absent in normal production startup."""

    async def startup(self) -> None: ...

    async def shutdown(self) -> None: ...

    @property
    def shutdown_drained(self) -> bool | None: ...


def create_app(settings: Settings | None = None, *,
               admission_port: AttemptAdmissionPort | None = None,
               producer_registrar: ProducerRegistrationPort | None = None,
               runtime_lifecycle: RuntimeLifecycle | None = None,
               retained_replay: RetainedReplayPort | None = None,
               attempt_cache_clock: Callable[[], float] | None = None,
               signer_proof_provider: ActiveSignerProvider | None = None,
               signer_proof_executor: BoundedAdmissionExecutor | None = None) -> FastAPI:
    resolved_settings = settings or Settings()
    if (signer_proof_provider is None) != (signer_proof_executor is None):
        raise ValueError("signer proof requires both provider and owned executor")
    if signer_proof_provider is not None and resolved_settings.shutdown_drain_timeout_seconds is None:
        raise ValueError("signer proof requires an explicit shutdown timeout")
    configure_logging(resolved_settings.log_level)
    logger = logging.getLogger(__name__)

    attempt_cache: AttemptCache | None = None
    adapter: AttemptCacheAdmissionAdapter | None = None
    admission_executor: BoundedAdmissionExecutor | None = None
    if producer_registrar is not None:
        if admission_port is not None:
            raise ValueError("pass either admission_port or producer_registrar, not both")
        required = (
            resolved_settings.dispatch_max_body_bytes,
            resolved_settings.attempt_cache_max_entries,
            resolved_settings.attempt_cache_ttl_seconds,
            resolved_settings.producer_concurrency_limit,
            resolved_settings.shutdown_drain_timeout_seconds,
            resolved_settings.admission_executor_workers,
            resolved_settings.admission_max_outstanding,
        )
        if any(value is None for value in required):
            raise ValueError("Simulator-local cache integration requires explicit finite limits")
        attempt_cache = AttemptCache(
            max_entries=resolved_settings.attempt_cache_max_entries,
            ttl_seconds=resolved_settings.attempt_cache_ttl_seconds,
            **({"clock": attempt_cache_clock} if attempt_cache_clock is not None else {}),
        )
        adapter = AttemptCacheAdmissionAdapter(
            cache=attempt_cache,
            producer=producer_registrar,
            max_concurrent_producers=resolved_settings.producer_concurrency_limit,
        )
        admission_port = adapter

    if admission_port is not None:
        if (resolved_settings.admission_executor_workers is not None
                and resolved_settings.admission_max_outstanding is not None):
            admission_executor = BoundedAdmissionExecutor(
                workers=resolved_settings.admission_executor_workers,
                max_outstanding=resolved_settings.admission_max_outstanding,
            )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        logger.info("simulator_started")
        try:
            if runtime_lifecycle is not None:
                await runtime_lifecycle.startup()
            yield
        finally:
            producer_drain_failed = False
            proof_drain_failed = False
            if admission_executor is not None:
                timeout = resolved_settings.shutdown_drain_timeout_seconds or 0

                def close_and_drain() -> bool:
                    if adapter is None:
                        return True
                    adapter.close()
                    return adapter.drain(timeout)

                drained = await admission_executor.shutdown(
                    close_and_drain if adapter is not None else None,
                    timeout_seconds=timeout,
                )
                if adapter is not None and drained is not True:
                    logger.error("simulator_producer_drain_unresolved")
                    producer_drain_failed = True
            if signer_proof_executor is not None:
                timeout = resolved_settings.shutdown_drain_timeout_seconds or 0
                drained = await signer_proof_executor.shutdown(lambda: True, timeout_seconds=timeout)
                if drained is not True:
                    logger.warning("simulator_signer_proof_drain_timed_out")
                    proof_drain_failed = True
            # Proof work may still hold an active signer lease. Keep the runtime
            # lifecycle (and its signer provider) open until that owner drains.
            if proof_drain_failed:
                raise RuntimeError("signer proof executor did not drain")
            lifecycle_drained: bool | None = None
            if runtime_lifecycle is not None:
                await runtime_lifecycle.shutdown()
                lifecycle_drained = runtime_lifecycle.shutdown_drained
                if lifecycle_drained is not True:
                    logger.error("simulator_runtime_lifecycle_drain_unresolved")
                    raise RuntimeError("runtime lifecycle did not drain")
            if producer_drain_failed and lifecycle_drained is not True:
                raise RuntimeError("producer executor did not drain")
            logger.info("simulator_stopped")

    app = FastAPI(
        title="GPU Marketplace Simulator Runtime",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.include_router(create_dispatch_router(
        manager_token=resolved_settings.manager_dispatch_token,
        admission=admission_port,
        max_request_body_bytes=resolved_settings.dispatch_max_body_bytes,
        admission_executor=admission_executor,
        retained_replay=retained_replay,
    ))
    if signer_proof_provider is not None:
        app.include_router(create_signer_proof_router(
            manager_token=resolved_settings.manager_dispatch_token,
            max_request_body_bytes=resolved_settings.dispatch_max_body_bytes,
            provider=signer_proof_provider,
            signer_proof_executor=signer_proof_executor,
        ))
    app.state.attempt_cache = attempt_cache
    app.state.admission_port = admission_port
    app.state.admission_executor = admission_executor

    @app.get("/health/live", include_in_schema=False)
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    def ready() -> dict[str, str]:
        return {"status": "ready"}

    return app
