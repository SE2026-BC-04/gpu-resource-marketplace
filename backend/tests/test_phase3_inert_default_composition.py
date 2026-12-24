"""D14 (PR 338): the composition the Manager process really builds mounts no deferred Phase 3 surface.

The default profile is assembled the way ``gpu_marketplace.manager.__main__`` does it, the supervisor is built so that
every runner factory runs, and each deferred class is booby-trapped. No database, chain or Reader is contacted.
"""

from __future__ import annotations

import asyncio
import importlib

import pytest
from test_manager_runtime_profile import runtime_profile_values

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refused
from gpu_marketplace.manager import __main__ as entrypoint
from gpu_marketplace.manager.runtime_profile import (
    build_runtime_resources,
    validate_runtime_profile,
)
from gpu_marketplace.manager.supervisor import PHASE3_MANAGER_GROUPS, ManagerGroup

DEFERRED = [
    ("gpu_marketplace.faucet.service", "FaucetService"),
    ("gpu_marketplace.faucet.finish", "ClaimFinisher"),
    ("gpu_marketplace.faucet.finish_sweep", "FinishSweeper"),
    ("gpu_marketplace.repositories.faucet", "PostgresFaucetStore"),
    ("gpu_marketplace.repositories.dispute_resolution", "PostgresDisputeResolution"),
    ("gpu_marketplace.repositories.protected_reader", "ProtectedReferenceProvider"),
    (
        "gpu_marketplace.repositories.protected_reader_deadline",
        "BoundedReferenceProvider",
    ),
    ("gpu_marketplace.disputes.reader_client", "HttpProtectedVerdictClient"),
    ("gpu_marketplace.disputes.verdict_provider", "ProtectedVerdictProvider"),
]


@pytest.fixture
def traps(monkeypatch) -> list[str]:
    """Every deferred constructor records and refuses."""
    built: list[str] = []
    for module_name, class_name in DEFERRED:

        def refuse(self, *args, _name=class_name, **kwargs):
            built.append(_name)
            raise AssertionError(f"{_name} was constructed by the default composition")

        monkeypatch.setattr(
            getattr(importlib.import_module(module_name), class_name),
            "__init__",
            refuse,
        )
    return built


def test_the_default_composition_mounts_only_the_three_phase2_runners(
    traps: list[str],
) -> None:
    async def scenario() -> None:
        resources = await build_runtime_resources(
            validate_runtime_profile(runtime_profile_values()),
            database_url="postgresql+psycopg://gpm_manager_app:p@localhost/test",
            purge_database_url="postgresql+psycopg://gpm_purge_app:q@localhost/test",
            dispatch_token="A" * 43,
        )
        try:
            built = entrypoint.assemble_runtime_composition(resources)
            built.build_supervisor(
                stop_event=asyncio.Event()
            )  # runs every runner factory
            assert set(built._runner_factories) == set(ManagerGroup)
            assert built._phase3_runner_factories is None
            assert not {group.value for group in resources.admission.lanes} & {
                g.value for g in PHASE3_MANAGER_GROUPS
            }
            assert resources.admission.snapshot().accepted_operations == 0
            await built.resource_lifecycle.cleanup_before_start()
        finally:
            resources.runtime_engine.dispose()
            resources.probe_engine.dispose()
            resources.purge_engine.dispose()

    asyncio.run(scenario())
    assert traps == []


def test_the_entrypoint_without_a_profile_runs_with_no_composition_at_all(
    monkeypatch, traps: list[str]
) -> None:
    received: list[dict] = []

    async def capture(**kwargs) -> None:
        received.append(kwargs)

    monkeypatch.delenv("GPU_MARKETPLACE_MANAGER_RUNTIME_PROFILE", raising=False)
    monkeypatch.setattr(entrypoint, "run", capture)
    asyncio.run(entrypoint.main())
    assert received == [{}] and traps == []


def test_no_verdict_comes_out_of_an_unconfigured_provider() -> None:
    from uuid import uuid4

    from gpu_marketplace.disputes.verdict_provider import ProtectedVerdictProvider

    subject = DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())
    assert type(ProtectedVerdictProvider().verdict(subject)) is Refused
