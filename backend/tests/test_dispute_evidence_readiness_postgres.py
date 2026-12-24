"""The resolver behind the real database readiness inspection (B-DIS, packet test 12).

A drifted guard, column default or privilege makes ``TX-RESOLVE-DISPUTE`` defer: nothing is corrected, resolved or
counted as an attempt. The verdict is an in-process fake; everything that judges the database is the real rollout
inspection under the native ``gpm_manager_app`` login. Each case restores the database and then resolves the same
Dispute, so the deferral is shown to come from the drift alone.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters
from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from dispute_pg_support import MANAGER_LOGIN, Disputable, insert_open_dispute
from gpu_marketplace.disputes.comparison_ports import DisputeSubject
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
from test_dispute_evidence_version_postgres import (  # noqa: F401 - fixtures
    READER,
    at_head,
    seed_with_reference,
)
from test_dispute_resolution_postgres import C, FakeVerdicts, mismatch, retry_state, snapshot
from test_rollout_readiness_postgres import BUDGETS, Logins, changed, logins, owner, run, script  # noqa: F401 - fixtures

DRIFTS = {
    "guard-disabled": (
        "ALTER TABLE public.signed_results DISABLE TRIGGER trg_signed_results_evidence_guard",
        "ALTER TABLE public.signed_results ENABLE TRIGGER trg_signed_results_evidence_guard",
    ),
    "column-default-dropped": (
        "ALTER TABLE public.simulation_references ALTER COLUMN evidence_version DROP DEFAULT",
        "ALTER TABLE public.simulation_references ALTER COLUMN evidence_version SET DEFAULT gen_random_uuid()",
    ),
    "manager-reads-the-seed": (
        "GRANT SELECT (seed_value) ON public.simulation_references TO gpm_manager_rw",
        "REVOKE SELECT (seed_value) ON public.simulation_references FROM gpm_manager_rw",
    ),
    "reader-group-widened": (
        f"GRANT SELECT (seed_value) ON public.simulation_references TO {READER}",
        f"REVOKE SELECT (seed_value) ON public.simulation_references FROM {READER}",
    ),
}


@pytest.fixture(autouse=True)
def _attested_from_the_database(owner: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeVerdicts, "source", owner)


def disputed(engine: Engine) -> tuple[Disputable, str]:
    seeded = seed_with_reference(engine)
    return seeded, insert_open_dispute(engine, seeded)


def gated(logins: Logins, script: ScriptDirectory, verdicts) -> PostgresDisputeResolution:  # noqa: ANN001
    sessions = sessionmaker(logins.track(create_engine(logins.url(MANAGER_LOGIN))))
    return PostgresDisputeResolution(
        sessions,
        verdicts,
        lock_timeout_ms=10_000,
        statement_timeout_ms=15_000,
        readiness=PostgresPhase2ReadinessOperation(logins.engine(), script, BUDGETS),
    )


def assert_nothing_written(engine: Engine, seeded: Disputable, dispute_id: str, before: dict) -> None:
    assert snapshot(engine, seeded) == before
    assert retry_state(engine, dispute_id).resolution_attempts == 0


def assert_resolves_once_restored(adapter: PostgresDisputeResolution, dispute_id: str) -> None:
    resolved = adapter.resolve(UUID(dispute_id))
    assert (resolved.state, resolved.decision, resolved.correction_applied) == (ResolutionState.RESOLVED, "UPHELD", True)


@pytest.mark.parametrize("drift", sorted(DRIFTS))
def test_t12_a_drifted_database_defers_before_the_verdict_is_asked(
    at_head: Engine, logins: Logins, script: ScriptDirectory, drift: str
) -> None:
    seeded, dispute_id = disputed(at_head)
    before = snapshot(at_head, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    adapter = gated(logins, script, verdicts)
    with changed(at_head, *DRIFTS[drift]):
        assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.DEFERRED_NOT_READY, UUID(dispute_id))
        assert verdicts.calls == 0
        assert_nothing_written(at_head, seeded, dispute_id, before)
    assert_resolves_once_restored(adapter, dispute_id)


@pytest.mark.parametrize("drift", sorted(DRIFTS))
def test_t12_drift_while_the_verdict_is_computed_drops_the_verdict(
    at_head: Engine, logins: Logins, script: ScriptDirectory, drift: str
) -> None:
    seeded, dispute_id = disputed(at_head)
    before = snapshot(at_head, seeded)
    apply, restore = DRIFTS[drift]
    inner = mismatch(C.WORKER_FAULT)
    drifted: list[Callable[[], None]] = []

    class DriftsOnce:
        def verdict(self, subject: DisputeSubject):  # noqa: ANN201
            answer = inner.verdict(subject)  # computed against the sound database
            if not drifted:
                run(at_head, apply)
                drifted.append(lambda: run(at_head, restore))
            return answer

    adapter = gated(logins, script, DriftsOnce())
    try:
        assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.DEFERRED_NOT_READY, UUID(dispute_id))
        assert inner.calls == 1
        assert_nothing_written(at_head, seeded, dispute_id, before)
    finally:
        for undo in drifted:
            undo()
    assert_resolves_once_restored(adapter, dispute_id)
