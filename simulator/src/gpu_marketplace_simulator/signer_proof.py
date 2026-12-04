"""Pure request/response and byte primitives fixed by G1 API Contract §13.1.1.

This module intentionally does not resolve an active signer/key bundle, expose an
HTTP route, load a private key, or choose any G1 runtime budget.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from gpu_marketplace_simulator.strict_json import (
    reject_duplicate_json_keys,
    reject_non_json_constant,
)


SIGNER_PROOF_PREFIX = b"GPU-MARKETPLACE:SIGNER-PROOF:V1\n"
_UUID_V4 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_NONCE_B64URL = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SIGNATURE_B64URL = re.compile(r"^[A-Za-z0-9_-]{86}$")


class SignerProofRequestError(ValueError):
    """Input does not satisfy the exact approved signer-proof value contract."""


def _canonical_uuid4(value: str) -> bool:
    if _UUID_V4.fullmatch(value) is None:
        return False
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value


def _decode_nonce(value: str) -> bytes:
    if _NONCE_B64URL.fullmatch(value) is None:
        raise SignerProofRequestError("nonce must be canonical 32-byte unpadded base64url")
    try:
        decoded = base64.b64decode(value + "=", altchars=b"-_", validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        raise SignerProofRequestError(
            "nonce must be canonical 32-byte unpadded base64url"
        ) from None
    if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).rstrip(b"=").decode(
        "ascii"
    ) != value:
        raise SignerProofRequestError("nonce must be canonical 32-byte unpadded base64url")
    return decoded


class SignerProofRequest(BaseModel):
    """The exact two-field Manager request; nonce remains canonical wire text."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    worker_id: str = Field(pattern=_UUID_V4.pattern)
    nonce: str = Field(pattern=_NONCE_B64URL.pattern)

    @field_validator("worker_id")
    @classmethod
    def require_canonical_worker_id(cls, value: str) -> str:
        if not _canonical_uuid4(value):
            raise ValueError("worker_id must be canonical lowercase UUIDv4")
        return value

    @field_validator("nonce")
    @classmethod
    def require_canonical_nonce(cls, value: str) -> str:
        _decode_nonce(value)
        return value

    @property
    def nonce_raw(self) -> bytes:
        """Return the approved 32 raw nonce bytes, never the base64url text."""
        return _decode_nonce(self.nonce)


class SignerProofResponse(BaseModel):
    """The exact three-field successful response fixed by API Contract §13.1.1."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    worker_id: str = Field(pattern=_UUID_V4.pattern)
    key_id: str = Field(pattern=_UUID_V4.pattern)
    signature: str = Field(pattern=_SIGNATURE_B64URL.pattern)

    @field_validator("worker_id", "key_id")
    @classmethod
    def require_canonical_identity(cls, value: str) -> str:
        if not _canonical_uuid4(value):
            raise ValueError("proof identity must be canonical lowercase UUIDv4")
        return value

    @field_validator("signature")
    @classmethod
    def require_canonical_signature(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value + "==", altchars=b"-_", validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            raise ValueError("signature must be canonical 64-byte unpadded base64url") from None
        if len(decoded) != 64 or base64.urlsafe_b64encode(decoded).rstrip(b"=").decode(
            "ascii"
        ) != value:
            raise ValueError("signature must be canonical 64-byte unpadded base64url")
        return value


def parse_signer_proof_request(raw: bytes) -> SignerProofRequest:
    """Strictly parse a bounded UTF-8 JSON request; caller owns body-size checks."""
    if type(raw) is not bytes:
        raise SignerProofRequestError("request body must be UTF-8 JSON bytes")

    try:
        decoded = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=reject_duplicate_json_keys,
            parse_constant=reject_non_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
        raise SignerProofRequestError("request body is not valid UTF-8 JSON") from None

    try:
        return SignerProofRequest.model_validate(decoded, strict=True)
    except ValidationError:
        raise SignerProofRequestError("request body does not satisfy signer-proof V1") from None


def signer_proof_message(worker_id: str, key_id: str, nonce_raw: bytes) -> bytes:
    """Build exact G1 signed bytes from canonical identities and the raw nonce."""
    if not _canonical_uuid4(worker_id) or not _canonical_uuid4(key_id):
        raise SignerProofRequestError("proof identities must be canonical lowercase UUIDv4")
    if type(nonce_raw) is not bytes or len(nonce_raw) != 32:
        raise SignerProofRequestError("nonce must be exactly 32 raw bytes")
    return (
        SIGNER_PROOF_PREFIX
        + worker_id.encode("utf-8")
        + b"\n"
        + key_id.encode("utf-8")
        + b"\n"
        + nonce_raw
    )
