import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest

from gpu_marketplace.common.config import Settings
from gpu_marketplace.manager import __main__ as manager_main
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager.composition import (
    ManagerCompositionError,
    ManagerRuntimeComposition,
    SharedExecutorManagerLifecycle,
)
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import (
    ALL_MANAGER_GROUPS,
    DrainOutcome,
    FatalManagerConfigurationError,
    GroupLifecycle,
    GroupRunner,
    ManagerGroup,
    ManagerGroupContext,
    ManagerRuntimeMode,
    ManagerSupervisor,
    ManagerSupervisorError,
    PHASE2_REQUIRED_MANAGER_GROUPS,
    PHASE3_MANAGER_GROUPS,
    ReportedGroupStall,
    TransientManagerDependencyError,
)


async def _wait_for_stop(context: ManagerGroupContext) -> None:
    await context.stop_event.wait()


def _with_required_groups(
    runners: dict[ManagerGroup, GroupRunner],
) -> dict[ManagerGroup, GroupRunner]:
    """Add controlled waiting peers for tests of one or two active runners."""
    complete = {group: _wait_for_stop for group in ManagerGroup}
    complete.update(runners)
    return complete


class _TestRuntimeLifecycle:
    def engine_disposal_is_safe(self) -> bool:
        # Isolated fixture: no managed DB UoWs are submitted by these runners.
        return True

    async def run(self, supervisor: ManagerSupervisor) -> None:
        await supervisor.run()

    async def cleanup_before_start(self) -> None:
        return None


def _manager_composition(
    runners: dict[ManagerGroup, GroupRunner] | None = None,
    lifecycle=None,
) -> ManagerRuntimeComposition:
    async def readiness_probe() -> None:
        return None

    return ManagerRuntimeComposition(
        isolated_test_only=True,
        group_runners=_with_required_groups(runners or {}),
        phase2_readiness_probe=readiness_probe,
        resource_lifecycle=lifecycle or _TestRuntimeLifecycle(),
    )


def test_supervisor_runs_three_groups_independently_and_drains_them() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        started = {group: asyncio.Event() for group in ManagerGroup}
        finished = {group: asyncio.Event() for group in ManagerGroup}

        def make_runner(group: ManagerGroup):
            async def runner(context: ManagerGroupContext) -> None:
                started[group].set()
                try:
                    await context.stop_event.wait()
                finally:
                    finished[group].set()

            return runner

        supervisor = ManagerSupervisor(
            runners={group: make_runner(group) for group in ManagerGroup},
            stop_event=stop_event,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await asyncio.gather(*(event.wait() for event in started.values()))

        assert supervisor.active_task_count == 3
        assert all(
            supervisor.snapshot()[group].lifecycle is GroupLifecycle.RUNNING
            for group in ManagerGroup
        )

        stop_event.set()
        await asyncio.wait_for(manager_task, timeout=2)

        assert all(event.is_set() for event in finished.values())
        assert supervisor.active_task_count == 0
        assert all(
            supervisor.snapshot()[group].lifecycle is GroupLifecycle.STOPPED
            for group in ManagerGroup
        )

    asyncio.run(scenario())


def test_slow_group_does_not_block_progress_in_an_independent_group() -> None:
    async def scenario() -> None:
        slow_waiting = asyncio.Event()
        allow_slow_to_finish = asyncio.Event()
        fast_progress = asyncio.Event()
        stop_event = asyncio.Event()

        async def slow_runner(context: ManagerGroupContext) -> None:
            slow_waiting.set()
            await allow_slow_to_finish.wait()
            await context.stop_event.wait()

        async def fast_runner(context: ManagerGroupContext) -> None:
            await slow_waiting.wait()
            context.heartbeat()
            fast_progress.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {
                    ManagerGroup.SCHEDULING_ALLOCATION: slow_runner,
                    ManagerGroup.OUTBOX_DISPATCH_RETRY: fast_runner,
                }
            ),
            stop_event=stop_event,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(fast_progress.wait(), timeout=2)

        assert slow_waiting.is_set()
        assert (
            supervisor.snapshot()[ManagerGroup.OUTBOX_DISPATCH_RETRY].progress_count
            == 1
        )
        stop_event.set()
        allow_slow_to_finish.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_fatal_group_failure_stops_peers_and_waits_for_cleanup() -> None:
    async def scenario() -> None:
        peer_stopping = {
            ManagerGroup.OUTBOX_DISPATCH_RETRY: asyncio.Event(),
            ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: asyncio.Event(),
        }
        allow_peer_cleanup = asyncio.Event()
        peer_finished = {group: asyncio.Event() for group in peer_stopping}
        trigger_failure = asyncio.Event()
        started = {group: asyncio.Event() for group in ManagerGroup}
        contexts: dict[ManagerGroup, ManagerGroupContext] = {}
        claims = dict.fromkeys(ManagerGroup, 0)

        async def failing_runner(context: ManagerGroupContext) -> None:
            contexts[context.group] = context
            claims[context.group] += int(context.claims_allowed)
            started[context.group].set()
            await trigger_failure.wait()
            raise ValueError("synthetic fatal fault")

        def make_peer_runner(group: ManagerGroup):
            async def peer_runner(context: ManagerGroupContext) -> None:
                contexts[group] = context
                claims[group] += int(context.claims_allowed)
                started[group].set()
                try:
                    await context.stop_event.wait()
                    peer_stopping[group].set()
                    await allow_peer_cleanup.wait()
                finally:
                    peer_finished[group].set()

            return peer_runner

        supervisor = ManagerSupervisor(
            runners={
                ManagerGroup.SCHEDULING_ALLOCATION: failing_runner,
                **{
                    group: make_peer_runner(group)
                    for group in peer_stopping
                },
            }
        )
        manager_task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in started.values())),
            timeout=2,
        )
        assert all(count == 1 for count in claims.values())
        assert all(context.claims_allowed for context in contexts.values())
        trigger_failure.set()
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in peer_stopping.values())),
            timeout=2,
        )
        assert all(not context.claims_allowed for context in contexts.values())
        assert not manager_task.done()
        assert not any(event.is_set() for event in peer_finished.values())
        allow_peer_cleanup.set()

        with pytest.raises(
            ManagerSupervisorError, match="all supervised tasks have stopped"
        ) as exc:
            await asyncio.wait_for(manager_task, timeout=2)

        assert exc.value.cause_type == "ValueError"
        assert all(event.is_set() for event in peer_finished.values())
        assert all(count == 1 for count in claims.values())
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "provided_groups",
    [
        (ManagerGroup.SCHEDULING_ALLOCATION,),
        (
            ManagerGroup.SCHEDULING_ALLOCATION,
            ManagerGroup.OUTBOX_DISPATCH_RETRY,
        ),
    ],
    ids=["scheduler-only", "scheduler-plus-outbox"],
)
def test_partial_required_groups_fail_before_any_runner_or_claim(
    provided_groups: tuple[ManagerGroup, ...],
) -> None:
    async def scenario() -> None:
        runner_calls: list[ManagerGroup] = []
        business_claims: list[ManagerGroup] = []

        def make_runner(group: ManagerGroup):
            async def runner(context: ManagerGroupContext) -> None:
                runner_calls.append(group)
                if context.claims_allowed:
                    business_claims.append(group)

            return runner

        supervisor = ManagerSupervisor(
            runners={group: make_runner(group) for group in provided_groups}
        )
        assert supervisor.runtime_mode is ManagerRuntimeMode.PHASE2_RUNTIME
        assert not supervisor.dependency_gate_open

        with pytest.raises(RuntimeError, match="missing required groups"):
            await supervisor.run()

        assert runner_calls == []
        assert business_claims == []
        assert supervisor.active_task_count == 0
        assert all(
            supervisor.snapshot()[group].dependency_status == "BLOCKED_BY_DEPENDENCY"
            for group in PHASE2_REQUIRED_MANAGER_GROUPS
        )
        assert all(
            supervisor.snapshot()[group].lifecycle is GroupLifecycle.NOT_CONFIGURED
            for group in PHASE3_MANAGER_GROUPS
        )

    asyncio.run(scenario())


def test_full_required_group_set_opens_gate_and_starts_all_groups() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        started = {group: asyncio.Event() for group in ManagerGroup}
        contexts: dict[ManagerGroup, ManagerGroupContext] = {}

        def make_runner(group: ManagerGroup):
            async def runner(context: ManagerGroupContext) -> None:
                contexts[group] = context
                started[group].set()
                await context.stop_event.wait()

            return runner

        supervisor = ManagerSupervisor(
            runners={group: make_runner(group) for group in ManagerGroup},
            stop_event=stop_event,
        )
        assert supervisor.runtime_mode is ManagerRuntimeMode.PHASE2_RUNTIME
        assert supervisor.dependency_gate_open
        manager_task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in started.values())),
            timeout=2,
        )

        assert all(context.claims_allowed for context in contexts.values())
        assert all(
            snapshot.dependency_status is None
            for snapshot in supervisor.snapshot().values()
        )
        stop_event.set()
        await asyncio.wait_for(manager_task, timeout=2)

    asyncio.run(scenario())


def test_unexpected_group_return_fails_fast() -> None:
    async def scenario() -> None:
        async def returned_runner(_: ManagerGroupContext) -> None:
            return

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: returned_runner}
            )
        )
        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(supervisor.run(), timeout=2)

        assert exc.value.cause_type == "UnexpectedGroupExit"
        assert supervisor.active_task_count == 0
        assert (
            supervisor.snapshot()[ManagerGroup.SCHEDULING_ALLOCATION].lifecycle
            is GroupLifecycle.STOPPED
        )

    asyncio.run(scenario())


def test_cancelled_group_during_shutdown_is_reported_as_incomplete() -> None:
    async def scenario() -> None:
        runner_started = asyncio.Event()
        stop_event = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            await context.stop_event.wait()
            raise asyncio.CancelledError()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(runner_started.wait(), timeout=2)
        stop_event.set()

        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(task, timeout=2)

        assert exc.value.cause_type == "CancelledError"
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_transient_report_degrades_but_does_not_stop_runner() -> None:
    async def scenario() -> None:
        transient_reported = asyncio.Event()
        allow_recovery = asyncio.Event()
        recovered = asyncio.Event()
        stop_event = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            context.report_transient(
                TransientManagerDependencyError("temporary backend fault")
            )
            transient_reported.set()
            await allow_recovery.wait()
            context.report_recovered()
            recovered.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.OUTBOX_DISPATCH_RETRY: runner}
            ),
            stop_event=stop_event,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(transient_reported.wait(), timeout=2)
        assert (
            supervisor.snapshot()[ManagerGroup.OUTBOX_DISPATCH_RETRY].lifecycle
            is GroupLifecycle.DEGRADED
        )
        assert supervisor.failure is None

        allow_recovery.set()
        await asyncio.wait_for(recovered.wait(), timeout=2)
        assert (
            supervisor.snapshot()[ManagerGroup.OUTBOX_DISPATCH_RETRY].lifecycle
            is GroupLifecycle.RUNNING
        )
        stop_event.set()
        await asyncio.wait_for(manager_task, timeout=2)

    asyncio.run(scenario())


def test_fatal_configuration_error_cannot_be_reported_as_transient() -> None:
    async def scenario() -> None:
        report_rejected = asyncio.Event()
        stop_event = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            try:
                context.report_transient(FatalManagerConfigurationError())
            except TypeError:
                report_rejected.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(report_rejected.wait(), timeout=2)
        assert supervisor.failure is None
        assert (
            supervisor.snapshot()[ManagerGroup.SCHEDULING_ALLOCATION].lifecycle
            is GroupLifecycle.RUNNING
        )
        stop_event.set()
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(scenario())


def test_uncaught_fatal_configuration_error_stops_manager() -> None:
    async def scenario() -> None:
        async def runner(_: ManagerGroupContext) -> None:
            raise FatalManagerConfigurationError("invalid startup configuration")

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            )
        )
        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(supervisor.run(), timeout=2)
        assert exc.value.cause_type == "FatalManagerConfigurationError"

    asyncio.run(scenario())


def test_stop_signal_prevents_runner_from_starting_another_claim() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        first_claim_started = asyncio.Event()
        claim_count = 0

        async def runner(context: ManagerGroupContext) -> None:
            nonlocal claim_count
            while context.claims_allowed:
                claim_count += 1
                first_claim_started.set()
                await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(first_claim_started.wait(), timeout=2)
        stop_event.set()
        await asyncio.wait_for(task, timeout=2)

        assert claim_count == 1

    asyncio.run(scenario())


def test_empty_scan_heartbeat_is_progress_and_stall_hook_fails_fast() -> None:
    async def scenario() -> None:
        context_ready = asyncio.Event()
        context_holder: list[ManagerGroupContext] = []

        async def runner(context: ManagerGroupContext) -> None:
            context.heartbeat()  # A completed scan with no work is still progress.
            context_holder.append(context)
            context_ready.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            )
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(context_ready.wait(), timeout=2)
        snapshot = supervisor.snapshot()[ManagerGroup.SCHEDULING_ALLOCATION]
        assert snapshot.progress_count == 1
        assert snapshot.last_progress_monotonic is not None

        context_holder[0].report_stall()
        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(task, timeout=2)
        assert exc.value.cause_type == ReportedGroupStall.__name__
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_supervisor_progress_emits_low_cardinality_group_health_metric(caplog) -> None:
    supervisor = ManagerSupervisor()
    context = ManagerGroupContext(supervisor, ManagerGroup.OUTBOX_DISPATCH_RETRY)

    with caplog.at_level(logging.INFO, logger="gpu_marketplace.manager.supervisor"):
        context.report_transient(TransientManagerDependencyError("sensitive dependency detail"))
        context.report_recovered()
        context.heartbeat()
        context.heartbeat()

    progress = [record for record in caplog.records if record.getMessage() == "manager_group_progress"]
    assert len(progress) == 2
    assert all(record.manager_group == "outbox_dispatch_retry" for record in progress)
    assert all(record.manager_lifecycle == "RUNNING" for record in progress)
    assert progress[0].progress_count == 1
    assert progress[1].progress_count == 2
    assert progress[1].progress_interval_ms >= 0
    assert not hasattr(progress[1], "job_id")
    degraded = next(record for record in caplog.records if record.getMessage() == "manager_group_degraded")
    recovered = next(record for record in caplog.records if record.getMessage() == "manager_group_recovered")
    assert degraded.manager_lifecycle == "DEGRADED"
    assert degraded.error_type == "TransientManagerDependencyError"
    assert recovered.manager_lifecycle == "RUNNING"
    assert "sensitive dependency detail" not in caplog.text


def test_missing_runners_are_blocked_and_never_reported_ready() -> None:
    stop_event = asyncio.Event()
    supervisor = ManagerSupervisor(stop_event=stop_event)
    snapshots = supervisor.snapshot()
    contexts = [ManagerGroupContext(supervisor, group) for group in ManagerGroup]

    assert set(snapshots) == ALL_MANAGER_GROUPS
    assert supervisor.runtime_mode is ManagerRuntimeMode.FOUNDATION
    assert not supervisor.dependency_gate_open
    assert all(
        snapshots[group].lifecycle is GroupLifecycle.DEGRADED
        and snapshots[group].dependency_status == "BLOCKED_BY_DEPENDENCY"
        for group in PHASE2_REQUIRED_MANAGER_GROUPS
    )
    assert all(
        snapshots[group].lifecycle is GroupLifecycle.NOT_CONFIGURED
        for group in PHASE3_MANAGER_GROUPS
    )
    assert all(not context.claims_allowed for context in contexts)
    assert sum(context.claims_allowed for context in contexts) == 0
    assert not hasattr(supervisor, "phase2_ready")
    assert supervisor.active_task_count == 0

    stop_event.set()
    asyncio.run(supervisor.run())
    assert supervisor.active_task_count == 0


def test_manager_engine_is_disposed_only_after_supervised_tasks_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        runner_started = asyncio.Event()
        runner_cleanup_started = asyncio.Event()
        release_cleanup = asyncio.Event()
        runner_finished = asyncio.Event()
        executor = BoundedExecutor(max_workers=1, max_pending=0)

        class TestLifecycle(SharedExecutorManagerLifecycle):
            def engine_disposal_is_safe(self) -> bool:
                # This fixture's runner does not use a database session.
                return runner_finished.is_set() and (
                    executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                )

        class Engine:
            def dispose(self) -> None:
                assert runner_finished.is_set()
                assert executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED

        engine = Engine()
        settings = Settings(_env_file=None)

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            try:
                await context.stop_event.wait()
            finally:
                runner_cleanup_started.set()
                await release_cleanup.wait()
                runner_finished.set()

        async def run_manager_with_test_runner(
            *,
            settings: Settings,
            database_probe,
            stop_event: asyncio.Event,
            composition: ManagerRuntimeComposition,
        ) -> None:
            task = asyncio.create_task(
                run_manager(
                    settings=settings,
                    database_probe=database_probe,
                    stop_event=stop_event,
                    composition=composition,
                )
            )
            await asyncio.wait_for(runner_started.wait(), timeout=2)
            stop_event.set()
            await asyncio.wait_for(runner_cleanup_started.wait(), timeout=2)
            assert not runner_finished.is_set()
            release_cleanup.set()
            await asyncio.wait_for(task, timeout=2)

        monkeypatch.setattr(manager_main, "Settings", lambda: settings)
        monkeypatch.setattr(manager_main, "configure_logging", lambda _level: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _url: engine)
        monkeypatch.setattr(manager_main, "database_is_ready", lambda _engine: True)
        monkeypatch.setattr(manager_main, "run_manager", run_manager_with_test_runner)
        monkeypatch.setattr(
            manager_main,
            "signal",
            SimpleNamespace(SIGINT=None, SIGTERM=None),
        )

        await manager_main.run(
            composition=_manager_composition(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner},
                TestLifecycle(executor),
            )
        )
        assert runner_finished.is_set()

    asyncio.run(scenario())


def test_entrypoint_without_real_phase2_dependencies_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    async def scenario() -> None:
        engine = Engine()
        database_probe_calls: list[bool] = []
        monkeypatch.setattr(manager_main, "Settings", lambda: Settings(_env_file=None))
        monkeypatch.setattr(manager_main, "configure_logging", lambda _level: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _url: engine)
        monkeypatch.setattr(
            manager_main,
            "database_is_ready",
            lambda _engine: database_probe_calls.append(True) or True,
        )
        monkeypatch.setattr(
            manager_main,
            "signal",
            SimpleNamespace(SIGINT=None, SIGTERM=None),
        )

        with pytest.raises(ManagerCompositionError) as raised:
            await manager_main.run()

        assert ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE.value in (
            raised.value.missing_dependencies
        )
        assert not database_probe_calls
        assert engine.disposed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "probe_outcome",
    [True, False, "raise"],
    ids=["true", "false", "exception"],
)
def test_cancelled_database_probe_preserves_cancellation_without_cleanup_attestation(
    probe_outcome: bool | str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe_started = threading.Event()
    release_probe = threading.Event()
    probe_finished = threading.Event()

    def blocking_probe(_engine) -> bool:
        probe_started.set()
        release_probe.wait()
        try:
            if probe_outcome == "raise":
                raise RuntimeError("sensitive probe detail")
            return bool(probe_outcome)
        finally:
            probe_finished.set()

    class Engine:
        disposed = False

        def dispose(self) -> None:
            assert probe_finished.is_set()
            self.disposed = True

    async def scenario() -> None:
        try:
            engine = Engine()
            settings = Settings(_env_file=None)
            monkeypatch.setattr(manager_main, "Settings", lambda: settings)
            monkeypatch.setattr(manager_main, "configure_logging", lambda _level: None)
            monkeypatch.setattr(manager_main, "create_engine", lambda _url: engine)
            monkeypatch.setattr(manager_main, "database_is_ready", blocking_probe)
            monkeypatch.setattr(
                manager_main,
                "signal",
                SimpleNamespace(SIGINT=None, SIGTERM=None),
            )

            task = asyncio.create_task(
                manager_main.run(composition=_manager_composition())
            )
            assert await asyncio.wait_for(
                asyncio.to_thread(probe_started.wait, 2), timeout=3
            )

            cancellation_delivered = asyncio.Event()
            task.cancel()
            asyncio.get_running_loop().call_soon(cancellation_delivered.set)
            await cancellation_delivered.wait()
            assert not task.done()
            assert not engine.disposed

            release_probe.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)

            assert probe_finished.is_set()
            # The isolated legacy lifecycle cannot attest the shared DB
            # ownership barriers, even though the connectivity worker ended.
            assert not engine.disposed
            assert not any(
                active.get_name() == "manager:database_connectivity-probe"
                and not active.done()
                for active in asyncio.all_tasks()
            )
        finally:
            release_probe.set()

    asyncio.run(scenario())


def test_uncancelled_database_probe_exception_is_propagated() -> None:
    def broken_probe() -> bool:
        raise RuntimeError("database readiness failure")

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match="database_connectivity"):
            await run_manager(
                settings=Settings(_env_file=None),
                database_probe=broken_probe,
                composition=_manager_composition(),
            )
        assert not any(
            active.get_name() == "manager:database_connectivity-probe"
            and not active.done()
            for active in asyncio.all_tasks()
        )

    asyncio.run(scenario())


def test_supervisor_cancellation_waits_for_runner_cleanup() -> None:
    async def scenario() -> None:
        runner_started = asyncio.Event()
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()
        runner_finished = asyncio.Event()

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            try:
                await context.stop_event.wait()
            finally:
                cleanup_started.set()
                await allow_cleanup.wait()
                runner_finished.set()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            )
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(runner_started.wait(), timeout=2)
        task.cancel()

        await asyncio.wait_for(cleanup_started.wait(), timeout=2)
        assert not task.done()
        assert not runner_finished.is_set()
        allow_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        assert runner_finished.is_set()
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


class _ControlledDrainDeadline:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.expire = asyncio.Event()
        self.budget: float | None = None

    async def __call__(self, budget: float) -> None:
        self.budget = budget
        self.started.set()
        await self.expire.wait()


def _assert_no_pending_manager_tasks() -> None:
    current = asyncio.current_task()
    pending = [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and task.get_name().startswith("manager:")
        and not task.done()
    ]
    assert pending == []


def test_bounded_drain_cooperative_runner_finishes_cleanly() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        started = asyncio.Event()
        cleanup_finished = asyncio.Event()
        contexts: list[ManagerGroupContext] = []
        timer = _ControlledDrainDeadline()

        async def runner(context: ManagerGroupContext) -> None:
            contexts.append(context)
            started.set()
            await context.stop_event.wait()
            assert not context.claims_allowed
            cleanup_finished.set()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=5.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await started.wait()
        stop_event.set()
        assert not contexts[0].claims_allowed
        await asyncio.wait_for(manager_task, timeout=1)

        assert cleanup_finished.is_set()
        assert supervisor.drain_outcome.value == "CLEAN"
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_bounded_drain_timeout_retains_runner_until_late_success() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        started = asyncio.Event()
        release = asyncio.Event()
        contexts: list[ManagerGroupContext] = []
        timer = _ControlledDrainDeadline()

        async def uncooperative_runner(context: ManagerGroupContext) -> None:
            contexts.append(context)
            started.set()
            await release.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: uncooperative_runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=2.5,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await started.wait()
        stop_event.set()
        await timer.started.wait()
        assert timer.budget == 2.5
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE

        assert supervisor.drain_outcome.value == "INCOMPLETE"
        assert not supervisor.cleanup_complete
        assert supervisor.active_task_count == 1
        assert supervisor.snapshot()[
            ManagerGroup.SCHEDULING_ALLOCATION
        ].lifecycle is not GroupLifecycle.STOPPED
        assert not supervisor._tasks[ManagerGroup.SCHEDULING_ALLOCATION].done()
        assert not manager_task.done()
        stop_event.clear()
        assert not contexts[0].claims_allowed
        assert supervisor.shutdown_started
        _assert_only_owned_manager_tasks(supervisor)

        release.set()
        with pytest.raises(RuntimeError, match="drain observation budget expired"):
            await asyncio.wait_for(manager_task, timeout=1)

        assert supervisor.drain_outcome.value == "INCOMPLETE"
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0
        assert supervisor.snapshot()[
            ManagerGroup.SCHEDULING_ALLOCATION
        ].lifecycle is GroupLifecycle.STOPPED
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_late_runner_exception_preserves_fatal_error_after_timeout() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        started = asyncio.Event()
        release = asyncio.Event()
        timer = _ControlledDrainDeadline()

        async def late_failing_runner(context: ManagerGroupContext) -> None:
            started.set()
            await release.wait()
            raise ValueError("sensitive database detail")

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: late_failing_runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=1.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await started.wait()
        stop_event.set()
        await timer.started.wait()
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        assert not supervisor.cleanup_complete

        release.set()
        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(manager_task, timeout=1)

        assert exc.value.cause_type == "ValueError"
        assert "sensitive database detail" not in str(exc.value)
        assert supervisor.drain_outcome.value == "INCOMPLETE"
        assert supervisor.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_repeated_cancel_keeps_drain_owner_and_preserves_cancelled_error() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        cleanup_count = 0
        timer = _ControlledDrainDeadline()

        async def uncooperative_runner(context: ManagerGroupContext) -> None:
            nonlocal cleanup_count
            started.set()
            try:
                await release.wait()
            finally:
                cleanup_count += 1

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: uncooperative_runner}
            ),
            drain_budget_seconds=3.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await started.wait()
        manager_task.cancel()
        await timer.started.wait()
        drain_task = supervisor._drain_task
        assert drain_task is not None
        assert supervisor._start_drain() is drain_task
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        assert not manager_task.done()
        assert not supervisor.cleanup_complete

        manager_task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(manager_task, timeout=1)

        assert supervisor._drain_task is drain_task
        assert drain_task.done()
        assert cleanup_count == 1
        assert supervisor.drain_outcome.value == "INCOMPLETE"
        assert supervisor.cleanup_complete
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "budget",
    [0.0, -1.0, float("nan"), float("inf"), float("-inf")],
)
def test_bounded_drain_rejects_non_positive_or_non_finite_budgets(
    budget: float,
) -> None:
    with pytest.raises(ValueError):
        ManagerSupervisor(drain_budget_seconds=budget)


def test_bounded_drain_waiter_requires_an_explicit_budget() -> None:
    with pytest.raises(ValueError):
        ManagerSupervisor(drain_deadline_waiter=_ControlledDrainDeadline())


def test_foundation_mode_legacy_callers_remain_unbounded_and_compatible() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        stop_event.set()
        supervisor = ManagerSupervisor(stop_event=stop_event)

        await supervisor.run()

        assert supervisor.runtime_mode is ManagerRuntimeMode.FOUNDATION
        assert supervisor.drain_outcome.value == "CLEAN"
        assert supervisor.cleanup_complete
        assert all(
            snapshot.lifecycle is GroupLifecycle.STOPPED
            for snapshot in supervisor.snapshot().values()
        )
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def _assert_only_owned_manager_tasks(supervisor: ManagerSupervisor) -> None:
    owned = set(supervisor._tasks.values())
    if supervisor._drain_task is not None:
        owned.add(supervisor._drain_task)
    if supervisor._drain_deadline_task is not None:
        owned.add(supervisor._drain_deadline_task)
    current = asyncio.current_task()
    pending = [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and task.get_name().startswith("manager:")
        and not task.done()
    ]
    assert all(task in owned for task in pending)


def test_drain_observer_started_before_clean_drain_returns_clean() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        runner_started = asyncio.Event()
        observer_started = asyncio.Event()
        timer = _ControlledDrainDeadline()

        async def runner(context: ManagerGroupContext) -> None:
            runner_started.set()
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=4.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await runner_started.wait()

        async def observe() -> DrainOutcome:
            observer_started.set()
            return await supervisor.wait_for_drain_timeout()

        observer_task = asyncio.create_task(observe(), name="test:drain-observer")
        await observer_started.wait()
        stop_event.set()
        await asyncio.wait_for(manager_task, timeout=1)
        try:
            outcome = await asyncio.wait_for(observer_task, timeout=1)
        except asyncio.TimeoutError:
            observer_task.cancel()
            await asyncio.gather(observer_task, return_exceptions=True)
            raise AssertionError("clean drain left its observer waiting")

        assert outcome is DrainOutcome.CLEAN
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_recovered_report_cannot_reopen_shutdown_runner() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        runner_started = asyncio.Event()
        release_runner = asyncio.Event()
        context_holder: list[ManagerGroupContext] = []
        timer = _ControlledDrainDeadline()

        async def runner(context: ManagerGroupContext) -> None:
            context_holder.append(context)
            runner_started.set()
            await release_runner.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=4.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await runner_started.wait()
        stop_event.set()
        await timer.started.wait()
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        stop_event.clear()
        context_holder[0].report_recovered()
        lifecycle_during_shutdown = supervisor.snapshot()[
            ManagerGroup.SCHEDULING_ALLOCATION
        ].lifecycle
        claims_after_clear = context_holder[0].claims_allowed
        release_runner.set()
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(manager_task, timeout=1)

        assert lifecycle_during_shutdown is GroupLifecycle.STOPPING
        assert not claims_after_clear
        assert supervisor.shutdown_started
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_transient_report_does_not_regress_stopping_lifecycle() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        runner_started = asyncio.Event()
        release_runner = asyncio.Event()
        context_holder: list[ManagerGroupContext] = []
        timer = _ControlledDrainDeadline()

        async def runner(context: ManagerGroupContext) -> None:
            context_holder.append(context)
            runner_started.set()
            await release_runner.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=4.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await runner_started.wait()
        stop_event.set()
        await timer.started.wait()
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        stop_event.clear()
        context_holder[0].report_transient(TransientManagerDependencyError())
        lifecycle_during_shutdown = supervisor.snapshot()[
            ManagerGroup.SCHEDULING_ALLOCATION
        ].lifecycle
        release_runner.set()
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(manager_task, timeout=1)

        assert lifecycle_during_shutdown is GroupLifecycle.STOPPING
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())


def test_late_fatal_report_preserves_stopping_lifecycle_and_original_error() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        runner_started = asyncio.Event()
        release_runner = asyncio.Event()
        context_holder: list[ManagerGroupContext] = []
        timer = _ControlledDrainDeadline()
        fatal = ValueError("late fatal detail")

        async def runner(context: ManagerGroupContext) -> None:
            context_holder.append(context)
            runner_started.set()
            await release_runner.wait()

        supervisor = ManagerSupervisor(
            runners=_with_required_groups(
                {ManagerGroup.SCHEDULING_ALLOCATION: runner}
            ),
            stop_event=stop_event,
            drain_budget_seconds=4.0,
            drain_deadline_waiter=timer,
        )
        manager_task = asyncio.create_task(supervisor.run())
        await runner_started.wait()
        stop_event.set()
        await timer.started.wait()
        timer.expire.set()
        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        stop_event.clear()
        supervisor._record_failure(ManagerGroup.SCHEDULING_ALLOCATION, fatal)
        lifecycle_during_shutdown = supervisor.snapshot()[
            ManagerGroup.SCHEDULING_ALLOCATION
        ].lifecycle
        failure = supervisor.failure
        release_runner.set()
        with pytest.raises(ManagerSupervisorError) as exc:
            await asyncio.wait_for(manager_task, timeout=1)

        assert lifecycle_during_shutdown is GroupLifecycle.STOPPING
        assert failure == (ManagerGroup.SCHEDULING_ALLOCATION, fatal)
        assert exc.value.cause_type == "ValueError"
        assert "late fatal detail" not in str(exc.value)
        _assert_no_pending_manager_tasks()

    asyncio.run(scenario())
