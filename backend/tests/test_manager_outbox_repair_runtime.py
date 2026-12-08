"""D-19 Manager consumer invariants; synthetic ports are isolated unit fixtures."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.manager.outbox_http import DispatchObservation, DispatchObservationKind
from gpu_marketplace.manager.outbox_repair_runtime import ManagerOutboxRepairOwner
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
from gpu_marketplace.repositories.outbox_repair import (
    RepairClaimed, RepairClaimCommitUnknown, RepairNoop, RepairNoopReason,
    RepairReconciled, RepairFinished, RepairFinishCommitUnknown,
    RepairFinishReconciled, RepairFinishObservation, StaleRepairNoop,
)

NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)

def claim(**changes):
    values = dict(event_id=uuid4(), attempt_id=uuid4(), owner='manager-test',
        repair_version=1, repair_count=1, lease_until=NOW + timedelta(seconds=30),
        claimed_at=NOW, hard_deadline_at=NOW + timedelta(seconds=100), payload_json='{}')
    values.update(changes)
    return RepairClaimed(**values)

class Ports:
    def __init__(self, result=None):
        self.jobs = (UUID(int=2), UUID(int=3), UUID(int=4))
        self.result = result if result is not None else claim()
        self.calls = []
        self.finish_observation = RepairFinishObservation.OBSERVED_FINISHED
        self.unknown_finish = False
    async def discover_due_repairs(self, *, cursor, max_jobs):
        self.calls.append(('discover', cursor, max_jobs))
        ordered = tuple(x for x in self.jobs if cursor is None or x > cursor) + tuple(x for x in self.jobs if cursor is not None and x <= cursor)
        return RepairDiscoveryBatch(ordered[:max_jobs], cursor)
    async def claim_repair_resend(self, job_id):
        self.calls.append(('claim', job_id))
        return self.result
    async def reconcile_repair_claim(self, uncertain):
        self.calls.append(('reconcile_claim', uncertain))
        return RepairReconciled(uncertain.event_id, uncertain.attempt_id, uncertain.owner, uncertain.repair_version, True, NOW + timedelta(seconds=30))
    async def finish_repair_resend(self, event_id, version, owner, next_at):
        self.calls.append(('finish', event_id, version, owner, next_at))
        if self.unknown_finish:
            return RepairFinishCommitUnknown(event_id, version, '08006')
        return RepairFinished(event_id, version, next_at)
    async def reconcile_repair_finish(self, expected):
        self.calls.append(('reconcile_finish', expected))
        return RepairFinishReconciled(expected, self.finish_observation)

def context():
    return SimpleNamespace(claims_allowed=True, stop_event=asyncio.Event())

def owner(ports, dispatch, **changes):
    inputs = dict(operations=ports, dispatch=dispatch, max_jobs=3, max_repairs_per_cycle=1,
        max_pending=4, repair_backoff=timedelta(seconds=7), utc_clock=lambda: NOW)
    inputs.update(changes)
    return ManagerOutboxRepairOwner(**inputs)

@pytest.mark.parametrize(('kind', 'count', 'seconds'), [
    (DispatchObservationKind.ACCEPTED, 1, 7),
    (DispatchObservationKind.RETRYABLE, 1, 2),
    (DispatchObservationKind.RETRYABLE, 3, 8),
    (DispatchObservationKind.RETRYABLE, 9, 30),
    (DispatchObservationKind.UNKNOWN_ACCEPTANCE, 2, 4),
    (DispatchObservationKind.AUTH_RECOVERY, 1, 30),
    (DispatchObservationKind.PERMANENT, 1, 100),
])
def test_committed_claim_maps_transport_without_changing_identity(kind, count, seconds):
    async def scenario():
        ports = Ports(claim(repair_count=count))
        sent = []
        async def dispatch(value):
            sent.append(value)
            return DispatchObservation(kind)
        managed = owner(ports, dispatch)
        await managed.run_once(context())
        await managed.drain()
        assert sent == [ports.result]
        finish = next(c for c in ports.calls if c[0] == 'finish')
        assert finish[1:4] == (ports.result.event_id, ports.result.repair_version, ports.result.owner)
        assert finish[4] == NOW + timedelta(seconds=seconds)
        assert managed.cursor == ports.jobs[0]
    asyncio.run(scenario())

@pytest.mark.parametrize('result_kind', ['unknown', 'noop'])
def test_unknown_claim_and_noop_never_authorize_http(result_kind):
    async def scenario():
        uncertain = RepairClaimCommitUnknown(uuid4(), uuid4(), 'manager-test', 1, '08006')
        ports = Ports(uncertain if result_kind == 'unknown' else RepairNoop(RepairNoopReason.RECEIPT_PRESENT))
        async def forbidden(_):
            raise AssertionError('HTTP was not authorized')
        managed = owner(ports, forbidden)
        await managed.run_once(context())
        await managed.drain()
        assert not any(c[0] == 'finish' for c in ports.calls)
        assert any(c[0] == 'reconcile_claim' for c in ports.calls) == (result_kind == 'unknown')
    asyncio.run(scenario())


def test_security_held_repair_noop_alerts_without_retrying_or_blocking_other_work(caplog):
    async def scenario():
        # #192 adds this enum value on the provider-owned type. Build only the
        # isolated value here so the Manager consumer can be prepared first.
        security_hold = str.__new__(RepairNoopReason, "SECURITY_HOLD")
        object.__setattr__(security_hold, "_name_", "SECURITY_HOLD")
        object.__setattr__(security_hold, "_value_", "SECURITY_HOLD")
        class HeldThenAvailable(Ports):
            def __init__(self):
                super().__init__()
                self.jobs = (UUID(int=2), UUID(int=3))
                self.claim_results = [RepairNoop(security_hold), self.result]

            async def claim_repair_resend(self, job_id):
                self.calls.append(("claim", job_id))
                return self.claim_results.pop(0)

        ports = HeldThenAvailable()
        sent = []

        async def dispatch(value):
            sent.append(value)
            return DispatchObservation(DispatchObservationKind.ACCEPTED)

        managed = owner(ports, dispatch, max_repairs_per_cycle=2)
        with caplog.at_level("WARNING"):
            await managed.run_once(context())
            await managed.drain()
        assert sent == [ports.result]
        assert [call[0] for call in ports.calls] == [
            "discover", "claim", "claim", "finish"
        ]
        assert [call[1] for call in ports.calls if call[0] == "claim"] == list(ports.jobs)
        assert caplog.messages == ["manager_outbox_repair_security_hold"]
        assert "SECURITY_HOLD" not in caplog.text
        assert len([call for call in ports.calls if call[0] == "finish"]) == 1

    asyncio.run(scenario())

@pytest.mark.parametrize('closed', ['stop', 'gate', 'deadline', 'lease'])
def test_closed_presend_conditions_refuse_http(closed):
    async def scenario():
        ports = Ports(claim())
        ctx = context()
        if closed == 'deadline':
            ports.result = claim(hard_deadline_at=NOW)
        if closed == 'lease':
            ports.result = claim(lease_until=NOW)
        original = ports.claim_repair_resend
        async def committed(job):
            value = await original(job)
            if closed == 'stop': ctx.stop_event.set()
            if closed == 'gate': ctx.claims_allowed = False
            return value
        ports.claim_repair_resend = committed
        async def forbidden(_): raise AssertionError('HTTP was not authorized')
        managed = owner(ports, forbidden)
        await managed.run_once(ctx)
        await managed.drain()
        assert any(c[0] == 'finish' for c in ports.calls)
    asyncio.run(scenario())

@pytest.mark.parametrize('observation', list(RepairFinishObservation))
def test_unknown_finish_is_read_only_exact_and_fail_closed(observation):
    async def scenario():
        ports = Ports()
        ports.unknown_finish = True
        ports.finish_observation = observation
        async def dispatch(_): return DispatchObservation(DispatchObservationKind.ACCEPTED)
        managed = owner(ports, dispatch)
        if observation in {RepairFinishObservation.NOT_CONFIRMED, RepairFinishObservation.UNRESOLVED}:
            with pytest.raises(ManagerResourceOutcomeDeliveryError): await managed.run_once(context())
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed: await managed.drain()
            assert (str(ports.result.event_id), str(ports.result.attempt_id)) in failed.value.unresolved_owner_identities
        else:
            await managed.run_once(context())
            await managed.drain()
        assert len([c for c in ports.calls if c[0] == 'finish']) == 1
        expected = next(c[1] for c in ports.calls if c[0] == 'reconcile_finish')
        assert (expected.event_id, expected.attempt_id, expected.owner, expected.repair_version, expected.repair_count) == (ports.result.event_id, ports.result.attempt_id, ports.result.owner, ports.result.repair_version, ports.result.repair_count)
        assert expected.next_repair_at == NOW + timedelta(seconds=7)
    asyncio.run(scenario())

@pytest.mark.parametrize('stage', ['claim', 'transport', 'finish'])
def test_cancellation_retains_owned_work_and_drain(stage):
    async def scenario():
        ports = Ports()
        reached, release = asyncio.Event(), asyncio.Event()
        sent = []
        original_claim, original_finish = ports.claim_repair_resend, ports.finish_repair_resend
        async def committed(job):
            value = await original_claim(job)
            if stage == 'claim':
                reached.set()
                await release.wait()
            return value
        async def finished(*args):
            if stage == 'finish':
                reached.set()
                await release.wait()
            return await original_finish(*args)
        ports.claim_repair_resend, ports.finish_repair_resend = committed, finished
        async def dispatch(value):
            sent.append(value)
            if stage == 'transport':
                reached.set()
                await release.wait()
            return DispatchObservation(DispatchObservationKind.ACCEPTED)
        managed = owner(ports, dispatch)
        run = asyncio.create_task(managed.run_once(context()))
        await asyncio.wait_for(reached.wait(), 1)
        run.cancel()
        with pytest.raises(asyncio.CancelledError): await run
        drain = asyncio.create_task(managed.drain())
        await asyncio.sleep(0)
        assert not drain.done()
        drain.cancel()
        await asyncio.sleep(0)
        assert not drain.done()
        release.set()
        with pytest.raises(asyncio.CancelledError): await drain
        await managed.drain()
        assert bool(sent) == (stage != 'claim')
        assert len([c for c in ports.calls if c[0] == 'finish']) == 1
    asyncio.run(scenario())

def test_inspected_prefix_advances_fairly_and_empty_keeps_cursor():
    async def scenario():
        ports = Ports(RepairNoop(RepairNoopReason.LOCK_BUSY))
        async def forbidden(_): raise AssertionError('no claim')
        managed = owner(ports, forbidden, max_repairs_per_cycle=2)
        await managed.run_once(context())
        assert managed.cursor == ports.jobs[1]
        await managed.run_once(context())
        assert managed.cursor == ports.jobs[0]
        previous = managed.cursor
        ports.jobs = ()
        await managed.run_once(context())
        assert managed.cursor == previous
    asyncio.run(scenario())

@pytest.mark.parametrize('invalid', ['batch', 'claim', 'transport', 'finish', 'reconcile'])
def test_unrecognized_or_mismatched_outcomes_are_not_success(invalid):
    async def scenario():
        ports = Ports()
        async def dispatch(_): return object() if invalid == 'transport' else DispatchObservation(DispatchObservationKind.ACCEPTED)
        if invalid == 'batch':
            async def bad_batch(**kwargs): return RepairDiscoveryBatch((UUID(int=5),), UUID(int=9))
            ports.discover_due_repairs = bad_batch
        if invalid == 'claim': ports.result = object()
        if invalid == 'finish':
            async def bad_finish(*args): return RepairFinished(uuid4(), 1, args[-1])
            ports.finish_repair_resend = bad_finish
        if invalid == 'reconcile':
            ports.unknown_finish = True
            async def bad_reconcile(expected): return object()
            ports.reconcile_repair_finish = bad_reconcile
        managed = owner(ports, dispatch)
        with pytest.raises((TypeError, ValueError, ManagerResourceOutcomeDeliveryError)):
            await managed.run_once(context())
        if invalid != 'batch':
            with pytest.raises(ManagerResourceOutcomeDeliveryError): await managed.drain()
    asyncio.run(scenario())

def test_failed_discovery_retains_cursor_and_closed_gate_does_not_scan():
    async def scenario():
        ports = Ports()
        async def forbidden(_): raise AssertionError('no claim')
        async def unavailable(**_): raise RuntimeError('dependency failure')
        ports.discover_due_repairs = unavailable
        managed = owner(ports, forbidden)
        ctx = context()
        ctx.claims_allowed = False
        await managed.run_once(ctx)
        ctx.claims_allowed = True
        with pytest.raises(RuntimeError, match='dependency failure'): await managed.run_once(ctx)
        assert managed.cursor is None
        assert ports.calls == []
    asyncio.run(scenario())

@pytest.mark.parametrize('changes', [dict(max_jobs=0), dict(max_jobs=True), dict(max_repairs_per_cycle=0), dict(max_pending=0), dict(repair_backoff=timedelta(0))])
def test_required_explicit_budgets_are_validated(changes):
    async def dispatch(_): return DispatchObservation(DispatchObservationKind.ACCEPTED)
    with pytest.raises((TypeError, ValueError)): owner(Ports(), dispatch, **changes)


def test_next_repair_is_never_after_persisted_deadline():
    async def scenario():
        ports = Ports(claim(hard_deadline_at=NOW + timedelta(seconds=3)))
        async def dispatch(_): return DispatchObservation(DispatchObservationKind.AUTH_RECOVERY)
        managed = owner(ports, dispatch)
        await managed.run_once(context())
        assert next(c for c in ports.calls if c[0] == 'finish')[-1] == ports.result.hard_deadline_at
    asyncio.run(scenario())


def test_late_failed_candidate_preserves_primary_and_retains_identity():
    async def scenario():
        ports = Ports()
        primary = RuntimeError('expected transport dependency failure')
        async def unavailable(_): raise primary
        managed = owner(ports, unavailable)
        with pytest.raises(RuntimeError) as raised: await managed.run_once(context())
        assert raised.value is primary
        with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed: await managed.drain()
        assert failed.value.unresolved_owner_identities == ((str(ports.result.event_id), str(ports.result.attempt_id)),)
        assert not any(c[0] == 'finish' for c in ports.calls)
        before = list(ports.calls)
        with pytest.raises(ManagerResourceOutcomeDeliveryError): await managed.run_once(context())
        assert ports.calls == before
    asyncio.run(scenario())


def test_cancelled_scan_cannot_accumulate_another_pending_candidate():
    async def scenario():
        ports = Ports()
        reached, release = asyncio.Event(), asyncio.Event()
        original = ports.claim_repair_resend
        async def slow(job):
            value = await original(job)
            reached.set()
            await release.wait()
            return value
        ports.claim_repair_resend = slow
        async def forbidden(_): raise AssertionError('abandoned scan cannot send')
        managed = owner(ports, forbidden, max_pending=1)
        active = asyncio.create_task(managed.run_once(context()))
        await reached.wait()
        active.cancel()
        with pytest.raises(asyncio.CancelledError): await active
        with pytest.raises(RuntimeError, match='running cycle'): await managed.run_once(context())
        assert len([c for c in ports.calls if c[0] == 'claim']) == 1
        release.set()
        await managed.drain()
        assert len([c for c in ports.calls if c[0] == 'finish']) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('stale_match', [True, False])
def test_stale_finish_is_exact_known_no_effect_only(stale_match):
    async def scenario():
        ports = Ports()
        async def stale(event, version, _owner, _next):
            return StaleRepairNoop(event if stale_match else uuid4(), version)
        ports.finish_repair_resend = stale
        async def dispatch(_): return DispatchObservation(DispatchObservationKind.ACCEPTED)
        managed = owner(ports, dispatch)
        if stale_match:
            await managed.run_once(context())
            await managed.drain()
        else:
            with pytest.raises(TypeError): await managed.run_once(context())
            with pytest.raises(ManagerResourceOutcomeDeliveryError): await managed.drain()
    asyncio.run(scenario())


def test_wrong_identity_claim_reconciliation_never_clears_outcome_owner():
    async def scenario():
        unknown = RepairClaimCommitUnknown(uuid4(), uuid4(), 'manager-test', 1, '08006')
        ports = Ports(unknown)
        async def wrong(_): return RepairReconciled(uuid4(), unknown.attempt_id, unknown.owner, 1, True, NOW)
        ports.reconcile_repair_claim = wrong
        async def forbidden(_): raise AssertionError('unknown claim cannot send')
        managed = owner(ports, forbidden)
        with pytest.raises(TypeError): await managed.run_once(context())
        with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed: await managed.drain()
        assert (str(unknown.event_id), str(unknown.attempt_id)) in failed.value.unresolved_owner_identities
    asyncio.run(scenario())
