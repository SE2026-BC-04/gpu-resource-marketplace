"""Hard deadline, cancellation and bounded cleanup of one protected verdict (C-COMPARE, C04A).

``BoundedReferenceProvider`` is a ``ProtectedVerdictPort`` over the same reader as ``ProtectedReferenceProvider`` with
three additions that the unbounded provider does not have:

* **Exact acquisition count.** Every call of the connection factory goes through a per-verdict ledger. One verdict
  acquires ``ACQUISITIONS_PER_VERDICT`` (= 2) times, one after the other (read, then confirmation). The counters are
  exposed (``stats``) so a test, or an operator, can compare the observed count with the budget.
* **Hard deadline.** The verdict runs in a worker thread. If it is not finished at ``deadline_ms`` the caller gets
  ``CAPABILITY_UNAVAILABLE`` (the deadline always wins, even over a late verdict), the ledger is closed (no further
  acquisition is possible) and every open connection is cancelled (``cancel_safe`` of the psycopg connection, bounded by
  ``cleanup_ms``). The caller waits at most ``deadline_ms + cleanup_ms`` in total.
* **Bounded concurrency.** At most ``max_in_flight`` verdicts hold a worker at once; the slot is released only when the
  worker has really ended, so the number of reader connections stays bounded even when a database call hangs. A verdict
  over the cap is refused at once, never queued.

What the deadline cannot do: interrupt the connection factory itself (pool wait and TCP/SCRAM connect). Those are bounded
by the driver/pool settings of the factory the caller injects (``pool_acquire_ms``/``connect_ms`` of the budget are the
values the caller declares it has configured; the budget arithmetic uses them). A connect that returns after the
deadline is closed at once, because the ledger refuses it.

Nothing is logged and nothing of an error is kept or returned.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import NoReturn

from sqlalchemy.engine import Connection

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_config import ReaderBudget
from gpu_marketplace.disputes.resolution_ports import ProtectedVerdict
from gpu_marketplace.disputes.verdict_provider import ProtectedVerdictProvider
from gpu_marketplace.repositories.protected_reader import (
    PostgresEvidenceSource,
    ReaderConnectionFactory,
    require_authorized_form,
)


class _LedgerClosed(Exception):
    """Internal: the verdict was cancelled or timed out; the source turns it into CAPABILITY_UNAVAILABLE."""


class ConnectionLedger:
    """The connection factory of ONE verdict: counts acquisitions, refuses them once closed, can cancel what is open."""

    def __init__(self, connect: ReaderConnectionFactory, cleanup_ms: int) -> None:
        self._connect = connect
        self._cleanup_s = cleanup_ms / 1000
        self._lock = threading.Lock()
        self._closed = False
        self._open: list[Connection] = []
        self.acquisitions = 0

    @contextmanager
    def __call__(self) -> Iterator[Connection]:
        with self._lock:
            if self._closed:
                raise _LedgerClosed
            self.acquisitions += 1
        with self._connect() as connection:
            with self._lock:
                if self._closed:  # the deadline passed while connecting: use nothing, close at once
                    raise _LedgerClosed
                self._open.append(connection)
            try:
                yield connection
            finally:
                with self._lock:
                    if connection in self._open:
                        self._open.remove(connection)

    def close_and_cancel(self) -> None:
        """Refuse further acquisitions and cancel every open statement. Best effort, each bounded by ``cleanup_ms``."""
        with self._lock:
            self._closed = True
            open_connections = list(self._open)
        for connection in open_connections:
            try:
                driver = connection.connection.driver_connection
                cancel = getattr(driver, "cancel_safe", None)
                if cancel is not None:
                    cancel(timeout=self._cleanup_s)
                else:  # pragma: no cover - psycopg 3.2 always has cancel_safe
                    driver.cancel()
            except Exception:  # noqa: BLE001, S112
                continue


@dataclass(frozen=True, slots=True)
class BoundedStats:
    """Cumulative counters since the provider was built. Counts only: no id, no value."""

    verdicts: int
    acquisitions: int
    deadline_exceeded: int
    rejected_over_cap: int
    in_flight: int


class BoundedReferenceProvider:
    """``ProtectedVerdictPort`` with a hard deadline. Build it with an injected reader connection factory and a budget.

    ``receipt_version`` is required and has no default. ``True`` is the production pair form; the single-version form is
    compatibility/test-only and is refused at construction unless ``allow_single_version_for_tests=True`` is passed too.
    """

    def __init__(
        self,
        connect: ReaderConnectionFactory,
        budget: ReaderBudget,
        *,
        receipt_version: bool,
        allow_single_version_for_tests: bool = False,
    ) -> None:
        if not callable(connect):
            raise TypeError("connect is a callable returning a context manager of the reader connection")
        if type(budget) is not ReaderBudget:
            raise TypeError("budget is a ReaderBudget")
        require_authorized_form(receipt_version, allow_single_version_for_tests)
        self._connect = connect
        self._budget = budget
        self._pair = receipt_version
        self._single_version_allowed = allow_single_version_for_tests
        self._lock = threading.Lock()
        self._active: set[ConnectionLedger] = set()
        self._workers: set[threading.Thread] = set()
        self._closed = False
        self._counts = {"verdicts": 0, "acquisitions": 0, "deadline": 0, "rejected": 0}

    @property
    def stats(self) -> BoundedStats:
        with self._lock:
            return BoundedStats(
                verdicts=self._counts["verdicts"],
                acquisitions=self._counts["acquisitions"],
                deadline_exceeded=self._counts["deadline"],
                rejected_over_cap=self._counts["rejected"],
                in_flight=len(self._active),
            )

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        unavailable = Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)
        ledger = ConnectionLedger(self._connect, self._budget.cleanup_ms)
        with self._lock:
            if self._closed or len(self._active) >= self._budget.max_in_flight:
                self._counts["rejected"] += 1
                return unavailable
            self._active.add(ledger)
        done = threading.Event()
        box: list[ProtectedVerdict | Refused] = []

        def work() -> None:
            try:
                source = PostgresEvidenceSource(
                    ledger,
                    receipt_version=self._pair,
                    allow_single_version_for_tests=self._single_version_allowed,
                )
                box.append(ProtectedVerdictProvider(source).verdict(subject))
            except BaseException:  # noqa: BLE001, S110
                pass
            finally:
                with self._lock:
                    self._active.discard(ledger)  # the slot is free only now: the worker has really ended
                    self._workers.discard(threading.current_thread())
                    self._counts["acquisitions"] += ledger.acquisitions
                done.set()

        worker = threading.Thread(target=work, name="protected-reader-verdict", daemon=True)
        with self._lock:
            self._counts["verdicts"] += 1
            self._workers.add(worker)
        try:
            worker.start()
        except RuntimeError:
            with self._lock:
                self._active.discard(ledger)
                self._workers.discard(worker)
            return unavailable
        if done.wait(self._budget.deadline_ms / 1000):
            return box[0] if box else unavailable
        with self._lock:
            self._counts["deadline"] += 1
        ledger.close_and_cancel()
        done.wait(self._budget.cleanup_ms / 1000)  # bounded: the caller never waits past deadline + cleanup
        return unavailable  # the deadline wins even over a verdict that finished while cleaning up

    def close(self) -> None:
        """Shutdown: refuse new verdicts, cancel the running ones and wait at most ``cleanup_ms`` for their workers."""
        with self._lock:
            self._closed = True
            ledgers = list(self._active)
            workers = list(self._workers)
        for ledger in ledgers:
            ledger.close_and_cancel()
        for worker in workers:
            worker.join(self._budget.cleanup_ms / 1000)

    def __repr__(self) -> str:
        return "BoundedReferenceProvider()"

    def __reduce__(self) -> NoReturn:
        raise TypeError("BoundedReferenceProvider holds a database capability and cannot be serialized")
