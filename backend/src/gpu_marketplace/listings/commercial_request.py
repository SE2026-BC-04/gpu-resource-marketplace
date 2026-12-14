"""Internal preparation for a versioned funded-price write.

The HTTP route and error mapping require a separate agreed contract. The
caller must validate against the trusted token cap, authorize the Worker, and
compare and apply the version under the same database lock.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from gpu_marketplace.listings.commercial_versions import MAX_BIGINT


class FundedPriceChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_listing_version: Annotated[StrictStr, Field(pattern=r"^[1-9][0-9]{0,18}$")]
    price_per_gpu_second_base_units: Annotated[
        StrictStr, Field(pattern=r"^[1-9][0-9]{0,77}$")
    ] | None

    @field_validator("expected_listing_version")
    @classmethod
    def version_fits_bigint(cls, value: str) -> str:
        if int(value) > MAX_BIGINT:
            raise ValueError("version exceeds BIGINT")
        return value

    @field_validator("price_per_gpu_second_base_units")
    @classmethod
    def price_fits_uint256(cls, value: str | None) -> str | None:
        if value is not None and int(value) > 2**256 - 1:
            raise ValueError("price exceeds uint256")
        return value
