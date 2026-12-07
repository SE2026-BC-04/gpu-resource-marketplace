"""N-13 (writer half) and parts of N-14: the actual provisioning writer under its own native login.

Authority: ``DEC-P2B-CLOSEOUT-15`` section 2 and ``DEC-P2B-REMAINING-BLOCKERS-14`` item 5. The writer is
``gpu_marketplace.key_provisioning.service.WorkerKeyLifecycleV1`` unchanged, connected as the reserved login
``gpm_provision_app`` with a random password that is created and dropped here. The other side is a
**rejection-shaped transaction** on the native Manager login: Worker lock shared, key-identity try-lock shared,
the order of the seam note section 5. Nothing is rejected: ``reject_candidate`` does not exist
(``DURABLE_REJECTION_HOLD``), so the rejection half of N-13 stays ``BLOCKED`` and nothing here is GA-6 acceptance.
Gate B ``T1``/``T2`` composition (rest of N-14) has no fenced path to compose with and is not run.

The writer is paused only through a SQLAlchemy event on its own engine, after its write statement, while it holds
both locks. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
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
    _wait_until_waiting,
    key_parameter,
    worker_parameter,
)
from test_finalization_repository_support import RunningJob, manager_engine, seed_running_job  # noqa: F401
from test_key_lifecycle_postgres import active_keys, new_worker
from test_key_provisioning_role_postgres import LOGIN, provisioning_login

BUDGETS = {"lock_timeout_ms": 20_000, "statement_timeout_ms": 25_000}
WRITES = ("INSERT INTO worker_public_keys", "UPDATE worker_public_keys")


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


def test_n13_the_actual_writer_works_only_as_its_own_native_login(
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

        def reject_shaped() -> int:
            with rejecter(manager_engine, job.worker_id) as connection:  # waits at the Worker lock
                assert connection.execute(text(_KEY_TRY_SHARED), key).scalar_one() is True
                return connection.execute(  # a later statement of the same READ COMMITTED transaction
                    text("SELECT count(*) FROM worker_public_keys WHERE key_id = :k"), {"k": item.key_id}
                ).scalar_one()

        waiting = Call(reject_shaped)
        _wait_until_waiting(owner, 1)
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

    with rejecter(manager_engine, worker_id) as connection:
        assert connection.execute(text(_KEY_TRY_SHARED), key_parameter(str(key_id))).scalar_one() is True
        call = Call(work)
        _wait_until_waiting(owner, 1)
        assert call.is_alive() and unchanged()
        connection.commit()
    assert call.outcome().outcome == ("RETIRED" if step == "retire" else "REGISTERED")


# --- N-14: a killed lock holder ---------------------------------------------------------------------------------------


def test_n14_a_writer_killed_while_holding_both_locks_commits_nothing_and_frees_them(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    item = material(new_worker(owner))
    key = key_parameter(str(item.key_id))
    with paused(login) as pause:
        call = Call(lambda: writer(login).register(item))
        assert pause.holding.wait(timeout=20)
        assert tries(manager_engine, _KEY_TRY_SHARED, key) is False
        with owner.begin() as connection:
            assert connection.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pause.pid}).scalar_one()
        assert tries(manager_engine, _KEY_TRY_SHARED, key) is True  # the server released the locks
        pause.release.set()
        with pytest.raises(KeyLifecycleError) as lost:
            call.outcome()

    # The COMMIT was never answered: the writer reads back under the same locks, finds no row and does not retry.
    assert lost.value.code == "COMMIT_OUTCOME_UNKNOWN"
    assert key_rows(owner, item.key_id) == 0
    assert writer(login).register(item).outcome == "REGISTERED"  # an explicit new call succeeds


def test_n14_a_rejecter_killed_while_holding_the_shared_locks_lets_the_writer_through(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    job = running_job(owner)
    item = material(UUID(job.worker_id))
    with manager_engine.connect() as connection:
        connection.begin()
        pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        connection.execute(text(_WORKER_LOCK_SHARED), worker_parameter(job.worker_id))
        call = Call(lambda: writer(login).rotate(item, expected_active_key_id=UUID(job.key_id)))
        _wait_until_waiting(owner, 1)
        with owner.begin() as admin:
            assert admin.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}).scalar_one()
        assert call.outcome().outcome == "REGISTERED"
        connection.invalidate()


# --- N-14: saturation -------------------------------------------------------------------------------------------------


def test_n14_a_queued_writer_is_not_overtaken_by_later_rejecters(
    owner: Engine, login: Engine, manager_engine: Engine
) -> None:
    """With shared holders in place and the writer queued, a new shared request is not granted ahead of it."""
    job = running_job(owner)
    item = material(UUID(job.worker_id))
    worker = worker_parameter(job.worker_id)
    with rejecter(manager_engine, job.worker_id), rejecter(manager_engine, job.worker_id), rejecter(
        manager_engine, job.worker_id
    ):
        call = Call(lambda: writer(login).rotate(item, expected_active_key_id=UUID(job.key_id)))
        _wait_until_waiting(owner, 1)
        assert tries(manager_engine, _WORKER_TRY_SHARED, worker) is False

        def late() -> int:
            with rejecter(manager_engine, job.worker_id) as connection:
                return connection.execute(
                    text("SELECT count(*) FROM worker_public_keys WHERE key_id = :k"), {"k": item.key_id}
                ).scalar_one()

        queued = Call(late)
        _wait_until_waiting(owner, 2)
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


def test_n14_each_writer_attempt_takes_its_own_connection_and_leaves_no_lock_behind(
    owner: Engine, login: Engine
) -> None:
    items = [material(new_worker(owner)) for _ in range(8)]
    calls = [Call(lambda item=item: writer(login).register(item)) for item in items]
    assert [call.outcome().outcome for call in calls] == ["REGISTERED"] * len(items)
    with owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory'")).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE usename = :u"), {"u": LOGIN}
        ).scalar_one() == 0
