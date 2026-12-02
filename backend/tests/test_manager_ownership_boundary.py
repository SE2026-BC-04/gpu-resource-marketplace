import asyncio
from types import SimpleNamespace

import pytest

from gpu_marketplace.manager import __main__ as manager_main
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager.composition import AdmissionManagerComposition
from gpu_marketplace.manager.service import _cleanup_before_start
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import ManagerGroup
from test_manager_resource_admission import _admission, _budget


@pytest.mark.parametrize("evidence,expected", [(False, False), (True, True), (None, False)])
def test_engine_disposal_requires_separate_cleanup_evidence(
    monkeypatch: pytest.MonkeyPatch, evidence, expected: bool
) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class Lifecycle:
        def engine_disposal_is_safe(self):
            # A test double only; worker idle alone never establishes this.
            return evidence

    async def scenario() -> None:
        engine = Engine()
        monkeypatch.setattr(manager_main, "Settings", lambda: SimpleNamespace(log_level="INFO", database_url="unused"))
        monkeypatch.setattr(manager_main, "configure_logging", lambda _: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _: engine)
        monkeypatch.setattr(manager_main, "signal", SimpleNamespace(SIGINT=None, SIGTERM=None))

        async def manager(**_kwargs) -> None:
            return None

        monkeypatch.setattr(manager_main, "run_manager", manager)
        await manager_main.run(composition=SimpleNamespace(resource_lifecycle=Lifecycle()))
        assert engine.disposed is expected

    asyncio.run(scenario())


def test_factories_and_lifecycle_share_one_admission_owner() -> None:
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=2, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        owner = _admission(_budget(), general, deadline)
        seen = []
        drained = []

        def factory(received):
            seen.append(received)

            async def runner(context) -> None:
                await context.stop_event.wait()

            return runner

        async def readiness() -> None:
            return None

        async def drain() -> None:
            drained.append(owner)

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: factory for group in ManagerGroup},
            phase2_readiness_probe=readiness,
            outcome_owner_drain=drain,
        )
        with pytest.raises(RuntimeError, match="owning resource admission"):
            general.submit(lambda: None)
        stop = asyncio.Event()
        stop.set()
        await run_manager(database_probe=lambda: True, stop_event=stop, composition=composition)
        assert seen == [owner, owner, owner]
        assert drained == [owner]
        assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)
        assert composition.resource_lifecycle.engine_disposal_is_safe() is False

    asyncio.run(scenario())


def test_factory_failure_drains_injected_owner_before_return() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        events = []

        def broken(_owner):
            raise RuntimeError("factory failure")

        async def readiness() -> None:
            return None

        async def drain() -> None:
            events.append("drained")

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: broken for group in ManagerGroup},
            phase2_readiness_probe=readiness,
            outcome_owner_drain=drain,
        )
        with pytest.raises(RuntimeError, match="factory failure"):
            await run_manager(database_probe=lambda: True, composition=composition)
        assert events == ["drained"]
        assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)

    asyncio.run(scenario())


def test_repeated_cancellation_does_not_abandon_startup_cleanup() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()

        class Lifecycle:
            async def cleanup_before_start(self) -> None:
                started.set()
                await release.wait()
                finished.set()

        primary = RuntimeError("preflight failed")
        task = asyncio.create_task(_cleanup_before_start(Lifecycle(), primary))
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        await task
        assert finished.is_set()

    asyncio.run(scenario())
