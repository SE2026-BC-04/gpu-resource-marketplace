"""C-FAUCET finish sweep over ports, with a deterministic in-memory discovery fake (a test double, not an adapter).

The fake shows what the sweep does with each answer of the ports. It shows nothing about PostgreSQL, the Manager loop,
real latency or an Indexer.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from uuid import uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.faucet.discovery import ReservedClaimPage, ReservedClaimRef
from gpu_marketplace.faucet.finish import (
    FinishOperationUnresolved,
    ClaimFinisher,
    FinishCallDisposition,
    FinishDbCallEvidence,
    FinishNotRun,
    FinishReadbackDisposition,
    FinishRefusal,
    UnknownFinishEvidence,
    UnknownFinishOutcome,
)
from gpu_marketplace.faucet.finish_sweep import (
    FinishSweeper,
    StopReason,
    SweepConfig,
    SweepConfigRefusal,
)
from gpu_marketplace.faucet.service import FaucetStoreConflict, FaucetUnavailable

DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)
OTHER_DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\x23" * 32)
NOW_S = 1_800_000_000


def cid(n: int) -> bytes:
    return n.to_bytes(32, "big")


def config(**override: int) -> SweepConfig:
    values = {
        "max_asks_per_cycle": 4,
        "cycle_budget_ms": 1000,
        "page_size": 2,
        "max_pages_per_cycle": 8,
        "max_tracked": 16,
        "max_consecutive_failures": 3,
        "fast_attempts": 2,
        "fast_base_delay_ms": 10,
        "fast_max_delay_ms": 40,
        "fast_factor": 2,
        "slow_attempts": 2,
        "slow_period_ms": 100,
        "stuck_period_ms": 1000,
        "jitter_permille": 0,
        "close_margin_s": 60,
    }
    values.update(override)
    return SweepConfig(**values)


class FakeClock:
    def __init__(self) -> None:
        self.ms = 1_000_000
        self.s = NOW_S
        self.per_read_ms = 0

    def monotonic_ms(self) -> int:
        self.ms += self.per_read_ms
        return self.ms

    def unix_seconds(self) -> int:
        return self.s


class FakeAlarm:
    def __init__(self) -> None:
        self.calls: list[tuple[bytes, int]] = []
        self.fail = False

    def claim_unsettled(self, claim_prefix: bytes, reason: str) -> None:
        self.__dict__.setdefault("unsettled", []).append((claim_prefix, reason))

    def claim_stuck(self, claim_prefix: bytes, attempts: int) -> None:
        if self.fail:
            raise RuntimeError("alarm sink down")
        self.calls.append((claim_prefix, attempts))


@dataclass
class FakeWorld:
    """Discovery and finisher over one table of claims; ``open_claims`` are RESERVED, ``outcome`` is the store's answer."""

    clock: FakeClock
    open_claims: dict[bytes, ReservedClaimRef] = field(default_factory=dict)
    outcome: dict[bytes, FinishResult | FinishRefusal | Exception] = field(default_factory=dict)
    asks: list[bytes] = field(default_factory=list)
    pages: list[bytes | None] = field(default_factory=list)
    discovery_failure: Exception | None = None
    foreign_page: bool = False
    stall_cursor: bool = False
    ask_cost_ms: int = 0

    def add(self, n: int, *, version: int = 1, expires_in: int = 10_000) -> bytes:
        claim = cid(n)
        self.open_claims[claim] = ReservedClaimRef(claim, version, NOW_S + expires_in)
        return claim

    def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
        self.pages.append(after)
        if self.discovery_failure is not None:
            raise self.discovery_failure
        ordered = sorted(self.open_claims)
        remaining = [key for key in ordered if after is None or key > after]
        window = remaining[:limit]
        items = tuple(self.open_claims[key] for key in window)
        nxt = None if len(remaining) <= limit else window[-1]  # a key cursor survives rows that vanish between pages
        if self.stall_cursor and after is not None:
            nxt = after
        return ReservedClaimPage(OTHER_DEPLOYMENT if self.foreign_page else deployment, items, nxt)

    def finish(self, claim_id: bytes, expected_version: int) -> FinishResult | FinishRefusal:
        self.asks.append(claim_id)
        self.clock.ms += self.ask_cost_ms
        answer = self.outcome.get(claim_id, FinishResult.STILL_OPEN)
        if isinstance(answer, Exception):
            raise answer
        if answer in (FinishResult.MINTED, FinishResult.RELEASED, FinishRefusal.NOT_FOUND):
            self.open_claims.pop(claim_id, None)
        return answer


def build(world: FakeWorld, cfg: SweepConfig | None = None, alarm: FakeAlarm | None = None) -> FinishSweeper:
    return FinishSweeper(
        config=cfg or config(),
        deployment=DEPLOYMENT,
        discovery=world,
        finisher=world,
        clock=world.clock,
        alarm=alarm or FakeAlarm(),
    )


@pytest.fixture
def world() -> FakeWorld:
    return FakeWorld(FakeClock())


class AsyncFakeWorld(FakeWorld):
    def __init__(self, clock: FakeClock) -> None:
        super().__init__(clock)
        self.async_calls: list[tuple[str, object]] = []

    async def list_reserved_async(self, deployment, after, limit):
        self.async_calls.append(("discovery", after))
        await asyncio.sleep(0)
        return self.list_reserved(deployment, after, limit)

    async def finish_async(self, claim_id, expected_version):
        self.async_calls.append(("finish", claim_id))
        await asyncio.sleep(0)
        return self.finish(claim_id, expected_version)


# ---------------------------------------------------------------- configuration: typed, positive, bounded, no default


def test_config_has_no_defaults() -> None:
    with pytest.raises(TypeError):
        SweepConfig()  # type: ignore[call-arg]


def test_async_sweep_preserves_report_and_call_order() -> None:
    async def scenario() -> None:
        async_world = AsyncFakeWorld(FakeClock())
        claim_id = async_world.add(1)
        async_world.outcome[claim_id] = FinishResult.MINTED
        sweeper = build(async_world)

        report = await sweeper.run_cycle_async()

        assert report.minted == 1 and report.asked == 1
        assert [kind for kind, _ in async_world.async_calls] == ["discovery", "finish"]

    asyncio.run(scenario())


def test_async_sweep_reschedules_still_open_without_failing() -> None:
    async def scenario() -> None:
        world = AsyncFakeWorld(FakeClock())
        world.add(1)
        report = await build(world).run_cycle_async()
        assert report.still_open == 1
        assert report.failed == 0

    asyncio.run(scenario())


def test_async_admission_refusal_is_deferred_until_next_scan() -> None:
    async def scenario() -> None:
        world = AsyncFakeWorld(FakeClock())
        claim = world.add(1)
        world.outcome[claim] = FinishNotRun("capacity")
        sweeper = build(world)
        first = await sweeper.run_cycle_async()
        assert first.not_run == 1 and first.failed == 0
        assert first.not_run_reasons == ("capacity",)
        assert sweeper.tracked_count == 0
        world.outcome[claim] = FinishResult.MINTED
        second = await sweeper.run_cycle_async()
        assert second.minted == 1
        assert world.asks == [claim, claim]

    asyncio.run(scenario())


def test_threaded_admission_refusal_reason_is_retained(world: FakeWorld) -> None:
    claim = world.add(1)
    world.outcome[claim] = FinishNotRun("capacity")
    sweeper = build(world)
    report = sweeper.run_cycle()
    assert report.not_run == 1 and report.failed == 0
    assert report.not_run_reasons == ("capacity",)
    assert sweeper.tracked_count == 0


def test_async_unknown_close_retains_evidence_and_stops_page() -> None:
    async def scenario() -> None:
        world = AsyncFakeWorld(FakeClock())
        claim = world.add(1)
        later = world.add(2)
        world.outcome[claim] = _unknown(claim)
        alarm = FakeAlarm()
        report = await build(world, alarm=alarm).run_cycle_async()
        assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
        assert report.unknown == 1 and report.unknown_outcomes[0].claim_id == claim
        assert world.asks == [claim] and later not in world.asks
        assert alarm.unsettled == [(claim[:4], "UNKNOWN_CLOSE")]

    asyncio.run(scenario())


def test_async_sweep_stops_when_manager_cleanup_ownership_is_unresolved() -> None:
    async def scenario() -> None:
        async_world = AsyncFakeWorld(FakeClock())
        async_world.add(1)

        class UnresolvedFinisher:
            async def finish_async(self, _claim_id, _version):
                raise FinishOperationUnresolved

        sweeper = FinishSweeper(
            config=config(),
            deployment=DEPLOYMENT,
            discovery=async_world,
            finisher=UnresolvedFinisher(),
            clock=async_world.clock,
            alarm=FakeAlarm(),
        )

        with pytest.raises(FinishOperationUnresolved):
            await sweeper.run_cycle_async()
        assert [kind for kind, _ in async_world.async_calls] == ["discovery"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "override",
    [
        {"max_asks_per_cycle": 0},
        {"max_asks_per_cycle": -1},
        {"max_asks_per_cycle": 10**9},
        {"max_asks_per_cycle": True},
        {"max_asks_per_cycle": 2.5},
        {"cycle_budget_ms": 0},
        {"page_size": 0},
        {"max_pages_per_cycle": 0},
        {"max_tracked": 0},
        {"max_consecutive_failures": 0},
        {"max_consecutive_failures": 5},  # above max_asks_per_cycle
        {"fast_attempts": 0},
        {"fast_base_delay_ms": 50},  # above fast_max_delay_ms
        {"fast_factor": 1},
        {"slow_attempts": 0},
        {"slow_period_ms": 39},  # below fast_max_delay_ms
        {"stuck_period_ms": 99},  # below slow_period_ms
        {"jitter_permille": -1},
        {"jitter_permille": 1000},
        {"close_margin_s": 0},
    ],
)
def test_bad_config_is_refused(override: dict[str, int]) -> None:
    with pytest.raises(SweepConfigRefusal):
        config(**override)


def test_bad_wiring_is_refused(world: FakeWorld) -> None:
    with pytest.raises(SweepConfigRefusal):
        FinishSweeper(
            config=object(),
            deployment=DEPLOYMENT,
            discovery=world,
            finisher=world,
            clock=world.clock,
            alarm=FakeAlarm(),
        )  # type: ignore[arg-type]
    with pytest.raises(SweepConfigRefusal):
        FinishSweeper(
            config=config(), deployment=object(), discovery=world, finisher=world, clock=world.clock, alarm=FakeAlarm()
        )  # type: ignore[arg-type]


# ---------------------------------------------------------------- results of one ask


def test_terminal_claims_are_dropped_and_counted(world: FakeWorld) -> None:
    world.add(1), world.add(2), world.add(3)
    world.outcome[cid(1)] = FinishResult.MINTED
    world.outcome[cid(2)] = FinishResult.RELEASED
    world.outcome[cid(3)] = FinishRefusal.NOT_FOUND
    sweeper = build(world)
    report = sweeper.run_cycle()
    assert (report.minted, report.released, report.refused) == (1, 1, 1)
    assert world.asks == [cid(1), cid(2), cid(3)]
    assert sweeper.tracked_count == 0
    assert report.stop is StopReason.COMPLETED


def test_still_open_is_not_asked_again_before_its_delay(world: FakeWorld) -> None:
    world.add(1)
    sweeper = build(world)
    assert sweeper.run_cycle().still_open == 1
    report = sweeper.run_cycle()  # the clock did not move: delay(1) = 10 ms
    assert world.asks == [cid(1)]
    assert report.asked == 0 and report.skipped_not_due == 1
    world.clock.ms += 10
    sweeper.run_cycle()
    assert world.asks == [cid(1), cid(1)]


def test_fast_phase_grows_then_the_slow_period_is_steady(world: FakeWorld) -> None:
    world.add(1)
    sweeper = build(world)  # fast 2 (10, 20 ms), slow 100 ms
    gaps = []
    for expected_gap in (10, 20, 100):
        sweeper.run_cycle()
        before = len(world.asks)
        world.clock.ms += expected_gap - 1
        sweeper.run_cycle()
        assert len(world.asks) == before  # not due one millisecond early
        world.clock.ms += 1
        sweeper.run_cycle()
        assert len(world.asks) == before + 1  # due exactly at the gap
        gaps.append(expected_gap)
    assert gaps == [10, 20, 100]


def test_stale_version_counts_as_one_still_open_and_rediscovery_supplies_the_version(world: FakeWorld) -> None:
    world.add(1, version=1)
    world.outcome[cid(1)] = FinishRefusal.STALE_VERSION
    sweeper = build(world)
    report = sweeper.run_cycle()
    assert report.still_open == 1 and world.asks == [cid(1)]
    world.clock.ms += 10
    world.open_claims[cid(1)] = replace(world.open_claims[cid(1)], version=2)
    world.outcome[cid(1)] = FinishResult.MINTED
    sweeper.run_cycle()
    assert world.asks == [cid(1), cid(1)] and not world.open_claims


# ---------------------------------------------------------------- bounds per cycle


def test_number_of_asks_is_capped_and_the_cursor_moves_on(world: FakeWorld) -> None:
    for n in range(1, 9):
        world.add(n)
    sweeper = build(world, config(max_asks_per_cycle=2, max_consecutive_failures=2))
    first = sweeper.run_cycle()
    assert first.asked == 2 and first.stop is StopReason.ASK_CAP
    for _ in range(3):
        sweeper.run_cycle()
    assert sorted(set(world.asks)) == [cid(n) for n in range(1, 9)]  # everyone was asked once, none twice


def test_elapsed_work_is_capped_by_the_injected_clock(world: FakeWorld) -> None:
    for n in range(1, 7):
        world.add(n)
    world.ask_cost_ms = 400
    sweeper = build(world, config(cycle_budget_ms=1000))
    report = sweeper.run_cycle()
    assert report.stop is StopReason.BUDGET
    assert report.asked == 3  # 400 + 400 + 400 reaches the 1000 ms budget; no fourth ask starts


def test_page_reads_are_capped(world: FakeWorld) -> None:
    for n in range(1, 9):
        world.add(n)
        world.outcome[cid(n)] = FinishResult.STILL_OPEN
    sweeper = build(world, config(max_pages_per_cycle=1, max_asks_per_cycle=8, max_consecutive_failures=8))
    report = sweeper.run_cycle()
    assert report.pages == 1 and report.stop is StopReason.PAGE_CAP and report.asked == 2


# ---------------------------------------------------------------- fairness, bounded state


def test_stuck_claims_do_not_starve_newer_eligible_claims(world: FakeWorld) -> None:
    for n in range(1, 5):
        world.add(n, expires_in=-1000)  # long expired and never closed: stuck
    sweeper = build(world, config(max_asks_per_cycle=2, max_consecutive_failures=2))
    for _ in range(3):
        sweeper.run_cycle()
        world.clock.ms += 1
    newer = world.add(9)
    world.outcome[newer] = FinishResult.MINTED
    for _ in range(4):
        sweeper.run_cycle()
        world.clock.ms += 1
    assert newer in world.asks and newer not in world.open_claims
    assert world.asks.count(cid(1)) == 1  # the stuck head was not asked at the fast cadence again


def test_restart_resumes_from_discovery_not_from_memory(world: FakeWorld) -> None:
    world.add(1), world.add(2)
    world.outcome[cid(1)] = FinishResult.MINTED
    world.outcome[cid(2)] = FinishResult.MINTED
    build(world)  # a first process exists and dies before it runs a cycle
    restarted = build(world)
    report = restarted.run_cycle()
    assert report.minted == 2 and not world.open_claims


def test_scheduling_state_is_capped_and_cleaned(world: FakeWorld) -> None:
    for n in range(1, 13):
        world.add(n)
    sweeper = build(
        world, config(max_tracked=3, max_asks_per_cycle=12, max_consecutive_failures=12, max_pages_per_cycle=12)
    )
    sweeper.run_cycle()
    assert sweeper.tracked_count <= 3
    for n in range(1, 13):  # all closed by someone else; the next full pass forgets them
        world.open_claims.pop(cid(n), None)
    world.add(99)
    sweeper.run_cycle()
    sweeper.run_cycle()
    assert sweeper.tracked_count <= 1


def test_event_hint_only_wakes_a_tracked_claim(world: FakeWorld) -> None:
    world.add(1)
    sweeper = build(world)
    sweeper.run_cycle()
    sweeper.hint_closed(cid(1))
    sweeper.hint_closed(cid(77))  # unknown: nothing is stored for it
    assert sweeper.tracked_count == 1
    sweeper.run_cycle()
    assert world.asks == [cid(1), cid(1)]


# ---------------------------------------------------------------- stuck: alarm once, slow cadence, never a release


def test_stuck_after_the_bounded_attempts_alarms_once_with_a_redacted_prefix(world: FakeWorld) -> None:
    world.add(1)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    for _ in range(12):
        world.clock.ms += 2000
        sweeper.run_cycle()
    assert alarm.calls == [(cid(1)[:4], 5)]  # fast 2 + slow 2 + the one that crosses the bound
    assert len(world.asks) == 12 and cid(1) in world.open_claims


def test_expiry_alone_never_releases_and_only_slows_the_cadence(world: FakeWorld) -> None:
    world.add(1, expires_in=10)
    sweeper = build(world)
    world.clock.s = NOW_S + 10_000
    sweeper.run_cycle()
    world.clock.ms += 10
    sweeper.run_cycle()  # delay is now the stuck period, not 10 ms
    assert world.asks == [cid(1)]
    assert cid(1) in world.open_claims
    assert all(call == cid(1) for call in world.asks)  # only finish is ever called


def test_alarm_failure_is_isolated(world: FakeWorld) -> None:
    world.add(1, expires_in=-1000)
    alarm = FakeAlarm()
    alarm.fail = True
    report = build(world, alarm=alarm).run_cycle()
    assert report.asked == 1 and report.stop is StopReason.COMPLETED


# ---------------------------------------------------------------- failure isolation


@pytest.mark.parametrize("error", [FaucetUnavailable(), FaucetStoreConflict(), RuntimeError("driver detail")])
def test_one_failing_claim_does_not_stop_the_others(world: FakeWorld, error: Exception) -> None:
    world.add(1), world.add(2)
    world.outcome[cid(1)] = error
    world.outcome[cid(2)] = FinishResult.MINTED
    report = build(world).run_cycle()
    assert report.failed == 1 and report.minted == 1


def test_consecutive_failures_stop_the_cycle(world: FakeWorld) -> None:
    for n in range(1, 9):
        world.add(n)
        world.outcome[cid(n)] = FaucetUnavailable()
    report = build(world, config(max_asks_per_cycle=8, max_consecutive_failures=3)).run_cycle()
    assert report.stop is StopReason.FAILURES and report.failed == 3


def test_discovery_failure_never_raises(world: FakeWorld) -> None:
    world.add(1)
    world.discovery_failure = RuntimeError("secret detail")
    report = build(world).run_cycle()
    assert report.stop is StopReason.DISCOVERY_UNAVAILABLE and report.asked == 0
    assert "secret" not in repr(report)


@pytest.mark.parametrize("flaw", ["foreign", "stall"])
def test_malformed_discovery_is_refused_not_trusted(world: FakeWorld, flaw: str) -> None:
    for n in range(1, 6):
        world.add(n)
    world.foreign_page = flaw == "foreign"
    world.stall_cursor = flaw == "stall"
    report = build(world, config(max_pages_per_cycle=8, max_asks_per_cycle=8, max_consecutive_failures=8)).run_cycle()
    assert report.stop is StopReason.DISCOVERY_REFUSED
    if flaw == "foreign":
        assert world.asks == []


def test_a_cycle_report_is_all_the_manager_needs_and_a_crash_in_the_finisher_is_contained(world: FakeWorld) -> None:
    class Boom:
        def finish(self, claim_id: bytes, expected_version: int) -> FinishResult:
            raise SystemError("boom")

    world.add(1)
    sweeper = FinishSweeper(
        config=config(), deployment=DEPLOYMENT, discovery=world, finisher=Boom(), clock=world.clock, alarm=FakeAlarm()
    )
    report = sweeper.run_cycle()
    assert report.failed == 1


def test_no_pending_work_is_a_cheap_completed_cycle(world: FakeWorld) -> None:
    report = build(world).run_cycle()
    assert report.stop is StopReason.COMPLETED and report.asked == 0 and report.pages == 1


def test_real_finisher_crash_between_close_and_finish_is_finished_after_restart() -> None:
    """The action was closed but the process died before ``finish``: a fresh sweeper finishes it, and a second one replays."""
    from uuid import uuid4

    from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus
    from gpu_marketplace.faucet.finish import ClaimFinisher

    claim_id = cid(5)

    class Store:
        def __init__(self) -> None:
            self.state = ClaimStatus.RESERVED
            self.version = 1
            self.writes = 0

        def read_claim_by_id(self, wanted: bytes) -> ClaimState | None:
            return ClaimState(
                claim_id, b"\x0f" * 32, self.state, self.version, uuid4(), b"\x22" * 20, 20000, NOW_S + 100
            )

        def finish_claim(self, wanted: bytes, expected_version: int) -> FinishResult:
            if self.state is ClaimStatus.RESERVED:  # the relay already closed the action SUCCEEDED
                self.state, self.version, self.writes = ClaimStatus.MINTED, 2, self.writes + 1
            return FinishResult.MINTED

    store = Store()
    clock = FakeClock()

    class Discovery:
        def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
            items = (ReservedClaimRef(claim_id, 1, NOW_S + 100),) if store.state is ClaimStatus.RESERVED else ()
            return ReservedClaimPage(deployment, items, None)

    def make() -> FinishSweeper:
        return FinishSweeper(
            config=config(),
            deployment=DEPLOYMENT,
            discovery=Discovery(),
            finisher=ClaimFinisher(store),
            clock=clock,
            alarm=FakeAlarm(),
        )

    assert make().run_cycle().minted == 1
    again = make().run_cycle()
    assert again.asked == 0 and store.writes == 1 and store.state is ClaimStatus.MINTED


# ---------------------------------------------------------------- follow-ups of the TV2 review 8006229529


def _unknown(claim: bytes) -> UnknownFinishOutcome:
    return UnknownFinishOutcome(
        UnknownFinishEvidence(
            claim_id=claim,
            operation_id=uuid4(),
            close_operation_id=None,
            close_disposition=None,
            outcome="COMMIT_OUTCOME_UNKNOWN",
            close_outcome_type="CommitOutcomeUnknown",
            cleanup=None,
            cleanup_evidence=frozenset(),
            readback_operation_id=None,
            readback=FinishReadbackDisposition.NOT_RUN,
            readback_cleanup=None,
            readback_cleanup_evidence=frozenset(),
            readback_outcome="cleanup_or_ownership_unresolved",
        )
    )


def test_unknown_evidence_is_recorded_on_the_sweep_thread_before_the_report_exists(world: FakeWorld) -> None:
    claim = world.add(1)
    world.outcome[claim] = _unknown(claim)
    alarm = FakeAlarm()
    build(world, alarm=alarm).run_cycle()
    assert alarm.unsettled == [(claim[:4], "UNKNOWN_CLOSE")]
    assert alarm.calls == []  # one unknown close is not yet stuck


def test_a_close_that_keeps_ending_unknown_alarms_once_and_is_still_asked(world: FakeWorld) -> None:
    claim = world.add(1)
    world.outcome[claim] = _unknown(claim)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)  # fast 2 + slow 2: the fifth unknown in a row raises it
    reports = [sweeper.run_cycle() for _ in range(7)]
    assert [report.stuck_alarms for report in reports] == [0, 0, 0, 0, 1, 0, 0]
    assert alarm.calls == [(claim[:4], 5)]
    assert world.asks == [claim] * 7 and sweeper.tracked_count == 0


def test_an_answer_between_two_unknown_closes_resets_the_count(world: FakeWorld) -> None:
    claim = world.add(1)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    for outcome in [_unknown(claim)] * 4 + [FinishResult.STILL_OPEN] + [_unknown(claim)] * 4:
        world.outcome[claim] = outcome
        sweeper.run_cycle()
        world.clock.ms += 10_000
    assert alarm.calls == []


def test_an_expired_claim_alarms_on_its_first_unknown_close(world: FakeWorld) -> None:
    claim = world.add(1, expires_in=-1000)
    world.outcome[claim] = _unknown(claim)
    alarm = FakeAlarm()
    assert build(world, alarm=alarm).run_cycle().stuck_alarms == 1
    assert alarm.calls == [(claim[:4], 1)]


def _cycles(sweeper: FinishSweeper, world: FakeWorld, outcomes: list[FinishResult | Exception], claim: bytes) -> int:
    """One cycle per outcome, far enough apart that the claim is always due again; returns the reported alarms."""
    alarms = 0
    for outcome in outcomes:
        world.outcome[claim] = outcome
        alarms += sweeper.run_cycle().stuck_alarms
        world.clock.ms += 10_000
        world.clock.s += 10
    return alarms


def test_repeated_unknown_closes_after_expiry_alarm_exactly_once(world: FakeWorld) -> None:
    claim = world.add(1, expires_in=-1000)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)  # past the fifth close, where the attempt threshold would raise it again
    assert _cycles(sweeper, world, [_unknown(claim)] * 8, claim) == 1
    assert alarm.calls == [(claim[:4], 1)]
    assert world.asks == [claim] * 8 and sweeper.tracked_count == 0  # authoritative discovery still asks every time


def test_a_claim_that_expires_during_unknown_closes_alarms_once(world: FakeWorld) -> None:
    claim = world.add(1, expires_in=-40)  # past the close margin on the third cycle, before the fifth close
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    assert _cycles(sweeper, world, [_unknown(claim)] * 8, claim) == 1
    assert alarm.calls == [(claim[:4], 3)]


@pytest.mark.parametrize("later", [FinishResult.STILL_OPEN, RuntimeError("store failed")], ids=["answer", "failure"])
def test_an_unknown_alarm_is_not_repeated_by_the_retry_schedule(world: FakeWorld, later: object) -> None:
    claim = world.add(1, expires_in=-1000)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    assert _cycles(sweeper, world, [_unknown(claim)] * 2 + [later] * 8 + [_unknown(claim)] * 8, claim) == 1
    assert len(alarm.calls) == 1


def test_a_claim_already_reported_stuck_is_not_reported_again_by_unknown_closes(world: FakeWorld) -> None:
    claim = world.add(1)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    assert _cycles(sweeper, world, [FinishResult.STILL_OPEN] * 6 + [_unknown(claim)] * 8, claim) == 1
    assert alarm.calls == [(claim[:4], 5)]


def test_a_terminal_answer_forgets_the_alarm(world: FakeWorld) -> None:
    claim = world.add(1, expires_in=-1000)
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    _cycles(sweeper, world, [_unknown(claim), FinishResult.RELEASED], claim)
    world.add(1, expires_in=-1000)  # the same identity reserved again is a new claim to watch
    assert _cycles(sweeper, world, [_unknown(claim)], claim) == 1
    assert len(alarm.calls) == 2


def test_the_unknown_close_memory_is_bounded(world: FakeWorld) -> None:
    claims = [world.add(n) for n in range(1, 6)]
    for claim in claims:  # an authoritative readback lets the cycle go on to the next claim
        evidence = replace(_unknown(claim).evidence, readback=FinishReadbackDisposition.AUTHORITATIVE)
        world.outcome[claim] = UnknownFinishOutcome(evidence)
    sweeper = build(world, config(max_tracked=2))
    for _ in range(12):
        sweeper.run_cycle()
        assert len(sweeper._unknown_closes) <= 2
    assert set(world.asks) == set(claims)


def test_an_admission_refusal_is_not_a_failure_of_the_claim(world: FakeWorld) -> None:
    claims = [world.add(n) for n in range(1, 6)]
    for claim in claims:
        world.outcome[claim] = FinishNotRun()
    alarm = FakeAlarm()
    sweeper = build(world, alarm=alarm)
    for _ in range(8):
        report = sweeper.run_cycle()
        assert report.failed == 0 and report.not_run > 0
        assert report.stop in (StopReason.FAILURES, StopReason.COMPLETED)
    assert sweeper.tracked_count == 0 and alarm.calls == []


@pytest.mark.parametrize("refused_at", ["read", "write"])
def test_the_finisher_reports_an_admission_refusal_as_not_run(refused_at: str) -> None:
    refused = FinishDbCallEvidence(uuid4(), refused_at, FinishCallDisposition.REFUSED, None, "ManagerUnitOfWorkNotRun")

    class Store:
        closes = 0

        def read_claim_by_id(self, claim_id: bytes) -> ClaimState:
            if refused_at == "read":
                raise RuntimeError("refused")
            return ClaimState(claim_id, b"\x33" * 32, ClaimStatus.RESERVED, 1, uuid4(), b"\x22" * 20, 7, NOW_S + 100)

        def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
            self.closes += 1
            raise RuntimeError("refused")

        def last_uow_call(self) -> FinishDbCallEvidence:
            return refused

    store = Store()
    with pytest.raises(FinishNotRun):
        ClaimFinisher(store).finish(cid(1), 1)
    assert store.closes == (0 if refused_at == "read" else 1)
