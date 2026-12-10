import asyncio

import pytest

from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager.composition import (
    ManagerCompositionError,
    ManagerRuntimeComposition,
    SharedExecutorManagerLifecycle,
)
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerGroupContext


async def _successful_probe() -> None:
    return None


class RecordingLifecycle:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def run(self, supervisor) -> None:
        self.events.append("lifecycle-run")
        await supervisor.run()

    async def cleanup_before_start(self) -> None:
        self.events.append("lifecycle-cleanup")


def _runner_map(started: list[ManagerGroup] | None = None):
    async def runner(context: ManagerGroupContext) -> None:
        if started is not None:
            started.append(context.group)
        await context.stop_event.wait()

    return {group: runner for group in ManagerGroup}


def _composition(
    *,
    events: list[str],
    group_runners=None,
    readiness_probe=_successful_probe,
    lifecycle=None,
) -> ManagerRuntimeComposition:
    return ManagerRuntimeComposition(
        isolated_test_only=True,
        group_runners=_runner_map() if group_runners is None else group_runners,
        phase2_readiness_probe=readiness_probe,
        resource_lifecycle=lifecycle or RecordingLifecycle(events),
    )


@pytest.mark.parametrize(
    "missing_group", list(ManagerGroup), ids=lambda group: group.value
)
def test_missing_required_group_refuses_start_and_cleans_partial_resources(
    missing_group: ManagerGroup,
) -> None:
    async def scenario() -> None:
        events: list[str] = []
        started: list[ManagerGroup] = []
        runners = _runner_map(started)
        del runners[missing_group]
        database_calls: list[bool] = []
        readiness_calls: list[bool] = []
        composition = _composition(
            events=events,
            group_runners=runners,
            readiness_probe=lambda: readiness_calls.append(True),
        )

        with pytest.raises(ManagerCompositionError) as raised:
            await run_manager(
                database_probe=lambda: database_calls.append(True) or True,
                composition=composition,
            )

        assert missing_group.value in raised.value.missing_dependencies
        assert database_calls == []
        assert readiness_calls == []
        assert started == []
        assert events == ["lifecycle-cleanup"]

    asyncio.run(scenario())


def test_missing_phase2_readiness_probe_refuses_before_phase1_database_probe() -> None:
    async def scenario() -> None:
        events: list[str] = []
        database_calls: list[bool] = []
        composition = _composition(events=events, readiness_probe=None)

        with pytest.raises(ManagerCompositionError) as raised:
            await run_manager(
                database_probe=lambda: database_calls.append(True) or True,
                composition=composition,
            )

        assert "phase2_readiness_probe" in raised.value.missing_dependencies
        assert database_calls == []
        assert events == ["lifecycle-cleanup"]

    asyncio.run(scenario())


def test_phase2_readiness_failure_starts_no_groups_and_redacts_probe_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        events: list[str] = []
        started: list[ManagerGroup] = []
        runners = _runner_map(started)
        secret = (
            "dsn=postgresql+psycopg://gpm_manager_app:sentinel-secret@db/private"
        )

        async def failing_probe() -> None:
            raise RuntimeError(secret)

        with pytest.raises(RuntimeError) as raised:
            await run_manager(
                database_probe=lambda: events.append("phase1-db") or True,
                composition=_composition(
                    events=events,
                    group_runners=runners,
                    readiness_probe=failing_probe,
                ),
            )

        assert "sentinel-secret" not in str(raised.value)
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None
        assert secret not in caplog.text
        assert started == []
        assert events == ["phase1-db", "lifecycle-cleanup"]
        assert "manager_phase2_ready" not in caplog.text

    asyncio.run(scenario())


def test_boolean_test_probe_cannot_satisfy_phase2_readiness() -> None:
    async def scenario() -> None:
        events: list[str] = []
        started: list[ManagerGroup] = []
        runners = _runner_map(started)

        async def boolean_probe() -> bool:
            return True

        with pytest.raises(RuntimeError, match="phase2_schema_acl_guard"):
            await run_manager(
                database_probe=lambda: True,
                composition=_composition(
                    events=events,
                    group_runners=runners,
                    readiness_probe=boolean_probe,
                ),
            )

        assert started == []
        assert events == ["lifecycle-cleanup"]

    asyncio.run(scenario())


def test_preflight_order_and_stop_signal_prevent_new_group_work() -> None:
    async def scenario() -> None:
        events: list[str] = []
        stop_event = asyncio.Event()

        async def resource_run(supervisor) -> None:
            events.append("lifecycle-run")
            await supervisor.run()

        async def readiness_probe() -> None:
            events.append("phase2-contract")

        class Lifecycle:
            async def run(self, supervisor) -> None:
                await resource_run(supervisor)

            async def cleanup_before_start(self) -> None:
                events.append("lifecycle-cleanup")

        stop_event.set()
        await run_manager(
            database_probe=lambda: events.append("phase1-db") or True,
            stop_event=stop_event,
            composition=_composition(
                events=events,
                readiness_probe=readiness_probe,
                lifecycle=Lifecycle(),
            ),
        )

        assert events == ["phase1-db", "phase2-contract", "lifecycle-run"]

    asyncio.run(scenario())


def test_cancellation_waits_for_startup_probe_before_resource_cleanup() -> None:
    async def scenario() -> None:
        probe_started = asyncio.Event()
        release_probe = asyncio.Event()
        probe_finished = asyncio.Event()
        cleanup_finished = asyncio.Event()

        async def blocking_probe() -> None:
            probe_started.set()
            await release_probe.wait()
            probe_finished.set()

        class Lifecycle:
            async def run(self, supervisor) -> None:
                await supervisor.run()

            async def cleanup_before_start(self) -> None:
                assert probe_finished.is_set()
                cleanup_finished.set()

        try:
            task = asyncio.create_task(
                run_manager(
                    database_probe=lambda: True,
                    composition=_composition(
                        events=[],
                        readiness_probe=blocking_probe,
                        lifecycle=Lifecycle(),
                    ),
                )
            )
            await asyncio.wait_for(probe_started.wait(), timeout=2)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert not cleanup_finished.is_set()
            release_probe.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
            assert probe_finished.is_set()
            assert cleanup_finished.is_set()
        finally:
            release_probe.set()

    asyncio.run(scenario())


def test_shared_executor_lifecycle_closes_injected_agent_b_resource() -> None:
    executor = BoundedExecutor(max_workers=1, max_pending=0)

    async def scenario() -> None:
        await SharedExecutorManagerLifecycle(executor).cleanup_before_start()
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED

    asyncio.run(scenario())


def test_incomplete_composition_cleans_shared_executor_before_raising() -> None:
    executor = BoundedExecutor(max_workers=1, max_pending=0)
    runners = _runner_map()
    composition = ManagerRuntimeComposition(
        isolated_test_only=True,
        group_runners={
            group: runner
            for group, runner in runners.items()
            if group is not ManagerGroup.OUTBOX_DISPATCH_RETRY
        },
        phase2_readiness_probe=_successful_probe,
        resource_lifecycle=SharedExecutorManagerLifecycle(executor),
    )

    async def scenario() -> None:
        with pytest.raises(ManagerCompositionError):
            await run_manager(database_probe=lambda: True, composition=composition)
        assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED

    asyncio.run(scenario())
