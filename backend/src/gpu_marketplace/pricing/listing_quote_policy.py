"""Pure Listing-side D-QUOTE preflight using the shared D-PRICE calculator.

The facts must come from an authorized, authoritative Listing read. This
module does not establish Provider/wallet readiness, chain finality, intent
ownership, pinning, a quote signature or a public response. Those checks and
the final comparison belong to the reviewed transaction/port integration.
"""

from dataclasses import dataclass
from typing import Literal

from .amount import AmountCalculationError, calculate_amount_base_units


_MAX_BIGINT = 2**63 - 1


class QuoteListingRefusal(ValueError):
    """Internal refusal only; public error precedence and codes are not set here."""


@dataclass(frozen=True)
class ListingQuoteFacts:
    gpu_model: str
    vram_gb: int
    total_gpu_count: int
    status: Literal["ACTIVE", "PAUSED"]
    price_per_gpu_second_base_units: str | None
    listing_version: int
    price_version: int


@dataclass(frozen=True)
class PreparedListingQuote:
    listing: ListingQuoteFacts
    gpu_count: int
    duration_seconds: int
    amount_base_units: str


def _valid_version(value: object) -> bool:
    return type(value) is int and 1 <= value <= _MAX_BIGINT


def prepare_listing_quote(
    *,
    facts: ListingQuoteFacts,
    gpu_count: int,
    duration_seconds: int,
    token_supply_cap_base_units: str,
) -> PreparedListingQuote:
    """Price an ACTIVE Listing snapshot without reserving capacity or a Job.

    Available/free GPU count and execution-signing readiness are intentionally
    absent: neither is a funded quote guard. The manifest supplies the cap.
    """

    if (
        type(facts) is not ListingQuoteFacts
        or facts.status != "ACTIVE"
        or not _valid_version(facts.listing_version)
        or not _valid_version(facts.price_version)
    ):
        raise QuoteListingRefusal("LISTING_NOT_QUOTABLE")
    amount = calculate_amount_base_units(
        price_per_gpu_second_base_units=facts.price_per_gpu_second_base_units,
        gpu_count=gpu_count,
        duration_seconds=duration_seconds,
        total_gpu_count=facts.total_gpu_count,
        token_supply_cap_base_units=token_supply_cap_base_units,
    )
    return PreparedListingQuote(
        listing=facts,
        gpu_count=gpu_count,
        duration_seconds=duration_seconds,
        amount_base_units=amount,
    )


def listing_snapshot_still_current(
    prepared: PreparedListingQuote,
    current: ListingQuoteFacts,
    *,
    token_supply_cap_base_units: str,
) -> bool:
    """Fail closed on a changed Listing after signing, before quote publish.

    This compares only Listing-side terms. The caller must independently
    recheck the trusted Provider/registry/wallet facts and deadline under the
    approved fence. A boolean here is never sufficient to publish a quote.
    """

    if not (
        type(prepared) is PreparedListingQuote
        and type(current) is ListingQuoteFacts
        and current.status == "ACTIVE"
        and _valid_version(current.listing_version)
        and _valid_version(current.price_version)
        and prepared.listing == current
    ):
        return False
    try:
        amount = calculate_amount_base_units(
            price_per_gpu_second_base_units=current.price_per_gpu_second_base_units,
            gpu_count=prepared.gpu_count,
            duration_seconds=prepared.duration_seconds,
            total_gpu_count=current.total_gpu_count,
            token_supply_cap_base_units=token_supply_cap_base_units,
        )
    except AmountCalculationError:
        return False
    return amount == prepared.amount_base_units
