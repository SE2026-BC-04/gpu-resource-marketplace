"""The payer-side ``fund`` calldata and the EIP-712 quote typed data against C-ABI quote vectors Q-001..Q-022.

The vectors are read from the copy that the Foundry tests read (``contracts/test/fixtures/c-abi/quote.json``); the first
test pins it to the canonical copy. Q-001 is the valid quote: its hashes, digest and signature are the golden values for
this module, and the altered-field cases Q-002..Q-009 and Q-012/Q-013 must change the digest exactly as the vector says.
The signature-shape cases Q-015..Q-022 are refused by the builder before any chain sees them.

No key is used here except the PUBLIC well-known test signature that the vector file carries. Nothing is signed.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from gpu_marketplace.chain_relay.fund import (
    Quote,
    fund_calldata,
    quote_digest,
    quote_domain_separator,
    quote_struct_hash,
    quote_typed_data,
)
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.common.chain_values import MAX_UINT256, ChainValueError, DeploymentKey

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY_COPY = ROOT / "contracts/test/fixtures/c-abi/quote.json"
CANONICAL = ROOT / "docs/architecture/phases/phase3-mvp/c-abi/vectors/quote.json"
SIGNATURES = ROOT / "docs/architecture/phases/phase3-mvp/c-abi/abi/signatures.json"
VECTORS = json.loads(FOUNDRY_COPY.read_text(encoding="utf-8"))
CASES = {case["id"]: case for case in VECTORS["cases"]}
BASE = CASES["Q-001"]


def _unhex(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def _quote(case: dict) -> Quote:
    q = case["quote"]
    return Quote(
        escrow_id=_unhex(q["escrowId"]),
        payer=_unhex(q["payer"]),
        payee=_unhex(q["payee"]),
        amount=int(q["amount"]),
        expires_at=q["expiresAt"],
        provider_ref=_unhex(q["providerRef"]),
        provider_version=q["providerVersion"],
        deployment_id=_unhex(q["deploymentId"]),
    )


def _deployment(case: dict) -> DeploymentKey:
    domain = case["domain"]
    # the deployment id of the key is not part of the domain; any non-zero value does
    return DeploymentKey(domain["chainId"], _unhex(domain["verifyingContract"]), b"\x01" * 32)


QUOTE = _quote(BASE)
DEPLOYMENT = _deployment(BASE)
SIGNATURE = _unhex(BASE["signature"])


def test_the_foundry_copy_holds_the_canonical_vectors() -> None:
    # the two files differ only in line endings
    assert VECTORS == json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert len(CASES) == 22


def test_the_selector_is_the_frozen_abi_selector() -> None:
    signature = "fund((bytes32,address,address,uint256,uint64,bytes32,uint64,bytes32),bytes)"
    selector = transaction_hash(signature.encode())[:4]
    assert selector.hex() == "e89bc995"
    assert fund_calldata(QUOTE, SIGNATURE)[:4] == selector
    frozen = SIGNATURES.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert f'"signature": "{signature}",\n          "selector": "0x{selector.hex()}"' in frozen


def test_q001_hashes_digest_and_typed_data_equal_the_vector() -> None:
    assert quote_domain_separator(DEPLOYMENT) == _unhex(BASE["domainSeparator"])
    assert quote_struct_hash(QUOTE) == _unhex(BASE["structHash"])
    assert quote_digest(DEPLOYMENT, QUOTE) == _unhex(BASE["digest"])
    typed = quote_typed_data(DEPLOYMENT, QUOTE)
    assert typed["primaryType"] == "Quote"
    assert typed["domain"] == BASE["domain"]
    assert typed["message"] == BASE["quote"]
    assert [list(f.values()) for f in typed["types"]["Quote"]] == [
        [f["name"], f["type"]] for f in VECTORS["types"]["Quote"]
    ]
    assert typed["types"] == VECTORS["types"]
    json.dumps(typed)  # the eth_signTypedData_v4 shape is plain JSON


def test_q001_calldata_bytes() -> None:
    expected = (
        bytes.fromhex("e89bc995")
        + _unhex(BASE["quote"]["escrowId"])
        + bytes(12)
        + _unhex(BASE["quote"]["payer"])
        + bytes(12)
        + _unhex(BASE["quote"]["payee"])
        + int(BASE["quote"]["amount"]).to_bytes(32, "big")
        + BASE["quote"]["expiresAt"].to_bytes(32, "big")
        + _unhex(BASE["quote"]["providerRef"])
        + BASE["quote"]["providerVersion"].to_bytes(32, "big")
        + _unhex(BASE["quote"]["deploymentId"])
        + (9 * 32).to_bytes(32, "big")  # offset of the dynamic signature, past the eight quote words
        + (65).to_bytes(32, "big")
        + SIGNATURE
        + bytes(31)  # 65 bytes padded to three words
    )
    data = fund_calldata(QUOTE, SIGNATURE)
    assert data == expected
    assert len(data) == 4 + 8 * 32 + 32 + 32 + 96


@pytest.mark.parametrize("case_id", [f"Q-00{i}" for i in range(2, 10)] + ["Q-012", "Q-013"])
def test_altered_cases_match_their_vector_digest_and_differ_from_q001(case_id: str) -> None:
    case = CASES[case_id]
    digest = quote_digest(_deployment(case), _quote(case))
    assert digest == _unhex(case["digest"])
    assert digest != _unhex(BASE["digest"])


@pytest.mark.parametrize("case_id", ["Q-010", "Q-011"])
def test_domain_name_and_version_cannot_be_changed(case_id: str) -> None:
    # the builder has no parameter for them: the digest of Q-010/Q-011 is never produced, Q-001's is
    case = CASES[case_id]
    typed = quote_typed_data(_deployment(case), _quote(case))
    assert (typed["domain"]["name"], typed["domain"]["version"]) == ("Foxism Job Escrow", "1")
    assert quote_digest(_deployment(case), _quote(case)) == _unhex(BASE["digest"])
    assert quote_digest(_deployment(case), _quote(case)) != _unhex(case["digest"])


@pytest.mark.parametrize("case_id", ["Q-014"])
def test_another_signers_signature_has_a_valid_shape(case_id: str) -> None:
    # who signed is the contract's check (role), not the builder's
    assert fund_calldata(QUOTE, _unhex(CASES[case_id]["signature"]))[4 + 8 * 32 + 64 :][:65] == _unhex(
        CASES[case_id]["signature"]
    )


@pytest.mark.parametrize("case_id", [f"Q-0{i}" for i in range(15, 23)])
def test_bad_signature_shapes_are_refused_before_the_chain(case_id: str) -> None:
    with pytest.raises(ChainValueError):
        fund_calldata(QUOTE, _unhex(CASES[case_id]["signature"]))


def test_digest_equals_the_api_side_quote_digest() -> None:
    from gpu_marketplace.escrow_intents.ports import QuoteTerms  # noqa: F401  (import proves the API consumer exists)
    from gpu_marketplace.escrow_intents.quote_signing import quote_digest as api_digest

    terms = _terms(QUOTE, DEPLOYMENT)
    assert api_digest(terms) == quote_digest(DEPLOYMENT, QUOTE)


def _terms(quote: Quote, deployment: DeploymentKey):
    from uuid import UUID

    from gpu_marketplace.escrow_intents.ports import QuoteTerms

    return QuoteTerms(
        request_sha256=b"\x05" * 32,
        price_per_gpu_second_base_units=1,
        price_version=1,
        listing_version=1,
        deployment=replace(deployment, deployment_id=quote.deployment_id),
        escrow_id=quote.escrow_id,
        payer=quote.payer,
        payee=quote.payee,
        amount=quote.amount,
        expires_at=quote.expires_at,
        provider_ref=quote.provider_ref,
        provider_version=quote.provider_version,
        payer_binding_id=UUID(int=1),
        payer_binding_version=1,
        attachment=None,
    )


# --- strict validation of every Quote field ---------------------------------------------------------------------------

_BAD = {
    "escrow_id": [b"\x11" * 31, b"\x11" * 33, bytes(32), "0x" + "11" * 32, bytearray(b"\x11" * 32), None, 1],
    "payer": [b"\x70" * 19, b"\x70" * 21, bytes(20), "0x" + "70" * 20, None, 1],
    "payee": [b"\x3c" * 19, b"\x3c" * 21, bytes(20), "0x" + "3c" * 20, None, 1],
    "amount": [0, -1, MAX_UINT256 + 1, True, False, 1.0, "1", None, b"\x01"],
    "expires_at": [0, -1, 2**64, True, 1.5, "1893456000", None],
    "provider_ref": [b"\x22" * 31, b"\x22" * 33, bytes(32), "0x" + "22" * 32, None, 1],
    "provider_version": [0, -1, 2**64, True, 1.0, "3", None],
    "deployment_id": [b"\xdd" * 31, b"\xdd" * 33, bytes(32), "0x" + "dd" * 32, None, 1],
}


@pytest.mark.parametrize(
    ("field", "value"),
    [(field, value) for field, values in _BAD.items() for value in values],
    ids=lambda v: repr(v)[:24],
)
def test_every_quote_field_is_strictly_validated(field: str, value: object) -> None:
    with pytest.raises(ChainValueError) as error:
        replace(QUOTE, **{field: value})
    assert str(error.value) == field  # the field name only, never the value


@pytest.mark.parametrize(
    ("field", "value"),
    [("amount", MAX_UINT256), ("amount", 1), ("expires_at", 2**64 - 1), ("provider_version", 2**64 - 1)],
)
def test_the_bounds_are_accepted_and_encoded_in_full(field: str, value: int) -> None:
    quote = replace(QUOTE, **{field: value})
    data = fund_calldata(quote, SIGNATURE)
    assert data[4 : 4 + 256] == fund_calldata(QUOTE, SIGNATURE)[4 : 4 + 256].replace(
        {
            "amount": QUOTE.amount.to_bytes(32, "big"),
            "expires_at": QUOTE.expires_at.to_bytes(32, "big"),
            "provider_version": QUOTE.provider_version.to_bytes(32, "big"),
        }[field],
        value.to_bytes(32, "big"),
    )


@pytest.mark.parametrize("bad", [None, 1, "quote", {"escrow_id": b"x"}, object()])
def test_a_non_quote_is_refused(bad: object) -> None:
    with pytest.raises(ChainValueError):
        fund_calldata(bad, SIGNATURE)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        quote_digest(DEPLOYMENT, bad)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        quote_typed_data(DEPLOYMENT, bad)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        quote_struct_hash(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, 1, (31337, b"\x33" * 20, b"\xdd" * 32), object()])
def test_a_non_deployment_is_refused(bad: object) -> None:
    for call in (quote_digest, quote_typed_data):
        with pytest.raises(ChainValueError):
            call(bad, QUOTE)  # type: ignore[operator]
    with pytest.raises(ChainValueError):
        quote_domain_separator(bad)  # type: ignore[arg-type]


# --- the signature shape ----------------------------------------------------------------------------------------------

_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_R, _S = SIGNATURE[:32], int.from_bytes(SIGNATURE[32:64], "big")


@pytest.mark.parametrize(
    "signature",
    [
        b"",
        SIGNATURE[:64],
        SIGNATURE + b"\x00",
        SIGNATURE[:64] + b"\x00",
        SIGNATURE[:64] + b"\x01",
        SIGNATURE[:64] + b"\x1a",
        SIGNATURE[:64] + b"\x1d",
        bytes(32) + SIGNATURE[32:],  # r = 0
        _R + bytes(32) + b"\x1b",  # s = 0
        _R + (_N // 2 + 1).to_bytes(32, "big") + b"\x1b",  # high s
        _R + _N.to_bytes(32, "big") + b"\x1b",
        SIGNATURE.hex(),
        bytearray(SIGNATURE),
        memoryview(SIGNATURE),
        None,
        65,
    ],
    ids=lambda v: repr(v)[:24],
)
def test_malformed_signatures_are_refused(signature: object) -> None:
    with pytest.raises(ChainValueError) as error:
        fund_calldata(QUOTE, signature)  # type: ignore[arg-type]
    assert str(error.value) == "signature"


@pytest.mark.parametrize("v", [27, 28])
def test_a_canonical_signature_with_either_recovery_byte_is_accepted(v: int) -> None:
    data = fund_calldata(QUOTE, SIGNATURE[:64] + bytes([v]))
    assert data[4 + 8 * 32 + 64 :][:65] == SIGNATURE[:64] + bytes([v])


def test_the_largest_canonical_s_is_accepted() -> None:
    fund_calldata(QUOTE, _R + (_N // 2).to_bytes(32, "big") + b"\x1c")


def test_checksum_addresses_in_the_typed_data_follow_eip55() -> None:
    typed = quote_typed_data(DEPLOYMENT, QUOTE)
    assert typed["message"]["payer"] == "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"
    assert typed["domain"]["verifyingContract"] == "0x3333333333333333333333333333333333333333"
