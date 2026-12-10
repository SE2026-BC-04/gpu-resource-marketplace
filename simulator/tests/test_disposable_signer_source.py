"""Strict parser tests for disposable PERF-736 signer sources.

All private seeds and identities in this module are synthetic test fixtures.
"""
from __future__ import annotations

import base64
import hashlib
import json
import traceback
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from gpu_marketplace_simulator.active_signer import sign_active_signer_proof
from gpu_marketplace_simulator.committed_signer import CommittedKeyBundleProvider
from gpu_marketplace_simulator import disposable_signer_source as source
from gpu_marketplace_simulator.signer_proof import signer_proof_message


MAX_BYTES = 128 * 1024
MAX_RECORDS = 147
NONCE = bytes(range(32))
CANARY = "SYNTHETIC-PERF736-PRIVATE-SEED-CANARY-DO-NOT-LEAK"
VECTOR = json.loads(
    (Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "g1_signer_proof_v1.json")
    .read_text(encoding="utf-8")
)


def _fixture_id(kind: str, ordinal: int) -> UUID:
    """Match the accepted PERF-736-V1 fixture-plan.mjs ID derivation."""
    source_text = f"20261017|{kind}|{ordinal}"
    words = []
    for salt in range(4):
        value = (0x811C9DC5 ^ salt) & 0xFFFFFFFF
        for character in source_text:
            value ^= ord(character)
            value = (value * 0x01000193) & 0xFFFFFFFF
        words.append(f"{value:08x}")
    raw = "".join(words)
    return UUID(f"{raw[:8]}-{raw[8:12]}-4{raw[13:16]}-a{raw[17:20]}-{raw[20:32]}")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _public(seed: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def _record(
    worker_id: UUID = UUID("3ec82700-f07f-4997-a541-fb820bce7da1"),
    key_id: UUID = UUID("3ec82700-f07f-4997-a541-fb820bce7da2"),
    seed: bytes = bytes(range(32)),
    *,
    public: bytes | None = None,
    outcome: object = "REGISTERED",
) -> dict[str, object]:
    return {
        "worker_id": str(worker_id),
        "key_id": str(key_id),
        "public_key_raw": _b64(_public(seed) if public is None else public),
        "private_key_seed": _b64(seed),
        "registration_outcome": outcome,
    }


def _envelope(records: list[dict[str, object]]) -> bytes:
    return json.dumps(
        {"schema_version": 1, "bundles": records},
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")


def _parse(raw: bytes, records: list[dict[str, object]] | None = None):
    expected = records if records is not None else []
    worker_ids = tuple(UUID(record["worker_id"]) for record in expected)
    return source.parse_disposable_signer_source(raw, expected_worker_ids=worker_ids)


def test_valid_single_record_returns_immutable_existing_bundle() -> None:
    record = _record()
    parsed = _parse(_envelope([record]), [record])

    assert type(parsed) is tuple
    assert len(parsed) == 1
    assert parsed[0].worker_id == UUID(record["worker_id"])
    assert parsed[0].key_id == UUID(record["key_id"])
    assert parsed[0].public_key_raw == _public(bytes(range(32)))
    assert parsed[0].private_key_raw == bytes(range(32))
    assert "private_key_raw" not in repr(parsed[0])


def test_two_workers_are_signable_and_lookup_is_order_independent() -> None:
    records = [
        _record(),
        _record(
            _fixture_id("worker", 1),
            _fixture_id("signer-key", 1),
            bytes(reversed(range(32))),
        ),
    ]
    parsed_forward = _parse(_envelope(records), records)
    parsed_reverse = _parse(_envelope(list(reversed(records))), records)
    providers = [
        CommittedKeyBundleProvider(parsed, admit_public_key=lambda _key: None, max_records=2)
        for parsed in (parsed_forward, parsed_reverse)
    ]

    for record in records:
        worker_id = UUID(record["worker_id"])
        expected_key_id = UUID(record["key_id"])
        seed = base64.urlsafe_b64decode(record["private_key_seed"] + "=")
        proofs = [
            sign_active_signer_proof(provider, worker_id=worker_id, nonce_raw=NONCE)
            for provider in providers
        ]
        assert all(proof.worker_id == worker_id for proof in proofs)
        assert all(proof.key_id == expected_key_id for proof in proofs)
        assert proofs[0].signature_raw == proofs[1].signature_raw
        Ed25519PublicKey.from_public_bytes(_public(seed)).verify(
            proofs[0].signature_raw,
            signer_proof_message(str(worker_id), str(expected_key_id), NONCE),
        )


def test_serialized_perf736_source_parses_and_signs_exact_147_workers() -> None:
    records: list[dict[str, object]] = []
    expected: dict[UUID, tuple[UUID, bytes, bytes]] = {}
    for ordinal in range(MAX_RECORDS):
        worker_id = _fixture_id("worker", ordinal)
        key_id = _fixture_id("signer-key", ordinal)
        seed = hashlib.sha256(
            b"PERF-736-V1 synthetic signer seed only\x00"
            + ordinal.to_bytes(4, "big")
        ).digest()
        records.append(_record(worker_id, key_id, seed))
        expected[worker_id] = (key_id, seed, _public(seed))

    raw = _envelope(records)
    assert len(raw) < MAX_BYTES
    parsed = source.parse_disposable_signer_source(
        raw, expected_worker_ids=tuple(expected)
    )
    assert len(parsed) == MAX_RECORDS
    provider = CommittedKeyBundleProvider(
        parsed, admit_public_key=lambda _key: None, max_records=MAX_RECORDS
    )
    for worker_id, (key_id, seed, public_key) in expected.items():
        proof = sign_active_signer_proof(
            provider, worker_id=worker_id, nonce_raw=NONCE
        )
        assert (proof.worker_id, proof.key_id) == (worker_id, key_id)
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            proof.signature_raw,
            signer_proof_message(str(worker_id), str(key_id), NONCE),
        )
        assert public_key == _public(seed)


def test_registration_outcome_accepts_only_existing_committed_values() -> None:
    for outcome in ("REGISTERED", "ALREADY_REGISTERED"):
        record = _record(outcome=outcome)
        assert len(_parse(_envelope([record]), [record])) == 1


@pytest.mark.parametrize("version", [True, 1.0, "1", 2, None])
def test_schema_version_must_be_exact_integer_one(version: object) -> None:
    record = _record()
    payload = {"schema_version": version, "bundles": [record]}
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            json.dumps(payload).encode(), expected_worker_ids=(UUID(record["worker_id"]),)
        )


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": 1},
        {"schema_version": 1, "bundles": [], "extra": True},
        {"schema_version": 1, "bundles": {}},
        {"schema_version": 1, "bundles": None},
    ],
)
def test_envelope_requires_exact_top_level_schema(payload: dict[str, object]) -> None:
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            json.dumps(payload).encode(), expected_worker_ids=(_fixture_id("worker", 0),)
        )


@pytest.mark.parametrize("mutation", ["missing", "extra", "worker_type", "key_type", "public_type", "seed_type", "outcome_type"])
def test_record_requires_exact_fields_and_json_types(mutation: str) -> None:
    record = _record()
    if mutation == "missing":
        del record["key_id"]
    elif mutation == "extra":
        record["unexpected"] = "field"
    elif mutation == "worker_type":
        record["worker_id"] = 7
    elif mutation == "key_type":
        record["key_id"] = True
    elif mutation == "public_type":
        record["public_key_raw"] = 1
    elif mutation == "seed_type":
        record["private_key_seed"] = False
    else:
        record["registration_outcome"] = 1
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            _envelope([record]),
            expected_worker_ids=(_fixture_id("worker", 0),),
        )


@pytest.mark.parametrize("outcome", ["PENDING", "FAILED", "registered", "", 1, None])
def test_uncommitted_or_invalid_registration_outcome_is_rejected(outcome: object) -> None:
    record = _record(outcome=outcome)
    with pytest.raises(source.DisposableSignerSourceError):
        _parse(_envelope([record]), [record])


@pytest.mark.parametrize(
    "worker_text",
    ["not-a-uuid", "11111111-1111-1111-8111-111111111111", ""],
)
def test_worker_identity_must_be_valid_uuidv4(worker_text: str) -> None:
    record = _record()
    record["worker_id"] = worker_text
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            _envelope([record]), expected_worker_ids=(_fixture_id("worker", 0),)
        )


def test_key_identity_must_be_valid_uuidv4() -> None:
    record = _record()
    record["key_id"] = "11111111-1111-1111-8111-111111111111"
    with pytest.raises(source.DisposableSignerSourceError):
        _parse(_envelope([record]), [record])


def test_duplicate_worker_and_conflicting_key_id_or_public_key_are_rejected() -> None:
    first = _record()
    second_worker = _fixture_id("worker", 1)
    duplicate_worker = [first, dict(first)]
    duplicate_key_id = [
        first,
        _record(second_worker, UUID(first["key_id"]), bytes(reversed(range(32)))),
    ]
    duplicate_public_key = [
        first,
        _record(second_worker, _fixture_id("signer-key", 1), bytes(range(32))),
    ]
    for records, expected in (
        (duplicate_worker, (UUID(first["worker_id"]), second_worker)),
        (duplicate_key_id, (UUID(first["worker_id"]), second_worker)),
        (duplicate_public_key, (UUID(first["worker_id"]), second_worker)),
    ):
        with pytest.raises(source.DisposableSignerSourceError):
            source.parse_disposable_signer_source(
                _envelope(records), expected_worker_ids=expected
            )


def test_expected_worker_set_must_match_exactly_and_have_no_duplicates() -> None:
    record = _record()
    known = UUID(record["worker_id"])
    other = _fixture_id("worker", 1)
    for expected in ((known, other), (other,), (known, known), (), ("not-a-uuid",)):
        with pytest.raises(source.DisposableSignerSourceError):
            source.parse_disposable_signer_source(
                _envelope([record]), expected_worker_ids=expected
            )


@pytest.mark.parametrize(
    "field,value",
    [
        ("public_key_raw", _b64(b"short")),
        ("private_key_seed", _b64(b"short")),
        ("public_key_raw", "!" * 43),
        ("private_key_seed", "=" * 43),
        ("public_key_raw", _b64(bytes(32))[:-1] + "B"),
    ],
)
def test_malformed_or_noncanonical_key_encoding_is_rejected(field: str, value: str) -> None:
    record = _record()
    record[field] = value
    with pytest.raises(source.DisposableSignerSourceError):
        _parse(_envelope([record]), [record])


def test_wrong_public_private_key_pair_is_rejected() -> None:
    record = _record(public=_public(bytes(reversed(range(32)))))
    with pytest.raises(source.DisposableSignerSourceError):
        _parse(_envelope([record]), [record])


@pytest.mark.parametrize(
    "raw",
    [
        b"\xff\xfe",
        b"{not-json",
        b'{"schema_version":1,"schema_version":1,"bundles":[]}',
        b'{"schema_version":1,"bundles":[{"worker_id":"a","worker_id":"b"}]}',
        b'{"schema_version":1,"bundles":[],"x":NaN}',
    ],
)
def test_invalid_encoding_json_constants_and_duplicate_keys_fail_closed(raw: bytes) -> None:
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            raw, expected_worker_ids=(_fixture_id("worker", 0),)
        )


def test_empty_and_148_record_sources_are_rejected() -> None:
    records = [
        _record(_fixture_id("worker", i), _fixture_id("signer-key", i), bytes([i % 256]) * 32)
        for i in range(MAX_RECORDS + 1)
    ]
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(_envelope([]), expected_worker_ids=())
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            _envelope(records),
            expected_worker_ids=tuple(UUID(r["worker_id"]) for r in records[:MAX_RECORDS]),
        )


def test_exact_128kib_json_payload_is_accepted() -> None:
    record = _record()
    raw = _envelope([record])
    padded = raw + b" " * (MAX_BYTES - len(raw))
    assert len(padded) == MAX_BYTES
    assert len(_parse(padded, [record])) == 1


def test_oversized_payload_is_rejected_before_json_decoding(monkeypatch) -> None:
    def must_not_decode(*_args, **_kwargs):
        pytest.fail("JSON decoder called before the byte limit check")

    monkeypatch.setattr(source.json, "loads", must_not_decode)
    with pytest.raises(source.DisposableSignerSourceError):
        source.parse_disposable_signer_source(
            b" " * (MAX_BYTES + 1), expected_worker_ids=(_fixture_id("worker", 0),)
        )


def test_file_loader_reads_bounded_payload_and_redacts_io_failure(tmp_path: Path) -> None:
    record = _record()
    path = tmp_path / "synthetic-source.json"
    path.write_bytes(_envelope([record]))
    assert len(source.load_disposable_signer_source(path, expected_worker_ids=(UUID(record["worker_id"]),))) == 1

    too_large = tmp_path / "oversized-source.json"
    too_large.write_bytes(b" " * (MAX_BYTES + 1))
    with pytest.raises(source.DisposableSignerSourceError):
        source.load_disposable_signer_source(too_large, expected_worker_ids=(UUID(record["worker_id"]),))
    with pytest.raises(source.DisposableSignerSourceError):
        source.load_disposable_signer_source(tmp_path / CANARY, expected_worker_ids=(UUID(record["worker_id"]),))


def test_errors_are_fixed_and_never_expose_secret_material(caplog) -> None:
    record = _record()
    record["private_key_seed"] = CANARY
    raw = _envelope([record])
    with pytest.raises(source.DisposableSignerSourceError) as caught:
        source.parse_disposable_signer_source(
            raw, expected_worker_ids=(UUID(record["worker_id"]),)
        )

    rendered = "".join(traceback.format_exception(caught.value)) + repr(caught.value)
    assert CANARY not in rendered
    assert CANARY.encode().hex() not in rendered
    assert raw.decode() not in rendered
    assert caplog.records == []


def test_b9_single_key_vector_remains_compatible_with_default_provider() -> None:
    worker_id = UUID(VECTOR["worker_id"])
    key_id = UUID(VECTOR["key_id"])
    seed = bytes(range(32))
    assert _public(seed).hex() == VECTOR["public_key_raw_hex"]
    record = _record(worker_id, key_id, seed)
    parsed = source.parse_disposable_signer_source(
        _envelope([record]), expected_worker_ids=(worker_id,)
    )
    provider = CommittedKeyBundleProvider(
        parsed, admit_public_key=lambda _key: None
    )
    nonce = bytes.fromhex(VECTOR["nonce_raw_hex"])
    proof = sign_active_signer_proof(provider, worker_id=worker_id, nonce_raw=nonce)
    assert proof.signature_raw.hex() == VECTOR["signature_hex"]


def test_parser_does_not_change_committed_provider_single_record_default() -> None:
    record = _record()
    parsed = _parse(_envelope([record]), [record])
    provider = CommittedKeyBundleProvider(parsed, admit_public_key=lambda _key: None)
    proof = sign_active_signer_proof(
        provider, worker_id=UUID(record["worker_id"]), nonce_raw=NONCE
    )
    Ed25519PublicKey.from_public_bytes(parsed[0].public_key_raw).verify(
        proof.signature_raw,
        signer_proof_message(str(proof.worker_id), str(proof.key_id), NONCE),
    )
