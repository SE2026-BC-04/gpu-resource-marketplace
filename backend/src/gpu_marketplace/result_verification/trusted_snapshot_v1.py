"""Immutable trusted snapshot contract for V-OUT context and key reads (TV3-P2C-12).

Status: TV1_ARCHITECTURE_ACCEPTED (DEC-P2C-TRUSTED-READ-01); PROVIDER_CONFORMANCE_PENDING
(TV2). TV1 accepted the frozen ``InboxCandidateSnapshotV1``, ``TrustedContextSnapshotV1``,
``VerificationSnapshotV1`` and the synchronous
``read_verification_snapshot(inbox_id: UUID) -> VerificationSnapshotV1``. TV3 owns these
consumer types; TV2 owns the provider and the shared unit of work. That acceptance is not
a TV2 attestation: no provider exists or has been shown to conform.

This module is pure: no database, Session, HTTP, clock, file or logging, and it
writes nothing.

Provider contract (TV2; not demonstrated here):

- Configured with the approved parser limits, equal to the ``max_bytes`` / ``max_depth``
  the consumer verifies with, both passed explicitly. No default and no invented value
  for a ``PENDING_PARAMS`` limit. This module cannot check that the two sides agree.
- One short read-only unit of work gives a coherent view of the Inbox row, the context
  and the key row. Several statements under ``READ COMMITTED`` are not by themselves one
  snapshot: use a coherent query or an owner-reviewed consistency strategy, and fail
  closed on drift. The key is selected from the retained evidence.
- No lock, no network call, and no ORM object, cursor, Session or lazy value crossing
  the boundary. Transaction and Session cleanup completes before the verifier runs.
- The signed ``key_id`` is not a column of ``result_inbox``; obtain it with
  ``verifier_v1.read_signed_key_id_v1`` and let its ``SignedV1VerificationFault``
  propagate unchanged.
- Look the key up by ``key_id`` (its primary key), **not** filtered by Worker. Only a
  definitive "no row" answer is ``KEY_ABSENT`` (verdict ``UNKNOWN_KEY``); a row of
  another Worker is handed over and answered ``KEY_WORKER_MISMATCH`` by the verifier.
- A candidate that is missing, unreadable or no longer ``PENDING`` gives no snapshot:
  raise ``TrustedReadUnavailableV1``. It is not a rejection. An already settled row is a
  stale, non-actionable candidate: the caller refreshes the authoritative state, writes
  nothing and does not retry blindly. A distinct stale/no-op outcome needed by the
  runtime requires a scoped interface change before wiring.
- A dependency failure of the shared unit of work (``DependencyUnavailable``), a timeout,
  a permission error or an unreadable row is mapped explicitly to
  ``TrustedReadUnavailableV1``, raised ``from None``. No second transaction framework or
  error taxonomy.
- Verifier faults and evidence mismatches stay faults, never verdicts.

The snapshot may be stale when it is used. TV2's under-lock recheck is authoritative
(B-IF-07); nothing here replaces it.

Rejection assessment (TV3-GA-6, ``DEC-P2B-GA6-SEAM-ACCEPT-03``). ``assess_rejection_v1`` makes one
port read, runs ``verify_snapshot_v1`` and, for a definitive rejection only, returns a
``RejectionAssessmentV1``: the exact assessed bytes and their hash, the trusted identities of the
snapshot, the key id that was signed, the key facts the verdict used and the verifier's own code. It
has no parameter through which a caller could supply a code. A verified result is returned unchanged
and every ``SignedV1VerificationFault`` propagates, so a fault never becomes an assessment. The
assessment is a typed value for the TV2 write boundary, which issues it inside its own operation
through the composition-bound read port and compares it with the locked rows. Verification (parse,
Ed25519) happens here, outside every lock. This module performs no write and takes no lock.
``retired_at`` is not a key fact: a retired key still verifies what it signed.

Cost: ``assess_rejection_v1`` parses the envelope once more (``read_signed_key_id_v1``), outside
any lock, to name the signed ``key_id``.

Report keyword. The port and both bridges accept an optional ``report`` (a ``UowCleanupReportSink``)
that is handed to the port unchanged and only when given, so a port without the keyword keeps
working. The bridge never calls, wraps, keeps or reuses the sink. A sink given to a port that cannot
take it fails closed as ``TrustedReadUnavailableV1`` before any verdict.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from gpu_marketplace.result_verification.verifier_v1 import (
    EvidenceIntegrityError,
    KeyAbsentV1,
    RejectedV1Receipt,
    RejectionCodeV1,
    SignedV1VerificationFault,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    read_signed_key_id_v1,
    verify_signed_result_v1,
)

if TYPE_CHECKING:
    from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink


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


@dataclass(frozen=True, slots=True)
class KeyFactsV1:
    """What the verdict used of the key row, by value. ``retired_at`` is deliberately absent.

    ``present=False`` means the lookup answered definitively that no row has the signed ``key_id``;
    the other two fields are then ``None``. ``public_key_sha256`` is SHA-256 over ``public_key_raw``.
    """

    present: bool
    owner_worker_id: UUID | None
    public_key_sha256: bytes | None

    def __post_init__(self) -> None:
        if type(self.present) is not bool:
            raise TypeError("present must be a bool")
        if not self.present:
            if self.owner_worker_id is not None or self.public_key_sha256 is not None:
                raise ValueError("an absent key has no owner and no fingerprint")
            return
        if self.owner_worker_id is None or self.public_key_sha256 is None:
            raise ValueError("a present key has an owner and a fingerprint")
        _require_type(self.owner_worker_id, UUID, "owner_worker_id")
        _require_type(self.public_key_sha256, bytes, "public_key_sha256")
        if len(self.public_key_sha256) != 32:
            raise ValueError("public_key_sha256 must be exactly 32 bytes")


@dataclass(frozen=True, slots=True)
class RejectionAssessmentV1:
    """A definitive rejection as the actual verifier answered it, for the write boundary.

    The write boundary must obtain this value internally from ``assess_rejection_v1``.
    Construction and field checks do not prove provenance or code/key consistency.
    Identities and received_at come from the trusted snapshot, never the payload; ``envelope_raw`` is the exact assessed bytes, so a locked row
    can be compared byte for byte, and it never appears in ``repr``.
    """

    inbox_id: UUID
    result_id: UUID
    envelope_raw: bytes = field(repr=False)
    envelope_sha256: bytes
    job_id: UUID
    attempt_id: UUID
    worker_id: UUID
    listing_id: UUID
    signed_key_id: UUID
    received_at: datetime
    key: KeyFactsV1
    code: RejectionCodeV1

    def __post_init__(self) -> None:
        for name in ("inbox_id", "result_id", "job_id", "attempt_id", "worker_id", "listing_id", "signed_key_id"):
            _require_type(getattr(self, name), UUID, name)
        _require_type(self.envelope_raw, bytes, "envelope_raw")
        _require_type(self.envelope_sha256, bytes, "envelope_sha256")
        if len(self.envelope_sha256) != 32:
            raise ValueError("envelope_sha256 must be exactly 32 bytes")
        if hashlib.sha256(self.envelope_raw).digest() != self.envelope_sha256:
            raise ValueError("envelope_sha256 is not the hash of envelope_raw")
        _require_type(self.received_at, datetime, "received_at")
        if self.received_at.utcoffset() is None:
            raise ValueError("received_at must be timezone-aware")
        _require_type(self.key, KeyFactsV1, "key")
        if type(self.code) is not RejectionCodeV1:
            raise TypeError("code must be a RejectionCodeV1")


class TrustedVerificationReadPortV1(Protocol):
    """TV2's trusted read provider (status and obligations: module docstring)."""

    def read_verification_snapshot(
        self, inbox_id: UUID, *, report: UowCleanupReportSink | None = None
    ) -> VerificationSnapshotV1:
        """Return the snapshot, with every transaction and Session already closed.

        ``report`` is the optional owner-bound cleanup sink. It is handed to the unit of work, which
        alone attests the release; the bridges pass it only when one is given.

        Raises ``TrustedReadUnavailableV1`` when the candidate is missing, unreadable or
        no longer ``PENDING``, or when any trusted row cannot be read; or the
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


def _read_checked_snapshot(
    port: TrustedVerificationReadPortV1, inbox_id: UUID, report: UowCleanupReportSink | None
) -> VerificationSnapshotV1:
    """The one port read shared by both bridges. ``report`` is passed only when it is given."""
    _require_type(inbox_id, UUID, "inbox_id")
    try:
        if report is None:
            snapshot = port.read_verification_snapshot(inbox_id)
        else:
            snapshot = port.read_verification_snapshot(inbox_id, report=report)
    except SignedV1VerificationFault:
        raise
    except Exception:
        # Includes TrustedReadUnavailableV1: re-raised fresh so no provider cause leaks.
        raise TrustedReadUnavailableV1() from None
    _require_type(snapshot, VerificationSnapshotV1, "snapshot")
    if snapshot.inbox.inbox_id != inbox_id:
        raise EvidenceIntegrityError("SNAPSHOT_FOR_ANOTHER_INBOX_ROW")
    return snapshot


def read_and_verify_v1(
    port: TrustedVerificationReadPortV1,
    inbox_id: UUID,
    *,
    max_bytes: int,
    max_depth: int,
    report: UowCleanupReportSink | None = None,
) -> VerifiedV1Receipt | RejectedV1Receipt:
    """Read one snapshot through the port, then verify it. Writes nothing.

    Any failure of the read other than a verifier fault becomes a fresh
    ``TrustedReadUnavailableV1`` without a cause, and the verifier is not called. ``report`` is
    handed to the port only when given and is never called here.
    """
    snapshot = _read_checked_snapshot(port, inbox_id, report)
    return verify_snapshot_v1(snapshot, max_bytes=max_bytes, max_depth=max_depth)


def assess_rejection_v1(
    port: TrustedVerificationReadPortV1,
    inbox_id: UUID,
    *,
    max_bytes: int,
    max_depth: int,
    report: UowCleanupReportSink | None = None,
) -> VerifiedV1Receipt | RejectionAssessmentV1:
    """Read one snapshot, verify it and issue a ``RejectionAssessmentV1`` for a definitive rejection.

    A verified result is returned unchanged. Every ``SignedV1VerificationFault`` and
    ``TrustedReadUnavailableV1`` propagates and yields no assessment. The code is the verifier's
    own: no argument supplies one. Writes nothing and takes no lock.
    """
    snapshot = _read_checked_snapshot(port, inbox_id, report)
    result = verify_snapshot_v1(snapshot, max_bytes=max_bytes, max_depth=max_depth)
    if type(result) is not RejectedV1Receipt:
        return result
    inbox, context, key = snapshot.inbox, snapshot.context, snapshot.key
    signed_key_id = read_signed_key_id_v1(
        inbox.original_envelope_raw,
        envelope_sha256=inbox.envelope_sha256,
        max_bytes=max_bytes,
        max_depth=max_depth,
    )
    if type(key) is TrustedWorkerKeyV1:
        facts = KeyFactsV1(True, key.worker_id, hashlib.sha256(key.public_key_raw).digest())
    else:
        facts = KeyFactsV1(False, None, None)
    return RejectionAssessmentV1(
        inbox_id=result.inbox_id,
        result_id=result.result_id,
        envelope_raw=inbox.original_envelope_raw,
        envelope_sha256=inbox.envelope_sha256,
        job_id=context.job_id,
        attempt_id=context.attempt_id,
        worker_id=context.worker_id,
        listing_id=context.listing_id,
        signed_key_id=signed_key_id,
        received_at=inbox.received_at,
        key=facts,
        code=result.rejection_code,
    )
