"""R2 of DEC-P3-CWALLET-HTTP-01 (decision 7): a bounded in-process counter per account and operation.

**Not a distributed quota.** Each API process counts on its own and a restart forgets everything, so with N replicas an
account can reach N times the count. A shared quota is a separate change-control item.

A fixed window starts at the first admitted request of a key. Its count and length are PENDING_PARAMS, as is the size of
the table: all three are required arguments and none has a default. The table holds at most ``max_entries`` keys.

Safe eviction: an entry is dropped only after its window has ended, and then the account would be admitted afresh
anyway. A live entry is never evicted. When the table is full of live entries a new key is **refused** (``False``,
answered ``429``) and the table does not grow, so memory pressure never reopens an account that is being blocked and an
attacker with many identities cannot push another account out. A refusal does not extend a window.

A clock that goes backwards, is not finite or is not a number, and a request that is not a ``UUID`` and a
``WalletOperation``, raise instead of answering: the router turns an exception into ``503`` and admits nothing.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

from gpu_marketplace.chain_accounts.wallet_router import WalletOperation


class LimiterConfigError(ValueError):
    """A required number is missing or invalid, so the limiter is not built."""


class InProcessWalletRateLimit:
    def __init__(
        self,
        *,
        window: timedelta,
        max_requests: int,
        max_entries: int,
        monotonic: Callable[[], float],
    ) -> None:
        if type(window) is not timedelta or window <= timedelta(0):
            raise LimiterConfigError("window must be a positive timedelta")
        for name, value in (("max_requests", max_requests), ("max_entries", max_entries)):
            if type(value) is not int or value < 1:
                raise LimiterConfigError(f"{name} must be a positive integer")
        if not callable(monotonic):
            raise LimiterConfigError("monotonic must be a callable returning seconds")
        self._window = window.total_seconds()
        self._max_requests = max_requests
        self._max_entries = max_entries
        self._monotonic = monotonic
        self._lock = threading.Lock()
        # Windows start in clock order and all have one length, so the oldest window is first.
        self._entries: OrderedDict[tuple[UUID, WalletOperation], tuple[float, int]] = OrderedDict()
        self._last = -math.inf

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def _now(self) -> float:
        now = self._monotonic()
        if type(now) not in (int, float) or not math.isfinite(now) or now < self._last:
            raise RuntimeError("limiter clock is not monotonic")
        self._last = now
        return now

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        if not isinstance(user_id, UUID) or not isinstance(operation, WalletOperation):
            raise TypeError("a limiter key is an account UUID and a WalletOperation")
        key = (user_id, operation)
        with self._lock:
            now = self._now()
            while self._entries:
                oldest = next(iter(self._entries))
                if now - self._entries[oldest][0] < self._window:
                    break
                del self._entries[oldest]  # ended: an account in this state is admitted afresh anyway
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= self._max_entries:
                    return False  # full of live windows: refuse, never evict one
                self._entries[key] = (now, 1)
                return True
            started, count = entry
            if count >= self._max_requests:
                return False
            self._entries[key] = (started, count + 1)
            return True
