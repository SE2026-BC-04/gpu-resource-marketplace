"""Reusable support for TV1 Phase 2A integration acceptance.

These helpers prepare observations; using one does not make an acceptance case PASS.
PostgreSQL acceptance still requires the guarded disposable cluster, exact revision,
native runtime roles, real service ports and a committed-state oracle.
"""
from __future__ import annotations

import math
import re
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from threading import Event
from types import MappingProxyType
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine


class DeterministicBarrierTimeout(TimeoutError):
    """A named test barrier was not reached or released before its caller's deadline."""


class ActivityNotVisible(RuntimeError):
    """The observer could not find the requested backend in the current test database."""


class GracefulShutdownTimeout(TimeoutError):
    """A process did not exit within the caller-provided SIGTERM grace period."""


class _SignalableProcess(Protocol):
    def poll(self) -> int | None: ...

    def send_signal(self, signal_number: int) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


def _require_timeout(timeout: float) -> None:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite positive number")


class DeterministicEventBarrier:
    """One-shot two-sided event gate with caller-supplied timeouts.

    The worker calls checkpoint() at the exact test seam. The controller waits for
    arrival, observes PostgreSQL state if needed, then calls release(). A missed
    barrier raises instead of turning a race test into an accidental sleep-based test.
    """

    def __init__(self, name: str) -> None:
        if not name.strip():
            raise ValueError("barrier name must not be empty")
        self.name = name
        self._arrived = Event()
        self._released = Event()

    def checkpoint(self, *, timeout: float) -> None:
        _require_timeout(timeout)
        self._arrived.set()
        if not self._released.wait(timeout):
            raise DeterministicBarrierTimeout(
                f"barrier {self.name!r} was not released before its deadline"
            )

    def wait_until_reached(self, *, timeout: float) -> None:
        _require_timeout(timeout)
        if not self._arrived.wait(timeout):
            raise DeterministicBarrierTimeout(
                f"barrier {self.name!r} was not reached before its deadline"
            )

    def release(self) -> None:
        self._released.set()


@dataclass(frozen=True, slots=True)
class BlockingActivity:
    blocked_pid: int
    wait_event_type: str | None
    wait_event: str | None
    blocking_pids: tuple[int, ...]

    @property
    def is_blocked(self) -> bool:
        return bool(self.blocking_pids)


_BLOCKING_ACTIVITY_SQL = text(
    "SELECT wait_event_type, wait_event, pg_blocking_pids(pid) "
    "FROM pg_stat_activity "
    "WHERE pid = :pid AND datname = current_database()"
)


def observe_blocking_activity(connection: Connection, *, blocked_pid: int) -> BlockingActivity:
    """Read lock-wait evidence without selecting SQL text or credentials.

    Use a separate observer connection on the same disposable database. The runtime
    actor remains its native role; an owner/operator observer is diagnostic only.
    """
    if blocked_pid <= 0:
        raise ValueError("blocked_pid must be positive")
    row = connection.execute(_BLOCKING_ACTIVITY_SQL, {"pid": blocked_pid}).one_or_none()
    if row is None:
        raise ActivityNotVisible("backend is not visible in the current test database")
    wait_type, wait_event, blockers = row
    return BlockingActivity(
        blocked_pid=blocked_pid,
        wait_event_type=wait_type,
        wait_event=wait_event,
        blocking_pids=tuple(int(pid) for pid in (blockers or ())),
    )


@dataclass(frozen=True, slots=True)
class SnapshotQuery:
    """A reviewed read-only SQL query and its bound values for one snapshot label."""

    sql: str
    parameters: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True, slots=True, repr=False)
class CommittedStateSnapshot:
    """Rows visible to a fresh read-only repeatable-read observer transaction.

    The repr intentionally includes only per-query row counts. Keep snapshots to
    identifiers, lifecycle states and counters; do not select credentials or payloads.
    """

    rows: Mapping[str, tuple[tuple[Any, ...], ...]] = field(repr=False)

    @property
    def row_counts(self) -> Mapping[str, int]:
        return MappingProxyType({name: len(rows) for name, rows in self.rows.items()})

    def __repr__(self) -> str:
        return f"CommittedStateSnapshot(row_counts={dict(self.row_counts)!r})"


_QUERY_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def capture_committed_snapshot(
    engine: Engine,
    queries: Mapping[str, SnapshotQuery],
) -> CommittedStateSnapshot:
    """Capture committed rows through a fresh PostgreSQL read-only session.

    Call once before and once after a UoW boundary. This helper does not create
    fixtures, alter schema, switch roles or infer transaction outcomes.
    """
    if engine.dialect.name != "postgresql":
        raise ValueError("committed acceptance snapshots require PostgreSQL")
    if not queries:
        raise ValueError("at least one snapshot query is required")
    if any(not _QUERY_NAME.fullmatch(name) for name in queries):
        raise ValueError("snapshot labels must be lowercase identifier names")
    if any(re.match(r"(?is)^(?:select\b|with\b)", query.sql.lstrip()) is None for query in queries.values()):
        raise ValueError("snapshot queries must be SELECT or WITH statements")

    captured: dict[str, tuple[tuple[Any, ...], ...]] = {}
    with engine.connect() as observer:
        with observer.begin():
            observer.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            for name, query in queries.items():
                result = observer.execute(text(query.sql), dict(query.parameters))
                captured[name] = tuple(tuple(row) for row in result.fetchall())
    return CommittedStateSnapshot(rows=MappingProxyType(captured))


def redact_log_output(output: str, known_secrets: Sequence[str]) -> str:
    """Replace known secret values before assertion messages or captured logs are emitted."""
    redacted = output
    for secret in sorted({value for value in known_secrets if value}, key=len, reverse=True):
        redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def request_sigterm_and_wait(
    process: _SignalableProcess,
    *,
    grace_seconds: float,
) -> int:
    """Request SIGTERM and wait; leave timed-out process cleanup to the owning fixture."""
    _require_timeout(grace_seconds)
    return_code = process.poll()
    if return_code is not None:
        return return_code
    process.send_signal(signal.SIGTERM)
    try:
        return process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        raise GracefulShutdownTimeout(
            "process did not exit within the supplied SIGTERM grace period"
        ) from None
