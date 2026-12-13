"""Result commitment, version 1 (C-ABI SIGNING.md section 3).

Pure functions of their arguments: nothing is read, stored, drawn or logged here. The caller passes
the signed parts of an already accepted receipt, as ``extract_signed_parts_v1`` returns them, and the
pinned target with its stored ``anchorId`` and ``salt``. A commitment does not verify a signature.
The salt, the payload and the signature never appear in a repr or an error of this module.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import rfc8785
from Crypto.Hash import keccak

from gpu_marketplace.result_verification.verifier_v1 import SIGNED_RESULT_V1_PREFIX

SCHEME_VERSION_V1 = 1
EVIDENCE_PREFIX_V1 = b"FOXISM:EVIDENCE:V1\n"


class CommitmentInputError(ValueError):
    """An input is not usable for a V1 commitment. The message never contains the value."""


def _keccak256(raw: bytes) -> bytes:
    # Keccak-256, not NIST SHA3-256 (hashlib.sha3_256).
    return keccak.new(digest_bits=256, data=raw).digest()


COMMITMENT_DOMAIN_V1 = _keccak256(b"FOXISM:RESULT-ANCHOR:V1")


def _require_bytes(value: object, length: int, name: str) -> None:
    if type(value) is not bytes or len(value) != length:
        raise CommitmentInputError(f"{name} must be {length} bytes")


def _require_canonical_payload(payload_jcs: object) -> None:
    """Refuse bytes that are not the RFC 8785 form of one JSON object.

    Comparison only: the bytes that are hashed are always the ones passed in.
    """
    canonical = False
    if type(payload_jcs) is bytes:
        try:
            value = json.loads(payload_jcs.decode("utf-8"))
            canonical = type(value) is dict and rfc8785.dumps(value) == payload_jcs
        except (ValueError, RecursionError):
            canonical = False
    if not canonical:
        raise CommitmentInputError("payload_jcs must be a canonical JSON object as bytes")


@dataclass(frozen=True, slots=True)
class AnchorContextV1:
    """The pinned target and the two stored random values of one anchor."""

    chain_id: int
    anchor_contract: bytes
    deployment_id: bytes
    anchor_id: bytes
    salt: bytes = field(repr=False)
    scheme_version: int = SCHEME_VERSION_V1

    def __post_init__(self) -> None:
        if type(self.scheme_version) is not int or self.scheme_version != SCHEME_VERSION_V1:
            raise CommitmentInputError("scheme_version must be 1")
        if type(self.chain_id) is not int or not 0 < self.chain_id < 2**256:
            raise CommitmentInputError("chain_id must be a positive uint256")
        _require_bytes(self.anchor_contract, 20, "anchor_contract")
        _require_bytes(self.deployment_id, 32, "deployment_id")
        _require_bytes(self.anchor_id, 32, "anchor_id")
        _require_bytes(self.salt, 32, "salt")
        for name, value in (("anchor_id", self.anchor_id), ("salt", self.salt)):
            if value == bytes(32):
                raise CommitmentInputError(f"{name} must not be zero")


def evidence_digest_v1(payload_jcs: bytes, signature_raw: bytes) -> bytes:
    """``SHA256(evidence prefix || uint32_be(len(M)) || M || signature_raw)``.

    ``payload_jcs`` has no signed-result prefix; ``M`` is the prefix followed by it.
    """
    _require_canonical_payload(payload_jcs)
    _require_bytes(signature_raw, 64, "signature_raw")
    message = SIGNED_RESULT_V1_PREFIX + payload_jcs
    return hashlib.sha256(
        EVIDENCE_PREFIX_V1 + len(message).to_bytes(4, "big") + message + signature_raw
    ).digest()


def commitment_from_evidence_v1(evidence_digest: bytes, context: AnchorContextV1) -> bytes:
    """``keccak256(abi.encode(...))`` over the eight static fields, one 32-byte word each."""
    _require_bytes(evidence_digest, 32, "evidence_digest")
    if type(context) is not AnchorContextV1:
        raise CommitmentInputError("context must be an AnchorContextV1")
    return _keccak256(
        b"".join(
            (
                COMMITMENT_DOMAIN_V1,
                context.scheme_version.to_bytes(32, "big"),
                context.chain_id.to_bytes(32, "big"),
                bytes(12) + context.anchor_contract,
                context.deployment_id,
                context.anchor_id,
                context.salt,
                evidence_digest,
            )
        )
    )


def result_commitment_v1(payload_jcs: bytes, signature_raw: bytes, context: AnchorContextV1) -> bytes:
    """The bytes32 commitment of one accepted signed result."""
    return commitment_from_evidence_v1(evidence_digest_v1(payload_jcs, signature_raw), context)
