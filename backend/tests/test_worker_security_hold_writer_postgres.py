"""Native evidence for the TV3 set-hold writer under the reserved provisioning login.

``TV3_INCIDENT_FENCE_DELTA.md`` sections 1.2, 2 and 3 and ``DEC-P2C-FENCE-FINAL-04``. The columns, the guard and the
grants are migration ``0013`` (TV2); this file runs the real ``WorkerSecurityHoldV1`` and ``WorkerKeyLifecycleV1``
through the reserved login ``gpm_provision_app`` created for one test and dropped again (roles are cluster-wide).
It is writer-level evidence relevant to FEN-DB-19 and FEN-DB-20, and covers the identity refusals of KL-35. It does not
accept either of them: that needs the fenced domain paths.

What this is not: no domain path reads the fence, so nothing here shows that a hold blocks any effect. It is not
N-13 or N-14 (see the module docstring of ``test_key_provisioning_role_postgres``). Waits are observed in
``pg_locks``; nothing is ordered by sleeping. Only the disposable cluster that passes ``db_safety.py`` is used;
otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

import pytest
from db_safety import TestDatabase
from gpu_marketplace.key_provisioning import __main__ as cli
from gpu_marketplace.key_provisioning.security_hold import WorkerSecurityHoldV1
from gpu_marketplace.key_provisioning.service import (
    KeyLifecycleError,
    WorkerKeyLifecycleV1,
)
from key_lifecycle_fakes import connection_lost, material
from key_lifecycle_roles import temporary_role, writer_connect
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool
from test_key_provisioning_role_postgres import GROUP, LOGIN, provisioning_login, run
from test_schema_constraints import add_job, add_listing, add_user, add_worker

# Explicit test values, not production budgets.
BUDGETS = {"lock_timeout_ms": 15_000, "statement_timeout_ms": 20_000}
CLEAR = (False, None, 0)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def new_worker(owner: Engine) -> UUID:
    with owner.begin() as connection:
        return UUID(add_worker(connection)[1])


def fence(owner: Engine, worker_id: UUID) -> tuple:
    with owner.connect() as connection:
        return tuple(connection.execute(
            text("SELECT security_hold, security_hold_at, security_hold_version FROM workers WHERE id = :w"),
            {"w": worker_id},
        ).one())


def active_keys(owner: Engine, worker_id: UUID) -> set[UUID]:
    with owner.connect() as connection:
        return set(connection.execute(
            text("SELECT key_id FROM worker_public_keys WHERE worker_id = :w AND retired_at IS NULL"),
            {"w": worker_id},
        ).scalars())


def setter(connect: Callable, role: str = LOGIN) -> WorkerSecurityHoldV1:
    return WorkerSecurityHoldV1(connect, expected_db_role=role, **BUDGETS)


def lifecycle(connect: Callable, role: str = LOGIN) -> WorkerKeyLifecycleV1:
    return WorkerKeyLifecycleV1(connect, expected_db_role=role, **BUDGETS)


def running_job(owner: Engine, worker_id: UUID) -> None:
    with owner.begin() as connection:
        listing_id = add_listing(connection, str(worker_id))
        job_id = add_job(connection, add_user(connection, "CLIENT"), listing_id, str(worker_id))
        connection.execute(
            text("UPDATE jobs SET status = 'RUNNING', started_at = clock_timestamp() WHERE id = :j"), {"j": job_id}
        )


def worker_lock_waiters(owner: Engine) -> int:
    """Ungranted advisory requests in the one-bigint space (objsubid 1) of the D-18 Worker lock."""
    with owner.connect() as connection:
        return connection.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objsubid = 1 "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        )).scalar_one()


def advisory_held(owner: Engine, pid: int) -> list[tuple[int, str]]:
    with owner.connect() as connection:
        return [tuple(row) for row in connection.execute(text(
            "SELECT objsubid, mode FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = :pid "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) ORDER BY 1, 2"
        ), {"pid": pid})]


def wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = monotonic() + 20
    while not condition():
        assert monotonic() < deadline, f"timed out waiting for {what}"
        sleep(0.02)


class PausedCommit:
    """A connection source whose transaction stops just before COMMIT, so the test can look at the open writer."""

    def __init__(self, connect: Callable) -> None:
        self._connect = connect
        self.at_commit = Event()
        self.release = Event()
        self.pid: int | None = None

    def __call__(self):
        connection = self._connect()
        self.pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        connection.rollback()  # the probe is not part of the writer's transaction
        pause = self

        class Transaction:
            def __init__(self, inner) -> None:
                self._inner = inner

            def commit(self) -> None:
                pause.at_commit.set()
                assert pause.release.wait(30), "the test never released the COMMIT"
                self._inner.commit()

            def rollback(self) -> None:
                self._inner.rollback()

        class Wrapped:
            def begin(self) -> Transaction:
                return Transaction(connection.begin())

            def __getattr__(self, name: str):
                return getattr(connection, name)

        return Wrapped()


# --- (a) the identity that may set: false -> true, version + 1, database time ---------------


def test_the_reserved_login_sets_the_hold_with_the_next_version_and_database_time(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with owner.connect() as connection:
        before = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    with provisioning_login(owner, test_database) as login:
        result = setter(login.connect).set_hold(worker_id, expected_version=0)
    with owner.connect() as connection:
        after = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    held, held_at, version = fence(owner, worker_id)
    assert (result.outcome, result.version, result.reconciled) == ("HELD", 1, False)
    assert (held, version) == (True, 1)
    assert before <= held_at <= after and result.held_at == held_at


def test_a_second_call_reports_the_hold_and_changes_nothing(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        first = setter(login.connect).set_hold(worker_id, expected_version=0)
        state = fence(owner, worker_id)
        for expected in (0, 1):
            again = setter(login.connect).set_hold(worker_id, expected_version=expected)
            assert (again.outcome, again.version, again.held_at) == ("ALREADY_HELD", 1, first.held_at)
            assert fence(owner, worker_id) == state


def test_a_stale_version_and_an_unknown_worker_write_nothing(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        with pytest.raises(KeyLifecycleError) as stale:
            setter(login.connect).set_hold(worker_id, expected_version=5)
        assert stale.value.code == "STALE_VERSION" and fence(owner, worker_id) == CLEAR
        with pytest.raises(KeyLifecycleError) as unknown:
            setter(login.connect).set_hold(uuid4(), expected_version=0)
        assert unknown.value.code == "WORKER_NOT_FOUND"


# --- (b) the guard refuses every other edge, for the login and for the owner ----------------

EDGES = {
    "clear": "UPDATE workers SET security_hold = false WHERE id = :w",
    "clear with the version back": (
        "UPDATE workers SET security_hold = false, security_hold_at = NULL, security_hold_version = 0 WHERE id = :w"
    ),
    "version skip": "UPDATE workers SET security_hold_version = security_hold_version + 2 WHERE id = :w",
    "re-stamp": "UPDATE workers SET security_hold_at = clock_timestamp() WHERE id = :w",
}


@pytest.mark.parametrize("who", ["login", "owner"])
@pytest.mark.parametrize("edge", EDGES)
def test_every_edge_other_than_the_set_is_refused_once_held(
    owner: Engine, test_database: TestDatabase, who: str, edge: str
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        setter(login.connect).set_hold(worker_id, expected_version=0)
        state = fence(owner, worker_id)
        engine = login if who == "login" else owner
        with engine.connect() as connection, pytest.raises(DBAPIError) as refused:
            connection.execute(text(EDGES[edge]), {"w": worker_id})
        assert refused.value.orig.sqlstate == "23000"  # type: ignore[union-attr]
        assert fence(owner, worker_id) == state


@pytest.mark.parametrize("who", ["login", "owner"])
def test_a_version_skip_on_a_clear_worker_and_a_new_row_with_a_fence_value_are_refused(
    owner: Engine, test_database: TestDatabase, who: str
) -> None:
    worker_id = new_worker(owner)
    skip = (
        "UPDATE workers SET security_hold = true, security_hold_version = security_hold_version + 2 "
        "WHERE id = :w AND NOT security_hold"
    )
    with provisioning_login(owner, test_database) as login:
        engine = login if who == "login" else owner
        with engine.connect() as connection, pytest.raises(DBAPIError) as refused:
            connection.execute(text(skip), {"w": worker_id})
        assert refused.value.orig.sqlstate == "23000"  # type: ignore[union-attr]
        assert fence(owner, worker_id) == CLEAR
        # The login has no INSERT privilege on workers at all (42501); the owner reaches the guard (23000).
        with owner.connect() as connection:
            user_id = connection.execute(
                text("SELECT user_id FROM workers WHERE id = :w"), {"w": worker_id}
            ).scalar_one()
        insert = (
            "INSERT INTO workers (id, user_id, display_name, security_hold, security_hold_at, security_hold_version) "
            "VALUES (gen_random_uuid(), :u, 'Worker', true, clock_timestamp(), 1)"
        )
        with engine.connect() as connection, pytest.raises(DBAPIError) as inserted:
            connection.execute(text(insert), {"u": user_id})
        assert inserted.value.orig.sqlstate == ("42501" if who == "login" else "23000")  # type: ignore[union-attr]


# --- (c) FEN-DB-19: the key writer on a held Worker, both orders --------------------------


def test_a_held_worker_still_registers_rotates_and_completes_but_not_a_third_key(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    k1, k2 = material(worker_id), material(worker_id)
    with provisioning_login(owner, test_database) as login:
        setter(login.connect).set_hold(worker_id, expected_version=0)
        held = fence(owner, worker_id)
        keys = lifecycle(login.connect)
        assert keys.register(k1).outcome == "REGISTERED"
        assert keys.rotate(k2, expected_active_key_id=k1.key_id).outcome == "REGISTERED"
        with pytest.raises(KeyLifecycleError) as third:
            keys.register(material(worker_id))
        assert third.value.code == "TOO_MANY_ACTIVE_KEYS"
        done = keys.complete_rotation(worker_id, k1.key_id, keep_key_id=k2.key_id, signer_self_check_passed=True)
        assert done.outcome == "RETIRED" and active_keys(owner, worker_id) == {k2.key_id}
        assert fence(owner, worker_id) == held  # no key operation touches the fence


def test_a_held_worker_refuses_to_retire_its_key_under_a_running_job_and_retires_it_otherwise(
    owner: Engine, test_database: TestDatabase
) -> None:
    busy, idle = new_worker(owner), new_worker(owner)
    first, second = material(busy), material(idle)
    with provisioning_login(owner, test_database) as login:
        keys = lifecycle(login.connect)
        for worker_id, item in ((busy, first), (idle, second)):
            keys.register(item)
            setter(login.connect).set_hold(worker_id, expected_version=0)
        running_job(owner, busy)
        with pytest.raises(KeyLifecycleError) as refused:
            keys.retire(busy, first.key_id)
        assert refused.value.code == "JOB_RUNNING" and active_keys(owner, busy) == {first.key_id}
        assert keys.retire(idle, second.key_id).outcome == "RETIRED"
        assert active_keys(owner, idle) == set()


def test_keys_written_before_the_hold_are_unchanged_by_it(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    k1, k2 = material(worker_id), material(worker_id)
    with provisioning_login(owner, test_database) as login:
        keys = lifecycle(login.connect)
        keys.register(k1)
        keys.rotate(k2, expected_active_key_id=k1.key_id)
        before = active_keys(owner, worker_id)
        setter(login.connect).set_hold(worker_id, expected_version=0)
        assert active_keys(owner, worker_id) == before == {k1.key_id, k2.key_id}


# Both commit orders against the ACTUAL key writer, under the reserved login, with the writer stopped just before
# COMMIT by a barrier (``PausedCommit``). Every wait is observed in ``pg_locks``. This is writer-level evidence: the
# actual ``WorkerSecurityHoldV1`` against the actual ``WorkerKeyLifecycleV1``. It is not FEN-DB-19 acceptance.


def key_operation(login: Engine, owner: Engine, worker_id: UUID, kind: str) -> tuple[Callable, Callable[[], set]]:
    """The key writer step to run, and what the active keys must be once it has committed."""
    if kind == "register":
        item = material(worker_id)
        return (lambda connect: lifecycle(connect).register(item)), (lambda: {item.key_id})
    item = material(worker_id)  # "retire": a key that is already active, retired by the step
    lifecycle(login.connect).register(item)
    return (lambda connect: lifecycle(connect).retire(worker_id, item.key_id)), (lambda: set())


@pytest.mark.parametrize("kind", ["register", "retire"])
def test_a_set_waits_for_an_actual_key_writer_that_is_about_to_commit_and_then_holds(
    owner: Engine, test_database: TestDatabase, kind: str
) -> None:
    """Order 1: the key writer commits first, the set queues behind it and commits second."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login, ThreadPoolExecutor(2) as pool:
        step, keys_after = key_operation(login, owner, worker_id, kind)
        before = active_keys(owner, worker_id)
        paused = PausedCommit(login.connect)
        key_writer: Future = pool.submit(step, paused)
        assert paused.at_commit.wait(20)
        hold: Future = pool.submit(setter(login.connect).set_hold, worker_id, expected_version=0)
        wait_until(lambda: worker_lock_waiters(owner) == 1, "the setter to queue behind the key writer")
        assert fence(owner, worker_id) == CLEAR and not hold.done()
        assert active_keys(owner, worker_id) == before  # the key step is not committed yet either
        paused.release.set()
        assert key_writer.result(timeout=20).outcome in ("REGISTERED", "RETIRED")
        assert hold.result(timeout=20).outcome == "HELD"
    assert fence(owner, worker_id)[2] == 1 and active_keys(owner, worker_id) == keys_after()


@pytest.mark.parametrize("kind", ["register", "retire"])
def test_an_actual_key_writer_waits_for_a_set_that_has_not_committed_and_then_runs_under_the_hold(
    owner: Engine, test_database: TestDatabase, kind: str
) -> None:
    """Order 2: the set commits first, the key writer queues behind it and still succeeds under the hold."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login, ThreadPoolExecutor(2) as pool:
        step, keys_after = key_operation(login, owner, worker_id, kind)
        before = active_keys(owner, worker_id)
        paused = PausedCommit(login.connect)
        hold: Future = pool.submit(setter(paused).set_hold, worker_id, expected_version=0)
        assert paused.at_commit.wait(20)
        key_writer: Future = pool.submit(step, login.connect)
        wait_until(lambda: worker_lock_waiters(owner) == 1, "the key writer to queue behind the set")
        assert fence(owner, worker_id) == CLEAR and active_keys(owner, worker_id) == before and not key_writer.done()
        paused.release.set()
        assert hold.result(timeout=20).outcome == "HELD"
        assert key_writer.result(timeout=20).outcome in ("REGISTERED", "RETIRED")
    assert fence(owner, worker_id)[2] == 1 and active_keys(owner, worker_id) == keys_after()


def test_premise_a_set_queues_behind_any_holder_of_the_exclusive_worker_lock(
    owner: Engine, test_database: TestDatabase
) -> None:
    """A protocol premise only: the holder is a plain transaction, not an actual writer, so this is not writer
    evidence. The tests above are."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login, owner.connect() as holder, ThreadPoolExecutor(1) as pool:
        transaction = holder.begin()
        holder.execute(text(
            "SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
        ), {"w": worker_id})
        future: Future = pool.submit(setter(login.connect).set_hold, worker_id, expected_version=0)
        wait_until(lambda: worker_lock_waiters(owner) == 1, "the setter to queue on the Worker lock")
        assert fence(owner, worker_id) == CLEAR and not future.done()
        transaction.commit()
        assert future.result(timeout=20).outcome == "HELD"
    assert fence(owner, worker_id)[2] == 1


# --- (d) FEN-DB-20 at the level of the writer: Worker lock exclusive, no row lock, no key lock ----


def test_the_open_writer_holds_only_the_exclusive_worker_lock_and_blocks_no_referencing_row(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login, ThreadPoolExecutor(1) as pool:
        paused = PausedCommit(login.connect)
        hold: Future = pool.submit(setter(paused).set_hold, worker_id, expected_version=0)
        assert paused.at_commit.wait(20)
        try:
            # Exactly one advisory lock, in the Worker space, exclusive: no key-identity lock (objsubid 2).
            assert advisory_held(owner, paused.pid) == [(1, "ExclusiveLock")]
            with owner.connect() as other:
                other.exec_driver_sql("SET lock_timeout = '1s'")
                with pytest.raises(DBAPIError) as shared:  # a TX-ALLOCATE style shared request has to wait
                    other.execute(text(
                        "SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
                    ), {"w": worker_id})
                assert shared.value.orig.sqlstate == "55P03"  # type: ignore[union-attr]
            with owner.connect() as other:
                other.exec_driver_sql("SET lock_timeout = '0'")
                # The uncommitted UPDATE is a NO KEY UPDATE: it is compatible with the KEY SHARE of foreign keys ...
                other.execute(text("SELECT id FROM workers WHERE id = :w FOR KEY SHARE NOWAIT"), {"w": worker_id}).one()
                other.rollback()
                # ... and the positive control: a FOR UPDATE row lock would not be.
                with pytest.raises(DBAPIError) as control:
                    other.execute(text("SELECT id FROM workers WHERE id = :w FOR UPDATE NOWAIT"), {"w": worker_id})
                assert control.value.orig.sqlstate == "55P03"  # type: ignore[union-attr]
            with owner.begin() as other:  # rows that reference the Worker go in while the set is open
                other.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
                add_listing(other, str(worker_id))
                other.execute(text(
                    "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) "
                    "VALUES (gen_random_uuid(), :w, uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid()))"
                ), {"w": worker_id})
            assert fence(owner, worker_id) == CLEAR
        finally:
            paused.release.set()
        assert hold.result(timeout=20).outcome == "HELD"
    assert fence(owner, worker_id)[:1] == (True,)


# --- (e) the identity: current_user and session_user, the group, the runtime roles ------------


def _refused(connect: Callable, expected: str, owner: Engine, worker_id: UUID) -> None:
    with pytest.raises(KeyLifecycleError) as refused:
        setter(connect, expected).set_hold(worker_id, expected_version=0)
    assert refused.value.code == "IDENTITY_NOT_ALLOWED"
    assert fence(owner, worker_id) == CLEAR


def test_another_role_with_the_name_of_the_login_expected_is_refused(owner: Engine) -> None:
    worker_id = new_worker(owner)
    with temporary_role(owner) as other:
        _refused(writer_connect(owner, other), LOGIN, owner, worker_id)


def test_the_group_entered_directly_is_refused_for_the_expected_login(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database):
        _refused(writer_connect(owner, GROUP), LOGIN, owner, worker_id)


def test_the_login_with_set_role_to_its_group_is_refused_because_current_user_differs(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        def connect() -> Connection:
            connection = login.connect()
            connection.exec_driver_sql(f"SET ROLE {GROUP}")
            connection.commit()
            return connection

        _refused(connect, LOGIN, owner, worker_id)
        _refused(connect, GROUP, owner, worker_id)  # session_user is still the login


@pytest.mark.parametrize("runtime", ["gpm_manager_rw", "gpm_api_rw"])
def test_a_runtime_group_is_refused_even_when_named_as_the_expected_role(owner: Engine, runtime: str) -> None:
    worker_id = new_worker(owner)
    _refused(writer_connect(owner, runtime), runtime, owner, worker_id)


@pytest.mark.parametrize("runtime", ["gpm_manager_rw", "gpm_api_rw"])
def test_the_login_that_is_also_a_member_of_a_runtime_group_is_refused(
    owner: Engine, test_database: TestDatabase, runtime: str
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        run(owner, f"GRANT {runtime} TO {LOGIN}")
        _refused(login.connect, LOGIN, owner, worker_id)


def test_the_cluster_owner_is_refused_even_when_named_as_the_expected_role(owner: Engine) -> None:
    worker_id = new_worker(owner)
    with owner.connect() as connection:
        name = str(connection.execute(text("SELECT current_user")).scalar_one())
    _refused(owner.connect, name, owner, worker_id)


# --- R180-06: the approved memberships exactly, not a list of forbidden roles ----------------
# The login holds gpm_provision_rw and nothing else, directly or through a chain, with the options the role bootstrap
# grants (ADMIN FALSE, INHERIT TRUE, SET TRUE). Roles are cluster-wide: whatever a case grants is taken back.

UNRELATED = "gpm_t_unrelated"

# (statements that drift the memberships, statements that take back what dropping the login would not)
DRIFTS = {
    "pg_write_all_data": ([f"GRANT pg_write_all_data TO {LOGIN}"], []),
    "recovery_executor": ([f"GRANT gpm_recovery_executor TO {LOGIN}"], []),
    "recovery_owner": ([f"GRANT gpm_recovery_owner TO {LOGIN}"], []),
    "unrelated_role": ([f"GRANT {UNRELATED} TO {LOGIN}"], []),
    "unrelated_role_without_inherit_or_set": ([f"GRANT {UNRELATED} TO {LOGIN} WITH INHERIT FALSE, SET FALSE"], []),
    "role_inherited_through_the_group": ([f"GRANT {UNRELATED} TO {GROUP}"], [f"REVOKE {UNRELATED} FROM {GROUP}"]),
    "pg_role_inherited_through_the_group": (
        [f"GRANT pg_read_all_data TO {GROUP}"], [f"REVOKE pg_read_all_data FROM {GROUP}"],
    ),
    "intermediate_role_beside_the_group": ([f"GRANT {GROUP} TO {UNRELATED}", f"GRANT {UNRELATED} TO {LOGIN}"], []),
    "group_only_through_an_intermediate_role": (
        [f"REVOKE {GROUP} FROM {LOGIN}", f"GRANT {GROUP} TO {UNRELATED}", f"GRANT {UNRELATED} TO {LOGIN}"], [],
    ),
    "admin_option_on_the_group": ([f"GRANT {GROUP} TO {LOGIN} WITH ADMIN OPTION"], []),
    "set_false_on_the_group": ([f"GRANT {GROUP} TO {LOGIN} WITH SET FALSE"], []),
    # Without INHERIT the login loses what the group gave it, so it is given enough to reach the check.
    "inherit_false_on_the_group": (
        [
            f"GRANT {GROUP} TO {LOGIN} WITH INHERIT FALSE",
            f"GRANT CONNECT ON DATABASE {{database}} TO {LOGIN}",
            f"GRANT USAGE ON SCHEMA public TO {LOGIN}",
        ],
        [f"REVOKE CONNECT ON DATABASE {{database}} FROM {LOGIN}", f"REVOKE USAGE ON SCHEMA public FROM {LOGIN}"],
    ),
}


@pytest.mark.parametrize("drift", list(DRIFTS))
def test_any_membership_beyond_the_approved_one_is_refused_with_nothing_written(
    owner: Engine, test_database: TestDatabase, drift: str
) -> None:
    grants, revokes = (
        [statement.format(database=f'"{test_database.database}"') for statement in part] for part in DRIFTS[drift]
    )
    worker_id = new_worker(owner)
    run(owner, f"CREATE ROLE {UNRELATED} NOLOGIN")
    try:
        with provisioning_login(owner, test_database) as login:
            try:
                run(owner, *grants)
                with pytest.raises(KeyLifecycleError) as refused:
                    setter(login.connect).set_hold(worker_id, expected_version=0)
            finally:
                if revokes:
                    run(owner, *revokes)
        # A fixed code only: no role, membership, statement or credential is carried out.
        assert refused.value.code == "IDENTITY_NOT_ALLOWED"
        assert str(refused.value) == str(KeyLifecycleError("IDENTITY_NOT_ALLOWED"))
        assert refused.value.__cause__ is None and refused.value.__context__ is None
        assert fence(owner, worker_id) == CLEAR
    finally:
        run(owner, f"DROP ROLE {UNRELATED}")


def test_the_login_as_the_bootstrap_defines_it_still_sets_the_hold(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        assert setter(login.connect).set_hold(worker_id, expected_version=0).outcome == "HELD"


# --- R180-01: the exact approved login, not whatever the operator names ----------------------


@contextmanager
def real_login(owner: Engine, test_database: TestDatabase, name: str, *groups: str) -> Iterator[Engine]:
    """A login with a random password that connects by itself, so nothing is faked by SET SESSION AUTHORIZATION."""
    password = secrets.token_hex(16)
    run(
        owner,
        f"CREATE ROLE {name} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{password}'",
        *(f"GRANT {group} TO {name}" for group in groups),
    )
    engine = create_engine(
        make_url(test_database.url).set(username=name, password=password).render_as_string(hide_password=False),
        poolclass=NullPool,
    )
    try:
        yield engine
    finally:
        engine.dispose()
        run(
            owner,
            f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{name}'",
            f"DROP OWNED BY {name}",
            f"DROP ROLE {name}",
        )


def test_a_second_member_of_the_provisioning_group_is_refused_under_its_own_name(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with real_login(owner, test_database, "gpm_second_member", GROUP) as second:
        _refused(second.connect, "gpm_second_member", owner, worker_id)


def test_a_superuser_session_authorized_as_the_login_is_refused(owner: Engine, test_database: TestDatabase) -> None:
    """``SET SESSION AUTHORIZATION`` makes session_user and current_user the login; the authenticated user stays."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database):
        _refused(writer_connect(owner, LOGIN), LOGIN, owner, worker_id)


@pytest.mark.parametrize("expected", [GROUP, "someone_else", "gpm_manager_app", "gpm_provision_app "])
def test_only_the_approved_login_name_is_accepted_and_nothing_is_opened_otherwise(expected: str) -> None:
    opened: list[int] = []

    def connect() -> Connection:
        opened.append(1)
        raise AssertionError("no connection may be opened for a role other than the approved login")

    with pytest.raises(KeyLifecycleError) as refused:
        setter(connect, expected).set_hold(uuid4(), expected_version=0)
    assert refused.value.code == "IDENTITY_NOT_ALLOWED" and opened == []


# --- R180-02: the SQL namespace. Every name is bound to public.workers and to pg_catalog ------

SHADOW_WORKERS = (
    "CREATE TABLE shadow_ns.workers (id uuid PRIMARY KEY, security_hold boolean NOT NULL DEFAULT false, "
    "security_hold_at timestamptz, security_hold_version bigint NOT NULL DEFAULT 0)"
)


def shadow_fence(owner: Engine, worker_id: UUID) -> tuple:
    with owner.connect() as connection:
        return tuple(connection.execute(
            text("SELECT security_hold, security_hold_at, security_hold_version FROM shadow_ns.workers WHERE id = :w"),
            {"w": worker_id},
        ).one())


def test_a_table_named_workers_first_in_the_search_path_is_never_the_relation_that_is_set(
    owner: Engine, test_database: TestDatabase
) -> None:
    """A hold reported from another relation would be a false claim: the real Worker stays unheld."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        run(
            owner,
            "CREATE SCHEMA shadow_ns", SHADOW_WORKERS,
            f"INSERT INTO shadow_ns.workers (id) VALUES ('{worker_id}')",
            f"GRANT USAGE ON SCHEMA shadow_ns TO {LOGIN}",
            f"GRANT SELECT, UPDATE ON shadow_ns.workers TO {LOGIN}",
            f"ALTER ROLE {LOGIN} SET search_path = shadow_ns, public",
        )
        try:
            result = setter(login.connect).set_hold(worker_id, expected_version=0)
            held, held_at, version = fence(owner, worker_id)
            assert (result.outcome, held, version, result.version, result.held_at) == ("HELD", True, 1, 1, held_at)
            assert shadow_fence(owner, worker_id) == CLEAR
        finally:
            run(owner, "DROP SCHEMA shadow_ns CASCADE")


def test_a_temporary_table_named_workers_is_never_the_relation_that_is_set(
    owner: Engine, test_database: TestDatabase
) -> None:
    """The reserved login has no TEMPORARY privilege (0012 checks it). It is granted here only to show that, if
    privileges ever drifted, the writer would still not read or write a temporary relation."""
    worker_id = new_worker(owner)
    with owner.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar_one()
    with provisioning_login(owner, test_database) as login:
        run(owner, f'GRANT TEMPORARY ON DATABASE "{database}" TO {LOGIN}')

        def connect() -> Connection:
            connection = login.connect()
            connection.exec_driver_sql(
                "CREATE TEMP TABLE workers (id uuid, security_hold boolean NOT NULL DEFAULT false, "
                "security_hold_at timestamptz, security_hold_version bigint NOT NULL DEFAULT 0)"
            )
            connection.exec_driver_sql(f"INSERT INTO pg_temp.workers (id) VALUES ('{worker_id}')")
            connection.commit()
            return connection

        try:
            result = setter(connect).set_hold(worker_id, expected_version=0)
        finally:
            run(owner, f'REVOKE TEMPORARY ON DATABASE "{database}" FROM {LOGIN}')
    held, held_at, version = fence(owner, worker_id)
    assert (result.outcome, held, version, result.held_at) == ("HELD", True, 1, held_at)


def test_functions_of_the_search_path_never_replace_the_catalog_functions_the_writer_calls(
    owner: Engine, test_database: TestDatabase
) -> None:
    """A shadow ``pg_advisory_xact_lock`` that does nothing would take the lock away; here each one raises."""
    worker_id = new_worker(owner)
    functions = (
        "set_config(a text, b text, c boolean) RETURNS text",
        "pg_advisory_xact_lock(a bigint) RETURNS void",
        "pg_advisory_xact_lock(a integer, b integer) RETURNS void",
        "hashtextextended(a text, b bigint) RETURNS bigint",
        "clock_timestamp() RETURNS timestamptz",
    )
    with provisioning_login(owner, test_database) as login:
        run(
            owner,
            "CREATE SCHEMA shadow_ns", f"GRANT USAGE ON SCHEMA shadow_ns TO {LOGIN}",
            *(
                f"CREATE FUNCTION shadow_ns.{signature} LANGUAGE plpgsql AS 'BEGIN RAISE EXCEPTION ''shadow function ran''; END'"
                for signature in functions
            ),
            f"ALTER ROLE {LOGIN} SET search_path = shadow_ns, pg_catalog",
        )
        try:
            result = setter(login.connect).set_hold(worker_id, expected_version=0)
            held, held_at, version = fence(owner, worker_id)
            assert (result.outcome, held, version, result.held_at) == ("HELD", True, 1, held_at)
        finally:
            run(owner, "DROP SCHEMA shadow_ns CASCADE")


# --- R180-03: a timeout before COMMIT proves nothing about the hold (delta section 4) ---------


class WorkerLockBlocker:
    """Another transaction that holds the exclusive Worker lock, optionally with an uncommitted hold, so that the
    writer's lock wait really times out. ``release`` commits it."""

    def __init__(self, owner: Engine, worker_id: UUID, *, sets_the_hold: bool) -> None:
        self._connection = owner.connect()
        self._connection.execute(text("SELECT 1"))
        self._connection.execute(text(
            "SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
        ), {"w": worker_id})
        if sets_the_hold:
            self._connection.execute(text(
                "UPDATE workers SET security_hold = true, security_hold_version = security_hold_version + 1 "
                "WHERE id = :w"
            ), {"w": worker_id})
        self._open = True

    def release(self) -> None:
        if self._open:
            self._open = False
            self._connection.commit()
            self._connection.close()


def timed_out_writer(connect: Callable) -> WorkerSecurityHoldV1:
    return WorkerSecurityHoldV1(connect, expected_db_role=LOGIN, lock_timeout_ms=300, statement_timeout_ms=20_000)


def blocked_then(login: Engine, blocker: WorkerLockBlocker, *, release_for_the_read_back: bool) -> tuple[Callable, list]:
    connects: list[int] = []

    def connect() -> Connection:
        connects.append(1)
        if len(connects) == 2 and release_for_the_read_back:
            blocker.release()  # the second connection is the read-back
        return login.connect()

    return connect, connects


def test_a_lock_timeout_then_a_read_back_that_finds_the_hold_reports_the_observed_state(
    owner: Engine, test_database: TestDatabase
) -> None:
    """Another setter holds the Worker and has set the hold; this call changed nothing and says what it read."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        blocker = WorkerLockBlocker(owner, worker_id, sets_the_hold=True)
        try:
            connect, connects = blocked_then(login, blocker, release_for_the_read_back=True)
            result = timed_out_writer(connect).set_hold(worker_id, expected_version=0)
        finally:
            blocker.release()
    held, held_at, version = fence(owner, worker_id)
    assert (result.outcome, result.version, result.reconciled) == ("ALREADY_HELD", 1, False)
    assert (held, version, result.held_at) == (True, 1, held_at) and len(connects) == 2


def test_a_lock_timeout_then_a_read_back_that_finds_no_hold_is_not_committed_and_not_retried(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        blocker = WorkerLockBlocker(owner, worker_id, sets_the_hold=False)
        try:
            connect, connects = blocked_then(login, blocker, release_for_the_read_back=True)
            with pytest.raises(KeyLifecycleError) as refused:
                timed_out_writer(connect).set_hold(worker_id, expected_version=0)
        finally:
            blocker.release()
    assert refused.value.code == "HOLD_NOT_COMMITTED"
    assert fence(owner, worker_id) == CLEAR and len(connects) == 2  # no second UPDATE was attempted


def test_a_lock_timeout_whose_read_back_also_fails_claims_nothing_about_the_hold(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        blocker = WorkerLockBlocker(owner, worker_id, sets_the_hold=True)
        try:
            connect, connects = blocked_then(login, blocker, release_for_the_read_back=False)
            with pytest.raises(KeyLifecycleError) as unknown:
                timed_out_writer(connect).set_hold(worker_id, expected_version=0)
            assert fence(owner, worker_id) == CLEAR  # the other setter has not committed either
        finally:
            blocker.release()
    assert unknown.value.code == "HOLD_STATE_UNKNOWN" and len(connects) == 2


# --- the operator CLI, run for real against the reserved login -------------------------------

URL_VAR = "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL"
ROLE_VAR = "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE"
CLI_TIMEOUTS = ["--lock-timeout-ms", "10000", "--statement-timeout-ms", "20000"]


def login_url(login: Engine, *, password: str | None = None) -> str:
    url = login.url if password is None else login.url.set(password=password)
    return url.render_as_string(hide_password=False)


def cli_run(url: str, expected_role: str, worker_id: UUID, expected_version: int) -> subprocess.CompletedProcess:
    """The command as an operator runs it: its own process, the URL and the role from the environment only."""
    environment = {
        key: value for key, value in os.environ.items() if key in ("PATH", "SYSTEMROOT", "TEMP", "TMP")
    } | {URL_VAR: url, ROLE_VAR: expected_role}
    return subprocess.run(
        [sys.executable, "-m", "gpu_marketplace.key_provisioning", "set-hold", "--worker-id", str(worker_id),
         "--expected-version", str(expected_version), *CLI_TIMEOUTS],
        capture_output=True, text=True, env=environment, timeout=60, check=False,
    )


def test_the_cli_sets_the_hold_and_reports_it_as_json(owner: Engine, test_database: TestDatabase) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        done = cli_run(login_url(login), LOGIN, worker_id, 0)
    held, held_at, version = fence(owner, worker_id)
    assert (done.returncode, done.stderr) == (0, "")
    report = json.loads(done.stdout)
    assert report == {
        "outcome": "HELD", "worker_id": str(worker_id), "security_hold_version": 1,
        "security_hold_at": held_at.isoformat(), "reconciled": False,
    }
    assert (held, version) == (True, 1)


def test_the_cli_reports_an_already_held_worker_and_refuses_with_closed_codes(
    owner: Engine, test_database: TestDatabase
) -> None:
    held_worker, clear_worker = new_worker(owner), new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        url = login_url(login)
        first = json.loads(cli_run(url, LOGIN, held_worker, 0).stdout)
        state = fence(owner, held_worker)
        again = cli_run(url, LOGIN, held_worker, 0)
        assert again.returncode == 0 and again.stderr == ""
        assert json.loads(again.stdout) == first | {"outcome": "ALREADY_HELD"}
        assert fence(owner, held_worker) == state
        for target, version, code in ((clear_worker, 5, "STALE_VERSION"), (uuid4(), 0, "WORKER_NOT_FOUND")):
            refused = cli_run(url, LOGIN, target, version)
            assert (refused.returncode, refused.stdout, refused.stderr) == (1, "", f"REFUSED: {code}\n")
        assert fence(owner, clear_worker) == CLEAR


@pytest.mark.parametrize("expected_role", [GROUP, "someone_else"])
def test_the_cli_refuses_a_wrong_expected_identity_without_leaking_the_credential(
    owner: Engine, test_database: TestDatabase, expected_role: str
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        url = login_url(login)
        refused = cli_run(url, expected_role, worker_id, 0)
    secret = login.url.password
    assert (refused.returncode, refused.stdout, refused.stderr) == (1, "", "REFUSED: IDENTITY_NOT_ALLOWED\n")
    assert secret not in refused.stdout + refused.stderr and fence(owner, worker_id) == CLEAR


def test_the_cli_says_the_state_is_unknown_when_a_lock_timeout_and_its_read_back_both_fail(
    owner: Engine, test_database: TestDatabase
) -> None:
    """Exit 3, not a refusal: nothing was committed by this call, but nothing says the Worker is unheld."""
    worker_id = new_worker(owner)
    blocker = WorkerLockBlocker(owner, worker_id, sets_the_hold=False)
    try:
        with provisioning_login(owner, test_database) as login:
            environment = {
                key: value for key, value in os.environ.items() if key in ("PATH", "SYSTEMROOT", "TEMP", "TMP")
            } | {URL_VAR: login_url(login), ROLE_VAR: LOGIN}
            done = subprocess.run(
                [sys.executable, "-m", "gpu_marketplace.key_provisioning", "set-hold", "--worker-id", str(worker_id),
                 "--expected-version", "0", "--lock-timeout-ms", "300", "--statement-timeout-ms", "20000"],
                capture_output=True, text=True, env=environment, timeout=60, check=False,
            )
    finally:
        blocker.release()
    assert (done.returncode, done.stdout, done.stderr) == (3, "", "UNKNOWN: HOLD_STATE_UNKNOWN\n")
    assert fence(owner, worker_id) == CLEAR


def test_the_cli_refuses_a_login_that_cannot_connect_and_prints_nothing_of_the_url(
    owner: Engine, test_database: TestDatabase
) -> None:
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        refused = cli_run(login_url(login, password="WRONG-PASSWORD-SENTINEL"), LOGIN, worker_id, 0)
    assert (refused.returncode, refused.stdout, refused.stderr) == (1, "", "REFUSED: DATABASE_UNAVAILABLE\n")
    assert fence(owner, worker_id) == CLEAR


@pytest.mark.parametrize("read_back_works", [False, True])
def test_a_lost_commit_answer_is_exit_3_unless_the_read_back_proves_the_hold(
    owner: Engine, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture, read_back_works: bool,
) -> None:
    """The COMMIT really happens, then the answer is lost; the failure is injected in this process."""
    worker_id = new_worker(owner)
    with provisioning_login(owner, test_database) as login:
        connects: list[int] = []

        def source() -> Any:
            connects.append(1)
            if len(connects) > 1:
                if not read_back_works:
                    raise connection_lost()
                return login.connect()
            connection = login.connect()

            class Transaction:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner

                def commit(self) -> None:
                    self._inner.commit()
                    raise connection_lost()

                def rollback(self) -> None:
                    self._inner.rollback()

            class Wrapped:
                def begin(self) -> Transaction:
                    return Transaction(connection.begin())

                def __getattr__(self, name: str) -> Any:
                    return getattr(connection, name)

            return Wrapped()

        monkeypatch.setattr(cli, "open_database", lambda url: source)
        code = cli.main(
            ["set-hold", "--worker-id", str(worker_id), "--expected-version", "0", *CLI_TIMEOUTS,
             "--database-url", "postgresql+psycopg://x:URL-SECRET-SENTINEL@h/d", "--expected-db-role", LOGIN],
            env={},
        )
    out = capsys.readouterr()
    assert "URL-SECRET-SENTINEL" not in out.out + out.err
    assert fence(owner, worker_id)[0::2] == (True, 1)  # durable either way
    if read_back_works:
        assert code == 0 and json.loads(out.out)["reconciled"] is True and out.err == ""
    else:
        assert (code, out.out, out.err) == (3, "", "UNKNOWN: COMMIT_OUTCOME_UNKNOWN\n")
