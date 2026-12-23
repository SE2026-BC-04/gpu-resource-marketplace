from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import rfc8785

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.supervisor import ManagerGroup, Phase3ManagerGroup


async def _async_runner(_context) -> None:
    return None


def _admission() -> tuple[ManagerResourceAdmission, dict]:
    vector = ManagerResourceVector(1, 1, 1)
    reservations = {lane: vector for lane in ALL_MANAGER_RESOURCE_LANES}
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in ALL_MANAGER_RESOURCE_LANES
    }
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


def _indexer_inputs():
    from gpu_marketplace.chain_index.domain_events import DomainContract
    from gpu_marketplace.chain_index.indexer import (
        IndexerConfig,
        domain_event_topics_for_cabi,
        event_topics_from_cabi,
    )
    from gpu_marketplace.common.a_rpc_manifest import (
        ManifestPurpose,
        load_and_validate_manifest_json,
    )
    from gpu_marketplace.common.a_rpc_readonly import RpcMethod, RpcPolicy
    from gpu_marketplace.common.manifest_streams import manifest_streams

    async def wait(_stop_event):
        return False

    manifest_document = json.loads(
        (
            Path(__file__).parent
            / "fixtures/a02a/manifest_synthetic_anvil_verification.json"
        ).read_text(encoding="utf-8")
    )
    manifest_validation = load_and_validate_manifest_json(
        json.dumps(manifest_document), purpose=ManifestPurpose.ANVIL_VERIFICATION
    )
    manifest_sha256 = hashlib.sha256(rfc8785.dumps(manifest_document)).hexdigest()
    streams = manifest_streams(
        manifest_validation, manifest_sha256=manifest_sha256
    )
    assert streams is not None
    stream_specs = {
        "compute_token": (streams.compute_token, DomainContract.COMPUTE_TOKEN),
        "gpu_registry": (streams.gpu_registry, DomainContract.GPU_REGISTRY),
        "job_escrow": (streams.job_escrow, None),
        "result_anchor": (streams.result_anchor, DomainContract.RESULT_ANCHOR),
    }
    indexer_configs = {}
    for offset, (name, (stream, domain_contract)) in enumerate(stream_specs.items()):
        event_topics = (
            event_topics_from_cabi()
            if domain_contract is None
            else domain_event_topics_for_cabi(domain_contract)
        )
        indexer_configs[name] = IndexerConfig(
            stream=stream,
            deploy_block=offset,
            finality_depth=1,
            max_block_span=2,
            max_logs_per_range=2,
            max_batches_per_cycle=1,
            event_topics=event_topics,
            block_by_number_method=RpcMethod.BLOCK_BY_NUMBER,
            domain_contract=domain_contract,
        )
    return {
        "manifest_validation": manifest_validation,
        "manifest_sha256": manifest_sha256,
        "indexer_configs": indexer_configs,
        "rpc_endpoint": "http://127.0.0.1:8545/",
        "rpc_policy": RpcPolicy(
            connect_timeout_seconds=1,
            read_timeout_seconds=1,
            write_timeout_seconds=1,
            pool_timeout_seconds=1,
            operation_timeout_seconds=2,
            max_attempts=1,
            max_in_flight=1,
            max_response_bytes=4096,
            max_request_bytes=4096,
            retry_delay_seconds=0,
        ),
        "resource_vector": ManagerResourceVector(1, 1, 1),
        "max_attempts_per_cycle": 1,
        "wait_before_retry": wait,
        "wait_after_cycle": wait,
    }


def _build_inputs(*, include_indexer_engine=True, include_indexer_inputs=True):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.config import ManagerPhase2Config

    runtime_url = "postgresql+psycopg://gpm_manager_app:manager@localhost/phase3"
    runtime_engine = create_engine(runtime_url)
    probe_engine = create_engine(runtime_url)
    purge_engine = create_engine(
        "postgresql+psycopg://gpm_purge_app:purge@localhost/phase3"
    )
    indexer_engine = create_engine(
        "postgresql+psycopg://gpm_indexer_app:indexer@localhost/phase3"
    )
    admission, executors = _admission()
    indexer_inputs = _indexer_inputs()

    async def drain():
        return None

    other_phase3_factories = {
        Phase3ManagerGroup.RELAYER: lambda _resources: _async_runner,
        Phase3ManagerGroup.STORAGE_MAINTENANCE: lambda _resources: _async_runner,
    }
    inputs = {
        "runtime_engine": runtime_engine,
        "probe_engine": probe_engine,
        "purge_engine": purge_engine,
        "admission": admission,
        "migration_script": ScriptDirectory.from_config(
            Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        ),
        "probe_budgets": ProbeBudgets(
            connect_timeout_seconds=1,
            pool_timeout_seconds=1,
            statement_timeout_ms=100,
            lock_timeout_ms=100,
        ),
        "outcome_owner_drain": drain,
        "on_outcome": lambda _completion: None,
        "candidate_observation_seconds": 1,
        "deadline_observation_seconds": 1,
        "lock_timeout_ms": 100,
        "statement_timeout_ms": 1000,
        "purge_lock_timeout_ms": 100,
        "purge_statement_timeout_ms": 1000,
        "purge_scan_bound": 2,
        "purge_max_per_cycle": 1,
        "signer_inputs": {
            "proof_ttl_seconds": 10,
            "nonce_lifetime_seconds": 10,
            "http_timeout_seconds": 1,
            "max_response_bytes": 1024,
            "retry_spacing_seconds": 1,
        },
        "scheduler_inputs": {
            "max_listings": 1,
            "initial_scan_immediately": True,
            "scan_interval_seconds": 2,
            "is_transient_failure": lambda _error: False,
        },
        "outbox_inputs": {
            "owner": "disposable-test",
            "lease": timedelta(seconds=30),
            "scan_limit": 1,
            "scan_budget_seconds": 1,
            "base_url": "http://simulator:8080",
            "max_request_bytes": 4096,
            "max_response_bytes": 4096,
            "consume": lambda _outcome: None,
        },
        "finalization_inputs": {
            "max_bytes": 4096,
            "max_depth": 8,
            "candidate_scan_bound": 1,
            "due_scan_bound": 1,
            "acknowledgement_capacity": 1,
            "acknowledgement_max_attempts": 1,
        },
        "phase3_runner_factories": other_phase3_factories,
        "phase3_drain_budget_seconds": 1,
        "phase3_drain_deadline_waiter": lambda _deadline: None,
        "indexer_lock_timeout_ms": 100,
        "indexer_statement_timeout_ms": 1000,
    }
    inputs["outbox_inputs"]["config"] = ManagerPhase2Config(
        dispatch_token="A" * 43,
        database_url=runtime_url,
    )
    if include_indexer_engine:
        inputs["indexer_engine"] = indexer_engine
    if include_indexer_inputs:
        inputs["indexer_runner_inputs"] = indexer_inputs
    return inputs, admission, executors, (
        runtime_engine,
        probe_engine,
        purge_engine,
        indexer_engine,
    )


def _dispose_all(engines, executors) -> None:
    for engine in engines:
        engine.dispose()


@pytest.mark.parametrize(
    ("include_indexer_engine", "include_indexer_inputs"),
    [(False, True), (True, False)],
)
def test_indexer_builder_requires_engine_and_runner_inputs_together(
    include_indexer_engine, include_indexer_inputs, monkeypatch
):
    from gpu_marketplace.manager import composition

    inputs, _admission_owner, executors, engines = _build_inputs(
        include_indexer_engine=include_indexer_engine,
        include_indexer_inputs=include_indexer_inputs,
    )
    monkeypatch.setattr(
        composition,
        "build_production_manager",
        lambda **_kwargs: pytest.fail("incomplete Indexer inputs reached composition"),
    )
    try:
        with pytest.raises(composition.ManagerCompositionError):
            composition.build_engine_bound_manager(**inputs)
    finally:
        _dispose_all(engines, executors)


@pytest.mark.parametrize(
    "indexer_url",
    [
        "postgresql+psycopg://wrong_role:indexer@localhost/phase3",
        "postgresql+psycopg://gpm_indexer_app:indexer@localhost/other",
        "postgresql+psycopg://gpm_indexer_app@localhost/phase3",
    ],
)
def test_indexer_builder_rejects_wrong_or_uncredentialed_database_identity(
    indexer_url, monkeypatch
):
    from sqlalchemy import create_engine
    from gpu_marketplace.manager import composition

    inputs, _admission_owner, executors, engines = _build_inputs()
    engines[3].dispose()
    inputs["indexer_engine"] = create_engine(indexer_url)
    monkeypatch.setattr(
        composition,
        "build_production_manager",
        lambda **_kwargs: pytest.fail("invalid Indexer identity reached composition"),
    )
    try:
        with pytest.raises(ValueError, match="gpm_indexer_app"):
            composition.build_engine_bound_manager(**inputs)
    finally:
        _dispose_all(engines, executors)


def test_indexer_builder_requires_other_phase3_factories(monkeypatch):
    from gpu_marketplace.manager import composition

    inputs, _admission_owner, executors, engines = _build_inputs()
    del inputs["phase3_runner_factories"][Phase3ManagerGroup.STORAGE_MAINTENANCE]
    monkeypatch.setattr(
        composition,
        "build_production_manager",
        lambda **_kwargs: pytest.fail("partial Phase 3 composition reached startup"),
    )
    try:
        with pytest.raises(composition.ManagerCompositionError) as raised:
            composition.build_engine_bound_manager(**inputs)
        assert Phase3ManagerGroup.STORAGE_MAINTENANCE.value in raised.value.missing_dependencies
    finally:
        _dispose_all(engines, executors)


def test_indexer_builder_binds_real_uow_to_canonical_manager_resources(monkeypatch):
    from gpu_marketplace.manager import composition
    from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY

    async def scenario():
        inputs, admission, executors, engines = _build_inputs()
        built = None
        try:
            built = composition.build_engine_bound_manager(**inputs)
            assert built.resource_lifecycle.admission is admission
            assert built.indexer_engine is engines[3]
            assert set(built._phase3_runner_factories) == set(Phase3ManagerGroup)

            calls = []
            async def indexer_runner(_context):
                return None

            def bind_indexer_group(*, unit_of_work, **kwargs):
                calls.append((unit_of_work, kwargs))
                return indexer_runner

            monkeypatch.setattr(
                built.resources,
                "create_postgres_indexer_stream_group_runner",
                bind_indexer_group,
            )
            supervisor = built.build_supervisor(stop_event=asyncio.Event())
            assert set(supervisor._runners) == (
                set(ManagerGroup) | set(Phase3ManagerGroup)
            )
            assert len(calls) == 1
            unit, runner_inputs = calls[0]
            assert type(unit) is composition.PostgresUnitOfWork
            assert unit._identity is INDEXER_IDENTITY
            assert unit._sessions.kw["bind"] is engines[3]
            assert unit._timeouts == (
                ("lock_timeout", f"{inputs['indexer_lock_timeout_ms']}ms"),
                ("statement_timeout", f"{inputs['indexer_statement_timeout_ms']}ms"),
            )
            assert runner_inputs["rpc_endpoint"] == "http://127.0.0.1:8545/"
            assert set(runner_inputs["indexer_configs"]) == {
                "compute_token",
                "gpu_registry",
                "job_escrow",
                "result_anchor",
            }
            assert runner_inputs["manifest_sha256"] == inputs["indexer_runner_inputs"]["manifest_sha256"]

            await built.resource_lifecycle.cleanup_before_start()
            assert built.resource_lifecycle.engine_disposal_is_safe()
        finally:
            if built is not None and not built.resource_lifecycle.engine_disposal_is_safe():
                await built.resource_lifecycle.cleanup_before_start()
            _dispose_all(engines, executors)

    asyncio.run(scenario())


def test_indexer_builder_rejects_stream_identity_outside_the_pinned_manifest():
    from dataclasses import replace
    from gpu_marketplace.manager import composition

    async def scenario():
        inputs, _admission_owner, executors, engines = _build_inputs()
        built = None
        try:
            built = composition.build_engine_bound_manager(**inputs)
            configs = inputs["indexer_runner_inputs"]["indexer_configs"]
            configs["gpu_registry"] = replace(
                configs["gpu_registry"],
                stream=DeploymentKey(31337, b"\x91" * 20, b"\x92" * 32),
            )
            with pytest.raises(
                composition.ManagerCompositionError,
                match="indexer_configs.gpu_registry.identity",
            ):
                built.build_supervisor(stop_event=asyncio.Event())
        finally:
            if built is not None and not built.resource_lifecycle.engine_disposal_is_safe():
                await built.resource_lifecycle.cleanup_before_start()
            _dispose_all(engines, executors)

    asyncio.run(scenario())


def test_four_stream_indexer_group_binds_manifest_keys_and_gpu_recovery_port(monkeypatch):
    from gpu_marketplace.chain_index import indexer as indexer_module
    from gpu_marketplace.chain_index.domain_events import DomainContract
    from gpu_marketplace.common import a_rpc_readonly
    from gpu_marketplace.manager import composition

    async def scenario():
        inputs, _admission_owner, executors, engines = _build_inputs()
        built = None
        constructed = []
        clients = []

        class FakeRpc:
            def __init__(self):
                self.closed = False

            async def aclose(self):
                self.closed = True

        class FakeIndexer:
            _store_call = staticmethod(lambda *_args, **_kwargs: None)

            def __init__(self, rpc, store, config, *, provider_projection=None):
                self.rpc = rpc
                self.store = store
                self.config = config
                self.provider_projection = provider_projection
                constructed.append(self)

            async def run_once(self):
                return None

        def make_rpc(_endpoint, _policy):
            client = FakeRpc()
            clients.append(client)
            return client

        monkeypatch.setattr(a_rpc_readonly, "JsonRpcReadClient", make_rpc)
        monkeypatch.setattr(indexer_module, "BoundedEscrowIndexer", FakeIndexer)

        async def wait_after_cycle(_stop_event):
            return True

        inputs["indexer_runner_inputs"]["wait_after_cycle"] = wait_after_cycle
        try:
            built = composition.build_engine_bound_manager(**inputs)
            supervisor = built.build_supervisor(stop_event=asyncio.Event())
            runner = supervisor._runners[Phase3ManagerGroup.INDEXER]
            observed_stream_ids = set()

            class StreamContext:
                group = Phase3ManagerGroup.INDEXER
                stop_event = asyncio.Event()
                claims_allowed = True

                def heartbeat(self):
                    return None

                def report_transient(self, _error):
                    pytest.fail("the fake Indexer must not report a transient failure")

                def report_recovered(self):
                    return None

            class GroupContext:
                group = Phase3ManagerGroup.INDEXER

                async def run_stream_tasks(self, runners):
                    observed_stream_ids.update(runners)
                    await asyncio.gather(
                        *(stream_runner(StreamContext()) for stream_runner in runners.values())
                    )

            await runner(GroupContext())

            configs = inputs["indexer_runner_inputs"]["indexer_configs"]
            expected_stream_ids = {
                f"{config.stream.chain_id}:{config.stream.contract.hex()}:{config.stream.deployment_id.hex()}"
                for config in configs.values()
            }
            assert observed_stream_ids == expected_stream_ids
            assert len(constructed) == 4
            assert len({id(item.store) for item in constructed}) == 4
            assert all(item.store._stream == item.config.stream for item in constructed)
            gpu_indexer = next(
                item
                for item in constructed
                if item.config.domain_contract is DomainContract.GPU_REGISTRY
            )
            assert gpu_indexer.provider_projection is gpu_indexer.store
            assert all(
                item.provider_projection is None
                for item in constructed
                if item is not gpu_indexer
            )
            assert len(clients) == 1
            assert all(item.rpc is clients[0] for item in constructed)
            assert clients[0].closed
        finally:
            if built is not None and not built.resource_lifecycle.engine_disposal_is_safe():
                await built.resource_lifecycle.cleanup_before_start()
            _dispose_all(engines, executors)

    asyncio.run(scenario())


def test_indexer_startup_requires_awaitable_consumer_and_fails_closed_without_it():
    from gpu_marketplace.manager import composition
    from gpu_marketplace.chain_index.indexer import BoundedEscrowIndexer

    async def scenario():
        inputs, _admission_owner, executors, engines = _build_inputs()
        built = None
        try:
            built = composition.build_engine_bound_manager(**inputs)
            if callable(getattr(BoundedEscrowIndexer, "_store_call", None)):
                supervisor = built.build_supervisor(stop_event=asyncio.Event())
                assert set(supervisor._runners) == (
                    set(ManagerGroup) | set(Phase3ManagerGroup)
                )
            else:
                with pytest.raises(
                    composition.ManagerCompositionError,
                    match=r"awaitable A-IDX store consumer \(#268\)",
                ):
                    built.build_supervisor(stop_event=asyncio.Event())
            await built.resource_lifecycle.cleanup_before_start()
            assert built.resource_lifecycle.engine_disposal_is_safe()
        finally:
            if built is not None and not built.resource_lifecycle.engine_disposal_is_safe():
                await built.resource_lifecycle.cleanup_before_start()
            _dispose_all(engines, executors)

    asyncio.run(scenario())


def test_manager_entrypoint_disposes_indexer_engine_only_after_owned_drain(monkeypatch):
    from gpu_marketplace.manager import __main__ as main
    from gpu_marketplace.manager.composition import AdmissionManagerLifecycle
    from gpu_marketplace.manager import composition

    async def scenario():
        inputs, _admission_owner, executors, engines = _build_inputs()
        built = None
        disposed = []
        try:
            built = composition.build_engine_bound_manager(**inputs)
            await built.resource_lifecycle.cleanup_before_start()
            for label, engine in zip(("runtime", "probe", "purge", "indexer"), engines):
                monkeypatch.setattr(engine, "dispose", lambda name=label: disposed.append(name))
            monkeypatch.setattr(
                main,
                "Settings",
                lambda: SimpleNamespace(log_level="INFO", database_url="unused"),
            )
            monkeypatch.setattr(main, "configure_logging", lambda _level: None)

            async def no_run_manager(**_kwargs):
                return None

            monkeypatch.setattr(main, "run_manager", no_run_manager)
            await main.run(composition=built, engine=engines[0])
            assert type(built.resource_lifecycle) is AdmissionManagerLifecycle
            assert set(disposed) == {"runtime", "probe", "purge", "indexer"}
        finally:
            if built is not None and not built.resource_lifecycle.engine_disposal_is_safe():
                await built.resource_lifecycle.cleanup_before_start()
            _dispose_all(engines, executors)

    asyncio.run(scenario())
