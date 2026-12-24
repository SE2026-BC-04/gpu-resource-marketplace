"""Native proofs for the optional per-call ``budget_ms`` of the shared unit of work (DEC-P3-INDEXER-UOW-BUDGET-01).

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN. They prove what the
budget clamps and refuses. They do not prove a bound on pool checkout, driver connect, COMMIT or a running body.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
    MANAGER_IDENTITY,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine

from test_unit_of_work_postgres import (  # noqa: F401 - fixtures
    _INSERT,
    _SETTINGS,
    _rows,
    _terminate,
    _watch_checkouts,
    native,
    probe_database,
)

_LOCK = 1_500
_STATEMENT = 7_000


def _unit(sessions: Any, *, floor: int = 1) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessions,
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=_LOCK,
        statement_timeout_ms=_STATEMENT,
        budget_floor_ms=floor,
    )


def _timeouts(tx: Transaction) -> tuple[str, str]:
    row = tx.execute(_SETTINGS).one()
    return row[3], row[4]


def test_no_budget_leaves_the_configured_timeouts_unchanged(native: dict[str, Any]) -> None:
    assert _unit(native["gpm_manager_app"]).read(_timeouts) == ("1500ms", "7s")
    assert _unit(native["gpm_manager_app"]).write(lambda tx: _timeouts(tx)) == Committed(("1500ms", "7s"))


@pytest.mark.parametrize(("budget_ms", "lock", "statement"), [(60_000, "1500ms", "7s"), (30_000, "1500ms", "7s")])
def test_a_budget_above_the_configured_timeouts_never_raises_them(
    native: dict[str, Any], budget_ms: int, lock: str, statement: str
) -> None:
    assert _unit(native["gpm_manager_app"]).read(_timeouts, budget_ms=budget_ms) == (lock, statement)


def test_a_budget_below_the_configured_timeouts_clamps_both_and_never_widens(native: dict[str, Any]) -> None:
    lock, statement = _unit(native["gpm_manager_app"]).read(_timeouts, budget_ms=900)

    for value in (lock, statement):
        assert value.endswith("ms") and 1 <= int(value[:-2]) <= 900
    assert int(lock[:-2]) <= _LOCK and int(statement[:-2]) <= _STATEMENT


def test_a_budget_between_the_two_timeouts_clamps_only_the_larger_one(native: dict[str, Any]) -> None:
    lock, statement = _unit(native["gpm_manager_app"]).read(_timeouts, budget_ms=3_000)

    assert lock == "1500ms"
    assert statement.endswith("ms") and 1_501 <= int(statement[:-2]) <= 3_000  # a few ms may already be spent


@pytest.mark.parametrize("budget_ms", [0, -1, 1.5, True, "100", float("inf"), float("nan")])
def test_an_invalid_budget_is_refused_before_any_checkout(native: dict[str, Any], budget_ms: Any) -> None:
    sessions = native["gpm_manager_app"]
    made: list[int] = []

    def factory() -> Any:
        made.append(1)
        return sessions()

    reports: list[Any] = []
    with pytest.raises(ValueError):
        PostgresUnitOfWork(
            factory, identity=MANAGER_IDENTITY, lock_timeout_ms=_LOCK, statement_timeout_ms=_STATEMENT
        ).read(lambda tx: 1, budget_ms=budget_ms, report=reports.append)

    assert made == [] and sessions.kw["bind"].pool.checkedout() == 0
    assert [report.disposition for report in reports] == [CleanupDisposition.NO_OWNERSHIP_ACQUIRED]


def test_a_budget_below_the_floor_is_refused_before_the_session_is_even_requested(native: dict[str, Any]) -> None:
    sessions = native["gpm_manager_app"]
    made: list[int] = []

    def factory() -> Any:
        made.append(1)
        return sessions()

    unit = PostgresUnitOfWork(
        factory, identity=MANAGER_IDENTITY, lock_timeout_ms=_LOCK, statement_timeout_ms=_STATEMENT, budget_floor_ms=500
    )
    reports: list[Any] = []
    ran: list[int] = []

    with pytest.raises(DependencyUnavailable):
        unit.write(lambda tx: ran.append(1), budget_ms=499, report=reports.append)

    assert made == [] and ran == []
    assert [report.disposition for report in reports] == [CleanupDisposition.NO_OWNERSHIP_ACQUIRED]
    assert unit.read(lambda tx: _timeouts(tx), budget_ms=60_000)  # a call with room is not affected afterwards


def test_a_budget_at_the_floor_boundary_is_accepted_when_it_is_still_there_at_the_checkout(
    native: dict[str, Any],
) -> None:
    unit = _unit(native["gpm_manager_app"], floor=1)

    assert unit.read(lambda tx: 1, budget_ms=60_000) == 1


def test_time_spent_waiting_before_the_session_counts_against_the_budget(native: dict[str, Any]) -> None:
    sessions = native["gpm_manager_app"]
    gate = threading.Event()

    def slow_factory() -> Any:
        gate.wait(0.4)  # the call queued for the pool or a lane
        return sessions()

    unit = PostgresUnitOfWork(
        slow_factory, identity=MANAGER_IDENTITY, lock_timeout_ms=_LOCK, statement_timeout_ms=_STATEMENT, budget_floor_ms=600
    )
    ran: list[int] = []
    reports: list[Any] = []

    with pytest.raises(DependencyUnavailable):
        unit.write(lambda tx: ran.append(1), budget_ms=700, report=reports.append)  # ~300ms is left, floor is 600

    assert ran == [] and sessions.kw["bind"].pool.checkedout() == 0
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN]  # acquired, so released and attested


def test_the_remaining_budget_and_not_the_original_one_clamps_after_a_wait(native: dict[str, Any]) -> None:
    sessions = native["gpm_manager_app"]
    gate = threading.Event()

    def slow_factory() -> Any:
        gate.wait(0.5)
        return sessions()

    unit = PostgresUnitOfWork(
        slow_factory, identity=MANAGER_IDENTITY, lock_timeout_ms=_LOCK, statement_timeout_ms=_STATEMENT
    )

    lock, statement = unit.read(_timeouts, budget_ms=2_000)

    assert lock.endswith("ms") and int(lock[:-2]) <= 1_500  # configured, the wait did not widen anything
    assert statement.endswith("ms") and int(statement[:-2]) <= 1_500  # 2000 - ~500 spent


def test_a_clamped_statement_timeout_really_cancels_a_slow_statement(native: dict[str, Any]) -> None:
    unit = _unit(native["gpm_manager_app"])

    with pytest.raises(DependencyUnavailable) as caught:
        unit.read(lambda tx: tx.execute(text("SELECT pg_sleep(3)")), budget_ms=300)

    assert caught.value.sqlstate == "57014"  # query_canceled, well before the configured 7s


def test_a_clamped_lock_wait_is_cancelled_by_the_remaining_budget(native: dict[str, Any], probe_database: Engine) -> None:
    unit = _unit(native["gpm_manager_app"])
    lock = text("SELECT pg_advisory_xact_lock(902011)")

    with probe_database.connect() as holder, holder.begin():
        holder.execute(lock)
        with pytest.raises(DependencyUnavailable) as caught:
            unit.write(lambda tx: tx.execute(lock), budget_ms=400)

    # Clamped, both timeouts are the remaining time, so either may fire first; neither waits for the configured values.
    assert caught.value.sqlstate in ("55P03", "57014")


def test_a_budget_does_not_change_write_outcomes_abandon_or_cleanup(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    unit = _unit(sessions)

    assert unit.write(lambda tx: tx.execute(_INSERT, {"id": 61}) and "kept", budget_ms=60_000) == Committed("kept")
    assert unit.write(lambda tx: Abandon("dropped"), budget_ms=60_000) == Abandoned("dropped")
    assert _rows(probe_database) == [61]
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_an_unknown_commit_under_a_budget_is_still_unknown_and_the_body_runs_once(
    native: dict[str, Any], probe_database: Engine
) -> None:
    sessions = native["gpm_manager_app"]
    seen = _watch_checkouts(sessions)
    runs: list[int] = []

    def body(tx: Transaction) -> str:
        runs.append(1)
        tx.execute(_INSERT, {"id": 62})
        pid = tx.execute(text("SELECT pg_backend_pid()")).scalar_one()
        driver, commit = seen[-1], seen[-1].commit

        def lost() -> None:
            _terminate(probe_database, pid)
            commit()

        driver.commit = lost
        return "intended"

    result = _unit(sessions).write(body, budget_ms=60_000)

    assert isinstance(result, CommitUnknown) and result.intended == "intended"
    assert runs == [1] and _rows(probe_database) == []
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_a_configured_floor_must_be_a_positive_integer_within_the_ceiling(native: dict[str, Any]) -> None:
    for floor in (0, -1, 1.5, True, 120_001):
        with pytest.raises(ValueError):
            _unit(native["gpm_manager_app"], floor=floor)  # type: ignore[arg-type]


class _Clock:
    """A scripted monotonic clock: call n returns ``script[n]`` milliseconds, then the last value for ever."""

    def __init__(self, *script_ms: int) -> None:
        self._script = [ms * 1_000_000 for ms in script_ms]
        self.calls = 0

    def __call__(self) -> int:
        value = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        return value


def _clocked(sessions: Any, clock: _Clock) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessions,
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=_LOCK,
        statement_timeout_ms=_STATEMENT,
        budget_floor_ms=10,
        clock_ns=clock,
    )


# The clock is read six times on a call that runs: the start, the deadline, after the checkout, where the timeouts
# are first set inside the begin, at the handoff to the body, where they are set again, and after that last setting.
# The budget is 100 ms and the floor 10 ms.


@pytest.mark.parametrize(("before_body_ms", "runs"), [(89, True), (90, True), (91, False)], ids=["above", "equal", "below"])
def test_the_remaining_budget_is_checked_against_the_floor_right_before_the_body(
    native: dict[str, Any], before_body_ms: int, runs: bool
) -> None:
    sessions = native["gpm_manager_app"]
    clock = _Clock(0, 0, 0, 0, before_body_ms)
    ran: list[int] = []
    reports: list[Any] = []
    unit = _clocked(sessions, clock)

    if runs:
        assert unit.read(lambda tx: ran.append(1) or "done", budget_ms=100, report=reports.append) == "done"
        assert ran == [1]
    else:
        with pytest.raises(DependencyUnavailable):
            unit.read(lambda tx: ran.append(1), budget_ms=100, report=reports.append)
        assert ran == []  # the body never ran
    assert clock.calls == (6 if runs else 5)
    assert sessions.kw["bind"].pool.checkedout() == 0
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN]


def test_a_budget_used_up_by_the_marker_and_read_only_setup_never_runs_a_write_body_or_commits(
    native: dict[str, Any],
) -> None:
    sessions = native["gpm_manager_app"]
    clock = _Clock(0, 0, 0, 50, 95)  # still 50 ms left when the timeouts are set, 5 ms left by the body
    ran: list[int] = []
    reports: list[Any] = []

    with pytest.raises(DependencyUnavailable):
        _clocked(sessions, clock).write(lambda tx: ran.append(1), budget_ms=100, report=reports.append)

    assert ran == [] and sessions.kw["bind"].pool.checkedout() == 0
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN]  # the checkout was rolled back and released


@pytest.mark.parametrize("method", ["read", "write"])
def test_a_budget_used_up_while_the_last_timeouts_are_set_never_runs_the_body(
    native: dict[str, Any], method: str
) -> None:
    sessions = native["gpm_manager_app"]
    clock = _Clock(0, 0, 0, 0, 50, 95)  # 50 ms left when the last timeouts are set, 5 ms once they are
    ran: list[int] = []
    reports: list[Any] = []

    with pytest.raises(DependencyUnavailable):
        getattr(_clocked(sessions, clock), method)(lambda tx: ran.append(1), budget_ms=100, report=reports.append)

    assert ran == [] and clock.calls == 6 and sessions.kw["bind"].pool.checkedout() == 0
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN]


@pytest.mark.parametrize(("at_handoff_ms", "expected"), [(85, "15ms"), (90, "10ms"), (60, "40ms")])
def test_the_timeouts_the_body_sees_are_clamped_to_the_budget_left_at_the_handoff_not_at_the_first_setting(
    native: dict[str, Any], at_handoff_ms: int, expected: str
) -> None:
    # 50 ms left when the timeouts are first set; the setup then uses time and the body starts with less.
    clock = _Clock(0, 0, 0, 50, at_handoff_ms)
    unit = _clocked(native["gpm_manager_app"], clock)

    assert unit.read(_timeouts, budget_ms=100) == (expected, expected)
    assert clock.calls == 6
    clock = _Clock(0, 0, 0, 50, at_handoff_ms)
    assert _clocked(native["gpm_manager_app"], clock).write(lambda tx: _timeouts(tx), budget_ms=100) == Committed(
        (expected, expected)
    )


def test_a_budget_exactly_at_the_floor_when_the_deadline_is_computed_is_accepted(native: dict[str, Any]) -> None:
    clock = _Clock(0, 0, 0, 0, 0)

    assert _clocked(native["gpm_manager_app"], clock).read(lambda tx: 7, budget_ms=10) == 7  # 10 ms left, floor 10 ms
