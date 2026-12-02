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
