from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import SecretStr, ValidationError

from gpu_marketplace_simulator.internal_auth import manager_bearer_token_matches
from gpu_marketplace_simulator.signer_proof import (
    SignerProofRequestError,
    SignerProofResponse,
    parse_signer_proof_request,
    signer_proof_message,
)
from gpu_marketplace_simulator.signed_v1 import SignerProvider


WORKER_ID = "abcdefab-cdef-4abc-8def-abcdefabcdef"
KEY_ID = "fedcba98-7654-4321-8abc-defabcdefabc"
NONCE_RAW = bytes(range(32))
NONCE = base64.urlsafe_b64encode(NONCE_RAW).rstrip(b"=").decode("ascii")
_B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_LAST_NONCE_INDEX = _B64URL_ALPHABET.index(NONCE[-1])
NONCANONICAL_NONCE = NONCE[:-1] + _B64URL_ALPHABET[
    (_LAST_NONCE_INDEX & ~0b11) | ((_LAST_NONCE_INDEX + 1) & 0b11)
]
DISPATCH_TOKEN = base64.urlsafe_b64encode(b"manager test token".ljust(32, b"!")) \
    .rstrip(b"=").decode("ascii")


def _request_bytes(*, worker_id: object = WORKER_ID, nonce: object = NONCE) -> bytes:
    return json.dumps({"worker_id": worker_id, "nonce": nonce}).encode("utf-8")


def test_request_accepts_only_exact_canonical_worker_and_nonce() -> None:
    request = parse_signer_proof_request(_request_bytes())

    assert request.worker_id == WORKER_ID
    assert request.nonce == NONCE
    assert request.nonce_raw == NONCE_RAW


@pytest.mark.parametrize(
    "raw",
    [
        b'{"worker_id":"' + WORKER_ID.encode() + b'","worker_id":"' + WORKER_ID.encode()
        + b'","nonce":"' + NONCE.encode() + b'"}',
        _request_bytes()[:-1] + b',"extra":true}',
        b'{"worker_id":"' + WORKER_ID.encode() + b'"}',
        b"not-json",
        b"\xff",
        b'{"worker_id":"' + WORKER_ID.encode() + b'","nonce":NaN}',
        b'{"worker_id":"' + WORKER_ID.upper().encode() + b'","nonce":"' + NONCE.encode() + b'"}',
        _request_bytes(worker_id="11111111-1111-1111-8111-111111111111"),
        _request_bytes(worker_id=42),
        _request_bytes(nonce=NONCE + "="),
        _request_bytes(nonce=NONCE[:-1] + "!"),
        _request_bytes(nonce=NONCANONICAL_NONCE),  # same high bits, non-zero unused pad bits
        _request_bytes(nonce=base64.urlsafe_b64encode(b"short").rstrip(b"=").decode()),
    ],
)
def test_request_rejects_noncanonical_or_malformed_input(raw: bytes) -> None:
    with pytest.raises(SignerProofRequestError):
        parse_signer_proof_request(raw)


def test_proof_message_matches_approved_domain_and_raw_nonce_bytes() -> None:
    message = signer_proof_message(WORKER_ID, KEY_ID, NONCE_RAW)

    assert message == (
        b"GPU-MARKETPLACE:SIGNER-PROOF:V1\n"
        + WORKER_ID.encode("utf-8")
        + b"\n"
        + KEY_ID.encode("utf-8")
        + b"\n"
        + NONCE_RAW
    )
    assert NONCE.encode("ascii") not in message


@pytest.mark.parametrize(
    ("worker_id", "key_id", "nonce"),
    [
        (WORKER_ID.upper(), KEY_ID, NONCE_RAW),
        (WORKER_ID, KEY_ID.upper(), NONCE_RAW),
        (WORKER_ID, KEY_ID, bytearray(NONCE_RAW)),
        (WORKER_ID, KEY_ID, NONCE_RAW[:-1]),
    ],
)
def test_proof_message_rejects_noncanonical_identity_or_nonce(
    worker_id: str, key_id: str, nonce: object,
) -> None:
    with pytest.raises(SignerProofRequestError):
        signer_proof_message(worker_id, key_id, nonce)


def test_existing_signer_boundary_can_sign_and_verify_the_proof_message() -> None:
    private_key = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))

    class TestSigner:
        def sign(self, *, worker_id: str, key_id: str, message: bytes) -> bytes:
            assert (worker_id, key_id) == (WORKER_ID, KEY_ID)
            return private_key.sign(message)

    signer: SignerProvider = TestSigner()
    message = signer_proof_message(WORKER_ID, KEY_ID, NONCE_RAW)
    signature = signer.sign(worker_id=WORKER_ID, key_id=KEY_ID, message=message)
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    Ed25519PublicKey.from_public_bytes(public_bytes).verify(signature, message)
    assert len(signature) == 64


def test_response_accepts_exact_approved_fields_and_canonical_signature() -> None:
    signature = base64.urlsafe_b64encode(bytes(range(64))).rstrip(b"=").decode("ascii")

    response = SignerProofResponse.model_validate(
        {"worker_id": WORKER_ID, "key_id": KEY_ID, "signature": signature}, strict=True
    )

    assert response.model_dump(mode="json") == {
        "worker_id": WORKER_ID,
        "key_id": KEY_ID,
        "signature": signature,
    }


@pytest.mark.parametrize(
    "value",
    [
        {"worker_id": WORKER_ID, "key_id": KEY_ID, "signature": "x" * 86},
        {
            "worker_id": WORKER_ID,
            "key_id": KEY_ID,
            "signature": base64.urlsafe_b64encode(bytes(range(64))).decode("ascii"),
        },
        {"worker_id": WORKER_ID, "key_id": KEY_ID, "signature": "!" * 86},
        {"worker_id": WORKER_ID.upper(), "key_id": KEY_ID, "signature": "A" * 85 + "B"},
        {"worker_id": WORKER_ID, "key_id": KEY_ID.upper(), "signature": "A" * 85 + "B"},
        {"worker_id": WORKER_ID, "key_id": KEY_ID, "signature": "A" * 86, "extra": 1},
    ],
)
def test_response_rejects_noncanonical_or_extra_fields(value: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SignerProofResponse.model_validate(value, strict=True)


def test_existing_manager_bearer_auth_policy_is_reusable_without_relaxation() -> None:
    token = SecretStr(DISPATCH_TOKEN)

    assert manager_bearer_token_matches([f"bEaReR {DISPATCH_TOKEN}"], token)
    assert not manager_bearer_token_matches([], token)
    assert not manager_bearer_token_matches([f"Bearer {DISPATCH_TOKEN}x"], token)
    assert not manager_bearer_token_matches([f"Bearer {DISPATCH_TOKEN} extra"], token)
    assert not manager_bearer_token_matches([f"Basic {DISPATCH_TOKEN}"], token)
    assert not manager_bearer_token_matches(
        [f"Bearer {DISPATCH_TOKEN}", f"Bearer {DISPATCH_TOKEN}"], token
    )
    assert not manager_bearer_token_matches([f"Bearer {DISPATCH_TOKEN}"], None)
