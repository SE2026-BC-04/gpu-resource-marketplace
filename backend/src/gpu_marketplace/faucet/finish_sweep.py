"""Bounded recovery sweep that asks the ``ClaimFinisher`` about ``RESERVED`` claims (PROPOSED).

DEC-P3-CFAUCET-FINISH-CALLER-01, option A: the Manager calls ``FinishSweeper.run_cycle`` as a tail step of its RELAYER
cycle, after the one ``Relay.resume``. Nothing here edits or wraps the relay.

What the sweep is and is not:

- Discovery is authoritative. The read port lists ``RESERVED`` claims; the event hint (``hint_closed``) only wakes a claim
  the sweep already tracks and never creates work, so a lost event costs nothing but time.
- ``ClaimFinisher.finish`` stays the only write authority. The sweep never writes a claim, never releases one on expiry
  or on an unproven outcome (expiry only slows the cadence and raises the alarm) and never touches the chain.
- A cycle is bounded by a number of asks, a number of page reads, an elapsed budget on the injected clock and a number of
  consecutive failures. The elapsed budget is checked between steps. It cannot interrupt a ``finish`` or a page read that
  is already blocked: that is bounded only by the store's own timeouts, and no hard interruption is claimed.
- No connection or lock is held between steps: a page is a plain value and each ask is one short unit of work of the store.
- ``run_cycle`` never raises for a store, discovery or alarm failure; the Manager reads the report and moves on.
- The scheduling state is in memory only, capped by ``max_tracked`` and pruned each time a traversal wraps. A restart
  loses it and rediscovers everything, which is safe because ``finish`` is idempotent.

Every number is an explicit, validated input. There are no defaults; the module constants below are structural ceilings
that refuse an absurd value, not proposals for production.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from gpu_marketplace.chain_accounts.ports import FinishResult
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.faucet.discovery import (
    AsyncReservedClaimDiscovery,
    ReservedClaimDiscovery,
    ReservedClaimPage,
)
from gpu_marketplace.faucet.finish import (
    FinishOperationUnresolved,
    FinishRefusal,
)

CEILING_COUNT = 10_000
CEILING_TRACKED = 1_000_000
CEILING_MS = 7 * 24 * 3600 * 1000
CEILING_FACTOR = 16
CEILING_CLOSE_MARGIN_S = 7 * 24 * 3600
CLAIM_PREFIX_BYTES = 4


class SweepConfigRefusal(ValueError):
    """A configuration or wiring value is missing, mistyped, out of range or inconsistent. Carries the field name only."""


def _bounded(value: object, field: str, maximum: int, minimum: int = 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise SweepConfigRefusal(field)
    return value


@dataclass(frozen=True)
class SweepConfig:
    """All inputs are required keywords. Values are PENDING_PARAMS until measured; none is chosen here."""

    max_asks_per_cycle: int
    cycle_budget_ms: int
    page_size: int
    max_pages_per_cycle: int
    max_tracked: int
    max_consecutive_failures: int
    fast_attempts: int
    fast_base_delay_ms: int
    fast_max_delay_ms: int
    fast_factor: int
    slow_attempts: int
    slow_period_ms: int
    stuck_period_ms: int
    jitter_permille: int
    close_margin_s: int

    def __post_init__(self) -> None:
        asks = _bounded(self.max_asks_per_cycle, "max_asks_per_cycle", CEILING_COUNT)
        _bounded(self.cycle_budget_ms, "cycle_budget_ms", CEILING_MS)
        _bounded(self.page_size, "page_size", CEILING_COUNT)
        _bounded(self.max_pages_per_cycle, "max_pages_per_cycle", CEILING_COUNT)
        _bounded(self.max_tracked, "max_tracked", CEILING_TRACKED)
        if _bounded(self.max_consecutive_failures, "max_consecutive_failures", CEILING_COUNT) > asks:
            raise SweepConfigRefusal("max_consecutive_failures")
        _bounded(self.fast_attempts, "fast_attempts", CEILING_COUNT)
        base = _bounded(self.fast_base_delay_ms, "fast_base_delay_ms", CEILING_MS)
        fast_max = _bounded(self.fast_max_delay_ms, "fast_max_delay_ms", CEILING_MS)
        _bounded(self.fast_factor, "fast_factor", CEILING_FACTOR, minimum=2)
        _bounded(self.slow_attempts, "slow_attempts", CEILING_COUNT)
        slow = _bounded(self.slow_period_ms, "slow_period_ms", CEILING_MS)
        stuck = _bounded(self.stuck_period_ms, "stuck_period_ms", CEILING_MS)
        _bounded(self.jitter_permille, "jitter_permille", 999, minimum=0)
        _bounded(self.close_margin_s, "close_margin_s", CEILING_CLOSE_MARGIN_S)
        if base > fast_max:
            raise SweepConfigRefusal("fast_base_delay_ms")
        if slow < fast_max:
            raise SweepConfigRefusal("slow_period_ms")
        if stuck < slow:
            raise SweepConfigRefusal("stuck_period_ms")


class SweepClock(Protocol):
    def monotonic_ms(self) -> int:
        """Monotonic milliseconds, for elapsed work and scheduling."""
        ...

    def unix_seconds(self) -> int:
        """Wall seconds, compared only with a claim's ``expires_at``."""
        ...


class SweepFinisher(Protocol):
    """``ClaimFinisher`` satisfies it."""

    def finish(self, claim_id: bytes, expected_version: int) -> FinishResult | FinishRefusal: ...


class AsyncSweepFinisher(Protocol):
    """One claim ask sequenced across separately admitted async store calls."""

    async def finish_async(
        self, claim_id: bytes, expected_version: int
    ) -> FinishResult | FinishRefusal: ...


class StuckAlarm(Protocol):
    def claim_stuck(self, claim_prefix: bytes, attempts: int) -> None:
        """Operator alarm. ``claim_prefix`` is the first 4 bytes of the claim id and nothing else leaves the sweep."""
        ...


class StopReason(StrEnum):
    COMPLETED = "COMPLETED"  # the traversal reached its end, or nothing was left to ask
    ASK_CAP = "ASK_CAP"
    PAGE_CAP = "PAGE_CAP"
    BUDGET = "BUDGET"
    FAILURES = "FAILURES"
    DISCOVERY_UNAVAILABLE = "DISCOVERY_UNAVAILABLE"
    DISCOVERY_REFUSED = "DISCOVERY_REFUSED"


@dataclass(frozen=True)
class SweepReport:
    asked: int
    minted: int
    released: int
    still_open: int
    refused: int
    failed: int
    skipped_not_due: int
    pages: int
    stuck_alarms: int
    stop: StopReason


@dataclass
class _Track:
    attempts: int
    next_due_ms: int
    alarmed: bool
    seen_pass: int


class FinishSweeper:
    def __init__(
        self,
        *,
        config: SweepConfig,
        deployment: DeploymentKey,
        discovery: ReservedClaimDiscovery | AsyncReservedClaimDiscovery,
        finisher: SweepFinisher | AsyncSweepFinisher,
        clock: SweepClock,
        alarm: StuckAlarm,
    ) -> None:
        if not isinstance(config, SweepConfig):
            raise SweepConfigRefusal("config")
        if not isinstance(deployment, DeploymentKey):
            raise SweepConfigRefusal("deployment")
        if not any(
            callable(getattr(discovery, method, None))
            for method in ("list_reserved", "list_reserved_async")
        ):
            raise SweepConfigRefusal("discovery")
        if not any(
            callable(getattr(finisher, method, None))
            for method in ("finish", "finish_async")
        ):
            raise SweepConfigRefusal("finisher")
        for name, port, method in (
            ("clock", clock, "monotonic_ms"),
            ("alarm", alarm, "claim_stuck"),
        ):
            if not callable(getattr(port, method, None)):
                raise SweepConfigRefusal(name)
        self._config = config
        self._deployment = deployment
        self._discovery = discovery
        self._finisher = finisher
        self._clock = clock
        self._alarm = alarm
        self._cursor: bytes | None = None
        self._pass = 0
        self._tracks: dict[bytes, _Track] = {}

    @property
    def tracked_count(self) -> int:
        return len(self._tracks)

    def hint_closed(self, claim_id: bytes) -> None:
        """Optimization only: a tracked claim becomes due now. An unknown claim is ignored, so the hint stores nothing."""
        track = self._tracks.get(claim_id)
        if track is not None:
            track.next_due_ms = 0

    # ------------------------------------------------------------------ one cycle

    def run_cycle(self) -> SweepReport:
        if not callable(getattr(self._discovery, "list_reserved", None)):
            raise SweepConfigRefusal("sync_discovery")
        if not callable(getattr(self._finisher, "finish", None)):
            raise SweepConfigRefusal("sync_finisher")
        counts = dict.fromkeys(
            ("asked", "minted", "released", "still_open", "refused", "failed", "skipped", "alarms"), 0
        )
        pages = 0
        consecutive_failures = 0
        started = self._clock.monotonic_ms()
        stop = StopReason.COMPLETED
        cfg = self._config

        def over_budget() -> bool:
            return self._clock.monotonic_ms() - started >= cfg.cycle_budget_ms

        while True:
            if counts["asked"] >= cfg.max_asks_per_cycle:
                stop = StopReason.ASK_CAP
                break
            if pages >= cfg.max_pages_per_cycle:
                stop = StopReason.PAGE_CAP
                break
            if over_budget():
                stop = StopReason.BUDGET
                break
            try:
                page = self._discovery.list_reserved(self._deployment, self._cursor, cfg.page_size)
            except Exception:  # noqa: BLE001 - no source detail leaves the sweep
                stop = StopReason.DISCOVERY_UNAVAILABLE
                break
            if not self._page_is_sound(page):
                stop = StopReason.DISCOVERY_REFUSED
                break
            pages += 1
            interrupted = None
            for ref in page.items:
                track = self._tracks.get(ref.claim_id)
                if track is not None:
                    track.seen_pass = self._pass
                    if track.next_due_ms > self._clock.monotonic_ms():
                        counts["skipped"] += 1
                        continue
                if counts["asked"] >= cfg.max_asks_per_cycle:
                    interrupted = StopReason.ASK_CAP
                elif over_budget():
                    interrupted = StopReason.BUDGET
                elif consecutive_failures >= cfg.max_consecutive_failures:
                    interrupted = StopReason.FAILURES
                if interrupted is not None:
                    break
                counts["asked"] += 1
                if self._ask(ref.claim_id, ref.version, ref.expires_at, counts):
                    consecutive_failures += 1
                else:
                    consecutive_failures = 0
            if interrupted is not None:
                stop = interrupted  # the cursor stays: the same page is re-read, and what was asked is not due again
                break
            if consecutive_failures >= cfg.max_consecutive_failures:
                self._cursor = page.next_cursor
                stop = StopReason.FAILURES
                if page.next_cursor is None:
                    self._wrap()
                break
            self._cursor = page.next_cursor
            if page.next_cursor is None:
                self._wrap()
                break
        return SweepReport(
            asked=counts["asked"],
            minted=counts["minted"],
            released=counts["released"],
            still_open=counts["still_open"],
            refused=counts["refused"],
            failed=counts["failed"],
            skipped_not_due=counts["skipped"],
            pages=pages,
            stuck_alarms=counts["alarms"],
            stop=stop,
        )

    async def run_cycle_async(self) -> SweepReport:
        """Run one bounded cycle with one awaited Manager admission per UoW.

        Discovery, the finisher pre-read, the finish write, and an unknown-
        commit readback are distinct async port calls. The Manager adapter
        owns and settles each accepted operation before this state machine
        starts the next one.
        """
        list_reserved = getattr(self._discovery, "list_reserved_async", None)
        finish = getattr(self._finisher, "finish_async", None)
        if not callable(list_reserved):
            raise SweepConfigRefusal("async_discovery")
        if not callable(finish):
            raise SweepConfigRefusal("async_finisher")

        counts = dict.fromkeys(
            ("asked", "minted", "released", "still_open", "refused", "failed", "skipped", "alarms"), 0
        )
        pages = 0
        consecutive_failures = 0
        started = self._clock.monotonic_ms()
        stop = StopReason.COMPLETED
        cfg = self._config

        def over_budget() -> bool:
            return self._clock.monotonic_ms() - started >= cfg.cycle_budget_ms

        while True:
            if counts["asked"] >= cfg.max_asks_per_cycle:
                stop = StopReason.ASK_CAP
                break
            if pages >= cfg.max_pages_per_cycle:
                stop = StopReason.PAGE_CAP
                break
            if over_budget():
                stop = StopReason.BUDGET
                break
            try:
                page = await list_reserved(self._deployment, self._cursor, cfg.page_size)
            except FinishOperationUnresolved:
                raise
            except Exception:  # noqa: BLE001 - no source detail leaves the sweep
                stop = StopReason.DISCOVERY_UNAVAILABLE
                break
            if not self._page_is_sound(page):
                stop = StopReason.DISCOVERY_REFUSED
                break
            pages += 1
            interrupted = None
            for ref in page.items:
                track = self._tracks.get(ref.claim_id)
                if track is not None:
                    track.seen_pass = self._pass
                    if track.next_due_ms > self._clock.monotonic_ms():
                        counts["skipped"] += 1
                        continue
                if counts["asked"] >= cfg.max_asks_per_cycle:
                    interrupted = StopReason.ASK_CAP
                elif over_budget():
                    interrupted = StopReason.BUDGET
                elif consecutive_failures >= cfg.max_consecutive_failures:
                    interrupted = StopReason.FAILURES
                if interrupted is not None:
                    break
                counts["asked"] += 1
                try:
                    answer = await finish(ref.claim_id, ref.version)
                except FinishOperationUnresolved:
                    raise
                except Exception:  # noqa: BLE001 - one claim's clean store failure does not stop the sweep
                    counts["failed"] += 1
                    self._reschedule(ref.claim_id, ref.expires_at, counts)
                    consecutive_failures += 1
                    continue
                if answer is FinishResult.MINTED:
                    counts["minted"] += 1
                    self._tracks.pop(ref.claim_id, None)
                elif answer is FinishResult.RELEASED:
                    counts["released"] += 1
                    self._tracks.pop(ref.claim_id, None)
                elif answer is FinishRefusal.NOT_FOUND:
                    counts["refused"] += 1
                    self._tracks.pop(ref.claim_id, None)
                else:
                    counts["still_open"] += 1
                    self._reschedule(ref.claim_id, ref.expires_at, counts)
                consecutive_failures = 0
            if interrupted is not None:
                stop = interrupted
                break
            if consecutive_failures >= cfg.max_consecutive_failures:
                self._cursor = page.next_cursor
                stop = StopReason.FAILURES
                if page.next_cursor is None:
                    self._wrap()
                break
            self._cursor = page.next_cursor
            if page.next_cursor is None:
                self._wrap()
                break
        return SweepReport(
            asked=counts["asked"],
            minted=counts["minted"],
            released=counts["released"],
            still_open=counts["still_open"],
            refused=counts["refused"],
            failed=counts["failed"],
            skipped_not_due=counts["skipped"],
            pages=pages,
            stuck_alarms=counts["alarms"],
            stop=stop,
        )

    # ------------------------------------------------------------------ internals

    def _page_is_sound(self, page: object) -> bool:
        """A page of another deployment, or one that does not advance, is evidence of nothing."""
        if not isinstance(page, ReservedClaimPage) or page.deployment != self._deployment:
            return False
        if len(page.items) > self._config.page_size:
            return False
        return page.next_cursor is None or page.next_cursor != self._cursor

    def _wrap(self) -> None:
        """The traversal reached its end: forget claims not seen in the pass that just ended, and start over."""
        ended = self._pass
        for claim_id in [key for key, track in self._tracks.items() if track.seen_pass < ended]:
            del self._tracks[claim_id]
        self._pass += 1
        self._cursor = None

    def _ask(self, claim_id: bytes, version: int, expires_at: int, counts: dict[str, int]) -> bool:
        """One ``finish``. Returns True when the ask failed."""
        try:
            answer = self._finisher.finish(claim_id, version)
        except Exception:  # noqa: BLE001 - one claim's failure never stops the sweep for the others
            counts["failed"] += 1
            self._reschedule(claim_id, expires_at, counts)
            return True
        if answer is FinishResult.MINTED:
            counts["minted"] += 1
            self._tracks.pop(claim_id, None)
        elif answer is FinishResult.RELEASED:
            counts["released"] += 1
            self._tracks.pop(claim_id, None)
        elif answer is FinishRefusal.NOT_FOUND:
            counts["refused"] += 1
            self._tracks.pop(claim_id, None)
        else:
            # STILL_OPEN and STALE_VERSION: the next discovery supplies the exact version, so neither is a failure.
            counts["still_open"] += 1
            self._reschedule(claim_id, expires_at, counts)
        return False

    def _reschedule(self, claim_id: bytes, expires_at: int, counts: dict[str, int]) -> None:
        cfg = self._config
        track = self._tracks.get(claim_id)
        if track is None:
            self._make_room()
            track = _Track(0, 0, False, self._pass)
            self._tracks[claim_id] = track
        track.attempts += 1
        track.seen_pass = self._pass
        now = self._clock.monotonic_ms()
        expired = self._clock.unix_seconds() >= expires_at + cfg.close_margin_s
        if expired or track.attempts > cfg.fast_attempts + cfg.slow_attempts:
            track.next_due_ms = now + cfg.stuck_period_ms
            if not track.alarmed:
                track.alarmed = True
                counts["alarms"] += 1
                try:
                    self._alarm.claim_stuck(claim_id[:CLAIM_PREFIX_BYTES], track.attempts)
                except Exception:  # noqa: BLE001, S110 - an alarm sink failure never reaches the relay cycle
                    pass
            return
        track.next_due_ms = now + self._delay_ms(claim_id, track.attempts)

    def _make_room(self) -> None:
        if len(self._tracks) < self._config.max_tracked:
            return
        victim = min(self._tracks, key=lambda key: (self._tracks[key].next_due_ms, key))
        del self._tracks[victim]  # a forgotten claim is merely asked again at once, which is safe

    def _delay_ms(self, claim_id: bytes, attempts: int) -> int:
        cfg = self._config
        if attempts <= cfg.fast_attempts:
            delay = cfg.fast_base_delay_ms
            for _ in range(attempts - 1):
                delay = min(cfg.fast_max_delay_ms, delay * cfg.fast_factor)
        else:
            delay = cfg.slow_period_ms
        spread = delay * cfg.jitter_permille // 1000
        return delay + spread * (int.from_bytes(claim_id[:8], "big") % 1001) // 1000
