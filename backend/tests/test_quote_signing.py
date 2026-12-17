"""Exact C-ABI vector and strict typed Quote signer boundary."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from Crypto.Hash import keccak
from coincurve import PublicKey

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import NewIntent, QuoteTerms
from gpu_marketplace.escrow_intents.quote_fingerprint import quote_request_sha256
from gpu_marketplace.escrow_intents.quote_signing import QuoteSigner, quote_digest


VECTOR = Path(__file__).parents[2] / "docs/architecture/phases/phase3-mvp/c-abi/vectors/quote.json"


def _case():
    doc = json.loads(VECTOR.read_text(encoding="utf-8"))
    case = next(item for item in doc["cases"] if item["id"] == "Q-001")
    q, d = case["quote"], case["domain"]
    deployment = DeploymentKey(d["chainId"], bytes.fromhex(d["verifyingContract"][2:]), bytes.fromhex(q["deploymentId"][2:]))
    terms = QuoteTerms(
        request_sha256=b"\x11" * 32,
        price_per_gpu_second_base_units=1,
        price_version=1,
        listing_version=1,
        deployment=deployment,
        escrow_id=bytes.fromhex(q["escrowId"][2:]),
        payer=bytes.fromhex(q["payer"][2:]),
        payee=bytes.fromhex(q["payee"][2:]),
        amount=int(q["amount"]),
        expires_at=q["expiresAt"],
        provider_ref=bytes.fromhex(q["providerRef"][2:]),
        provider_version=q["providerVersion"],
        payer_binding_id=UUID("11111111-1111-4111-8111-111111111111"),
        payer_binding_version=1,
        attachment=None,
    )
    key = bytes.fromhex(doc["meta"]["testKeys"]["quoteSigner"]["privateKey"][2:])
    return case, terms, key


def test_exact_cabi_digest_and_signature():
    case, terms, key = _case()
    assert quote_digest(terms).hex() == case["digest"][2:]
    signer = QuoteSigner(private_key=key, deployment=terms.deployment)
    signature = signer.sign(terms)
    assert signature.hex() == case["signature"][2:]
    assert signature[64] in (27, 28)
    assert 0 < int.from_bytes(signature[32:64], "big") <= (
        0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141 // 2
    )
    public_key = PublicKey.from_signature_and_message(
        signature[:64] + bytes((signature[64] - 27,)), quote_digest(terms), hasher=None
    )
    address = keccak.new(digest_bits=256, data=public_key.format(compressed=False)[1:]).digest()[-20:]
    assert address.hex() == case["recoveredAddress"][2:].lower()
    assert "ac0974" not in repr(signer)


def test_refuses_wrong_deployment_or_untyped_digest():
    _, terms, key = _case()
    signer = QuoteSigner(private_key=key, deployment=terms.deployment)
    with pytest.raises(ValueError, match="deployment"):
        signer.sign(replace(terms, deployment=replace(terms.deployment, chain_id=1)))
    with pytest.raises(ValueError):
        signer.sign(b"\x00" * 32)


@pytest.mark.parametrize("field,value", [
    ("escrow_id", b"\x02" * 32),
    ("payer", b"\x02" * 20),
    ("payee", b"\x03" * 20),
    ("amount", 2),
    ("expires_at", 1_893_456_001),
    ("provider_ref", b"\x03" * 32),
    ("provider_version", 4),
])
def test_each_mutated_quote_field_changes_digest(field, value):
    _, terms, _ = _case()
    assert quote_digest(replace(terms, **{field: value})) != quote_digest(terms)


@pytest.mark.parametrize("field,value", [
    ("chain_id", 999_999_998),
    ("contract", b"\x34" * 20),
    ("deployment_id", b"\xee" * 32),
])
def test_each_deployment_component_changes_digest_and_signer_rejects(field, value):
    _, terms, key = _case()
    changed = replace(terms, deployment=replace(terms.deployment, **{field: value}))
    assert quote_digest(changed) != quote_digest(terms)
    with pytest.raises(ValueError, match="deployment"):
        QuoteSigner(private_key=key, deployment=terms.deployment).sign(changed)


def test_off_chain_fingerprint_is_distinct_from_eip712_digest():
    _, terms, _ = _case()
    request = NewIntent(
        client_id=UUID("22222222-2222-4222-8222-222222222222"),
        request_key="quote-request-1",
        listing_id=UUID("33333333-3333-4333-8333-333333333333"),
        requested_gpu_count=1,
        duration_seconds=60,
        attachment_object_id=None,
    )
    intent_id = UUID("44444444-4444-4444-8444-444444444444")
    fingerprint = quote_request_sha256(intent_id=intent_id, request=request, terms=terms)
    assert fingerprint != quote_digest(terms)
    assert quote_digest(replace(terms, request_sha256=fingerprint)) == quote_digest(terms)
    assert quote_digest(replace(terms, price_version=2)) == quote_digest(terms)
    assert quote_request_sha256(intent_id=intent_id, request=request, terms=replace(terms, price_version=2)) != fingerprint


def test_quote_terms_rejects_out_of_range_expiry_before_digest():
    _, terms, _ = _case()
    with pytest.raises(ValueError, match="expires_at"):
        quote_digest(replace(terms, expires_at=2**64))
