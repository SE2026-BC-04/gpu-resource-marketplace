"""Database-free tests for the unit-of-work cleanup reporter (DEC-P2A-DB-OWNERSHIP-01).

Publication, the one-shot sink and fail-closed attestation are checked deterministically on a
fake Session; native per-checkout evidence is in ``test_unit_of_work_report_postgres.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Cleanup,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    TransactionOwnershipLost,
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

    def __init__(self, driver: Any) -> None:
        self.dbapi_connection = driver
        self.in_use = True
        self.fault: BaseException | None = None

    def checkin(self) -> None:
        self.in_use = False
        if self.fault is not None:
            raise self.fault


class _PooledConnection(_FakeConnection):
    """A fake checkout that ends the way a pool fairy does: it drops its pool record."""

    def __init__(self, session: _FakeSession) -> None:
        super().__init__(session)
        proxy = self.connection
        proxy._connection_record = _Record(proxy.dbapi_connection)  # type: ignore[attr-defined]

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

    assert _run(_FakeSession(), "write", reports) == Committed("outcome")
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
            record.in_use, record.fault = True, None
            record.checkin()  # a later checkout of the record, returned normally
            super().rollback()

    session = ReusedSession()
    session.held.connection._connection_record.fault = _db_error("08006")  # type: ignore[attr-defined]
    reports: list[UowCleanupReport] = []

    assert isinstance(_run(session, "write", reports), CommitUnknown)
    assert reports[0].disposition is CleanupDisposition.UNRESOLVED
    assert CleanupEvidence.CHECKOUT_ENDED not in reports[0].evidence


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

    assert _run(_OddRecordSession(shape), "write", reports) == Committed("outcome")
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]


class _HostileProxy(_FakeProxy):
    @property
    def _connection_record(self) -> Any:
        raise RuntimeError("internals changed")


def _hostile_session() -> _FakeSession:
    session = _FakeSession()
    session.held.connection.__class__ = _HostileProxy
    return session


def test_pool_internals_that_raise_never_change_a_call_managed_or_not() -> None:
    reports: list[UowCleanupReport] = []

    assert _unit(_hostile_session()).write(_body) == Committed("outcome")
    assert _run(_hostile_session(), "write", reports) == Committed("outcome")
    assert [report.disposition for report in reports] == [CleanupDisposition.UNRESOLVED]
