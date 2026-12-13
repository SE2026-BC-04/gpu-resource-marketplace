"""Focused D-QUOTE preparation tests on trusted Listing facts only."""

from dataclasses import replace

import pytest

from gpu_marketplace.pricing.amount import AmountCalculationError
from gpu_marketplace.pricing.listing_quote_policy import (
    ListingQuoteFacts,
    QuoteListingRefusal,
    listing_snapshot_still_current,
    prepare_listing_quote,
)


FACTS = ListingQuoteFacts(
    gpu_model="A100 simulated",
    vram_gb=80,
    total_gpu_count=4,
    status="ACTIVE",
    price_per_gpu_second_base_units="100",
    listing_version=3,
    price_version=2,
)


def prepare(facts: ListingQuoteFacts = FACTS, *, count: int = 2):
    return prepare_listing_quote(
        facts=facts,
        gpu_count=count,
        duration_seconds=60,
        token_supply_cap_base_units="1000000",
    )


def still_current(prepared, current: ListingQuoteFacts = FACTS) -> bool:
    return listing_snapshot_still_current(
        prepared, current, token_supply_cap_base_units="1000000"
    )


def test_preflight_uses_exact_d_price_and_copies_commercial_snapshot() -> None:
    result = prepare()
    assert result.amount_base_units == "12000"
    assert result.gpu_count == 2
    assert result.duration_seconds == 60
    assert result.listing == FACTS
    assert still_current(result)


def test_preflight_accepts_total_not_free_capacity() -> None:
    # No allocated/free count is an input; quote is not a reservation.
    assert prepare(count=4).amount_base_units == "24000"


@pytest.mark.parametrize("status", ["PAUSED", "UNKNOWN"])
def test_nonactive_listing_fails_closed(status: str) -> None:
    with pytest.raises(QuoteListingRefusal):
        prepare(replace(FACTS, status=status))  # type: ignore[arg-type]


@pytest.mark.parametrize("versions", [(0, 1), (1, 0), (True, 1), (1, 2**63)])
def test_invalid_commercial_versions_fail_closed(versions: tuple[object, object]) -> None:
    with pytest.raises(QuoteListingRefusal):
        prepare(
            replace(
                FACTS,
                listing_version=versions[0],  # type: ignore[arg-type]
                price_version=versions[1],  # type: ignore[arg-type]
            )
        )


def test_unpriced_listing_cannot_be_quoted() -> None:
    with pytest.raises(AmountCalculationError, match="PRICE_NOT_CONFIGURED"):
        prepare(replace(FACTS, price_per_gpu_second_base_units=None))


@pytest.mark.parametrize("count", [0, 5, True])
def test_invalid_or_above_total_gpu_count_is_refused(count: object) -> None:
    with pytest.raises(AmountCalculationError):
        prepare(count=count)  # type: ignore[arg-type]


def test_amount_above_manifest_cap_is_refused_without_rounding() -> None:
    with pytest.raises(AmountCalculationError, match="AMOUNT_ABOVE_CAP"):
        prepare(replace(FACTS, price_per_gpu_second_base_units="100000"))


@pytest.mark.parametrize(
    "change",
    [
        {"listing_version": 4},
        {"price_version": 3},
        {"gpu_model": "H100 simulated"},
        {"vram_gb": 96},
        {"total_gpu_count": 5},
        {"status": "PAUSED"},
        {"price_per_gpu_second_base_units": "101"},
    ],
)
def test_changed_listing_snapshot_must_not_publish_old_quote(
    change: dict[str, object],
) -> None:
    prepared = prepare()
    assert not still_current(prepared, replace(FACTS, **change))


def test_invalid_current_snapshot_cannot_match() -> None:
    prepared = prepare()
    assert not still_current(prepared, replace(FACTS, listing_version=True))


def test_modified_amount_is_refused_before_publish() -> None:
    prepared = prepare()
    assert not still_current(replace(prepared, amount_base_units="11999"))
