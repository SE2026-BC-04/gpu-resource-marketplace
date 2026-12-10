"""Native per-checkout cleanup evidence for the unit-of-work reporter (DEC-P2A-DB-OWNERSHIP-01).

Every case runs on a real ``gpm_manager_app`` login and checks the published report against
the pool and the driver connection themselves. The probe table of the unit-of-work tests
stands in for business data; nothing here proves a port, a Phase 2 grant or admission
accounting.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from collections.abc import Callable, Iterator
from threading import Event
from typing import Any

import psycopg
import pytest
from gpu_marketplace.common.database import create_engine as create_runtime_engine
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    Transaction,
    attested_connection,
)
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from test_unit_of_work_postgres import (
    _INSERT,
    _fail,
    _rows,
    _terminate,
    _unit,
    _watch_checkouts,
    native,
    probe_database,
)

__all__ = ["native", "probe_database"]  # imported fixtures

_ENDED = frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED})
CLEAN = UowCleanupReport(CleanupDisposition.CLEAN, _ENDED)
INVALIDATED = UowCleanupReport(CleanupDisposition.INVALIDATED, _ENDED | {CleanupEvidence.PHYSICAL_DISCARD})
_ONE = text("SELECT 1")
_PID = text("SELECT pg_backend_pid()")


@pytest.fixture
def manager(native: dict[str, Any]) -> sessionmaker[Session]:
    return native["gpm_manager_app"]


def _pool(sessions: sessionmaker[Session]) -> Any:
    return sessions.kw["bind"].pool


def _insert(row: int) -> Callable[[Transaction], str]:
    def body(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": row})
        return "intended"

    return body


# -- the checkout ended normally ------------------------------------------------------


@pytest.mark.parametrize("path", ["committed", "abandoned", "read", "statement-failure", "commit-rolled-back"])
def test_a_normal_release_is_attested_clean_and_the_same_connection_returns_to_the_pool(
    manager: sessionmaker[Session], probe_database: Engine, path: str
) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    unit = _unit(manager)

    if path == "committed":
        assert unit.write(_insert(40), report=reports.append) == Committed("intended")
    elif path == "abandoned":
        assert unit.write(lambda _tx: Abandon("noop"), report=reports.append) == Abandoned("noop")
    elif path == "read":
        assert unit.read(lambda tx: tx.execute(_ONE).scalar_one(), report=reports.append) == 1
    elif path == "statement-failure":
        with pytest.raises(DependencyUnavailable) as caught:
            unit.write(lambda tx: tx.execute(text("SELECT 1 / 0")), report=reports.append)
        assert caught.value.sqlstate == "22012"
    else:

        def duplicate(tx: Transaction) -> str:
            tx.execute(_INSERT, {"id": 41})
            tx.execute(_INSERT, {"id": 41})
            return "intended"

        assert unit.write(duplicate, report=reports.append) == CommitRolledBack("23505", "intended")

    assert reports == [CLEAN]
    assert _pool(manager).checkedout() == 0
    returned = seen[-1]
    assert not returned.closed
    unit.read(lambda tx: tx.execute(_ONE).scalar_one())
    assert seen[-1] is returned


def test_a_checkout_is_attested_while_another_one_is_still_outstanding(
    manager: sessionmaker[Session],
) -> None:
    reports: list[UowCleanupReport] = []

    with manager() as other:
        other.execute(_ONE)
        _unit(manager).read(lambda tx: tx.execute(_ONE).scalar_one(), report=reports.append)

        assert _pool(manager).checkedout() == 1  # a global count says nothing about one checkout

    assert reports == [CLEAN]


@pytest.mark.parametrize(
    ("error", "kind"), [(KeyError("caller bug"), KeyError), (KeyboardInterrupt(), KeyboardInterrupt)]
)
def test_an_exception_from_the_body_propagates_unchanged_beside_its_report(
    manager: sessionmaker[Session], probe_database: Engine, error: BaseException, kind: type
) -> None:
    reports: list[UowCleanupReport] = []

    def broken(tx: Transaction) -> None:
        tx.execute(_INSERT, {"id": 42})
        raise error

    with pytest.raises(kind) as caught:
        _unit(manager).write(broken, report=reports.append)

    assert caught.value is error
    assert reports == [CLEAN]
    assert _rows(probe_database) == []


def test_an_interrupt_after_the_durable_commit_keeps_its_outcome_and_reports(
    manager: sessionmaker[Session], probe_database: Engine
) -> None:
    reports: list[UowCleanupReport] = []

    def hooked() -> Session:
        session = manager()

        @event.listens_for(session, "after_commit")
        def interrupt(_session: Session) -> None:
            raise KeyboardInterrupt

        return session

    with pytest.raises(KeyboardInterrupt) as caught:
        _unit(hooked).write(_insert(43), report=reports.append)

    assert isinstance(caught.value.uow_commit, CommitUnknown)  # type: ignore[attr-defined]
    assert reports == [INVALIDATED]  # the Session cannot roll back from here: the connection goes
    assert _rows(probe_database) == [43]
    assert _pool(manager).checkedout() == 0


# -- the checkout ended and the physical connection was discarded ---------------------


def test_a_backend_lost_before_commit_is_invalidated_even_though_cleanup_raised_nothing(
    manager: sessionmaker[Session], probe_database: Engine
) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []

    def lose_the_backend(tx: Transaction) -> None:
        _terminate(probe_database, tx.execute(_PID).scalar_one())
        tx.execute(_ONE)

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(manager).write(lose_the_backend, report=reports.append)

    assert caught.value.uow_cleanup is Cleanup.INVALIDATED
    assert reports == [INVALIDATED]
    assert seen[-1].closed
    assert _pool(manager).checkedout() == 0


def test_a_rollback_fault_on_the_driver_is_invalidated(manager: sessionmaker[Session]) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []

    def break_rollback(_tx: Transaction) -> Abandon[str]:
        seen[-1].rollback = _fail
        return Abandon("noop")

    with pytest.raises((DependencyUnavailable, RuntimeError)):
        _unit(manager).write(break_rollback, report=reports.append)

    assert reports == [INVALIDATED]
    assert seen[-1].closed
    assert _pool(manager).checkedout() == 0


def test_a_reset_fault_swallowed_by_the_pool_is_never_attested_clean(
    manager: sessionmaker[Session],
) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    engine = manager.kw["bind"]
    event.listen(engine, "reset", _fail)
    try:
        assert _unit(manager).read(lambda tx: tx.execute(_ONE).scalar_one(), report=reports.append) == 1
    finally:
        event.remove(engine, "reset", _fail)

    assert reports == [INVALIDATED]
    assert seen[-1].closed


def test_a_null_pool_normal_retirement_is_attested_clean(
    manager: sessionmaker[Session], test_database: Any
) -> None:
    url = manager.kw["bind"].url.render_as_string(hide_password=False)
    engine = create_engine(url, poolclass=NullPool)
    sessions = sessionmaker(engine)
    seen = _watch_checkouts(sessions)
    reports: list[UowCleanupReport] = []
    try:
        assert _unit(sessions).read(lambda tx: tx.execute(_ONE).scalar_one(), report=reports.append) == 1
    finally:
        engine.dispose()

    assert reports == [CLEAN]
    assert seen[-1].closed  # NullPool closes only after the normal check-in returned.


def test_a_normal_queuepool_overflow_retirement_is_not_reported_as_cleanup_failure(
    manager: sessionmaker[Session],
) -> None:
    """A successful check-in may retire its DBAPI connection when the base pool is full."""
    source = manager.kw["bind"]
    engine = create_engine(source.url, pool_size=1, max_overflow=1)
    sessions = sessionmaker(engine)
    base_checkout = engine.connect()
    base_driver = base_checkout.connection.dbapi_connection
    overflow: dict[str, Any] = {}
    events: list[tuple[str, bool]] = []
    operation_started = Event()
    release_operation = Event()

    def checkout(dbapi_connection: Any, record: Any, _proxy: Any) -> None:
        if dbapi_connection is not base_driver:
            overflow["driver"] = dbapi_connection
            overflow["record"] = record

    def checkin(dbapi_connection: Any, _record: Any) -> None:
        if dbapi_connection is overflow.get("driver"):
            events.append(("checkin", bool(dbapi_connection.closed)))

    def close(dbapi_connection: Any, _record: Any) -> None:
        if dbapi_connection is overflow.get("driver"):
            events.append(("close", bool(dbapi_connection.closed)))

    def invalidate(dbapi_connection: Any, _record: Any, *_: Any) -> None:
        if dbapi_connection is overflow.get("driver"):
            events.append(("invalidate", bool(dbapi_connection.closed)))

    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    event.listen(engine, "close", close)
    event.listen(engine, "invalidate", invalidate)
    reports: list[UowCleanupReport] = []
    try:
        def operation(tx: Transaction) -> int:
            result = tx.execute(_ONE).scalar_one()
            operation_started.set()
            assert release_operation.wait(timeout=5)
            return result

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_unit(sessions).write, operation, report=reports.append)
            assert operation_started.wait(timeout=5)
            # Return the base checkout first. The queued pool is now full when the overflow
            # record checks in, forcing QueuePool's normal overflow retirement path.
            base_checkout.close()
            release_operation.set()
            result = future.result(timeout=10)

        assert events == [("checkin", False), ("close", False)]
        assert overflow["driver"].closed
        assert overflow["record"].dbapi_connection is None
        assert overflow["record"].in_use is False
        assert engine.pool.checkedout() == 0
        assert type(result) is Committed and result.value == 1
        assert result.cleanup is Cleanup.CLEAN
        assert reports == [CLEAN], f"reports={reports!r}; result_cleanup={result.cleanup!r}"
    finally:
        release_operation.set()
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)
        event.remove(engine, "close", close)
        event.remove(engine, "invalidate", invalidate)
        base_checkout.close()
        engine.dispose()


# -- release cannot be shown ----------------------------------------------------------


def _unresolved(reports: list[UowCleanupReport]) -> frozenset[CleanupEvidence]:
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
    return reports[0].evidence


def test_a_driver_that_cannot_be_closed_is_unresolved(manager: sessionmaker[Session]) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    originals: list[Any] = []

    def break_rollback_and_close(_tx: Transaction) -> Abandon[str]:
        originals.append(seen[-1].close)
        seen[-1].rollback = _fail
        seen[-1].close = _fail
        return Abandon("noop")

    try:
        with pytest.raises((DependencyUnavailable, RuntimeError)):
            _unit(manager).write(break_rollback_and_close, report=reports.append)

        assert CleanupEvidence.PHYSICAL_DISCARD not in _unresolved(reports)
        assert not seen[-1].closed
    finally:
        for close in originals:
            close()


def test_a_discard_the_pool_swallowed_while_the_driver_stayed_open_is_unresolved(
    manager: sessionmaker[Session],
) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    originals: list[Any] = []
    engine = manager.kw["bind"]

    def keep_the_driver_open(tx: Transaction) -> int:
        originals.append(seen[-1].close)
        seen[-1].close = _fail
        return tx.execute(_ONE).scalar_one()

    event.listen(engine, "reset", _fail)
    try:
        assert _unit(manager).read(keep_the_driver_open, report=reports.append) == 1

        assert CleanupEvidence.PHYSICAL_DISCARD not in _unresolved(reports)
        assert not seen[-1].closed
    finally:
        event.remove(engine, "reset", _fail)
        for close in originals:
            close()


def test_a_discard_whose_pool_checkin_failed_is_unresolved_although_the_driver_is_closed(
    manager: sessionmaker[Session],
) -> None:
    """The slot never returns to the pool: closed driver and invalid checkout prove nothing."""
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    engine = manager.kw["bind"]

    def break_rollback(_tx: Transaction) -> Abandon[str]:
        seen[-1].rollback = _fail
        return Abandon("noop")

    event.listen(engine, "checkin", _fail)
    try:
        with pytest.raises((DependencyUnavailable, RuntimeError)) as caught:
            _unit(manager).write(break_rollback, report=reports.append)
    finally:
        event.remove(engine, "checkin", _fail)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[union-attr]
    assert CleanupEvidence.CHECKOUT_ENDED not in _unresolved(reports)
    assert seen[-1].closed
    assert _pool(manager).checkedout() == 1


@pytest.mark.parametrize("path", ["abandon", "read", "statement-failure", "attested"])
def test_a_pool_checkin_fault_on_a_path_without_commit_is_unresolved(
    manager: sessionmaker[Session], path: str
) -> None:
    reports: list[UowCleanupReport] = []
    engine = manager.kw["bind"]
    unit = _unit(manager)
    event.listen(engine, "checkin", _fail)
    try:
        with pytest.raises((DependencyUnavailable, RuntimeError)) as caught:
            if path == "read":
                unit.read(lambda tx: tx.execute(_ONE).scalar_one(), report=reports.append)
            elif path == "abandon":
                unit.write(lambda _tx: Abandon("noop"), report=reports.append)
            elif path == "statement-failure":
                unit.write(lambda tx: tx.execute(text("SELECT 1 / 0")), report=reports.append)
            else:
                attested_connection(
                    lambda: None,
                    engine.connect,
                    lambda connection, _none: connection.execute(_ONE).scalar_one(),
                    report=reports.append,
                )
    finally:
        event.remove(engine, "checkin", _fail)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[union-attr]
    assert CleanupEvidence.CHECKOUT_ENDED not in _unresolved(reports)
    assert _pool(manager).checkedout() == 1


def test_a_checkin_fault_after_a_durable_commit_stays_durable_and_unresolved(
    manager: sessionmaker[Session], probe_database: Engine
) -> None:
    reports: list[UowCleanupReport] = []
    engine = manager.kw["bind"]
    event.listen(engine, "checkin", _fail)
    try:
        result = _unit(manager).write(_insert(44), report=reports.append)
    finally:
        event.remove(engine, "checkin", _fail)

    assert isinstance(result, CommitUnknown) and result.cleanup is Cleanup.UNRESOLVED
    assert CleanupEvidence.CHECKOUT_ENDED not in _unresolved(reports)
    assert _rows(probe_database) == [44]


@pytest.mark.parametrize(
    ("when", "durable", "expected"),
    [("fault-after", [45], CLEAN), ("backend-lost", [], INVALIDATED)],
)
def test_a_fault_at_the_driver_commit_is_attested_from_the_checkout_not_the_outcome(
    manager: sessionmaker[Session],
    probe_database: Engine,
    when: str,
    durable: list[int],
    expected: UowCleanupReport,
) -> None:
    seen = _watch_checkouts(manager)
    reports: list[UowCleanupReport] = []
    patched: list[Any] = []

    def body(tx: Transaction) -> str:
        tx.execute(_INSERT, {"id": 45})
        pid = tx.execute(_PID).scalar_one()
        driver, commit = seen[-1], seen[-1].commit

        def faulty() -> None:
            if when == "backend-lost":
                _terminate(probe_database, pid)
                commit()
            commit()
            raise psycopg.OperationalError("acknowledgement lost")

        driver.commit = faulty
        patched.append((driver, commit))
        return "intended"

    try:
        result = _unit(manager).write(body, report=reports.append)
    finally:
        for driver, commit in patched:
            driver.commit = commit

    assert isinstance(result, CommitUnknown)
    assert reports == [expected]
    assert _rows(probe_database) == durable


# -- ownership that cannot be excluded ------------------------------------------------


def test_a_refused_identity_still_attests_the_checkout_it_acquired(probe_database: Engine) -> None:
    owner = create_engine(probe_database.url.render_as_string(hide_password=False))
    reports: list[UowCleanupReport] = []
    try:
        with pytest.raises(DependencyUnavailable):
            _unit(sessionmaker(owner)).write(_insert(46), report=reports.append)

        assert reports == [CLEAN]
        assert owner.pool.checkedout() == 0
    finally:
        owner.dispose()


@pytest.mark.parametrize("problem", ["foreign-session", "factory-raises", "connection-refused", "pool-exhausted"])
def test_an_acquisition_without_a_held_checkout_is_unresolved(
    manager: sessionmaker[Session], test_database: Any, problem: str
) -> None:
    reports: list[UowCleanupReport] = []
    url = manager.kw["bind"].url
    body = _insert(47)

    if problem == "foreign-session":
        with manager() as shared:
            shared.execute(_ONE)
            with pytest.raises(DependencyUnavailable):
                _unit(lambda: shared).write(body, report=reports.append)
            assert shared.in_transaction()
    elif problem == "factory-raises":
        with pytest.raises(RuntimeError):
            _unit(_fail).write(body, report=reports.append)
    elif problem == "connection-refused":
        engine = create_engine(
            make_url(url).set(password="not-the-password").render_as_string(hide_password=False)
        )
        try:
            with pytest.raises(DependencyUnavailable):
                _unit(sessionmaker(engine)).write(body, report=reports.append)
        finally:
            engine.dispose()
    else:
        engine = create_engine(url.render_as_string(hide_password=False), pool_size=1, max_overflow=0, pool_timeout=0.2)
        try:
            with engine.connect():
                with pytest.raises(DependencyUnavailable):
                    _unit(sessionmaker(engine)).write(body, report=reports.append)
        finally:
            engine.dispose()

    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
    assert CleanupEvidence.NO_ACQUISITION not in reports[0].evidence


# -- record reuse and interleaved checkouts (CR-05) -----------------------------------


@pytest.fixture
def single(manager: sessionmaker[Session]) -> Iterator[sessionmaker[Session]]:
    """A pool of exactly one record, so every checkout reuses it."""
    url = manager.kw["bind"].url.render_as_string(hide_password=False)
    engine = create_engine(url, pool_size=1, max_overflow=0, pool_timeout=2)
    try:
        yield sessionmaker(engine)
    finally:
        engine.dispose()


def _select_one(tx: Transaction) -> int:
    return tx.execute(_ONE).scalar_one()


def test_every_checkout_of_a_reused_record_is_attested_from_its_own_return(
    single: sessionmaker[Session],
) -> None:
    seen = _watch_checkouts(single)
    reports: list[UowCleanupReport] = []
    unit = _unit(single)

    for _round in range(3):
        unit.read(_select_one, report=reports.append)
        unit.read(_select_one)
        with single.kw["bind"].connect() as connection:
            connection.execute(_ONE)

    assert reports == [CLEAN] * 3
    assert len({id(driver) for driver in seen}) == 1
    assert _pool(single).checkedout() == 0


@pytest.mark.parametrize("inner_is_managed", [False, True])
def test_interleaved_checkouts_do_not_share_evidence(
    manager: sessionmaker[Session], inner_is_managed: bool
) -> None:
    outer: list[UowCleanupReport] = []
    inner: list[UowCleanupReport] = []
    unit = _unit(manager)

    def around_another(tx: Transaction) -> int:
        unit.read(_select_one, report=inner.append if inner_is_managed else None)
        return _select_one(tx)

    assert unit.read(around_another, report=outer.append) == 1
    assert outer == [CLEAN]
    assert inner == ([CLEAN] if inner_is_managed else [])


@pytest.mark.parametrize("path", ["write", "abandon", "read"])
@pytest.mark.parametrize("later_is_managed", [False, True])
def test_a_later_checkout_never_proves_an_earlier_failed_return(
    single: sessionmaker[Session], probe_database: Engine, later_is_managed: bool, path: str
) -> None:
    """The pool takes the record back and then fails; the record is reused before the report."""
    seen = _watch_checkouts(single)
    pool = _pool(single)
    give_back = pool._do_return_conn
    earlier: list[UowCleanupReport] = []
    later: list[UowCleanupReport] = []
    failed: list[int] = []

    def fail_after_the_next_checkout(record: Any) -> None:
        give_back(record)
        if failed:
            return
        failed.append(1)
        _unit(single).read(_select_one, report=later.append if later_is_managed else None)
        raise RuntimeError("injected pool fault")

    unit = _unit(single)
    pool._do_return_conn = fail_after_the_next_checkout
    try:
        if path == "write":
            assert isinstance(unit.write(_insert(48), report=earlier.append), CommitUnknown)
        else:
            with pytest.raises((DependencyUnavailable, RuntimeError)):
                if path == "read":
                    unit.read(_select_one, report=earlier.append)
                else:
                    unit.write(lambda _tx: Abandon("noop"), report=earlier.append)
    finally:
        del pool._do_return_conn

    assert _rows(probe_database) == ([48] if path == "write" else [])
    assert len(seen) == 2 and seen[0] is seen[1]
    assert CleanupEvidence.CHECKOUT_ENDED not in _unresolved(earlier)
    assert later == ([CLEAN] if later_is_managed else [])


def test_a_leaked_record_leaves_the_next_checkout_its_own_evidence(
    manager: sessionmaker[Session],
) -> None:
    seen = _watch_checkouts(manager)
    first: list[UowCleanupReport] = []
    second: list[UowCleanupReport] = []
    engine = manager.kw["bind"]
    unit = _unit(manager)
    event.listen(engine, "checkin", _fail)
    try:
        with pytest.raises((DependencyUnavailable, RuntimeError)):
            unit.read(_select_one, report=first.append)
    finally:
        event.remove(engine, "checkin", _fail)

    unit.read(_select_one, report=second.append)

    assert CleanupEvidence.CHECKOUT_ENDED not in _unresolved(first)
    assert second == [CLEAN]
    assert seen[-1] is not seen[0]
    assert _pool(manager).checkedout() == 1


def test_a_connection_replaced_by_the_runtime_pool_pre_ping_is_attested_from_the_new_checkout(
    manager: sessionmaker[Session], probe_database: Engine
) -> None:
    """The runtime engine pings on checkout, so a record can change its driver between calls."""
    engine = create_runtime_engine(manager.kw["bind"].url.render_as_string(hide_password=False))
    sessions = sessionmaker(engine)
    seen = _watch_checkouts(sessions)
    reports: list[UowCleanupReport] = []
    unit = _unit(sessions)
    try:
        pid = unit.read(lambda tx: tx.execute(_PID).scalar_one(), report=reports.append)
        _terminate(probe_database, pid)
        replaced = unit.read(lambda tx: tx.execute(_PID).scalar_one(), report=reports.append)

        assert replaced != pid
        assert reports == [CLEAN, CLEAN]
        assert seen[0].closed and not seen[-1].closed
        assert engine.pool.checkedout() == 0
    finally:
        engine.dispose()
