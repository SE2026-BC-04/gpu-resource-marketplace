"""Owner evidence statements against ``TX-RESOLVE-DISPUTE`` that already holds the evidence fence (B-DIS, test 3, order b).

The resolver is the real one under the Manager login; only the protected verdict is the in-process fake, so no claim is
made about the real reader. The writers are the owner statements with triggers enabled, which are inside the 0031
guarantee. Disabled triggers and replication-role sessions are outside it and are not exercised. Waiting is on observed
lock state, never slept on.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from dispute_pg_support import (
    MANAGER_LOGIN,
    blocked_on_lock,
    insert_open_dispute,
    wait_for,
)
from gpu_marketplace.disputes.comparison_ports import Comparison
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from sqlalchemy import text
from sqlalchemy.engine import Engine
from test_dispute_resolution_postgres import (
    assume_ready,
    _DELETION,
    _REPLACEMENT,
    _REVERSION,
    C,
    FakeVerdicts,
    mismatch,
    seed_job,
    snapshot,
)
from test_job_purge_postgres import paused
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture(autouse=True)
def _attested_from_the_database(owner: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeVerdicts, "source", owner)


def _versions(owner: Engine, job_id: object) -> list[UUID]:
    with owner.connect() as c:
        return list(
            c.execute(
                text(
                    "SELECT evidence_version FROM simulation_references WHERE job_id = :j"
                ),
                {"j": job_id},
            ).scalars()
        )


@pytest.mark.parametrize("comparison", ["match", "mismatch"])
@pytest.mark.parametrize(
    ("change", "rows_after"),
    [(_REVERSION, 1), (_DELETION, 0), (_REPLACEMENT, 1)],
    ids=["reversion", "deletion", "replacement"],
)
def test_an_owner_writer_waits_for_the_resolver_holding_the_fence_and_commits_only_after_it(
    owner: Engine, native, change: str, rows_after: int, comparison: str
) -> None:
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    versions = _versions(owner, seeded.job_id)
    verdicts = (
        FakeVerdicts(Comparison.MATCH)
        if comparison == "match"
        else mismatch(C.WORKER_FAULT)
    )
    sessions = native(MANAGER_LOGIN)
    adapter = PostgresDisputeResolution(
        sessions, verdicts, lock_timeout_ms=10_000, statement_timeout_ms=15_000, readiness=assume_ready
    )

    def write() -> None:
        with owner.begin() as c:
            c.execute(text(change), {"j": seeded.job_id})

    with (
        ThreadPoolExecutor(max_workers=2) as pool,
        paused(sessions.kw["bind"], "gpm:dispute-evidence:") as pause,
    ):
        resolving = pool.submit(adapter.resolve, UUID(dispute_id))
        assert pause.holding.wait(30), "the resolver never took the evidence fence"
        writing = pool.submit(write)
        wait_for(
            lambda: blocked_on_lock(owner, owner.url.username or "", "advisory"),
            what="the writer at the fence",
        )
        assert not writing.done()
        assert _versions(owner, seeded.job_id) == versions
        assert snapshot(owner, seeded) == before
        pause.release.set()
        outcome = resolving.result(30)
        writing.result(30)

    decision = "REJECTED" if comparison == "match" else "UPHELD"
    assert outcome == Resolution(
        ResolutionState.RESOLVED,
        UUID(dispute_id),
        decision=decision,
        correction_applied=comparison == "mismatch",
    )
    after = snapshot(owner, seeded)
    assert after["dispute"][:2] == ("RESOLVED", decision)  # type: ignore[index]
    assert after["receipt"] == before["receipt"]
    if comparison == "match":
        assert (after["contribution"], after["aggregate"]) == (
            before["contribution"],
            before["aggregate"],
        )
    else:
        assert after["contribution"] != before["contribution"]
    remaining = _versions(owner, seeded.job_id)
    assert len(remaining) == rows_after
    assert set(remaining).isdisjoint(versions)
