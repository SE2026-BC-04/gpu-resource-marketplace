"""Exact C-ABI vector and strict typed Quote signer boundary."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import QuoteTerms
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
    assert signer.sign(terms).hex() == case["signature"][2:]
    assert "ac0974" not in repr(signer)


def test_refuses_wrong_deployment_or_untyped_digest():
    _, terms, key = _case()
    signer = QuoteSigner(private_key=key, deployment=terms.deployment)
    with pytest.raises(ValueError, match="deployment"):
        signer.sign(replace(terms, deployment=replace(terms.deployment, chain_id=1)))
    with pytest.raises(ValueError):
        signer.sign(b"\x00" * 32)


def test_quote_digest_binds_only_eight_on_chain_fields():
    _, terms, _ = _case()
    assert quote_digest(replace(terms, request_sha256=b"\xff" * 32)) == quote_digest(terms)
    assert quote_digest(replace(terms, price_version=2)) == quote_digest(terms)
    assert quote_digest(replace(terms, amount=terms.amount + 1)) != quote_digest(terms)
    assert quote_digest(replace(terms, payee=b"\x01" * 20)) != quote_digest(terms)


def test_quote_digest_rejects_out_of_range_uint64():
    _, terms, _ = _case()
    with pytest.raises(ValueError, match="expires_at"):
        quote_digest(replace(terms, expires_at=2**64))
