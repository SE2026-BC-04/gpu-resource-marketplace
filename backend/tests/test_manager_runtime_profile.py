"""Strict disposable runtime profile projection; no production settings defaults."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path

import pytest

from gpu_marketplace.manager.runtime_profile import (
    ManagerRuntimeProfileError, build_runtime_resources, load_runtime_profile,
    validate_runtime_profile,
)


def runtime_profile_values():
    """Explicit isolated fixture values, never runtime defaults."""
    return {
        'profile': 'TEST_PROFILE',
        'migration_directory': str(Path(__file__).resolve().parents[1] / 'migrations'),
        'resource_budget': {
            'capacity': {'executor_slots': 4, 'database_connections': 4, 'outstanding_operations': 4},
            'reservations': {lane: {'executor_slots': 1, 'database_connections': 1, 'outstanding_operations': 1}
                for lane in ('scheduler', 'outbox', 'finalization_candidate', 'finalization_deadline')},
        },
        'executors': {'general': {'max_workers': 2, 'max_pending': 0},
            'candidate': {'max_workers': 1, 'max_pending': 0},
            'deadline': {'max_workers': 1, 'max_pending': 0}},
        'database': {'pool_size': 4, 'max_overflow': 0, 'pool_timeout_seconds': 1,
            'connect_timeout_seconds': 1, 'lock_timeout_ms': 50, 'statement_timeout_ms': 500},
        'purge_database': {'pool_size': 1, 'max_overflow': 0, 'pool_timeout_seconds': 1,
            'connect_timeout_seconds': 1, 'lock_timeout_ms': 50, 'statement_timeout_ms': 500},
        'retention_purge': {'scan_bound': 2, 'max_per_cycle': 1},
        'readiness': {'connect_timeout_seconds': 1, 'pool_timeout_seconds': 1,
            'lock_timeout_ms': 50, 'statement_timeout_ms': 500},
        'observation': {'candidate_seconds': 1, 'deadline_seconds': 1},
        'signer': {'proof_ttl_seconds': 10, 'nonce_lifetime_seconds': 5, 'http_timeout_seconds': 1,
            'max_response_bytes': 4096, 'retry_spacing_seconds': 1},
        'scheduler': {'max_listings': 2, 'initial_scan_immediately': True, 'scan_interval_seconds': 2},
        'outbox': {'owner': 'isolated-manager', 'lease_seconds': 30, 'scan_limit': 2,
            'scan_budget_seconds': 1,
            'base_url': 'http://simulator:8080', 'max_request_bytes': 4096, 'max_response_bytes': 4096},
        'repair': {'max_jobs': 2, 'max_repairs': 2, 'max_pending': 2,
            'lease_seconds': 30, 'repair_budget': 2, 'backoff_seconds': 2},
        'finalization': {'max_bytes': 4096, 'max_depth': 8, 'candidate_scan_bound': 2,
            'due_scan_bound': 2, 'acknowledgement_capacity': 2, 'acknowledgement_max_attempts': 2},
    }


def test_profile_requires_every_explicit_section_and_field():
    values = runtime_profile_values()
    for section in values:
        missing = copy.deepcopy(values)
        del missing[section]
        with pytest.raises(ManagerRuntimeProfileError):
            validate_runtime_profile(missing)
    for section in ('database', 'purge_database', 'retention_purge', 'readiness', 'observation', 'signer', 'scheduler', 'outbox', 'repair', 'finalization'):
        for field in values[section]:
            missing = copy.deepcopy(values)
            del missing[section][field]
            with pytest.raises(ManagerRuntimeProfileError):
                validate_runtime_profile(missing)


@pytest.mark.parametrize('profile', ['APPROVED_PRODUCTION', 'BENCHMARK_CANDIDATE', '', None])
def test_only_explicit_test_profile_is_projected(profile):
    values = runtime_profile_values()
    values['profile'] = profile
    with pytest.raises(ManagerRuntimeProfileError):
        validate_runtime_profile(values)


@pytest.mark.parametrize('value', [True, 0, -1, float('nan'), float('inf'), '1'])
def test_invalid_numeric_inputs_fail_closed_without_values(value):
    values = runtime_profile_values()
    values['signer']['http_timeout_seconds'] = value
    with pytest.raises(ManagerRuntimeProfileError) as raised:
        validate_runtime_profile(values)
    assert raised.value.path == 'signer.http_timeout_seconds'


def test_extra_fields_duplicate_json_and_credentials_are_rejected(tmp_path):
    values = runtime_profile_values()
    values['dispatch_token'] = 'do-not-expose-credential'
    with pytest.raises(ManagerRuntimeProfileError) as raised:
        validate_runtime_profile(values)
    assert 'do-not-expose' not in str(raised.value)
    target = tmp_path / 'profile.json'
    target.write_text('{"profile":"TEST_PROFILE","profile":"APPROVED_PRODUCTION"}', encoding='utf-8')
    with pytest.raises(ManagerRuntimeProfileError):
        load_runtime_profile(target)


def test_profile_is_deeply_immutable_and_does_not_retain_input():
    values = runtime_profile_values()
    profile = validate_runtime_profile(values)
    values['scheduler']['max_listings'] = 999
    assert profile.scheduler['max_listings'] == 2
    with pytest.raises(TypeError):
        profile.scheduler['max_listings'] = 999
    with pytest.raises(TypeError):
        profile.executors['general']['max_workers'] = 999


@pytest.mark.parametrize('change', ['pool', 'reservation', 'physical_capacity', 'workers', 'timeout'])
def test_cross_resource_constraints_checked_before_construction(change):
    values = runtime_profile_values()
    if change == 'pool':
        values['database']['pool_size'] = 1
    elif change == 'reservation':
        values['resource_budget']['capacity']['database_connections'] = 3
    elif change == 'physical_capacity':
        values['resource_budget']['capacity']['executor_slots'] = 5
    elif change == 'workers':
        values['executors']['general']['max_workers'] = 1
    else:
        values['database']['lock_timeout_ms'] = values['database']['statement_timeout_ms']
    with pytest.raises(ManagerRuntimeProfileError):
        validate_runtime_profile(values)


def test_resources_share_one_owner_with_real_isolated_pools_and_no_db_connect(monkeypatch):
    from sqlalchemy.engine import Engine
    from gpu_marketplace.manager.bounded_executor import ExecutorAdmissionOwnedError
    from gpu_marketplace.manager.resource_admission import ManagerResourceLane
    async def scenario():
        monkeypatch.setattr(Engine, 'connect', lambda _: pytest.fail('projection must not open DB'))
        resources = await build_runtime_resources(validate_runtime_profile(runtime_profile_values()),
            database_url='postgresql+psycopg://gpm_manager_app:test-only@localhost/disposable',
            purge_database_url='postgresql+psycopg://gpm_purge_app:test-only@localhost/disposable',
            dispatch_token='A' * 43)
        try:
            assert len(resources.admission.executors) == 3
            assert resources.runtime_engine.url == resources.probe_engine.url
            assert resources.purge_engine.url.username == 'gpm_purge_app'
            assert resources.purge_engine is not resources.runtime_engine
            assert resources.admission.snapshot().accepted_operations == 0
            for executor in resources.admission.executors:
                with pytest.raises(ExecutorAdmissionOwnedError):
                    executor.submit(lambda: None)
            assert set(resources.profile.resource_budget.reservations) == set(ManagerResourceLane)
        finally:
            await resources.close_unstarted()
    asyncio.run(scenario())


def test_invalid_credentials_do_not_construct_any_engine(monkeypatch):
    import gpu_marketplace.manager.runtime_profile as module
    monkeypatch.setattr(module, 'create_engine', lambda *a, **k: pytest.fail('must validate first'))
    async def scenario():
        with pytest.raises(ManagerRuntimeProfileError):
            await build_runtime_resources(validate_runtime_profile(runtime_profile_values()),
                database_url='postgresql+psycopg://owner:secret@localhost/db',
                purge_database_url='postgresql+psycopg://gpm_purge_app:purge@localhost/db',
                dispatch_token='secret')
    asyncio.run(scenario())


@pytest.mark.parametrize('purge_url', [
    'postgresql+psycopg://gpm_manager_app:secret@localhost/db',
    'postgresql+psycopg://gpm_purge_app@localhost/db',
    'postgresql+psycopg://gpm_purge_app:secret@localhost/other',
])
def test_purge_runtime_url_requires_distinct_native_login_on_same_database(monkeypatch, purge_url):
    import gpu_marketplace.manager.runtime_profile as module
    monkeypatch.setattr(module, 'create_engine', lambda *a, **k: pytest.fail('must validate both identities before pool construction'))

    async def scenario():
        with pytest.raises(ManagerRuntimeProfileError) as raised:
            await build_runtime_resources(
                validate_runtime_profile(runtime_profile_values()),
                database_url='postgresql+psycopg://gpm_manager_app:manager@localhost/db',
                purge_database_url=purge_url,
                dispatch_token='A' * 43,
            )
        assert raised.value.path == 'assembly_inputs'
        assert 'secret' not in str(raised.value)
        assert raised.value.__context__ is None

    asyncio.run(scenario())

def test_bad_migration_path_is_redacted_before_engine_creation(monkeypatch):
    import gpu_marketplace.manager.runtime_profile as module
    values = runtime_profile_values()
    values['migration_directory'] = 'never-render-this-path/no-such-directory'
    monkeypatch.setattr(module, 'create_engine', lambda *a, **k: pytest.fail('must validate script first'))
    async def scenario():
        with pytest.raises(ManagerRuntimeProfileError) as raised:
            await build_runtime_resources(validate_runtime_profile(values),
                database_url='postgresql+psycopg://gpm_manager_app:test-only@localhost/disposable',
                purge_database_url='postgresql+psycopg://gpm_purge_app:test-only@localhost/disposable',
                dispatch_token='A' * 43)
        assert 'never-render' not in str(raised.value)
        assert raised.value.__context__ is None
    asyncio.run(scenario())


def test_partial_executor_initialization_closes_all_empty_resources(monkeypatch):
    import gpu_marketplace.manager.runtime_profile as module
    from gpu_marketplace.manager.bounded_executor import ExecutorLifecycle
    real_executor = module.BoundedExecutor
    engines, pools = [], []
    class Engine:
        disposed = False
        def dispose(self):
            self.disposed = True
    def engine(*a, **k):
        value = Engine()
        engines.append(value)
        return value
    def executor(**kwargs):
        if pools:
            raise RuntimeError('do-not-render-partial-initialization-input')
        value = real_executor(**kwargs)
        pools.append(value)
        return value
    monkeypatch.setattr(module, 'create_engine', engine)
    monkeypatch.setattr(module, 'create_probe_engine', engine)
    monkeypatch.setattr(module, 'BoundedExecutor', executor)
    async def scenario():
        with pytest.raises(ManagerRuntimeProfileError) as raised:
            await build_runtime_resources(validate_runtime_profile(runtime_profile_values()),
                database_url='postgresql+psycopg://gpm_manager_app:test-only@localhost/disposable',
                purge_database_url='postgresql+psycopg://gpm_purge_app:test-only@localhost/disposable',
                dispatch_token='A' * 43)
        assert 'do-not-render' not in str(raised.value)
        assert raised.value.__context__ is None
        assert len(engines) == 3 and all(value.disposed for value in engines)
        assert len(pools) == 1 and pools[0].snapshot().lifecycle is ExecutorLifecycle.CLOSED
    asyncio.run(scenario())


def test_runtime_entrypoint_assembles_real_factories_and_canonical_owner():
    from gpu_marketplace.manager.__main__ import assemble_runtime_composition
    from gpu_marketplace.manager.supervisor import ManagerGroup
    async def scenario():
        resources = await build_runtime_resources(validate_runtime_profile(runtime_profile_values()), database_url='postgresql+psycopg://gpm_manager_app:p@localhost/test', purge_database_url='postgresql+psycopg://gpm_purge_app:q@localhost/test', dispatch_token='A'*43)
        try:
            built = assemble_runtime_composition(resources)
            supervisor = built.build_supervisor(stop_event=asyncio.Event())
            assert built.resources._admission is resources.admission
            assert built.resource_lifecycle.admission is resources.admission
            assert built.resources.readiness_probe._admission is resources.admission
            assert built.resources.outbox_repair_owner is not None
            assert built.resources.job_purge_owner is not None
            assert set(built._runner_factories) == set(ManagerGroup)
            assert resources.admission.snapshot().accepted_operations == 0
            await built.resource_lifecycle.cleanup_before_start()
            assert built.resource_lifecycle.engine_disposal_is_safe()
        finally:
            resources.runtime_engine.dispose()
            resources.probe_engine.dispose()
            resources.purge_engine.dispose()
    asyncio.run(scenario())


def test_default_entrypoint_refuses_profile_without_disposable_authorization(monkeypatch):
    from gpu_marketplace.manager import __main__ as main
    monkeypatch.setenv('GPU_MARKETPLACE_MANAGER_RUNTIME_PROFILE', 'not-read-before-authorization')
    monkeypatch.delenv('GPU_MARKETPLACE_MANAGER_DISPOSABLE_TEST_PROFILE', raising=False)
    with pytest.raises(ManagerRuntimeProfileError):
        asyncio.run(main.main())


def test_production_observer_retains_failed_outbox_business_consumption():
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from gpu_marketplace.manager.__main__ import ManagerRuntimeOutcomeObserver
    from gpu_marketplace.manager.composition import AdmissionManagerComposition
    from gpu_marketplace.manager.supervisor import ManagerGroup
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
    from gpu_marketplace.repositories.outbox_delivery import OutboxDelivery, FencedClaim, FencedUpdated, SettlementRequest, Acknowledged, reported_settlement_operation
    from test_manager_resource_admission import _admission, _budget
    from test_manager_outbox_executor import _clean_uow_report
    async def scenario():
        admission = _admission(_budget(), BoundedExecutor(max_workers=2,max_pending=1), BoundedExecutor(max_workers=1,max_pending=0))
        observer = ManagerRuntimeOutcomeObserver(admission)
        def passive(resources):
            async def run(context):
                await context.stop_event.wait()
            return run
        built = AdmissionManagerComposition(admission=admission,runner_factories={group:passive for group in ManagerGroup},phase2_readiness_operation=_clean_uow_report,outcome_owner_drain=observer.drain,on_outcome=observer.receive,candidate_observation_seconds=1,deadline_observation_seconds=1)
        now = datetime.now(timezone.utc)
        claim = FencedClaim(uuid4(),uuid4(),'test',1,1,now+timedelta(seconds=30),now,now+timedelta(seconds=120),'{}')
        outcome = FencedUpdated(SettlementRequest(claim.event_id,claim.attempt_id,claim.owner,claim.lease_version,Acknowledged()),'ACKED')
        primary = RuntimeError('isolated business consumer fault')
        delivery = object.__new__(OutboxDelivery)
        def settle(claim, decision, *, report):
            _clean_uow_report(report)
            return outcome
        delivery.settle = settle
        def consume(value):
            assert value is outcome
            raise primary
        operation = reported_settlement_operation(delivery,decide=lambda claim, observation:Acknowledged(),consume=consume)
        try:
            with pytest.raises(RuntimeError) as caught:
                await built.resources.outbox.wrap_settlement(operation)(claim, object())
            assert caught.value is primary
            assert primary.outbox_outcome is outcome
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed:
                await built.resource_lifecycle.cleanup_before_start()
            assert failed.value.unresolved_completions[0].outcome.error is primary
            assert admission.snapshot().db_ownership_complete
            assert not built.resource_lifecycle.shutdown_status()['outcome_delivery_complete']
            assert not built.resource_lifecycle.engine_disposal_is_safe()
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())
