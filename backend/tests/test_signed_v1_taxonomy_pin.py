"""Pinned fault taxonomy of the Signed Result V1 parser and verifier (TV3-SF-1).

One input for every wire code, rejection code, fault reason, argument error and
the verified result, plus inputs that satisfy two failures to pin the check order.
The expected values are literals about behaviour only (no traceback or chain
detail), so this file gives the same result before and after the redaction change.
"""

from __future__ import annotations

import dataclasses
import hashlib
from uuid import UUID

import pytest
from test_signed_v1_verifier import (
    LIMITS,
    OTHER_UUID,
    VECTOR_PAYLOAD,
    VECTOR_SIGNATURE,
    binding_for,
    key_for,
    make_envelope,
    payload_with,
)

from gpu_marketplace.result_verification import verifier_v1
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    read_signed_key_id_v1,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    SignedV1WireError,
    WireErrorCode,
    extract_signed_parts_v1,
    parse_signed_envelope_v1,
)

GOOD = make_envelope()
OTHER = UUID(OTHER_UUID)
ZERO_SIGNATURE = make_envelope(signature="A" * 86)
IDENTITY_KEY = bytes.fromhex("01" + "00" * 31)

WIRE_INPUTS = {
    "NOT_BYTES": bytearray(GOOD),
    "TOO_LARGE": b"\xff" * 16385,  # size is checked before UTF-8
    "NOT_UTF8": b"\xff",
    "TOO_DEEP": b"[[[[[",  # depth is checked before JSON syntax
    "MALFORMED_JSON": b"{",
    "DUPLICATE_MEMBER": b'{"a":1,"a":2}',
    "NON_JSON_CONSTANT": b'{"a":NaN}',
    "ENVELOPE_SHAPE": b'{"a":1}',
    "PAYLOAD_SHAPE": make_envelope({}),
    "FIELD_VALUE": make_envelope(payload_with(schema_version="2")),
}


def _verify(raw=GOOD, binding=None, key=None, **limits):
    return verify_signed_result_v1(
        raw,
        binding=binding_for(GOOD, envelope_sha256=hashlib.sha256(raw).digest()) if binding is None else binding,
        key=key_for() if key is None else key,
        **(limits or LIMITS),
    )


def _read(raw=GOOD, sha=None, **limits):
    return read_signed_key_id_v1(
        raw, envelope_sha256=hashlib.sha256(raw).digest() if sha is None else sha, **(limits or LIMITS)
    )


def _raising(error):
    def fail(*args, **kwargs):
        raise error

    return fail


def _loader(monkeypatch, load=None, verify=None):
    class Key:
        pass

    Key.verify = staticmethod(_raising(verify))

    class Factory:
        from_public_bytes = staticmethod(_raising(load) if load else lambda raw: Key())

    monkeypatch.setattr(verifier_v1, "Ed25519PublicKey", Factory)


def _patched(monkeypatch, name, error, call):
    monkeypatch.setattr(verifier_v1, name, _raising(error))
    return call()


def _after(monkeypatch, call, **loader):
    _loader(monkeypatch, **loader)
    return call()


DRIFT = SignedV1WireError(WireErrorCode.TOO_DEEP)
WRONG_CONTEXT = binding_for(GOOD, job_id=OTHER)

CASES = {
    "verified": lambda m: _verify(),
    "reject-context": lambda m: _verify(binding=WRONG_CONTEXT),
    "reject-unknown-key": lambda m: _verify(key=KEY_ABSENT),
    "reject-key-worker": lambda m: _verify(key=key_for(worker_id=OTHER)),
    "reject-signature": lambda m: _verify(ZERO_SIGNATURE),
    "order-context-before-unknown-key": lambda m: _verify(binding=WRONG_CONTEXT, key=KEY_ABSENT),
    "order-unknown-key-before-signature": lambda m: _verify(ZERO_SIGNATURE, key=KEY_ABSENT),
    "order-key-worker-before-key-material": lambda m: _verify(key=key_for(worker_id=OTHER, public_key_raw=b"x")),
    "evidence-hash": lambda m: _verify(b"{", binding=binding_for(GOOD)),
    "evidence-result-id": lambda m: _verify(binding=binding_for(GOOD, result_id=OTHER)),
    "order-result-id-before-context": lambda m: _verify(binding=binding_for(GOOD, result_id=OTHER, job_id=OTHER)),
    "drift-parse": lambda m: _verify(b"{"),
    "drift-extract": lambda m: _patched(m, "extract_signed_parts_v1", DRIFT, _verify),
    "key-wrong-row": lambda m: _verify(key=key_for(key_id=OTHER)),
    "order-wrong-row-before-key-worker": lambda m: _verify(key=key_for(key_id=OTHER, worker_id=OTHER)),
    "key-not-32-bytes": lambda m: _verify(key=key_for(public_key_raw=b"x")),
    "key-non-canonical": lambda m: _verify(key=key_for(public_key_raw=b"\xff" * 32)),
    "key-small-order": lambda m: _verify(key=key_for(public_key_raw=IDENTITY_KEY)),
    "key-loader-value-error": lambda m: _after(m, _verify, load=ValueError("x")),
    "internal-loader": lambda m: _after(m, _verify, load=RuntimeError("x")),
    "internal-primitive": lambda m: _after(m, _verify, verify=RuntimeError("x")),
    "internal-primitive-value-error": lambda m: _after(m, _verify, verify=ValueError("x")),
    "internal-parse": lambda m: _patched(m, "parse_signed_envelope_v1", RuntimeError("x"), _verify),
    "internal-extract": lambda m: _patched(m, "extract_signed_parts_v1", RuntimeError("x"), _verify),
    "argument-type": lambda m: _verify(key=object()),
    "argument-limit": lambda m: _verify(max_bytes=0, max_depth=4),
    "read-ok": lambda m: _read(),
    "read-evidence": lambda m: _read(sha=bytes(32)),
    "read-drift": lambda m: _read(b"{"),
    "read-internal": lambda m: _patched(m, "parse_signed_envelope_v1", RuntimeError("x"), _read),
    "read-argument": lambda m: _read(sha=b"x"),
    "parse-limit": lambda m: parse_signed_envelope_v1(GOOD, max_bytes=0, max_depth=4),
    **{
        f"{label}-{code}": lambda m, f=function, raw=raw: f(raw, **LIMITS)
        for label, function in (("parse", parse_signed_envelope_v1), ("extract", extract_signed_parts_v1))
        for code, raw in WIRE_INPUTS.items()
    },
}


def outcome(name: str, monkeypatch: pytest.MonkeyPatch):
    """A comparable description of what a case returned or raised."""
    try:
        result = CASES[name](monkeypatch)
    except SignedV1WireError as error:
        return ("SignedV1WireError", error.code.value, str(error))
    except verifier_v1.SignedV1VerificationFault as error:
        return (type(error).__name__, error.category, error.reason, str(error))
    except (TypeError, ValueError) as error:
        return (type(error).__name__, str(error))
    finally:
        monkeypatch.undo()
    if dataclasses.is_dataclass(result):
        values = {
            f.name: getattr(result, f.name)
            for f in dataclasses.fields(result)
            if f.name != "_issuer"
        }
        return (type(result).__name__, {k: v.hex() if type(v) is bytes else str(v) for k, v in values.items()})
    return (type(result).__name__, str(result))


def _fault(kind: str, category: str, reason: str):
    return (kind, category, reason, f"{category}: {reason}")


def _evidence(reason):
    return _fault("EvidenceIntegrityError", "EVIDENCE_INTEGRITY", reason)


def _drift(code):
    return _fault("ParserDriftError", "PARSER_DRIFT", f"ENVELOPE_NOT_STRICT_V1_{code}")


def _key(reason):
    return _fault("TrustedKeyError", "TRUSTED_KEY", reason)


INTERNAL = _fault("VerifierInternalError", "VERIFIER_INTERNAL", "UNEXPECTED_FAILURE")

FAULTS = {
    "evidence-hash": _evidence("ENVELOPE_HASH_MISMATCH"),
    "evidence-result-id": _evidence("RESULT_ID_MISMATCH"),
    "order-result-id-before-context": _evidence("RESULT_ID_MISMATCH"),
    "drift-parse": _drift("MALFORMED_JSON"),
    "drift-extract": _drift("TOO_DEEP"),
    "key-wrong-row": _key("KEY_ROW_NOT_THE_SIGNED_KEY_ID"),
    "order-wrong-row-before-key-worker": _key("KEY_ROW_NOT_THE_SIGNED_KEY_ID"),
    "key-not-32-bytes": _key("PUBLIC_KEY_NOT_32_BYTES"),
    "key-non-canonical": _key("PUBLIC_KEY_NON_CANONICAL_ENCODING"),
    "key-small-order": _key("PUBLIC_KEY_SMALL_ORDER"),
    "key-loader-value-error": _key("PUBLIC_KEY_NOT_LOADABLE"),
    "internal-loader": INTERNAL,
    "internal-primitive": INTERNAL,
    "internal-primitive-value-error": INTERNAL,
    "internal-parse": INTERNAL,
    "internal-extract": INTERNAL,
    "read-evidence": _evidence("ENVELOPE_HASH_MISMATCH"),
    "read-drift": _drift("MALFORMED_JSON"),
    "read-internal": INTERNAL,
    "argument-type": ("TypeError", "key must be a TrustedWorkerKeyV1 or KEY_ABSENT"),
    "argument-limit": ("ValueError", "max_bytes must be positive"),
    "read-argument": ("ValueError", "envelope_sha256 must be exactly 32 bytes"),
    "parse-limit": ("ValueError", "max_bytes must be a positive integer"),
    "read-ok": ("UUID", VECTOR_PAYLOAD["key_id"]),
    **{
        f"{label}-{code}": ("SignedV1WireError", code, f"signed result V1 envelope rejected: {code}")
        for label in ("parse", "extract")
        for code in WIRE_INPUTS
    },
}

REJECTIONS = {
    "reject-context": "CONTEXT_MISMATCH",
    "reject-unknown-key": "UNKNOWN_KEY",
    "reject-key-worker": "KEY_WORKER_MISMATCH",
    "reject-signature": "INVALID_SIGNATURE",
    "order-context-before-unknown-key": "CONTEXT_MISMATCH",
    "order-unknown-key-before-signature": "UNKNOWN_KEY",
    "order-key-worker-before-key-material": "KEY_WORKER_MISMATCH",
}


def test_every_case_has_a_pin_and_every_code_a_case() -> None:
    assert set(CASES) == set(FAULTS) | set(REJECTIONS) | {"verified"}
    assert set(WIRE_INPUTS) == {code.value for code in WireErrorCode}
    assert set(REJECTIONS.values()) == {code.value for code in verifier_v1.RejectionCodeV1}


@pytest.mark.parametrize("name", list(FAULTS))
def test_fault_taxonomy_is_pinned(name: str, monkeypatch) -> None:
    assert outcome(name, monkeypatch) == FAULTS[name]


@pytest.mark.parametrize("name", list(REJECTIONS))
def test_rejection_codes_order_and_receipt_fields_are_pinned(name: str, monkeypatch) -> None:
    kind, fields = outcome(name, monkeypatch)
    assert kind == "RejectedV1Receipt"
    assert list(fields) == ["inbox_id", "result_id", "envelope_sha256", "job_id", "attempt_id", "rejection_code"]
    assert fields["rejection_code"] == REJECTIONS[name]


def test_adr004_verified_receipt_is_pinned(monkeypatch) -> None:
    kind, fields = outcome("verified", monkeypatch)
    assert kind == "VerifiedV1Receipt"
    assert list(fields) == [
        "inbox_id", "result_id", "envelope_sha256", "job_id", "attempt_id", "worker_id",
        "listing_id", "key_id", "schema_version", "outcome", "failure_reason", "result_digest",
        "finished_at_wire", "payload_jcs_raw", "signature_raw",
    ]
    assert fields["envelope_sha256"] == hashlib.sha256(GOOD).hexdigest()
    jcs, signature = extract_signed_parts_v1(GOOD, **LIMITS)
    assert (fields["payload_jcs_raw"], fields["signature_raw"]) == (jcs.hex(), signature.hex())
    assert hashlib.sha256(jcs).hexdigest() == JCS_SHA256
    assert VECTOR_SIGNATURE in GOOD.decode()


JCS_SHA256 = "b137f21924e194bbffbc4c4f5d162af407d71c52a090c5289323838a23bb180b"
