"""Envelope bytes and signatures stay out of text forms and exception chains (TV3-SF-1).

Covered: ``repr``/``str``/``format`` of the parsed carriers, also when nested, and
the ``__cause__``/``__context__`` chain at each translation point. Not covered:
explicit field access or serialization, traceback frame locals, and an ambient
exception the caller was already handling. All markers are synthetic.
"""

from __future__ import annotations

import base64
import dataclasses
import json

import pytest
import rfc8785
from test_signed_v1_verifier import (
    LIMITS,
    VECTOR_PAYLOAD,
    VECTOR_SIGNATURE,
    binding_for,
    key_for,
    make_envelope,
    payload_with,
    verify,
)

from gpu_marketplace.result_verification import verifier_v1, wire_v1
from gpu_marketplace.result_verification.verifier_v1 import (
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    TrustedKeyError,
    VerifiedV1Receipt,
    VerifierInternalError,
    read_signed_key_id_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    SignedV1WireError,
    WireErrorCode,
    extract_signed_parts_v1,
    parse_signed_envelope_v1,
)

MARK = "SYNTHSF1MARK"


@dataclasses.dataclass
class _Holder:
    value: object


RENDERERS = {"repr": repr, "str": str, "format": "{}".format}
NESTINGS = {
    "list": lambda v: [v],
    "tuple": lambda v: (v,),
    "dict": lambda v: {"k": v},
    "dataclass": _Holder,
}


def _parsed():
    return parse_signed_envelope_v1(make_envelope(), **LIMITS)


def _assert_hidden(text: str) -> None:
    assert VECTOR_SIGNATURE not in text
    assert make_envelope().decode() not in text
    assert "raw_envelope" not in text and "signature=" not in text


@pytest.mark.parametrize("render", list(RENDERERS))
@pytest.mark.parametrize("carrier", ["parsed", "envelope"])
def test_text_forms_hide_envelope_and_signature(carrier: str, render: str) -> None:
    value = _parsed() if carrier == "parsed" else _parsed().envelope
    _assert_hidden(RENDERERS[render](value))


@pytest.mark.parametrize("nesting", list(NESTINGS))
def test_nested_carriers_hide_envelope_and_signature(nesting: str) -> None:
    text = repr(NESTINGS[nesting](_parsed()))
    _assert_hidden(text)
    assert VECTOR_PAYLOAD["result_id"] in text  # typed identifiers stay visible


def _assert_no_chain(error: BaseException) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__ is True
    assert MARK not in str(error) + repr(error) + repr(error.args)


BAD_WIRE = {
    "malformed-json": (b'{"' + MARK.encode() + b'":', WireErrorCode.MALFORMED_JSON),
    "integer-limit": (b'{"' + MARK.encode() + b'":' + b"9" * 5000 + b"}", WireErrorCode.MALFORMED_JSON),
    "not-utf8": (MARK.encode() + b"\xff", WireErrorCode.NOT_UTF8),
    "impossible-date": (
        make_envelope(payload_with(finished_at="2026-02-30T00:00:00.000000Z")),
        WireErrorCode.FIELD_VALUE,
    ),
}


@pytest.mark.parametrize("parse", [parse_signed_envelope_v1, extract_signed_parts_v1])
@pytest.mark.parametrize("kind", list(BAD_WIRE))
def test_wire_error_keeps_no_context(kind: str, parse) -> None:
    raw, code = BAD_WIRE[kind]
    with pytest.raises(SignedV1WireError) as caught:
        parse(raw, **LIMITS)
    assert caught.value.code is code
    _assert_no_chain(caught.value)


def _raising(error: BaseException):
    def fail(*args, **kwargs):
        raise error

    return fail


def test_signature_decoder_error_keeps_no_context(monkeypatch) -> None:
    monkeypatch.setattr(wire_v1.base64, "urlsafe_b64decode", _raising(ValueError(MARK)))
    with pytest.raises(SignedV1WireError) as caught:
        parse_signed_envelope_v1(make_envelope(), **LIMITS)
    assert caught.value.code is WireErrorCode.FIELD_VALUE
    _assert_no_chain(caught.value)


def _read_key_id(raw: bytes):
    return read_signed_key_id_v1(raw, envelope_sha256=binding_for(raw).envelope_sha256, **LIMITS)


def _verify_vector(raw: bytes):
    return verify(raw, binding_for(raw), key_for())


ENTRY_POINTS = {"verify": _verify_vector, "read_key_id": _read_key_id}


def _wire_error_holding_input() -> SignedV1WireError:
    error = SignedV1WireError(WireErrorCode.MALFORMED_JSON)
    error.__context__ = ValueError(MARK)
    return error


@pytest.mark.parametrize(
    ("entry", "target"),
    [
        ("verify", "parse_signed_envelope_v1"),
        ("verify", "extract_signed_parts_v1"),
        ("read_key_id", "parse_signed_envelope_v1"),
    ],
)
def test_parser_drift_keeps_no_context(entry: str, target: str, monkeypatch) -> None:
    monkeypatch.setattr(verifier_v1, target, _raising(_wire_error_holding_input()))
    with pytest.raises(ParserDriftError) as caught:
        ENTRY_POINTS[entry](make_envelope())
    assert caught.value.reason == "ENVELOPE_NOT_STRICT_V1_MALFORMED_JSON"
    _assert_no_chain(caught.value)


@pytest.mark.parametrize("entry", list(ENTRY_POINTS))
def test_internal_fault_keeps_no_context(entry: str, monkeypatch) -> None:
    monkeypatch.setattr(verifier_v1, "parse_signed_envelope_v1", _raising(RuntimeError(MARK)))
    with pytest.raises(VerifierInternalError) as caught:
        ENTRY_POINTS[entry](make_envelope())
    assert caught.value.reason == "UNEXPECTED_FAILURE"
    _assert_no_chain(caught.value)


class _Key:
    def __init__(self, error: BaseException) -> None:
        self.verify = _raising(error)


@pytest.mark.parametrize(
    ("stage", "error", "fault", "reason"),
    [
        ("load", ValueError(MARK), TrustedKeyError, "PUBLIC_KEY_NOT_LOADABLE"),
        ("load", RuntimeError(MARK), VerifierInternalError, "UNEXPECTED_FAILURE"),
        ("verify", RuntimeError(MARK), VerifierInternalError, "UNEXPECTED_FAILURE"),
        ("verify", ValueError(MARK), VerifierInternalError, "UNEXPECTED_FAILURE"),
    ],
)
def test_key_and_primitive_faults_keep_no_context(stage, error, fault, reason, monkeypatch) -> None:
    class Factory:
        from_public_bytes = staticmethod(
            _raising(error) if stage == "load" else lambda raw: _Key(error)
        )

    monkeypatch.setattr(verifier_v1, "Ed25519PublicKey", Factory)
    with pytest.raises(fault) as caught:
        _verify_vector(make_envelope())
    assert type(caught.value) is fault and caught.value.reason == reason
    _assert_no_chain(caught.value)


# --- unchanged behaviour ------------------------------------------------------------


def test_adr004_bytes_and_receipt_are_unchanged() -> None:
    raw = make_envelope()
    jcs, signature = extract_signed_parts_v1(raw, **LIMITS)
    assert jcs == rfc8785.dumps(VECTOR_PAYLOAD)
    assert signature == base64.urlsafe_b64decode(VECTOR_SIGNATURE + "==")
    parsed = _parsed()
    assert parsed.raw_envelope == raw and parsed.envelope.signature == VECTOR_SIGNATURE
    assert dataclasses.asdict(parsed)["envelope"]["signature"] == VECTOR_SIGNATURE
    receipt = _verify_vector(raw)
    assert type(receipt) is VerifiedV1Receipt
    assert receipt.payload_jcs_raw == jcs and receipt.signature_raw == signature


def test_wrong_signature_is_still_a_definitive_rejection() -> None:
    envelope = json.loads(make_envelope())
    envelope["signature"] = base64.urlsafe_b64encode(bytes(64)).rstrip(b"=").decode()
    raw = json.dumps(envelope).encode()
    receipt = _verify_vector(raw)
    assert type(receipt) is RejectedV1Receipt
    assert receipt.rejection_code is RejectionCodeV1.INVALID_SIGNATURE


# --- targeted verification (DEC-P2C-SF1-01) ------------------------------------------


@pytest.mark.parametrize("entry", list(ENTRY_POINTS))
def test_real_parser_drift_keeps_no_context(entry: str) -> None:
    with pytest.raises(ParserDriftError) as caught:
        ENTRY_POINTS[entry](b'{"' + MARK.encode() + b'":')
    _assert_no_chain(caught.value)


@pytest.mark.parametrize("error", [RecursionError(MARK), TypeError(MARK)], ids=["recursion", "type"])
def test_other_json_decoder_errors_keep_no_context(error, monkeypatch) -> None:
    monkeypatch.setattr(wire_v1.json, "loads", _raising(error))
    with pytest.raises(SignedV1WireError) as caught:
        parse_signed_envelope_v1(make_envelope(), **LIMITS)
    assert caught.value.code is WireErrorCode.MALFORMED_JSON
    _assert_no_chain(caught.value)


def test_parts_extraction_internal_fault_keeps_no_context(monkeypatch) -> None:
    monkeypatch.setattr(verifier_v1, "extract_signed_parts_v1", _raising(RuntimeError(MARK)))
    with pytest.raises(VerifierInternalError) as caught:
        _verify_vector(make_envelope())
    _assert_no_chain(caught.value)


def test_evidence_fault_keeps_no_context() -> None:
    raw = make_envelope()
    with pytest.raises(verifier_v1.EvidenceIntegrityError) as caught:
        verify(raw + b" ", binding_for(raw), key_for())
    _assert_no_chain(caught.value)


def test_nested_receipts_hide_signature_and_keep_typed_ids() -> None:
    receipt = _verify_vector(make_envelope())
    text = repr(_Holder([receipt]))
    assert VECTOR_SIGNATURE not in text and "signature_raw" not in text
    assert "payload_jcs_raw" not in text and VECTOR_PAYLOAD["result_id"] in text
