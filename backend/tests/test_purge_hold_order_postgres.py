"""Purge versus Worker hold: the commit orders of ``TV2_PURGE_HOLD_PLAN.md`` section 3, on real PostgreSQL.

``DEC-P2B-REMAINING-BLOCKERS-14`` item 3. There is no cleanup provider in ``backend/src`` yet, so these tests prove the
**protocol** the provider must follow, with a reference purge transaction that lives only in this file: Worker advisory
lock (shared) first, an authoritative fence read after the lock, Listing then Job locks, the locator and retention
rechecks, then the delete. They prove the setter side (exclusive lock, set-only statement) and the database guard
compose with that protocol. They are not evidence that a provider exists, and no login or grant is decided here: the
delete runs as the cluster owner, exactly as ``test_worker_security_hold_postgres.py`` does.

Each wait is observed in ``pg_stat_activity`` (no sleeps), and every transaction is closed in a ``finally``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from test_jobs_guard_delete import add_reference, exists, make_job
from test_schema_constraints import add_job, add_listing, add_user
from test_worker_key_unique_postgres import blocked, started
from test_worker_security_hold_postgres import (
    OLD_AGE,
    SET_HOLD,
    WORKER_LOCK,
    WORKER_SHARED,
    fence,
    job_exists,
    seeded_worker,
)

DELETED, HELD, GONE = "deleted", "held", "gone"
LOCATOR = "SELECT listing_id::text AS listing_id, worker_id::text AS worker_id FROM jobs WHERE id = :j"
RETENTION = (
    "SELECT count(*) FROM jobs WHERE id = :j AND listing_id = :l AND worker_id = :w "
    "AND status IN ('COMPLETED', 'FAILED', 'CANCELLED') AND terminal_at < clock_timestamp() - interval '23 days'"
)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@dataclass
class Located:
    job_id: str
    listing_id: str
    worker_id: str


def old_job_of(connection: Connection, worker_id: str | None = None) -> Located:
    """An old terminal Job; with ``worker_id`` it is one more Job of that Worker."""
    if worker_id is None:
        job_id = make_job(connection, "COMPLETED", OLD_AGE)
    else:
        listing = add_listing(connection, worker_id)
        job_id = add_job(
            connection,
            add_user(connection, "CLIENT"),
            listing,
            worker_id,
            {"status": "COMPLETED", "terminal_at": connection.execute(text("SELECT clock_timestamp()")).scalar_one() - OLD_AGE},
        )
    row = connection.execute(text(LOCATOR), {"j": job_id}).one()
    return Located(job_id, row.listing_id, row.worker_id)


def located(engine: Engine, worker_id: str | None = None) -> Located:
    with engine.begin() as c:
        return old_job_of(c, worker_id)


def set_hold(connection: Connection, worker_id: str, expected: int = 0) -> Any:
    """The setter: exclusive Worker lock, then the one set-only statement (the 0013 contract)."""
    connection.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
    return connection.execute(text(SET_HOLD), {"w": worker_id, "expected": expected}).one_or_none()


def acquire(connection: Connection, target: Located) -> str | None:
    """Plan section 2, steps 1 to 5. ``None`` means every lock is held and every recheck passed."""
    connection.execute(text(f"SELECT {WORKER_SHARED}"), {"w": target.worker_id})  # step 2
    held = connection.execute(  # step 3: authoritative, after the lock, same transaction
        text("SELECT security_hold FROM workers WHERE id = :w"), {"w": target.worker_id}
    ).scalar_one_or_none()
    if held is None or held:
        return HELD
    connection.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": target.listing_id})  # step 4
    connection.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": target.job_id})
    again = {"j": target.job_id, "l": target.listing_id, "w": target.worker_id}
    return None if connection.execute(text(RETENTION), again).scalar_one() == 1 else GONE  # step 5


def reference_purge(engine: Engine, target: Located) -> str:
    with engine.connect() as c, c.begin():
        refusal = acquire(c, target)
        if refusal is not None:
            return refusal
        c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": target.job_id})  # step 6: the guard is the last refusal
        return DELETED


@pytest.fixture
def pool() -> Iterator[list[threading.Thread]]:
    threads: list[threading.Thread] = []
    yield threads
    for thread in threads:
        thread.join(15)


def test_order_a_a_hold_committed_first_is_read_after_the_lock_and_nothing_is_deleted(owner: Engine) -> None:
    target = located(owner)
    with owner.begin() as c:
        add_reference(c, target.job_id)
        assert set_hold(c, target.worker_id)

    assert reference_purge(owner, target) == HELD  # the reference read stopped it, not the database guard
    assert job_exists(owner, target.job_id)
    with owner.connect() as c:
        assert exists(c, "simulation_references", "job_id", target.job_id)


def test_order_a_a_purge_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner: Engine, pool: list[threading.Thread]
) -> None:
    target = located(owner)
    with owner.begin() as c:
        add_reference(c, target.job_id)
    setter = owner.connect()
    setting = setter.begin()
    try:
        assert set_hold(setter, target.worker_id)
        thread, out = started(lambda: reference_purge(owner, target))
        pool.append(thread)
        blocked(owner)  # the purge waits on the shared lock; its snapshot is still the pre-hold one
        setting.commit()
        thread.join(15)
    finally:
        if setting.is_active:
            setting.rollback()
        setter.close()

    assert out == [HELD]  # READ COMMITTED: the read after the wait sees the committed hold
    assert job_exists(owner, target.job_id)
    with owner.connect() as c:
        assert exists(c, "simulation_references", "job_id", target.job_id)


def test_order_b_a_purge_holding_the_shared_lock_finishes_before_the_setter_and_the_hold_applies_to_the_rest(
    owner: Engine, pool: list[threading.Thread]
) -> None:
    first = located(owner)
    second = located(owner, first.worker_id)
    purge = owner.connect()
    purging = purge.begin()
    try:
        assert acquire(purge, first) is None  # clear at its read, locks held
        thread, out = started(lambda: _set_and_commit(owner, first.worker_id))
        pool.append(thread)
        blocked(owner)  # the setter queues on the exclusive lock behind the shared one
        assert fence(owner, first.worker_id)[::2] == (False, 0)  # nothing set while the purge holds the lock
        purge.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": first.job_id})
        purging.commit()
        thread.join(15)
    finally:
        if purging.is_active:
            purging.rollback()
        purge.close()

    assert out == [(1,)]  # the setter then commits the hold, version plus one
    assert not job_exists(owner, first.job_id)  # the purge deleted what was clear at its read
    assert job_exists(owner, second.job_id)  # the hold applies to what remains
    assert reference_purge(owner, second) == HELD
    assert job_exists(owner, second.job_id)


def _set_and_commit(engine: Engine, worker_id: str) -> tuple[int]:
    with engine.begin() as c:
        row = set_hold(c, worker_id)
        assert row is not None
        return (row.security_hold_version,)


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
def test_order_c_a_snapshot_taken_before_the_hold_cannot_delete(owner: Engine, isolation: str) -> None:
    target = located(owner)
    stale = owner.connect()
    stale_tx = stale.begin()
    try:
        stale.exec_driver_sql(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        assert stale.execute(text("SELECT security_hold FROM workers WHERE id = :w"), {"w": target.worker_id}).scalar_one() is False
        with owner.begin() as c:
            assert set_hold(c, target.worker_id)
        with pytest.raises(Exception, match="job_delete_needs_read_committed"):
            stale.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": target.job_id})
    finally:
        stale_tx.rollback()
        stale.close()

    assert job_exists(owner, target.job_id)


def test_order_d_a_hold_on_one_worker_does_not_block_the_purge_of_another(owner: Engine) -> None:
    held_worker = seeded_worker(owner)
    other = located(owner)
    setter = owner.connect()
    setting = setter.begin()
    try:
        assert set_hold(setter, held_worker)  # uncommitted: the exclusive lock of W1 is held
        with owner.connect() as c, c.begin():
            c.exec_driver_sql("SET LOCAL lock_timeout = '2s'")  # a wait would fail the test instead of hanging it
            refusal = acquire(c, other)
            assert refusal is None
            c.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": other.job_id})
    finally:
        setting.rollback()
        setter.close()

    assert not job_exists(owner, other.job_id)
    assert fence(owner, held_worker)[::2] == (False, 0)
