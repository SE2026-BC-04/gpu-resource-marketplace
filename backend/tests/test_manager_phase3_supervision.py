"""Isolated A-SUP contract tests on the existing Manager lifecycle owners."""

from __future__ import annotations

import asyncio
import threading
from uuid import uuid4

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorAdmissionOwnedError,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.composition import (
    AdmissionManagerComposition,
    ManagerCompositionError,
)
from gpu_marketplace.manager.allocation_ports import (
    CommitOutcomeUnknown as AllocationCommitOutcomeUnknown,
)
from gpu_marketplace.manager.executor_lifecycle import (
    SupervisorExecutorLifecycle,
)
from gpu_marketplace.manager.resource_admission import (
    PHASE2_MANAGER_RESOURCE_LANES,
    PHASE3_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceCapacityError,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import (
    ALL_MANAGER_GROUPS,
    PHASE2_REQUIRED_MANAGER_GROUPS,
    PHASE3_MANAGER_GROUPS,
    DrainOutcome,
    GroupLifecycle,
    ManagerGroupContext,
    ManagerDrainIncompleteError,
    ManagerSupervisor,
    ManagerSupervisorError,
    FatalManagerConfigurationError,
    Phase3ManagerGroup,
    TransientManagerDependencyError,
)


def _vector(db: int = 1) -> ManagerResourceVector:
    return ManagerResourceVector(1, db, 1)


def _admission(*, phase3: bool) -> tuple[
    ManagerResourceAdmission, dict[object, BoundedExecutor]
]:
    reservations = {
        lane: _vector()
        for lane in PHASE2_MANAGER_RESOURCE_LANES
    }
    executors = {
        ManagerResourceLane.SCHEDULER: BoundedExecutor(max_workers=1, max_pending=0),
        ManagerResourceLane.OUTBOX: BoundedExecutor(max_workers=1, max_pending=0),
        ManagerResourceLane.FINALIZATION_CANDIDATE: BoundedExecutor(max_workers=1, max_pending=0),
        ManagerResourceLane.FINALIZATION_DEADLINE: BoundedExecutor(max_workers=1, max_pending=0),
    }
    if phase3:
        reservations.update({lane: _vector() for lane in PHASE3_MANAGER_RESOURCE_LANES})
        executors.update(
            {
                lane: BoundedExecutor(max_workers=1, max_pending=0)
                for lane in PHASE3_MANAGER_RESOURCE_LANES
            }
        )
    admission = ManagerResourceAdmission(
        ManagerResourceBudget(
            capacity=ManagerResourceVector(
                len(reservations), len(reservations), len(reservations)
            ),
            reservations=reservations,
        ),
        lane_executors=executors,
    )
    return admission, executors


async def _wait_stop(context: ManagerGroupContext) -> None:
    await context.stop_event.wait()


async def _close_test_admission(
    admission: ManagerResourceAdmission, executors: dict[object, BoundedExecutor]
) -> None:
    admission.close_admission()
    await admission.drain()
    for executor in dict.fromkeys(executors.values()):
        await executor.shutdown()


def _composition(
    admission: ManagerResourceAdmission,
    *,
    on_outcome,
    outcome_owner_drain,
    phase3_factories=None,
) -> AdmissionManagerComposition:
    phase2_factories = {
        group: (lambda _resources: _wait_stop)
        for group in PHASE2_REQUIRED_MANAGER_GROUPS
    }
    return AdmissionManagerComposition(
        admission=admission,
        runner_factories=phase2_factories,
        phase3_runner_factories=phase3_factories,
        phase3_drain_budget_seconds=(5 if phase3_factories is not None else None),
        phase2_readiness_operation=lambda _report: None,
        outcome_owner_drain=outcome_owner_drain,
        on_outcome=on_outcome,
        candidate_observation_seconds=1,
        deadline_observation_seconds=1,
    )


def _phase3_factories(runners=None):
    supplied = runners or {group: _wait_stop for group in PHASE3_MANAGER_GROUPS}
    return {group: (lambda _resources, run=runner: run) for group, runner in supplied.items()}


def test_phase2_default_marks_future_groups_not_configured() -> None:
    supervisor = ManagerSupervisor(
        runners={group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
    )

    assert supervisor.required_groups == PHASE2_REQUIRED_MANAGER_GROUPS
    assert set(supervisor.snapshot()) == ALL_MANAGER_GROUPS
    assert all(
        supervisor.snapshot()[group].lifecycle is GroupLifecycle.NOT_CONFIGURED
        for group in PHASE3_MANAGER_GROUPS
    )


def test_direct_supervisor_requires_complete_explicit_phase3_opt_in() -> None:
    phase2_runners = {
        group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS
    }
    partial_phase3_runners = {
        **phase2_runners,
        Phase3ManagerGroup.RELAYER: _wait_stop,
    }
    complete_phase3_runners = {
        **phase2_runners,
        **{group: _wait_stop for group in PHASE3_MANAGER_GROUPS},
    }

    with pytest.raises(ValueError, match="explicit complete Phase 3 opt-in"):
        ManagerSupervisor(runners=partial_phase3_runners)

    with pytest.raises(ValueError, match="explicit complete Phase 3 opt-in"):
        ManagerSupervisor(runners=complete_phase3_runners)

    with pytest.raises(ValueError, match="complete Phase 3 required group set"):
        ManagerSupervisor(
            runners=complete_phase3_runners,
            required_groups=(
                PHASE2_REQUIRED_MANAGER_GROUPS
                | {Phase3ManagerGroup.RELAYER, Phase3ManagerGroup.INDEXER}
            ),
        )

    partial_configured_runners = {
        **phase2_runners,
        Phase3ManagerGroup.RELAYER: _wait_stop,
        Phase3ManagerGroup.INDEXER: _wait_stop,
    }
    with pytest.raises(ValueError, match="complete Phase 3 runner set"):
        ManagerSupervisor(
            runners=partial_configured_runners,
            required_groups=ALL_MANAGER_GROUPS,
        )

    enabled = ManagerSupervisor(
        runners=complete_phase3_runners,
        required_groups=ALL_MANAGER_GROUPS,
    )
    assert enabled.required_groups == ALL_MANAGER_GROUPS
    assert enabled.configured_groups == ALL_MANAGER_GROUPS


def test_phase2_composition_rejects_phase3_resource_lanes_without_phase3_groups() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        factory_calls: list[str] = []
        composition = _composition(
            admission,
            on_outcome=lambda _completion: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
        )
        composition._runner_factories = {
            group: lambda _resources, current=group: (
                factory_calls.append(current.value) or _wait_stop
            )
            for group in PHASE2_REQUIRED_MANAGER_GROUPS
        }

        with pytest.raises(ManagerCompositionError) as raised:
            await run_manager(composition=composition)

        assert "phase3_resource_lanes" in raised.value.invalid_dependencies
        assert factory_calls == []
        assert composition.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

    asyncio.run(scenario())


def test_each_phase3_lane_requires_its_own_physical_executor() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        wrong_mapping = dict(executors)
        wrong_mapping[Phase3ResourceLane.INDEXER] = executors[
            Phase3ResourceLane.RELAYER
        ]

        with pytest.raises(ValueError, match="requires a distinct bounded executor"):
            ManagerResourceAdmission(admission._budget, lane_executors=wrong_mapping)

        await _close_test_admission(admission, executors)

    asyncio.run(scenario())

def test_phase3_composition_requires_all_groups_and_lanes_before_factories() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        factory_calls: list[str] = []

        partial = {
            Phase3ManagerGroup.RELAYER: lambda _resources: (
                factory_calls.append("relayer") or _wait_stop
            )
        }
        composition = _composition(
            admission,
            on_outcome=lambda _completion: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            phase3_factories=partial,
        )
        with pytest.raises(ManagerCompositionError) as raised:
            await run_manager(composition=composition)

        assert any("phase3_indexer" in item for item in raised.value.missing_dependencies)
        assert factory_calls == []
        assert composition.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

        phase2_admission, phase2_executors = _admission(phase3=False)
        invoked: list[Phase3ManagerGroup] = []
        full_factories = {
            group: lambda _resources, current=group: (
                invoked.append(current) or _wait_stop
            )
            for group in PHASE3_MANAGER_GROUPS
        }
        without_phase3_lanes = _composition(
            phase2_admission,
            on_outcome=lambda _completion: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            phase3_factories=full_factories,
        )
        with pytest.raises(ManagerCompositionError) as missing_lanes:
            await run_manager(composition=without_phase3_lanes)
        assert "phase3_resource_lanes" in missing_lanes.value.missing_dependencies
        assert invoked == []
        assert without_phase3_lanes.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in phase2_executors.values()
        )

        no_budget_admission, no_budget_executors = _admission(phase3=True)
        no_budget_calls: list[Phase3ManagerGroup] = []
        no_budget = AdmissionManagerComposition(
            admission=no_budget_admission,
            runner_factories={
                group: (lambda _resources: _wait_stop)
                for group in PHASE2_REQUIRED_MANAGER_GROUPS
            },
            phase3_runner_factories={
                group: lambda _resources, current=group: (
                    no_budget_calls.append(current) or _wait_stop
                )
                for group in PHASE3_MANAGER_GROUPS
            },
            phase2_readiness_operation=lambda _report: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            on_outcome=lambda _completion: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        with pytest.raises(ManagerCompositionError) as missing_budget:
            await run_manager(composition=no_budget)
        assert "phase3_drain_budget_seconds" in missing_budget.value.missing_dependencies
        assert no_budget_calls == []
        assert no_budget.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in no_budget_executors.values()
        )

    asyncio.run(scenario())


def test_phase3_factory_failure_cleans_shared_resources_before_start() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        calls: list[str] = []

        def broken_factory(_resources):
            calls.append("construction-started")
            raise RuntimeError("synthetic factory failure")

        factories = _phase3_factories()
        factories[Phase3ManagerGroup.INDEXER] = broken_factory
        composition = _composition(
            admission,
            on_outcome=lambda _completion: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            phase3_factories=factories,
        )

        with pytest.raises(RuntimeError, match="synthetic factory failure"):
            await run_manager(composition=composition)

        assert calls == ["construction-started"]
        assert composition.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

    asyncio.run(scenario())


def test_phase3_startup_runs_readiness_before_groups_and_drains_after_stop() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        stop_event = asyncio.Event()
        readiness_finished = asyncio.Event()
        all_started = asyncio.Event()
        started: set[Phase3ManagerGroup] = set()
        stopped: set[Phase3ManagerGroup] = set()
        order: list[str] = []

        def readiness(report_sink) -> None:
            report_sink(
                UowCleanupReport(
                    CleanupDisposition.CLEAN,
                    frozenset(
                        {
                            CleanupEvidence.SESSION_CLOSED,
                            CleanupEvidence.CHECKOUT_ENDED,
                        }
                    ),
                )
            )
            order.append("readiness-complete")
            readiness_finished.set()

        def factories():
            result = {}
            for group in PHASE3_MANAGER_GROUPS:
                async def runner(context, current=group) -> None:
                    assert readiness_finished.is_set()
                    started.add(current)
                    order.append(f"started:{current.value}")
                    if started == PHASE3_MANAGER_GROUPS:
                        all_started.set()
                    await context.stop_event.wait()
                    stopped.add(current)
                    order.append(f"stopped:{current.value}")

                result[group] = lambda _resources, run=runner: run
            return result

        async def owner_drain() -> None:
            order.append("owner-drain")
            assert stopped == PHASE3_MANAGER_GROUPS
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
                for executor in executors.values()
            )

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={
                group: (lambda _resources: _wait_stop)
                for group in PHASE2_REQUIRED_MANAGER_GROUPS
            },
            phase3_runner_factories=factories(),
            phase3_drain_budget_seconds=5,
            phase2_readiness_operation=readiness,
            outcome_owner_drain=owner_drain,
            on_outcome=lambda _completion: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )

        task = asyncio.create_task(
            run_manager(composition=composition, stop_event=stop_event)
        )
        await asyncio.wait_for(readiness_finished.wait(), timeout=2)
        await asyncio.wait_for(all_started.wait(), timeout=2)
        assert all(
            order.index("readiness-complete") < order.index(f"started:{group.value}")
            for group in PHASE3_MANAGER_GROUPS
        )
        stop_event.set()
        await asyncio.wait_for(task, timeout=2)

        assert stopped == PHASE3_MANAGER_GROUPS
        assert order.index("owner-drain") > max(
            order.index(f"stopped:{group.value}") for group in PHASE3_MANAGER_GROUPS
        )
        assert composition.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

    asyncio.run(scenario())


def test_transient_phase3_failure_isolated_from_peer_runner_progress() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        transient_reported = asyncio.Event()
        indexer_progress = asyncio.Event()

        async def relayer(context: ManagerGroupContext) -> None:
            context.report_transient(TransientManagerDependencyError("RPC unavailable"))
            context.heartbeat()
            transient_reported.set()
            await context.stop_event.wait()

        async def indexer(context: ManagerGroupContext) -> None:
            context.heartbeat()
            indexer_progress.set()
            await context.stop_event.wait()

        runners = {group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
        runners.update(
            {
                Phase3ManagerGroup.RELAYER: relayer,
                Phase3ManagerGroup.INDEXER: indexer,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: _wait_stop,
            }
        )
        supervisor = ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=ALL_MANAGER_GROUPS,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(transient_reported.wait(), indexer_progress.wait()),
            timeout=2,
        )

        snapshot = supervisor.snapshot()
        assert snapshot[Phase3ManagerGroup.RELAYER].lifecycle is GroupLifecycle.DEGRADED
        assert snapshot[Phase3ManagerGroup.INDEXER].lifecycle is GroupLifecycle.RUNNING
        assert snapshot[Phase3ManagerGroup.INDEXER].progress_count == 1
        assert supervisor.active_task_count == len(ALL_MANAGER_GROUPS)

        stop_event.set()
        await asyncio.wait_for(task, timeout=2)
        assert supervisor.drain_outcome is DrainOutcome.CLEAN
        assert supervisor.cleanup_complete

    asyncio.run(scenario())


def test_fatal_phase3_runner_failure_stops_peers_and_waits_for_drain() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        relayer_started = asyncio.Event()
        indexer_started = asyncio.Event()
        indexer_draining = asyncio.Event()
        release_indexer = asyncio.Event()
        trigger_failure = asyncio.Event()
        secret = "private rpc credential"
        contexts = {}

        async def relayer(context: ManagerGroupContext) -> None:
            contexts[context.group] = context
            relayer_started.set()
            await trigger_failure.wait()
            raise ValueError(secret)

        async def indexer(context: ManagerGroupContext) -> None:
            contexts[context.group] = context
            indexer_started.set()
            await context.stop_event.wait()
            indexer_draining.set()
            await release_indexer.wait()

        runners = {group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
        runners.update(
            {
                Phase3ManagerGroup.RELAYER: relayer,
                Phase3ManagerGroup.INDEXER: indexer,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: _wait_stop,
            }
        )
        supervisor = ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=ALL_MANAGER_GROUPS,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(relayer_started.wait(), indexer_started.wait()),
            timeout=2,
        )
        trigger_failure.set()
        await asyncio.wait_for(indexer_draining.wait(), timeout=2)
        assert not task.done()
        assert not contexts[Phase3ManagerGroup.RELAYER].claims_allowed
        assert not contexts[Phase3ManagerGroup.INDEXER].claims_allowed

        release_indexer.set()
        with pytest.raises(ManagerSupervisorError) as raised:
            await task
        assert "private rpc credential" not in str(raised.value)
        assert supervisor.failure[0] is Phase3ManagerGroup.RELAYER
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_phase3_lanes_are_bounded_isolated_and_keep_cancelled_worker_owned() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        completions = []
        ordering = []
        relayer_completion = asyncio.Event()
        stop_event = asyncio.Event()
        def deliver(completion):
            completions.append(completion)
            ordering.append("outcome")
            if completion.operation.lane is Phase3ResourceLane.RELAYER:
                relayer_completion.set()

        async def owner_drain():
            ordering.append("owner-drain")
            assert admission.snapshot().lifecycle.value == "accepting"
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.ACCEPTING
                for executor in executors.values()
            )

        composition = _composition(
            admission,
            on_outcome=deliver,
            outcome_owner_drain=owner_drain,
            phase3_factories=_phase3_factories(),
        )
        supervisor = composition.build_supervisor(stop_event=stop_event)
        lifecycle_task = asyncio.create_task(
            composition.resource_lifecycle.run(supervisor)
        )
        worker_started = threading.Event()
        release_worker = threading.Event()
        loop = asyncio.get_running_loop()

        def blocking_rpc() -> str:
            loop.call_soon_threadsafe(worker_started.set)
            if not release_worker.wait(timeout=5):
                raise TimeoutError("test worker release timed out")
            return "late-rpc-result"

        try:
            with pytest.raises(ValueError, match="requires an owner_identity"):
                composition.resources.submit_phase3_non_db(
                    Phase3ManagerGroup.RELAYER,
                    ManagerResourceVector(1, 0, 1),
                    lambda: "missing-owner",
                )

            relayer_handle = composition.resources.submit_phase3_non_db(
                Phase3ManagerGroup.RELAYER,
                ManagerResourceVector(1, 0, 1),
                blocking_rpc,
                owner_identity="relayer-action-17",
            )
            assert await asyncio.wait_for(asyncio.to_thread(worker_started.wait, 3), timeout=4)
            with pytest.raises(ManagerResourceCapacityError) as saturated:
                composition.resources.submit_phase3_non_db(
                    Phase3ManagerGroup.RELAYER,
                    ManagerResourceVector(1, 0, 1),
                    lambda: "must-not-run",
                    owner_identity="relayer-action-18",
                )
            assert saturated.value.lane is Phase3ResourceLane.RELAYER

            with pytest.raises(ExecutorAdmissionOwnedError):
                executors[Phase3ResourceLane.RELAYER].submit(lambda: None)

            indexer_handle = composition.resources.submit_phase3_non_db(
                Phase3ManagerGroup.INDEXER,
                ManagerResourceVector(1, 0, 1),
                lambda: "indexer-progress",
                owner_identity="indexer-cursor-5",
            )
            assert await asyncio.wait_for(indexer_handle.wait(), timeout=2) == "indexer-progress"

            cancelled_waiter = asyncio.create_task(relayer_handle.wait())
            await asyncio.sleep(0)
            cancelled_waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled_waiter
            assert admission.snapshot().by_lane[Phase3ResourceLane.RELAYER] == ManagerResourceVector(1, 0, 1)

            release_worker.set()
            await asyncio.wait_for(relayer_completion.wait(), timeout=3)
            assert len(completions) == 2
            relayer_outcome = next(
                completion
                for completion in completions
                if completion.operation.lane is Phase3ResourceLane.RELAYER
            )
            assert relayer_outcome.operation.owner_identity == "relayer-action-17"
            assert relayer_outcome.outcome.value == "late-rpc-result"
            assert executors[Phase3ResourceLane.RELAYER].snapshot().cancelled_callers == 1

            stop_event.set()
            await lifecycle_task
            assert len(ordering) == 3
            assert ordering[-1] == "owner-drain"
            assert ordering.count("outcome") == 2
            assert composition.resource_lifecycle.engine_disposal_is_safe()
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                for executor in executors.values()
            )
        finally:
            release_worker.set()
            if not lifecycle_task.done():
                stop_event.set()
                await lifecycle_task

    asyncio.run(scenario())


def test_one_indexer_group_tracks_stream_health_independently_and_drains_all_children() -> None:
    from gpu_marketplace.manager.phase3_cycle_runtime import (
        create_phase3_cycle_group_runner,
    )

    async def scenario() -> None:
        stop_event = asyncio.Event()
        stream_faulted = asyncio.Event()
        allow_stream_recovery = asyncio.Event()
        healthy_stream_progress = asyncio.Event()
        stream_recovered = asyncio.Event()
        stopped_streams: set[str] = set()

        async def gpu_registry(context: ManagerGroupContext) -> None:
            attempts = 0

            async def cycle() -> None:
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise TransientManagerDependencyError("provider read unavailable")

            async def wait_before_retry(_stop_event: asyncio.Event) -> bool:
                stream_faulted.set()
                await allow_stream_recovery.wait()
                return False

            async def wait_after_cycle(current_stop_event: asyncio.Event) -> bool:
                stream_recovered.set()
                await current_stop_event.wait()
                return True

            runner = create_phase3_cycle_group_runner(
                group=Phase3ManagerGroup.INDEXER,
                cycle=cycle,
                max_attempts_per_cycle=2,
                wait_before_retry=wait_before_retry,
                wait_after_cycle=wait_after_cycle,
            )
            try:
                await runner(context)
            finally:
                stopped_streams.add(context.stream_identity)

        async def job_escrow(context: ManagerGroupContext) -> None:
            context.heartbeat()
            healthy_stream_progress.set()
            try:
                await context.stop_event.wait()
            finally:
                stopped_streams.add(context.stream_identity)

        async def indexer_group(context: ManagerGroupContext) -> None:
            await context.run_stream_tasks(
                {
                    "31337:gpu-registry:deployment-a": gpu_registry,
                    "31337:job-escrow:deployment-a": job_escrow,
                }
            )

        runners = {group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
        runners.update(
            {
                Phase3ManagerGroup.RELAYER: _wait_stop,
                Phase3ManagerGroup.INDEXER: indexer_group,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: _wait_stop,
            }
        )
        supervisor = ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=ALL_MANAGER_GROUPS,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(
                stream_faulted.wait(), healthy_stream_progress.wait()
            ),
            timeout=2,
        )

        snapshots = supervisor.stream_snapshot(Phase3ManagerGroup.INDEXER)
        assert snapshots["31337:gpu-registry:deployment-a"].lifecycle is GroupLifecycle.DEGRADED
        assert snapshots["31337:job-escrow:deployment-a"].lifecycle is GroupLifecycle.RUNNING
        assert snapshots["31337:job-escrow:deployment-a"].progress_count == 1
        assert supervisor.snapshot()[Phase3ManagerGroup.INDEXER].lifecycle is GroupLifecycle.DEGRADED
        assert supervisor.active_task_count == len(ALL_MANAGER_GROUPS) + 2

        allow_stream_recovery.set()
        await asyncio.wait_for(stream_recovered.wait(), timeout=2)
        snapshots = supervisor.stream_snapshot(Phase3ManagerGroup.INDEXER)
        assert snapshots["31337:gpu-registry:deployment-a"].lifecycle is GroupLifecycle.RUNNING
        assert supervisor.snapshot()[Phase3ManagerGroup.INDEXER].lifecycle is GroupLifecycle.RUNNING

        stop_event.set()
        await asyncio.wait_for(task, timeout=2)
        assert stopped_streams == {
            "31337:gpu-registry:deployment-a",
            "31337:job-escrow:deployment-a",
        }
        assert all(
            item.lifecycle is GroupLifecycle.STOPPED
            for item in supervisor.stream_snapshot(Phase3ManagerGroup.INDEXER).values()
        )
        assert supervisor.drain_outcome is DrainOutcome.CLEAN
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_explicit_chain_index_fault_degrades_only_that_stream_until_shared_stop() -> None:
    from gpu_marketplace.chain_index.indexer import ChainIndexFault

    async def scenario() -> None:
        stop_event = asyncio.Event()
        stream_faulted = asyncio.Event()
        healthy_progress = asyncio.Event()
        healthy_stopped = asyncio.Event()

        async def broken_stream(_context: ManagerGroupContext) -> None:
            stream_faulted.set()
            raise ChainIndexFault("FINALIZED_REORG")

        async def healthy_stream(context: ManagerGroupContext) -> None:
            context.heartbeat()
            healthy_progress.set()
            try:
                await context.stop_event.wait()
            finally:
                healthy_stopped.set()

        async def indexer_group(context: ManagerGroupContext) -> None:
            await context.run_stream_tasks(
                {
                    "31337:gpu-registry:deployment-a": broken_stream,
                    "31337:job-escrow:deployment-a": healthy_stream,
                },
                stream_local_fault_types=(ChainIndexFault,),
            )

        runners = {group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
        runners.update(
            {
                Phase3ManagerGroup.RELAYER: _wait_stop,
                Phase3ManagerGroup.INDEXER: indexer_group,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: _wait_stop,
            }
        )
        supervisor = ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=ALL_MANAGER_GROUPS,
        )
        task = asyncio.create_task(supervisor.run())
        await asyncio.wait_for(
            asyncio.gather(stream_faulted.wait(), healthy_progress.wait()), timeout=2
        )

        snapshots = supervisor.stream_snapshot(Phase3ManagerGroup.INDEXER)
        assert snapshots["31337:gpu-registry:deployment-a"].lifecycle is GroupLifecycle.DEGRADED
        assert snapshots["31337:gpu-registry:deployment-a"].diagnostic_type == "ChainIndexFault"
        assert snapshots["31337:job-escrow:deployment-a"].lifecycle is GroupLifecycle.RUNNING
        assert supervisor.snapshot()[Phase3ManagerGroup.INDEXER].lifecycle is GroupLifecycle.DEGRADED
        assert not healthy_stopped.is_set()

        stop_event.set()
        await asyncio.wait_for(task, timeout=2)
        assert healthy_stopped.is_set()
        assert all(
            item.lifecycle is GroupLifecycle.STOPPED
            for item in supervisor.stream_snapshot(Phase3ManagerGroup.INDEXER).values()
        )
        assert supervisor.drain_outcome is DrainOutcome.CLEAN
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "fatal_error",
    [
        ManagerResourceOwnershipError(()),
        FatalManagerConfigurationError("invalid manager configuration"),
    ],
)
def test_unclassified_stream_fault_fails_manager_and_drains_siblings(fatal_error) -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        stream_faulted = asyncio.Event()
        healthy_started = asyncio.Event()
        healthy_stopped = asyncio.Event()

        async def broken_stream(_context: ManagerGroupContext) -> None:
            stream_faulted.set()
            raise fatal_error

        async def healthy_stream(context: ManagerGroupContext) -> None:
            healthy_started.set()
            try:
                await context.stop_event.wait()
            finally:
                healthy_stopped.set()

        async def indexer_group(context: ManagerGroupContext) -> None:
            await context.run_stream_tasks(
                {
                    "31337:gpu-registry:deployment-a": broken_stream,
                    "31337:job-escrow:deployment-a": healthy_stream,
                }
            )

        runners = {group: _wait_stop for group in PHASE2_REQUIRED_MANAGER_GROUPS}
        runners.update(
            {
                Phase3ManagerGroup.RELAYER: _wait_stop,
                Phase3ManagerGroup.INDEXER: indexer_group,
                Phase3ManagerGroup.STORAGE_MAINTENANCE: _wait_stop,
            }
        )
        supervisor = ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=ALL_MANAGER_GROUPS,
        )

        with pytest.raises(ManagerSupervisorError) as raised:
            await asyncio.wait_for(supervisor.run(), timeout=2)

        assert raised.value.cause_type == type(fatal_error).__name__
        assert stream_faulted.is_set()
        assert healthy_started.is_set()
        assert healthy_stopped.is_set()
        assert supervisor.failure is not None
        assert supervisor.drain_outcome is DrainOutcome.CLEAN
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_unresolved_phase3_outcome_prevents_successful_owner_drain() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        completions = []
        result_ready = asyncio.Event()
        stop_event = asyncio.Event()
        owner = ("phase3-relayer", "durable-action-9")
        unknown = AllocationCommitOutcomeUnknown(
            uuid4(), uuid4(), uuid4(), uuid4()
        )

        async def drain_unresolved_owner() -> None:
            if completions:
                raise ManagerResourceOutcomeDeliveryError(
                    unresolved_completions=tuple(completions),
                    unresolved_owner_identities=(owner,),
                )

        composition = _composition(
            admission,
            on_outcome=completions.append,
            outcome_owner_drain=drain_unresolved_owner,
            phase3_factories=_phase3_factories(),
        )
        supervisor = composition.build_supervisor(stop_event=stop_event)
        lifecycle_task = asyncio.create_task(
            composition.resource_lifecycle.run(supervisor)
        )
        handle = composition.resources.submit_phase3_non_db(
            Phase3ManagerGroup.RELAYER,
            ManagerResourceVector(1, 0, 1),
            lambda: unknown,
            owner_identity=owner,
        )
        assert await asyncio.wait_for(handle.wait(), timeout=2) is unknown
        result_ready.set()
        stop_event.set()

        with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
            await lifecycle_task

        assert result_ready.is_set()
        exact = raised.value.unresolved_completions[0]
        assert exact.operation.owner_identity == owner
        assert exact.outcome.value is unknown
        assert not composition.resource_lifecycle.engine_disposal_is_safe()
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

    asyncio.run(scenario())


def test_unresolved_phase3_db_cleanup_blocks_clean_drain() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        completions = []
        result_ready = asyncio.Event()
        stop_event = asyncio.Event()
        identity = "phase3-indexer-checkpoint-11"

        composition = _composition(
            admission,
            on_outcome=completions.append,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            phase3_factories=_phase3_factories(),
        )
        supervisor = composition.build_supervisor(stop_event=stop_event)
        lifecycle_task = asyncio.create_task(
            composition.resource_lifecycle.run(supervisor)
        )

        def unresolved_uow(report_sink):
            report_sink(UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset()))
            return "written-but-unresolved"

        handle = composition.resources.submit_phase3_db(
            Phase3ManagerGroup.INDEXER,
            _vector(),
            unresolved_uow,
            owner_identity=identity,
        )
        assert await asyncio.wait_for(handle.wait(), timeout=2) == "written-but-unresolved"
        result_ready.set()
        stop_event.set()

        with pytest.raises(ManagerResourceOwnershipError) as raised:
            await lifecycle_task

        assert result_ready.is_set()
        assert any(
            item.operation.owner_identity == identity
            for item in raised.value.unresolved_ownership
        )
        status = composition.resource_lifecycle.shutdown_status()
        assert status["workers_idle"] is True
        assert status["db_ownership_complete"] is False
        assert status["executors_closed"] is True
        assert composition.resource_lifecycle.engine_disposal_is_safe() is False
        assert len(completions) == 1
        assert completions[0].operation.owner_identity == identity

    asyncio.run(scenario())


def test_phase3_drain_budget_reports_incomplete_without_releasing_runner() -> None:
    async def scenario() -> None:
        admission, executors = _admission(phase3=True)
        stop_event = asyncio.Event()
        runner_started = asyncio.Event()
        release_runner = asyncio.Event()
        deadline_started = asyncio.Event()
        expire_deadline = asyncio.Event()

        async def relayer(context: ManagerGroupContext) -> None:
            runner_started.set()
            await context.stop_event.wait()
            await release_runner.wait()

        async def deadline_waiter(_seconds: float) -> None:
            deadline_started.set()
            await expire_deadline.wait()

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={
                group: (lambda _resources: _wait_stop)
                for group in PHASE2_REQUIRED_MANAGER_GROUPS
            },
            phase3_runner_factories=_phase3_factories(
                {**{group: _wait_stop for group in PHASE3_MANAGER_GROUPS},
                 Phase3ManagerGroup.RELAYER: relayer}
            ),
            phase3_drain_budget_seconds=2,
            phase3_drain_deadline_waiter=deadline_waiter,
            phase2_readiness_operation=lambda _report: None,
            outcome_owner_drain=lambda: asyncio.sleep(0),
            on_outcome=lambda _completion: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        supervisor = composition.build_supervisor(stop_event=stop_event)
        lifecycle_task = asyncio.create_task(
            composition.resource_lifecycle.run(supervisor)
        )
        await runner_started.wait()
        stop_event.set()
        await deadline_started.wait()
        expire_deadline.set()

        assert await supervisor.wait_for_drain_timeout() is DrainOutcome.INCOMPLETE
        assert not lifecycle_task.done()
        assert supervisor.active_task_count > 0
        assert not composition.resource_lifecycle.engine_disposal_is_safe()

        release_runner.set()
        with pytest.raises(ManagerDrainIncompleteError) as raised:
            await lifecycle_task
        assert "drain" in str(raised.value).lower()
        assert supervisor.cleanup_complete
        assert supervisor.drain_outcome is DrainOutcome.INCOMPLETE
        assert all(
            executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
            for executor in executors.values()
        )

    asyncio.run(scenario())
