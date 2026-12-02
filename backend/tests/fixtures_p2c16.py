"""TV3-P2C-16 preparation: shared pure fixtures for cross-owner concurrency cases.

TEST ONLY. No database, HTTP, Session, clock, randomness or thread. It builds
Signed Result V1 envelope bytes and the trusted inputs the P2C-08 verifier takes,
so TV2/TV5 integration tests can reuse the same inputs later.

The Ed25519 keys are derived from fixed public labels. Anyone can recompute them:
they must never be registered outside a disposable test database. The identifiers
are fixed; a PostgreSQL harness must seed rows with them (or extend these builders)
and compute ``deadline_instants`` from the stored ``hard_deadline_at``.

Limits are the PROPOSED_* values of P2C-07 (PENDING_PARAMS), not approved ones.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    SIGNED_RESULT_V1_PREFIX,
    KeyAbsentV1,
    RejectedV1Receipt,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
    SIGNATURE_ENCODING,
    extract_signed_parts_v1,
)

LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}

JOB_ID = UUID("16000000-0000-4000-8000-000000000001")
ATTEMPT_ID = UUID("16000000-0000-4000-8000-000000000002")
WORKER_ID = UUID("16000000-0000-4000-8000-000000000003")
LISTING_ID = UUID("16000000-0000-4000-8000-000000000004")
KEY_ID = UUID("16000000-0000-4000-8000-000000000005")
_OTHER_ID = UUID("16000000-0000-4000-8000-0000000000ff")

_DIGEST = "sha256:" + hashlib.sha256(b"p2c16 fixture result").hexdigest()
_FINISHED_AT = "2030-01-01T00:00:00.000000Z"
_PLACEHOLDER_SIGNATURE = "A" * 86


def _test_key(label: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(f"P2C16 TEST ONLY {label}".encode("ascii")).digest()
    )


_WORKER_KEY = _test_key("worker")
_FOREIGN_KEY = _test_key("foreign")


def _public_raw(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


@dataclass(frozen=True)
class SignedCase:
    """One envelope with the trusted inputs the verifier would receive for it."""

    label: str
    raw: bytes
    binding: TrustedInboxBindingV1
    key: TrustedWorkerKeyV1 | KeyAbsentV1


@dataclass(frozen=True)
class DeadlineInstant:
    label: str
    received_at: datetime
    on_time: bool


def _result_id(number: int) -> UUID:
    return UUID(f"16000000-0000-4000-8000-{0x100 + number:012x}")


def _inbox_id(number: int) -> UUID:
    return UUID(f"16000000-0000-4000-8000-{0x200 + number:012x}")


def _envelope(payload: dict, signature: str, *, indent: int | None = None) -> bytes:
    document = {"payload": payload, "signature": signature, "signature_encoding": SIGNATURE_ENCODING}
    separators = (",", ":") if indent is None else (",", ": ")
    return json.dumps(document, indent=indent, separators=separators).encode("utf-8")


def _signature(payload: dict, signer: Ed25519PrivateKey) -> str:
    # The P2C-07 extractor supplies the JCS bytes; the placeholder signature is not part of them.
    jcs, _ = extract_signed_parts_v1(_envelope(payload, _PLACEHOLDER_SIGNATURE), **LIMITS)
    signed = signer.sign(SIGNED_RESULT_V1_PREFIX + jcs)
    return base64.urlsafe_b64encode(signed).rstrip(b"=").decode("ascii")


def _build(
    label: str,
    *,
    number: int = 1,
    outcome: str = "SUCCESS",
    failure_reason: str | None = None,
    signer: Ed25519PrivateKey = _WORKER_KEY,
    signed_job_id: UUID = JOB_ID,
    key: TrustedWorkerKeyV1 | KeyAbsentV1 | None = None,
    indent: int | None = None,
) -> SignedCase:
    payload = {
        "schema_version": "1",
        "result_id": str(_result_id(number)),
        "job_id": str(signed_job_id),
        "attempt_id": str(ATTEMPT_ID),
        "worker_id": str(WORKER_ID),
        "listing_id": str(LISTING_ID),
        "outcome": outcome,
        "failure_reason": failure_reason,
        "result_digest": _DIGEST,
        "finished_at": _FINISHED_AT,
        "key_id": str(KEY_ID),
    }
    raw = _envelope(payload, _signature(payload, signer), indent=indent)
    binding = TrustedInboxBindingV1(
        inbox_id=_inbox_id(number),
        result_id=_result_id(number),
        envelope_sha256=hashlib.sha256(raw).digest(),
        job_id=JOB_ID,
        attempt_id=ATTEMPT_ID,
        worker_id=WORKER_ID,
        listing_id=LISTING_ID,
    )
    if key is None:
        key = TrustedWorkerKeyV1(KEY_ID, WORKER_ID, _public_raw(_WORKER_KEY), None)
    return SignedCase(label=label, raw=raw, binding=binding, key=key)


def verify_case(case: SignedCase) -> VerifiedV1Receipt | RejectedV1Receipt:
    return verify_signed_result_v1(case.raw, binding=case.binding, key=case.key, **LIMITS)


def success_case(number: int = 1) -> SignedCase:
    return _build("success", number=number)


def worker_fault_case() -> SignedCase:
    return _build("worker-fault", outcome="FAILED", failure_reason="WORKER_FAULT")


def job_fault_case() -> SignedCase:
    return _build("job-fault", outcome="FAILED", failure_reason="JOB_FAULT")


def invalid_signature_case(number: int = 1) -> SignedCase:
    """Well-formed and context-bound, signed by a key that is not the registered one."""
    return _build("invalid-signature", number=number, signer=_FOREIGN_KEY)


def context_mismatch_case() -> SignedCase:
    return _build("context-mismatch", signed_job_id=_OTHER_ID)


def unknown_key_case() -> SignedCase:
    return _build("unknown-key", key=KEY_ABSENT)


def key_worker_mismatch_case() -> SignedCase:
    other = TrustedWorkerKeyV1(KEY_ID, _OTHER_ID, _public_raw(_WORKER_KEY), None)
    return _build("key-worker-mismatch", key=other)


def malformed_envelope() -> bytes:
    """A duplicate outer member: ingress answers 422 and stores nothing."""
    return success_case().raw.replace(b'{"payload"', b'{"signature_encoding":"x","payload"', 1)


def same_result_id_reencoded_pair() -> tuple[SignedCase, SignedCase]:
    """Same result_id and signed content, other envelope bytes (P2C-DRT-05: 409 at ingress)."""
    return success_case(), _build("success-reencoded", indent=2)


def same_result_id_conflicting_pair() -> tuple[SignedCase, SignedCase]:
    """Same result_id, two genuinely signed but different claims (collision at ingress)."""
    return success_case(), _build("conflicting-claim", outcome="FAILED", failure_reason="WORKER_FAULT")


def two_result_ids_pair() -> tuple[SignedCase, SignedCase]:
    """Two valid result_ids for one Job/Attempt; only one may ever be finalized."""
    return success_case(1), success_case(2)


def invalid_then_valid_sequence(*, invalid_count: int) -> tuple[SignedCase, ...]:
    """``invalid_count`` rejectable candidates, then one valid, in intended admission order.

    The tuple order is only an intent: the harness must admit them in this order so that
    the stored ``(received_at, id)`` order matches. Use ``invalid_count`` above the scan
    bound to force several batches.
    """
    if type(invalid_count) is not int or invalid_count < 1:
        raise ValueError("invalid_count must be a positive integer")
    invalid = tuple(invalid_signature_case(number) for number in range(1, invalid_count + 1))
    return (*invalid, success_case(invalid_count + 1))


def deadline_instants(hard_deadline_at: datetime) -> tuple[DeadlineInstant, ...]:
    """Stored ``received_at`` values around the deadline (B-IF-02: equality is late).

    For rows seeded by the test harness only (T-D2 (a)); the API role never sets received_at.
    """
    if hard_deadline_at.tzinfo is None:
        raise ValueError("hard_deadline_at must be timezone-aware")
    step = timedelta(microseconds=1)
    return (
        DeadlineInstant("deadline-1us", hard_deadline_at - step, True),
        DeadlineInstant("deadline", hard_deadline_at, False),
        DeadlineInstant("deadline+1us", hard_deadline_at + step, False),
    )
