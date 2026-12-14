"""The pure faucet eligibility rule, the ``EligibilityRule`` of the B04A ports.

The store gathers ``ClaimFacts`` under its lock and calls ``decide`` with database time. ``claimed_in_epoch`` is already
the total of the request's ``claim_epoch``, so the rule takes no epoch and reads no clock. The cooldown applies to the
account and to the wallet (C-ABI ``CONTRACTS.md`` section 3). The supply cap stays a manifest and contract check.
"""

from __future__ import annotations

from datetime import UTC, datetime

from gpu_marketplace.chain_accounts.ports import ClaimFacts, Eligibility, FaucetLimits, ReserveResult
from gpu_marketplace.common.chain_values import MAX_UINT256, require, require_int


def _instant(value: object, field: str) -> datetime:
    """UTC, so that elapsed time is counted: Python subtracts wall times when both values share one zone object."""
    require(isinstance(value, datetime) and value.utcoffset() is not None, field)
    return value.astimezone(UTC)


def decide(facts: ClaimFacts, limits: FaucetLimits, now: datetime) -> Eligibility:
    """``RESERVED`` means eligible. A claim is allowed again exactly one cooldown after the last one.

    When both apply, ``COOLDOWN`` is reported, with the time at which the account and the wallet are both free.
    """
    require_int(facts.claimed_in_epoch, "claimed_in_epoch", maximum=MAX_UINT256)
    current = _instant(now, "now")
    free_at = [
        _instant(last, field) + limits.cooldown
        for field, last in (
            ("account_last_claim_at", facts.account_last_claim_at),
            ("wallet_last_claim_at", facts.wallet_last_claim_at),
        )
        if last is not None
    ]
    if free_at and current < max(free_at):
        return Eligibility(ReserveResult.COOLDOWN, max(free_at))
    if facts.claimed_in_epoch + limits.amount > limits.daily_cap:
        return Eligibility(ReserveResult.CAP_REACHED, None)
    return Eligibility(ReserveResult.RESERVED, None)
