import asyncio
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import pytest

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorCapacityError,
    ExecutorClosedError,
)
from gpu_marketplace.manager.outbox import DISPATCH_POLL_INTERVAL_SECONDS
from gpu_marketplace.manager.outbox_runtime import create_outbox_group_runner
from gpu_marketplace.manager.supervisor import (
    DrainOutcome,
    GroupLifecycle,
    ManagerDrainIncompleteError,
    ManagerGroup,
    ManagerGroupContext,
    ManagerRuntimeMode,
    ManagerSupervisor,
    ManagerSupervisorError,
)


class _Context:
    def __init__(
        self,
        *,
        group: ManagerGroup = ManagerGroup.OUTBOX_DISPATCH_RETRY,
        claims_allowed: bool = True,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        self.group = group
        self.stop_event = stop_event or asyncio.Event()
        self._claims_allowed = claims_allowed
        self.heartbeats = 0

    @property
    def claims_allowed(self) -> bool:
        return self._claims_allowed

    @claims_allowed.setter
    def claims_allowed(self, allowed: bool) -> None:
        self._claims_allowed = allowed

    def heartbeat(self) -> None:
        self.heartbeats += 1


def _runner(
    claim: Callable[[], Awaitable[object | None]],
    dispatch: Callable[[object], Awaitable[object]],
    settle: Callable[[object, object], Awaitable[None]],
    **options,
):
    return create_outbox_group_runner(
        claim_for_context=lambda _context: claim(),
        dispatch=dispatch,
        settle=settle,
        **options,
    )


def _supervisor_runners(outbox_runner):
    async def idle(context: ManagerGroupContext) -> None:
        await context.stop_event.wait()

    return {
        ManagerGroup.SCHEDULING_ALLOCATION: idle,
        ManagerGroup.OUTBOX_DISPATCH_RETRY: outbox_runner,
        ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: idle,
    }


def test_out_runtime_01_binds_only_the_outbox_supervisor_group() -> None:
    async def scenario() -> None:
        calls: list[str] = []

        async def claim():
            calls.append("claim")
            return None

        async def dispatch(_claim):
            calls.append("dispatch")
            return object()

        async def settle(_claim, _outcome):
            calls.append("settle")

        runner = _runner(claim, dispatch, settle)
        with pytest.raises(ValueError, match="Outbox group"):
            await runner(_Context(group=ManagerGroup.SCHEDULING_ALLOCATION))
        assert calls == []

    asyncio.run(scenario())


def test_out_runtime_context_claim_port_receives_the_live_stop_and_admission_gate() -> None:
    async def scenario() -> None:
        events = []
        context = _Context()

        async def claim_for_context(received_context):
            events.append(("claim", received_context))
            return "committed-claim"

        async def dispatch(claim):
            events.append(("dispatch", claim))
            return "accepted"

        async def settle(claim, outcome):
            events.append(("settle", claim, outcome))

        runner = create_outbox_group_runner(
            claim_for_context=claim_for_context,
            dispatch=dispatch,
            settle=settle,
        )
        context.heartbeat = lambda: (events.append(("heartbeat",)), context.stop_event.set())
        await runner(context)

        assert events == [
            ("claim", context),
            ("dispatch", "committed-claim"),
            ("settle", "committed-claim", "accepted"),
            ("heartbeat",),
        ]

    asyncio.run(scenario())


def test_out_runtime_02_runs_claim_dispatch_settlement_then_heartbeats() -> None:
    async def scenario() -> None:
        context = _Context()
        calls: list[str] = []
        claim_token = object()
        outcome = object()

        async def claim():
            calls.append("claim")
            return claim_token

        async def dispatch(received):
            assert received is claim_token
            calls.append("dispatch")
            return outcome

        async def settle(received, received_outcome):
            assert (received, received_outcome) == (claim_token, outcome)
            calls.append("settle")
            context.stop_event.set()

        await _runner(claim, dispatch, settle)(context)
        assert calls == ["claim", "dispatch", "settle"]
        assert context.heartbeats == 1

    asyncio.run(scenario())


def test_out_runtime_03_closed_live_claim_gate_does_not_start_cycle() -> None:
    async def scenario() -> None:
        context = _Context(claims_allowed=False)
        calls: list[str] = []

        async def claim():
            calls.append("claim")
            return None

        async def dispatch(_claim):
            calls.append("dispatch")
            return object()

        async def settle(_claim, _outcome):
            calls.append("settle")

        async def stop_at_poll_tick(event: asyncio.Event, interval: float) -> bool:
            assert interval == DISPATCH_POLL_INTERVAL_SECONDS == 2.0
            event.set()
            return True

        await _runner(
            claim, dispatch, settle, wait_for_interval=stop_at_poll_tick
        )(context)
        assert calls == []
        assert context.heartbeats == 0

    asyncio.run(scenario())


def test_out_runtime_04_gate_is_read_again_after_a_poll_tick() -> None:
    async def scenario() -> None:
        context = _Context(claims_allowed=False)
        claim_count = 0

        async def claim():
            nonlocal claim_count
            claim_count += 1
            context.stop_event.set()
            return None

        async def dispatch(_claim):
            pytest.fail("empty cycle must not dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("empty cycle must not settle")

        async def open_gate_then_wait(_event: asyncio.Event, interval: float) -> bool:
            assert interval == 2.0
            context.claims_allowed = True
            return False

        await _runner(
            claim, dispatch, settle, wait_for_interval=open_gate_then_wait
        )(context)
        assert claim_count == 1
        assert context.heartbeats == 1

    asyncio.run(scenario())


def test_out_runtime_05_stop_before_first_claim_runs_no_cycle() -> None:
    async def scenario() -> None:
        context = _Context()
        context.stop_event.set()
        claims = 0

        async def claim():
            nonlocal claims
            claims += 1
            return None

        async def dispatch(_claim):
            pytest.fail("stopped runner must not dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("stopped runner must not settle")

        await _runner(claim, dispatch, settle)(context)
        assert claims == 0
        assert context.heartbeats == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("blocking_stage", ["claim", "dispatch", "settlement"])
def test_out_runtime_06_stop_waits_for_admitted_cycle_and_never_reclaims(
    blocking_stage: str,
) -> None:
    async def scenario() -> None:
        context = _Context()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls: list[str] = []
        claim_token = object()
        claim_count = 0

        async def pause(stage: str) -> None:
            if stage == blocking_stage:
                entered.set()
                await release.wait()

        async def claim():
            nonlocal claim_count
            claim_count += 1
            calls.append("claim")
            await pause("claim")
            return claim_token

        async def dispatch(received):
            assert received is claim_token
            calls.append("dispatch")
            await pause("dispatch")
            return "observed"

        async def settle(received, outcome):
            assert (received, outcome) == (claim_token, "observed")
            calls.append("settle")
            await pause("settlement")

        async def wait_for_stop(event: asyncio.Event, interval: float) -> bool:
            assert interval == 2.0
            return await event.wait()

        task = asyncio.create_task(
            _runner(
                claim, dispatch, settle, wait_for_interval=wait_for_stop
            )(context)
        )
        await entered.wait()

        context.stop_event.set()
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, timeout=2)
        assert calls == ["claim", "dispatch", "settle"]
        assert claim_count == 1
        assert context.heartbeats == 1

    asyncio.run(scenario())


def test_out_runtime_07_empty_scan_is_a_completed_heartbeat_cycle() -> None:
    async def scenario() -> None:
        context = _Context()
        calls = 0

        async def claim():
            nonlocal calls
            calls += 1
            context.stop_event.set()
            return None

        async def dispatch(_claim):
            pytest.fail("empty scan cannot dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("empty scan cannot settle")

        await _runner(claim, dispatch, settle)(context)
        assert calls == 1
        assert context.heartbeats == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("failure_type", [ExecutorCapacityError, ExecutorClosedError])
def test_out_runtime_08_executor_admission_failures_propagate_without_success(
    failure_type: type[Exception],
) -> None:
    async def scenario() -> None:
        context = _Context()
        claim_calls = 0

        async def claim():
            nonlocal claim_calls
            claim_calls += 1
            raise failure_type("injected admission failure")

        async def dispatch(_claim):
            pytest.fail("admission failure cannot dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("admission failure cannot settle")

        with pytest.raises(failure_type):
            await _runner(claim, dispatch, settle)(context)
        assert claim_calls == 1
        assert context.heartbeats == 0

    asyncio.run(scenario())


def test_out_runtime_09_unknown_claim_outcome_never_dispatches() -> None:
    class UnknownCommitOutcome(RuntimeError):
        pass

    async def scenario() -> None:
        context = _Context()
        calls: list[str] = []

        async def claim():
            calls.append("claim")
            raise UnknownCommitOutcome("claim commit outcome unknown")

        async def dispatch(_claim):
            calls.append("dispatch")
            return object()

        async def settle(_claim, _outcome):
            calls.append("settle")

        with pytest.raises(UnknownCommitOutcome):
            await _runner(claim, dispatch, settle)(context)
        assert calls == ["claim"]
        assert context.heartbeats == 0

    asyncio.run(scenario())


def test_out_runtime_10_settlement_failure_is_not_reported_as_success() -> None:
    class SettlementUnavailable(RuntimeError):
        pass

    async def scenario() -> None:
        context = _Context()
        calls: list[str] = []

        async def claim():
            calls.append("claim")
            return object()

        async def dispatch(_claim):
            calls.append("dispatch")
            return object()

        async def settle(_claim, _outcome):
            calls.append("settle")
            raise SettlementUnavailable("settlement failed")

        with pytest.raises(SettlementUnavailable):
            await _runner(claim, dispatch, settle)(context)
        assert calls == ["claim", "dispatch", "settle"]
        assert context.heartbeats == 0

    asyncio.run(scenario())


def test_out_runtime_11_typed_transient_transport_observation_is_settled_once() -> None:
    @dataclass(frozen=True)
    class TimeoutObservation:
        category: str = "timeout"

    async def scenario() -> None:
        context = _Context()
        calls: list[str] = []
        claim_token = object()
        observation = TimeoutObservation()

        async def claim():
            calls.append("claim")
            return claim_token

        async def dispatch(received):
            assert received is claim_token
            calls.append("dispatch")
            return observation

        async def settle(received, outcome):
            assert (received, outcome) == (claim_token, observation)
            calls.append("settle")
            context.stop_event.set()

        await _runner(claim, dispatch, settle)(context)
        assert calls == ["claim", "dispatch", "settle"]
        assert context.heartbeats == 1

    asyncio.run(scenario())


def test_out_runtime_12_async_transport_starts_after_sync_claim_worker_returns() -> None:
    async def scenario() -> None:
        context = _Context()
        worker_active = threading.Event()
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        settled: list[object] = []

        def synchronous_claim():
            worker_active.set()
            try:
                return "committed-claim"
            finally:
                worker_active.clear()

        async def claim():
            return await executor.submit(synchronous_claim).wait()

        async def async_transport(received):
            assert received == "committed-claim"
            assert not worker_active.is_set()
            return "typed-observation"

        async def settle(received, outcome):
            settled.append((received, outcome))
            context.stop_event.set()

        await _runner(claim, async_transport, settle)(context)
        assert settled == [("committed-claim", "typed-observation")]
        await executor.shutdown()

    asyncio.run(scenario())


def test_out_runtime_13_supervisor_stop_cancellation_drains_claim_worker() -> None:
    async def scenario() -> None:
        worker_started = threading.Event()
        release_worker = threading.Event()
        claim_calls = 0
        dispatched: list[object] = []
        settled: list[tuple[object, object]] = []
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        claim_token = object()

        def blocking_claim():
            worker_started.set()
            if not release_worker.wait(timeout=5):
                raise TimeoutError("test barrier was not released")
            return claim_token

        async def claim():
            nonlocal claim_calls
            claim_calls += 1
            return await executor.submit(blocking_claim).wait()

        async def dispatch(received):
            dispatched.append(received)
            return "transport-observation"

        async def settle(received, outcome):
            settled.append((received, outcome))

        outbox_runner = _runner(claim, dispatch, settle)
        supervisor = ManagerSupervisor(
            runners=_supervisor_runners(outbox_runner),
            drain_budget_seconds=2,
        )
        manager_task = asyncio.create_task(supervisor.run())
        assert await asyncio.to_thread(worker_started.wait, 2)

        manager_task.cancel()
        await supervisor.stop_event.wait()
        assert not manager_task.done()
        assert executor.snapshot().in_flight == 1
        release_worker.set()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(manager_task, timeout=2)
        assert claim_calls == 1
        assert dispatched == [claim_token]
        assert settled == [(claim_token, "transport-observation")]
        assert supervisor.active_task_count == 0
        assert executor.snapshot().in_flight == 0
        assert not [
            task for task in asyncio.all_tasks()
            if task is not asyncio.current_task() and task.get_name().startswith("manager:")
        ]
        await executor.shutdown()

    asyncio.run(scenario())


def test_out_runtime_14_unclassified_claim_failure_is_not_resubmitted() -> None:
    class UnclassifiedClaimFailure(RuntimeError):
        pass

    async def scenario() -> None:
        context = _Context()
        claims = 0

        async def claim():
            nonlocal claims
            claims += 1
            raise UnclassifiedClaimFailure("claim port failure")

        async def dispatch(_claim):
            pytest.fail("failed claim cannot dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("failed claim cannot settle")

        with pytest.raises(UnclassifiedClaimFailure):
            await _runner(claim, dispatch, settle)(context)
        assert claims == 1
        assert context.heartbeats == 0

    asyncio.run(scenario())


def test_out_runtime_15_supervisor_drain_timeout_is_observation_only() -> None:
    async def scenario() -> None:
        cycle_entered = asyncio.Event()
        release_cycle = asyncio.Event()
        deadline_started = asyncio.Event()
        deadline_expired = asyncio.Event()
        stop_event = asyncio.Event()

        async def claim():
            cycle_entered.set()
            await release_cycle.wait()
            return None

        async def dispatch(_claim):
            pytest.fail("empty scan cannot dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("empty scan cannot settle")

        outbox_runner = _runner(claim, dispatch, settle)

        async def deadline_waiter(_budget: float) -> None:
            deadline_started.set()
            await deadline_expired.wait()

        supervisor = ManagerSupervisor(
            runners=_supervisor_runners(outbox_runner),
            stop_event=stop_event,
            drain_budget_seconds=1.0,
            drain_deadline_waiter=deadline_waiter,
        )
        task = asyncio.create_task(supervisor.run())
        await cycle_entered.wait()
        stop_event.set()
        await deadline_started.wait()
        deadline_expired.set()
        outcome = await asyncio.wait_for(supervisor.wait_for_drain_timeout(), timeout=2)
        assert outcome is DrainOutcome.INCOMPLETE
        assert not supervisor.cleanup_complete
        assert supervisor.active_task_count == 1
        assert (
            supervisor.snapshot()[ManagerGroup.OUTBOX_DISPATCH_RETRY].lifecycle
            is GroupLifecycle.STOPPING
        )

        release_cycle.set()
        with pytest.raises(ManagerDrainIncompleteError):
            await asyncio.wait_for(task, timeout=2)
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_out_runtime_16_foundation_mode_does_not_activate_adapter() -> None:
    async def scenario() -> None:
        cycle_calls = 0

        async def claim():
            nonlocal cycle_calls
            cycle_calls += 1
            return None

        async def dispatch(_claim):
            return object()

        async def settle(_claim, _outcome):
            return None

        adapter = _runner(claim, dispatch, settle)
        stop_event = asyncio.Event()
        supervisor = ManagerSupervisor(stop_event=stop_event)
        assert supervisor.runtime_mode is ManagerRuntimeMode.FOUNDATION
        task = asyncio.create_task(supervisor.run())
        stop_event.set()
        await asyncio.wait_for(task, timeout=2)
        assert cycle_calls == 0
        assert adapter is not None

    asyncio.run(scenario())


def test_out_runtime_17_repeated_cycles_never_overlap() -> None:
    async def scenario() -> None:
        context = _Context()
        active_cycles = 0
        max_active_cycles = 0
        cycle_count = 0

        async def claim():
            nonlocal active_cycles, max_active_cycles
            active_cycles += 1
            max_active_cycles = max(max_active_cycles, active_cycles)
            return object()

        async def dispatch(_claim):
            return object()

        async def settle(_claim, _outcome):
            nonlocal active_cycles, cycle_count
            active_cycles -= 1
            cycle_count += 1
            if cycle_count == 3:
                context.stop_event.set()

        async def immediate_poll_tick(_event: asyncio.Event, interval: float) -> bool:
            assert interval == 2.0
            return False

        await _runner(
            claim, dispatch, settle, wait_for_interval=immediate_poll_tick
        )(context)
        assert cycle_count == 3
        assert max_active_cycles == 1
        assert active_cycles == 0
        assert context.heartbeats == 3

    asyncio.run(scenario())


def test_out_runtime_18_fatal_port_failure_reaches_supervisor() -> None:
    class FatalOutboxFailure(RuntimeError):
        pass

    async def scenario() -> None:
        claim_count = 0

        async def claim():
            nonlocal claim_count
            claim_count += 1
            raise FatalOutboxFailure("redacted by supervisor")

        async def dispatch(_claim):
            pytest.fail("fatal claim failure cannot dispatch")

        async def settle(_claim, _outcome):
            pytest.fail("fatal claim failure cannot settle")

        supervisor = ManagerSupervisor(
            runners=_supervisor_runners(_runner(claim, dispatch, settle)),
        )
        with pytest.raises(ManagerSupervisorError) as error:
            await asyncio.wait_for(supervisor.run(), timeout=2)
        assert error.value.cause_type == "FatalOutboxFailure"
        assert claim_count == 1
        assert supervisor.active_task_count == 0

    asyncio.run(scenario())


def test_outbox_polls_normal_and_repairs_in_one_supervisor_cycle():
    from types import SimpleNamespace
    async def scenario():
        stop = asyncio.Event()
        calls = []
        async def claim():
            calls.append('normal')
            return None
        async def dispatch(claim):
            pytest.fail('empty normal claim cannot dispatch')
        async def settle(claim, outcome):
            pytest.fail('empty normal claim cannot settle')
        async def repair(context):
            calls.append('repair')
            assert context.stop_event is stop
            stop.set()
        context = SimpleNamespace(group=ManagerGroup.OUTBOX_DISPATCH_RETRY, stop_event=stop, claims_allowed=True, heartbeat=lambda: calls.append('heartbeat'))
        runner = create_outbox_group_runner(claim_for_context=lambda _context: claim(), dispatch=dispatch, settle=settle, repair_cycle=repair)
        await runner(context)
        assert calls == ['normal', 'repair', 'heartbeat']
    asyncio.run(scenario())
