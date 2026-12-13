"""Pure D-LIST version planning for a validated, locked Listing snapshot.

This module neither reads the database nor defines an HTTP DTO. Callers must
validate/normalize terms (including the manifest-bounded funded unit price),
lock the authoritative Listing row, and apply the returned plan in that same
unit of work. The v1 path must use ``plan_legacy_change`` so existing writers
also invalidate stale commercial snapshots without a new wire precondition.
"""

import re
from dataclasses import dataclass
from typing import Literal


MAX_BIGINT = 2**63 - 1
_CANONICAL_VERSION = re.compile(r"[1-9][0-9]*\Z", re.ASCII)


class CommercialVersionError(ValueError):
    """Internal refusal; the HTTP error mapping is a separate API decision."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class CommercialTerms:
    """Already validated commercial fields, excluding telemetry and mock price."""

    gpu_model: str
    vram_gb: int
    total_gpu_count: int
    status: Literal["ACTIVE", "PAUSED"]
    price_per_gpu_second_base_units: str | None


@dataclass(frozen=True)
class CommercialVersionPlan:
    listing_version: int
    price_version: int
    commercial_changed: bool
    price_changed: bool


def _stored_version(value: object) -> int:
    if type(value) is not int or not 1 <= value <= MAX_BIGINT:
        raise CommercialVersionError("INVALID_STORED_VERSION")
    return value


def _expected_version(value: object) -> int:
    if (
        type(value) is not str
        or len(value) > 19
        or _CANONICAL_VERSION.fullmatch(value) is None
    ):
        raise CommercialVersionError("INVALID_EXPECTED_VERSION")
    expected = int(value)
    if expected > MAX_BIGINT:
        raise CommercialVersionError("INVALID_EXPECTED_VERSION")
    return expected


def _plan(
    *,
    before: CommercialTerms,
    after: CommercialTerms,
    listing_version: int,
    price_version: int,
) -> CommercialVersionPlan:
    if type(before) is not CommercialTerms or type(after) is not CommercialTerms:
        raise TypeError("commercial terms must be validated snapshots")
    current_listing = _stored_version(listing_version)
    current_price = _stored_version(price_version)
    commercial_changed = before != after
    price_changed = (
        before.price_per_gpu_second_base_units
        != after.price_per_gpu_second_base_units
    )
    if commercial_changed and current_listing == MAX_BIGINT:
        raise CommercialVersionError("LISTING_VERSION_OVERFLOW")
    if price_changed and current_price == MAX_BIGINT:
        raise CommercialVersionError("PRICE_VERSION_OVERFLOW")
    return CommercialVersionPlan(
        listing_version=current_listing + int(commercial_changed),
        price_version=current_price + int(price_changed),
        commercial_changed=commercial_changed,
        price_changed=price_changed,
    )


def plan_versioned_change(
    *,
    before: CommercialTerms,
    after: CommercialTerms,
    listing_version: int,
    price_version: int,
    expected_listing_version: str,
) -> CommercialVersionPlan:
    """Plan a funded/commercial write with a required optimistic precondition.

    Even a no-op rejects a stale expected version. This is a pure check only;
    the real writer must compare and bump atomically under the Listing lock.
    """

    current = _stored_version(listing_version)
    _stored_version(price_version)
    if _expected_version(expected_listing_version) != current:
        raise CommercialVersionError("STALE_LISTING_VERSION")
    return _plan(
        before=before,
        after=after,
        listing_version=current,
        price_version=price_version,
    )


def plan_legacy_change(
    *,
    before: CommercialTerms,
    after: CommercialTerms,
    listing_version: int,
    price_version: int,
) -> CommercialVersionPlan:
    """Plan an existing v1 writer without adding a new HTTP precondition.

    The v1 writer still has to bump a version for every actual commercial
    change; it must not bypass the shared Listing lock or atomic update.
    """

    return _plan(
        before=before,
        after=after,
        listing_version=listing_version,
        price_version=price_version,
    )
