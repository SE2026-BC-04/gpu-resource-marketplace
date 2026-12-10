"""Strict input for the API's opt-in disposable callback integration profile."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path


class DisposableCallbackProfileError(ValueError):
    """A fixed, redacted profile failure."""

    def __init__(self) -> None:
        super().__init__("Invalid explicit API callback TEST_PROFILE")


@dataclass(frozen=True, slots=True)
class DisposableCallbackProfile:
    max_bytes: int
    max_depth: int
    lock_timeout_ms: int
    statement_timeout_ms: int
    max_in_flight: int
    shutdown_timeout_seconds: float

    def __post_init__(self) -> None:
        integers = (
            self.max_bytes,
            self.max_depth,
            self.lock_timeout_ms,
            self.statement_timeout_ms,
            self.max_in_flight,
        )
        if any(type(value) is not int or value < 1 for value in integers):
            raise DisposableCallbackProfileError()
        if (
            self.max_bytes > 1_048_576
            or self.max_depth > 128
            or self.lock_timeout_ms > 300_000
            or self.statement_timeout_ms > 300_000
            or self.max_in_flight > 1024
        ):
            raise DisposableCallbackProfileError()
        if self.lock_timeout_ms >= self.statement_timeout_ms:
            raise DisposableCallbackProfileError()
        if (
            type(self.shutdown_timeout_seconds) not in (int, float)
            or not math.isfinite(self.shutdown_timeout_seconds)
            or self.shutdown_timeout_seconds <= 0
            or self.shutdown_timeout_seconds > 300
        ):
            raise DisposableCallbackProfileError()


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate field")
        values[key] = value
    return values


def load_disposable_callback_profile(path: str | Path) -> DisposableCallbackProfile:
    """Load the exact TEST_PROFILE shape; no runtime values are inferred."""
    try:
        with Path(path).open("rb") as source:
            payload = source.read(64 * 1024 + 1)
        if len(payload) > 64 * 1024:
            raise ValueError("profile too large")
        root = json.loads(payload, object_pairs_hook=_unique_object)
        if type(root) is not dict or set(root) != {"profile", "callback"}:
            raise ValueError("profile shape")
        if root["profile"] != "TEST_PROFILE":
            raise ValueError("profile kind")
        callback = root["callback"]
        expected = {
            "max_bytes",
            "max_depth",
            "lock_timeout_ms",
            "statement_timeout_ms",
            "max_in_flight",
            "shutdown_timeout_seconds",
        }
        if type(callback) is not dict or set(callback) != expected:
            raise ValueError("callback shape")
        return DisposableCallbackProfile(**callback)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise DisposableCallbackProfileError() from None
