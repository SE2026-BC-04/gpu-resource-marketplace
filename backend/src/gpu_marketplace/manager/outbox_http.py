"""Authenticated Manager-to-Simulator transport and Outbox outcome policy.

The adapter sends only a committed FencedClaim, never a claim operation's
unknown result. Transport responses contain no raw body in the returned
observation. Request/response byte limits are required inputs; deployment
values are not selected here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit

import httpx

from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    Exhausted,
    FencedClaim,
    RetryAfter,
    SettlementDecision,
)
from gpu_marketplace.repositories.outbox_repair import RepairClaimed

DispatchClaim = FencedClaim | RepairClaimed

_DISPATCH_PATH = "/internal/v1/executions"
_TOTAL_TIMEOUT_SECONDS = 5.0
_CONNECT_TIMEOUT_SECONDS = 2.0
_AUTH_RECOVERY_SECONDS = 30
_DISPATCH_FIELDS = frozenset(
    {
        "outbox_event_id",
        "job_id",
        "attempt_id",
        "worker_id",
        "listing_id",
        "gpu_count",
        "duration_seconds",
        "simulation_input",
        "finish_due_at",
        "hard_deadline_at",
    }
)


class DispatchObservationKind(StrEnum):
    ACCEPTED = "accepted"
    AUTH_RECOVERY = "auth_recovery"
    RETRYABLE = "retryable"
    UNKNOWN_ACCEPTANCE = "unknown_acceptance"
    PERMANENT = "permanent"


@dataclass(frozen=True, slots=True)
class DispatchObservation:
    """Redacted transport result; it never retains the remote response body."""

    kind: DispatchObservationKind
    status_code: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, DispatchObservationKind):
            raise TypeError("kind must be a DispatchObservationKind")
        if self.status_code is not None and (
            type(self.status_code) is not int or not 100 <= self.status_code <= 599
        ):
            raise ValueError("status_code must be an HTTP status or None")


class SimulatorDispatchHttpAdapter:
    """Send one fenced Outbox payload to the internal Simulator endpoint.

    A real HTTPX transport is constructed per dispatch and closed before this
    call returns. Supplying a custom transport is restricted to explicit
    isolated tests. No redirect is followed, so the Manager credential cannot
    be forwarded to another origin.
    """

    def __init__(
        self,
        *,
        base_url: str,
        config: ManagerPhase2Config,
        max_request_bytes: int,
        max_response_bytes: int,
        transport: httpx.AsyncBaseTransport | None = None,
        isolated_test_only: bool = False,
    ) -> None:
        if type(config) is not ManagerPhase2Config:
            raise TypeError("config must be a validated ManagerPhase2Config")
        parsed = urlsplit(base_url) if isinstance(base_url, str) else None
        if (
            parsed is None
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("base_url must be an origin without credentials or path")
        for name, value in (
            ("max_request_bytes", max_request_bytes),
            ("max_response_bytes", max_response_bytes),
        ):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if transport is not None and isolated_test_only is not True:
            raise ValueError("custom HTTP transports require isolated_test_only")
        if isolated_test_only and transport is None:
            raise ValueError("isolated_test_only requires a test transport")

        self._url = f"{base_url.rstrip('/')}{_DISPATCH_PATH}"
        self._token = config.dispatch_token.get_secret_value()
        self._max_request_bytes = max_request_bytes
        self._max_response_bytes = max_response_bytes
        self._transport = transport

    async def __call__(self, claim: DispatchClaim) -> DispatchObservation:
        if type(claim) not in {FencedClaim, RepairClaimed}:
            raise TypeError(
                "dispatch requires a committed claim (FencedClaim or RepairClaimed)"
            )
        try:
            payload = claim.payload()
            if (
                type(payload) is not dict
                or frozenset(payload) != _DISPATCH_FIELDS
                or (
                    type(claim) is RepairClaimed
                    and payload.get("outbox_event_id") != str(claim.event_id)
                )
                or payload.get("attempt_id") != str(claim.attempt_id)
                or payload.get("simulation_input") != {"workload_profile": "demo-v1"}
            ):
                return DispatchObservation(DispatchObservationKind.PERMANENT)
            if type(claim) is RepairClaimed:
                persisted_deadline = payload.get("hard_deadline_at")
                if (
                    type(claim.payload_json) is not str
                    or not isinstance(persisted_deadline, str)
                    or not isinstance(claim.hard_deadline_at, datetime)
                    or claim.hard_deadline_at.utcoffset() is None
                ):
                    return DispatchObservation(DispatchObservationKind.PERMANENT)
                parsed_deadline = datetime.fromisoformat(
                    persisted_deadline.replace("Z", "+00:00")
                )
                if (
                    parsed_deadline.utcoffset() is None
                    or parsed_deadline != claim.hard_deadline_at
                ):
                    return DispatchObservation(DispatchObservationKind.PERMANENT)
                # The D-19 provider supplied the detached persisted JSONB
                # representation. Send those exact bytes without rewriting the
                # same Job/Attempt/Event dispatch payload.
                body = claim.payload_json.encode("utf-8")
            else:
                body = json.dumps(
                    payload,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError):
            return DispatchObservation(DispatchObservationKind.PERMANENT)

        if len(body) > self._max_request_bytes:
            return DispatchObservation(DispatchObservationKind.PERMANENT)

        timeout = httpx.Timeout(
            _TOTAL_TIMEOUT_SECONDS,
            connect=_CONNECT_TIMEOUT_SECONDS,
        )
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=timeout,
                follow_redirects=False,
                trust_env=False,
                headers={"Accept-Encoding": "identity"},
            ) as client:
                async with asyncio.timeout(_TOTAL_TIMEOUT_SECONDS):
                    async with client.stream(
                        "POST",
                        self._url,
                        content=body,
                        headers={
                            "Authorization": f"Bearer {self._token}",
                            "Content-Type": "application/json",
                        },
                    ) as response:
                        status = response.status_code
                        if status == 202:
                            content = await _read_bounded(
                                response,
                                max_bytes=self._max_response_bytes,
                            )
                            if content is None:
                                return DispatchObservation(
                                    DispatchObservationKind.UNKNOWN_ACCEPTANCE,
                                    status,
                                )
                            if _accepted_response(content, claim):
                                return DispatchObservation(
                                    DispatchObservationKind.ACCEPTED,
                                    status,
                                )
                            return DispatchObservation(
                                DispatchObservationKind.UNKNOWN_ACCEPTANCE,
                                status,
                            )
                        return _status_observation(status)
        except (httpx.RequestError, TimeoutError):
            # The Simulator may have accepted the request before the connection
            # failed. Retrying the same immutable claim is the approved recovery.
            return DispatchObservation(DispatchObservationKind.RETRYABLE)


def decide_dispatch_observation(
    claim: FencedClaim,
    observation: DispatchObservation | DispatchDeadlineElapsed,
) -> SettlementDecision:
    """Map transport facts to ADR-005 settlement without treating 202 as result."""

    if type(claim) is not FencedClaim:
        raise TypeError("claim must be a FencedClaim")
    if type(observation) is DispatchDeadlineElapsed:
        return Exhausted()
    if type(observation) is not DispatchObservation:
        raise TypeError("observation must be a typed dispatch result")
    if observation.kind is DispatchObservationKind.ACCEPTED:
        return Acknowledged()
    if observation.kind is DispatchObservationKind.AUTH_RECOVERY:
        return RetryAfter(timedelta(seconds=_AUTH_RECOVERY_SECONDS))
    if observation.kind in {
        DispatchObservationKind.RETRYABLE,
        DispatchObservationKind.UNKNOWN_ACCEPTANCE,
    }:
        attempts = claim.delivery_attempts
        if type(attempts) is not int or attempts < 1:
            raise ValueError("delivery_attempts must be a positive integer")
        seconds = (2, 4, 8, 16, 30)[min(attempts, 5) - 1]
        return RetryAfter(timedelta(seconds=seconds))
    return Exhausted()


def _status_observation(status: int) -> DispatchObservation:
    if status in {401, 403}:
        return DispatchObservation(DispatchObservationKind.AUTH_RECOVERY, status)
    if status in {408, 429} or 500 <= status <= 599:
        return DispatchObservation(DispatchObservationKind.RETRYABLE, status)
    if 200 <= status <= 299:
        # Only the exact 202 contract is an ACK; every other 2xx is ambiguous.
        return DispatchObservation(DispatchObservationKind.UNKNOWN_ACCEPTANCE, status)
    return DispatchObservation(DispatchObservationKind.PERMANENT, status)


async def _read_bounded(
    response: httpx.Response,
    *,
    max_bytes: int,
) -> bytes | None:
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > max_bytes:
            return None
        data.extend(chunk)
    return bytes(data)


def _accepted_response(content: bytes, claim: DispatchClaim) -> bool:
    try:
        value = json.loads(
            content.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, TypeError, RecursionError):
        return False
    return (
        type(value) is dict
        and set(value) == {"attempt_id", "accepted"}
        and value.get("attempt_id") == str(claim.attempt_id)
        and value.get("accepted") is True
    )


def _unique_object(pairs: Sequence[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise ValueError("invalid JSON constant")
