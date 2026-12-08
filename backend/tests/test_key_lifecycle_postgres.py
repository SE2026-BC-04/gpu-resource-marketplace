"""Native PostgreSQL evidence for the TV3 Worker key lifecycle service.

The service writes as a temporary test role; the owner sets up and observes. It shows lock
behaviour and business rules, NOT the least privilege of the real role. Evidence under the real provisioning login is TV2's N-13 / N-14.
The GA-6 rejection write does not exist yet (durable rejection is on HOLD); its side of the
race is modelled with the accepted ``key_id`` try-shared lock.

Waits are observed in ``pg_locks``; nothing is ordered by sleeping.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from db_safety import TestDatabase
from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import material
from test_key_provisioning_role_postgres import LOGIN, provisioning_login
from test_phase2_role_grants_postgres import r1_database, r2_database  # noqa: F401
from test_schema_constraints import add_job, add_listing, add_user, add_worker

KEY_IDENTITY = "hashtext('gpm:worker-key-id'), hashtext(CAST(:key AS text))"
TRY_SHARED_KEY = text(f"SELECT pg_try_advisory_xact_lock_shared({KEY_IDENTITY})")
SHARED_WORKER = text(
    "SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:worker AS text), 0))"
)


_ROLE: list[str] = []


@pytest.fixture(autouse=True)
def writer_role(r2_database: Engine, alembic_config: Config, test_database: TestDatabase):
    """The service accepts only the reserved login (R186-01): head grants it, with a disposable password per test."""
    command.upgrade(alembic_config, "head")
    with provisioning_login(r2_database, test_database) as login:
        _ROLE.append(login)
        try:
            yield login
        finally:
            _ROLE.pop()


def service(owner: Engine, connect=None) -> WorkerKeyLifecycleV1:
    # Explicit test values, not production budgets.
    return WorkerKeyLifecycleV1(
        connect or _ROLE[-1].connect, expected_db_role=LOGIN,
        lock_timeout_ms=15_000, statement_timeout_ms=20_000,
    )


def new_worker(owner: Engine) -> UUID:
    with owner.begin() as connection:
        return UUID(add_worker(connection)[1])


def active_keys(owner: Engine, worker_id: UUID) -> set[UUID]:
    with owner.connect() as connection:
        return set(connection.execute(
            text("SELECT key_id FROM worker_public_keys WHERE worker_id = :w AND retired_at IS NULL"),
            {"w": worker_id},
        ).scalars())


def advisory_locks(owner: Engine, *, granted: bool) -> list[tuple[int, int]]:
    """(pid, objsubid) of advisory locks; objsubid 1 is the Worker space, 2 the key space."""
    with owner.connect() as connection:
        return [tuple(row) for row in connection.execute(text(
            "SELECT pid, objsubid FROM pg_locks WHERE locktype = 'advisory' AND granted = :granted "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        ), {"granted": granted})]


def wait_for_blocked(owner: Engine, call: Future) -> tuple[int, int]:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        waiting = advisory_locks(owner, granted=False)
        if waiting:
            return waiting[0]
        if call.done():
            pytest.fail(f"the call ended without waiting: {call.exception() or call.result()}")
    pytest.fail("no advisory lock wait was observed")


@contextmanager
def pool():
    with ThreadPoolExecutor(max_workers=2) as executor:
        yield executor


def test_register_rotate_and_retire_keep_every_row(r2_database: Engine) -> None:
    worker_id = new_worker(r2_database)
    k1, k2 = material(worker_id), material(worker_id)
    lifecycle = service(r2_database)
    assert lifecycle.register(k1).outcome == "REGISTERED"
    assert lifecycle.register(k1).outcome == "ALREADY_REGISTERED"
    assert lifecycle.rotate(k2, expected_active_key_id=k1.key_id).outcome == "REGISTERED"
    with pytest.raises(KeyLifecycleError) as third:
        lifecycle.register(material(worker_id))
    assert third.value.code == "TOO_MANY_ACTIVE_KEYS"
    done = lifecycle.complete_rotation(
        worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True
    )
    assert done.outcome == "RETIRED" and active_keys(r2_database, worker_id) == {k2.key_id}
    with r2_database.connect() as connection:
        rows = connection.execute(text(
            "SELECT public_key_raw, retired_at >= registered_at FROM worker_public_keys WHERE key_id = :k"
        ), {"k": k1.key_id}).one()
    assert (bytes(rows[0]), rows[1]) == (k1.public_key_raw, True)


def test_retire_is_refused_while_a_job_of_the_worker_is_running(r2_database: Engine) -> None:
    worker_id = new_worker(r2_database)
    item = material(worker_id)
    lifecycle = service(r2_database)
    lifecycle.register(item)
    with r2_database.begin() as connection:
        listing_id = add_listing(connection, str(worker_id))
        job_id = add_job(connection, add_user(connection, "CLIENT"), listing_id, str(worker_id))
        connection.execute(
            text("UPDATE jobs SET status = 'RUNNING', started_at = clock_timestamp() WHERE id = :j"), {"j": job_id}
        )
    with pytest.raises(KeyLifecycleError) as refused:
        lifecycle.retire(worker_id, item.key_id)
    assert refused.value.code == "JOB_RUNNING"
    assert active_keys(r2_database, worker_id) == {item.key_id}


def test_register_waits_while_a_ga6_rejection_holds_the_key_id(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    with pool() as executor, r2_database.connect() as rejection:
        transaction = rejection.begin()
        assert rejection.execute(TRY_SHARED_KEY, {"key": item.key_id}).scalar_one() is True
        writer = executor.submit(service(r2_database).register, item)
        try:
            pid, space = wait_for_blocked(r2_database, writer)
            assert space == 2  # it waits for the key-identity lock ...
            assert (pid, 1) in advisory_locks(r2_database, granted=True)  # ... holding the Worker lock
            assert active_keys(r2_database, item.worker_id) == set()
        finally:
            transaction.commit()
        assert writer.result(timeout=15).outcome == "REGISTERED"


def test_a_ga6_rejection_cannot_take_the_key_id_while_it_is_being_registered(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    inserted, release = Event(), Event()

    def hold_after_insert(_connection, _cursor, statement, *_args):
        if statement.lstrip().startswith("INSERT INTO public.worker_public_keys"):
            inserted.set()
            assert release.wait(15)

    event.listen(Engine, "after_cursor_execute", hold_after_insert)
    try:
        with pool() as executor:
            writer = executor.submit(service(r2_database).register, item)
            try:
                assert inserted.wait(15)
                with r2_database.begin() as rejection:
                    assert rejection.execute(TRY_SHARED_KEY, {"key": item.key_id}).scalar_one() is False
            finally:
                release.set()
            assert writer.result(timeout=15).outcome == "REGISTERED"
    finally:
        event.remove(Engine, "after_cursor_execute", hold_after_insert)
    with r2_database.begin() as rejection:
        assert rejection.execute(TRY_SHARED_KEY, {"key": item.key_id}).scalar_one() is True


def test_a_writer_queued_behind_allocation_holds_no_key_lock_so_no_cycle_forms(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    with r2_database.begin() as connection:
        listing_id = add_listing(connection, str(item.worker_id))
    with pool() as executor, r2_database.connect() as allocation:
        transaction = allocation.begin()
        allocation.execute(SHARED_WORKER, {"worker": item.worker_id})
        writer = executor.submit(service(r2_database).register, item)
        try:
            pid, space = wait_for_blocked(r2_database, writer)
            assert space == 1
            assert not [lock for lock in advisory_locks(r2_database, granted=True) if lock[0] == pid]
            # The Listing row is still free for the allocation, and so is the key for a rejection.
            allocation.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE NOWAIT"), {"l": listing_id})
            assert allocation.execute(TRY_SHARED_KEY, {"key": item.key_id}).scalar_one() is True
        finally:
            transaction.commit()
        assert writer.result(timeout=15).outcome == "REGISTERED"


def test_two_concurrent_registrations_cannot_both_become_the_third_key(r2_database: Engine) -> None:
    worker_id = new_worker(r2_database)
    lifecycle = service(r2_database)
    k1 = material(worker_id)
    lifecycle.register(k1)
    with pool() as executor, r2_database.connect() as gate:
        transaction = gate.begin()
        gate.execute(SHARED_WORKER, {"worker": worker_id})
        calls = [
            executor.submit(lifecycle.rotate, material(worker_id), expected_active_key_id=k1.key_id)
            for _ in range(2)
        ]
        try:
            deadline = monotonic() + 10
            while len(advisory_locks(r2_database, granted=False)) < 2:
                assert monotonic() < deadline, "both writers did not queue on the Worker lock"
        finally:
            transaction.commit()
        outcomes = []
        for call in calls:
            error = call.exception(timeout=15)
            outcomes.append(call.result().outcome if error is None else error.code)
    assert sorted(outcomes) == ["REGISTERED", "TOO_MANY_ACTIVE_KEYS"]
    assert len(active_keys(r2_database, worker_id)) == 2


def test_the_primary_key_is_reported_by_the_name_the_service_maps(r2_database: Engine) -> None:
    worker_id = new_worker(r2_database)
    key_id, raw = uuid4(), bytes([1]) * 32
    insert = text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :w, :r)")
    with r2_database.begin() as connection:
        connection.execute(insert, {"k": key_id, "w": worker_id, "r": raw})
    with pytest.raises(Exception) as duplicate:
        with r2_database.begin() as connection:
            connection.execute(insert, {"k": key_id, "w": worker_id, "r": raw})
    assert duplicate.value.orig.diag.constraint_name == "pk_worker_public_keys"
