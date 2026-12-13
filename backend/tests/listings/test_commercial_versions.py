"""D-LIST pure version planning; SQL/HTTP integration has separate gates."""

from dataclasses import replace

import pytest

from gpu_marketplace.listings.commercial_versions import (
    CommercialTerms,
    CommercialVersionError,
    plan_legacy_change,
    plan_versioned_change,
)


BASE = CommercialTerms(
    gpu_model="A100 simulated",
    vram_gb=80,
    total_gpu_count=4,
    status="ACTIVE",
    price_per_gpu_second_base_units=None,
)
MAX_BIGINT = 2**63 - 1


@pytest.mark.parametrize(
    ("replacement", "price_changed"),
    [
        ({"gpu_model": "H100 simulated"}, False),
        ({"vram_gb": 96}, False),
        ({"total_gpu_count": 6}, False),
        ({"status": "PAUSED"}, False),
        ({"price_per_gpu_second_base_units": "100"}, True),
    ],
)
def test_actual_commercial_change_bumps_only_applicable_versions(
    replacement: dict[str, object], price_changed: bool
) -> None:
    result = plan_versioned_change(
        before=BASE,
        after=replace(BASE, **replacement),
        listing_version=7,
        price_version=3,
        expected_listing_version="7",
    )
    assert result.commercial_changed
    assert result.price_changed is price_changed
    assert result.listing_version == 8
    assert result.price_version == (4 if price_changed else 3)


def test_noop_allocation_or_mock_only_change_does_not_bump() -> None:
    # Allocated count, updated_at and mock_price_per_hour deliberately are not
    # commercial terms. Their own writers must still use this plan under lock.
    result = plan_legacy_change(
        before=BASE, after=BASE, listing_version=7, price_version=3
    )
    assert not result.commercial_changed
    assert not result.price_changed
    assert (result.listing_version, result.price_version) == (7, 3)


def test_pause_then_resume_bumps_twice_without_touching_price() -> None:
    paused = replace(BASE, status="PAUSED")
    first = plan_legacy_change(
        before=BASE, after=paused, listing_version=1, price_version=1
    )
    second = plan_legacy_change(
        before=paused,
        after=BASE,
        listing_version=first.listing_version,
        price_version=first.price_version,
    )
    assert (second.listing_version, second.price_version) == (3, 1)


def test_price_change_and_clear_each_bump_both_versions() -> None:
    priced = replace(BASE, price_per_gpu_second_base_units="100")
    first = plan_versioned_change(
        before=BASE,
        after=priced,
        listing_version=1,
        price_version=1,
        expected_listing_version="1",
    )
    second = plan_versioned_change(
        before=priced,
        after=BASE,
        listing_version=first.listing_version,
        price_version=first.price_version,
        expected_listing_version="2",
    )
    assert (second.listing_version, second.price_version) == (3, 3)


@pytest.mark.parametrize("expected", ["0", "01", "+1", " 1", "1 ", "1.0", "١", "9223372036854775808", 1, True])
def test_funded_write_requires_canonical_bounded_expected_version(
    expected: object,
) -> None:
    with pytest.raises(CommercialVersionError, match="INVALID_EXPECTED_VERSION"):
        plan_versioned_change(
            before=BASE,
            after=BASE,
            listing_version=1,
            price_version=1,
            expected_listing_version=expected,  # type: ignore[arg-type]
        )


def test_stale_expected_version_rejects_even_noop() -> None:
    with pytest.raises(CommercialVersionError, match="STALE_LISTING_VERSION"):
        plan_versioned_change(
            before=BASE,
            after=BASE,
            listing_version=2,
            price_version=1,
            expected_listing_version="1",
        )


@pytest.mark.parametrize("versions", [(0, 1), (1, 0), (True, 1), (1, MAX_BIGINT + 1)])
def test_invalid_persisted_versions_fail_closed(versions: tuple[object, object]) -> None:
    with pytest.raises(CommercialVersionError, match="INVALID_STORED_VERSION"):
        plan_legacy_change(
            before=BASE,
            after=BASE,
            listing_version=versions[0],  # type: ignore[arg-type]
            price_version=versions[1],  # type: ignore[arg-type]
        )


def test_overflow_refused_only_for_the_counter_that_would_bump() -> None:
    unchanged = plan_legacy_change(
        before=BASE,
        after=BASE,
        listing_version=MAX_BIGINT,
        price_version=MAX_BIGINT,
    )
    assert unchanged.listing_version == MAX_BIGINT
    with pytest.raises(CommercialVersionError, match="LISTING_VERSION_OVERFLOW"):
        plan_legacy_change(
            before=BASE,
            after=replace(BASE, status="PAUSED"),
            listing_version=MAX_BIGINT,
            price_version=1,
        )
    with pytest.raises(CommercialVersionError, match="PRICE_VERSION_OVERFLOW"):
        plan_legacy_change(
            before=BASE,
            after=replace(BASE, price_per_gpu_second_base_units="100"),
            listing_version=1,
            price_version=MAX_BIGINT,
        )
