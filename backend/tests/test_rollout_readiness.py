"""Phase 2B rollout readiness probe (P2B-MIG-05): fail-closed behaviour that needs no database."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event

from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.rollout_readiness import (
    PHASE2_ROLLOUT_REVISION,
    RolloutReadiness,
    probe_phase2_rollout,
)
from gpu_marketplace.manager.service import run_manager

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FAKE_SECRET = "not-a-real-password"
# Port 1 on loopback: nothing listens there.
UNREACHABLE_URL = f"postgresql+psycopg://probe_user:{FAKE_SECRET}@127.0.0.1:1/probe_database"


def repository_script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))


def unreachable_engine():
    return create_engine(UNREACHABLE_URL, connect_args={"connect_timeout": 2})


def test_the_probe_is_pinned_to_the_r2_revision() -> None:
    assert PHASE2_ROLLOUT_REVISION == "0007_phase2b_r2_grants"
    assert repository_script().get_revision(PHASE2_ROLLOUT_REVISION).down_revision == "0006_phase2b_schema"


def test_only_a_report_without_problems_is_ready() -> None:
    assert RolloutReadiness(()).ready
    assert not RolloutReadiness(("schema: something is missing",)).ready


def test_an_unreachable_database_blocks_without_leaking_the_connection_string() -> None:
    engine = unreachable_engine()
    try:
        report = probe_phase2_rollout(engine, repository_script())
    finally:
        engine.dispose()

    assert not report.ready
    (problem,) = report.problems
    assert problem.startswith("database: ")
    assert FAKE_SECRET not in problem
    assert "probe_user" not in problem
    assert "127.0.0.1" not in problem


def test_a_script_directory_without_the_pinned_revision_blocks_before_connecting(tmp_path: Path) -> None:
    (tmp_path / "versions").mkdir()
    engine = unreachable_engine()
    connects: list[bool] = []
    event.listen(engine, "do_connect", lambda *_: connects.append(True))
    try:
        report = probe_phase2_rollout(engine, ScriptDirectory(str(tmp_path)))
    finally:
        engine.dispose()

    assert not report.ready
    (problem,) = report.problems
    assert problem.startswith(f"revision: {PHASE2_ROLLOUT_REVISION} is not available")
    assert connects == []


def test_a_blocked_report_keeps_the_manager_from_starting() -> None:
    """Composition over the existing ``database_probe`` seam; nothing wires this in production yet."""
    engine = unreachable_engine()

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match="PostgreSQL readiness"):
            # The timeout turns a probe that wrongly reports ready into a failure instead of a hang.
            await asyncio.wait_for(
                run_manager(
                    settings=Settings(_env_file=None),
                    database_probe=lambda: probe_phase2_rollout(engine, repository_script()).ready,
                ),
                timeout=15,
            )

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()
