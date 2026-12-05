"""Manager-side G1 live-signer gate: one proof attempt into ``SignerReadiness`` (TV3).

Not wired: nothing in the Manager imports this module. Composition, scheduling,
caching, concurrency and activation are TV1's; the key read provider is TV2's.
Every budget is a required argument (``PENDING_PARAMS``); none has a default.

Order of one attempt: read the active-key snapshot, which closes its Session before
returning; send a fresh nonce; compare the response with the snapshot. No lock or
Session is held across HTTP. A key change after the snapshot is caught by the
under-lock recheck of ``TX-ALLOCATE``, not here.

Every failure is a ``SignerNotReady`` with a closed reason: no exception text, key
material, nonce, signature or body is returned or logged.
"""

from __future__ import annotations

import hashlib
import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.internal_auth.signer_proof_v1 import (
    NONCE_BYTES,
    parse_signer_proof_response_v1,
    signer_proof_message_v1,
    signer_proof_request_body_v1,
    verify_signer_proof_signature_v1,
)
from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.result_verification.verifier_v1 import _unsafe_public_key_reason


@dataclass(frozen=True, slots=True)
class ActiveWorkerKeyV1:
    """One committed, non-retired ``worker_public_keys`` row, by value."""

    worker_id: UUID
    key_id: UUID
    public_key_raw: bytes = field(repr=False)


class ActiveWorkerKeyReadPortV1(Protocol):
    """TV2's trusted active-key read (phase 2C section 7.2.1)."""

    def read_active_worker_keys(self, worker_id: UUID) -> tuple[ActiveWorkerKeyV1, ...]:
        """Return the Worker's committed rows with ``retired_at IS NULL``.

        One short read-only unit of work, committed or rolled back and its Session
        closed before returning. No ORM object, cursor or lazy value. Return ``()``
        when there is none and at least two rows when two or more are active, so the
        caller can tell a rotation window apart. Raise when the read or its cleanup
        fails. Timeouts are the provider's required arguments.
        """


@dataclass(frozen=True, slots=True)
class SignerProofHttpResponse:
    status: int
    body: bytes = field(repr=False)


class SignerProofTransport(Protocol):
    """TV1's Manager -> Simulator client for ``POST /internal/v1/signer-proof``."""

    def post_signer_proof(
        self, *, body: bytes, timeout_seconds: float, max_response_bytes: int
    ) -> SignerProofHttpResponse:
        """Send ``body`` once as ``application/json`` with the Manager dispatch Bearer.

        ``timeout_seconds`` bounds the whole exchange and raises ``TimeoutError``.
        Stop reading once the body exceeds ``max_response_bytes`` and return at most
        one byte more than that, so the excess is visible. Follow no redirect, retry
        nothing and never log the token or either body.
        """


class SignerNotReadyReason(StrEnum):
    KEY_SNAPSHOT_UNAVAILABLE = "key_snapshot_unavailable"
    NO_ACTIVE_KEY = "no_active_key"
    MULTIPLE_ACTIVE_KEYS = "multiple_active_keys"
    TRUSTED_KEY_UNUSABLE = "trusted_key_unusable"
    HTTP_TIMEOUT = "http_timeout"
    HTTP_FAILED = "http_failed"
    AUTHENTICATION_REFUSED = "authentication_refused"
    KEY_BUNDLE_NOT_FOUND = "key_bundle_not_found"
    REQUEST_REFUSED = "request_refused"
    SIGNER_UNAVAILABLE = "signer_unavailable"
    UNEXPECTED_STATUS = "unexpected_status"
    NONCE_EXPIRED = "nonce_expired"
    RESPONSE_TOO_LARGE = "response_too_large"
    RESPONSE_INVALID = "response_invalid"
    WORKER_MISMATCH = "worker_mismatch"
    KEY_ID_MISMATCH = "key_id_mismatch"
    SIGNATURE_INVALID = "signature_invalid"


@dataclass(frozen=True, slots=True)
class SignerNotReady:
    """No proof. ``retry_after_seconds`` is the configured spacing; the caller schedules."""

    worker_id: UUID
    reason: SignerNotReadyReason
    retry_after_seconds: float


SignerProofOutcome = SignerReadiness | SignerNotReady

_STATUS_REASONS = {
    401: SignerNotReadyReason.AUTHENTICATION_REFUSED,
    404: SignerNotReadyReason.KEY_BUNDLE_NOT_FOUND,
    422: SignerNotReadyReason.REQUEST_REFUSED,
    503: SignerNotReadyReason.SIGNER_UNAVAILABLE,
}


def _positive_seconds(name: str, value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number of seconds")
    return value


class SignerReadinessVerifier:
    """Prove possession of a Worker's sole active key, once per call.

    Each call draws its own nonce, keeps it only on its stack and sends it once, so a
    nonce cannot be reused by a later call. ``nonce_lifetime_seconds`` runs from just
    before the send; ``proof_expires_at`` is the verification instant plus the TTL.
    ``utc_now`` must share the database's time domain (single host in the MVP).
    """

    def __init__(
        self,
        *,
        keys: ActiveWorkerKeyReadPortV1,
        transport: SignerProofTransport,
        proof_ttl_seconds: float,
        nonce_lifetime_seconds: float,
        http_timeout_seconds: float,
        max_response_bytes: int,
        retry_spacing_seconds: float,
        monotonic: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer")
        self._keys = keys
        self._transport = transport
        self._proof_ttl = timedelta(
            seconds=_positive_seconds("proof_ttl_seconds", proof_ttl_seconds)
        )
        self._nonce_lifetime = _positive_seconds("nonce_lifetime_seconds", nonce_lifetime_seconds)
        self._http_timeout = _positive_seconds("http_timeout_seconds", http_timeout_seconds)
        self._max_response_bytes = max_response_bytes
        self._retry_spacing = _positive_seconds("retry_spacing_seconds", retry_spacing_seconds)
        self._monotonic = monotonic
        self._utc_now = utc_now

    def verify(self, worker_id: UUID) -> SignerProofOutcome:
        if type(worker_id) is not UUID or worker_id.version != 4:
            raise ValueError("worker_id must be a UUIDv4")
        outcome = self._attempt(worker_id)
        if isinstance(outcome, SignerNotReadyReason):
            return SignerNotReady(worker_id, outcome, self._retry_spacing)
        return outcome

    def _attempt(self, worker_id: UUID) -> SignerReadiness | SignerNotReadyReason:
        reason = SignerNotReadyReason
        key = self._sole_active_key(worker_id)
        if isinstance(key, SignerNotReadyReason):
            return key

        nonce = secrets.token_bytes(NONCE_BYTES)
        body = signer_proof_request_body_v1(worker_id, nonce)
        sent_at = self._monotonic()
        try:
            response = self._transport.post_signer_proof(
                body=body,
                timeout_seconds=self._http_timeout,
                max_response_bytes=self._max_response_bytes,
            )
        except TimeoutError:
            return reason.HTTP_TIMEOUT
        except Exception:
            return reason.HTTP_FAILED
        if self._monotonic() - sent_at >= self._nonce_lifetime:
            return reason.NONCE_EXPIRED
        if (
            type(response) is not SignerProofHttpResponse
            or type(response.status) is not int
            or type(response.body) is not bytes
        ):
            return reason.HTTP_FAILED
        if response.status != 200:
            return _STATUS_REASONS.get(response.status, reason.UNEXPECTED_STATUS)
        if len(response.body) > self._max_response_bytes:
            return reason.RESPONSE_TOO_LARGE

        proof = parse_signer_proof_response_v1(response.body)
        if proof is None:
            return reason.RESPONSE_INVALID
        if proof.worker_id != worker_id:
            return reason.WORKER_MISMATCH
        if proof.key_id != key.key_id:
            return reason.KEY_ID_MISMATCH
        # The response carries no nonce or fingerprint: the signature binds the nonce
        # sent here to the registered key whose fingerprint is reported below.
        message = signer_proof_message_v1(worker_id, key.key_id, nonce)
        if not verify_signer_proof_signature_v1(key.public_key_raw, message, proof.signature_raw):
            return reason.SIGNATURE_INVALID
        return SignerReadiness(
            worker_id=worker_id,
            key_id=key.key_id,
            public_key_fingerprint=hashlib.sha256(key.public_key_raw).hexdigest(),
            proof_expires_at=self._utc_now() + self._proof_ttl,
        )

    def _sole_active_key(self, worker_id: UUID) -> ActiveWorkerKeyV1 | SignerNotReadyReason:
        reason = SignerNotReadyReason
        try:
            rows = self._keys.read_active_worker_keys(worker_id)
        except Exception:
            return reason.KEY_SNAPSHOT_UNAVAILABLE
        if type(rows) is not tuple or any(
            type(row) is not ActiveWorkerKeyV1 or row.worker_id != worker_id for row in rows
        ):
            return reason.KEY_SNAPSHOT_UNAVAILABLE
        if not rows:
            return reason.NO_ACTIVE_KEY
        if len(rows) > 1:
            return reason.MULTIPLE_ACTIVE_KEYS
        key = rows[0]
        # Same screen as result verification: a small-order key accepts forged signatures.
        if (
            type(key.key_id) is not UUID
            or key.key_id.version != 4
            or type(key.public_key_raw) is not bytes
            or len(key.public_key_raw) != 32
            or _unsafe_public_key_reason(key.public_key_raw) is not None
        ):
            return reason.TRUSTED_KEY_UNUSABLE
        return key
