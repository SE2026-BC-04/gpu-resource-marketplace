"""The real evidence writers against the per-Job fence of ``0031_dispute_evidence_version`` (B-DIS, packet tests 3 and 9).

A session holding the SHARED fence stands for the resolver at its locked recheck. Each production writer (Manager
finalization, API submit, Manager purge cascade) and a direct owner ``DELETE`` or replacement of a disputed reference
must wait for it and commit only after it ends; waiting is read from ``pg_stat_activity``, never slept on. The admission
writer is in ``test_dispute_evidence_admission_race_postgres.py``.
Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from db_safety import TestDatabase
from sqlalchemy import event, text
from sqlalchemy.engine import Engine, make_url

from dispute_pg_support import MANAGER_LOGIN, blocked_on_lock, wait_for
from gpu_marketplace.jobs.purge_ports import PurgeOutcome
from test_dispute_purge_postgres import GRAPH_TABLES, graph_rows, seed
from test_finalization_repository_contract_postgres import World, finalize, world  # noqa: F401 - fixture
from test_finalization_repository_support import manager_engine  # noqa: F401 - fixture
from test_job_purge_postgres import LOGIN as PURGE_LOGIN
from test_job_purge_postgres import owner, provider, purge_engine  # noqa: F401 - owner and purge_engine are fixtures
from test_jobs_submit_adapter_postgres import seed_listing, submit, submit_service  # noqa: F401 - fixture

_SHARED_FENCE = text(
    "SELECT pg_advisory_xact_lock_shared(hashtextextended("
    "'gpm:dispute-evidence:' || CAST(CAST(:job AS uuid) AS text), 0))"
)


@contextmanager
def fence_held(engine: Engine, job_id: object):  # noqa: ANN201
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(_SHARED_FENCE, {"job": str(job_id)})
            yield
        finally:
            transaction.rollback()


def rows(engine: Engine, table: str, job_id: object) -> int:
    with engine.connect() as connection:
        return connection.execute(
            text(f"SELECT count(*) FROM {table} WHERE job_id = :job"), {"job": str(job_id)}
        ).scalar_one()


def run_behind_the_fence(  # noqa: ANN201
    engine: Engine, job_id: object, login: str, writer: Callable[[], object], unchanged: Callable[[], bool]
):
    """Run ``writer`` while the shared fence is held; it must wait, change nothing, then finish."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        with fence_held(engine, job_id):
            running = pool.submit(writer)
            wait_for(lambda: blocked_on_lock(engine, login, "advisory"), what="the writer at the evidence fence")
            assert not running.done()
            assert unchanged()
        return running.result(30)


def test_the_real_finalization_inserts_the_receipt_only_after_the_fence_is_released(world: World) -> None:  # noqa: F811
    job, candidate = world.seed()
    receipt = candidate.receipt()

    run_behind_the_fence(
        world.owner,
        job.job_id,
        MANAGER_LOGIN,
        lambda: finalize(world, job, receipt),
        lambda: rows(world.owner, "signed_results", job.job_id) == 0,
    )

    assert rows(world.owner, "signed_results", job.job_id) == 1


def test_the_real_submit_inserts_the_reference_only_after_the_fence_is_released(
    submit_service, test_database: TestDatabase  # noqa: F811
) -> None:
    engine, service = submit_service
    fixture = seed_listing(engine)
    login = make_url(test_database.url).username or ""
    reached, fenced = threading.Event(), threading.Event()
    job_ids: list[object] = []

    def pause(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        # The submit adapter takes the Job id from the database, so it is read just before the reference INSERT.
        if "INSERT INTO simulation_references" in statement:
            job_ids.append(parameters["job_id"])
            reached.set()
            assert fenced.wait(30), "the test never took the fence"

    event.listen(engine, "before_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(submit, service, fixture, key="evidence-fence-submit-01")
            assert reached.wait(30)
            with fence_held(engine, job_ids[0]):
                fenced.set()
                wait_for(lambda: blocked_on_lock(engine, login, "advisory"), what="the submit at the evidence fence")
                assert not running.done()
            result = running.result(30)
    finally:
        fenced.set()
        event.remove(engine, "before_cursor_execute", pause)

    assert result.job.id == job_ids[0]
    assert rows(engine, "simulation_references", result.job.id) == 1


def test_the_real_purge_cascade_removes_evidence_only_after_the_fence_is_released(
    owner: Engine, purge_engine: Engine  # noqa: F811
) -> None:
    job_id, _ = seed(owner, status="RESOLVED", marker=False)
    before = graph_rows(owner, job_id)

    outcome = run_behind_the_fence(
        owner,
        job_id,
        PURGE_LOGIN,
        lambda: provider(purge_engine).purge(job_id),
        lambda: graph_rows(owner, job_id) == before,
    )

    assert outcome == PurgeOutcome.purged()
    assert graph_rows(owner, job_id) == dict.fromkeys(GRAPH_TABLES, 0)


_DELETION = "DELETE FROM simulation_references WHERE job_id = :j"
_REPLACEMENT = (
    "WITH gone AS (DELETE FROM simulation_references WHERE job_id = :j RETURNING *) "
    "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest) "
    "SELECT job_id, seed_value, algorithm_version, expected_outcome, expected_digest FROM gone"
)


@pytest.mark.parametrize(
    ("statement", "rows_after"), [(_DELETION, 0), (_REPLACEMENT, 1)], ids=["deletion", "replacement"]
)
def test_an_owner_delete_of_a_disputed_reference_waits_for_the_fence(
    owner: Engine, statement: str, rows_after: int  # noqa: F811
) -> None:
    """Packet test 3, order (b), for the owner statements that remove the row; re-versioning is EV07."""
    job_id, _ = seed(owner, status="OPEN", marker=False)

    def versions() -> list[object]:
        with owner.connect() as connection:
            return list(
                connection.execute(
                    text("SELECT evidence_version FROM simulation_references WHERE job_id = :j"), {"j": str(job_id)}
                ).scalars()
            )

    def writer() -> None:
        with owner.begin() as connection:
            connection.execute(text(statement), {"j": str(job_id)})

    before = versions()

    run_behind_the_fence(owner, job_id, owner.url.username or "", writer, lambda: versions() == before)

    after = versions()
    assert len(after) == rows_after
    assert set(after).isdisjoint(before)
