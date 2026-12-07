"""The Job purge provider under its own native login, on real PostgreSQL (``DEC-P2B-CLOSEOUT-15``).

No migration grants the purge role yet: the exact matrix needs TV1 acceptance first. ``PURGE_GRANTS`` below is the
proposed matrix, applied by the fixture to a disposable cluster and removed again. The commit orders A to D are those of
``TV2_PURGE_HOLD_PLAN.md`` section 3, run here with the actual provider instead of a reference transaction.

Each wait is observed in ``pg_stat_activity`` or held by an event (no sleeps), and every transaction is closed.
"""

from __future__ import annotations

import secrets
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from db_safety import TestDatabase
from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeState
from gpu_marketplace.repositories.job_purge import PostgresJobPurge
from test_finalization_repository_support import (  # noqa: F401 - manager_engine is a fixture
    RunningJob,
    add_candidate,
    manager_engine,
    seed_running_job,
)
from test_jobs_guard_delete import add_reference, make_job
from test_key_provisioning_role_postgres import privileges, run
from test_settlement_fence_migration_postgres import move, open_slot
from test_worker_key_unique_postgres import blocked, started
from test_worker_security_hold_postgres import OLD_AGE, SET_HOLD, WORKER_LOCK, job_exists

GROUP = "gpm_purge_rw"
LOGIN = "gpm_purge_app"

# The proposed exact matrix; every column of every entry is shown necessary below.
PURGE_GRANTS = (
    ("SELECT", "jobs", ("id", "listing_id", "worker_id", "status", "terminal_at")),
    ("UPDATE", "jobs", ("id",)),  # row lock only: the update guard refuses every UPDATE by this role
    ("DELETE", "jobs", ()),
    ("SELECT", "gpu_listings", ("id",)),
    ("UPDATE", "gpu_listings", ("id",)),  # row lock only
    ("SELECT", "execution_attempts", ("job_id", "settlement_state", "settlement_closed_as", "settlement_kind")),
    ("UPDATE", "execution_attempts", ("job_id",)),  # row lock only: the slot guard refuses this role
    ("SELECT", "workers", ("id", "security_hold")),
)
CHILD_TABLES = (
    "simulation_references",
    "execution_attempts",
    "execution_outbox",
    "result_inbox",
    "signed_results",
    "allocations",
    "job_reputation_contributions",
)


def grant_sql(privilege: str, table: str, columns: tuple[str, ...], verb: str = "GRANT") -> str:
    on = f"{privilege} ({', '.join(columns)})" if columns else privilege
    return f"{verb} {on} ON public.{table} {'TO' if verb == 'GRANT' else 'FROM'} {GROUP}"


def drop_purge_roles(owner: Engine) -> None:
    with owner.connect() as c:
        found = set(
            c.execute(text("SELECT rolname FROM pg_roles WHERE rolname IN (:g, :l)"), {"g": GROUP, "l": LOGIN}).scalars()
        )
    if LOGIN in found:
        run(
            owner,
            f"SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = '{LOGIN}'",
            f"DROP ROLE {LOGIN}",
        )
    if GROUP in found:
        run(owner, f"DROP OWNED BY {GROUP}", f"DROP ROLE {GROUP}")


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def purge_engine(owner: Engine, test_database: TestDatabase) -> Iterator[Engine]:
    """The reserved purge login with exactly the proposed grants; both roles are removed again."""
    drop_purge_roles(owner)
    password = secrets.token_hex(16)
    attributes = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS INHERIT"
    url = make_url(test_database.url)
    try:
        run(
            owner,
            f"CREATE ROLE {GROUP} NOLOGIN {attributes}",
            f"CREATE ROLE {LOGIN} LOGIN {attributes} PASSWORD '{password}'",
            f"GRANT {GROUP} TO {LOGIN}",
            f'GRANT CONNECT ON DATABASE "{url.database}" TO {GROUP}',
            f"GRANT USAGE ON SCHEMA public TO {GROUP}",
            *(grant_sql(*grant) for grant in PURGE_GRANTS),
        )
        engine = create_engine(
            url.set(username=LOGIN, password=password).render_as_string(hide_password=False), poolclass=NullPool
        )
        try:
            yield engine
        finally:
            engine.dispose()
    finally:
        drop_purge_roles(owner)


@pytest.fixture
def pool() -> Iterator[list[threading.Thread]]:
    threads: list[threading.Thread] = []
    yield threads
    for thread in threads:
        thread.join(15)


def provider(engine: Engine, *, lock_timeout_ms: int = 10_000, session_class: type[Session] = Session) -> PostgresJobPurge:
    return PostgresJobPurge(
        sessionmaker(engine, class_=session_class), lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=15_000
    )


def refused(reason: PurgeRefusal) -> PurgeOutcome:
    return PurgeOutcome.refused(reason)


def seeded(owner: Engine, status: str = "COMPLETED", age: timedelta = OLD_AGE) -> uuid.UUID:
    with owner.begin() as c:
        job_id = make_job(c, status, age if status in ("COMPLETED", "FAILED", "CANCELLED") else timedelta(0))
        add_reference(c, job_id)
    return uuid.UUID(job_id)


def ids_of(owner: Engine, job_id: uuid.UUID) -> tuple[str, str]:
    """(listing_id, worker_id)"""
    with owner.connect() as c:
        row = c.execute(text("SELECT listing_id::text, worker_id::text FROM jobs WHERE id = :j"), {"j": job_id}).one()
    return row[0], row[1]


def expire(c: Connection, job_id: str) -> None:
    c.execute(
        text(
            "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', "
            "started_at = clock_timestamp() - interval '25 days', "
            "terminal_at = clock_timestamp() - interval '24 days' WHERE id = :j"
        ),
        {"j": job_id},
    )


def graph(owner: Engine) -> tuple[RunningJob, str]:
    """An expired Job with every kind of child row this schema lets a test build, and its Inbox id."""
    with owner.begin() as c:
        job = seed_running_job(c)
        candidate = add_candidate(c, job)
        add_reference(c, job.job_id)
        expire(c, job.job_id)
        c.execute(
            text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"),
            {"j": job.job_id},
        )
        c.execute(
            text("UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count - 1 WHERE id = :l"),
            {"l": job.listing_id},
        )
    return job, candidate.inbox_id


def rows_of(owner: Engine, job_id: str) -> dict[str, int]:
    column = {"result_inbox": "bound_job_id"}
    with owner.connect() as c:
        return {
            table: c.execute(
                text(f"SELECT count(*) FROM {table} WHERE {column.get(table, 'job_id')} = :j"), {"j": job_id}
            ).scalar_one()
            for table in ("simulation_references", "execution_attempts", "result_inbox", "allocations")
        }


def set_hold(c: Connection, worker_id: str) -> None:
    """The setter contract of 0013: exclusive Worker lock, then the set-only statement."""
    c.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
    assert c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one_or_none()


def hold_worker(owner: Engine, worker_id: str) -> None:
    with owner.begin() as c:
        set_hold(c, worker_id)


class Pause:
    """Holds the actual provider right after the first statement containing ``fragment``."""

    def __init__(self, fragment: str) -> None:
        self.fragment = fragment
        self.holding = threading.Event()
        self.release = threading.Event()
        self.pid: int | None = None

    def hook(self, connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if self.fragment in " ".join(statement.split()) and not self.holding.is_set():
            self.pid = connection.connection.dbapi_connection.info.backend_pid
            self.holding.set()
            assert self.release.wait(timeout=30), "the paused purge was never released"


@contextmanager
def paused(engine: Engine, fragment: str) -> Iterator[Pause]:
    pause = Pause(fragment)
    event.listen(engine, "after_cursor_execute", pause.hook)
    try:
        yield pause
    finally:
        pause.release.set()
        event.remove(engine, "after_cursor_execute", pause.hook)


@contextmanager
def recorded(engine: Engine) -> Iterator[list[str]]:
    statements: list[str] = []

    def hook(connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        statements.append(" ".join(statement.split()))

    event.listen(engine, "before_cursor_execute", hook)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", hook)


# --- the matrix -------------------------------------------------------------------


def test_the_purge_login_removes_the_whole_graph_with_no_privilege_on_any_child_table(
    owner: Engine, purge_engine: Engine
) -> None:
    job, inbox_id = graph(owner)
    assert all(count == 1 for count in rows_of(owner, job.job_id).values())

    assert provider(purge_engine).purge(uuid.UUID(job.job_id)) == PurgeOutcome.purged()

    assert not job_exists(owner, job.job_id)
    assert all(count == 0 for count in rows_of(owner, job.job_id).values())
    with owner.connect() as c:  # the foreign keys cascade, not only unbind
        assert c.execute(text("SELECT count(*) FROM result_inbox WHERE id = :i"), {"i": inbox_id}).scalar_one() == 0


def test_the_effective_privileges_are_exactly_the_proposed_matrix(owner: Engine, purge_engine: Engine) -> None:
    expected = {
        (privilege, table, column)
        for privilege, table, columns in PURGE_GRANTS
        for column in columns
    }
    assert privileges(owner, LOGIN) == expected
    with owner.connect() as c:
        deletable = set(
            c.execute(
                text(
                    "SELECT c.relname || ':' || p.privilege FROM pg_class c "
                    "CROSS JOIN unnest(ARRAY['DELETE','TRUNCATE','TRIGGER']) AS p(privilege) "
                    "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p','v','m','f') "
                    "AND has_table_privilege(CAST(:r AS name), c.oid, p.privilege)"
                ),
                {"r": LOGIN},
            ).scalars()
        )
    assert deletable == {"jobs:DELETE"}


@pytest.mark.parametrize(
    ("privilege", "table", "column"),
    [(privilege, table, column) for privilege, table, columns in PURGE_GRANTS for column in columns or (None,)],
)
def test_each_granted_column_is_necessary(
    owner: Engine, purge_engine: Engine, privilege: str, table: str, column: str | None
) -> None:
    job, _ = graph(owner)
    run(owner, grant_sql(privilege, table, () if column is None else (column,), verb="REVOKE"))

    assert provider(purge_engine).purge(uuid.UUID(job.job_id)) == PurgeOutcome.unavailable()

    assert job_exists(owner, job.job_id)


@pytest.mark.parametrize(
    ("statement", "sqlstate"),
    [
        ("UPDATE jobs SET id = id WHERE id = :j", "23000"),  # the update guard, not the grant, refuses
        ("UPDATE execution_attempts SET job_id = job_id WHERE job_id = :j", "23000"),
        ("UPDATE jobs SET status = 'QUEUED' WHERE id = :j", "42501"),
        ("SELECT client_id FROM jobs WHERE id = :j", "42501"),
        ("UPDATE workers SET security_hold = false", "42501"),
        ("SELECT count(*) FROM simulation_references", "42501"),
        *((f"DELETE FROM {table}", "42501") for table in CHILD_TABLES),
        ("DELETE FROM gpu_listings", "42501"),
        ("DELETE FROM workers", "42501"),
        ("TRUNCATE jobs", "42501"),
    ],
)
def test_the_purge_login_can_change_nothing_else(
    owner: Engine, purge_engine: Engine, statement: str, sqlstate: str
) -> None:
    job, _ = graph(owner)
    with purge_engine.connect() as c, pytest.raises(DBAPIError) as caught:
        c.execute(text(statement), {"j": job.job_id})
    assert str(caught.value.orig.sqlstate) == sqlstate  # type: ignore[union-attr]


def test_the_listing_lock_column_allows_only_an_update_that_changes_nothing_but_updated_at(
    owner: Engine, purge_engine: Engine
) -> None:
    """The documented residual of the Listing row lock: PostgreSQL has no lock-only privilege."""
    listing_id, _ = ids_of(owner, seeded(owner))
    snapshot = "SELECT to_jsonb(l) - 'updated_at' FROM gpu_listings l WHERE id = :l"
    with owner.connect() as c:
        before = c.execute(text(snapshot), {"l": listing_id}).scalar_one()
    with purge_engine.begin() as c:
        c.execute(text("UPDATE gpu_listings SET id = id WHERE id = :l"), {"l": listing_id})
    with owner.connect() as c:
        assert c.execute(text(snapshot), {"l": listing_id}).scalar_one() == before
    with purge_engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE gpu_listings SET id = gen_random_uuid() WHERE id = :l"), {"l": listing_id})


# --- identity and refusals --------------------------------------------------------


def test_the_provider_refuses_to_run_as_another_login(owner: Engine, manager_engine: Engine) -> None:
    job_id = seeded(owner)
    for engine in (owner, manager_engine):
        assert provider(engine).purge(job_id) == PurgeOutcome.unavailable()
        assert provider(engine).reconcile(job_id) is PurgeState.UNKNOWN
    assert job_exists(owner, str(job_id))


def test_an_unknown_job_is_not_found(owner: Engine, purge_engine: Engine) -> None:
    assert provider(purge_engine).purge(uuid.uuid4()) == PurgeOutcome.not_found()


@pytest.mark.parametrize("status", ["QUEUED", "RUNNING"])
def test_a_job_that_is_not_terminal_is_kept(owner: Engine, purge_engine: Engine, status: str) -> None:
    with owner.begin() as c:
        job_id = seed_running_job(c).job_id if status == "RUNNING" else make_job(c)

    assert provider(purge_engine).purge(uuid.UUID(job_id)) == refused(PurgeRefusal.NOT_TERMINAL)

    assert job_exists(owner, job_id)


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (timedelta(hours=551, minutes=59), refused(PurgeRefusal.NOT_EXPIRED)),
        (timedelta(hours=552, seconds=1), PurgeOutcome.purged()),
    ],
)
@pytest.mark.parametrize("status", ["COMPLETED", "FAILED", "CANCELLED"])
def test_retention_is_552_hours_after_terminal_at(
    owner: Engine, purge_engine: Engine, status: str, age: timedelta, expected: PurgeOutcome
) -> None:
    job_id = seeded(owner, status, age)

    assert provider(purge_engine).purge(job_id) == expected

    assert job_exists(owner, str(job_id)) is (expected != PurgeOutcome.purged())


def test_a_held_worker_keeps_its_job_without_the_delete_being_sent(owner: Engine, purge_engine: Engine) -> None:
    job_id = seeded(owner)
    hold_worker(owner, ids_of(owner, job_id)[1])

    with recorded(purge_engine) as statements:
        assert provider(purge_engine).purge(job_id) == refused(PurgeRefusal.SECURITY_HELD)

    assert not any(s.startswith("DELETE") for s in statements)
    assert job_exists(owner, str(job_id))


@pytest.mark.parametrize("edges", [(), (("CLOSED", "ROLLED_BACK", None),), (("UNRESOLVED", None, "COMMIT_UNKNOWN"),)])
def test_an_unsettled_slot_keeps_the_job(
    owner: Engine, purge_engine: Engine, edges: tuple[tuple[str, str | None, str | None], ...]
) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
        open_slot(c, job, "FALLBACK")
        for state, closed_as, reason in edges:
            move(c, job, state, closed_as=closed_as, reason=reason)
        expire(c, job.job_id)

    assert provider(purge_engine).purge(uuid.UUID(job.job_id)) == refused(PurgeRefusal.SETTLEMENT_HELD)

    assert job_exists(owner, job.job_id)


def test_a_committed_and_closed_slot_does_not_keep_the_job(owner: Engine, purge_engine: Engine) -> None:
    with owner.begin() as c:
        job = seed_running_job(c)
        open_slot(c, job, "FALLBACK")
        move(c, job, "CLOSED", closed_as="COMMITTED")
        expire(c, job.job_id)

    assert provider(purge_engine).purge(uuid.UUID(job.job_id)) == PurgeOutcome.purged()


def test_a_locator_that_changed_before_the_job_lock_keeps_the_job(
    owner: Engine, purge_engine: Engine, pool: list[threading.Thread]
) -> None:
    job_id = seeded(owner)
    elsewhere = seeded(owner)
    listing_id, worker_id = ids_of(owner, elsewhere)
    # The identity columns are immutable for every writer; only a disabled guard lets a test move them.
    run(owner, "ALTER TABLE jobs DISABLE TRIGGER trg_jobs_guard_update")
    with paused(purge_engine, "SELECT listing_id") as pause:
        thread, out = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(thread)
        assert pause.holding.wait(15)
        with owner.begin() as c:
            c.execute(
                text("UPDATE jobs SET listing_id = :l, worker_id = :w WHERE id = :j"),
                {"l": listing_id, "w": worker_id, "j": job_id},
            )
        pause.release.set()
        thread.join(15)

    assert out == [refused(PurgeRefusal.LOCATOR_CHANGED)]
    assert job_exists(owner, str(job_id))


def test_a_hold_written_without_the_lock_is_still_stopped_by_the_delete_guard(
    owner: Engine, purge_engine: Engine, pool: list[threading.Thread]
) -> None:
    job_id = seeded(owner)
    worker_id = ids_of(owner, job_id)[1]
    with paused(purge_engine, "FROM execution_attempts") as pause:
        thread, out = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(thread)
        assert pause.holding.wait(15)
        with owner.begin() as c:  # a writer that breaks the protocol
            assert c.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        pause.release.set()
        thread.join(15)

    assert out == [refused(PurgeRefusal.GUARD_REFUSED)]
    assert job_exists(owner, str(job_id))


def test_a_held_listing_lock_gives_busy_within_the_lock_budget(owner: Engine, purge_engine: Engine) -> None:
    job_id = seeded(owner)
    with owner.connect() as c, c.begin():
        c.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": ids_of(owner, job_id)[0]})
        assert provider(purge_engine, lock_timeout_ms=200).purge(job_id) == PurgeOutcome.busy()
    assert job_exists(owner, str(job_id))


def test_the_locks_and_rechecks_run_in_the_contract_order(owner: Engine, purge_engine: Engine) -> None:
    job_id = seeded(owner)

    with recorded(purge_engine) as statements:
        assert provider(purge_engine).purge(job_id) == PurgeOutcome.purged()

    wanted = (
        "SELECT listing_id",  # unlocked locator
        "pg_advisory_xact_lock_shared",
        "FROM workers",  # the fence, read after the lock
        "FROM gpu_listings",
        "SELECT listing_id, worker_id, status, terminal_at",
        "FROM execution_attempts",
        "DELETE FROM jobs",
    )
    positions = [next(i for i, s in enumerate(statements) if fragment in s) for fragment in wanted]
    assert positions == sorted(positions), statements


# --- commit orders A to D with the actual provider --------------------------------


def test_order_a_a_purge_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner: Engine, purge_engine: Engine, pool: list[threading.Thread]
) -> None:
    job_id = seeded(owner)
    setter = owner.connect()
    setting = setter.begin()
    try:
        set_hold(setter, ids_of(owner, job_id)[1])
        thread, out = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(thread)
        blocked(owner)
        setting.commit()
        thread.join(15)
    finally:
        if setting.is_active:
            setting.rollback()
        setter.close()

    assert out == [refused(PurgeRefusal.SECURITY_HELD)]
    assert job_exists(owner, str(job_id))


def test_order_b_a_purge_holding_the_shared_lock_commits_before_the_setter(
    owner: Engine, purge_engine: Engine, pool: list[threading.Thread]
) -> None:
    job_id = seeded(owner)
    worker_id = ids_of(owner, job_id)[1]
    with paused(purge_engine, "FROM execution_attempts") as pause:
        purge_thread, purged = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(purge_thread)
        assert pause.holding.wait(15)
        setter_thread, held = started(lambda: hold_worker(owner, worker_id))
        pool.append(setter_thread)
        blocked(owner)  # the setter queues on the exclusive lock behind the shared one
        pause.release.set()
        purge_thread.join(15)
        setter_thread.join(15)

    assert purged == [PurgeOutcome.purged()]
    assert held == [None]
    assert not job_exists(owner, str(job_id))
    with owner.connect() as c:
        assert c.execute(text("SELECT security_hold FROM workers WHERE id = :w"), {"w": worker_id}).scalar_one()


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
def test_order_c_a_purge_login_with_an_older_snapshot_cannot_delete(
    owner: Engine, purge_engine: Engine, isolation: str
) -> None:
    job_id = seeded(owner)
    worker_id = ids_of(owner, job_id)[1]
    with purge_engine.connect() as stale:
        stale_tx = stale.begin()
        try:
            stale.exec_driver_sql(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
            assert stale.execute(
                text("SELECT security_hold FROM workers WHERE id = :w"), {"w": worker_id}
            ).scalar_one() is False
            hold_worker(owner, worker_id)
            with pytest.raises(DBAPIError, match="job_delete_needs_read_committed"):
                stale.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job_id})
        finally:
            stale_tx.rollback()
    assert job_exists(owner, str(job_id))


def test_order_d_a_hold_in_progress_on_one_worker_does_not_block_another(owner: Engine, purge_engine: Engine) -> None:
    held_worker = ids_of(owner, seeded(owner))[1]
    job_id = seeded(owner)
    setter = owner.connect()
    setting = setter.begin()
    try:
        set_hold(setter, held_worker)
        assert provider(purge_engine, lock_timeout_ms=2_000).purge(job_id) == PurgeOutcome.purged()
    finally:
        setting.rollback()
        setter.close()
    assert not job_exists(owner, str(job_id))


def test_two_concurrent_purges_delete_once(owner: Engine, purge_engine: Engine, pool: list[threading.Thread]) -> None:
    job_id = seeded(owner)
    with paused(purge_engine, "FROM execution_attempts") as pause:
        first, first_out = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(first)
        assert pause.holding.wait(15)
        second, second_out = started(lambda: provider(purge_engine).purge(job_id))
        pool.append(second)
        blocked(owner)
        pause.release.set()
        first.join(15)
        second.join(15)

    assert first_out == [PurgeOutcome.purged()]
    assert second_out == [PurgeOutcome.not_found()]


# --- unknown COMMIT ---------------------------------------------------------------


def test_a_backend_killed_before_commit_is_reconciled_as_present_and_nothing_is_resent(
    owner: Engine, purge_engine: Engine, pool: list[threading.Thread]
) -> None:
    job_id = seeded(owner)
    purge = provider(purge_engine)
    with recorded(purge_engine) as statements:
        with paused(purge_engine, "DELETE FROM jobs") as pause:
            thread, out = started(lambda: purge.purge(job_id))
            pool.append(thread)
            assert pause.holding.wait(15)
            with owner.begin() as c:
                assert c.execute(text("SELECT pg_terminate_backend(:p, 5000)"), {"p": pause.pid}).scalar_one()
            pause.release.set()
            thread.join(15)

    assert out[0] in (PurgeOutcome.outcome_unknown(), PurgeOutcome.unavailable())
    assert purge.reconcile(job_id) is PurgeState.PRESENT
    assert sum(s.startswith("DELETE") for s in statements) == 1


class _AnswerLost(Session):
    def commit(self) -> None:
        super().commit()
        raise OSError("the answer to COMMIT was lost")


def test_a_lost_commit_answer_is_unknown_and_reconciled_as_absent(owner: Engine, purge_engine: Engine) -> None:
    job_id = seeded(owner)
    with recorded(purge_engine) as statements:
        outcome = provider(purge_engine, session_class=_AnswerLost).purge(job_id)
        assert outcome == PurgeOutcome.outcome_unknown()
        assert provider(purge_engine).reconcile(job_id) is PurgeState.ABSENT

    assert sum(s.startswith("DELETE") for s in statements) == 1
