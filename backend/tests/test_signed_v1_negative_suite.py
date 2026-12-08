"""TV3-P2C-15 (isolated part): negative cases missing from the P2C-07 and P2C-08 suites.

Pure tests: no database, HTTP, Session or clock. Matrix and traceability:
``docs/development/handoffs/phase2/TV3_P2C15_NEGATIVE_MATRIX.md``.

Fixtures: Ed25519 keys are created in memory and never written anywhere. The size
and depth limits are the PROPOSED_* values (PENDING_PARAMS), passed explicitly.
Oracles come from ADR-004 (field set, encodings, signed bytes) and Phase 2C sections
6.6.2/6.6.3 (four definitive codes; everything else is a fault, never a verdict).
"""

from __future__ import annotations

import base64
import hashlib
import json
import traceback
from uuid import UUID

import pytest
import rfc8785
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from gpu_marketplace.result_verification.verifier_v1 import (
    SIGNED_RESULT_V1_PREFIX,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    SignedV1VerificationFault,
    TrustedInboxBindingV1,
    TrustedKeyError,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    read_signed_key_id_v1,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
    SIGNATURE_ENCODING,
    SignedV1WireError,
    WireErrorCode,
    parse_signed_envelope_v1,
)

LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}
MARKER = "SECRET-MARKER-p2c15"

PAYLOAD = {
    "schema_version": "1",
    "result_id": "11111111-1111-4111-8111-111111111111",
    "job_id": "22222222-2222-4222-8222-222222222222",
    "attempt_id": "33333333-3333-4333-8333-333333333333",
    "worker_id": "44444444-4444-4444-8444-444444444444",
    "listing_id": "55555555-5555-4555-8555-555555555555",
    "outcome": "SUCCESS",
    "failure_reason": None,
    "result_digest": "sha256:" + "ab" * 32,
    "finished_at": "2026-10-18T08:00:00.000000Z",
    "key_id": "66666666-6666-4666-8666-666666666666",
}


# --- fixtures -----------------------------------------------------------------------


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def public_raw(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def sign(private: Ed25519PrivateKey, payload: dict) -> bytes:
    """Signature over the domain prefix plus JCS, computed without the parser under test."""
    return private.sign(SIGNED_RESULT_V1_PREFIX + rfc8785.dumps(payload))


def envelope(payload: object = PAYLOAD, signature: str = "A" * 86) -> bytes:
    return json.dumps(
        {"payload": payload, "signature": signature, "signature_encoding": SIGNATURE_ENCODING},
        separators=(",", ":"),
    ).encode("utf-8")


def signed_envelope(private: Ed25519PrivateKey, payload: dict = PAYLOAD) -> bytes:
    return envelope(payload, b64url(sign(private, payload)))


def binding_for(raw: bytes, payload: dict = PAYLOAD, **over) -> TrustedInboxBindingV1:
    values = {
        "inbox_id": UUID("77777777-7777-4777-8777-777777777777"),
        "result_id": UUID(payload["result_id"]),
        "envelope_sha256": hashlib.sha256(raw).digest(),
        "job_id": UUID(payload["job_id"]),
        "attempt_id": UUID(payload["attempt_id"]),
        "worker_id": UUID(payload["worker_id"]),
        "listing_id": UUID(payload["listing_id"]),
    }
    values.update(over)
    return TrustedInboxBindingV1(**values)


def key_row(public_key_raw: bytes) -> TrustedWorkerKeyV1:
    return TrustedWorkerKeyV1(
        key_id=UUID(PAYLOAD["key_id"]),
        worker_id=UUID(PAYLOAD["worker_id"]),
        public_key_raw=public_key_raw,
        retired_at=None,
    )


def verify(raw: bytes, binding: TrustedInboxBindingV1, public_key_raw: bytes):
    return verify_signed_result_v1(raw, binding=binding, key=key_row(public_key_raw), **LIMITS)


def parse_rejects(raw: bytes, code: WireErrorCode) -> SignedV1WireError:
    with pytest.raises(SignedV1WireError) as caught:
        parse_signed_envelope_v1(raw, **LIMITS)
    assert caught.value.code is code
    return caught.value


def with_raw_field(field: str, raw_json: bytes) -> bytes:
    """The valid envelope with one payload member's JSON text replaced byte for byte."""
    old = f'"{field}":{json.dumps(PAYLOAD[field])}'.encode()
    assert envelope().count(old) == 1
    return envelope().replace(old, f'"{field}":'.encode() + raw_json)


# --- structure and JSON syntax ------------------------------------------------------


@pytest.mark.parametrize("payload", [None, [], [PAYLOAD], "x", 1, True, {}], ids=repr)
def test_payload_that_is_not_the_eleven_member_object_is_payload_shape(payload) -> None:
    parse_rejects(envelope(payload), WireErrorCode.PAYLOAD_SHAPE)


@pytest.mark.parametrize(
    "raw",
    [
        envelope()[:-1] + b",}",
        envelope()[:-1] + b"/*c*/}",
        envelope().replace(b'"', b"'"),
        envelope().replace(b'"schema_version"', b"schema_version"),
        with_raw_field("schema_version", b"01"),
        with_raw_field("schema_version", b'"1\t"'),  # raw control character inside a string
        with_raw_field("schema_version", b'"\x00"'),
        with_raw_field("schema_version", b'"\\x31"'),
        envelope()[: len(envelope()) // 2],
    ],
    ids=["trailing-comma", "comment", "single-quotes", "bare-key", "leading-zero", "raw-tab", "raw-nul",
         "bad-escape", "truncated"],
)
def test_non_rfc8259_syntax_is_malformed_json(raw) -> None:
    parse_rejects(raw, WireErrorCode.MALFORMED_JSON)


@pytest.mark.parametrize(
    "raw",
    [
        envelope()[:-1] + b',"x":{"a":1,"a":1}}',
        envelope()[:-1] + b',"x":[{"a":1,"a":2}]}',
        envelope()[:-1] + b',"payload":{}}',
        envelope().replace(b'"job_id"', f'"job_id":"{PAYLOAD["job_id"]}","job_id"'.encode()),
    ],
    ids=["nested-object", "object-in-array", "payload-twice", "identical-values"],
)
def test_duplicate_member_at_any_depth_even_with_identical_values(raw) -> None:
    parse_rejects(raw, WireErrorCode.DUPLICATE_MEMBER)


# --- I-JSON: encoding, surrogates, numbers ------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        with_raw_field("schema_version", b'"\xed\xa0\x80"'),  # UTF-8 encoded surrogate
        with_raw_field("schema_version", b'"\xc0\xb1"'),  # overlong "1"
        with_raw_field("schema_version", b'"\xf4\x90\x80\x80"'),  # above U+10FFFF
        envelope().decode().encode("utf-16"),
    ],
    ids=["encoded-surrogate", "overlong", "above-max", "utf-16"],
)
def test_ill_formed_utf8_is_not_utf8(raw) -> None:
    parse_rejects(raw, WireErrorCode.NOT_UTF8)


@pytest.mark.parametrize("field", [name for name in PAYLOAD])
@pytest.mark.parametrize("escape", [b'"\\ud800"', b'"\\udc00"'], ids=["high", "low"])
def test_lone_surrogate_escape_in_any_payload_value_is_field_value(field, escape) -> None:
    parse_rejects(with_raw_field(field, escape), WireErrorCode.FIELD_VALUE)


def test_lone_surrogate_member_name_is_payload_shape() -> None:
    parse_rejects(envelope().replace(b'"job_id"', b'"\\ud800"'), WireErrorCode.PAYLOAD_SHAPE)


@pytest.mark.parametrize("field", [name for name in PAYLOAD])
@pytest.mark.parametrize(
    "number",
    [b"9007199254740993", b"-9007199254740993", b"1e999", b"-1e999", b"1e-999", b"-0.0", b"1" + b"0" * 400],
    ids=["2^53+1", "-2^53-1", "overflow", "neg-overflow", "underflow", "neg-zero", "huge-int"],
)
def test_any_number_in_a_payload_member_is_field_value(field, number) -> None:
    parse_rejects(with_raw_field(field, number), WireErrorCode.FIELD_VALUE)


def test_an_oversized_string_member_is_refused_by_the_proposed_size_bound() -> None:
    payload = {**PAYLOAD, "result_digest": "sha256:" + "a" * PROPOSED_MAX_ENVELOPE_BYTES}
    parse_rejects(envelope(payload), WireErrorCode.TOO_LARGE)


def test_a_depth_limit_below_the_stored_envelope_is_drift_not_a_verdict() -> None:
    private = Ed25519PrivateKey.generate()
    raw = signed_envelope(private)
    with pytest.raises(ParserDriftError):
        verify_signed_result_v1(
            raw, binding=binding_for(raw), key=key_row(public_raw(private)),
            max_bytes=PROPOSED_MAX_ENVELOPE_BYTES, max_depth=1,
        )


# --- signature encoding and tampering -----------------------------------------------


def test_every_non_canonical_final_signature_character_is_refused() -> None:
    # 86 characters carry 516 bits for 512: only A, Q, g, w leave the 4 spare bits zero.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    for last in alphabet:
        raw = envelope(signature="A" * 85 + last)
        if last in "AQgw":
            parse_signed_envelope_v1(raw, **LIMITS)
        else:
            parse_rejects(raw, WireErrorCode.FIELD_VALUE)


def test_flipping_any_single_signature_bit_is_invalid_signature() -> None:
    private = Ed25519PrivateKey.generate()
    public = public_raw(private)
    signature = sign(private, PAYLOAD)
    good = envelope(signature=b64url(signature))
    assert type(verify(good, binding_for(good), public)) is VerifiedV1Receipt
    for bit in range(len(signature) * 8):
        flipped = bytearray(signature)
        flipped[bit // 8] ^= 1 << (bit % 8)
        raw = envelope(signature=b64url(bytes(flipped)))
        result = verify(raw, binding_for(raw), public)
        assert type(result) is RejectedV1Receipt, bit
        assert result.rejection_code is RejectionCodeV1.INVALID_SIGNATURE, bit


def test_swapping_the_failure_reason_after_signing_is_invalid_signature() -> None:
    private = Ed25519PrivateKey.generate()
    signed = {**PAYLOAD, "outcome": "FAILED", "failure_reason": "WORKER_FAULT"}
    altered = {**signed, "failure_reason": "JOB_FAULT"}
    raw = envelope(altered, b64url(sign(private, signed)))
    result = verify(raw, binding_for(raw, altered), public_raw(private))
    assert result.rejection_code is RejectionCodeV1.INVALID_SIGNATURE


def test_forged_key_claiming_the_registered_key_id_is_invalid_signature() -> None:
    registered, attacker = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    raw = signed_envelope(attacker)  # same key_id and worker_id as the registered row
    result = verify(raw, binding_for(raw), public_raw(registered))
    assert type(result) is RejectedV1Receipt
    assert result.rejection_code is RejectionCodeV1.INVALID_SIGNATURE


# --- correctly signed, but not a V1 claim (SIG-07, ENUM-04..06) ---------------------


@pytest.mark.parametrize(
    "payload",
    [
        {**PAYLOAD, "schema_version": "2"},
        {**PAYLOAD, "extra": "x"},
        {name: value for name, value in PAYLOAD.items() if name != "finished_at"},
        {**PAYLOAD, "failure_reason": "WORKER_FAULT"},
        {**PAYLOAD, "failure_reason": "JOB_FAULT"},
        {**PAYLOAD, "outcome": "FAILED"},
        {**PAYLOAD, "outcome": "FAILED", "failure_reason": "SYSTEM_FAULT"},
    ],
    ids=["v2", "extra", "missing", "success+worker", "success+job", "failed+null", "failed+system"],
)
def test_a_genuine_signature_never_rescues_a_payload_that_is_not_strict_v1(payload) -> None:
    private = Ed25519PrivateKey.generate()
    raw = signed_envelope(private, payload)
    with pytest.raises(SignedV1WireError):
        parse_signed_envelope_v1(raw, **LIMITS)
    # If such bytes were ever stored, that is drift: a fault, never a receipt.
    with pytest.raises(ParserDriftError):
        verify(raw, binding_for(raw), public_raw(private))


# --- replay and evidence mapping ----------------------------------------------------


def _other_bytes_same_result_id(private: Ed25519PrivateKey) -> dict[str, bytes]:
    original = signed_envelope(private)
    other_claim = {**PAYLOAD, "result_digest": "sha256:" + "cd" * 32}
    return {
        "whitespace": original + b" ",
        "reordered": json.dumps(dict(reversed(list(json.loads(original).items())))).encode(),
        "other-signed-claim": signed_envelope(private, other_claim),
        "not-json": b"{",
    }


@pytest.mark.parametrize("variant", ["whitespace", "reordered", "other-signed-claim", "not-json"])
def test_other_bytes_against_the_stored_hash_are_evidence_integrity_before_parsing(variant) -> None:
    private = Ed25519PrivateKey.generate()
    stored = binding_for(signed_envelope(private))
    replay = _other_bytes_same_result_id(private)[variant]
    with pytest.raises(EvidenceIntegrityError):
        verify(replay, stored, public_raw(private))
    with pytest.raises(EvidenceIntegrityError):
        read_signed_key_id_v1(replay, envelope_sha256=stored.envelope_sha256, **LIMITS)


def test_identical_replay_gives_an_identical_receipt() -> None:
    private = Ed25519PrivateKey.generate()
    raw = signed_envelope(private)
    assert verify(raw, binding_for(raw), public_raw(private)) == verify(raw, binding_for(raw), public_raw(private))


def test_a_second_signed_claim_with_the_same_result_id_is_left_to_the_inbox() -> None:
    # The pure verifier holds no history: with its own binding the second claim verifies.
    # "409 collision / one accepted result" is a TV2/P2C-11/16 oracle, PENDING here.
    private = Ed25519PrivateKey.generate()
    first = signed_envelope(private)
    second = _other_bytes_same_result_id(private)["other-signed-claim"]
    one = verify(first, binding_for(first), public_raw(private))
    two = verify(second, binding_for(second), public_raw(private))
    assert one.result_id == two.result_id
    assert one.envelope_sha256 != two.envelope_sha256


# --- no input, key or signature in errors (P2C-ACC-08) ------------------------------


def _assert_clean(error: BaseException, forbidden: tuple[str, ...]) -> None:
    rendered = (str(error), repr(error), repr(error.args), "".join(traceback.format_exception(error)))
    for text in rendered:
        for secret in forbidden:
            assert secret not in text


@pytest.mark.parametrize(
    "raw,code",
    [
        (b" " * PROPOSED_MAX_ENVELOPE_BYTES + MARKER.encode(), WireErrorCode.TOO_LARGE),
        (b"\xff" + MARKER.encode(), WireErrorCode.NOT_UTF8),
        (b"[[[[[" + MARKER.encode(), WireErrorCode.TOO_DEEP),
        (b'{"' + MARKER.encode() + b'":', WireErrorCode.MALFORMED_JSON),
        (f'{{"{MARKER}":1,"{MARKER}":1}}'.encode(), WireErrorCode.DUPLICATE_MEMBER),
        (f'{{"{MARKER}":NaN}}'.encode(), WireErrorCode.NON_JSON_CONSTANT),
        (f'{{"{MARKER}":1}}'.encode(), WireErrorCode.ENVELOPE_SHAPE),
        (envelope({**PAYLOAD, MARKER: MARKER}), WireErrorCode.PAYLOAD_SHAPE),
        (envelope({**PAYLOAD, "finished_at": MARKER}), WireErrorCode.FIELD_VALUE),
    ],
    ids=lambda value: value.value if isinstance(value, WireErrorCode) else "raw",
)
def test_every_wire_error_traceback_is_free_of_input(raw, code) -> None:
    _assert_clean(parse_rejects(raw, code), (MARKER,))


def test_verification_fault_tracebacks_hold_no_private_key_signature_or_payload() -> None:
    private = Ed25519PrivateKey.generate()
    seed = private.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    public = public_raw(private)
    raw = signed_envelope(private)
    signature = json.loads(raw)["signature"]
    forbidden = (
        seed.hex(), b64url(seed), repr(seed), public.hex(), repr(public),
        signature, raw.decode(), PAYLOAD["result_digest"], PAYLOAD["job_id"],
    )
    drifted = envelope({**PAYLOAD, "extra": "x"}, signature)
    cases = [
        (EvidenceIntegrityError, raw + b" ", binding_for(raw), public),
        (EvidenceIntegrityError, raw, binding_for(raw, result_id=UUID(int=1)), public),
        (ParserDriftError, drifted, binding_for(drifted), public),
        (TrustedKeyError, raw, binding_for(raw), seed + b"\x00"),
    ]
    for fault, body, binding, key in cases:
        with pytest.raises(fault) as caught:
            verify(body, binding, key)
        assert isinstance(caught.value, SignedV1VerificationFault)
        _assert_clean(caught.value, forbidden)


def test_rejected_receipt_repr_holds_no_signature_payload_claim_or_key() -> None:
    registered, attacker = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    raw = signed_envelope(attacker)
    text = repr(verify(raw, binding_for(raw), public_raw(registered)))
    for secret in (json.loads(raw)["signature"], PAYLOAD["result_digest"], public_raw(registered).hex()):
        assert secret not in text
