"""C-FAUCET pure eligibility rule. No database: the lock, the facts query and the reservation are NOT_RUN here."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import pytest

from gpu_marketplace.chain_accounts.ports import (
    ClaimFacts,
    Eligibility,
    EligibilityRule,
    FaucetLimits,
    ReserveResult,
)
from gpu_marketplace.common.chain_values import MAX_UINT256, ChainValueError
from gpu_marketplace.faucet import eligibility

FXTC = 10**18
AMOUNT = 100 * FXTC
CAP = 100_000 * FXTC  # a test value: the release cap is PENDING_PARAMS
DAY = timedelta(hours=24)
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
TICK = timedelta(microseconds=1)
LIMITS = FaucetLimits(amount=AMOUNT, cooldown=DAY, daily_cap=CAP)

decide: EligibilityRule = eligibility.decide


def facts(account: datetime | None = None, wallet: datetime | None = None, claimed: int = 0) -> ClaimFacts:
    return ClaimFacts(account_last_claim_at=account, wallet_last_claim_at=wallet, claimed_in_epoch=claimed)


ELIGIBLE = Eligibility(ReserveResult.RESERVED, None)
CAP_REACHED = Eligibility(ReserveResult.CAP_REACHED, None)


def cooldown(until: datetime) -> Eligibility:
    return Eligibility(ReserveResult.COOLDOWN, until)


def test_a_first_claim_is_eligible() -> None:
    assert decide(facts(), LIMITS, NOW) == ELIGIBLE


@pytest.mark.parametrize(
    ("last", "expected"),
    (
        (NOW - DAY + TICK, cooldown(NOW + TICK)),
        (NOW - DAY, ELIGIBLE),  # exactly the 24th hour
        (NOW - DAY - TICK, ELIGIBLE),
        (NOW, cooldown(NOW + DAY)),
    ),
)
@pytest.mark.parametrize("who", ("account", "wallet"))
def test_the_cooldown_ends_exactly_after_24_hours(who: str, last: datetime, expected: Eligibility) -> None:
    assert decide(facts(**{who: last}), LIMITS, NOW) == expected


def test_a_second_wallet_of_the_same_account_waits_for_the_account() -> None:
    last = NOW - timedelta(hours=1)
    assert decide(facts(account=last, wallet=None), LIMITS, NOW) == cooldown(last + DAY)


def test_a_second_account_on_the_same_wallet_waits_for_the_wallet() -> None:
    last = NOW - timedelta(hours=1)
    assert decide(facts(account=None, wallet=last), LIMITS, NOW) == cooldown(last + DAY)


@pytest.mark.parametrize(("account_hours", "wallet_hours"), ((1, 5), (5, 1)))
def test_the_reported_time_is_when_both_cooldowns_have_passed(account_hours: int, wallet_hours: int) -> None:
    both = facts(account=NOW - timedelta(hours=account_hours), wallet=NOW - timedelta(hours=wallet_hours))
    assert decide(both, LIMITS, NOW) == cooldown(NOW - timedelta(hours=1) + DAY)


def test_one_passed_cooldown_does_not_hide_the_other() -> None:
    last = NOW - timedelta(hours=1)
    assert decide(facts(account=NOW - 2 * DAY, wallet=last), LIMITS, NOW) == cooldown(last + DAY)


@pytest.mark.parametrize(
    ("claimed", "expected"),
    (
        (CAP - AMOUNT - 1, ELIGIBLE),
        (CAP - AMOUNT, ELIGIBLE),  # the claim fills the cap exactly
        (CAP - AMOUNT + 1, CAP_REACHED),  # one base unit over
        (CAP, CAP_REACHED),
        (CAP + AMOUNT, CAP_REACHED),  # the cap was lowered after these claims
    ),
)
def test_the_daily_cap_is_counted_in_base_units(claimed: int, expected: Eligibility) -> None:
    assert decide(facts(claimed=claimed), LIMITS, NOW) == expected


def test_the_largest_uint256_amounts_stay_exact() -> None:
    limits = FaucetLimits(amount=1, cooldown=DAY, daily_cap=MAX_UINT256)
    assert decide(facts(claimed=MAX_UINT256 - 1), limits, NOW) == ELIGIBLE
    assert decide(facts(claimed=MAX_UINT256), limits, NOW) == CAP_REACHED


def test_a_cooldown_is_reported_before_the_cap() -> None:
    last = NOW - timedelta(hours=1)
    assert decide(facts(account=last, claimed=CAP), LIMITS, NOW) == cooldown(last + DAY)


@pytest.mark.parametrize("claimed", (-1, True, False, 1.0, float(AMOUNT), "0", None, MAX_UINT256 + 1))
def test_the_claimed_total_must_be_an_exact_base_unit_integer(claimed: object) -> None:
    with pytest.raises(ChainValueError, match="^claimed_in_epoch$"):
        decide(facts(claimed=claimed), LIMITS, NOW)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", (NOW.replace(tzinfo=None), NOW.date(), NOW.timestamp()))
def test_times_must_be_timezone_aware_datetimes(value: object) -> None:
    for field, arguments in (
        ("now", (facts(), LIMITS, value)),
        ("account_last_claim_at", (facts(account=value), LIMITS, NOW)),  # type: ignore[arg-type]
        ("wallet_last_claim_at", (facts(wallet=value), LIMITS, NOW)),  # type: ignore[arg-type]
    ):
        with pytest.raises(ChainValueError, match=f"^{field}$"):
            decide(*arguments)  # type: ignore[arg-type]


def test_now_is_required() -> None:
    with pytest.raises(ChainValueError, match="^now$"):
        decide(facts(), LIMITS, None)  # type: ignore[arg-type]


class Shifting(tzinfo):
    """A zone whose offset goes from +01:00 to +02:00 at 2026-03-29 02:00 wall time."""

    def utcoffset(self, when: datetime | None) -> timedelta:
        assert when is not None
        return timedelta(hours=2 if when.replace(tzinfo=None) >= datetime(2026, 3, 29, 2) else 1)


def test_the_cooldown_counts_elapsed_hours_when_the_zone_offset_changes() -> None:
    """A database session time zone with daylight saving must not shorten the 24 hours."""
    zone = Shifting()
    last = datetime(2026, 3, 28, 12, 0, tzinfo=zone)  # 11:00 UTC
    wall_clock_later = datetime(2026, 3, 29, 12, 0, tzinfo=zone)  # 10:00 UTC, 23 elapsed hours
    until = datetime(2026, 3, 29, 11, 0, tzinfo=UTC)
    assert decide(facts(account=last), LIMITS, wall_clock_later) == cooldown(until)
    assert decide(facts(account=last), LIMITS, until) == ELIGIBLE


def test_offsets_are_compared_as_instants() -> None:
    last = (NOW - DAY).astimezone(timezone(timedelta(hours=7)))
    assert decide(facts(account=last), LIMITS, NOW) == ELIGIBLE
    assert decide(facts(account=last), LIMITS, NOW - TICK) == cooldown(NOW)


@pytest.mark.parametrize(
    "change",
    (
        {"amount": 0},
        {"amount": True},
        {"amount": float(AMOUNT)},
        {"daily_cap": 0},
        {"daily_cap": AMOUNT - 1},
        {"daily_cap": float(CAP)},
        {"cooldown": timedelta(0)},
        {"cooldown": -DAY},
        {"cooldown": 86400},
    ),
)
def test_the_limits_the_rule_takes_cannot_be_built_from_bad_values(change: dict[str, object]) -> None:
    with pytest.raises(ChainValueError):
        FaucetLimits(**({"amount": AMOUNT, "cooldown": DAY, "daily_cap": CAP} | change))  # type: ignore[arg-type]


def test_the_rule_reads_no_clock_and_imports_no_database_or_api_code() -> None:
    tree = ast.parse(Path(eligibility.__file__).read_text(encoding="utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {name.name for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
    assert imported == {
        "__future__",
        "datetime",
        "gpu_marketplace.chain_accounts.ports",
        "gpu_marketplace.common.chain_values",
    }
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time"}
