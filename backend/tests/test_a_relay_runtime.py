"""Isolated A-RUN relay lifecycle tests; no durable provider is faked."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

import pytest

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Relay
from gpu_marketplace.chain_relay.runtime import create_relay_group_runner
from gpu_marketplace.manager.supervisor import (
    ALL_MANAGER_GROUPS,
    DrainOutcome,
    GroupLifecycle,
    ManagerDrainIncompleteError,
    ManagerGroupContext,
    ManagerSupervisor,
    Phase3ManagerGroup,
    TransientManagerDependencyError,
)


async def _continue(_stop_event: asyncio.Event) -> bool:
    return False


def _context(group: Phase3ManagerGroup = Phase3ManagerGroup.RELAYER):
    async def wait_for_stop(context: ManagerGroupContext) -> None:
        await context.stop_event.wait()

    supervisor = ManagerSupervisor(
        runners={current: wait_for_stop for current in ALL_MANAGER_GROUPS},
        required_groups=ALL_MANAGER_GROUPS,
    )
    return supervisor, ManagerGroupContext(supervisor, group)


def _open_lane_relay(events: list[str], step_result: str):
    lane = p.LaneKey(31337, b"s" * 20)
    action_ref = UUID(int=7)
    state = SimpleNamespace(open_action_ref=action_ref, open_nonce=9)
    attempt = SimpleNamespace(nonce=9)
    item = SimpleNamespace(action_ref=action_ref, version=1)
    store = Mock(spec=p.RelayStore)

    def read_lane(_lane):
        events.append("read_lane")
        return state

    def read_attempts(_action_ref):
        events.append("read_attempts")
        return (attempt,)

    def read_pending(_action_ref):
        events.append("read_pending")
        return item

    store.read_lane.side_effect = read_lane
    store.read_attempts.side_effect = read_attempts
    store.read_pending.side_effect = read_pending
    store.next_pending.return_value = ()

    relay = Relay(
        store,
        lane,
        p.SignerRole.REGISTRAR,
        "test-relay",
        timedelta(seconds=1),
        Mock(),
        Mock(),
    )

    def observe(_item):
        events.append("observe")
        return object()

    def step(_self, _pending, _view, **_kwargs):
        events.append("step")
        return step_result

    return relay, store, observe, step


def _runner(
    resume_cycle,
    *,
    context,
    wait_after_cycle,
    max_attempts_per_cycle=1,
    wait_before_retry=_continue,
):
    return create_relay_group_runner(
        resume_cycle=resume_cycle,
        max_attempts_per_cycle=max_attempts_per_cycle,
        wait_before_retry=wait_before_retry,
        wait_after_cycle=wait_after_cycle,
    )


def test_relay_runner_binds_restart_aware_resume_to_relayer_group():
    async def scenario() -> None:
        supervisor, context = _context()
        events: list[str] = []
        relay, store, observe, step = _open_lane_relay(events, "WAIT")

        async def resume_cycle():
            return relay.resume(1, observe)

        async def stop_after_cycle(_stop_event: asyncio.Event) -> bool:
            events.append("cycle_wait")
            context.stop_event.set()
            return True

        runner = create_relay_group_runner(
            resume_cycle=resume_cycle,
            max_attempts_per_cycle=1,
            wait_before_retry=_continue,
            wait_after_cycle=stop_after_cycle,
        )

        with patch.object(Relay, "step", autospec=True, side_effect=step):
            await runner(context)

        assert events == [
            "read_lane",
            "read_lane",
            "read_attempts",
            "read_pending",
            "observe",
            "step",
            "cycle_wait",
        ]
        store.next_pending.assert_not_called()
        snapshot = supervisor.snapshot()[Phase3ManagerGroup.RELAYER]
        assert snapshot.lifecycle is GroupLifecycle.STARTING
        assert snapshot.progress_count == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "unsafe_state",
    ["inconsistent_history", "quarantined_lane"],
    ids=["foreign-attempt-identity", "quarantined-lane"],
)
def test_relay_resume_does_not_advance_after_wait_without_clear_lane_history(unsafe_state):
    lane = p.LaneKey(31337, b"s" * 20)
    first_ref = UUID(int=7)
    second_ref = UUID(int=8)
    first = SimpleNamespace(
        action_ref=first_ref,
        action=SimpleNamespace(deployment=SimpleNamespace(chain_id=lane.chain_id)),
    )
    second = SimpleNamespace(
        action_ref=second_ref,
        action=SimpleNamespace(deployment=SimpleNamespace(chain_id=lane.chain_id)),
    )
    lane_state = SimpleNamespace(
        lane=lane,
        role=p.SignerRole.REGISTRAR,
        quarantine_reason="OPERATOR_STOP" if unsafe_state == "quarantined_lane" else None,
        open_action_ref=None,
        open_nonce=None,
    )
    store = Mock(spec=p.RelayStore)
    store.read_lane.side_effect = (None, lane_state)
    store.next_pending.return_value = (first, second)
    if unsafe_state == "inconsistent_history":
        store.read_attempts.return_value = (
            SimpleNamespace(action_ref=UUID(int=99), outcome="MINED"),
        )

    relay = Relay(
        store,
        lane,
        p.SignerRole.REGISTRAR,
        "test-relay",
        timedelta(seconds=1),
        Mock(),
        Mock(),
    )
    observed = []

    def observe(item):
        observed.append(item.action_ref)
        return object()

    def return_wait(_self, _item, _view, **_kwargs):
        return "WAIT"

    with patch.object(Relay, "step", autospec=True, side_effect=return_wait):
        assert relay.resume(2, observe) == "WAIT"

    assert observed == [first_ref]
    store.next_pending.assert_called_once()
    store.open_attempt.assert_not_called()
    store.authorize_send.assert_not_called()
    store.read_pending.assert_not_called()
    if unsafe_state == "inconsistent_history":
        store.read_attempts.assert_called_once_with(first_ref)
    else:
        store.read_attempts.assert_not_called()


def test_relay_runner_does_not_retry_unknown_outcome_in_same_cycle():
    async def scenario() -> None:
        _, context = _context()
        events: list[str] = []
        relay, store, observe, step = _open_lane_relay(events, "OUTCOME_UNKNOWN")
        attempts = 0

        async def resume_cycle():
            nonlocal attempts
            attempts += 1
            return relay.resume(1, observe)

        async def retry_wait(_stop_event: asyncio.Event) -> bool:
            pytest.fail("unknown outcomes must not enter transient retry")

        async def stop_after_cycle(_stop_event: asyncio.Event) -> bool:
            context.stop_event.set()
            return True

        runner = create_relay_group_runner(
            resume_cycle=resume_cycle,
            max_attempts_per_cycle=3,
            wait_before_retry=retry_wait,
            wait_after_cycle=stop_after_cycle,
        )

        with patch.object(Relay, "step", autospec=True, side_effect=step):
            await runner(context)

        assert attempts == 1
        assert events.count("step") == 1
        store.next_pending.assert_not_called()

    asyncio.run(scenario())


def test_relay_runner_bounds_only_typed_transient_dependency_failures():
    async def scenario() -> None:
        supervisor, context = _context()
        calls = 0
        waits: list[str] = []

        async def resume_cycle():
            nonlocal calls
            calls += 1
            raise TransientManagerDependencyError("temporary relay dependency fault")

        async def retry_wait(_stop_event: asyncio.Event) -> bool:
            waits.append("retry")
            return False

        async def stop_after_cycle(_stop_event: asyncio.Event) -> bool:
            waits.append("cycle")
            context.stop_event.set()
            return True

        runner = _runner(
            resume_cycle,
            context=context,
            wait_after_cycle=stop_after_cycle,
            max_attempts_per_cycle=2,
            wait_before_retry=retry_wait,
        )
        await runner(context)

        snapshot = supervisor.snapshot()[Phase3ManagerGroup.RELAYER]
        assert calls == 2
        assert waits == ["retry", "cycle"]
        assert snapshot.lifecycle is GroupLifecycle.DEGRADED
        assert snapshot.progress_count == 0
        assert snapshot.diagnostic_type == "TransientManagerDependencyError"

    asyncio.run(scenario())


def test_relay_runner_fails_closed_on_unavailable_dependency():
    async def scenario() -> None:
        _, context = _context()
        calls = 0

        async def resume_cycle():
            nonlocal calls
            calls += 1
            raise RuntimeError("relay dependency unavailable")

        async def unexpected_retry(_stop_event: asyncio.Event) -> bool:
            pytest.fail("untyped dependency failures must not be retried")

        runner = _runner(
            resume_cycle,
            context=context,
            wait_after_cycle=_continue,
            max_attempts_per_cycle=4,
            wait_before_retry=unexpected_retry,
        )

        with pytest.raises(RuntimeError, match="dependency unavailable"):
            await runner(context)
        assert calls == 1

    asyncio.run(scenario())


def test_relay_runner_does_not_start_work_after_admission_stops():
    async def scenario() -> None:
        supervisor, context = _context()
        context.stop_event.set()
        calls = 0

        async def resume_cycle():
            nonlocal calls
            calls += 1

        runner = create_relay_group_runner(
            resume_cycle=resume_cycle,
            max_attempts_per_cycle=1,
            wait_before_retry=_continue,
            wait_after_cycle=_continue,
        )

        await runner(context)
        assert calls == 0
        assert supervisor.snapshot()[Phase3ManagerGroup.RELAYER].progress_count == 0

    asyncio.run(scenario())


def test_relay_runner_keeps_inflight_cycle_owned_through_bounded_drain():
    async def scenario() -> None:
        stop_event = asyncio.Event()
        entered = asyncio.Event()
        release = asyncio.Event()
        deadline_observed = asyncio.Event()
        calls = 0

        async def wait_for_stop(context: ManagerGroupContext) -> None:
            await context.stop_event.wait()

        async def deadline_waiter(_budget_seconds: float) -> None:
            deadline_observed.set()

        async def resume_cycle():
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return "WAIT"

        async def wait_after_cycle(event: asyncio.Event) -> bool:
            await event.wait()
            return True

        relay_runner = create_relay_group_runner(
            resume_cycle=resume_cycle,
            max_attempts_per_cycle=1,
            wait_before_retry=_continue,
            wait_after_cycle=wait_after_cycle,
        )
        runners = {
            group: wait_for_stop
            for group in ALL_MANAGER_GROUPS
            if group is not Phase3ManagerGroup.RELAYER
        }
        runners[Phase3ManagerGroup.RELAYER] = relay_runner
        supervisor = ManagerSupervisor(
            runners=runners,
            required_groups=ALL_MANAGER_GROUPS,
            stop_event=stop_event,
            drain_budget_seconds=1.0,
            drain_deadline_waiter=deadline_waiter,
        )

        lifecycle = asyncio.create_task(supervisor.run())
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            stop_event.set()
            outcome = await asyncio.wait_for(
                supervisor.wait_for_drain_timeout(), timeout=1
            )
            assert outcome is DrainOutcome.INCOMPLETE
            assert deadline_observed.is_set()
            assert not lifecycle.done()
            assert not supervisor.cleanup_complete
            assert calls == 1
        finally:
            release.set()

        with pytest.raises(ManagerDrainIncompleteError):
            await lifecycle
        assert supervisor.drain_outcome is DrainOutcome.INCOMPLETE
        assert supervisor.cleanup_complete
        assert supervisor.active_task_count == 0
        assert calls == 1

    asyncio.run(scenario())
