"""N-13 (writer half) and parts of N-14: the actual provisioning writer under its own native login.

Authority: ``DEC-P2B-CLOSEOUT-15`` section 2 and ``DEC-P2B-REMAINING-BLOCKERS-14`` item 5. The writer is
``gpu_marketplace.key_provisioning.service.WorkerKeyLifecycleV1`` unchanged, connected as the reserved login
``gpm_provision_app`` with a random password that is created and dropped here. The other side is a
**rejection-shaped transaction** on the native Manager login: Worker lock shared, key-identity try-lock shared,
the order of the seam note section 5. Nothing is rejected: ``reject_candidate`` does not exist
(``DURABLE_REJECTION_HOLD``), so the rejection half of N-13 stays ``BLOCKED`` and nothing here is GA-6 acceptance.
Gate B ``T1``/``T2`` composition (rest of N-14) has no fenced path to compose with and is not run.

Scope of the claims: the identity cases here are exactly ``gpm_provision_app`` accepted and ``gpm_manager_app``
refused (other identities and lifecycle identity semantics are not decided here). The queueing cases show lock
queue fairness on one Worker and connection cleanup of ``NullPool`` engines. They are not Manager saturation, pool
budget or production pool evidence.

Every lock wait is observed for one backend: its PID, the advisory lock it holds or waits for (namespace, mode,
granted) and the exact set of backends blocking it.

The writer is paused only through a SQLAlchemy event on its own engine, after its write statement, while it holds
both locks. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine

from db_safety import TestDatabase
from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import material
from test_finalization_rejection_seam_postgres import (
    _KEY_TRY_SHARED,
    _WORKER_LOCK_SHARED,
    _WORKER_TRY_SHARED,
    Call,
    key_parameter,
    worker_parameter,
)
from test_finalization_repository_support import RunningJob, manager_engine, seed_running_job  # noqa: F401
from test_key_lifecycle_postgres import active_keys, new_worker
from test_key_provisioning_role_postgres import LOGIN, provisioning_login

BUDGETS = {"lock_timeout_ms": 20_000, "statement_timeout_ms": 25_000}
WRITES = ("INSERT INTO public.worker_public_keys", "UPDATE public.worker_public_keys")

# Every advisory lock of one backend, named by its identity: the Worker lock lives in the single-bigint space
# (objsubid 1), the key-identity lock in the two-integer space (objsubid 2).
_ADVISORY_LOCKS = text(
    "SELECT CASE "
    "WHEN l.objsubid = 1 AND ((l.classid::bigint << 32) | l.objid::bigint) = hashtextextended(:name, 0) "
    "THEN 'worker' "
    "WHEN l.objsubid = 2 AND l.classid = hashtext('gpm:worker-key-id')::oid AND l.objid = hashtext(:key)::oid "
    "THEN 'key' ELSE 'other' END, l.mode, l.granted "
    "FROM pg_locks l WHERE l.locktype = 'advisory' AND l.pid = :pid "
    "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)
_BLOCKERS = text("SELECT pg_blocking_pids(:pid)")

WORKER_HELD = ("worker", "ExclusiveLock", True)
KEY_HELD = ("key", "ExclusiveLock", True)
WORKER_WANTED = ("worker", "ExclusiveLock", False)
KEY_WANTED = ("key", "ExclusiveLock", False)
WORKER_SHARED = ("worker", "ShareLock", True)
KEY_SHARED = ("key", "ShareLock", True)
WORKER_SHARED_WANTED = ("worker", "ShareLock", False)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def login(owner: Engine, test_database: TestDatabase) -> Iterator[Engine]:
    with provisioning_login(owner, test_database) as engine:
        yield engine


def writer(engine: Engine, **budgets: int) -> WorkerKeyLifecycleV1:
    return WorkerKeyLifecycleV1(engine.connect, expected_db_role=LOGIN, **{**BUDGETS, **budgets})


class Pause:
    """Holds the actual writer after its write statement, with both advisory locks held and nothing committed."""

    def __init__(self) -> None:
        self.holding = threading.Event()
        self.release = threading.Event()
        self.pid: int | None = None

    def hook(self, connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if statement.lstrip().startswith(WRITES) and not self.holding.is_set():
            self.pid = connection.connection.dbapi_connection.info.backend_pid
            self.holding.set()
            assert self.release.wait(timeout=30), "the paused writer was never released"


@contextmanager
def paused(engine: Engine) -> Iterator[Pause]:
    pause = Pause()
    event.listen(engine, "after_cursor_execute", pause.hook)
    try:
        yield pause
    finally:
        pause.release.set()
        event.remove(engine, "after_cursor_execute", pause.hook)


@contextmanager
def rejecter(manager: Engine, worker_id: str) -> Iterator[Connection]:
    """An open transaction on the native Manager login that already holds the Worker lock shared."""
    with manager.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(_WORKER_LOCK_SHARED), worker_parameter(worker_id))
            yield connection
        finally:
            if transaction.is_active:
                transaction.rollback()


def backend_pid(connection: Connection) -> int:
    return connection.connection.dbapi_connection.info.backend_pid


class Backend:
    """The backend PID of the first connection the watched engine uses."""

    def __init__(self) -> None:
        self.known = threading.Event()
        self.pid = 0

    def hook(self, connection: Any, *rest: Any) -> None:
        if not self.known.is_set():
            self.publish(backend_pid(connection))

    def publish(self, pid: int) -> None:
        self.pid = pid
        self.known.set()

    def wait(self) -> int:
        assert self.known.wait(timeout=20), "the backend never appeared"
        return self.pid


@contextmanager
def watched(engine: Engine) -> Iterator[Backend]:
    backend = Backend()
    event.listen(engine, "before_cursor_execute", backend.hook)
    try:
        yield backend
    finally:
        event.remove(engine, "before_cursor_execute", backend.hook)


def advisory_locks(owner: Engine, pid: int, *, worker_id: str, key_id: UUID) -> set[tuple[str, str, bool]]:
    parameters = {"pid": pid, **worker_parameter(worker_id), **key_parameter(str(key_id))}
    with owner.connect() as connection:
        return {tuple(row) for row in connection.execute(_ADVISORY_LOCKS, parameters)}


def wait_for_locks(
    owner: Engine,
    pid: int,
    *,
    worker_id: str,
    key_id: UUID,
    locks: set[tuple[str, str, bool]],
    blockers: set[int],
) -> None:
    """Until backend ``pid`` holds and waits for exactly ``locks`` and is blocked by exactly ``blockers``."""
    deadline = time.monotonic() + 10
    while True:
        seen = advisory_locks(owner, pid, worker_id=worker_id, key_id=key_id)
        with owner.connect() as connection:
            blocking = set(connection.execute(_BLOCKERS, {"pid": pid}).scalar_one())
        if seen == locks and blocking == blockers:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"expected {locks} blocked by {blockers}, saw {seen} blocked by {blocking}")
        time.sleep(0.02)


def tries(manager: Engine, statement: str, parameters: dict[str, str]) -> bool:
    with manager.begin() as connection:
        return bool(connection.execute(text(statement), parameters).scalar_one())


def key_rows(owner: Engine, key_id: UUID) -> int:
    with owner.connect() as connection:
        return connection.execute(
            text("SELECT count(*) FROM worker_public_keys WHERE key_id = :k"), {"k": key_id}
        ).scalar_one()


def running_job(owner: Engine) -> RunningJob:
    with owner.begin() as connection:
        return seed_running_job(connection)


# --- identity --------------------------------------------------------------------------------------------------------


def test_n13_the_actual_writer_accepts_its_native_login_and_refuses_the_manager_login(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    item = material(new_worker(owner))

    with pytest.raises(KeyLifecycleError) as refused:
        writer(manager_engine).register(item)  # the runtime login, native, with the real writer
    assert refused.value.code == "IDENTITY_NOT_ALLOWED" and key_rows(owner, item.key_id) == 0

    assert writer(login).register(item).outcome == "REGISTERED"
    assert writer(login).retire(item.worker_id, item.key_id).outcome == "RETIRED"


# --- writer first ----------------------------------------------------------------------------------------------------


def test_n13_writer_first_a_registration_of_the_jobs_worker_stops_a_rejecter_at_both_locks(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    job = running_job(owner)
    item = material(UUID(job.worker_id))
    key = key_parameter(str(item.key_id))
    with paused(login) as pause:
        call = Call(lambda: writer(login).rotate(item, expected_active_key_id=UUID(job.key_id)))
        assert pause.holding.wait(timeout=20)

        assert tries(manager_engine, _WORKER_TRY_SHARED, worker_parameter(job.worker_id)) is False
        assert tries(manager_engine, _KEY_TRY_SHARED, key) is False
        assert key_rows(owner, item.key_id) == 0  # nothing is visible before COMMIT

        late = Backend()

        def reject_shaped() -> int:
            with manager_engine.begin() as connection:
                late.publish(backend_pid(connection))
                connection.execute(text(_WORKER_LOCK_SHARED), worker_parameter(job.worker_id))
                assert connection.execute(text(_KEY_TRY_SHARED), key).scalar_one() is True
                return connection.execute(  # a later statement of the same READ COMMITTED transaction
                    text("SELECT count(*) FROM worker_public_keys WHERE key_id = :k"), {"k": item.key_id}
                ).scalar_one()

        waiting = Call(reject_shaped)
        wait_for_locks(
            owner,
            late.wait(),
            worker_id=job.worker_id,
            key_id=item.key_id,
            locks={WORKER_SHARED_WANTED},
            blockers={pause.pid},
        )
        pause.release.set()
        assert call.outcome().outcome == "REGISTERED"
        assert waiting.outcome() == 1  # it sees the committed registration


def test_n13_writer_first_a_registration_under_another_worker_is_met_at_the_key_try_lock(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    job = running_job(owner)
    item = material(new_worker(owner))  # the claimed key, registered under a different Worker
    key = key_parameter(str(item.key_id))
    with paused(login) as pause:
        call = Call(lambda: writer(login).register(item))
        assert pause.holding.wait(timeout=20)

        with rejecter(manager_engine, job.worker_id) as connection:  # the Job's Worker is free
            assert connection.execute(text(_KEY_TRY_SHARED), key).scalar_one() is False  # KEY_BUSY

        pause.release.set()
        assert call.outcome().outcome == "REGISTERED"
    assert tries(manager_engine, _KEY_TRY_SHARED, key) is True


# --- rejecter first --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("step", ["rotate", "retire", "register-elsewhere"])
def test_n13_rejecter_first_the_actual_writer_waits_and_then_commits(
    owner: Engine, login: Engine, manager_engine: Engine, step: str
) -> None:
    if step == "retire":  # retirement needs a Worker without a RUNNING Job
        item = material(new_worker(owner))
        assert writer(login).register(item).outcome == "REGISTERED"
        worker_id, key_id = str(item.worker_id), item.key_id

        def work() -> Any:
            return writer(login).retire(item.worker_id, item.key_id)

        def unchanged() -> bool:
            return active_keys(owner, item.worker_id) == {item.key_id}

    else:
        job = running_job(owner)
        item = material(UUID(job.worker_id) if step == "rotate" else new_worker(owner))
        worker_id, key_id = job.worker_id, item.key_id

        def work() -> Any:
            if step == "rotate":
                return writer(login).rotate(item, expected_active_key_id=UUID(job.key_id))
            return writer(login).register(item)

        def unchanged() -> bool:
            return key_rows(owner, item.key_id) == 0

    # The same-Worker steps stop at the Worker lock; a registration elsewhere gets its own Worker and stops at the key.
    writer_worker = str(item.worker_id)
    expected = {WORKER_HELD, KEY_WANTED} if step == "register-elsewhere" else {WORKER_WANTED}
    with rejecter(manager_engine, worker_id) as connection:
        assert connection.execute(text(_KEY_TRY_SHARED), key_parameter(str(key_id))).scalar_one() is True
        with watched(login) as writing:
            call = Call(work)
            wait_for_locks(
                owner,
                writing.wait(),
                worker_id=writer_worker,
                key_id=key_id,
                locks=expected,
                blockers={backend_pid(connection)},
            )
        assert call.is_alive() and unchanged()
        connection.commit()
    assert call.outcome().outcome == ("RETIRED" if step == "retire" else "REGISTERED")


# --- N-14: a killed lock holder ---------------------------------------------------------------------------------------


def terminate(owner: Engine, pid: int) -> None:
    with owner.begin() as connection:
        assert connection.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}).scalar_one()


def test_n14_a_writer_killed_while_holding_both_locks_commits_nothing_and_frees_them(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    item = material(new_worker(owner))
    worker, key = worker_parameter(str(item.worker_id)), key_parameter(str(item.key_id))

    def held() -> set[tuple[str, str, bool]]:
        return advisory_locks(owner, pause.pid, worker_id=str(item.worker_id), key_id=item.key_id)

    with paused(login) as pause:
        call = Call(lambda: writer(login).register(item))
        assert pause.holding.wait(timeout=20)

        assert held() == {WORKER_HELD, KEY_HELD}
        assert tries(manager_engine, _WORKER_TRY_SHARED, worker) is False
        assert tries(manager_engine, _KEY_TRY_SHARED, key) is False

        terminate(owner, pause.pid)

        assert held() == set()  # the server released both namespaces
        assert tries(manager_engine, _WORKER_TRY_SHARED, worker) is True
        assert tries(manager_engine, _KEY_TRY_SHARED, key) is True
        assert key_rows(owner, item.key_id) == 0  # while the killed writer has not yet learned of it
        pause.release.set()
        with pytest.raises(KeyLifecycleError) as lost:
            call.outcome()

    # The COMMIT was never answered: the writer reads back under the same locks, finds no row and does not retry.
    assert lost.value.code == "COMMIT_OUTCOME_UNKNOWN"
    assert key_rows(owner, item.key_id) == 0
    assert writer(login).register(item).outcome == "REGISTERED"  # an explicit new call succeeds


@pytest.mark.parametrize("case", ["worker-only", "both-writer-at-worker", "both-writer-at-key"])
def test_n14_a_rejecter_killed_while_holding_shared_locks_lets_the_writer_through(
    owner: Engine, login: Engine, manager_engine: Engine, case: str
) -> None:
    job = running_job(owner)
    # "both-writer-at-key" registers under another Worker, so only the key-identity lock can stop the writer.
    elsewhere = case == "both-writer-at-key"
    item = material(new_worker(owner) if elsewhere else UUID(job.worker_id))

    def work() -> Any:
        if elsewhere:
            return writer(login).register(item)
        return writer(login).rotate(item, expected_active_key_id=UUID(job.key_id))

    with manager_engine.connect() as connection:
        connection.begin()
        pid = backend_pid(connection)
        connection.execute(text(_WORKER_LOCK_SHARED), worker_parameter(job.worker_id))
        held = {WORKER_SHARED}
        if case != "worker-only":
            assert connection.execute(text(_KEY_TRY_SHARED), key_parameter(str(item.key_id))).scalar_one() is True
            held.add(KEY_SHARED)
        assert advisory_locks(owner, pid, worker_id=job.worker_id, key_id=item.key_id) == held

        with watched(login) as writing:
            call = Call(work)
            wait_for_locks(
                owner,
                writing.wait(),
                worker_id=str(item.worker_id),
                key_id=item.key_id,
                locks={WORKER_HELD, KEY_WANTED} if elsewhere else {WORKER_WANTED},
                blockers={pid},
            )
        assert key_rows(owner, item.key_id) == 0

        terminate(owner, pid)

        assert advisory_locks(owner, pid, worker_id=job.worker_id, key_id=item.key_id) == set()
        assert call.outcome().outcome == "REGISTERED"
        connection.invalidate()
    assert key_rows(owner, item.key_id) == 1


# --- N-14: lock queue fairness and connection cleanup (not Manager saturation or pool acceptance) ---------------------


def test_n14_a_queued_writer_is_not_overtaken_by_later_rejecters(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    """With shared holders in place and the writer queued, a new shared request is not granted ahead of it."""
    job = running_job(owner)
    item = material(UUID(job.worker_id))
    worker = worker_parameter(job.worker_id)
    late = Backend()

    def late_rejecter() -> int:
        with manager_engine.begin() as connection:
            late.publish(backend_pid(connection))
            connection.execute(text(_WORKER_LOCK_SHARED), worker)
            return connection.execute(
                text("SELECT count(*) FROM worker_public_keys WHERE key_id = :k"), {"k": item.key_id}
            ).scalar_one()

    with rejecter(manager_engine, job.worker_id) as first, rejecter(manager_engine, job.worker_id) as second, rejecter(
        manager_engine, job.worker_id
    ) as third:
        holders = {backend_pid(first), backend_pid(second), backend_pid(third)}
        with watched(login) as writing:
            call = Call(lambda: writer(login).rotate(item, expected_active_key_id=UUID(job.key_id)))
            wait_for_locks(
                owner,
                writing.wait(),
                worker_id=job.worker_id,
                key_id=item.key_id,
                locks={WORKER_WANTED},
                blockers=holders,
            )
        assert tries(manager_engine, _WORKER_TRY_SHARED, worker) is False

        queued = Call(late_rejecter)
        wait_for_locks(
            owner,
            late.wait(),
            worker_id=job.worker_id,
            key_id=item.key_id,
            locks={WORKER_SHARED_WANTED},
            blockers={writing.pid},  # queued behind the writer, not admitted next to the holders
        )
        assert key_rows(owner, item.key_id) == 0
    assert call.outcome().outcome == "REGISTERED"
    assert queued.outcome() == 1  # served after the writer, never before it


def test_n14_a_writer_that_cannot_get_the_lock_in_its_budget_writes_nothing(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    job = running_job(owner)
    item = material(UUID(job.worker_id))
    with rejecter(manager_engine, job.worker_id):
        with pytest.raises(KeyLifecycleError) as refused:
            writer(login, lock_timeout_ms=500).rotate(item, expected_active_key_id=UUID(job.key_id))
    assert refused.value.code == "DATABASE_UNAVAILABLE"
    assert key_rows(owner, item.key_id) == 0
    with owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")).scalar_one() == 0


def test_n14_eight_independent_writers_on_a_null_pool_leave_no_lock_or_session_behind(
    owner: Engine, login: Engine
) -> None:
    """Connection cleanup only: different Workers and keys, no contention, ``NullPool``."""
    items = [material(new_worker(owner)) for _ in range(8)]
    calls = [Call(lambda item=item: writer(login).register(item)) for item in items]
    assert [call.outcome().outcome for call in calls] == ["REGISTERED"] * len(items)
    with owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE usename = :u"), {"u": LOGIN}
        ).scalar_one() == 0
