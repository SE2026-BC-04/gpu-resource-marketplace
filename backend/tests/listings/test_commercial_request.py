import pytest
from pydantic import ValidationError

from gpu_marketplace.listings.commercial_request import FundedPriceChange


def test_funded_price_change_preserves_exact_strings_and_clear():
    request = FundedPriceChange(
        expected_listing_version=str(2**63 - 1),
        price_per_gpu_second_base_units=str(2**256 - 1),
    )
    assert request.price_per_gpu_second_base_units == str(2**256 - 1)
    assert FundedPriceChange(
        expected_listing_version="1", price_per_gpu_second_base_units=None
    ).price_per_gpu_second_base_units is None


@pytest.mark.parametrize("version", [0, True, "", "0", "01", "+1", " 1", "1.0", str(2**63)])
def test_rejects_noncanonical_or_out_of_range_versions(version):
    with pytest.raises(ValidationError):
        FundedPriceChange(expected_listing_version=version, price_per_gpu_second_base_units="1")


@pytest.mark.parametrize("price", [0, True, "", "0", "01", "-1", "1.0", " 1", str(2**256)])
def test_rejects_noncanonical_or_out_of_range_price(price):
    with pytest.raises(ValidationError):
        FundedPriceChange(expected_listing_version="1", price_per_gpu_second_base_units=price)


def test_rejects_missing_price_and_unknown_fields():
    with pytest.raises(ValidationError):
        FundedPriceChange.model_validate({"expected_listing_version": "1"})
    with pytest.raises(ValidationError):
        FundedPriceChange.model_validate({
            "expected_listing_version": "1",
            "price_per_gpu_second_base_units": "1",
            "mock_price_per_hour": "1.00",
        })
