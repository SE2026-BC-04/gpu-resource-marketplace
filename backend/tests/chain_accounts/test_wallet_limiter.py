"""R2 in-process limiter of DEC-P3-CWALLET-HTTP-01, decision 7. Every number here is a test value."""

from __future__ import annotations

import random
import threading
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.chain_accounts.wallet_limiter import InProcessWalletRateLimit, LimiterConfigError
from gpu_marketplace.chain_accounts.wallet_router import WalletOperation

CHALLENGE, PROOF = WalletOperation.CHALLENGE, WalletOperation.PROOF
WINDOW = timedelta(seconds=10)


class Tick:
    """A fake monotonic clock in seconds."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def build(tick: Tick, *, requests: int = 2, entries: int = 8, window: timedelta = WINDOW) -> InProcessWalletRateLimit:
    return InProcessWalletRateLimit(window=window, max_requests=requests, max_entries=entries, monotonic=tick)


def test_it_admits_up_to_the_count_then_refuses_until_the_window_ends() -> None:
    tick, user = Tick(), uuid4()
    limiter = build(tick)

    assert [limiter.admit(user, CHALLENGE) for _ in range(3)] == [True, True, False]
    tick.now += 9.999
    assert limiter.admit(user, CHALLENGE) is False
    tick.now += 0.001  # the window is half open: it ends exactly 10 s after its first request
    assert limiter.admit(user, CHALLENGE) is True


def test_a_refusal_does_not_extend_the_window() -> None:
    tick, user = Tick(), uuid4()
    limiter = build(tick, requests=1)

    assert limiter.admit(user, PROOF) is True
    for _ in range(50):
        tick.now += 0.19
        limiter.admit(user, PROOF)
    tick.now = 1000.0 + 10.0
    assert limiter.admit(user, PROOF) is True


def test_accounts_and_operations_are_counted_apart() -> None:
    tick, first, second = Tick(), uuid4(), uuid4()
    limiter = build(tick, requests=1)

    assert limiter.admit(first, CHALLENGE) is True
    assert limiter.admit(first, CHALLENGE) is False
    assert limiter.admit(first, PROOF) is True
    assert limiter.admit(second, CHALLENGE) is True


def test_concurrent_requests_never_exceed_the_count() -> None:
    tick, user = Tick(), uuid4()
    limiter = build(tick, requests=5)
    start, results = threading.Barrier(40), []

    def hit() -> None:
        start.wait()
        results.append(limiter.admit(user, CHALLENGE))

    threads = [threading.Thread(target=hit) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(True) == 5 and results.count(False) == 35


def test_the_table_never_holds_more_than_max_entries() -> None:
    tick = Tick()
    limiter = build(tick, requests=1, entries=4)

    for _ in range(1000):
        limiter.admit(uuid4(), CHALLENGE)
        tick.now += 0.5

    assert limiter.size <= 4


def test_a_full_table_refuses_a_new_key_and_never_evicts_a_live_one() -> None:
    tick = Tick()
    limiter = build(tick, requests=1, entries=2)
    blocked, other, newcomer = uuid4(), uuid4(), uuid4()

    assert limiter.admit(blocked, CHALLENGE) is True
    assert limiter.admit(blocked, CHALLENGE) is False  # blocked now
    tick.now += 1
    assert limiter.admit(other, CHALLENGE) is True
    tick.now += 1

    assert limiter.admit(newcomer, CHALLENGE) is False  # no room: refused, nobody evicted
    assert limiter.admit(blocked, CHALLENGE) is False  # still blocked, not reopened by the pressure
    assert limiter.size == 2


def test_an_expired_entry_is_the_only_one_that_is_evicted() -> None:
    tick = Tick()
    limiter = build(tick, requests=1, entries=2)
    old, young, newcomer = uuid4(), uuid4(), uuid4()
    limiter.admit(old, CHALLENGE)
    tick.now += 6
    limiter.admit(young, CHALLENGE)
    tick.now += 4  # `old` ended, `young` has not

    assert limiter.admit(newcomer, CHALLENGE) is True
    assert limiter.admit(young, CHALLENGE) is False  # kept its state
    assert limiter.size == 2


def test_it_never_admits_more_than_an_unbounded_reference_even_when_full() -> None:
    # A small table may refuse more than the reference counter does. It must never admit more.
    rng, tick = random.Random(325), Tick()
    limiter = build(tick, requests=2, entries=3)
    reference: dict[tuple[UUID, WalletOperation], tuple[float, int]] = {}  # (window start, admitted)
    users = [uuid4() for _ in range(9)]

    for _ in range(4000):
        tick.now += rng.choice([0.0, 0.1, 0.7, 3.0, 11.0])
        user, operation = rng.choice(users), rng.choice([CHALLENGE, PROOF])
        admitted = limiter.admit(user, operation)
        start, count = reference.get((user, operation), (tick.now, 0))
        if tick.now - start >= 10:
            start, count = tick.now, 0
        if admitted:
            assert count < 2  # the unbounded fixed-window counter would have admitted it too
            count += 1
        reference[user, operation] = (start, count)
        assert limiter.size <= 3


def test_a_clock_that_goes_backwards_fails_closed() -> None:
    tick, user = Tick(), uuid4()
    limiter = build(tick)
    limiter.admit(user, CHALLENGE)
    tick.now -= 1

    with pytest.raises(RuntimeError):
        limiter.admit(user, CHALLENGE)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "1", None])
def test_a_clock_without_a_finite_number_fails_closed(value: object) -> None:
    tick = Tick()
    limiter = build(tick)
    tick.now = value  # type: ignore[assignment]

    with pytest.raises(RuntimeError):
        limiter.admit(uuid4(), CHALLENGE)


def test_a_request_that_cannot_be_identified_is_not_admitted_as_someone() -> None:
    with pytest.raises(TypeError):
        build(Tick()).admit("not-a-uuid", CHALLENGE)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        build(Tick()).admit(uuid4(), "CHALLENGE")  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["window", "max_requests", "max_entries", "monotonic"])
def test_every_argument_is_required(name: str) -> None:
    arguments = {"window": WINDOW, "max_requests": 1, "max_entries": 1, "monotonic": Tick()}
    del arguments[name]

    with pytest.raises(TypeError):
        InProcessWalletRateLimit(**arguments)


@pytest.mark.parametrize(
    "changes",
    [
        {"window": timedelta(0)},
        {"window": timedelta(seconds=-1)},
        {"window": 10},
        {"max_requests": 0},
        {"max_requests": True},
        {"max_requests": 1.5},
        {"max_entries": 0},
        {"max_entries": -3},
        {"max_entries": None},
        {"monotonic": None},
    ],
)
def test_a_missing_or_invalid_configuration_refuses_to_build(changes: dict) -> None:
    arguments = {"window": WINDOW, "max_requests": 1, "max_entries": 1, "monotonic": Tick()} | changes

    with pytest.raises(LimiterConfigError):
        InProcessWalletRateLimit(**arguments)


def test_the_limiter_ships_no_default_number() -> None:
    import inspect

    parameters = inspect.signature(InProcessWalletRateLimit).parameters.values()
    assert all(parameter.default is inspect.Parameter.empty for parameter in parameters)
