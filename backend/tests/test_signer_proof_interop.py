from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


_VECTOR_PATH = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "g1_signer_proof_v1.json"
)
_VECTOR = json.loads(_VECTOR_PATH.read_text(encoding="utf-8"))


def test_backend_verifies_the_simulator_g1_ed25519_known_answer_vector() -> None:
    assert _VECTOR["test_only"] is True
    public_key_raw = bytes.fromhex(_VECTOR["public_key_raw_hex"])
    signature_raw = bytes.fromhex(_VECTOR["signature_hex"])
    message = bytes.fromhex(_VECTOR["message_hex"])
    nonce_raw = bytes.fromhex(_VECTOR["nonce_raw_hex"])
    expected_message = (
        b"GPU-MARKETPLACE:SIGNER-PROOF:V1\n"
        + _VECTOR["worker_id"].encode("utf-8")
        + b"\n"
        + _VECTOR["key_id"].encode("utf-8")
        + b"\n"
        + nonce_raw
    )

    assert len(public_key_raw) == 32
    assert len(signature_raw) == 64
    assert message == expected_message
    assert hashlib.sha256(public_key_raw).hexdigest() == _VECTOR["public_key_fingerprint"]
    Ed25519PublicKey.from_public_bytes(public_key_raw).verify(signature_raw, message)


def test_backend_rejects_signature_tampering_in_shared_g1_vector() -> None:
    public_key_raw = bytes.fromhex(_VECTOR["public_key_raw_hex"])
    signature_raw = bytes.fromhex(_VECTOR["signature_hex"])
    message = bytes.fromhex(_VECTOR["message_hex"])
    tampered = signature_raw[:-1] + bytes([signature_raw[-1] ^ 1])

    with pytest.raises(InvalidSignature):
        Ed25519PublicKey.from_public_bytes(public_key_raw).verify(tampered, message)
