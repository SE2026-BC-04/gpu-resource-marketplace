"""Immutable trusted snapshot contract for V-OUT context and key reads (TV3-P2C-12).

PROPOSED_FOR_ACK: no type, Protocol or method name below is frozen. The documents name
the layer "trusted key-read adapter" (Phase 2C section 7.2.1) and give no Python
interface (P2B_UOW_INTERFACES B-IF-07 / B-IF-08), so every Python name here is
**pending TV2**.

Boundary (Phase 2C section 7.2.1): TV2's adapter reads, in one short read-only
transaction, the committed Inbox row, the trusted context and the key row the signed
payload names (active or retired, section 6.6.3). It commits or rolls back and closes
its Session **before** the snapshot leaves it, and only then is the verifier called.
This module is pure: no database, Session, HTTP, clock, file or logging, and it
writes nothing.

Obligations of the adapter:

- The signed ``key_id`` is not a column of ``result_inbox``; obtain it with
  ``verifier_v1.read_signed_key_id_v1`` and let its ``SignedV1VerificationFault``
  propagate unchanged.
- Look the key up by ``key_id`` (its primary key), **not** filtered by Worker, so that
  a row of another Worker is answered ``KEY_WORKER_MISMATCH`` by the verifier.
- ``KEY_ABSENT`` only for a definitive "no row" answer. A database error, timeout,
  permission error, unreadable row, or an Inbox row or context that cannot be read
  raises ``TrustedReadUnavailableV1``; the row stays ``PENDING`` (section 7.9 R1).
- Hand over plain values only: no ORM object, cursor, Session or lazy handle.

The snapshot may be stale when it is used. TV2's under-lock recheck is authoritative
(B-IF-07); nothing here replaces it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from gpu_marketplace.result_verification.verifier_v1 import (
    EvidenceIntegrityError,
    KeyAbsentV1,
    RejectedV1Receipt,
    SignedV1VerificationFault,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    verify_signed_result_v1,
)


class TrustedReadUnavailableV1(Exception):
    """The trusted rows could not be read. Not a verdict: no verification, no write.

    "DependencyUnavailable"-like and secret-free; the message is fixed.
    """

    def __init__(self) -> None:
        super().__init__("TRUSTED_READ_UNAVAILABLE")


def _require_type(value: object, expected: type, name: str) -> None:
    # Exact types: a subclass or a mutable look-alike could change after the read.
    if type(value) is not expected:
        raise TypeError(f"{name} must be exactly {expected.__name__}")


@dataclass(frozen=True, slots=True)
class InboxCandidateSnapshotV1:
    """The committed ``result_inbox`` row to verify.

    A bound ``PENDING`` row with a NULL ``result_id`` is an invariant break (B-IF-07
    item 9): it cannot be represented here, so the adapter must not verify it.
    The stored hash is not recomputed here; the verifier checks it.
    """

    inbox_id: UUID
    result_id: UUID
    envelope_sha256: bytes
    original_envelope_raw: bytes = field(repr=False)
    bound_job_id: UUID
    bound_attempt_id: UUID
    received_at: datetime

    def __post_init__(self) -> None:
        for name in ("inbox_id", "result_id", "bound_job_id", "bound_attempt_id"):
            _require_type(getattr(self, name), UUID, name)
        _require_type(self.envelope_sha256, bytes, "envelope_sha256")
        if len(self.envelope_sha256) != 32:
            raise ValueError("envelope_sha256 must be exactly 32 bytes")
        _require_type(self.original_envelope_raw, bytes, "original_envelope_raw")
        _require_type(self.received_at, datetime, "received_at")
        if self.received_at.utcoffset() is None:
            raise ValueError("received_at must be timezone-aware")


@dataclass(frozen=True, slots=True)
class TrustedContextSnapshotV1:
    """Job, attempt, Worker and Listing from trusted rows, never from the signed payload."""

    job_id: UUID
    attempt_id: UUID
    worker_id: UUID
    listing_id: UUID

    def __post_init__(self) -> None:
        for name in ("job_id", "attempt_id", "worker_id", "listing_id"):
            _require_type(getattr(self, name), UUID, name)


@dataclass(frozen=True, slots=True)
class VerificationSnapshotV1:
    """Everything one verification needs, taken in one read."""

    inbox: InboxCandidateSnapshotV1
    context: TrustedContextSnapshotV1
    key: TrustedWorkerKeyV1 | KeyAbsentV1

    def __post_init__(self) -> None:
        _require_type(self.inbox, InboxCandidateSnapshotV1, "inbox")
        _require_type(self.context, TrustedContextSnapshotV1, "context")
        if type(self.key) is TrustedWorkerKeyV1:
            # The verifier's type does not constrain this field; a mutable buffer must not enter.
            _require_type(self.key.public_key_raw, bytes, "public_key_raw")
        elif type(self.key) is not KeyAbsentV1:
            raise TypeError("key must be a TrustedWorkerKeyV1 or KEY_ABSENT")


class TrustedVerificationReadPortV1(Protocol):
    """TV2's trusted read adapter (PROPOSED_FOR_ACK; names pending TV2)."""

    def read_verification_snapshot(self, inbox_id: UUID) -> VerificationSnapshotV1:
        """Return the snapshot, with every transaction and Session already closed.

        Raises ``TrustedReadUnavailableV1`` when the rows cannot be read, or the
        ``SignedV1VerificationFault`` of ``read_signed_key_id_v1``.
        """
        ...


def verify_snapshot_v1(
    snapshot: VerificationSnapshotV1, *, max_bytes: int, max_depth: int
) -> VerifiedV1Receipt | RejectedV1Receipt:
    """Pure bridge from a snapshot to ``verify_signed_result_v1``.

    ``max_bytes`` and ``max_depth`` have no defaults (``PENDING_PARAMS``). A context that
    disagrees with the row's own binding is a fault of the read, never a rejection.
    """
    _require_type(snapshot, VerificationSnapshotV1, "snapshot")
    inbox, context = snapshot.inbox, snapshot.context
    if (context.job_id, context.attempt_id) != (inbox.bound_job_id, inbox.bound_attempt_id):
        raise EvidenceIntegrityError("CONTEXT_NOT_THE_BOUND_JOB_ATTEMPT")
    binding = TrustedInboxBindingV1(
        inbox_id=inbox.inbox_id,
        result_id=inbox.result_id,
        envelope_sha256=inbox.envelope_sha256,
        job_id=context.job_id,
        attempt_id=context.attempt_id,
        worker_id=context.worker_id,
        listing_id=context.listing_id,
    )
    return verify_signed_result_v1(
        inbox.original_envelope_raw,
        binding=binding,
        key=snapshot.key,
        max_bytes=max_bytes,
        max_depth=max_depth,
    )


def read_and_verify_v1(
    port: TrustedVerificationReadPortV1, inbox_id: UUID, *, max_bytes: int, max_depth: int
) -> VerifiedV1Receipt | RejectedV1Receipt:
    """Read one snapshot through the port, then verify it. Writes nothing.

    Any failure of the read other than a verifier fault becomes
    ``TrustedReadUnavailableV1`` and the verifier is not called.
    """
    _require_type(inbox_id, UUID, "inbox_id")
    try:
        snapshot = port.read_verification_snapshot(inbox_id)
    except (SignedV1VerificationFault, TrustedReadUnavailableV1):
        raise
    except Exception:
        raise TrustedReadUnavailableV1() from None
    _require_type(snapshot, VerificationSnapshotV1, "snapshot")
    if snapshot.inbox.inbox_id != inbox_id:
        raise EvidenceIntegrityError("SNAPSHOT_FOR_ANOTHER_INBOX_ROW")
    return verify_snapshot_v1(snapshot, max_bytes=max_bytes, max_depth=max_depth)
