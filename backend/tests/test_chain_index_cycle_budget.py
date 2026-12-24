"""Pure tests of the proposed INDEXER cycle remaining-budget helper (TV3, PENDING_PARAMS). All numbers are test inputs."""

from __future__ import annotations

import math

import pytest

from gpu_marketplace.chain_index.cycle_budget import CycleBudget, CycleDeadlineExceeded


class FakeClock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_budget_counts_down_on_the_injected_clock_and_expires_exactly_at_the_total() -> None:
    clock = FakeClock()
    budget = CycleBudget(10.0, clock=clock)
    assert budget.remaining() == 10.0 and not budget.expired() and budget.total_seconds == 10.0
    clock.now += 4.0
    assert budget.remaining() == 6.0 and budget.elapsed() == 4.0
    clock.now += 5.999
    assert not budget.expired() and budget.require_time() > 0
    clock.now = 1010.0
    assert budget.remaining() == 0.0 and budget.expired()
    with pytest.raises(CycleDeadlineExceeded):
        budget.require_time()
    clock.now = 5000.0
    assert budget.remaining() == 0.0 and budget.bound(3.0) == 0.0  # no new work, no wait, after expiry


def test_bound_clips_a_wait_or_timeout_to_the_remaining_budget() -> None:
    clock = FakeClock()
    budget = CycleBudget(10.0, clock=clock)
    assert budget.bound(2.0) == 2.0 and budget.bound(0.0) == 0.0 and budget.bound(99.0) == 10.0
    clock.now += 8.0
    assert budget.bound(5.0) == 2.0


def test_can_start_needs_the_minimum_to_remain() -> None:
    clock = FakeClock()
    budget = CycleBudget(10.0, clock=clock)
    clock.now += 7.0
    assert budget.can_start(3.0) and not budget.can_start(3.000001) and budget.can_start(0.0)
    clock.now += 3.0
    assert not budget.can_start(0.0)  # spent: even a zero-cost start is refused


def test_a_clock_that_steps_back_cannot_extend_the_budget() -> None:
    clock = FakeClock()
    budget = CycleBudget(10.0, clock=clock)
    clock.now -= 50.0
    assert budget.remaining() == 10.0 and budget.elapsed() == 0.0


@pytest.mark.parametrize("total", [None, True, False, 0, 0.0, -1.0, math.nan, math.inf, -math.inf, "10", 1e400])
def test_total_must_be_finite_and_greater_than_zero_and_has_no_default(total: object) -> None:
    with pytest.raises(ValueError):
        CycleBudget(total, clock=FakeClock())  # type: ignore[arg-type]


def test_total_and_clock_are_required_arguments() -> None:
    with pytest.raises(TypeError):
        CycleBudget(10.0)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        CycleBudget(clock=FakeClock())  # type: ignore[call-arg]


@pytest.mark.parametrize("requested", [None, True, -0.1, math.nan, math.inf, "1"])
def test_requested_waits_and_minimums_are_validated(requested: object) -> None:
    budget = CycleBudget(10.0, clock=FakeClock())
    with pytest.raises(ValueError):
        budget.bound(requested)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        budget.can_start(requested)  # type: ignore[arg-type]


def test_a_non_finite_clock_reading_is_refused() -> None:
    with pytest.raises(ValueError):
        CycleBudget(10.0, clock=lambda: math.nan)
