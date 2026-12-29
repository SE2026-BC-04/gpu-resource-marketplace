"""Explicit local Anvil TEST_PROFILE for a wallet-confirmed escrow payment.

This profile is intentionally separate from marketplace Job admission. It
issues a short-lived, fixed-value C-ESCROW quote only after checking the
configured disposable deployment and the live provider registry state.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit


class DisposableWalletPaymentProfileError(ValueError):
    def __init__(self) -> None:
        super().__init__("Invalid explicit Wallet Payment TEST_PROFILE")


_HEX_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\Z")
_HEX_BYTES32 = re.compile(r"0x[0-9a-fA-F]{64}\Z")


@dataclass(frozen=True, slots=True)
class DisposableWalletPaymentProfile:
    chain_id: int
    rpc_url: str
    token: str
    registry: str
    escrow: str
    deployment_id: str
    provider_ref: str
    quote_signer: str
    faucet_minter: str
    binder: str
    settlement: str
    amount_per_gpu_minute_base_units: int
    quote_ttl_seconds: int
    previous_payment: DisposableWalletPaymentProfile | None = None

    def __post_init__(self) -> None:
        if self.chain_id != 31337:
            raise DisposableWalletPaymentProfileError()
        parsed = urlsplit(self.rpc_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1", "host.docker.internal", "anvil"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.port is None
            or not 1 <= parsed.port <= 65535
        ):
            raise DisposableWalletPaymentProfileError()
        if any(not isinstance(value, str) or _HEX_ADDRESS.fullmatch(value) is None for value in (
            self.token, self.registry, self.escrow, self.quote_signer, self.faucet_minter, self.binder, self.settlement
        )):
            raise DisposableWalletPaymentProfileError()
        addresses = (
            self.token.lower(), self.registry.lower(), self.escrow.lower(), self.quote_signer.lower(),
            self.faucet_minter.lower(), self.binder.lower(), self.settlement.lower(),
        )
        if any(value == "0x" + "00" * 20 for value in addresses) or len(set(addresses)) != len(addresses):
            raise DisposableWalletPaymentProfileError()
        if _HEX_BYTES32.fullmatch(self.deployment_id) is None or _HEX_BYTES32.fullmatch(self.provider_ref) is None:
            raise DisposableWalletPaymentProfileError()
        if self.deployment_id == "0x" + "00" * 32 or self.provider_ref == "0x" + "00" * 32:
            raise DisposableWalletPaymentProfileError()
        if type(self.amount_per_gpu_minute_base_units) is not int or not 1 <= self.amount_per_gpu_minute_base_units <= 10**24:
            raise DisposableWalletPaymentProfileError()
        if type(self.quote_ttl_seconds) is not int or not 30 <= self.quote_ttl_seconds <= 3600:
            raise DisposableWalletPaymentProfileError()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate field")
        values[key] = value
    return values


def load_disposable_wallet_payment_profile(path: str | Path) -> DisposableWalletPaymentProfile:
    try:
        with Path(path).open("rb") as source:
            payload = source.read(64 * 1024 + 1)
        if len(payload) > 64 * 1024:
            raise ValueError("profile too large")
        root = json.loads(payload, object_pairs_hook=_unique_object)
        if type(root) is not dict or set(root) not in ({"profile", "payment"}, {"profile", "payment", "previous_payment"}) or root["profile"] != "TEST_PROFILE":
            raise ValueError("profile shape")
        active = _parse_payment(root["payment"])
        if "previous_payment" not in root:
            return active
        previous = _parse_payment(root["previous_payment"])
        if (
            previous.rpc_url != active.rpc_url
            or previous.deployment_id.lower() == active.deployment_id.lower()
            or previous.escrow.lower() == active.escrow.lower()
        ):
            raise ValueError("invalid historical deployment")
        return replace(active, previous_payment=previous)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise DisposableWalletPaymentProfileError() from None


def _parse_payment(payment: object) -> DisposableWalletPaymentProfile:
    expected = {
        "chain_id", "rpc_url", "token", "registry", "escrow", "deployment_id", "provider_ref",
        "quote_signer", "faucet_minter", "binder", "settlement", "amount_per_gpu_minute_base_units", "quote_ttl_seconds",
    }
    if type(payment) is not dict or set(payment) != expected:
        raise ValueError("payment shape")
    if any(type(payment[name]) is not str for name in expected - {"chain_id", "amount_per_gpu_minute_base_units", "quote_ttl_seconds"}):
        raise ValueError("payment text")
    if any(type(payment[name]) is not int for name in expected & {"chain_id", "amount_per_gpu_minute_base_units", "quote_ttl_seconds"}):
        raise ValueError("payment integer")
    return DisposableWalletPaymentProfile(**payment)
