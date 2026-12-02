"""Unit checks for reusable TV1 Phase 2A acceptance helpers.

These tests validate helper behavior only. They do not exercise a Manager port or
count as any TV1-T01..T16 PostgreSQL/system acceptance result.
"""
from __future__ import annotations

import signal
import subprocess
from threading import Event, Thread

import pytest

from phase2a_acceptance_support import (
    ActivityNotVisible,
    DeterministicBarrierTimeout,
    DeterministicEventBarrier,
    GracefulShutdownTimeout,
    SnapshotQuery,
    capture_committed_snapshot,
    observe_blocking_activity,
    redact_log_output,
    request_sigterm_and_wait,
)


class _Result:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def one_or_none(self) -> tuple[object, ...] | None:
        return self._row


class _Observer:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row
        self.statement = ""
        self.parameters: dict[str, object] = {}

    def execute(self, statement: object, parameters: dict[str, object]) -> _Result:
        self.statement = str(statement)
        self.parameters = parameters
        return _Result(self.row)


class _Process:
    def __init__(self, *, exit_code: int | None = 0, wait_error: Exception | None = None) -> None:
        self.exit_code = exit_code
        self.wait_error = wait_error
        self.sent_signals: list[int] = []
        self.wait_timeout: float | None = None

    def poll(self) -> int | None:
        return None

    def send_signal(self, signal_number: int) -> None:
        self.sent_signals.append(signal_number)

    def wait(self, timeout: float | None = None) -> int:
        self.wait_timeout = timeout
        if self.wait_error is not None:
            raise self.wait_error
        assert self.exit_code is not None
        return self.exit_code


class _SnapshotResult:
    def __init__(self, rows: tuple[tuple[object, ...], ...] = ()) -> None:
        self._rows = rows

    def fetchall(self) -> tuple[tuple[object, ...], ...]:
        return self._rows


class _SnapshotTransaction:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self) -> _SnapshotTransaction:
        self.events.append("transaction_enter")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        self.events.append("transaction_exit")
        self.events.append(f"transaction_error:{getattr(exc_type, '__name__', None)}")
        return False


class _SnapshotConnection:
    def __init__(
        self,
        *,
        rows: tuple[tuple[object, ...], ...] = (),
        fail_on_select: bool = False,
    ) -> None:
        self.rows = rows
        self.fail_on_select = fail_on_select
        self.events: list[str] = []
        self.parameters: dict[str, object] | None = None
        self.statements: list[str] = []
        self.transaction = _SnapshotTransaction(self.events)

    def __enter__(self) -> _SnapshotConnection:
        self.events.append("connection_enter")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> bool:
        self.events.append("connection_exit")
        return False

    def begin(self) -> _SnapshotTransaction:
        return self.transaction

    def execute(
        self,
        statement: object,
        parameters: dict[str, object] | None = None,
    ) -> _SnapshotResult:
        sql = str(statement)
        self.statements.append(sql)
        if sql.lstrip().upper().startswith("SELECT") and self.fail_on_select:
            raise RuntimeError("snapshot query failed")
        if parameters is not None:
            self.parameters = parameters
        return _SnapshotResult(self.rows)


class _SnapshotEngine:
    def __init__(self, *, dialect_name: str, connection: _SnapshotConnection) -> None:
        self.dialect = type("Dialect", (), {"name": dialect_name})()
        self.connection = connection
        self.connect_called = False

    def connect(self) -> _SnapshotConnection:
        self.connect_called = True
        return self.connection


def test_event_barrier_releases_worker_only_after_observer_arrives() -> None:
    barrier = DeterministicEventBarrier("after-job-lock")
    completed = Event()
    failures: list[Exception] = []

    def worker() -> None:
        try:
            barrier.checkpoint(timeout=2)
            completed.set()
        except Exception as error:  # surfaced in the owning test thread
            failures.append(error)

    thread = Thread(target=worker, daemon=True)
    thread.start()
    barrier.wait_until_reached(timeout=2)

    assert not completed.is_set()
    barrier.release()
    thread.join(timeout=2)

    assert not thread.is_alive()
    assert not failures
    assert completed.is_set()


def test_snapshot_rejects_non_postgresql_before_connecting() -> None:
    engine = _SnapshotEngine(dialect_name="sqlite", connection=_SnapshotConnection())

    with pytest.raises(ValueError, match="require PostgreSQL"):
        capture_committed_snapshot(engine, {"jobs": SnapshotQuery("SELECT 1")})  # type: ignore[arg-type]

    assert not engine.connect_called


def test_snapshot_rejects_empty_query_mapping_before_connecting() -> None:
    engine = _SnapshotEngine(dialect_name="postgresql", connection=_SnapshotConnection())

    with pytest.raises(ValueError, match="at least one snapshot query"):
        capture_committed_snapshot(engine, {})  # type: ignore[arg-type]

    assert not engine.connect_called


@pytest.mark.parametrize(
    ("queries", "message"),
    [
        ({"Bad Label": SnapshotQuery("SELECT 1")}, "lowercase identifier"),
        ({"jobs": SnapshotQuery("INSERT INTO jobs VALUES (1)")}, "SELECT or WITH"),
        ({"jobs": SnapshotQuery("UPDATE jobs SET status = 'DONE'")}, "SELECT or WITH"),
        ({"jobs": SnapshotQuery("DELETE FROM jobs")}, "SELECT or WITH"),
        ({"jobs": SnapshotQuery("CREATE TABLE jobs (id integer)")}, "SELECT or WITH"),
        ({"jobs": SnapshotQuery("SELECTIVE 1")}, "SELECT or WITH"),
    ],
)
def test_snapshot_rejects_invalid_labels_and_statement_categories(
    queries: dict[str, SnapshotQuery], message: str
) -> None:
    engine = _SnapshotEngine(dialect_name="postgresql", connection=_SnapshotConnection())

    with pytest.raises(ValueError, match=message):
        capture_committed_snapshot(engine, queries)  # type: ignore[arg-type]

    assert not engine.connect_called


def test_snapshot_preserves_bound_parameters_and_sets_read_only_repeatable_read() -> None:
    connection = _SnapshotConnection(rows=(("job-17", "RUNNING"),))
    engine = _SnapshotEngine(dialect_name="postgresql", connection=connection)

    snapshot = capture_committed_snapshot(
        engine,  # type: ignore[arg-type]
        {
            "jobs": SnapshotQuery(
                "SELECT id, status FROM jobs WHERE id = :job_id",
                {"job_id": "job-17"},
            )
        },
    )

    assert connection.parameters == {"job_id": "job-17"}
    assert "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY" in connection.statements[0]
    assert snapshot.rows == {"jobs": (("job-17", "RUNNING"),)}
    assert dict(snapshot.row_counts) == {"jobs": 1}


def test_snapshot_outer_mapping_is_immutable_and_repr_omits_row_values() -> None:
    connection = _SnapshotConnection(rows=(("sensitive-payload", "COMPLETED"),))
    engine = _SnapshotEngine(dialect_name="postgresql", connection=connection)
    snapshot = capture_committed_snapshot(
        engine,  # type: ignore[arg-type]
        {"jobs": SnapshotQuery("SELECT id, status FROM jobs")},
    )

    with pytest.raises(TypeError):
        snapshot.rows["other"] = (("value",),)  # type: ignore[index]
    assert "sensitive-payload" not in repr(snapshot)
    assert "job-secret" not in repr(SnapshotQuery("SELECT 1", {"token": "job-secret"}))


def test_snapshot_closes_transaction_and_connection_when_query_raises() -> None:
    connection = _SnapshotConnection(fail_on_select=True)
    engine = _SnapshotEngine(dialect_name="postgresql", connection=connection)

    with pytest.raises(RuntimeError, match="snapshot query failed"):
        capture_committed_snapshot(
            engine,  # type: ignore[arg-type]
            {"jobs": SnapshotQuery("SELECT id FROM missing_table")},
        )

    assert connection.events == [
        "connection_enter",
        "transaction_enter",
        "transaction_exit",
        "transaction_error:RuntimeError",
        "connection_exit",
    ]


def test_event_barrier_timeout_is_a_test_failure_signal() -> None:
    barrier = DeterministicEventBarrier("missing-lock")
    with pytest.raises(DeterministicBarrierTimeout, match="missing-lock"):
        barrier.wait_until_reached(timeout=0.001)


def test_postgres_observer_returns_blockers_without_reading_sql_text() -> None:
    observer = _Observer(("Lock", "transactionid", [41, 42]))

    activity = observe_blocking_activity(observer, blocked_pid=27)  # type: ignore[arg-type]

    assert activity.blocked_pid == 27
    assert activity.wait_event_type == "Lock"
    assert activity.wait_event == "transactionid"
    assert activity.blocking_pids == (41, 42)
    assert activity.is_blocked
    assert "pg_blocking_pids" in observer.statement
    assert "query" not in observer.statement.lower()
    assert observer.parameters == {"pid": 27}


def test_postgres_observer_reports_missing_backend_without_sensitive_details() -> None:
    observer = _Observer(None)

    with pytest.raises(ActivityNotVisible, match="current test database"):
        observe_blocking_activity(observer, blocked_pid=27)  # type: ignore[arg-type]


def test_log_redaction_replaces_longer_values_before_prefixes() -> None:
    redacted = redact_log_output(
        "Authorization: Bearer token-long; token",
        ["token", "token-long"],
    )

    assert redacted == "Authorization: Bearer [REDACTED]; [REDACTED]"


def test_sigterm_helper_waits_for_exit_and_returns_status() -> None:
    process = _Process(exit_code=143)

    status = request_sigterm_and_wait(process, grace_seconds=2)

    assert status == 143
    assert process.sent_signals == [signal.SIGTERM]
    assert process.wait_timeout == 2


def test_sigterm_timeout_does_not_leak_process_command_or_secret() -> None:
    process = _Process(wait_error=subprocess.TimeoutExpired(cmd="secret command", timeout=1))

    with pytest.raises(GracefulShutdownTimeout) as raised:
        request_sigterm_and_wait(process, grace_seconds=1)

    assert "secret" not in str(raised.value)
    assert process.sent_signals == [signal.SIGTERM]


def test_sigterm_timeout_must_be_finite_and_positive() -> None:
    process = _Process()
    with pytest.raises(ValueError, match="finite positive"):
        request_sigterm_and_wait(process, grace_seconds=0)
