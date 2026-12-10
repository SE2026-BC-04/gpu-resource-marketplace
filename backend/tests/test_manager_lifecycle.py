import asyncio

import pytest

from gpu_marketplace.common.config import Settings
from gpu_marketplace.manager.composition import ManagerRuntimeComposition
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import ManagerGroup


class _TestLifecycle:
    async def run(self, supervisor) -> None:
        await supervisor.run()

    async def cleanup_before_start(self) -> None:
        return None


def _composition() -> ManagerRuntimeComposition:
    async def runner(context) -> None:
        await context.stop_event.wait()

    async def readiness_probe() -> None:
        return None

    return ManagerRuntimeComposition(
        isolated_test_only=True,
        group_runners={group: runner for group in ManagerGroup},
        phase2_readiness_probe=readiness_probe,
        resource_lifecycle=_TestLifecycle(),
    )


def test_manager_runs_and_stops_cleanly() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        task = asyncio.create_task(
            run_manager(
                settings=Settings(_env_file=None),
                database_probe=lambda: True,
                stop_event=stop_event,
                composition=_composition(),
            )
        )
        stop_event.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_manager_refuses_start_when_database_probe_fails() -> None:
    async def scenario() -> None:
        composition = _composition()
        with pytest.raises(RuntimeError, match="database_connectivity"):
            await run_manager(
                settings=Settings(_env_file=None),
                database_probe=lambda: False,
                composition=composition,
            )

    asyncio.run(scenario())
