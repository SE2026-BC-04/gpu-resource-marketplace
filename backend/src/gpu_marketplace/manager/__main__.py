import asyncio
import logging
import signal

from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.database import create_engine, database_is_ready
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.manager.composition import (
    AdmissionManagerLifecycle,
    AdmissionManagerComposition,
    ManagerRuntimeComposition,
    build_engine_bound_manager,
)
from gpu_marketplace.manager.service import run_manager

logger = logging.getLogger(__name__)


async def run(
    *,
    composition: ManagerRuntimeComposition | AdmissionManagerComposition | None = None,
    engine=None,
) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    if engine is None:
        engine = create_engine(settings.database_url)
    primary_error: BaseException | None = None
    try:
        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, getattr(signal, "SIGTERM", None)):
            if signum is not None:
                try:
                    loop.add_signal_handler(signum, stop_event.set)
                except (NotImplementedError, RuntimeError):
                    # Windows' event loop may not support SIGTERM handlers.
                    if signum == signal.SIGINT:
                        signal.signal(
                            signum,
                            lambda *_: loop.call_soon_threadsafe(stop_event.set),
                        )
        await run_manager(
            settings=settings,
            database_probe=(
                None if isinstance(composition, AdmissionManagerComposition)
                else (lambda: database_is_ready(engine))
            ),
            stop_event=stop_event,
            composition=composition,
        )
    except BaseException as error:
        primary_error = error
        raise
    finally:
        # An executor becoming idle does not prove that its DB Session closed.
        # Only the canonical admission lifecycle, backed by operation-bound
        # cleanup reports and all independent barriers, can authorize disposal.
        # The merged reporter only attests cleanup when a real UoW publishes its
        # operation-bound report; missing evidence and arbitrary truthy callables
        # leave the Engine owned.
        lifecycle = composition.resource_lifecycle if composition is not None else None
        if composition is None:
            safe_to_dispose = True  # no injected owner and no probe was started
        elif type(lifecycle) is AdmissionManagerLifecycle:
            check = getattr(lifecycle, "engine_disposal_is_safe", None)
            try:
                safe_to_dispose = callable(check) and check() is True
            except Exception:
                safe_to_dispose = False
        else:
            # An arbitrary injected callable or legacy test lifecycle cannot
            # attest DB ownership resolution by returning a truthy value.
            safe_to_dispose = False
        if safe_to_dispose:
            probe_engine = getattr(composition, "probe_engine", None)
            engines = (engine,) if probe_engine is None or probe_engine is engine else (engine, probe_engine)
            disposal_failure = None
            for owned_engine in engines:
                try:
                    owned_engine.dispose()
                except BaseException as disposal_error:
                    if disposal_failure is None:
                        disposal_failure = disposal_error
            if disposal_failure is not None:
                if primary_error is None:
                    raise disposal_failure
                primary_error.add_note(
                    "Engine disposal also failed "
                    f"({type(disposal_failure).__name__}); the primary Manager error is preserved."
                )
        else:
            logger.error("manager_engine_disposal_blocked_unresolved_ownership")


async def run_engine_bound(*, runtime_engine, composition_inputs):
    """Start from explicit resources; caller retains them if assembly fails.

    Ownership transfers to ``run`` only once the composition is constructed.
    No environment profile or production parameter is selected here.
    """
    composition = build_engine_bound_manager(
        runtime_engine=runtime_engine, **composition_inputs
    )
    await run(composition=composition, engine=runtime_engine)


if __name__ == "__main__":
    asyncio.run(run())
