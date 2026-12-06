import inspect

import pytest

from gpu_marketplace.manager import composition
from gpu_marketplace.manager.supervisor import ManagerGroup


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
            probe_engine=engine, migration_script=ScriptDirectory.from_config(Config('alembic.ini')),
            probe_budgets=ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=1, lock_timeout_ms=1),
            outcome_owner_drain=drain, on_outcome=lambda _: None,
            candidate_observation_seconds=1, deadline_observation_seconds=1,
        )
        assert built.resources._admission is owner
        assert built.phase2_readiness_probe._admission is owner
        assert type(built.phase2_readiness_probe._operation) is PostgresPhase2ReadinessOperation
        await built.resource_lifecycle.cleanup_before_start()
        assert built.resource_lifecycle.engine_disposal_is_safe()
        engine.dispose()
    asyncio.run(scenario())
