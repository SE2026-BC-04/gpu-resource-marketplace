import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping

from gpu_marketplace.common.config import Settings
from gpu_marketplace.manager.composition import (
    AdmissionManagerLifecycle,
    AdmissionManagerComposition,
    ManagerCompositionError,
    ManagerRuntimeComposition,
)
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerSupervisor,
    ManagerSupervisorError,
    RequiredGroupsMissingError,
)

logger = logging.getLogger(__name__)


class ManagerStartupProbeError(RuntimeError):
    """Redacted failure from one of the startup dependency probes."""

    def __init__(self, probe_name: str, cause_type: str) -> None:
        self.probe_name = probe_name
        self.cause_type = cause_type
        super().__init__(
            f"Manager startup probe failed ({probe_name}; {cause_type})"
        )


async def run_manager(
    *,
    settings: Settings | None = None,
    database_probe: Callable[[], bool] | None = None,
    stop_event: asyncio.Event | None = None,
    composition: ManagerRuntimeComposition | AdmissionManagerComposition | None = None,
) -> None:
    """Validate injected Phase 2 dependencies, probe, then start owned groups.

    ``database_probe`` is used only by the legacy isolated composition.
    Admitted Phase 2 startup uses its report-aware probe, which checks both
    connectivity and schema/ACL/guards through the canonical resource owner.
    The service exposes no readiness flag: successful injected test probes are
    only evidence that this composition path and its ordering were exercised.
    """
    resolved_stop_event = stop_event if stop_event is not None else asyncio.Event()
    resolved_composition = composition or ManagerRuntimeComposition()
    lifecycle = resolved_composition.resource_lifecycle
    lifecycle_started = False

    try:
        _resolved_settings = settings or Settings()
        supervisor = resolved_composition.build_supervisor(
            stop_event=resolved_stop_event
        )

        if not isinstance(resolved_composition, AdmissionManagerComposition):
            if database_probe is None:
                raise ManagerStartupProbeError("database_connectivity", "MissingProbe")
            database_available = await _run_sync_startup_probe(
                database_probe,
                probe_name="database_connectivity",
            )
            if database_available is not True:
                raise ManagerStartupProbeError("database_connectivity", "NotReady")
        # The admitted readiness operation opens the real DB connection and
        # checks its schema/ACL/guards in one report-bound UoW. A preceding raw
        # Engine probe would create cleanup ownership outside that admission.

        phase2_probe = resolved_composition.phase2_readiness_probe
        if phase2_probe is None:
            # build_supervisor already rejects this; retain a local invariant
            # should the composition type change later.
            raise ManagerCompositionError(
                missing_dependencies=("phase2_readiness_probe",)
            )
        await _run_async_startup_probe(
            phase2_probe,
            probe_name="phase2_schema_acl_guard",
        )

        logger.info(
            "manager_startup_preflight_complete",
            extra={
                "manager_groups": sorted(
                    group.value for group in supervisor.configured_groups
                ),
            },
        )
        logger.info("manager_process_started")
        lifecycle_started = True
        assert lifecycle is not None
        try:
            await lifecycle.run(supervisor)
        except BaseException:
            _report_shutdown_status(supervisor, lifecycle)
            raise
        _report_shutdown_status(supervisor, lifecycle)
    except BaseException as error:
        if not lifecycle_started and lifecycle is not None:
            await _cleanup_before_start(lifecycle, error)

        if isinstance(error, ManagerCompositionError):
            logger.error(
                "manager_composition_incomplete",
                extra={
                    "missing_dependencies": list(error.missing_dependencies),
                    "invalid_dependencies": list(error.invalid_dependencies),
                },
            )
        elif isinstance(error, ManagerStartupProbeError):
            logger.error(
                "manager_startup_probe_failed",
                extra={
                    "probe": error.probe_name,
                    "error_type": error.cause_type,
                },
            )
        elif isinstance(error, RequiredGroupsMissingError):
            logger.error(
                "manager_dependency_gate_closed",
                extra={
                    "missing_manager_groups": sorted(
                        group.value for group in error.missing_groups
                    )
                },
            )
        elif isinstance(error, ManagerSupervisorError):
            logger.error(
                "manager_supervisor_failed",
                extra={
                    "manager_group": error.group.value,
                    "error_type": error.cause_type,
                },
            )
        raise


def _report_shutdown_status(
    supervisor: ManagerSupervisor, lifecycle: object
) -> None:
    """Separate runner termination from proof that all shared ownership ended."""
    runners_stopped = (
        supervisor.cleanup_complete and supervisor.active_task_count == 0
    )
    if runners_stopped:
        logger.info("manager_runners_stopped")
    else:
        logger.error("manager_runner_termination_unconfirmed")

    status_fn = getattr(lifecycle, "shutdown_status", None)
    try:
        status = status_fn() if callable(status_fn) else {}
    except Exception:
        status = {}
    if not isinstance(status, Mapping):
        status = {}
    safe_to_dispose = getattr(lifecycle, "engine_disposal_is_safe", None)
    try:
        clean_shutdown = (
            type(lifecycle) is AdmissionManagerLifecycle
            and callable(safe_to_dispose)
            and safe_to_dispose() is True
        )
    except Exception:
        clean_shutdown = False
    if clean_shutdown:
        logger.info("manager_stopped")
    else:
        logger.warning(
            "manager_shutdown_incomplete",
            extra={
                "workers_idle": status.get("workers_idle") is True,
                "db_ownership_complete": status.get("db_ownership_complete") is True,
                "outcome_delivery_complete": status.get("outcome_delivery_complete") is True,
                "outcome_owner_terminated": status.get("outcome_owner_terminated") is True,
                "registry_settled": status.get("registry_settled") is True,
                "admission_closed": status.get("admission_closed") is True,
                "executors_closed": status.get("executors_closed") is True,
            },
        )


async def _run_sync_startup_probe(
    probe: Callable[[], object],
    *,
    probe_name: str,
) -> object:
    """Run one short sync probe without leaking details or losing its owner."""
    probe_task = asyncio.create_task(
        asyncio.to_thread(probe), name=f"manager:{probe_name}-probe"
    )
    cause_type: str | None = None
    try:
        result = await asyncio.shield(probe_task)
    except asyncio.CancelledError:
        await _wait_for_probe_after_cancellation(probe_task)
        raise
    except Exception as error:
        cause_type = type(error).__name__
        result = None
    if cause_type is not None:
        # Raise outside the handler so a raw DSN-bearing exception is not
        # retained as this safe diagnostic's __context__.
        raise ManagerStartupProbeError(probe_name, cause_type)
    return result


async def _run_async_startup_probe(
    probe: Callable[[], Awaitable[None]],
    *,
    probe_name: str,
) -> None:
    """Await an injected preflight port without accepting boolean fakes."""
    cause_type: str | None = None
    try:
        probe_awaitable = probe()
    except Exception as error:
        cause_type = type(error).__name__
        probe_awaitable = None
    if cause_type is not None:
        raise ManagerStartupProbeError(probe_name, cause_type)
    if not inspect.isawaitable(probe_awaitable):
        raise ManagerStartupProbeError(probe_name, "InvalidProbe")

    probe_task = asyncio.ensure_future(probe_awaitable)
    if isinstance(probe_task, asyncio.Task):
        probe_task.set_name(f"manager:{probe_name}-probe")
    cause_type = None
    try:
        result = await asyncio.shield(probe_task)
    except asyncio.CancelledError:
        await _wait_for_probe_after_cancellation(probe_task)
        raise
    except Exception as error:
        cause_type = type(error).__name__
        result = None
    if cause_type is not None:
        raise ManagerStartupProbeError(probe_name, cause_type)
    if result is not None:
        raise ManagerStartupProbeError(probe_name, type(result).__name__)


async def _wait_for_probe_after_cancellation(
    probe_task: asyncio.Future[object],
) -> None:
    """Wait for the synchronous probe worker before resource cleanup runs."""
    while not probe_task.done():
        try:
            await asyncio.shield(probe_task)
        except asyncio.CancelledError:
            continue
        except BaseException:
            # A completed synchronous probe may fail; cancellation still
            # remains the result of the caller after this worker has ended.
            break
    try:
        await probe_task
    except BaseException:
        # Preserve the caller's cancellation while still waiting for the
        # worker thread; the normal, non-cancelled path reports probe errors.
        pass


async def _cleanup_before_start(lifecycle: object, primary_error: BaseException) -> None:
    """Drain an injected resource owner when preflight or composition fails."""
    cleanup = getattr(lifecycle, "cleanup_before_start", None)
    if not callable(cleanup):
        return
    try:
        cleanup_task = asyncio.ensure_future(cleanup())
        while not cleanup_task.done():
            try:
                await asyncio.shield(cleanup_task)
            except asyncio.CancelledError:
                # Caller cancellation must not abandon owned resource cleanup.
                continue
        await cleanup_task
    except BaseException as cleanup_error:
        logger.error(
            "manager_startup_resource_cleanup_failed",
            extra={"error_type": type(cleanup_error).__name__},
        )
        primary_error.add_note(
            "Injected Manager resource cleanup also failed "
            f"({type(cleanup_error).__name__})."
        )
