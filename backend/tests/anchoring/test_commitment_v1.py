"""Result commitment V1 against the C-ABI vectors (SIGNING.md section 3, vectors/anchor.json).

The vector file is read in place, never copied. Test data only.
"""

import ast
import dataclasses
import json
import logging
from pathlib import Path

import pytest

from gpu_marketplace.anchoring import commitment_v1 as module
from gpu_marketplace.anchoring.commitment_v1 import (
    COMMITMENT_DOMAIN_V1,
    AnchorContextV1,
    CommitmentInputError,
    commitment_from_evidence_v1,
    evidence_digest_v1,
    result_commitment_v1,
)
from gpu_marketplace.result_verification.wire_v1 import extract_signed_parts_v1

REPOSITORY = Path(__file__).resolve().parents[3]
VECTORS = REPOSITORY / "docs/architecture/phases/phase3-mvp/c-abi/vectors/anchor.json"
CASES = {case["id"]: case for case in json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]}

# A-011 overrides evidenceDigest, so only the second step reproduces it.
REPRODUCED = ("A-001", "A-002", "A-003", "A-005", "A-006", "A-007", "A-008", "A-009", "A-019", "A-020")
CONSTRUCTION_MISTAKES = tuple(f"A-{number:03d}" for number in range(12, 19))


def _bytes(text: str) -> bytes:
    return bytes.fromhex(text.removeprefix("0x"))


def _context(case: dict) -> AnchorContextV1:
    context = case["context"]
    return AnchorContextV1(
        chain_id=context["chainId"],
        anchor_contract=_bytes(context["anchorContract"]),
        deployment_id=_bytes(context["deploymentId"]),
        anchor_id=_bytes(context["anchorId"]),
        salt=_bytes(context["salt"]),
        scheme_version=context["schemeVersion"],
    )


def _parts(case: dict) -> tuple[bytes, bytes]:
    return case["payloadJcs"].encode("utf-8"), _bytes(case["signature64"])


VALID = CASES["A-001"]
PAYLOAD, SIGNATURE = _parts(VALID)


def test_every_vector_case_is_covered() -> None:
    covered = {*REPRODUCED, *CONSTRUCTION_MISTAKES, "A-004", "A-010", "A-011"}
    assert covered == set(CASES)


@pytest.mark.parametrize("case_id", REPRODUCED)
def test_vector_is_reproduced_byte_for_byte(case_id: str) -> None:
    case = CASES[case_id]
    payload, signature = _parts(case)
    assert module.SIGNED_RESULT_V1_PREFIX + payload == _bytes(case["mHex"])
    assert evidence_digest_v1(payload, signature) == _bytes(case["evidenceDigest"])
    assert COMMITMENT_DOMAIN_V1 == _bytes(case["commitmentDomain"])
    assert result_commitment_v1(payload, signature, _context(case)) == _bytes(case["commitment"])
    assert (case["commitment"] != VALID["commitment"]) is case["differsFromValid"]


@pytest.mark.parametrize("case_id", ("A-019", "A-020"))
def test_stored_envelope_gives_the_vector_commitment(case_id: str) -> None:
    case = CASES[case_id]
    payload, signature = extract_signed_parts_v1(case["envelope"].encode(), max_bytes=16384, max_depth=4)
    assert result_commitment_v1(payload, signature, _context(case)) == _bytes(case["commitment"])


def test_altered_evidence_digest_is_reproduced_by_the_second_step() -> None:
    case = CASES["A-011"]
    altered = _bytes(case["evidenceDigest"])
    assert commitment_from_evidence_v1(altered, _context(case)) == _bytes(case["commitment"])
    assert result_commitment_v1(PAYLOAD, SIGNATURE, _context(case)) != _bytes(case["commitment"])


def test_another_scheme_version_is_refused() -> None:
    with pytest.raises(CommitmentInputError):
        _context(CASES["A-004"])


def test_another_domain_string_is_not_what_v1_produces() -> None:
    case = CASES["A-010"]
    commitment = result_commitment_v1(PAYLOAD, SIGNATURE, _context(VALID))
    assert COMMITMENT_DOMAIN_V1 != _bytes(case["commitmentDomain"])
    assert commitment != _bytes(case["commitment"])


@pytest.mark.parametrize("case_id", CONSTRUCTION_MISTAKES)
def test_construction_mistake_is_not_what_v1_produces(case_id: str) -> None:
    case = CASES[case_id]
    payload, signature = _parts(case)
    commitment = result_commitment_v1(payload, signature, _context(case))
    assert commitment == _bytes(VALID["commitment"])
    assert commitment != _bytes(case["commitment"])


@pytest.mark.parametrize(
    "change",
    [
        {"chain_id": 1},
        {"anchor_contract": b"\x99" * 20},
        {"deployment_id": b"\x99" * 32},
        {"anchor_id": b"\x99" * 32},
        {"salt": b"\x99" * 32},
    ],
)
def test_changing_one_context_field_changes_the_commitment(change: dict) -> None:
    changed = dataclasses.replace(_context(VALID), **change)
    assert result_commitment_v1(PAYLOAD, SIGNATURE, changed) != _bytes(VALID["commitment"])


def test_commitment_is_bytes32() -> None:
    for value in (
        evidence_digest_v1(PAYLOAD, SIGNATURE),
        result_commitment_v1(PAYLOAD, SIGNATURE, _context(VALID)),
    ):
        assert type(value) is bytes and len(value) == 32


def test_largest_chain_id_is_accepted() -> None:
    context = dataclasses.replace(_context(VALID), chain_id=2**256 - 1)
    assert len(result_commitment_v1(PAYLOAD, SIGNATURE, context)) == 32


@pytest.mark.parametrize(
    "change",
    [
        {"chain_id": 0},
        {"chain_id": -1},
        {"chain_id": 2**256},
        {"chain_id": True},
        {"chain_id": "1"},
        {"chain_id": 1.0},
        {"anchor_contract": b"\x44" * 19},
        {"anchor_contract": b"\x44" * 32},
        {"anchor_contract": "0x" + "44" * 20},
        {"deployment_id": b"\xdd" * 31},
        {"deployment_id": bytearray(b"\xdd" * 32)},
        {"anchor_id": b"\xa1" * 33},
        {"anchor_id": bytes(32)},
        {"salt": b"\x5a" * 31},
        {"salt": b"\x5a" * 33},
        {"salt": bytes(32)},
        {"salt": "0x" + "5a" * 32},
        {"salt": bytearray(b"\x5a" * 32)},
        {"salt": None},
        {"scheme_version": 0},
        {"scheme_version": 2},
        {"scheme_version": True},
        {"scheme_version": "1"},
    ],
)
def test_wrong_context_value_is_refused(change: dict) -> None:
    with pytest.raises(CommitmentInputError):
        dataclasses.replace(_context(VALID), **change)


@pytest.mark.parametrize(
    "signature",
    [b"", SIGNATURE[:63], SIGNATURE + b"\x00", bytearray(SIGNATURE), SIGNATURE.hex(), None],
)
def test_wrong_signature_is_refused(signature: object) -> None:
    with pytest.raises(CommitmentInputError):
        evidence_digest_v1(PAYLOAD, signature)


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"[]",
        b'"text"',
        b"{",
        b'{"a":NaN}',
        b'{"a":1,"a":1}',
        b'{"b":1,"a":1}',
        b'{"a": 1}',
        b'{"a":1}\n',
        b'\xef\xbb\xbf{"a":1}',
        b'{"a":"\xff"}',
        b'{"a":"\\ud800"}',
        b'{"a":9007199254740993}',
        b'{"a":' * 100_000,
        module.SIGNED_RESULT_V1_PREFIX + PAYLOAD,
        json.dumps(VALID["payload"]).encode(),
        bytearray(PAYLOAD),
        PAYLOAD.decode(),
        None,
    ],
    ids=[
        "empty", "array", "string", "truncated", "nan", "duplicate-key", "key-order", "space",
        "trailing-newline", "bom", "bad-utf8", "lone-surrogate", "unsafe-integer", "deep-nesting",
        "with-prefix", "not-jcs", "bytearray", "str", "none",
    ],
)
def test_payload_that_is_not_canonical_jcs_bytes_is_refused(payload: object) -> None:
    with pytest.raises(CommitmentInputError):
        evidence_digest_v1(payload, SIGNATURE)


@pytest.mark.parametrize("digest", [b"", bytes(31), bytes(33), bytearray(32), "00" * 32, None])
def test_wrong_evidence_digest_is_refused(digest: object) -> None:
    with pytest.raises(CommitmentInputError):
        commitment_from_evidence_v1(digest, _context(VALID))


@pytest.mark.parametrize("context", [None, {}, VALID["context"]])
def test_wrong_context_type_is_refused(context: object) -> None:
    with pytest.raises(CommitmentInputError):
        result_commitment_v1(PAYLOAD, SIGNATURE, context)


def test_salt_is_not_exposed_by_repr_str_log_or_errors(caplog: pytest.LogCaptureFixture) -> None:
    salt = b"S3CRET-marker-".ljust(32, b"!")
    context = dataclasses.replace(_context(VALID), salt=salt)
    with caplog.at_level(logging.DEBUG):
        result_commitment_v1(PAYLOAD, SIGNATURE, context)
        logging.getLogger(__name__).warning("context %s %r", context, context)
    errors = []
    for change in ({"salt": salt + b"x"}, {"chain_id": 0}):
        with pytest.raises(CommitmentInputError) as raised:
            dataclasses.replace(context, **change)
        errors.append(f"{raised.value!r} {raised.value}")
    assert "salt" not in repr(context)
    for text in (repr(context), str(context), f"{context}", caplog.text, *errors):
        assert "S3CRET" not in text
        assert salt.hex() not in text


def test_payload_is_not_echoed_by_errors() -> None:
    with pytest.raises(CommitmentInputError) as raised:
        evidence_digest_v1(b'{"private-marker": 1}', SIGNATURE)
    assert "private-marker" not in f"{raised.value!r} {raised.value}"
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


def test_context_is_immutable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        _context(VALID).salt = b"\x01" * 32


def test_module_has_no_io_time_randomness_or_storage_imports() -> None:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {
        "__future__",
        "dataclasses",
        "hashlib",
        "json",
        "rfc8785",
        "Crypto.Hash",
        "gpu_marketplace.result_verification.verifier_v1",
    }
