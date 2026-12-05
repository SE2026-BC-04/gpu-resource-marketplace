"""TV3 SF-4: admission of Ed25519 Worker public keys (``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01``, KL-07).

Pure: no database, HTTP, file or clock. Private keys are generated in memory only.
The verifier is deliberately unchanged: its known limitation and its tests stay.
"""

from __future__ import annotations

from uuid import UUID, uuid1, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gpu_marketplace.result_verification.verifier_v1 import (
    PublicKeyNotAdmissibleError,
    SignedV1VerificationFault,
    admit_worker_public_key_v1,
    key_registration_message_v1,
)
from key_fixtures_v1 import (
    OFF_CURVE_KEY,
    SMALL_ORDER_OR_NONCANONICAL_KEYS,
    Y_NOT_BELOW_PRIME_KEY,
    new_signer,
)

WORKER = UUID("44444444-4444-4444-8444-444444444444")
OTHER_WORKER = UUID("bbbbbbbb-4444-4444-8444-444444444444")
KEY = UUID("66666666-6666-4666-8666-666666666666")
OTHER_KEY = UUID("cccccccc-6666-4666-8666-666666666666")


def self_check(private_key: Ed25519PrivateKey, worker_id: UUID = WORKER, key_id: UUID = KEY) -> bytes:
    return private_key.sign(key_registration_message_v1(worker_id, key_id))


def admit(public_key_raw, signature, worker_id=WORKER, key_id=KEY):
    return admit_worker_public_key_v1(
        worker_id=worker_id, key_id=key_id, public_key_raw=public_key_raw, self_check_signature=signature
    )


def refused(public_key_raw, signature=bytes(64), **identity) -> PublicKeyNotAdmissibleError:
    with pytest.raises(PublicKeyNotAdmissibleError) as caught:
        admit(public_key_raw, signature, **identity)
    return caught.value


@pytest.fixture
def signer():
    return new_signer(KEY, WORKER)


def test_the_registration_message_is_the_fixed_domain_separated_text() -> None:
    assert key_registration_message_v1(WORKER, UUID("CCCCCCCC-6666-4666-8666-666666666666")) == (
        b"GPU-MARKETPLACE:KEY-REGISTRATION:V1\n"
        b"44444444-4444-4444-8444-444444444444\n"
        b"cccccccc-6666-4666-8666-666666666666"
    )


def test_a_key_that_signs_its_own_registration_is_admitted(signer) -> None:
    assert admit(signer.public_key_raw, self_check(signer.private_key)) is None


@pytest.mark.parametrize("name", list(SMALL_ORDER_OR_NONCANONICAL_KEYS))
def test_every_small_order_encoding_is_refused(name) -> None:
    assert refused(SMALL_ORDER_OR_NONCANONICAL_KEYS[name]).reason == "PUBLIC_KEY_SMALL_ORDER"


def test_the_identity_key_is_refused_although_the_forged_signature_verifies() -> None:
    identity = SMALL_ORDER_OR_NONCANONICAL_KEYS["identity"]
    assert refused(identity, identity + bytes(32)).reason == "PUBLIC_KEY_SMALL_ORDER"


def test_a_non_canonical_y_is_refused() -> None:
    assert refused(Y_NOT_BELOW_PRIME_KEY).reason == "PUBLIC_KEY_NON_CANONICAL_ENCODING"


def test_an_off_curve_key_cannot_pass_the_self_check(signer) -> None:
    assert refused(OFF_CURVE_KEY, self_check(signer.private_key)).reason == "SELF_CHECK_FAILED"


@pytest.mark.parametrize(
    "bad",
    [b"", bytes(31), bytes(33), bytearray(32), None, "a" * 32],
    ids=["empty", "31", "33", "bytearray", "none", "str"],
)
def test_a_public_key_that_is_not_exactly_32_bytes_is_refused(bad) -> None:
    assert refused(bad).reason == "PUBLIC_KEY_NOT_32_BYTES"


@pytest.mark.parametrize(
    "bad",
    [b"", bytes(63), bytes(65), bytearray(64), None, "a" * 64],
    ids=["empty", "63", "65", "bytearray", "none", "str"],
)
def test_a_malformed_signature_is_refused(signer, bad) -> None:
    assert refused(signer.public_key_raw, bad).reason == "SELF_CHECK_SIGNATURE_MALFORMED"


def test_another_private_key_does_not_pass(signer) -> None:
    other = Ed25519PrivateKey.generate()
    assert refused(signer.public_key_raw, self_check(other)).reason == "SELF_CHECK_FAILED"


@pytest.mark.parametrize(
    "signed_for", [(OTHER_WORKER, KEY), (WORKER, OTHER_KEY), (KEY, WORKER)], ids=["worker", "key-id", "swapped"]
)
def test_a_signature_for_another_identity_does_not_pass(signer, signed_for) -> None:
    signature = self_check(signer.private_key, *signed_for)
    assert refused(signer.public_key_raw, signature).reason == "SELF_CHECK_FAILED"


@pytest.mark.parametrize(
    "message",
    [
        f"{WORKER}\n{KEY}".encode(),
        f"GPU-MARKETPLACE:SIGNED-RESULT:V1\n{WORKER}\n{KEY}".encode(),
        f"GPU-MARKETPLACE:KEY-REGISTRATION:V1\n{WORKER}\n{KEY}\n".encode(),
    ],
    ids=["no-domain", "result-domain", "trailing-newline"],
)
def test_a_signature_over_another_domain_or_form_does_not_pass(signer, message) -> None:
    assert refused(signer.public_key_raw, signer.private_key.sign(message)).reason == "SELF_CHECK_FAILED"


@pytest.mark.parametrize("field", ["worker_id", "key_id"])
@pytest.mark.parametrize("bad", [uuid1(), str(uuid4()), None], ids=["uuid1", "str", "none"])
def test_identities_must_be_uuid4(signer, field, bad) -> None:
    assert refused(signer.public_key_raw, **{field: bad}).reason == "IDENTITY_NOT_UUID4"


def test_a_refusal_is_typed_and_never_echoes_key_or_signature(signer) -> None:
    error = refused(signer.public_key_raw, b"S" * 64)
    assert isinstance(error, ValueError)
    assert not isinstance(error, SignedV1VerificationFault)  # not a verification fault or verdict
    assert error.args == ("PUBLIC_KEY_NOT_ADMISSIBLE: SELF_CHECK_FAILED",)
    assert error.__context__ is None and error.__cause__ is None
