"""Shared Signed Result V1 key fixtures (TV3-P2C-14), reusable by the G1 owner's tests.

Pure test support: no database, HTTP, file or clock. Private keys are generated in
memory and never written anywhere. The encodings are written out here on purpose,
independently of the verifier's own blocklist, so that drift between the two fails a
test instead of passing silently.

``G1_MUST_REFUSE_KEYS`` is what a key admission gate must refuse before a key can
become active. The pure verifier refuses only part of it: see ``OFF_CURVE_KEY``.
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    SIGNED_RESULT_V1_PREFIX,
    RejectedV1Receipt,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    read_signed_key_id_v1,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
    extract_signed_parts_v1,
)

# PROPOSED_* values, PENDING_PARAMS: passed explicitly, not chosen as final limits.
LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}

FIELD_PRIME = 2**255 - 19

# Ten encodings: the eight small-order points plus the two non-canonical x = 0 forms
# with the sign bit set. All are refused by the verifier with TrustedKeyError.
SMALL_ORDER_OR_NONCANONICAL_KEYS: dict[str, bytes] = {
    name: bytes.fromhex(value)
    for name, value in (
        ("identity", "01" + "00" * 31),
        ("identity-x0-sign1-noncanonical", "01" + "00" * 30 + "80"),
        ("order2", "ec" + "ff" * 30 + "7f"),
        ("order2-x0-sign1-noncanonical", "ec" + "ff" * 30 + "ff"),
        ("order4-sign0", "00" * 32),
        ("order4-sign1", "00" * 31 + "80"),
        ("order8-a", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac037a"),
        ("order8-b", "c7176a703d4dd84fba3c0b760d10670f2a2053fa2c39ccc64ec7fd7792ac03fa"),
        ("order8-c", "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc05"),
        ("order8-d", "26e8958fc2b227b045c3f489f2ef98f0d5dfac05d3c63339b13802886d53fc85"),
    )
}

# One y >= p example (y = p + 1, a second encoding of the identity). Refused by the verifier.
Y_NOT_BELOW_PRIME_KEY: bytes = (FIELD_PRIME + 1).to_bytes(32, "little")

# One off-curve example (y = 2 is the y coordinate of no curve point).
# KNOWN LIMITATION: only G1 can block this one. The pure verifier has no curve
# arithmetic and the backend does not decode the point on load, so a receipt checked
# against such a row is answered INVALID_SIGNATURE, not TrustedKeyError. It cannot
# forge a signature, but the admission gate must refuse it before the key is active.
OFF_CURVE_KEY: bytes = (2).to_bytes(32, "little")

VERIFIER_REFUSED_KEYS: dict[str, bytes] = {
    **SMALL_ORDER_OR_NONCANONICAL_KEYS,
    "y-not-below-prime": Y_NOT_BELOW_PRIME_KEY,
}
G1_MUST_REFUSE_KEYS: dict[str, bytes] = {**VERIFIER_REFUSED_KEYS, "off-curve": OFF_CURVE_KEY}


@dataclass(frozen=True)
class Signer:
    """One synthetic Worker key pair with its registry identity."""

    key_id: UUID
    worker_id: UUID
    private_key: Ed25519PrivateKey
    public_key_raw: bytes

    def row(self, *, retired_at: datetime | None = None, **over) -> TrustedWorkerKeyV1:
        values = {
            "key_id": self.key_id,
            "worker_id": self.worker_id,
            "public_key_raw": self.public_key_raw,
            "retired_at": retired_at,
        }
        values.update(over)
        return TrustedWorkerKeyV1(**values)


def new_signer(key_id: UUID, worker_id: UUID) -> Signer:
    private_key = Ed25519PrivateKey.generate()
    public_key_raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return Signer(key_id, worker_id, private_key, public_key_raw)


def payload_for(signer: Signer, **over) -> dict:
    payload = {
        "schema_version": "1",
        "result_id": "11111111-1111-4111-8111-111111111111",
        "job_id": "22222222-2222-4222-8222-222222222222",
        "attempt_id": "33333333-3333-4333-8333-333333333333",
        "worker_id": str(signer.worker_id),
        "listing_id": "55555555-5555-4555-8555-555555555555",
        "outcome": "SUCCESS",
        "failure_reason": None,
        "result_digest": "sha256:" + "ab" * 32,
        "finished_at": "2026-10-18T08:00:00.000000Z",
        "key_id": str(signer.key_id),
    }
    payload.update(over)
    return payload


def _envelope(payload: dict, signature_raw: bytes) -> bytes:
    return json.dumps(
        {
            "payload": payload,
            "signature": base64.urlsafe_b64encode(signature_raw).rstrip(b"=").decode("ascii"),
            "signature_encoding": "base64url-no-padding",
        },
        separators=(",", ":"),
    ).encode("utf-8")


def signed_envelope(signer: Signer, payload: dict | None = None) -> bytes:
    """Envelope for ``payload`` signed by ``signer`` (the payload may name another key_id)."""
    payload = payload_for(signer) if payload is None else payload
    jcs = extract_signed_parts_v1(_envelope(payload, bytes(64)), **LIMITS)[0]
    return _envelope(payload, signer.private_key.sign(SIGNED_RESULT_V1_PREFIX + jcs))


def binding_for(raw: bytes) -> TrustedInboxBindingV1:
    """Binding that agrees with the envelope's own identifiers."""
    payload = json.loads(raw)["payload"]
    return TrustedInboxBindingV1(
        inbox_id=UUID("77777777-7777-4777-8777-777777777777"),
        result_id=UUID(payload["result_id"]),
        envelope_sha256=hashlib.sha256(raw).digest(),
        job_id=UUID(payload["job_id"]),
        attempt_id=UUID(payload["attempt_id"]),
        worker_id=UUID(payload["worker_id"]),
        listing_id=UUID(payload["listing_id"]),
    )


def lookup_then_verify(
    raw: bytes, registry: dict[UUID, TrustedWorkerKeyV1]
) -> VerifiedV1Receipt | RejectedV1Receipt:
    """The documented caller order: read ``key_id``, look it up by primary key, verify.

    ``registry`` is an in-memory stand-in for a definitive lookup only. It does not
    model the database adapter, its failures, transactions or locks.
    """
    binding = binding_for(raw)
    key_id = read_signed_key_id_v1(raw, envelope_sha256=binding.envelope_sha256, **LIMITS)
    return verify_signed_result_v1(raw, binding=binding, key=registry.get(key_id, KEY_ABSENT), **LIMITS)
