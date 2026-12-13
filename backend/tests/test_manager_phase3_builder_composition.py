from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from gpu_marketplace.common.rollout_readiness import ProbeBudgets
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import (
    ManagerCompositionError,
    build_postgres_manager_composition,
)
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    PHASE3_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    PHASE2_REQUIRED_MANAGER_GROUPS,
    PHASE3_MANAGER_GROUPS,
    Phase3ManagerGroup,
)


def _vector() -> ManagerResourceVector:
    return ManagerResourceVector(1, 1, 1)


def _admission() -> tuple[ManagerResourceAdmission, dict[object, BoundedExecutor]]:
    reservations = {lane: _vector() for lane in ALL_MANAGER_RESOURCE_LANES}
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


async def _stop_runner(context) -> None:
    await context.stop_event.wait()


async def _drain(admission, executors, engine) -> None:
    admission.close_admission()
    await admission.drain()
    for executor in executors.values():
        await executor.shutdown()
    engine.dispose()


def _build_composition(admission, engine, p2_factories, p3_factories):
    migration_script = ScriptDirectory(
        str(Path(__file__).resolve().parents[1] / "migrations")
    )
    return build_postgres_manager_composition(
        admission=admission,
        runner_factories=p2_factories,
        phase3_runner_factories=p3_factories,
        phase3_drain_budget_seconds=5,
        phase3_drain_deadline_waiter=None,
        probe_engine=engine,
        migration_script=migration_script,
        probe_budgets=ProbeBudgets(
            connect_timeout_seconds=1,
            pool_timeout_seconds=1,
            statement_timeout_ms=1000,
            lock_timeout_ms=1000,
        ),
        outcome_owner_drain=_drain_noop,
        on_outcome=lambda _completion: None,
        candidate_observation_seconds=1,
        deadline_observation_seconds=1,
    )


async def _drain_noop() -> None:
    return None


async def _run_postgres_builder_binds_all_phase3_groups_to_one_resource_owner() -> None:
    admission, executors = _admission()
    engine = create_engine("postgresql+psycopg://localhost/manager-composition-test")
    owners = {}

    def factory_for(group):
        def create(resources):
            owners[group] = resources
            return _stop_runner

        return create

    p2_factories = {
        group: factory_for(group) for group in PHASE2_REQUIRED_MANAGER_GROUPS
    }
    p3_factories = {
        group: factory_for(group) for group in PHASE3_MANAGER_GROUPS
    }
    try:
        composition = _build_composition(
            admission, engine, p2_factories, p3_factories
        )
        composition.build_supervisor(stop_event=asyncio.Event())

        assert set(owners) == PHASE2_REQUIRED_MANAGER_GROUPS | PHASE3_MANAGER_GROUPS
        assert all(owner is composition.resources for owner in owners.values())
        assert composition.resource_lifecycle.admission is admission
        assert admission.lanes == ALL_MANAGER_RESOURCE_LANES
        assert all(
            sum(executors[lane] is executors[other] for other in ALL_MANAGER_RESOURCE_LANES) == 1
            for lane in PHASE3_MANAGER_RESOURCE_LANES
        )
    finally:
        await _drain(admission, executors, engine)


async def _run_missing_phase3_factory_fails_before_any_group_factory_runs() -> None:
    admission, executors = _admission()
    engine = create_engine("postgresql+psycopg://localhost/manager-composition-test")
    invoked = []
    p2_factories = {
        group: (lambda _resources, group=group: (invoked.append(group), _stop_runner)[1])
        for group in PHASE2_REQUIRED_MANAGER_GROUPS
    }
    p3_factories = {
        group: (lambda _resources, group=group: (invoked.append(group), _stop_runner)[1])
        for group in PHASE3_MANAGER_GROUPS
        if group is not Phase3ManagerGroup.STORAGE_MAINTENANCE
    }
    try:
        composition = _build_composition(
            admission, engine, p2_factories, p3_factories
        )
        with pytest.raises(ManagerCompositionError) as raised:
            composition.build_supervisor(stop_event=asyncio.Event())

        assert Phase3ManagerGroup.STORAGE_MAINTENANCE.value in raised.value.missing_dependencies
        assert invoked == []
        assert admission.snapshot().accepted_operations == 0
    finally:
        await _drain(admission, executors, engine)


def test_postgres_builder_binds_all_phase3_groups_to_one_resource_owner() -> None:
    asyncio.run(_run_postgres_builder_binds_all_phase3_groups_to_one_resource_owner())


def test_missing_phase3_factory_fails_before_any_group_factory_runs() -> None:
    asyncio.run(_run_missing_phase3_factory_fails_before_any_group_factory_runs())
