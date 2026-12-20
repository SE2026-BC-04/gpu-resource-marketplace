from pathlib import Path

import inspect
import xml.etree.ElementTree as ET

import pytest

from gpu_marketplace.manager import composition
from gpu_marketplace.manager.supervisor import ManagerGroup
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401


def test_builder_requires_all_explicit_dependencies():
    builder = composition.build_postgres_manager_composition
    assert all(p.default is inspect.Parameter.empty for p in inspect.signature(builder).parameters.values())
    with pytest.raises(TypeError):
        builder()


def test_builder_rejects_incomplete_runner_factories_before_constructing_resources():
    with pytest.raises(composition.ManagerCompositionError):
        composition.build_postgres_manager_composition(
            admission=None, runner_factories={ManagerGroup.SCHEDULING_ALLOCATION: lambda _: None},
            probe_engine=None, migration_script=None, probe_budgets=None,
            outcome_owner_drain=None, on_outcome=None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
        )


def test_builder_uses_injected_owner_and_real_readiness_operation():
    import asyncio
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
    from test_manager_resource_admission import _admission, _budget

    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        async def drain():
            pass
        engine = create_engine('postgresql+psycopg://localhost/test')
        built = composition.build_postgres_manager_composition(
            admission=owner, runner_factories={g: lambda _: None for g in ManagerGroup},
            probe_engine=engine, migration_script=ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
        )
        assert built.resources._admission is owner
        assert built.phase2_readiness_probe._admission is owner
        assert type(built.phase2_readiness_probe._operation) is PostgresPhase2ReadinessOperation
        await built.resource_lifecycle.cleanup_before_start()
        assert built.resource_lifecycle.engine_disposal_is_safe()
        engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize('case', ['clean', 'invalidated', 'unresolved', 'missing', 'duplicate'])
def test_builder_readiness_cleanup_controls_shutdown(case, monkeypatch):
    import asyncio
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.common.uow_cleanup import CleanupDisposition as D, CleanupEvidence as E, UowCleanupReport
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.resource_admission import ManagerResourceOwnershipError
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
    from test_manager_resource_admission import _admission, _budget

    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        original_submit_db = owner.submit_db
        submitted = []
        def submit_db(*args, **kwargs):
            submitted.append(True)
            return original_submit_db(*args, **kwargs)
        monkeypatch.setattr(owner, 'submit_db', submit_db)
        def probe(self, sink):
            if case == 'missing':
                return
            disposition = {'clean': D.CLEAN, 'invalidated': D.INVALIDATED, 'unresolved': D.UNRESOLVED, 'duplicate': D.CLEAN}[case]
            evidence = {E.SESSION_CLOSED, E.CHECKOUT_ENDED} if disposition in {D.CLEAN, D.INVALIDATED} else set()
            if disposition is D.INVALIDATED:
                evidence.add(E.PHYSICAL_DISCARD)
            report = UowCleanupReport(disposition, frozenset(evidence))
            sink(report)
            if case == 'duplicate':
                sink(UowCleanupReport(D.UNRESOLVED, frozenset()))
        monkeypatch.setattr(PostgresPhase2ReadinessOperation, '__call__', probe)
        async def drain():
            pass
        engine = create_engine('postgresql+psycopg://localhost/test')
        built = composition.build_postgres_manager_composition(
            admission=owner, runner_factories={g: lambda _: None for g in ManagerGroup},
            probe_engine=engine, migration_script=ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
        )
        if case in {'missing', 'unresolved'}:
            with pytest.raises(ManagerResourceOwnershipError):
                await built.phase2_readiness_probe()
        else:
            try:
                await built.phase2_readiness_probe()
            except Exception:
                if case != 'duplicate':
                    raise
        assert submitted == [True]
        if case in {'clean', 'invalidated'}:
            await built.resource_lifecycle.cleanup_before_start()
            assert built.resource_lifecycle.engine_disposal_is_safe()
        else:
            with pytest.raises(ManagerResourceOwnershipError):
                await built.resource_lifecycle.cleanup_before_start()
            assert not built.resource_lifecycle.engine_disposal_is_safe()
        engine.dispose()
    asyncio.run(scenario())



def test_entrypoint_uses_injected_engine_for_probe_and_disposal(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from gpu_marketplace.manager import __main__ as main
    engine = SimpleNamespace(dispose=lambda: None)
    seen = []
    monkeypatch.setattr(main, 'Settings', lambda: SimpleNamespace(log_level='INFO', database_url='unused'))
    monkeypatch.setattr(main, 'configure_logging', lambda _: None)
    monkeypatch.setattr(main, 'create_engine', lambda _: pytest.fail('must reuse injected engine'))
    async def run_manager(**kwargs):
        seen.append(kwargs['database_probe']())
    monkeypatch.setattr(main, 'run_manager', run_manager)
    monkeypatch.setattr(main, 'database_is_ready', lambda value: value is engine)
    asyncio.run(main.run(engine=engine))
    assert seen == [True]


def test_real_runner_factory_map_uses_one_resource_owner():
    calls = []
    class Resources:
        def create_postgres_signer_readiness_provider(self, **kwargs):
            calls.append(('signer', self, kwargs))
            return 'signer-port'
        def create_postgres_scheduler_runner(self, **kwargs):
            calls.append(('scheduler', self, kwargs))
            return 'scheduler-runner'
        def create_postgres_job_purge_owner(self, **kwargs):
            calls.append(('purge-owner', self, kwargs))
            return 'purge-owner'
        def create_simulator_outbox_runner(self, **kwargs):
            calls.append(('outbox', self, kwargs))
            return 'outbox-runner'
        def create_postgres_finalization_runner(self, **kwargs):
            calls.append(('finalization', self, kwargs))
            return 'finalization-runner'
    resources = Resources()
    factories = composition.postgres_runner_factories(
        signer_inputs={'sessions': 'sessions'}, scheduler_inputs={
            'max_listings': 2, 'job_purge_owner_inputs': {'max_scan': 4},
        },
        outbox_inputs={'owner': 'test'}, finalization_inputs={'max_bytes': 8},
    )
    assert factories[ManagerGroup.SCHEDULING_ALLOCATION](resources) == 'scheduler-runner'
    assert factories[ManagerGroup.OUTBOX_DISPATCH_RETRY](resources) == 'outbox-runner'
    assert factories[ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE](resources) == 'finalization-runner'
    assert all(call[1] is resources for call in calls)
    scheduler_call = next(call for call in calls if call[0] == 'scheduler')
    assert scheduler_call[2]['signer_readiness'] == 'signer-port'
    assert scheduler_call[2]['job_purge_owner'] == 'purge-owner'


def test_production_builder_can_assemble_landed_runner_map():
    import inspect
    assert 'runner_factories' not in inspect.signature(composition.build_production_manager).parameters
    assert all(p.default is inspect.Parameter.empty for p in inspect.signature(composition.build_production_manager).parameters.values())


def test_builder_retains_probe_engine_for_entrypoint_shutdown():
    import asyncio
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from test_manager_resource_admission import _admission, _budget
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        engine = create_engine('postgresql+psycopg://localhost/test')
        async def drain(): pass
        built = composition.build_postgres_manager_composition(
            admission=owner, runner_factories={g: lambda _: None for g in ManagerGroup},
            probe_engine=engine, migration_script=ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
        )
        assert built.probe_engine is engine
        await built.resource_lifecycle.cleanup_before_start()
        engine.dispose()
    asyncio.run(scenario())


@pytest.mark.parametrize('mode', ['clean', 'unresolved', 'same', 'dispose_error'])
def test_entrypoint_disposes_probe_and_runtime_only_after_ownership_barrier(mode, monkeypatch):
    from types import SimpleNamespace
    from gpu_marketplace.manager import __main__ as main
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.composition import AdmissionManagerLifecycle
    from test_manager_resource_admission import _admission, _budget
    import asyncio

    class Engine:
        def __init__(self, fail=False):
            self.calls = 0
            self.fail = fail
        def dispose(self):
            self.calls += 1
            if self.fail:
                raise ValueError('dispose failed')

    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        async def drain(): pass
        lifecycle = AdmissionManagerLifecycle(owner, drain)
        if mode == 'unresolved':
            from gpu_marketplace.manager.resource_admission import ManagerResourceLane, ManagerResourceVector, ManagerResourceOwnershipError
            handle = owner.submit_db(
                ManagerResourceLane.SCHEDULER, ManagerResourceVector(1, 1, 1),
                lambda _sink: None, on_outcome=lambda _: None,
            )
            await handle.wait()
            with pytest.raises(ManagerResourceOwnershipError):
                await lifecycle.cleanup_before_start()
            assert owner.snapshot().db_ownership_complete is False
        else:
            await lifecycle.cleanup_before_start()
        runtime = Engine(fail=mode == 'dispose_error')
        probe = runtime if mode == 'same' else Engine()
        comp = SimpleNamespace(resource_lifecycle=lifecycle, probe_engine=probe)
        monkeypatch.setattr(main, 'Settings', lambda: SimpleNamespace(log_level='INFO', database_url='unused'))
        monkeypatch.setattr(main, 'configure_logging', lambda _: None)
        monkeypatch.setattr(main, 'signal', SimpleNamespace(SIGINT=None, SIGTERM=None))
        async def manager(**kwargs):
            if mode == 'dispose_error':
                raise RuntimeError('primary failure')
        monkeypatch.setattr(main, 'run_manager', manager)
        if mode == 'dispose_error':
            with pytest.raises(RuntimeError, match='primary failure') as error:
                await main.run(composition=comp, engine=runtime)
            assert any('Engine disposal also failed' in note for note in error.value.__notes__)
        else:
            await main.run(composition=comp, engine=runtime)
        assert runtime.calls == (0 if mode == 'unresolved' else 1)
        assert probe.calls == (0 if mode == 'unresolved' else 1)
    asyncio.run(scenario())


def test_partial_factory_failure_closes_canonical_owner(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
    from gpu_marketplace.manager.service import run_manager
    from test_manager_resource_admission import _admission, _budget

    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        async def drain(): pass
        def fail(_resources):
            raise RuntimeError('factory failed')
        def unused(_resources):
            async def runner(_context): pass
            return runner
        engine = create_engine('postgresql+psycopg://localhost/test')
        factories = {group: unused for group in ManagerGroup}
        factories[ManagerGroup.OUTBOX_DISPATCH_RETRY] = fail
        built = composition.build_postgres_manager_composition(
            admission=owner, runner_factories=factories, probe_engine=engine,
            migration_script=ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
        )
        with pytest.raises(RuntimeError, match='factory failed'):
            await run_manager(settings=SimpleNamespace(), database_probe=lambda: pytest.fail('probe must not run'), composition=built)
        assert built.resource_lifecycle.engine_disposal_is_safe()
        assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)
        engine.dispose()
    asyncio.run(scenario())


def test_runtime_assembly_rejects_mismatched_readiness_database():
    from sqlalchemy import create_engine
    runtime = create_engine('postgresql+psycopg://gpm_manager_app:p@localhost/runtime')
    probe = create_engine('postgresql+psycopg://gpm_manager_app:p@localhost/other')
    purge = create_engine('postgresql+psycopg://gpm_purge_app:q@localhost/runtime')
    try:
        with pytest.raises(ValueError, match='database'):
            composition.build_engine_bound_manager(
                runtime_engine=runtime, probe_engine=probe, purge_engine=purge, admission=None,
                migration_script=None, probe_budgets=None, outcome_owner_drain=None,
                on_outcome=None, candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
                lock_timeout_ms=1, statement_timeout_ms=1,
                purge_lock_timeout_ms=1, purge_statement_timeout_ms=2,
                purge_scan_bound=2, purge_max_per_cycle=1, signer_inputs={},
                scheduler_inputs={}, outbox_inputs={}, finalization_inputs={},
            )
    finally:
        runtime.dispose()
        probe.dispose()
        purge.dispose()


def test_runtime_assembly_binds_all_database_ports_to_one_engine(monkeypatch):
    from sqlalchemy import create_engine
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    captured = {}
    monkeypatch.setattr(composition, 'build_production_manager', lambda **kw: captured.update(kw) or captured)
    engine = create_engine('postgresql+psycopg://gpm_manager_app:password@localhost/test')
    probe = create_engine('postgresql+psycopg://gpm_manager_app:password@localhost/test')
    purge = create_engine('postgresql+psycopg://gpm_purge_app:purge@localhost/test')
    try:
        composition.build_engine_bound_manager(
            runtime_engine=engine, probe_engine=probe, purge_engine=purge, admission=None,
            migration_script=None, probe_budgets=None, outcome_owner_drain=None,
            on_outcome=None, candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
            lock_timeout_ms=1, statement_timeout_ms=1,
            purge_lock_timeout_ms=1, purge_statement_timeout_ms=2,
            purge_scan_bound=2, purge_max_per_cycle=1, signer_inputs={},
            scheduler_inputs={}, outbox_inputs={'base_url': 'http://simulator:8080', 'config': ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')}, finalization_inputs={},
        )
        assert type(captured['signer_inputs']['transport']) is SignerProofHttpTransport
        sessions = captured['signer_inputs']['sessions']
        assert sessions is captured['finalization_inputs']['sessions']
        assert sessions.kw['bind'] is engine
        assert captured['scheduler_inputs']['unit_of_work'] is captured['outbox_inputs']['unit_of_work']
        assert captured['scheduler_inputs']['unit_of_work']._sessions is sessions
        purge_inputs = captured['scheduler_inputs']['job_purge_owner_inputs']
        assert purge_inputs['manager_unit_of_work'] is captured['scheduler_inputs']['unit_of_work']
        assert purge_inputs['purge_provider']._uow._sessions.kw['bind'] is purge
    finally:
        engine.dispose()
        probe.dispose()
        purge.dispose()


def test_engine_bound_entrypoint_passes_real_assembly_to_run(monkeypatch):
    import asyncio
    from gpu_marketplace.manager import __main__ as main
    engine = object()
    built = object()
    seen = []
    monkeypatch.setattr(main, 'build_engine_bound_manager', lambda **kw: seen.append(kw) or built)
    async def run(**kwargs):
        seen.append(kwargs)
    monkeypatch.setattr(main, 'run', run)
    asyncio.run(main.run_engine_bound(runtime_engine=engine, composition_inputs={'probe_engine': 'probe'}))
    assert seen == [{'runtime_engine': engine, 'probe_engine': 'probe'}, {'composition': built, 'engine': engine}]


def test_signer_transport_rejects_missing_real_http_port():
    from gpu_marketplace.manager.signer_readiness import SignerReadinessVerifier
    with pytest.raises(TypeError, match='transport'):
        SignerReadinessVerifier(keys=object(), transport=None, proof_ttl_seconds=1,
            nonce_lifetime_seconds=1, http_timeout_seconds=1, max_response_bytes=1,
            retry_spacing_seconds=1)


def test_signer_http_transport_sends_bearer_without_redirect_and_bounds_body():
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    requests = []
    def reply(request):
        requests.append(request)
        return httpx.Response(200, content=b'abcdef')
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    transport = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
        transport=httpx.MockTransport(reply), isolated_test_only=True)
    result = transport.post_signer_proof(body=b'{}', timeout_seconds=1, max_response_bytes=3)
    assert result.status == 200 and result.body == b'abcd'
    assert len(requests) == 1 and requests[0].url.path == '/internal/v1/signer-proof'
    assert requests[0].headers['authorization'] == 'Bearer ' + 'A' * 43


def test_signer_http_transport_total_timeout_and_no_redirect():
    import asyncio
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    calls = []
    async def redirect(request):
        calls.append(request.url.path)
        return httpx.Response(307, headers={'location': 'http://other.invalid/secret'})
    transport = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
        transport=httpx.MockTransport(redirect), isolated_test_only=True)
    assert transport.post_signer_proof(body=b'{}', timeout_seconds=1, max_response_bytes=8).status == 307
    assert calls == ['/internal/v1/signer-proof']
    async def slow(request):
        await asyncio.sleep(1)
        return httpx.Response(200)
    transport = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
        transport=httpx.MockTransport(slow), isolated_test_only=True)
    with pytest.raises(TimeoutError):
        transport.post_signer_proof(body=b'{}', timeout_seconds=0.01, max_response_bytes=8)


def test_signer_http_transport_bounds_stream_and_closes_it():
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    class Stream(httpx.AsyncByteStream):
        closed = False
        async def __aiter__(self):
            yield b'ab'
            yield b'cdefgh'
            pytest.fail('must stop reading after the limit')
        async def aclose(self):
            self.closed = True
    stream = Stream()
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    transport = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)), isolated_test_only=True)
    assert transport.post_signer_proof(body=b'{}', timeout_seconds=1, max_response_bytes=3).body == b'abcd'
    assert stream.closed


def test_engine_bound_assembly_constructs_all_landed_runners():
    import asyncio
    from datetime import timedelta
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from test_manager_resource_admission import _admission, _budget

    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        url = 'postgresql+psycopg://gpm_manager_app:password@localhost/test'
        runtime, probe = create_engine(url), create_engine(url)
        purge = create_engine('postgresql+psycopg://gpm_purge_app:purge@localhost/test')
        async def drain(): pass
        config = ManagerPhase2Config(dispatch_token='A' * 43, database_url=url)
        built = composition.build_engine_bound_manager(
            runtime_engine=runtime, probe_engine=probe, purge_engine=purge, admission=owner,
            migration_script=ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
            lock_timeout_ms=1, statement_timeout_ms=1,
            purge_lock_timeout_ms=1, purge_statement_timeout_ms=2,
            purge_scan_bound=2, purge_max_per_cycle=1,
            signer_inputs={'proof_ttl_seconds': 1, 'nonce_lifetime_seconds': 1, 'http_timeout_seconds': 1, 'max_response_bytes': 1024, 'retry_spacing_seconds': 1},
            scheduler_inputs={'max_listings': 1, 'initial_scan_immediately': True, 'scan_interval_seconds': 2, 'is_transient_failure': lambda _: False},
            outbox_inputs={'owner': 'disposable-test', 'lease': timedelta(seconds=30), 'scan_limit': 1, 'scan_budget_seconds': 1, 'base_url': 'http://simulator:8080', 'config': config, 'max_request_bytes': 4096, 'max_response_bytes': 4096, 'consume': lambda _: None},
            finalization_inputs={'max_bytes': 4096, 'max_depth': 8, 'candidate_scan_bound': 1, 'due_scan_bound': 1, 'acknowledgement_capacity': 1, 'acknowledgement_max_attempts': 1},
        )
        supervisor = built.build_supervisor(stop_event=asyncio.Event())
        assert set(supervisor._runners) == set(ManagerGroup)
        assert built.resource_lifecycle.admission is owner
        assert built.resources.job_purge_owner is not None
        assert built.resources.job_purge_owner.admission is owner
        assert built.purge_engine is purge
        await built.resource_lifecycle.cleanup_before_start()
        assert built.resource_lifecycle.engine_disposal_is_safe()
        runtime.dispose()
        probe.dispose()
        purge.dispose()
    asyncio.run(scenario())


def test_engine_bound_assembly_rejects_manager_config_for_another_database():
    from sqlalchemy import create_engine
    from gpu_marketplace.manager.config import ManagerPhase2Config
    url = 'postgresql+psycopg://gpm_manager_app:password@localhost/test'
    runtime, probe = create_engine(url), create_engine(url)
    purge = create_engine('postgresql+psycopg://gpm_purge_app:purge@localhost/test')
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/other')
    try:
        with pytest.raises(ValueError, match='database'):
            composition.build_engine_bound_manager(runtime_engine=runtime, probe_engine=probe, purge_engine=purge,
                admission=None, migration_script=None, probe_budgets=None, outcome_owner_drain=None,
                on_outcome=None, candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
                lock_timeout_ms=1, statement_timeout_ms=1,
                purge_lock_timeout_ms=1, purge_statement_timeout_ms=2,
                purge_scan_bound=2, purge_max_per_cycle=1, signer_inputs={}, scheduler_inputs={},
                outbox_inputs={'base_url': 'http://simulator:8080', 'config': config}, finalization_inputs={})
    finally:
        runtime.dispose()
        probe.dispose()
        purge.dispose()


@pytest.mark.parametrize('purge_url', [
    'postgresql+psycopg://gpm_purge_app@localhost/test',
    'postgresql+psycopg://gpm_purge_app:purge@localhost/test?sslmode=verify-full',
])
def test_engine_bound_assembly_rejects_uncredentialed_or_mismatched_purge_connection(purge_url, monkeypatch):
    from sqlalchemy import create_engine
    from gpu_marketplace.manager import composition
    from gpu_marketplace.manager.config import ManagerPhase2Config

    manager_url = 'postgresql+psycopg://gpm_manager_app:manager@localhost/test'
    runtime, probe, purge = (create_engine(url) for url in (manager_url, manager_url, purge_url))
    monkeypatch.setattr(
        composition, 'build_production_manager',
        lambda **_: pytest.fail('invalid purge identity reached production composition'),
    )
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url=manager_url)
    try:
        with pytest.raises(ValueError, match='separate gpm_purge_app engine'):
            composition.build_engine_bound_manager(
                runtime_engine=runtime, probe_engine=probe, purge_engine=purge,
                admission=object(), migration_script=object(), probe_budgets=object(),
                outcome_owner_drain=lambda: None, on_outcome=lambda _: None,
                candidate_observation_seconds=1, deadline_observation_seconds=1,
            phase3_runner_factories=None,
            phase3_drain_budget_seconds=None,
            phase3_drain_deadline_waiter=None,
                lock_timeout_ms=1, statement_timeout_ms=2,
                purge_lock_timeout_ms=1, purge_statement_timeout_ms=2,
                purge_scan_bound=2, purge_max_per_cycle=1,
                signer_inputs={}, scheduler_inputs={},
                outbox_inputs={'config': config, 'base_url': 'http://simulator:8080'},
                finalization_inputs={},
            )
    finally:
        runtime.dispose()
        probe.dispose()
        purge.dispose()


def test_signer_http_does_not_use_ambient_proxy_settings(monkeypatch):
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    seen = []
    real_client = httpx.AsyncClient
    def client(*args, **kwargs):
        seen.append(kwargs.get('trust_env'))
        return real_client(*args, **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', client)
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    transport = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
        transport=httpx.MockTransport(lambda _: httpx.Response(200)), isolated_test_only=True)
    transport.post_signer_proof(body=b'{}', timeout_seconds=1, max_response_bytes=8)
    assert seen == [False]


class _SignerHttpPhaseTrace:
    """Test-only, sanitized timings persisted in the existing JUnit artifact."""

    def __init__(self, scenario):
        import time

        self._time = time
        self._origin_ns = time.monotonic_ns()
        self.scenario = scenario
        self.events = []

    def mark(self, phase, **fields):
        now = self._time.monotonic_ns()
        event = {
            'seq': len(self.events),
            'phase': phase,
            'monotonic_ns': now,
            'elapsed_ms': round((now - self._origin_ns) / 1_000_000, 3),
        }
        event.update(fields)
        self.events.append(event)

    def begin(self, phase):
        self.mark(f'{phase}_begin')
        return self._time.monotonic_ns()

    def end(self, phase, started_ns, **fields):
        self.mark(
            f'{phase}_end',
            duration_ms=round((self._time.monotonic_ns() - started_ns) / 1_000_000, 3),
            **fields,
        )

    def install(self, monkeypatch):
        import asyncio
        from contextlib import asynccontextmanager

        import httpx
        from gpu_marketplace.manager import signer_http

        trace = self

        original_init = httpx.AsyncClient.__init__

        def observed_init(client, *args, **kwargs):
            started = trace.begin('http_client_construct')
            try:
                return original_init(client, *args, **kwargs)
            finally:
                trace.end('http_client_construct', started)

        monkeypatch.setattr(httpx.AsyncClient, '__init__', observed_init)

        original_enter = httpx.AsyncClient.__aenter__

        async def observed_enter(client, *args, **kwargs):
            started = trace.begin('http_client_enter')
            try:
                return await original_enter(client, *args, **kwargs)
            finally:
                trace.end('http_client_enter', started)

        monkeypatch.setattr(httpx.AsyncClient, '__aenter__', observed_enter)

        original_build = httpx.AsyncClient.build_request

        def observed_build(client, *args, **kwargs):
            started = trace.begin('http_request_prepare')
            try:
                return original_build(client, *args, **kwargs)
            finally:
                trace.end('http_request_prepare', started)

        monkeypatch.setattr(httpx.AsyncClient, 'build_request', observed_build)

        original_stream = httpx.AsyncClient.stream

        def observed_stream(client, *args, **kwargs):
            stream_context = original_stream(client, *args, **kwargs)

            @asynccontextmanager
            async def opened_stream():
                started = trace.begin('http_stream_open')
                try:
                    async with stream_context as response:
                        trace.end('http_stream_open', started, status=int(response.status_code))
                        consumed = trace.begin('http_stream_consume')
                        try:
                            yield response
                        finally:
                            trace.end('http_stream_consume', consumed)
                except asyncio.CancelledError:
                    trace.mark('http_stream_cancelled')
                    raise
                except BaseException:
                    trace.mark('http_stream_error')
                    raise

            return opened_stream()

        monkeypatch.setattr(httpx.AsyncClient, 'stream', observed_stream)

        original_send = httpx.AsyncClient.send

        async def observed_send(client, request, *args, **kwargs):
            started = trace.begin('http_stream_send')
            try:
                response = await original_send(client, request, *args, **kwargs)
                trace.mark('http_response_headers', status=int(response.status_code))
                return response
            except asyncio.CancelledError:
                trace.mark('http_send_cancelled')
                raise
            except BaseException:
                trace.mark('http_send_error')
                raise
            finally:
                trace.end('http_stream_send', started)

        monkeypatch.setattr(httpx.AsyncClient, 'send', observed_send)

        original_timeout = asyncio.timeout

        def observed_timeout(delay):
            timeout_context = original_timeout(delay)

            class ObservedTimeout:
                async def __aenter__(self):
                    if isinstance(delay, (int, float)) and not isinstance(delay, bool):
                        trace.mark('deadline_scope_enter', configured_ms=round(delay * 1000, 3))
                    else:
                        trace.mark('deadline_scope_enter')
                    return await timeout_context.__aenter__()

                async def __aexit__(self, exc_type, exc_value, traceback):
                    if exc_type is asyncio.CancelledError:
                        trace.mark('deadline_cancellation_delivered')
                    try:
                        return await timeout_context.__aexit__(exc_type, exc_value, traceback)
                    except TimeoutError:
                        trace.mark('deadline_timeout_exit')
                        raise
                    finally:
                        trace.mark('deadline_scope_exit')

            return ObservedTimeout()

        monkeypatch.setattr(asyncio, 'timeout', observed_timeout)

        original_runner_run = asyncio.Runner.run

        def observed_runner_run(runner, coroutine, *, context=None):
            loop = runner.get_loop()
            original_call_at = loop.call_at

            def observed_call_at(when, callback, *args, context=None):
                if getattr(callback, '__name__', None) == '_on_timeout':
                    original_callback = callback
                    trace.mark(
                        'deadline_scheduled',
                        scheduled_in_ms=round(max(0.0, (when - loop.time()) * 1000), 3),
                    )

                    def deadline_callback(*callback_args):
                        callback_started = trace._time.monotonic_ns()
                        trace.mark(
                            'event_loop_deadline_lag',
                            callback_lateness_ms=round(max(0, callback_started / 1e9 - when) * 1000, 3),
                        )
                        try:
                            return original_callback(*callback_args)
                        finally:
                            trace.end('deadline_callback', callback_started)

                    callback = deadline_callback
                    trace.mark('deadline_timer_armed')
                return original_call_at(when, callback, *args, context=context)

            loop.call_at = observed_call_at
            try:
                return original_runner_run(runner, coroutine, context=context)
            finally:
                loop.call_at = original_call_at

        monkeypatch.setattr(asyncio.Runner, 'run', observed_runner_run)

        original_create = asyncio.create_subprocess_exec

        class ObservedReader:
            def __init__(self, reader):
                self.reader = reader
                self.bytes_read = 0

            async def read(self, *args, **kwargs):
                started = trace.begin('dns_pipe_read')
                try:
                    data = await self.reader.read(*args, **kwargs)
                    self.bytes_read += len(data)
                    trace.end('dns_pipe_read', started, byte_count=len(data))
                    return data
                except BaseException:
                    trace.end('dns_pipe_read', started, failed=True)
                    raise

        class ObservedProcess:
            def __init__(self, process):
                self.process = process
                self.stdout = ObservedReader(process.stdout)
                self.reaping = False

            @property
            def returncode(self):
                return self.process.returncode

            def kill(self):
                started = trace.begin('dns_process_kill')
                try:
                    return self.process.kill()
                finally:
                    trace.end('dns_process_kill', started)

            async def wait(self):
                stage = 'reap' if self.reaping else 'resolver'
                started = trace.begin(f'dns_process_wait_{stage}')
                try:
                    returncode = await self.process.wait()
                    trace.end(f'dns_process_wait_{stage}', started, returncode=returncode)
                    return returncode
                except BaseException:
                    trace.end(f'dns_process_wait_{stage}', started, failed=True)
                    raise

            def __getattr__(self, name):
                return getattr(self.process, name)

        async def observed_create(*args, **kwargs):
            started = trace.begin('dns_subprocess_create')
            try:
                process = await original_create(*args, **kwargs)
                trace.end('dns_subprocess_create', started)
                return ObservedProcess(process)
            except asyncio.CancelledError:
                trace.mark('dns_subprocess_create_cancelled')
                trace.end('dns_subprocess_create', started)
                raise
            except BaseException:
                trace.mark('dns_subprocess_create_error')
                trace.end('dns_subprocess_create', started)
                raise

        monkeypatch.setattr(asyncio, 'create_subprocess_exec', observed_create)

        original_resolve = signer_http._owned_getaddrinfo

        async def observed_resolve(*args, **kwargs):
            started = trace.begin('dns_resolver')
            try:
                return await original_resolve(*args, **kwargs)
            except asyncio.CancelledError:
                trace.mark('dns_resolver_cancelled')
                raise
            except BaseException:
                trace.mark('dns_resolver_error')
                raise
            finally:
                trace.end('dns_resolver', started)

        monkeypatch.setattr(signer_http, '_owned_getaddrinfo', observed_resolve)

        original_reap = signer_http._reap_dns_process

        async def observed_reap(process):
            started = trace.begin('dns_drain_and_reap')
            process.reaping = True
            before = process.stdout.bytes_read
            try:
                return await original_reap(process)
            finally:
                trace.end(
                    'dns_drain_and_reap', started,
                    drained_byte_count=process.stdout.bytes_read - before,
                    reaped=process.returncode is not None,
                )

        monkeypatch.setattr(signer_http, '_reap_dns_process', observed_reap)

        original_finish = signer_http._finish_owned_task

        async def observed_finish(task):
            started = trace.begin('owned_task_cleanup')
            try:
                result, cancellation = await original_finish(task)
                trace.end('owned_task_cleanup', started, cancellation_seen=cancellation is not None)
                return result, cancellation
            except BaseException:
                trace.end('owned_task_cleanup', started, failed=True)
                raise

        monkeypatch.setattr(signer_http, '_finish_owned_task', observed_finish)

    def publish(self, outcome):
        import os
        import platform

        self.mark('test_outcome', outcome=outcome)
        metadata = {
            'scenario': self.scenario,
            'outcome': outcome,
            'python': platform.python_version(),
            'python_implementation': platform.python_implementation(),
            'platform': platform.system(),
            'events': self.events,
        }
        explicit_path = os.environ.get('GPM_SIGNER_HTTP_PHASE_TRACE_FILE')
        workspace = os.environ.get('GITHUB_WORKSPACE')
        if explicit_path is not None:
            requested = Path(explicit_path)
            suffix = requested.suffix or '.xml'
            path = requested.with_name(f'{requested.stem}-{self.scenario}{suffix}')
            if not requested.suffix:
                path = requested.parent / f'{requested.name}-{self.scenario}{suffix}'
        elif workspace is not None:
            path = Path(workspace) / 'artifacts' / f'signer-http-phase-{self.scenario}.xml'
        else:
            return None
        root = ET.Element('signerHttpPhaseTrace', version='1')
        for name, value in metadata.items():
            if name != 'events':
                root.set(name, str(value))
        for event in self.events:
            ET.SubElement(root, 'event', {name: str(value) for name, value in event.items()})
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + '.tmp')
        ET.ElementTree(root).write(temporary, encoding='utf-8', xml_declaration=True)
        temporary.replace(path)
        return str(path)


def test_signer_http_timeout_includes_slow_dns(monkeypatch):
    import time
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager import signer_http
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    trace = _SignerHttpPhaseTrace('slow_dns_timeout')
    trace.install(monkeypatch)
    # Delay resolution inside the owned helper, rather than a thread in this
    # interpreter. The same whole-exchange deadline must cover DNS and reap it.
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', "import time; time.sleep(0.5)")
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    prepare = trace.begin('transport_prepare')
    transport = SignerProofHttpTransport(base_url='http://signer.invalid:8080', config=config)
    trace.end('transport_prepare', prepare)
    started = time.monotonic()
    outcome = 'unexpected'
    try:
        with pytest.raises(TimeoutError):
            transport.post_signer_proof(body=b'{}', timeout_seconds=0.05, max_response_bytes=8)
        outcome = 'timeout'
    finally:
        elapsed = time.monotonic() - started
        trace.mark('http_exchange_elapsed', duration_ms=round(elapsed * 1000, 3))
        trace_path = trace.publish(outcome)
    assert elapsed < 0.3
    phases = {event['phase'] for event in trace.events}
    assert {
        'deadline_scheduled', 'event_loop_deadline_lag', 'deadline_cancellation_delivered',
        'dns_subprocess_create_begin', 'dns_process_kill_begin', 'dns_drain_and_reap_end',
        'owned_task_cleanup_end',
    } <= phases
    if trace_path is not None:
        assert ET.parse(trace_path).getroot().attrib['scenario'] == 'slow_dns_timeout'


def test_signer_http_phase_trace_calibrates_event_loop_deadline_lag(monkeypatch):
    import asyncio
    import time

    trace = _SignerHttpPhaseTrace('injected_event_loop_stall_calibration')
    trace.install(monkeypatch)

    async def controlled_stall():
        async with asyncio.timeout(0.01):
            started = time.monotonic_ns()
            trace.mark('calibration_stall_begin', planned_ms=35)
            time.sleep(0.035)
            trace.end('calibration_stall', started, planned_ms=35)
            await asyncio.sleep(0.001)

    outcome = 'unexpected'
    try:
        with pytest.raises(TimeoutError):
            with asyncio.Runner() as runner:
                runner.run(controlled_stall())
        outcome = 'timeout_after_injected_event_loop_stall'
    finally:
        trace_path = trace.publish(outcome)

    lags = [event for event in trace.events if event['phase'] == 'event_loop_deadline_lag']
    assert len(lags) == 1
    assert lags[0]['callback_lateness_ms'] >= 10
    if trace_path is not None:
        assert ET.parse(trace_path).getroot().attrib['scenario'] == 'injected_event_loop_stall_calibration'


def test_signer_dns_helpers_are_reaped_on_repeated_timeout(monkeypatch):
    import asyncio
    import time
    from gpu_marketplace.manager import signer_http
    from gpu_marketplace.manager.config import ManagerPhase2Config
    processes = []
    spawn = asyncio.create_subprocess_exec
    async def record(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', record)
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', "import time; time.sleep(10)")
    config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
    transport = signer_http.SignerProofHttpTransport(base_url='http://signer.invalid:8080', config=config)
    for _ in range(3):
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            transport.post_signer_proof(body=b'{}', timeout_seconds=0.05, max_response_bytes=8)
        assert time.monotonic() - started < 0.3
        assert processes and all(process.returncode is not None for process in processes)
    assert len(processes) == 3


def test_signer_dns_returns_standard_address_records_without_threads():
    import asyncio
    import socket
    from gpu_marketplace.manager.signer_http import _owned_getaddrinfo
    async def scenario():
        loop = asyncio.get_running_loop()
        records = await _owned_getaddrinfo('localhost', 8080, type=socket.SOCK_STREAM)
        assert records
        assert all(type(record) is tuple and type(record[4]) is tuple for record in records)
        assert all(record[1] == socket.SOCK_STREAM and record[4][1] == 8080 for record in records)
        assert loop._default_executor is None
    asyncio.run(scenario())


def test_signer_dns_creation_and_reap_survive_repeated_cancellation(monkeypatch):
    import asyncio
    from gpu_marketplace.manager import signer_http
    processes = []
    spawn = asyncio.create_subprocess_exec
    async def delayed_spawn(*args, **kwargs):
        assert 'Authorization' not in str(args)
        assert all('TOKEN' not in key and 'DATABASE' not in key for key in kwargs['env'])
        process = await spawn(*args, **kwargs)
        processes.append(process)
        await asyncio.sleep(0.05)
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', delayed_spawn)
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', "import time; time.sleep(10)")
    async def scenario():
        task = asyncio.create_task(signer_http._owned_getaddrinfo('signer.invalid', 8080))
        try:
            async with asyncio.timeout(2):
                while not processes:
                    await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert all(process.returncode is not None for process in processes)
            assert asyncio.get_running_loop()._default_executor is None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())


def test_signer_http_uses_owned_dns_for_real_local_exchange(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from gpu_marketplace.manager import signer_http
    from gpu_marketplace.manager.config import ManagerPhase2Config
    trace = _SignerHttpPhaseTrace('local_http_negative_control_no_timeout')
    trace.install(monkeypatch)
    observed = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            observed.append((self.path, self.headers['Authorization'], self.rfile.read(int(self.headers['Content-Length']))))
            self.send_response(200)
            self.send_header('Content-Length', '3')
            self.end_headers()
            self.wfile.write(b'abc')
        def log_message(self, *args):
            pass
    server = HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
    thread.start()
    outcome = 'unexpected'
    try:
        config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
        transport = signer_http.SignerProofHttpTransport(base_url=f'http://localhost:{server.server_port}', config=config)
        response = transport.post_signer_proof(body=b'{}', timeout_seconds=2, max_response_bytes=3)
        assert response.status == 200 and response.body == b'abc'
        assert observed == [('/internal/v1/signer-proof', 'Bearer ' + 'A' * 43, b'{}')]
        outcome = 'http_200_no_timeout'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert not thread.is_alive()
        trace_path = trace.publish(outcome)
    assert not any(event['phase'] == 'dns_process_kill_begin' for event in trace.events)
    assert not any(event['phase'] == 'event_loop_deadline_lag' for event in trace.events)
    assert any(event['phase'] == 'http_stream_open_end' for event in trace.events)
    if trace_path is not None:
        assert ET.parse(trace_path).getroot().attrib['scenario'] == 'local_http_negative_control_no_timeout'


def test_signer_dns_oversized_output_is_bounded_and_reaped(monkeypatch):
    import asyncio
    import socket
    from gpu_marketplace.manager import signer_http
    processes = []
    spawn = asyncio.create_subprocess_exec
    async def record(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', record)
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', "print('x' * 1000000)")
    async def scenario():
        async with asyncio.timeout(2):
            with pytest.raises(socket.gaierror, match='exceeds limit'):
                await signer_http._owned_getaddrinfo('signer.invalid', 8080)
        assert len(processes) == 1 and processes[0].returncode is not None
    asyncio.run(scenario())


def test_managed_readiness_does_not_turn_false_into_success():
    import asyncio
    from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from test_manager_resource_admission import _admission, _budget
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        def invalid_probe(report):
            report(UowCleanupReport(CleanupDisposition.CLEAN, frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED})))
            return False
        try:
            with pytest.raises(TypeError, match='return None'):
                await composition.ManagerReadinessResourceAdapter(owner, invalid_probe)()
            assert owner.snapshot().db_ownership_complete
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize('fail_cleanup', [False, True])
def test_native_readiness_preserves_authoritative_cleanup_barrier(rolled_out, logins, script, monkeypatch, fail_cleanup):
    """Real probe/report plus canonical admission: pool idle is not release proof."""
    import asyncio
    from sqlalchemy.engine import Connection
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
    from gpu_marketplace.manager.service import run_manager, ManagerStartupProbeError
    from gpu_marketplace.common.config import Settings
    from test_rollout_readiness_postgres import BUDGETS
    from test_manager_resource_admission import _admission, _budget
    engine = logins.engine()
    with engine.connect():
        pass  # initialise the dialect before injecting a cleanup fault
    async def scenario():
        admission = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        async def empty_owner():
            return None
        def passive(_resources):
            async def run(context):
                await context.stop_event.wait()
            return run
        built = composition.AdmissionManagerComposition(admission=admission,
            runner_factories={group: passive for group in ManagerGroup},
            phase2_readiness_operation=PostgresPhase2ReadinessOperation(engine, script, BUDGETS),
            outcome_owner_drain=empty_owner, on_outcome=lambda _: None,
            candidate_observation_seconds=5, deadline_observation_seconds=5)
        lifecycle = built.resource_lifecycle
        stop = asyncio.Event()
        stop.set()  # isolated preflight/lifecycle slice, no business runner activation
        def unowned_probe():
            raise RuntimeError('legacy unowned DB probe was called')
        async def startup():
            await run_manager(settings=Settings(_env_file=None), database_probe=unowned_probe, stop_event=stop, composition=built)
        try:
            if fail_cleanup:
                original = Connection.close
                def failed_close(connection):
                    original(connection)
                    raise RuntimeError('native cleanup failure')
                with monkeypatch.context() as fault:
                    fault.setattr(Connection, 'close', failed_close)
                    # Preserve the redacted primary startup failure, even
                    # when resource cleanup subsequently fails closed.
                    with pytest.raises(ManagerStartupProbeError) as raised:
                        await startup()
                    assert raised.value.probe_name == 'phase2_schema_acl_guard'
                    assert raised.value.cause_type == 'RolloutNotReady'
                await admission.wait_for_workers_idle()
                snapshot = admission.snapshot()
                assert snapshot.worker_idle
                assert engine.pool.checkedout() == 0
                assert not snapshot.db_ownership_complete
                assert snapshot.used.database_connections == 1
                assert snapshot.db_admissions_closed
                assert not lifecycle.engine_disposal_is_safe()
            else:
                await startup()
                assert lifecycle.engine_disposal_is_safe()
                assert admission.snapshot().used.database_connections == 0
            assert admission.snapshot().accepted_operations == 1
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())
