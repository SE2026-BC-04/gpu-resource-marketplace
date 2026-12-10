"""Native D-19 UoWs through Manager admission/owner; isolated transport facts."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from gpu_marketplace.manager.composition import AdmissionManagerComposition
from gpu_marketplace.manager.outbox_http import DispatchObservation, DispatchObservationKind
from gpu_marketplace.manager.outbox_repair_runtime import ManagerOutboxRepairOwner
from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.supervisor import ManagerGroup
from test_manager_resource_admission import _admission, _budget
from test_outbox_delivery_postgres import native, owner_engine, sessions  # noqa: F401
from test_job_purge_postgres import owner, purge_engine, seeded as seed_purge_job, job_exists  # noqa: F401
import test_outbox_repair_postgres as repair
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401


@pytest.mark.parametrize('mode', ['known', 'unknown_claim', 'unknown_finish', 'unresolved_finish'])
def test_native_d19_manager_reconciles_without_resend_or_false_cleanup_release(owner_engine, sessions, monkeypatch, mode):
    seeded = repair._acked(owner_engine)
    original_graph = repair._business_graph(owner_engine, seeded)
    provider = repair._provider(sessions, repair.LATE_PROBE)
    if mode != 'known':
        name = 'claim_repair_resend' if mode == 'unknown_claim' else 'finish_repair_resend'
        original = getattr(provider, name)
        def lost_response(*args, **kwargs):
            restore = repair._fault_next_commit(sessions, durable=mode != 'unresolved_finish')
            try:
                return original(*args, **kwargs)
            finally:
                restore()
        monkeypatch.setattr(provider, name, lost_response)
    async def scenario():
        admission = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        completions, sent = [], []
        async def external_drain():
            await admission.wait_for_workers_idle()
        def passive(resources):
            async def run(context):
                await context.stop_event.wait()
            return run
        built = AdmissionManagerComposition(admission=admission, runner_factories={group: passive for group in ManagerGroup}, phase2_readiness_operation=lambda report: None, outcome_owner_drain=external_drain, on_outcome=completions.append, candidate_observation_seconds=1, deadline_observation_seconds=1)
        async def dispatch(claim):
            assert admission.snapshot().used.database_connections == 0
            assert admission.snapshot().db_ownership_complete
            assert not admission.snapshot().unresolved_outcome_deliveries
            sent.append(claim)
            return DispatchObservation(DispatchObservationKind.ACCEPTED, 202)
        outcome_owner = ManagerOutboxRepairOwner(operations=built.resources.outbox.wrap_repair(provider), dispatch=dispatch, max_jobs=2, max_repairs_per_cycle=1, max_pending=2, repair_backoff=timedelta(seconds=2), utc_clock=lambda: repair.LATE_PROBE)
        built.resources.outbox_repair_owner = outcome_owner
        context = SimpleNamespace(claims_allowed=True, stop_event=asyncio.Event())
        try:
            if mode == 'unresolved_finish':
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await outcome_owner.run_once(context)
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as failure:
                    await built.resource_lifecycle.cleanup_before_start()
                assert (seeded.event_id, seeded.attempt_id) in failure.value.unresolved_owner_identities
                status = built.resource_lifecycle.shutdown_status()
                assert status['workers_idle'] and status['db_ownership_complete']
                assert not status['outcome_owner_terminated']  # failed drain does not attest termination
                assert not status['outcome_delivery_complete']
                assert not built.resource_lifecycle.engine_disposal_is_safe()
            else:
                await outcome_owner.run_once(context)
                await built.resource_lifecycle.cleanup_before_start()
                assert built.resource_lifecycle.engine_disposal_is_safe()
            assert len(sent) == (0 if mode == 'unknown_claim' else 1)
            if sent:
                assert str(sent[0].event_id) == seeded.event_id
                assert str(sent[0].attempt_id) == seeded.attempt_id
            snapshot = admission.snapshot()
            assert snapshot.db_ownership_complete and snapshot.worker_idle
            assert snapshot.used.database_connections == 0
            assert all(item.operation.lane.value == 'outbox' for item in completions)
            assert snapshot.accepted_operations == (4 if mode in {'unknown_finish','unresolved_finish'} else 3)
            row = repair._row(owner_engine, seeded.event_id)
            assert row['repair_count'] == row['repair_version'] == 1
            assert (row['repair_owner'] is None) == (mode in {'known', 'unknown_finish'})
            assert repair._business_graph(owner_engine, seeded) == original_graph
            assert sessions.kw['bind'].pool.checkedout() == 0
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())


def test_native_explicit_profile_runs_all_real_manager_groups(sessions, purge_engine, owner_engine):
    from gpu_marketplace.manager.runtime_profile import validate_runtime_profile, build_runtime_resources
    from gpu_marketplace.manager.__main__ import assemble_runtime_composition
    from gpu_marketplace.manager.service import run_manager
    from gpu_marketplace.common.config import Settings
    from test_manager_runtime_profile import runtime_profile_values
    purge_job_id = seed_purge_job(owner_engine)
    async def scenario():
        values = runtime_profile_values()
        values['database']['lock_timeout_ms'] = 1000
        values['database']['statement_timeout_ms'] = 5000
        values['readiness']['lock_timeout_ms'] = 1000
        values['readiness']['statement_timeout_ms'] = 5000
        values['observation'] = {'candidate_seconds': 5, 'deadline_seconds': 5}
        url = sessions.kw['bind'].url.render_as_string(hide_password=False)
        purge_url = purge_engine.url.render_as_string(hide_password=False)
        resources = await build_runtime_resources(
            validate_runtime_profile(values), database_url=url,
            purge_database_url=purge_url, dispatch_token='A'*43,
        )
        built = assemble_runtime_composition(resources)
        stop = asyncio.Event()
        task = asyncio.create_task(run_manager(settings=Settings(_env_file=None), stop_event=stop, composition=built))
        try:
            async with asyncio.timeout(15):
                while (
                    job_exists(owner_engine, str(purge_job_id))
                    or resources.admission.snapshot().accepted_operations < 6
                ):
                    if task.done():
                        await task
                        pytest.fail('Manager stopped before real groups and retention purge completed')
                    await asyncio.sleep(.01)
            assert not job_exists(owner_engine, str(purge_job_id))
            stop.set()
            await task
            assert built.resource_lifecycle.engine_disposal_is_safe()
            status = built.resource_lifecycle.shutdown_status()
            assert all(status.values())
            assert built.resources.outbox_repair_owner is not None
            assert resources.runtime_engine.pool.checkedout() == 0
            assert resources.probe_engine.pool.checkedout() == 0
            assert resources.purge_engine.pool.checkedout() == 0
        finally:
            stop.set()
            await task
            if built.resource_lifecycle.engine_disposal_is_safe():
                resources.runtime_engine.dispose()
                resources.probe_engine.dispose()
                resources.purge_engine.dispose()
    asyncio.run(scenario())


def test_native_committed_outbox_consumer_failure_blocks_clean_disposal(owner_engine, sessions):
    from gpu_marketplace.manager.__main__ import ManagerRuntimeOutcomeObserver
    from gpu_marketplace.repositories.outbox_delivery import (
        FencedUpdated,
        FixedTestClock,
        OutboxDelivery,
        reported_settlement_operation,
    )
    from gpu_marketplace.manager.outbox_http import decide_dispatch_observation
    from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork, MANAGER_IDENTITY
    seeded = repair._seed_for_repair(owner_engine,state='PENDING')
    async def scenario():
        admission = _admission(_budget(),BoundedExecutor(max_workers=2,max_pending=1),BoundedExecutor(max_workers=1,max_pending=0))
        observer = ManagerRuntimeOutcomeObserver(admission)
        def passive(resources):
            async def run(context):
                await context.stop_event.wait()
            return run
        built = AdmissionManagerComposition(admission=admission,runner_factories={group:passive for group in ManagerGroup},phase2_readiness_operation=lambda report:None,outcome_owner_drain=observer.drain,on_outcome=observer.receive,candidate_observation_seconds=1,deadline_observation_seconds=1)
        unit = PostgresUnitOfWork(sessions,identity=MANAGER_IDENTITY,lock_timeout_ms=1000,statement_timeout_ms=5000)
        delivery = OutboxDelivery(unit,owner='native-consumer-test',lease=timedelta(seconds=30),scan_limit=1,test_clock=FixedTestClock(repair.STARTED_AT+timedelta(seconds=2)))
        primary = RuntimeError('isolated native consumer failure')
        def failed_consumer(outcome):
            assert type(outcome) is FencedUpdated
            raise primary
        fenced = built.resources.outbox.wrap_fenced_delivery(delivery)
        settle_operation = reported_settlement_operation(
            delivery, decide=decide_dispatch_observation, consume=failed_consumer
        )
        settle_port = built.resources.outbox.wrap_settlement(settle_operation)
        try:
            due = await fenced.locate_due(after=None, bound=1)
            assert due.candidates
            claimed = await fenced.claim_candidate(due.candidates[0])
            assert claimed is not None
            assert str(claimed.event_id) == seeded.event_id
            with pytest.raises(RuntimeError) as raised:
                await settle_port(claimed,DispatchObservation(DispatchObservationKind.ACCEPTED,202))
            assert raised.value is primary
            assert primary.outbox_outcome.state == 'ACKED'
            assert primary.outbox_outcome.request.event_id == claimed.event_id
            assert repair._row(owner_engine,seeded.event_id)['state'] == 'ACKED'
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed:
                await built.resource_lifecycle.cleanup_before_start()
            assert failed.value.unresolved_completions[0].outcome.error is primary
            assert admission.snapshot().db_ownership_complete
            assert admission.snapshot().used.database_connections == 0
            assert not built.resource_lifecycle.shutdown_status()['outcome_delivery_complete']
            assert not built.resource_lifecycle.engine_disposal_is_safe()
            assert sessions.kw['bind'].pool.checkedout() == 0
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())
