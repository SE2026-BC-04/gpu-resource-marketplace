"""R-A2 gates 2 and 4 / R-B pure report: verdicts, fail-closed UNKNOWN and deterministic bytes (T3-T5 logic only)."""

import hashlib
import json
from pathlib import Path

import pytest
import rfc8785

from gpu_marketplace.chain_index.finality_source import (
    FinalityObservation,
    FinalitySource,
)
from gpu_marketplace.chain_index.recovery_report import (
    BlockRef,
    ChainReading,
    EscrowValue,
    build_recovery_report,
    decode_get_escrow,
)
from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    load_and_validate_manifest_json,
)

ANVIL = json.loads(
    (Path(__file__).parent / "fixtures/a02a/manifest_synthetic_anvil_verification.json").read_text(encoding="utf-8")
)
VALIDATION = load_and_validate_manifest_json(json.dumps(ANVIL), purpose=ManifestPurpose.ANVIL_VERIFICATION)
PIN = hashlib.sha256(rfc8785.dumps(_thaw(VALIDATION.manifest))).hexdigest()
PAYER, PAYEE = b"\x11" * 20, b"\x22" * 20
FIRST, SECOND = b"\x01" * 32, b"\x02" * 32
HASHES = {number: bytes([number]) * 32 for number in (5, 6, 7)}
PAID = EscrowValue(3, PAYER, PAYEE, 10**30, 1_900_000_000)
BOUND = EscrowValue(2, PAYER, PAYEE, 10**30, 1_900_000_000)
AT = BlockRef(7, HASHES[7])


def _final(number=7, block_hash=None):
    if number is None:
        return FinalityObservation(FinalitySource.SIMULATED_CHECKPOINT, reason="CHECKPOINT_NOT_CONFIGURED")
    return FinalityObservation(FinalitySource.SIMULATED_CHECKPOINT, number, block_hash or HASHES[number])


def _report(**changes):
    arguments = {
        "manifest_sha256": PIN,
        "quarantine_reason": "FINALIZED_REORG",
        "generation": 1,
        "verified_block": AT,
        "finality": _final(),
        "stored_blocks": [BlockRef(number, value) for number, value in HASHES.items()],
        "canonical_hashes": dict(HASHES),
        "stored_escrows": {FIRST: PAID, SECOND: BOUND},
        "chain_readings": {FIRST: ChainReading(AT.block_hash, BOUND), SECOND: ChainReading(AT.block_hash, BOUND)},
    } | changes
    return build_recovery_report(VALIDATION, **arguments)


def _document(**changes):
    return json.loads(_report(**changes).canonical_bytes)


def test_paid_projection_against_a_bound_chain_is_one_mismatch():
    document = _document()
    assert document["summary"] == {"MATCH": 1, "MISMATCH": 1, "UNKNOWN": 0}
    first, second = document["escrows"]
    assert (first["verdict"], first["differs"]) == ("MISMATCH", ["state"])
    assert (first["database"]["state"], first["chain"]["state"]) == ("PAID", "BOUND")
    assert second["verdict"] == "MATCH"
    assert document["canonicalProof"]["status"] == "CANONICAL"
    assert document["inventoryScope"] == "CALLER_SUPPLIED_ESCROWS"
    assert document["stream"]["contract"] == ANVIL["contracts"]["JobEscrow"]["address"].lower()


@pytest.mark.parametrize(
    "changes",
    [
        {"finality": _final(None)},
        {"finality": _final(6)},
        {"finality": _final(7, b"\x08" * 32)},
        {"verified_block": BlockRef(7, b"\x09" * 32)},
        {"canonical_hashes": {5: HASHES[5], 6: HASHES[6]}},
        {"chain_readings": {}},
        {"chain_readings": {key: ChainReading(AT.block_hash, None) for key in (FIRST, SECOND)}},
        {"chain_readings": {key: ChainReading(HASHES[6], BOUND) for key in (FIRST, SECOND)}},
    ],
)
def test_anything_unproven_is_unknown_and_shows_no_chain_value(changes):
    document = _document(**changes)
    assert document["summary"] == {"MATCH": 0, "MISMATCH": 0, "UNKNOWN": 2}
    assert [row["chain"] for row in document["escrows"]] == [None, None]


@pytest.mark.parametrize(
    ("canonical", "status", "first"),
    [
        (HASHES, "CANONICAL", None),
        (HASHES | {6: b"\xaa" * 32}, "DIVERGED", 6),
        (HASHES | {6: b"\xaa" * 32, 7: b"\xbb" * 32}, "DIVERGED", 6),
        (HASHES | {5: None, 6: b"\xaa" * 32}, "UNKNOWN", None),
        ({}, "UNKNOWN", None),
    ],
)
def test_first_divergent_block_is_named_only_when_everything_below_is_proven(canonical, status, first):
    proof = _document(canonical_hashes=canonical, finality=_final(7, canonical.get(7)))["canonicalProof"]
    assert (proof["status"], proof["firstDivergentBlock"]) == (status, first)


def test_no_stored_block_is_unknown_not_canonical():
    assert _document(stored_blocks=[])["canonicalProof"]["status"] == "UNKNOWN"


def test_same_inputs_in_any_order_give_the_same_bytes():
    first = _report()
    second = _report(
        stored_blocks=[BlockRef(number, HASHES[number]) for number in (7, 5, 6)],
        canonical_hashes={number: HASHES[number] for number in (6, 7, 5)},
        stored_escrows={SECOND: BOUND, FIRST: PAID},
    )
    assert first == second
    assert first.sha256 == hashlib.sha256(first.canonical_bytes).hexdigest()


def test_large_amounts_stay_exact_strings():
    assert _document()["escrows"][0]["database"]["amount"] == str(10**30)


def test_unproven_manifest_gives_no_report():
    assert _report(manifest_sha256="0" * 64) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"quarantine_reason": ""},
        {"quarantine_reason": None},
        {"generation": -1},
        {"stored_blocks": [BlockRef(5, HASHES[5]), BlockRef(5, HASHES[6])]},
        {"stored_escrows": {b"\x01": PAID}, "chain_readings": {}},
        {"stored_escrows": {FIRST: PAID}},
    ],
)
def test_malformed_input_is_refused(changes):
    with pytest.raises(ValueError):
        _report(**changes)


def _abi(state=2, version=1):
    """The seven static words of the ``Escrow`` tuple."""
    values = (state, int.from_bytes(PAYER), int.from_bytes(PAYEE), 10**30, 1_900_000_000)
    return b"".join(value.to_bytes(32) for value in values) + b"\x33" * 32 + version.to_bytes(32)


def test_get_escrow_return_data_decodes_and_refuses_other_shapes():
    assert decode_get_escrow(_abi()) == BOUND
    good = _abi()
    dirty_address = good[:32] + b"\x01" + good[33:]
    wide_version = good[:192] + b"\x01" + good[193:]
    for data in (None, b"", good[:-1], good + b"\x00" * 32, _abi(state=5), dirty_address, wide_version):
        assert decode_get_escrow(data) is None


def test_a_stored_block_above_the_finalized_height_is_not_canonical():
    document = _document(finality=_final(6), verified_block=BlockRef(6, HASHES[6]))
    assert document["verifiedBlockAccepted"] is True
    assert document["canonicalProof"]["status"] == "UNKNOWN"
