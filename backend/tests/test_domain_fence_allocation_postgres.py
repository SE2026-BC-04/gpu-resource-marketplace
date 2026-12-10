"""Incident fence on allocation and Listing discovery (``TV3_INCIDENT_FENCE_DELTA.md`` 3.2: FEN-DB-06, -13).

Real PostgreSQL, the native Manager login, the reserved provisioning login for the setter, deterministic barriers.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine

from db_safety import TestDatabase
from fence_pg_support import at_fenced_head  # noqa: F401 - autouse
from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, Noop
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from phase2_pg_support import seed_phase1
from test_allocation_discovery_postgres import discovery
from test_allocation_transaction_postgres import adapter, signer
from test_ga6_provisioning_writer_postgres import (
    WORKER_HELD,
    WORKER_SHARED,
    WORKER_SHARED_WANTED,
    WORKER_WANTED,
    advisory_locks,
    backend_pid,
    wait_for_locks,
    watched,
)
from test_key_provisioning_role_postgres import provisioning_login, run
from test_phase2_role_grants_postgres import native_engines, r1_database, r2_database  # noqa: F401
from test_schema_constraints import add_job, add_listing, add_worker
from test_worker_key_unique_postgres import started
from test_worker_security_hold_postgres import SET_HOLD, WORKER_LOCK
from test_worker_security_hold_writer_postgres import setter

MANAGER = "gpm_manager_app"
HELD = Blocked("WORKER_SECURITY_HOLD")


@pytest.fixture
def owner(r2_database: Engine) -> Engine:  # noqa: F811
    return r2_database


def seeded(owner: Engine) -> tuple[Any, Any]:
    with owner.begin() as c:
        seed = seed_phase1(c, status="QUEUED")
        proof = signer(c, seed)
    return seed, proof


def hold(owner: Engine, worker_id: str) -> None:
    with owner.begin() as c:
        c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()


def graph(owner: Engine) -> tuple[Any, ...]:
    """Everything an allocation may write."""
    with owner.connect() as c:
        return tuple(
            tuple(map(tuple, c.execute(text(query)).all()))
            for query in (
                "SELECT id, allocated_gpu_count, updated_at FROM gpu_listings ORDER BY id",
                "SELECT id, status, started_at FROM jobs ORDER BY id",
                "SELECT job_id, state FROM allocations ORDER BY job_id",
                "SELECT attempt_id FROM execution_attempts ORDER BY attempt_id",
                "SELECT event_id FROM execution_outbox ORDER BY event_id",
            )
        )


def allocate(
    engine: Engine,
    listing_id: str,
    proof: Any,
    *,
    lock_timeout_ms: int = 1_500,
    statement_timeout_ms: int = 7_000,
) -> Any:
    return adapter(
        engine,
        lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    ).allocate_one_listing(UUID(listing_id), proof)


@contextmanager
def paused_after(engine: Engine, fragment: str) -> Iterator[tuple[Event, Event, list[int]]]:
    """Stop the engine's first statement containing ``fragment`` after it ran, inside its transaction.

    The list receives the backend PID of the stopped transaction.
    """
    holding, release = Event(), Event()
    pids: list[int] = []

    def stop(connection, _cursor, statement, *_args) -> None:  # noqa: ANN001
        if fragment in statement and not holding.is_set():
            pids.append(backend_pid(connection))
            holding.set()
            assert release.wait(30)

    event.listen(engine, "after_cursor_execute", stop)
    try:
        yield holding, release, pids
    finally:
        release.set()
        event.remove(engine, "after_cursor_execute", stop)


# --- allocation -------------------------------------------------------------------


def test_a_held_worker_is_blocked_with_a_valid_signer_and_nothing_is_written(
    owner: Engine, native_engines: dict[str, Engine]  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    hold(owner, seed.worker_id)
    before = graph(owner)

    assert allocate(native_engines[MANAGER], seed.listing_id, proof) == HELD
    assert graph(owner) == before
    assert native_engines[MANAGER].pool.checkedout() == 0


def test_another_worker_still_allocates(owner: Engine, native_engines: dict[str, Engine]) -> None:  # noqa: F811
    held, held_proof = seeded(owner)
    other, other_proof = seeded(owner)
    hold(owner, held.worker_id)

    assert allocate(native_engines[MANAGER], held.listing_id, held_proof) == HELD
    assert isinstance(allocate(native_engines[MANAGER], other.listing_id, other_proof), Allocated)


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("paused", Blocked("LISTING_NOT_ACTIVE")),
        ("empty", Noop("NO_QUEUED_HEAD")),
        ("bad_signer", HELD),
    ],
)
def test_the_hold_is_reported_where_an_allocation_would_otherwise_go_on(
    owner: Engine, native_engines: dict[str, Engine], setup: str, expected: Any  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    if setup == "paused":
        run(owner, f"UPDATE gpu_listings SET status = 'PAUSED' WHERE id = '{seed.listing_id}'")
    elif setup == "empty":
        run(owner, f"UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = '{seed.job_id}'")
    else:
        proof = replace(proof, key_id=uuid4())
    hold(owner, seed.worker_id)
    before = graph(owner)

    assert allocate(native_engines[MANAGER], seed.listing_id, proof) == expected
    assert graph(owner) == before


def test_the_fence_is_read_in_a_later_statement_than_the_worker_lock_and_before_any_write(
    owner: Engine, native_engines: dict[str, Engine]  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:  # noqa: ANN001
        statements.append(statement)

    engine = native_engines[MANAGER]
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert isinstance(allocate(engine, seed.listing_id, proof), Allocated)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    def position(fragment: str) -> int:
        found = [index for index, statement in enumerate(statements) if fragment in statement]
        assert found, fragment
        return found[0]

    lock, fence = position("pg_advisory_xact_lock_shared"), position("security_hold")
    first_write = next(i for i, s in enumerate(statements) if s.lstrip().startswith(("UPDATE", "INSERT")))
    assert "security_hold" not in statements[lock]
    assert lock < position("FOR UPDATE OF gpu_listings") < fence < first_write
    assert lock < position("FOR UPDATE OF jobs") < fence


@pytest.mark.parametrize(
    "drift",
    [
        "REVOKE SELECT (security_hold) ON public.workers FROM gpm_manager_rw",
        "REVOKE SELECT (id, security_hold, security_hold_version) ON public.workers FROM gpm_manager_rw",
    ],
)
def test_an_unreadable_fence_fails_closed(
    owner: Engine, native_engines: dict[str, Engine], drift: str  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    run(owner, drift)
    before = graph(owner)

    with pytest.raises(DependencyUnavailable) as caught:
        allocate(native_engines[MANAGER], seed.listing_id, proof)

    assert caught.value.sqlstate == "42501"
    assert graph(owner) == before


# --- FEN-DB-06: both commit orders ------------------------------------------------


def test_an_allocation_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner: Engine, native_engines: dict[str, Engine], test_database: TestDatabase  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    before = graph(owner)
    manager = native_engines[MANAGER]
    unused_key = uuid4()  # neither side takes a key-identity lock
    with provisioning_login(owner, test_database) as login, login.connect() as setting:
        transaction = setting.begin()
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": seed.worker_id})
        assert setting.execute(text(SET_HOLD), {"w": seed.worker_id, "expected": 0}).one()
        setter_pid = backend_pid(setting)
        assert advisory_locks(owner, setter_pid, worker_id=seed.worker_id, key_id=unused_key) == {WORKER_HELD}
        with watched(manager) as allocating:
            thread, result = started(lambda: allocate(manager, seed.listing_id, proof))
            wait_for_locks(
                owner,
                allocating.wait(),
                worker_id=seed.worker_id,
                key_id=unused_key,
                locks={WORKER_SHARED_WANTED},
                blockers={setter_pid},
            )
        assert not result
        transaction.commit()
        thread.join(15)

    assert result == [HELD]
    assert graph(owner) == before


def test_a_setter_queued_behind_the_allocation_commits_after_it(
    owner: Engine, native_engines: dict[str, Engine], test_database: TestDatabase  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    manager = native_engines[MANAGER]
    unused_key = uuid4()
    with provisioning_login(owner, test_database) as login:
        with paused_after(manager, "security_hold") as (holding, release, pids), watched(login) as queued:
            allocating, allocated = started(lambda: allocate(manager, seed.listing_id, proof))
            assert holding.wait(15)
            assert advisory_locks(owner, pids[0], worker_id=seed.worker_id, key_id=unused_key) == {WORKER_SHARED}
            setting, held = started(lambda: setter(login.connect).set_hold(UUID(seed.worker_id), expected_version=0))
            wait_for_locks(
                owner,
                queued.wait(),
                worker_id=seed.worker_id,
                key_id=unused_key,
                locks={WORKER_WANTED},
                blockers={pids[0]},
            )
            assert not held and not allocated
            release.set()
            allocating.join(15)
            setting.join(15)

    assert isinstance(allocated[0], Allocated)
    assert not isinstance(held[0], BaseException), held[0]
    with owner.begin() as c:  # the hold now binds the next Job of the same Listing
        add_job(c, seed.client_id, seed.listing_id, seed.worker_id)
    before = graph(owner)
    assert allocate(manager, seed.listing_id, proof) == HELD
    assert graph(owner) == before


# --- FEN-DB-13: restart -----------------------------------------------------------


def test_a_new_engine_sees_the_hold_on_allocation_and_discovery(
    owner: Engine, native_engines: dict[str, Engine]  # noqa: F811
) -> None:
    seed, proof = seeded(owner)
    hold(owner, seed.worker_id)
    fresh = create_engine(native_engines[MANAGER].url)
    try:
        assert allocate(fresh, seed.listing_id, proof) == HELD
        assert discovery(fresh).discover_listings(cursor=None, max_listings=5).locators == ()
    finally:
        fresh.dispose()


# --- discovery (a hint only) ------------------------------------------------------


def listings(owner: Engine, count: int) -> tuple[str, list[UUID]]:
    with owner.begin() as c:
        _, worker_id = add_worker(c)
        return worker_id, [UUID(add_listing(c, worker_id)) for _ in range(count)]


def test_discovery_pages_past_held_workers_and_keeps_the_cursor_semantics(
    owner: Engine, native_engines: dict[str, Engine]  # noqa: F811
) -> None:
    held_worker, _ = listings(owner, 12)
    _, free = listings(owner, 3)
    hold(owner, held_worker)
    adapter_ = discovery(native_engines[MANAGER])
    ordered = sorted(free)

    # Twelve held Listings with a page of one must not hide the free ones, from any starting point.
    seen: list[UUID] = []
    cursor = None
    for _ in range(len(ordered) * 2):
        batch = adapter_.discover_listings(cursor=cursor, max_listings=1)
        seen += [locator.listing_id for locator in batch.locators]
        cursor = batch.cursor_after(len(batch.locators))
    assert seen == ordered * 2

    batch = adapter_.discover_listings(cursor=ordered[1], max_listings=8)
    assert [locator.listing_id for locator in batch.locators] == [ordered[2], ordered[0], ordered[1]]


def test_discovery_is_a_hint_that_neither_waits_for_nor_trusts_an_open_setter(
    owner: Engine, native_engines: dict[str, Engine]  # noqa: F811
) -> None:
    worker_id, ids = listings(owner, 2)
    adapter_ = discovery(native_engines[MANAGER])
    with owner.connect() as setting, setting.begin():
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        batch = adapter_.discover_listings(cursor=None, max_listings=5)
        assert [locator.listing_id for locator in batch.locators] == sorted(ids)

    assert adapter_.discover_listings(cursor=None, max_listings=5).locators == ()


@pytest.mark.parametrize("cursor_at", ["start", "between", "past_the_last"])
def test_discovery_stays_bounded_behind_many_held_listings(
    owner: Engine, native_engines: dict[str, Engine], cursor_at: str  # noqa: F811
) -> None:
    held_worker, held = listings(owner, 300)
    _, free = listings(owner, 5)
    hold(owner, held_worker)
    ordered = sorted(free)
    cursor, expected = {
        "start": (None, ordered[:3]),
        "between": (ordered[3], [ordered[4], ordered[0], ordered[1]]),
        "past_the_last": (max([*held, *free]), ordered[:3]),
    }[cursor_at]
    engine = native_engines[MANAGER]
    scans: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:  # noqa: ANN001
        if "FROM gpu_listings" in statement:
            scans.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        batch = discovery(engine).discover_listings(cursor=cursor, max_listings=3)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert [locator.listing_id for locator in batch.locators] == expected
    # One keyset segment, plus at most one wrap: the number of held Listings adds no statement and no row.
    assert 1 <= len(scans) <= 2 and all("LIMIT" in statement for statement in scans)
    assert engine.pool.checkedout() == 0
