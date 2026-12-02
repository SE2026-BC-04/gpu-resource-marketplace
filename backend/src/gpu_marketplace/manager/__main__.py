import asyncio
import logging
import signal

from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.database import create_engine, database_is_ready
from gpu_marketplace.common.logging import configure_logging
from gpu_marketplace.manager.composition import (
    AdmissionManagerComposition,
    ManagerRuntimeComposition,
)
from gpu_marketplace.manager.service import run_manager

logger = logging.getLogger(__name__)


async def run(
    *,
    composition: ManagerRuntimeComposition | AdmissionManagerComposition | None = None,
) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings.database_url)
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
            database_probe=lambda: database_is_ready(engine),
            stop_event=stop_event,
            composition=composition,
        )
    finally:
        # An executor becoming idle does not prove that its DB Session closed.
        # The native DB-ownership barrier is not available yet. An injected
        # lifecycle may expose its separately established disposal evidence;
        # absence, failure, and non-boolean values all leave the Engine owned.
        lifecycle = composition.resource_lifecycle if composition is not None else None
        if composition is None:
            safe_to_dispose = True  # no injected owner and no probe was started
        else:
            check = getattr(lifecycle, "engine_disposal_is_safe", None)
            try:
                safe_to_dispose = callable(check) and check() is True
            except Exception:
                safe_to_dispose = False
        if safe_to_dispose:
            engine.dispose()
        else:
            logger.error("manager_engine_disposal_blocked_unresolved_ownership")


if __name__ == "__main__":
    asyncio.run(run())
