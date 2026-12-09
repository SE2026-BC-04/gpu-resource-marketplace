"""Cross-path stress and killed holders for the Worker incident fence (FEN-DB-14 and the rest of FEN-DB-12).

``TV3_INCIDENT_FENCE_DELTA.md`` section 3.1 and ``TV2_DOMAIN_FENCE_PREP.md`` slice 4. Every path of slices 1 to 3b
(allocation, ``open_intent``, ``finalize_one``, ``deadline_fallback``, ``settle_terminal_pending``, the first Outbox
claim and the repair claim) runs for real under the native ``gpm_manager_app`` login while, against the same Worker,
the real hold setter and a real key writer run under the reserved provisioning login.

What this shows: no ``40P01`` and no other error, every call ends in one of the two shapes a commit order allows (the
effect and no hold seen, or the hold seen and nothing written), the hold is durable and the key writer succeeds under
it. What it does not show: *which* order happened. Interleavings are left to the scheduler (with a small random
stagger), so each commit order is proven by the deterministic both-orders tests of the slice files, not here. It is not
a load test and it proves nothing about production parameters (PENDING_PARAMS).

Killed holders: a setter killed before its ``COMMIT`` leaves no hold and frees the Worker lock for a queued domain call
(an unknown ``COMMIT`` whose result is "not durable"); a domain call killed while it holds the shared Worker lock frees
a queued setter and writes nothing. The ``COMMIT`` whose result is "durable" is
``test_a_lost_commit_answer_is_exit_3_unless_the_read_back_proves_the_hold``.

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
import test_domain_fence_allocation_postgres as allocation
import test_domain_fence_outbox_claim_postgres as outbox_claim
import test_domain_fence_repair_postgres as repair_claim
import test_outbox_repair_postgres as repair
from db_safety import TestDatabase
from gpu_marketplace.manager.allocation_ports import Blocked
from gpu_marketplace.key_provisioning.service import KeyLifecycleError
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from key_lifecycle_fakes import material
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from test_domain_fence_settlement_postgres import arrange, expected_slot
from test_finalization_repository_support import snapshot
from test_ga6_provisioning_writer_postgres import terminate
from test_key_provisioning_role_postgres import provisioning_login
from test_outbox_delivery_postgres import native, owner_engine, sessions  # noqa: F401 - fixtures
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - autouse fixture
from test_worker_security_hold_writer_postgres import (
    CLEAR,
    PausedCommit,
    fence,
    lifecycle,
    setter,
    wait_until,
    worker_lock_waiters,
)

__all__ = ["native", "owner_engine", "sessions"]

PATHS = (
    "allocation",
    "open_intent",
    "finalize_one",
    "deadline_fallback",
    "settle_terminal_pending",
    "outbox_claim",
    "repair_claim",
)
ROUNDS = 6
STAGGER_SECONDS = 0.004


@dataclass
class Scenario:
    """One path call ready to run, the Worker it works for and how to tell what it left behind."""

    worker_id: UUID
    call: Callable[[], Any]
    is_held: Callable[[Any], bool]
    state: Callable[[], Any]
    # What a held call leaves, from the state before it: unchanged, except that a held ``T2`` closes its own slot.
    held_state: Callable[[Any], Any] = lambda before: before  # noqa: E731
    # A refusal the concurrent key writer can cause without the fence: nothing is written either.
    is_refused: Callable[[Any], bool] = lambda result: False  # noqa: E731


def manager_of(sessions: sessionmaker[Session]) -> Engine:
    return sessions.kw["bind"]


def _worker_of_job(owner: Engine, job_id: str) -> UUID:
    with owner.connect() as connection:
        return connection.execute(text("SELECT worker_id FROM jobs WHERE id = :j"), {"j": job_id}).scalar_one()


def build(owner: Engine, sessions: sessionmaker[Session], path: str) -> Scenario:
    manager = manager_of(sessions)
    if path == "allocation":
        seed, proof = allocation.seeded(owner)
        job_id = seed.job_id

        def allocation_state() -> Any:
            with owner.connect() as c:
                return tuple(
                    tuple(map(tuple, c.execute(text(query), {"j": job_id, "l": seed.listing_id}).all()))
                    for query in (
                        "SELECT status, started_at FROM jobs WHERE id = :j",
                        "SELECT state FROM allocations WHERE job_id = :j",
                        "SELECT allocated_gpu_count FROM gpu_listings WHERE id = :l",
                        "SELECT e.event_id FROM execution_outbox e JOIN execution_attempts a "
                        "ON a.attempt_id = e.attempt_id WHERE a.job_id = :j",
                    )
                )

        return Scenario(
            UUID(seed.worker_id),
            lambda: allocation.allocate(manager, seed.listing_id, proof),
            lambda result: result == allocation.HELD,
            allocation_state,
            is_refused=lambda result: result == Blocked("SIGNER_NOT_READY"),  # the rotation moved the proof's key
        )
    if path in ("open_intent", "finalize_one", "deadline_fallback", "settle_terminal_pending"):
        arranged = arrange(owner, manager, path)

        def settlement_state() -> Any:
            return snapshot(owner, arranged.job), _slot(owner, arranged)

        return Scenario(
            UUID(arranged.job.worker_id), lambda: arranged.call(manager), arranged.is_held, settlement_state,
            lambda before: (before[0], expected_slot(path)),
        )
    if path == "outbox_claim":
        seeded = outbox_claim.seed(owner)
        candidate = outbox_claim.hint(owner, seeded)
        return Scenario(
            candidate.worker_id,
            lambda: outbox_claim.claim(sessions, candidate),
            lambda result: result == outbox_claim.HELD,
            lambda: _without_global_counts(outbox_claim.state(owner, seeded)),
        )
    assert path == "repair_claim", path
    seeded = repair._acked(owner)
    return Scenario(
        UUID(repair_claim.worker_of(owner, seeded)),
        lambda: repair_claim.claim(sessions, seeded),
        lambda result: result == repair_claim.held_noop(),
        lambda: repair_claim.state(owner, seeded),
    )


def _without_global_counts(state: tuple[Any, Any]) -> tuple[Any, Any]:
    """``results`` counts every signed result of the database; another path's finalization changes it."""
    row, execution = state
    return row, {name: value for name, value in execution.items() if name != "results"}


def _slot(owner: Engine, arranged: Any) -> Any:
    from test_domain_fence_settlement_postgres import slot

    return slot(owner, arranged.job)


@dataclass
class Round:
    scenario: Scenario
    before: Any
    path: Future
    hold: Future
    key: Future


def start_round(
    pool: ThreadPoolExecutor, owner: Engine, login: Engine, scenario: Scenario, start: threading.Barrier,
    rng: random.Random,
) -> Round:
    """Submit the path call, the setter and a key writer of one Worker; all three wait on ``start`` first."""
    staggers = [rng.random() * STAGGER_SECONDS for _ in range(3)]
    item = material(scenario.worker_id)
    with owner.connect() as connection:  # every seeded Worker has one active key: the writer rotates it
        active = connection.execute(
            text("SELECT key_id FROM worker_public_keys WHERE worker_id = :w AND retired_at IS NULL"),
            {"w": scenario.worker_id},
        ).scalar_one()

    def run(delay: float, work: Callable[[], Any]) -> Any:
        start.wait(30)
        threading.Event().wait(delay)
        return work()

    before = scenario.state()
    return Round(
        scenario,
        before,
        pool.submit(run, staggers[0], scenario.call),
        pool.submit(run, staggers[1], lambda: setter(login.connect).set_hold(scenario.worker_id, expected_version=0)),
        pool.submit(run, staggers[2], lambda: lifecycle(login.connect).rotate(item, expected_active_key_id=active)),
    )


def check_round(owner: Engine, finished: Round) -> bool:
    """No error of any kind, a durable hold, a registered key, and one of the two shapes for the path call."""
    for name, future in (("path", finished.path), ("setter", finished.hold), ("key writer", finished.key)):
        error = future.exception(timeout=60)
        assert error is None, f"{name} failed: {type(error).__name__} {getattr(error, 'code', '')} sqlstate={getattr(error, 'sqlstate', None)} {error!s:.200}"
    assert finished.hold.result().outcome == "HELD"
    assert finished.key.result().outcome == "REGISTERED"
    held_at_worker = fence(owner, finished.scenario.worker_id)
    assert held_at_worker[0] is True and held_at_worker[2] == 1
    result, after = finished.path.result(), finished.scenario.state()
    if finished.scenario.is_held(result):
        assert after == finished.scenario.held_state(finished.before), f"a held call wrote: {finished.before!r} -> {after!r}"
        return True
    if finished.scenario.is_refused(result):
        assert after == finished.before, "a refused call wrote something"
        return False
    assert after != finished.before, f"neither held nor an effect: {result!r}"
    return False


@pytest.mark.parametrize("path", PATHS)
def test_a_path_a_setter_and_a_key_writer_on_one_worker_never_deadlock(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase, path: str  # noqa: F811
) -> None:
    rng = random.Random(f"fence-stress-{path}")
    with provisioning_login(owner_engine, test_database) as login, ThreadPoolExecutor(3) as pool:
        for _ in range(ROUNDS):
            scenario = build(owner_engine, sessions, path)
            start = threading.Barrier(3)
            check_round(owner_engine, start_round(pool, owner_engine, login, scenario, start, rng))
    assert manager_of(sessions).pool.checkedout() == 0


def test_every_path_runs_at_once_against_its_own_setter_and_key_writer(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase  # noqa: F811
) -> None:
    rng = random.Random("fence-stress-all")
    with provisioning_login(owner_engine, test_database) as login, ThreadPoolExecutor(3 * len(PATHS)) as pool:
        for _ in range(3):
            scenarios = [build(owner_engine, sessions, path) for path in PATHS]
            start = threading.Barrier(3 * len(PATHS))
            rounds = [start_round(pool, owner_engine, login, scenario, start, rng) for scenario in scenarios]
            for finished in rounds:
                check_round(owner_engine, finished)
    assert manager_of(sessions).pool.checkedout() == 0


# --- killed holders (FEN-DB-12) -----------------------------------------------------------


def test_a_setter_killed_before_its_commit_sets_nothing_and_a_queued_path_goes_through(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase  # noqa: F811
) -> None:
    """The unknown ``COMMIT`` whose result is "not durable": the hold is absent, the Worker lock is free."""
    scenario = build(owner_engine, sessions, "open_intent")
    before = scenario.state()
    with provisioning_login(owner_engine, test_database) as login, ThreadPoolExecutor(2) as pool:
        paused = PausedCommit(login.connect)
        hold: Future = pool.submit(setter(paused).set_hold, scenario.worker_id, expected_version=0)
        assert paused.at_commit.wait(20)
        path: Future = pool.submit(scenario.call)
        wait_until(lambda: worker_lock_waiters(owner_engine) == 1, "the path to queue behind the setter")
        assert paused.pid is not None
        terminate(owner_engine, paused.pid)  # the server rolls the setter back and frees the lock
        result = path.result(timeout=20)
        assert not scenario.is_held(result), result
        assert scenario.state() != before and fence(owner_engine, scenario.worker_id) == CLEAR
        paused.release.set()  # the setter learns of it only now
        with pytest.raises(KeyLifecycleError) as lost:
            hold.result(timeout=20)
        assert lost.value.code == "HOLD_NOT_COMMITTED"  # read back: not held, and nothing was retried
        assert fence(owner_engine, scenario.worker_id) == CLEAR
        assert setter(login.connect).set_hold(scenario.worker_id, expected_version=0).outcome == "HELD"
    assert fence(owner_engine, scenario.worker_id)[0::2] == (True, 1)


@pytest.mark.parametrize("path", ["allocation", "open_intent", "outbox_claim", "repair_claim"])
def test_a_path_killed_while_it_holds_the_shared_worker_lock_lets_the_setter_through_and_writes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase, path: str  # noqa: F811
) -> None:
    scenario = build(owner_engine, sessions, path)
    before = scenario.state()
    with provisioning_login(owner_engine, test_database) as login, ThreadPoolExecutor(2) as pool:
        with allocation.paused_after(manager_of(sessions), "pg_advisory_xact_lock_shared") as (holding, release, pids):
            call: Future = pool.submit(scenario.call)
            assert holding.wait(20)
            hold: Future = pool.submit(setter(login.connect).set_hold, scenario.worker_id, expected_version=0)
            wait_until(lambda: worker_lock_waiters(owner_engine) == 1, "the setter to queue behind the shared holder")
            assert fence(owner_engine, scenario.worker_id) == CLEAR and not hold.done()
            terminate(owner_engine, pids[0])
            assert hold.result(timeout=20).outcome == "HELD"  # the dead holder no longer blocks it
            release.set()
            with pytest.raises(DependencyUnavailable):  # the answer is lost: nothing is claimed, nothing retried
                call.result(timeout=20)
    assert scenario.state() == before
    assert fence(owner_engine, scenario.worker_id)[0::2] == (True, 1)
    assert manager_of(sessions).pool.checkedout() == 0
