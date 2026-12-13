"""Pure D-PRICE calculation in the token's smallest integer unit.

This module has no manifest loader, persistence, quote signer or HTTP boundary.
The caller supplies the token cap from a separately validated manifest.
"""

import re


_CANONICAL_DECIMAL = re.compile(r"[1-9][0-9]{0,77}\Z", re.ASCII)
_MAX_INT32 = 2**31 - 1
_MAX_UINT256 = 2**256 - 1


class AmountCalculationError(ValueError):
    """Local calculation refusal; reasons are not public API error codes."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _positive_int32(value: object, reason: str) -> int:
    if type(value) is not int or not 1 <= value <= _MAX_INT32:
        raise AmountCalculationError(reason)
    return value


def _manifest_cap(value: object) -> int:
    if type(value) is not str or _CANONICAL_DECIMAL.fullmatch(value) is None:
        raise AmountCalculationError("INVALID_TOKEN_CAP")
    cap = int(value)
    if cap > _MAX_UINT256:
        raise AmountCalculationError("INVALID_TOKEN_CAP")
    return cap


def _unit_price(value: object, cap: int) -> int:
    if value is None:
        raise AmountCalculationError("PRICE_NOT_CONFIGURED")
    if value == "0":
        raise AmountCalculationError("PRICE_NOT_POSITIVE")
    if type(value) is not str or _CANONICAL_DECIMAL.fullmatch(value) is None:
        raise AmountCalculationError("INVALID_PRICE_FORMAT")
    price = int(value)
    if price > cap:
        raise AmountCalculationError("PRICE_ABOVE_CAP")
    return price


def calculate_amount_base_units(
    *,
    price_per_gpu_second_base_units: str | None,
    gpu_count: int,
    duration_seconds: int,
    total_gpu_count: int,
    token_supply_cap_base_units: str,
) -> str:
    """Return canonical base units for one server-owned Listing price snapshot.

    Each dimension is a positive int32 (with ``bool`` refused); requested GPUs
    cannot exceed the Listing total. Free capacity is intentionally not an
    input because a quote does not reserve GPUs. Multiplication is exact and
    range checking happens after multiplication, before any persistence/signing.
    """

    cap = _manifest_cap(token_supply_cap_base_units)
    price = _unit_price(price_per_gpu_second_base_units, cap)
    count = _positive_int32(gpu_count, "INVALID_GPU_COUNT")
    duration = _positive_int32(duration_seconds, "INVALID_DURATION")
    listing_total = _positive_int32(total_gpu_count, "INVALID_LISTING_TOTAL")
    if count > listing_total:
        raise AmountCalculationError("GPU_COUNT_EXCEEDS_LISTING_TOTAL")

    amount = price * count * duration
    if amount > min(_MAX_UINT256, cap):
        raise AmountCalculationError("AMOUNT_ABOVE_CAP")
    return str(amount)
