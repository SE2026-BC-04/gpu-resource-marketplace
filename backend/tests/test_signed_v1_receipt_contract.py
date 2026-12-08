"""TV3-P2C-13: consumer contract of the typed Signed Result V1 receipts.

Pins what TV1 (Manager), TV2 (ports) and TV5 (policy) may rely on, from
``P2B_UOW_INTERFACES.md`` (``P2E-VERDICT-CONTRACT-01``, still ``PENDING_ACK``, and
``B-IF-07``). Only cases not already covered by ``test_signed_v1_verifier.py``.

Pure tests: no database, HTTP or Session. The receipts are typed carriers, not a
security boundary. The locked recheck belongs to the future adapter and is NOT_RUN.
The size and depth limits are the PROPOSED_* values (PENDING_PARAMS).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from uuid import UUID

import pytest

from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    SIGNED_RESULT_V1_PREFIX,
    RejectedV1Receipt,
    RejectionCodeV1,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
)

# --- ADR-004 section 3.4 public vector (copied from the ADR) -------------------------

VECTOR_JCS = (
    b'{"attempt_id":"33333333-3333-4333-8333-333333333333","failure_reason":null,'
    b'"finished_at":"2026-10-18T08:00:00.000000Z","job_id":"22222222-2222-4222-8222-222222222222",'
    b'"key_id":"66666666-6666-4666-8666-666666666666","listing_id":"55555555-5555-4555-8555-555555555555",'
    b'"outcome":"SUCCESS",'
    b'"result_digest":"sha256:09f2515ffa28dcb5b292d813bab12b968bcad73292ef2a98d63ca3ed77e2af38",'
    b'"result_id":"11111111-1111-4111-8111-111111111111","schema_version":"1",'
    b'"worker_id":"44444444-4444-4444-8444-444444444444"}'
)
VECTOR_SIGNED_BYTES_SHA256 = "152b4b0f1dd8c4a1ed96524247dc682892a0cfa661fbc396d32af5bfdcd16728"
VECTOR_SIGNATURE = (
    "903mx-bzZtTjVuZR_r6BfuZt-ghu4IG_Tknq1_wkFTv4SFE91BJ_1uDXwt-AGU71cki9s-xzwU8QdRQOWQT2AQ"
)
VECTOR_PUBLIC_KEY = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
# Public-key fingerprint of Phase 2C section 7.2 / B-IF-06: lowercase hex SHA-256 of the 32 raw bytes.
VECTOR_PUBLIC_KEY_FINGERPRINT = "21fe31dfa154a261626bf854046fd2271b7bed4b6abe45aa58877ef47f9721b9"
INBOX_ID = UUID("77777777-7777-4777-8777-777777777777")
OTHER_ID = UUID("aaaaaaaa-1111-4111-8111-111111111111")
LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}

# --- the contract: field name -> annotation ------------------------------------------

VERIFIED_FIELDS = {
    "schema_version": "str",
    "inbox_id": "UUID",
    "result_id": "UUID",
    "envelope_sha256": "bytes",
    "job_id": "UUID",
    "attempt_id": "UUID",
    "worker_id": "UUID",
    "listing_id": "UUID",
    "key_id": "UUID",
    "outcome": "str",
    "failure_reason": "str | None",
    "result_digest": "str",
    "finished_at_wire": "str",
    "payload_jcs_raw": "bytes",
    "signature_raw": "bytes",
}
REJECTED_FIELDS = {
    "inbox_id": "UUID",
    "result_id": "UUID",
    "envelope_sha256": "bytes",
    "job_id": "UUID",
    "attempt_id": "UUID",
    "rejection_code": "RejectionCodeV1",
}
RUNTIME_TYPES = {
    "UUID": (UUID,),
    "bytes": (bytes,),
    "str": (str,),
    "str | None": (str, type(None)),
    "RejectionCodeV1": (RejectionCodeV1,),
}


def _envelope() -> bytes:
    # Pretty-printed on purpose: the raw envelope bytes differ from the signed JCS bytes.
    return json.dumps(
        {
            "payload": json.loads(VECTOR_JCS),
            "signature": VECTOR_SIGNATURE,
            "signature_encoding": "base64url-no-padding",
        },
        indent=2,
    ).encode("utf-8")


def _verify(raw: bytes, key) -> VerifiedV1Receipt | RejectedV1Receipt:
    payload = json.loads(VECTOR_JCS)
    binding = TrustedInboxBindingV1(
        inbox_id=INBOX_ID,
        result_id=UUID(payload["result_id"]),
        envelope_sha256=hashlib.sha256(raw).digest(),
        job_id=UUID(payload["job_id"]),
        attempt_id=UUID(payload["attempt_id"]),
        worker_id=UUID(payload["worker_id"]),
        listing_id=UUID(payload["listing_id"]),
    )
    return verify_signed_result_v1(raw, binding=binding, key=key, **LIMITS)


def _vector_key() -> TrustedWorkerKeyV1:
    payload = json.loads(VECTOR_JCS)
    return TrustedWorkerKeyV1(
        key_id=UUID(payload["key_id"]),
        worker_id=UUID(payload["worker_id"]),
        public_key_raw=VECTOR_PUBLIC_KEY,
        retired_at=None,
    )


def _verified() -> VerifiedV1Receipt:
    receipt = _verify(_envelope(), _vector_key())
    assert type(receipt) is VerifiedV1Receipt
    return receipt


def _rejected() -> RejectedV1Receipt:
    receipt = _verify(_envelope(), KEY_ABSENT)
    assert type(receipt) is RejectedV1Receipt
    return receipt


BUILDERS = {"verified": (_verified, VERIFIED_FIELDS), "rejected": (_rejected, REJECTED_FIELDS)}


# --- 1: field names and types, no verified flag, no envelope / Session / DB object ---


@pytest.mark.parametrize("kind", list(BUILDERS))
def test_public_fields_have_exactly_the_contract_names_and_types(kind) -> None:
    build, expected = BUILDERS[kind]
    receipt = build()
    declared = {f.name: f.type for f in dataclasses.fields(receipt)}
    assert declared.pop("_issuer") == "object"
    assert declared == expected
    for name, annotation in expected.items():
        # Exact types: no subclass, bytearray, memoryview, ORM row or Session can hide here.
        assert type(getattr(receipt, name)) in RUNTIME_TYPES[annotation], name


@pytest.mark.parametrize("kind", list(BUILDERS))
def test_no_boolean_verdict_flag_and_no_raw_envelope_is_carried(kind) -> None:
    raw = _envelope()
    receipt = BUILDERS[kind][0]()
    for name in ("verified", "is_verified", "valid", "is_valid", "original_envelope_raw", "session"):
        assert not hasattr(receipt, name), name
    values = [getattr(receipt, f.name) for f in dataclasses.fields(receipt)]
    assert not any(type(value) is bool for value in values)
    assert raw not in values


def test_verified_outcome_values_match_the_contract_for_the_vector() -> None:
    receipt = _verified()
    assert (receipt.schema_version, receipt.outcome, receipt.failure_reason) == ("1", "SUCCESS", None)


# --- 2: frozen + slots ----------------------------------------------------------------


@pytest.mark.parametrize("kind", list(BUILDERS))
def test_receipts_are_slotted_and_refuse_any_assignment_or_deletion(kind) -> None:
    build, expected = BUILDERS[kind]
    receipt = build()
    assert "__slots__" in vars(type(receipt)) and not hasattr(receipt, "__dict__")
    for name in (*expected, "_issuer"):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(receipt, name, None)
        with pytest.raises(dataclasses.FrozenInstanceError):
            delattr(receipt, name)
    # A new attribute: frozen+slots raises TypeError instead of FrozenInstanceError on some CPython versions.
    with pytest.raises((AttributeError, TypeError)):
        receipt.verified = True
    assert not hasattr(receipt, "verified")


# --- 3: known property, pinned (NOT a security control) -------------------------------


@pytest.mark.parametrize(
    "kind,changes",
    [
        ("verified", {"job_id": OTHER_ID}),
        ("verified", {"result_digest": "sha256:" + "1" * 64}),
        ("verified", {"finished_at_wire": "2000-01-01T00:00:00.000000Z"}),
        ("verified", {"payload_jcs_raw": b"{}"}),
        ("verified", {"signature_raw": bytes(64)}),
        ("rejected", {"rejection_code": RejectionCodeV1.INVALID_SIGNATURE}),
        ("rejected", {"inbox_id": OTHER_ID}),
    ],
)
def test_replace_keeps_the_issuer_so_consumer_must_recheck_under_locks_b_if_07(kind, changes) -> None:
    """Not a security boundary: consumer must re-check under locks (B-IF-07)."""
    original = BUILDERS[kind][0]()
    modified = dataclasses.replace(original, **changes)
    assert type(modified) is type(original)
    assert modified._issuer is original._issuer
    for name, value in changes.items():
        assert getattr(modified, name) == value != getattr(original, name)


# --- 4: closed rejection enum, redacted repr / str ------------------------------------


def test_rejection_code_is_a_closed_enum_without_aliases() -> None:
    assert list(RejectionCodeV1.__members__) == [code.value for code in RejectionCodeV1]
    assert set(RejectionCodeV1.__members__) == {
        "UNKNOWN_KEY", "KEY_WORKER_MISMATCH", "CONTEXT_MISMATCH", "INVALID_SIGNATURE",
    }
    for unknown in ("NOT_SELECTED", "ALREADY_TERMINAL", "BINDING_MISMATCH"):
        with pytest.raises(ValueError):
            RejectionCodeV1(unknown)
    with pytest.raises(TypeError):

        class Extended(RejectionCodeV1):
            EXTRA = "EXTRA"


@pytest.mark.parametrize("kind", list(BUILDERS))
@pytest.mark.parametrize("render", [repr, str, "{}".format], ids=["repr", "str", "format"])
def test_text_forms_never_show_payload_signature_or_key_bytes(kind, render) -> None:
    verified = _verified()
    text = render(BUILDERS[kind][0]())
    assert "payload_jcs_raw" not in text and "signature_raw" not in text and "_issuer" not in text
    for secret in (verified.payload_jcs_raw, verified.signature_raw, VECTOR_PUBLIC_KEY):
        assert repr(secret) not in text and secret.hex() not in text
    assert VECTOR_SIGNATURE not in text


# --- 5: exact evidence bytes ----------------------------------------------------------


@pytest.mark.parametrize("kind", list(BUILDERS))
def test_envelope_sha256_is_over_the_exact_examined_bytes(kind) -> None:
    receipt = BUILDERS[kind][0]()
    assert receipt.envelope_sha256 == hashlib.sha256(_envelope()).digest()
    compact = json.dumps(json.loads(_envelope()), separators=(",", ":")).encode()
    assert receipt.envelope_sha256 != hashlib.sha256(compact).digest()


def test_payload_jcs_raw_is_the_adr004_signed_payload_without_the_prefix() -> None:
    receipt = _verified()
    assert receipt.payload_jcs_raw == VECTOR_JCS and len(VECTOR_JCS) == 500
    signed = SIGNED_RESULT_V1_PREFIX + receipt.payload_jcs_raw
    assert hashlib.sha256(signed).hexdigest() == VECTOR_SIGNED_BYTES_SHA256


# --- 6: known-answer vector for the public-key fingerprint (P2B-DRT-29) ---------------


def test_adr004_public_key_fingerprint_known_answer() -> None:
    """Pins the vector only. The Manager/DB-side equality of P2B-DRT-29 needs PostgreSQL: NOT_RUN.

    This is the key fingerprint. No "signed-payload fingerprint" is defined by the current
    contract (superseded by payload_jcs_raw / signature_raw), so none is pinned here.
    """
    assert hashlib.sha256(VECTOR_PUBLIC_KEY).hexdigest() == VECTOR_PUBLIC_KEY_FINGERPRINT
