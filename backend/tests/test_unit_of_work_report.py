"""Database-free tests for the unit-of-work cleanup reporter (DEC-P2A-DB-OWNERSHIP-01).

Publication, the one-shot sink and fail-closed attestation are checked deterministically on a
fake Session; native per-checkout evidence is in ``test_unit_of_work_report_postgres.py``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
import sqlalchemy
from sqlalchemy import create_engine
from sqlalchemy.pool import QueuePool

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    _Held,
    _Ownership,
    _attest,
    _observe_return,
    TransactionOwnershipLost,
    attested_connection,
)
from test_unit_of_work import (
    _body,
    _commit_error,
    _db_error,
    _FakeConnection,
    _FakeProxy,
    _FakeSession,
    _unit,
)

_ENDED = frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED})
CLEAN = UowCleanupReport(CleanupDisposition.CLEAN, _ENDED)
INVALIDATED = UowCleanupReport(CleanupDisposition.INVALIDATED, _ENDED | {CleanupEvidence.PHYSICAL_DISCARD})
NOTHING = UowCleanupReport(CleanupDisposition.NO_OWNERSHIP_ACQUIRED, frozenset({CleanupEvidence.NO_ACQUISITION}))


class _Record:
    """A fake pool record: ``checkin`` returning normally is the pool taking the checkout back."""

    class _CheckoutRef:
        def __init__(self, checkout: Any) -> None:
            self.checkout = checkout

        def __call__(self) -> Any:
            return self.checkout

    def __init__(self, driver: Any, checkout: Any) -> None:
        self.dbapi_connection = driver
        self.in_use = True
        self.fairy_ref = self._CheckoutRef(checkout)
        self.fault: BaseException | None = None
        self.invalidated = False

    def checkin(self) -> None:
        self.in_use = False
        self.fairy_ref = None
        if self.fault is not None:
            raise self.fault

    def checkout(self) -> None:
        self.in_use = True
        self.fairy_ref = self._CheckoutRef(object())

    def invalidate(self) -> None:
        self.invalidated = True


class _PooledConnection(_FakeConnection):
    """A fake checkout that ends the way a pool fairy does: it drops its pool record."""

    def __init__(self, session: _FakeSession) -> None:
        super().__init__(session)
        proxy = self.connection
        proxy._connection_record = _Record(proxy.dbapi_connection, proxy)  # type: ignore[attr-defined]

    def end(self) -> None:
        self.closed = True
        self._give_back()

    def invalidate(self) -> None:
        super().invalidate()
        self._give_back()

    def _give_back(self) -> None:
        record = self.connection._connection_record  # type: ignore[attr-defined]
        if record is not None:
            if record.in_use:
                record.checkin()
            self.connection._connection_record = None  # type: ignore[attr-defined]


class _PooledSession(_FakeSession):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.held: _PooledConnection = _PooledConnection(self)

    def commit(self) -> None:
        self._step("commit")
        self.held.end()

    def rollback(self) -> None:
        self._step("rollback")
        self.held.end()

    def close(self) -> None:
        self._step("close")
        self.held.end()  # like a real proxy, a later close forgets a record already checked in


def _run(session: _FakeSession, path: str, reports: list[UowCleanupReport], work: Any = _body) -> Any:
    unit = _unit(session)
    if path == "read":
        return unit.read(work, report=reports.append)
    if path == "abandon":
        return unit.write(lambda _transaction: Abandon("noop"), report=reports.append)
    return unit.write(work, report=reports.append)


@pytest.mark.parametrize(
    ("path", "expected"),
    [("write", Committed("outcome")), ("abandon", Abandoned("noop")), ("read", "outcome")],
)
def test_every_successful_path_publishes_one_clean_report_and_keeps_its_result(
    path: str, expected: Any
) -> None:
    reports: list[UowCleanupReport] = []

    assert _run(_PooledSession(), path, reports) == expected
    assert reports == [CLEAN]


def test_the_report_is_published_only_after_the_release() -> None:
    session = _PooledSession()
    seen: list[list[str]] = []

    _unit(session).write(_body, report=lambda _report: seen.append(list(session.calls)))

    assert seen == [["connection", "body", "commit", "close"]]


def test_without_a_sink_the_results_are_unchanged() -> None:
    assert _unit(_PooledSession()).write(_body) == Committed("outcome")
    assert _unit(_PooledSession()).read(_body) == "outcome"


@pytest.mark.parametrize(
    ("errors", "kind"),
    [
        ({"body": _db_error("23505")}, DependencyUnavailable),
        ({"body": KeyError("caller bug")}, KeyError),
        ({"body": KeyboardInterrupt()}, KeyboardInterrupt),
        ({"body": SystemExit(3)}, SystemExit),
        ({"commit": KeyboardInterrupt()}, KeyboardInterrupt),
        ({"ownership": _db_error("08006")}, DependencyUnavailable),
    ],
    ids=["statement", "bug", "interrupt", "exit", "commit-interrupt", "ownership-check"],
)
def test_every_exception_path_publishes_once_and_keeps_the_exception(
    errors: dict[str, Any], kind: type[BaseException]
) -> None:
    reports: list[UowCleanupReport] = []

    with pytest.raises(kind):
        _run(_PooledSession(errors=errors), "write", reports)

    assert reports == [CLEAN]


def test_a_lost_transaction_ownership_is_reported_without_changing_the_error() -> None:
    session = _PooledSession()
    session.ownership_lost = True
    reports: list[UowCleanupReport] = []

    with pytest.raises(TransactionOwnershipLost):
        _run(session, "write", reports)

    assert reports == [CLEAN]


def test_a_failed_rollback_with_proven_discard_is_invalidated() -> None:
    reports: list[UowCleanupReport] = []
    session = _PooledSession(errors={"commit": _commit_error("40003"), "rollback": _db_error("08006")})

    result = _run(session, "write", reports)

    assert result == CommitUnknown("40003", "outcome", Cleanup.INVALIDATED)
    assert reports == [INVALIDATED]


@pytest.mark.parametrize(
    "errors",
    [
        {"connection": _db_error("08006")},
        {"body": _db_error("23505"), "close": _db_error("08006")},
        {"body": _db_error("23505"), "rollback": _db_error("08006"), "invalidate": OSError("x")},
    ],
    ids=["checkout-failed", "session-not-closed", "invalidation-failed"],
)
def test_missing_evidence_is_unresolved(errors: dict[str, BaseException]) -> None:
    reports: list[UowCleanupReport] = []

    with pytest.raises(DependencyUnavailable):
        _run(_PooledSession(errors=errors), "write", reports)

    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
    assert CleanupEvidence.NO_ACQUISITION not in reports[0].evidence


def test_an_unresolved_internal_cleanup_is_never_upgraded() -> None:
    """Facts that look released do not outweigh a release the unit of work could not show."""
    session = _PooledSession(errors={"body": _db_error("23505"), "rollback": _db_error("08006"), "invalidate": OSError("x")})
    reports: list[UowCleanupReport] = []

    with pytest.raises(DependencyUnavailable) as caught:
        _run(session, "write", reports)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED
    assert reports[0].disposition is CleanupDisposition.UNRESOLVED


def test_a_proxy_that_forgot_its_record_without_a_finished_checkin_is_unresolved() -> None:
    """The pool failed while taking the checkout back; later steps find nothing left to do."""
    session = _PooledSession()
    session.held.connection._connection_record.fault = _db_error("08006")  # type: ignore[attr-defined]
    reports: list[UowCleanupReport] = []

    with pytest.raises(DependencyUnavailable):
        _run(session, "abandon", reports)

    assert session.held.connection._connection_record is None  # type: ignore[attr-defined]
    assert reports[0].disposition is CleanupDisposition.UNRESOLVED
    assert CleanupEvidence.CHECKOUT_ENDED not in reports[0].evidence


def test_a_checkout_without_a_pool_record_cannot_be_attested() -> None:
    reports: list[UowCleanupReport] = []

    assert _run(_FakeSession(), "write", reports) == Committed("outcome", Cleanup.UNRESOLVED)
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]


@pytest.mark.parametrize("problem", ["foreign", "factory-raises", "factory-interrupted"])
def test_a_foreign_session_or_a_failed_factory_never_proves_no_ownership(problem: str) -> None:
    session = _PooledSession()
    session.active = True
    reports: list[UowCleanupReport] = []
    boom: BaseException = KeyboardInterrupt() if problem == "factory-interrupted" else RuntimeError("factory")

    def failing() -> Any:
        raise boom

    unit = _unit(session)
    if problem != "foreign":
        unit._sessions = failing
    with pytest.raises(DependencyUnavailable if problem == "foreign" else type(boom)):
        unit.write(_body, report=reports.append)

    assert [(report.disposition, report.evidence) for report in reports] == [
        (CleanupDisposition.UNRESOLVED, frozenset())
    ]


@pytest.mark.parametrize("method", ["read", "write"])
def test_a_managed_call_refused_before_the_factory_acquired_nothing(method: str) -> None:
    session = _PooledSession()
    asked: list[int] = []
    reports: list[UowCleanupReport] = []
    unit = _unit(session)
    unit._sessions = lambda: asked.append(1) or session  # type: ignore[assignment]

    with pytest.raises(TypeError, match="callable"):
        getattr(unit, method)(None, report=reports.append)

    assert asked == []
    assert reports == [NOTHING]


def test_forged_exception_attributes_do_not_reach_the_report() -> None:
    forged = KeyError("caller bug")
    forged.uow_cleanup = Cleanup.CLEAN  # type: ignore[attr-defined]
    reports: list[UowCleanupReport] = []
    session = _PooledSession(errors={"body": forged, "rollback": _db_error("08006"), "close": _db_error("08006")})

    with pytest.raises(KeyError):
        _run(session, "write", reports)

    assert reports[0].disposition is CleanupDisposition.UNRESOLVED


# -- a sink that fails ----------------------------------------------------------------


def _sink(error: BaseException, calls: list[UowCleanupReport]) -> Any:
    def publish(report: UowCleanupReport) -> None:
        calls.append(report)
        raise error

    return publish


@pytest.mark.parametrize("path", ["write", "read"])
def test_a_publication_fault_never_replaces_the_result(path: str, caplog: pytest.LogCaptureFixture) -> None:
    calls: list[UowCleanupReport] = []
    unit = _unit(_PooledSession())

    result = getattr(unit, path)(_body, report=_sink(RuntimeError("hunter2-sink"), calls))

    assert result == (Committed("outcome") if path == "write" else "outcome")
    assert len(calls) == 1
    assert "uow_report_publish_failed" in caplog.text
    assert "hunter2-sink" not in caplog.text


@pytest.mark.parametrize("primary", [KeyError("caller bug"), KeyboardInterrupt()], ids=["bug", "interrupt"])
def test_a_publication_fault_never_replaces_the_exception_in_flight(primary: BaseException) -> None:
    calls: list[UowCleanupReport] = []
    unit = _unit(_PooledSession(errors={"body": primary}))

    with pytest.raises(type(primary)) as caught:
        unit.write(_body, report=_sink(RuntimeError("sink"), calls))

    assert caught.value is primary
    assert len(calls) == 1


def test_an_interrupt_during_publication_keeps_the_durable_outcome() -> None:
    calls: list[UowCleanupReport] = []

    with pytest.raises(KeyboardInterrupt) as caught:
        _unit(_PooledSession()).write(_body, report=_sink(KeyboardInterrupt(), calls))

    assert caught.value.uow_commit == Committed("outcome")  # type: ignore[attr-defined]
    assert len(calls) == 1


def test_an_interrupt_during_publication_carries_the_ordinary_error_in_flight() -> None:
    calls: list[UowCleanupReport] = []
    primary = KeyError("caller bug")
    unit = _unit(_PooledSession(errors={"body": primary}))

    with pytest.raises(KeyboardInterrupt) as caught:
        unit.write(_body, report=_sink(KeyboardInterrupt(), calls))

    assert caught.value.uow_primary is primary  # type: ignore[attr-defined]
    assert len(calls) == 1


def test_a_process_control_exception_in_flight_wins_over_one_from_publication() -> None:
    primary = SystemExit(3)
    unit = _unit(_PooledSession(errors={"body": primary}))

    with pytest.raises(SystemExit) as caught:
        unit.write(_body, report=_sink(KeyboardInterrupt(), []))

    assert caught.value is primary


# -- the check-in observation relies on pool internals (CR-05) ------------------------


def test_the_check_in_observation_is_verified_for_the_locked_sqlalchemy_only() -> None:
    """After an upgrade of SQLAlchemy, its pool or dialect, re-run the native report tests."""
    assert sqlalchemy.__version__ == "2.1.5"


def test_a_later_check_in_of_the_record_never_proves_an_earlier_failed_return() -> None:
    class ReusedSession(_PooledSession):
        def rollback(self) -> None:
            record = self.held.connection._connection_record  # type: ignore[attr-defined]
            record.checkout()
            record.fault = None
            record.checkin()  # a later checkout of the record, returned normally
            super().rollback()

    session = ReusedSession()
    session.held.connection._connection_record.fault = _db_error("08006")  # type: ignore[attr-defined]
    reports: list[UowCleanupReport] = []

    assert isinstance(_run(session, "write", reports), CommitUnknown)
    assert reports[0].disposition is CleanupDisposition.UNRESOLVED
    assert CleanupEvidence.CHECKOUT_ENDED not in reports[0].evidence


def test_later_checkout_invalidation_cannot_contaminate_an_earlier_report() -> None:
    class ReusedSession(_PooledSession):
        def __init__(self) -> None:
            super().__init__()
            self.reused_record = self.held.connection._connection_record  # type: ignore[attr-defined]
            self.reused_driver = self.held.connection.dbapi_connection

        def close(self) -> None:
            super().close()
            # Reuse the record after this UoW's check-in, then invalidate only that later
            # checkout before the earlier operation reaches _attest().
            self.reused_record.checkout()
            self.reused_record.invalidate()
            self.reused_driver.closed = True

    session = ReusedSession()
    reports: list[UowCleanupReport] = []

    result = _run(session, "write", reports)

    assert session.reused_record.invalidated
    assert result.cleanup is Cleanup.CLEAN
    assert reports == [CLEAN]


def test_real_queuepool_reuse_attributes_invalidation_to_the_later_checkout() -> None:
    class TrackingSQLiteConnection(sqlite3.Connection):
        @property
        def closed(self) -> bool:
            try:
                self.execute("SELECT 1")
            except sqlite3.ProgrammingError:
                return True
            return False

    class ReentrantQueuePool(QueuePool):
        after_return: Any = None

        def _return_conn(self, record: Any) -> None:
            super()._return_conn(record)
            callback, self.after_return = self.after_return, None
            if callback is not None:
                callback(record)

    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(":memory:", factory=TrackingSQLiteConnection),
        poolclass=ReentrantQueuePool,
        pool_size=1,
        max_overflow=0,
    )
    first = engine.connect()
    checkout = first.connection
    record = checkout._connection_record
    driver = checkout.dbapi_connection
    held = _Held(first, checkout, driver)
    owned = _Ownership(factory_entered=True, held=held)
    _observe_return(held)

    def invalidate_reused_checkout(returned_record: Any) -> None:
        assert returned_record is record
        with engine.connect() as later:
            assert later.connection._connection_record is record
            later.invalidate()

    engine.pool.after_return = invalidate_reused_checkout
    try:
        first.close()
        held.session_closed = True
        held.release = Cleanup.CLEAN

        assert record.dbapi_connection is None
        assert driver.closed
        assert held.returned == [True]
        assert held.invalidated == []
        assert _attest(owned) == CLEAN
    finally:
        first.close()
        engine.dispose()


class _ClosedToWrappers:
    __slots__ = ("dbapi_connection", "in_use")

    def __init__(self, driver: Any) -> None:
        self.dbapi_connection = driver
        self.in_use = True

    def checkin(self) -> None:
        self.in_use = False


class _WithoutUseFlag(_Record):
    def __init__(self, driver: Any) -> None:
        self.dbapi_connection = driver

    def checkin(self) -> None:
        pass


class _WithoutConnection(_Record):
    def __init__(self, driver: Any) -> None:
        self.in_use = True
        self.fault = None


class _OddRecordSession(_PooledSession):
    """A pooled session whose record has a shape the observation does not know."""

    def __init__(self, shape: type) -> None:
        super().__init__()
        proxy = self.held.connection
        proxy._connection_record = shape(proxy.dbapi_connection)  # type: ignore[attr-defined]

    def commit(self) -> None:
        self._step("commit")
        self.held.closed = True
        self.held.connection._connection_record.checkin()  # type: ignore[attr-defined]
        self.held.connection._connection_record = None  # type: ignore[attr-defined]

    def close(self) -> None:
        self._step("close")
        self.held.closed = True


@pytest.mark.parametrize("shape", [_ClosedToWrappers, _WithoutUseFlag, _WithoutConnection])
def test_unknown_pool_internals_are_unresolved_and_leave_the_outcome_alone(shape: type) -> None:
    reports: list[UowCleanupReport] = []

    assert _run(_OddRecordSession(shape), "write", reports) == Committed("outcome", Cleanup.UNRESOLVED)
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]


class _HostileProxy(_FakeProxy):
    @property
    def _connection_record(self) -> Any:
        raise RuntimeError("internals changed")


def _hostile_session() -> _FakeSession:
    session = _FakeSession()
    session.held.connection.__class__ = _HostileProxy
    return session


def test_pool_internals_that_raise_never_change_an_outcome_only_a_managed_cleanup_value() -> None:
    reports: list[UowCleanupReport] = []

    assert _unit(_hostile_session()).write(_body) == Committed("outcome")
    assert _run(_hostile_session(), "write", reports) == Committed("outcome", Cleanup.UNRESOLVED)
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]


# -- the cleanup value never outruns the report (DEC-P2C-FENCE-G1-CLOSEOUT-08 D01) -----


def _failing_checkin(**kwargs: Any) -> _PooledSession:
    session = _PooledSession(**kwargs)
    session.held.connection._connection_record.fault = _db_error("08006")  # type: ignore[attr-defined]
    return session


@pytest.mark.parametrize(
    ("path", "errors", "kind"),
    [
        ("read", {}, DependencyUnavailable),
        ("abandon", {}, DependencyUnavailable),
        ("write", {"body": _db_error("23505")}, DependencyUnavailable),
        ("write", {"body": KeyError("caller bug")}, KeyError),
        ("write", {"body": KeyboardInterrupt()}, KeyboardInterrupt),
        # A discard that then closes everything: only the check-in itself is missing.
        ("write", {"body": _db_error("23505"), "rollback": _db_error("08006")}, DependencyUnavailable),
        ("write", {"body": KeyError("caller bug"), "rollback": _db_error("08006")}, KeyError),
        ("read", {"rollback": _db_error("08006")}, DependencyUnavailable),
    ],
    ids=["read", "abandon", "statement", "bug", "interrupt", "discarded-statement", "discarded-bug", "discarded-read"],
)
def test_an_exception_beside_an_unfinished_check_in_carries_unresolved(
    path: str, errors: dict[str, BaseException], kind: type[BaseException]
) -> None:
    reports: list[UowCleanupReport] = []

    with pytest.raises(kind) as caught:
        _run(_failing_checkin(errors=errors), path, reports)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
    if "body" in errors and kind is not DependencyUnavailable:
        assert caught.value is errors["body"]


@pytest.mark.parametrize(
    ("commit_error", "expected"),
    [
        (None, CommitUnknown("08006", "outcome", Cleanup.UNRESOLVED)),
        (_commit_error("40003"), CommitUnknown("40003", "outcome", Cleanup.UNRESOLVED)),
        (_commit_error("40001"), CommitRolledBack("40001", "outcome", Cleanup.UNRESOLVED)),
    ],
    ids=["check-in-during-commit", "unknown", "rolled-back"],
)
def test_a_result_beside_an_unfinished_check_in_keeps_its_kind_and_says_unresolved(
    commit_error: Exception | None, expected: Any
) -> None:
    session = _failing_checkin(errors={} if commit_error is None else {"commit": commit_error})
    reports: list[UowCleanupReport] = []

    result = _run(session, "write", reports)

    if commit_error is None:
        assert type(result) is CommitUnknown and result.cleanup is Cleanup.UNRESOLVED
    else:
        assert result == expected
    assert session.calls.count("commit") == 1
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]


def test_a_commit_interrupt_beside_an_unfinished_check_in_carries_unresolved_on_both() -> None:
    boom = KeyboardInterrupt()
    session = _failing_checkin(errors={"commit": boom})
    reports: list[UowCleanupReport] = []

    with pytest.raises(KeyboardInterrupt) as caught:
        _run(session, "write", reports)

    assert caught.value is boom
    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    assert caught.value.uow_commit == CommitUnknown(None, "outcome", Cleanup.UNRESOLVED)  # type: ignore[attr-defined]
    assert len(reports) == 1


@pytest.mark.parametrize("problem", ["foreign", "factory-raises", "factory-interrupted", "checkout-failed"])
def test_an_acquisition_that_cannot_be_attested_never_reads_clean(problem: str) -> None:
    session = _PooledSession(errors={"connection": _db_error("08006")} if problem == "checkout-failed" else {})
    session.active = problem == "foreign"
    boom: BaseException = KeyboardInterrupt() if problem == "factory-interrupted" else RuntimeError("factory")

    def failing() -> Any:
        raise boom

    unit = _unit(session)
    if problem.startswith("factory"):
        unit._sessions = failing

    with pytest.raises(type(boom) if problem.startswith("factory") else DependencyUnavailable) as caught:
        unit.write(_body, report=[].append)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("errors", "expected", "report"),
    [
        ({"body": _db_error("23505")}, Cleanup.CLEAN, CLEAN),
        ({"body": _db_error("23505"), "rollback": _db_error("08006")}, Cleanup.INVALIDATED, INVALIDATED),
    ],
    ids=["clean", "invalidated"],
)
@pytest.mark.parametrize("sink_fails", [False, True], ids=["published", "publication-failed"])
def test_a_proven_check_in_keeps_its_cleanup_value(
    errors: dict[str, BaseException], expected: Cleanup, report: UowCleanupReport, sink_fails: bool
) -> None:
    calls: list[UowCleanupReport] = []
    sink = _sink(RuntimeError("sink"), calls) if sink_fails else calls.append

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(_PooledSession(errors=errors)).write(_body, report=sink)

    assert caught.value.uow_cleanup is expected
    assert calls == [report]


def test_a_failed_publication_does_not_restore_an_optimistic_value() -> None:
    calls: list[UowCleanupReport] = []

    result = _unit(_failing_checkin()).write(_body, report=_sink(RuntimeError("sink"), calls))

    assert type(result) is CommitUnknown and result.cleanup is Cleanup.UNRESOLVED
    assert len(calls) == 1


@pytest.mark.parametrize("path", ["result", "error"])
def test_an_interrupt_during_publication_carries_unresolved_everywhere(path: str) -> None:
    primary = KeyError("caller bug")
    session = _failing_checkin(errors={"body": primary} if path == "error" else {})
    calls: list[UowCleanupReport] = []

    with pytest.raises(KeyboardInterrupt) as caught:
        _unit(session).write(_body, report=_sink(KeyboardInterrupt(), calls))

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    if path == "error":
        assert caught.value.uow_primary is primary  # type: ignore[attr-defined]
        assert primary.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    else:
        assert caught.value.uow_commit.cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    assert len(calls) == 1


def test_without_a_sink_a_failed_check_in_is_not_observed() -> None:
    """Unchanged and documented: only a managed call has an attestation to agree with."""
    result = _unit(_failing_checkin()).write(_body)

    assert type(result) is CommitUnknown and result.cleanup is Cleanup.CLEAN


@pytest.mark.parametrize("work_fails", [False, True], ids=["discard", "work-raises"])
def test_an_attested_connection_beside_an_unfinished_check_in_carries_unresolved(work_fails: bool) -> None:
    session = _failing_checkin()
    connection = session.held
    connection.rollback, connection.close = session.rollback, session.close  # type: ignore[attr-defined]
    primary = KeyError("caller bug")
    reports: list[UowCleanupReport] = []

    def work(_connection: Any, _prepared: None) -> None:
        if work_fails:
            raise primary

    with pytest.raises(KeyError if work_fails else DependencyUnavailable) as caught:
        attested_connection(lambda: None, lambda: connection, work, report=reports.append)  # type: ignore[arg-type, return-value]

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
