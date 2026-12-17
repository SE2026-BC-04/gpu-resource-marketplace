"""Scheduler loop orchestration over Manager-owned asynchronous cycle ports.

The loop carries no Listing/Job DTO and owns no database Session. Production
composition supplies the UoW adapters and TX-ALLOCATE/FIFO policy; this module
owns only non-overlapping cycle timing, progress and lifecycle reporting.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

logger = logging.getLogger(__name__)

DEFAULT_SCAN_INTERVAL_SECONDS = 2.0


class SchedulingCycle(Protocol):
    """A scan with no cross-owner DTO; ``False`` means safe transient defer."""

    async def __call__(self) -> bool | None: ...


WaitForInterval = Callable[[asyncio.Event, float], Awaitable[bool]]


class SchedulerUowRetryExhausted(RuntimeError):
    """A safe, bounded UoW retry budget ended; the next scan may re-enter."""


class SchedulerRecoveryStopped(RuntimeError):
    """Stop arrived during a retry wait, so no new UoW may be admitted."""


async def _wait_for_stop_or_interval(
    stop_event: asyncio.Event, interval_seconds: float
) -> bool:
    """Return whether stop interrupted the cadence wait."""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
    except TimeoutError:
        return stop_event.is_set()
    return True


class SchedulerOrchestrator:
    """Run one non-overlapping, stop-aware scheduling cycle at a time.

    ``initial_scan_immediately`` is required because exact startup timing remains
    pending owner agreement. A normal return from ``cycle`` records local progress
    for both empty and successful scans. This is not a health/readiness assertion.
    The optional synchronous completion callback reports progress only, not
    Manager readiness, and runs after that timestamp is recorded. If it raises,
    the runner fails and propagates the error; the completed business cycle
    remains recorded and is not retried.
    Safe UoW retries happen below this loop at the report-bound operation
    boundary. A cycle returns ``False`` only when such work remains degraded;
    it receives no heartbeat and is retried on the existing scan cadence. Bare
    classified exceptions still propagate because a type classifier alone is
    not proof that repeating the operation is safe.
    """

    def __init__(
        self,
        *,
        cycle: SchedulingCycle | None,
        stop_event: asyncio.Event | None,
        claim_allowed: Callable[[], bool] | None,
        initial_scan_immediately: bool,
        scan_interval_seconds: float = DEFAULT_SCAN_INTERVAL_SECONDS,
        is_transient_failure: Callable[[Exception], bool] | None,
        on_cycle_completed: Callable[[], None] | None = None,
        on_cycle_degraded: Callable[[], None] | None = None,
        on_cycle_recovered: Callable[[], None] | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        wait_for_interval: WaitForInterval = _wait_for_stop_or_interval,
    ) -> None:
        if cycle is None:
            raise ValueError("A scheduling-cycle port is required")
        if stop_event is None:
            raise ValueError("A stop event is required")
        if claim_allowed is None:
            raise ValueError("A claim-permission gate is required")
        if is_transient_failure is None:
            raise ValueError("A transient-failure classifier is required")
        if type(initial_scan_immediately) is not bool:
            raise ValueError("initial_scan_immediately must be a bool")
        if (
            isinstance(scan_interval_seconds, bool)
            or not isinstance(scan_interval_seconds, (int, float))
            or not math.isfinite(scan_interval_seconds)
            or scan_interval_seconds <= 0
        ):
            raise ValueError("scan_interval_seconds must be a finite positive number")

        self._cycle = cycle
        self._stop_event = stop_event
        self._claim_allowed = claim_allowed
        self._initial_scan_immediately = initial_scan_immediately
        self._scan_interval_seconds = float(scan_interval_seconds)
        self._is_transient_failure = is_transient_failure
        self._on_cycle_completed = on_cycle_completed
        self._on_cycle_degraded = on_cycle_degraded
        self._on_cycle_recovered = on_cycle_recovered
        self._monotonic_clock = monotonic_clock
        self._wait_for_interval = wait_for_interval
        self._running = False
        self._degraded = False
        self._last_completed_monotonic: float | None = None

    @property
    def last_completed_monotonic(self) -> float | None:
        """Monotonic timestamp of the last normally completed scan, if any."""
        return self._last_completed_monotonic

    async def run(self) -> None:
        """Run until stopped; a stop signal waits for any in-flight cycle to end."""
        if self._running:
            raise RuntimeError("SchedulerOrchestrator is already running")

        self._running = True
        try:
            if not self._initial_scan_immediately:
                if await self._wait_for_interval(
                    self._stop_event, self._scan_interval_seconds
                ):
                    return

            while not self._stop_event.is_set():
                if not self._claim_allowed():
                    if await self._wait_for_interval(
                        self._stop_event, self._scan_interval_seconds
                    ):
                        return
                    continue

                # No await occurs between this stop check and entering the port.
                if self._stop_event.is_set():
                    return

                try:
                    cycle_completed = await self._cycle()
                except SchedulerRecoveryStopped:
                    return
                except Exception as exc:
                    if self._is_transient_failure(exc):
                        logger.warning("manager_scheduler_cycle_transient_failure")
                    raise
                else:
                    if cycle_completed is False:
                        if not self._degraded and self._on_cycle_degraded is not None:
                            self._on_cycle_degraded()
                        self._degraded = True
                    else:
                        if self._degraded and self._on_cycle_recovered is not None:
                            self._on_cycle_recovered()
                        self._degraded = False
                        self._last_completed_monotonic = self._monotonic_clock()
                        if self._on_cycle_completed is not None:
                            self._on_cycle_completed()

                if self._stop_event.is_set():
                    return
                if await self._wait_for_interval(
                    self._stop_event, self._scan_interval_seconds
                ):
                    return
        finally:
            self._running = False
