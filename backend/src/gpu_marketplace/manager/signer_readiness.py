"""Manager-side G1 live-signer gate: one proof attempt into ``SignerReadiness`` (TV3).

Manager composition constructs the canonical verifier and active-key provider;
the full production root remains fail-closed until every required group factory
and readiness provider is present. Composition, scheduling, concurrency and
activation are TV1's; the key read provider is TV2's. Every budget is a required
argument (``PENDING_PARAMS``); none has a default.

Order of one attempt: take a monotonic mark; read the active-key snapshot with its
database time, which closes the Session before returning; fix ``proof_expires_at`` from
that time; send a fresh nonce; compare the response with the snapshot. The time since the
mark must stay below the TTL before the send and before readiness is granted (equal is
expired); this is conservative and never moves ``proof_expires_at``. No lock or Session is held across
HTTP. No application wall clock is used; ``monotonic`` only measures elapsed time. A
key change after the snapshot is caught by the under-lock recheck of ``TX-ALLOCATE``,
not here.

The attempt is two steps. ``read_key_snapshot`` is one whole database operation in the
shape ``ManagerResourceAdmission.submit_db`` calls (cleanup report sink first); ``prove``
does HTTP and verification and touches no database. A Manager composition runs the first
through ``submit_db`` and calls ``prove`` only after that operation succeeded and its
cleanup/outcome ownership settled. It submits ``prove`` through the same owner as DB-free
bounded work: the executor slot and operation registry remain owned while HTTP runs, while
the DB connection and DB capacity are already released. Managed composition must not use
``verify`` because it would reacquire keys outside admission; ``verify`` remains an inline
convenience for callers outside managed composition.

A failed proof is a ``SignerNotReady`` with a closed reason. A key read whose ownership or
cleanup is not settled is not one: it raises ``SignerKeyReadOwnershipFault``. No exception
text, key material, nonce, signature or body is returned or logged.
"""

from __future__ import annotations

import hashlib
import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.internal_auth.signer_proof_v1 import (
    NONCE_BYTES,
    parse_signer_proof_response_v1,
    signer_proof_message_v1,
    signer_proof_request_body_v1,
    verify_signer_proof_signature_v1,
)
from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.repositories.unit_of_work import Cleanup, TransactionOwnershipLost
from gpu_marketplace.result_verification.verifier_v1 import _unsafe_public_key_reason


@dataclass(frozen=True, slots=True)
class ActiveWorkerKeyV1:
    """One committed, non-retired ``worker_public_keys`` row, by value."""

    worker_id: UUID
    key_id: UUID
    public_key_raw: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class ActiveWorkerKeySnapshotV1:
    """The active rows and the trusted database time read with them.

    ``db_now`` is PostgreSQL ``clock_timestamp()``, aware and normalised to UTC.
    """

    db_now: datetime
    keys: tuple[ActiveWorkerKeyV1, ...]


class ActiveWorkerKeyReadPortV1(Protocol):
    """TV2's trusted active-key read (phase 2C section 7.2.1)."""

    def read_active_worker_keys(
        self, worker_id: UUID, *, report: UowCleanupReportSink | None = None
    ) -> ActiveWorkerKeySnapshotV1:
        """Return the Worker's committed rows with ``retired_at IS NULL``.

        One short read-only unit of work, committed or rolled back and its Session
        closed before returning. No ORM object, cursor or lazy value. ``db_now`` is
        ``clock_timestamp()`` read in that same unit of work, never an application
        clock. ``keys`` is ``()`` when there is none and holds at least two rows when
        two or more are active, so the caller can tell a rotation window apart. Raise
        when the read or its cleanup fails. Timeouts are the provider's required
        arguments.

        ``report`` is the operation-bound cleanup sink of ``DEC-P2A-DB-OWNERSHIP-01``. It
        is passed only when there is one; the provider hands it to its unit of work, which
        alone publishes the single report. The verifier never calls, wraps or keeps it.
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
    PROOF_EXPIRED = "proof_expired"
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


class SignerKeyReadOwnershipFault(Exception):
    """The key read did not settle its transaction ownership or cleanup. Not a "no proof"."""

    def __init__(self) -> None:
        super().__init__("signer key read ownership is unresolved")


@dataclass(frozen=True, slots=True)
class SignerKeyReadV1:
    """What one settled key read hands to ``prove``."""

    worker_id: UUID
    started: float  # monotonic mark taken before the read
    key: ActiveWorkerKeyV1 = field(repr=False)
    expires_at: datetime


class SignerReadinessVerifier:
    """Prove possession of a Worker's sole active key, once per call.

    Each call draws its own nonce, keeps it only on its stack and sends it once, so a
    nonce cannot be reused by a later call. ``nonce_lifetime_seconds`` runs from just
    before the send; ``proof_expires_at`` is the snapshot's ``db_now`` plus the TTL,
    so time spent on the exchange never extends it.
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
    ) -> None:
        if not callable(getattr(transport, "post_signer_proof", None)):
            raise TypeError("transport must provide post_signer_proof")
        if type(max_response_bytes) is not int or max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be a positive integer")
        self._keys = keys
        self._transport = transport
        self._proof_ttl_seconds = _positive_seconds("proof_ttl_seconds", proof_ttl_seconds)
        self._proof_ttl = timedelta(seconds=self._proof_ttl_seconds)
        self._nonce_lifetime = _positive_seconds("nonce_lifetime_seconds", nonce_lifetime_seconds)
        self._http_timeout = _positive_seconds("http_timeout_seconds", http_timeout_seconds)
        self._max_response_bytes = max_response_bytes
        self._retry_spacing = _positive_seconds("retry_spacing_seconds", retry_spacing_seconds)
        self._monotonic = monotonic

    def verify(self, worker_id: UUID) -> SignerProofOutcome:
        read = self.read_key_snapshot(None, worker_id)
        return read if type(read) is SignerNotReady else self.prove(read)

    def read_key_snapshot(
        self, report: UowCleanupReportSink | None, worker_id: UUID
    ) -> SignerKeyReadV1 | SignerNotReady:
        """The database step. Sends nothing."""
        if type(worker_id) is not UUID or worker_id.version != 4:
            raise ValueError("worker_id must be a UUIDv4")
        started = self._monotonic()  # before the snapshot, so elapsed time is never understated
        trusted = self._trusted_key(worker_id, report)
        if isinstance(trusted, SignerNotReadyReason):
            return SignerNotReady(worker_id, trusted, self._retry_spacing)
        return SignerKeyReadV1(worker_id, started, *trusted)

    def prove(self, read: SignerKeyReadV1) -> SignerProofOutcome:
        """The HTTP and verification step. Call only after the read's ownership is settled."""
        if type(read) is not SignerKeyReadV1:
            raise TypeError("prove takes the result of a successful key read")
        outcome = self._attempt(read)
        if isinstance(outcome, SignerNotReadyReason):
            return SignerNotReady(read.worker_id, outcome, self._retry_spacing)
        return outcome

    def _attempt(self, read: SignerKeyReadV1) -> SignerReadiness | SignerNotReadyReason:
        reason = SignerNotReadyReason
        worker_id, key, started = read.worker_id, read.key, read.started
        if self._ttl_spent(started):
            return reason.PROOF_EXPIRED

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
        if self._ttl_spent(started):
            return reason.PROOF_EXPIRED
        return SignerReadiness(
            worker_id=worker_id,
            key_id=key.key_id,
            public_key_fingerprint=hashlib.sha256(key.public_key_raw).hexdigest(),
            proof_expires_at=read.expires_at,
        )

    def _ttl_spent(self, started: float) -> bool:
        return self._monotonic() - started >= self._proof_ttl_seconds

    def _read_port(
        self, worker_id: UUID, report: UowCleanupReportSink | None
    ) -> object:
        """The port's answer, ``None`` for an ordinary failure, or an ownership fault."""
        try:
            if report is None:
                return self._keys.read_active_worker_keys(worker_id)
            return self._keys.read_active_worker_keys(worker_id, report=report)
        except Exception as error:
            unsettled = (
                isinstance(error, TransactionOwnershipLost)
                or getattr(error, "uow_cleanup", None) == Cleanup.UNRESOLVED
                # A port that cannot take the sink can never attest its cleanup.
                or (report is not None and isinstance(error, TypeError))
            )
        if unsettled:
            raise SignerKeyReadOwnershipFault()  # outside ``except``: no driver context
        return None

    def _trusted_key(
        self, worker_id: UUID, report: UowCleanupReportSink | None
    ) -> tuple[ActiveWorkerKeyV1, datetime] | SignerNotReadyReason:
        """The sole usable key and the proof expiry, both from one snapshot."""
        reason = SignerNotReadyReason
        snapshot = self._read_port(worker_id, report)
        if type(snapshot) is not ActiveWorkerKeySnapshotV1:
            return reason.KEY_SNAPSHOT_UNAVAILABLE
        db_now, rows = snapshot.db_now, snapshot.keys
        # A naive or offset time is a provider defect; never reinterpret it.
        if type(db_now) is not datetime or db_now.utcoffset() != timedelta(0):
            return reason.KEY_SNAPSHOT_UNAVAILABLE
        try:
            expires_at = db_now + self._proof_ttl
        except OverflowError:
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
        return key, expires_at
