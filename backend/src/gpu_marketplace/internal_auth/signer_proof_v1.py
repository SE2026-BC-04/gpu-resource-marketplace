"""Pure Manager-side G1 signer-proof bytes and verification (api-contract.md 13.1.1).

The Simulator is a separate project that the backend does not depend on, so its
request and message bytes are rebuilt here. ``test_manager_signer_readiness_interop``
compares both implementations and the shared known-answer vector.

No database, Session, HTTP, clock, file or logging. Nothing here chooses a budget.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

SIGNER_PROOF_V1_PREFIX = b"GPU-MARKETPLACE:SIGNER-PROOF:V1\n"
NONCE_BYTES = 32
_PUBLIC_KEY_BYTES = 32
_SIGNATURE_BYTES = 64
_RESPONSE_MEMBERS = frozenset({"worker_id", "key_id", "signature"})


@dataclass(frozen=True, slots=True)
class SignerProofResponseV1:
    """The three response members, in canonical form."""

    worker_id: UUID
    key_id: UUID
    signature_raw: bytes = field(repr=False)


def _require_uuid4(value: object) -> None:
    if type(value) is not UUID or value.version != 4:
        raise ValueError("proof identities must be UUIDv4")


def _require_nonce(nonce_raw: object) -> None:
    if type(nonce_raw) is not bytes or len(nonce_raw) != NONCE_BYTES:
        raise ValueError("nonce must be exactly 32 raw bytes")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def signer_proof_request_body_v1(worker_id: UUID, nonce_raw: bytes) -> bytes:
    """The exact two-member request body."""
    _require_uuid4(worker_id)
    _require_nonce(nonce_raw)
    document = {"worker_id": str(worker_id), "nonce": _b64url(nonce_raw)}
    return json.dumps(document, separators=(",", ":")).encode("ascii")


def signer_proof_message_v1(worker_id: UUID, key_id: UUID, nonce_raw: bytes) -> bytes:
    """The signed bytes: domain, ``worker_id``, LF, ``key_id``, LF, 32 raw nonce bytes."""
    _require_uuid4(worker_id)
    _require_uuid4(key_id)
    _require_nonce(nonce_raw)
    return (
        SIGNER_PROOF_V1_PREFIX
        + str(worker_id).encode("ascii")
        + b"\n"
        + str(key_id).encode("ascii")
        + b"\n"
        + nonce_raw
    )


def _unique_members(pairs: list[tuple[str, object]]) -> dict[str, object]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise ValueError("duplicate JSON member")
    return members


def _canonical_uuid4(text: object) -> UUID | None:
    if type(text) is not str:
        return None
    try:
        value = UUID(text)
    except ValueError:
        return None
    return value if value.version == 4 and str(value) == text else None


def _canonical_signature(text: object) -> bytes | None:
    if type(text) is not str:
        return None
    try:
        raw = base64.b64decode(text + "==", altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == _SIGNATURE_BYTES and _b64url(raw) == text else None


def parse_signer_proof_response_v1(body: bytes) -> SignerProofResponseV1 | None:
    """Return the exact response, or ``None``. The caller bounds the body size first."""
    try:
        document = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_members)
    except (ValueError, RecursionError):
        return None
    if type(document) is not dict or document.keys() != _RESPONSE_MEMBERS:
        return None
    worker_id = _canonical_uuid4(document["worker_id"])
    key_id = _canonical_uuid4(document["key_id"])
    signature_raw = _canonical_signature(document["signature"])
    if worker_id is None or key_id is None or signature_raw is None:
        return None
    return SignerProofResponseV1(worker_id, key_id, signature_raw)


def verify_signer_proof_signature_v1(
    public_key_raw: bytes, message: bytes, signature_raw: bytes
) -> bool:
    """Ed25519 check against a trusted key the caller has already screened."""
    if len(public_key_raw) != _PUBLIC_KEY_BYTES:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(public_key_raw).verify(signature_raw, message)
    except (InvalidSignature, ValueError):
        return False
    return True
