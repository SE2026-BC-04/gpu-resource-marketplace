"""PROPOSED pure remaining-budget arithmetic for an explicit end-to-end INDEXER cycle deadline (TV3, PENDING_PARAMS).

Contract: ``docs/development/handoffs/phase3/TV3_D_CATALOG_READINESS_PROJECTION.md`` section 3.4. This module is only
arithmetic over an injected monotonic clock. It performs no I/O, never sleeps, never cancels, never interrupts blocked
synchronous database work, owns no cleanup, and carries no default: the total budget and the clock are required
arguments, and no numeric value is chosen here. The composition (TV5) decides where to call it; it is not wired into
the Indexer or the composition by this change.
"""

from __future__ import annotations

import math
from collections.abc import Callable


class CycleDeadlineExceeded(Exception):
    """The cycle budget is spent: no new work may begin and no fresh evidence may be reported for unfinished work."""


def _finite_positive(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number greater than zero")
    return float(value)


def _finite_non_negative(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite number of at least zero")
    return float(value)


class CycleBudget:
    """A monotonic budget that starts when it is built. ``clock`` must be monotonic (for example ``time.monotonic``)."""

    __slots__ = ("_clock", "_started", "_total")

    def __init__(self, total_seconds: float, *, clock: Callable[[], float]) -> None:
        self._total = _finite_positive(total_seconds, "total_seconds")
        self._clock = clock
        self._started = _finite_non_negative(clock(), "clock()")

    @property
    def total_seconds(self) -> float:
        return self._total

    def elapsed(self) -> float:
        """Seconds since the budget started, never negative (a clock that steps back reads as zero elapsed)."""
        return max(0.0, self._clock() - self._started)

    def remaining(self) -> float:
        """Seconds left in ``[0, total]``. A clock that steps back cannot extend the budget beyond its total."""
        return min(self._total, max(0.0, self._total - self.elapsed()))

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def require_time(self) -> float:
        """Admission check before any new operation, attempt or retry: the remaining seconds, or raises when spent."""
        remaining = self.remaining()
        if remaining <= 0.0:
            raise CycleDeadlineExceeded
        return remaining

    def bound(self, requested_seconds: float) -> float:
        """The per-operation timeout or wait for ``requested_seconds``, clipped to what remains (``0.0`` once spent).

        A bounded stop-aware wait uses this value as its timeout, so a wait can never outlive the cycle budget.
        """
        return min(_finite_non_negative(requested_seconds, "requested_seconds"), self.remaining())

    def can_start(self, minimum_seconds: float) -> bool:
        """True only if at least ``minimum_seconds`` remain (and some time remains at all)."""
        needed = _finite_non_negative(minimum_seconds, "minimum_seconds")
        remaining = self.remaining()
        return remaining > 0.0 and remaining >= needed
