"""Explicit local Anvil composition for C-WALLET's approved HTTP routes.

The values are local TEST_PROFILE inputs, not defaults or production parameters.
The profile is loopback-only and cannot confer release readiness.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from urllib.parse import urlsplit

from gpu_marketplace.chain_accounts.siwe_v1 import STATEMENT_V1


class DisposableWalletProfileError(ValueError):
    """A fixed, redacted profile failure."""

    def __init__(self) -> None:
        super().__init__("Invalid explicit API Wallet TEST_PROFILE")


@dataclass(frozen=True, slots=True)
class DisposableWalletProfile:
    chain_id: int
    domain: str
    uri: str
    statement: str
    challenge_ttl_seconds: int
    max_body_bytes: int
    limiter_window_seconds: int
    limiter_max_requests: int
    limiter_max_entries: int

    def __post_init__(self) -> None:
        if self.chain_id != 31337:
            raise DisposableWalletProfileError()
        if type(self.statement) is not str or self.statement != STATEMENT_V1:
            raise DisposableWalletProfileError()
        for value in (
            self.challenge_ttl_seconds,
            self.max_body_bytes,
            self.limiter_window_seconds,
            self.limiter_max_requests,
            self.limiter_max_entries,
        ):
            if type(value) is not int or value < 1:
                raise DisposableWalletProfileError()
        if (
            self.challenge_ttl_seconds > 3600
            or self.max_body_bytes > 1_048_576
            or self.limiter_window_seconds > 86_400
            or self.limiter_max_requests > 1000
            or self.limiter_max_entries > 100_000
        ):
            raise DisposableWalletProfileError()
        try:
            parsed = urlsplit(self.uri)
            host = parsed.hostname
            if (
                type(self.domain) is not str
                or parsed.scheme != "http"
                or host not in {"127.0.0.1", "localhost", "::1"}
                or parsed.netloc != self.domain
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or (parsed.port is not None and not 1 <= parsed.port <= 65535)
            ):
                raise DisposableWalletProfileError()
        except (TypeError, ValueError, OverflowError):
            raise DisposableWalletProfileError() from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate field")
        values[key] = value
    return values


def load_disposable_wallet_profile(path: str | Path) -> DisposableWalletProfile:
    """Load one exact explicit TEST_PROFILE; never infer an absent parameter."""
    try:
        with Path(path).open("rb") as source:
            payload = source.read(64 * 1024 + 1)
        if len(payload) > 64 * 1024:
            raise ValueError("profile too large")
        root = json.loads(payload, object_pairs_hook=_unique_object)
        if type(root) is not dict or set(root) != {"profile", "wallet"} or root["profile"] != "TEST_PROFILE":
            raise ValueError("profile shape")
        wallet = root["wallet"]
        expected = {
            "chain_id",
            "domain",
            "uri",
            "statement",
            "challenge_ttl_seconds",
            "max_body_bytes",
            "limiter_window_seconds",
            "limiter_max_requests",
            "limiter_max_entries",
        }
        if type(wallet) is not dict or set(wallet) != expected:
            raise ValueError("wallet profile shape")
        if any(type(wallet[name]) is not str for name in ("domain", "uri", "statement")):
            raise ValueError("wallet profile text")
        if any(type(wallet[name]) is not int for name in expected - {"domain", "uri", "statement"}):
            raise ValueError("wallet profile integer")
        return DisposableWalletProfile(**wallet)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise DisposableWalletProfileError() from None
