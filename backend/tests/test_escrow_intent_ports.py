from dataclasses import replace
from uuid import uuid4

import pytest

from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.escrow_intents.ports import (
    CreateResult,
    NewIntent,
    QuoteResult,
    QuoteTerms,
    require_signature,
)

INTENT = NewIntent(uuid4(), "request-key-1", uuid4(), 1, 60, None)
TERMS = QuoteTerms(
    request_sha256=bytes(32),
    price_per_gpu_second_base_units=1,
    price_version=1,
    listing_version=1,
    deployment=DeploymentKey(31337, b"\x01" * 20, b"\x02" * 32),
    escrow_id=b"\x03" * 32,
    payer=b"\x04" * 20,
    payee=b"\x05" * 20,
    amount=60,
    expires_at=1_800_000_000,
    provider_ref=b"\x06" * 32,
    provider_version=1,
    payer_binding_id=uuid4(),
    payer_binding_version=1,
    attachment=None,
)


def test_the_results_a_consumer_must_map() -> None:
    assert {item.value for item in CreateResult} == {
        "CREATED", "REPLAYED", "IDEMPOTENCY_CONFLICT", "LISTING_NOT_FOUND",
    }
    assert {item.value for item in QuoteResult} == {
        "COMMITTED", "ALREADY_COMMITTED", "PUBLISHED", "ALREADY_PUBLISHED", "QUOTE_CONFLICT", "INTENT_NOT_FOUND",
        "NOT_PENDING", "DEADLINE_PASSED", "PAYER_BINDING_STALE", "PIN_MISMATCH", "NOT_COMMITTED", "NOT_PUBLISHED",
        "LISTING_UNAVAILABLE", "LISTING_CHANGED", "PROVIDER_STALE",
    }


@pytest.mark.parametrize(
    "change",
    (
        {"request_key": "short"},
        {"request_key": "line\nbreak-key"},
        {"requested_gpu_count": 0},
        {"requested_gpu_count": True},
        {"duration_seconds": 2**31},
        {"listing_id": "not-a-uuid"},
        {"attachment_object_id": "not-a-uuid"},
    ),
)
def test_an_intent_refuses_values_outside_its_columns(change: dict[str, object]) -> None:
    with pytest.raises(ChainValueError):
        replace(INTENT, **change)


@pytest.mark.parametrize(
    "change",
    (
        {"amount": 0},
        {"amount": 2**256},
        {"price_per_gpu_second_base_units": "1"},
        {"escrow_id": bytes(32)},
        {"payer": b"\x04" * 19},
        {"provider_version": 0},
        {"payer_binding_version": 0},
        {"attachment": "object"},
    ),
)
def test_quote_terms_refuse_values_outside_their_columns(change: dict[str, object]) -> None:
    with pytest.raises(ChainValueError):
        replace(TERMS, **change)


@pytest.mark.parametrize("signature", (b"", bytes(65), b"\x01" * 64, "0x01"))
def test_a_signature_is_65_nonzero_bytes(signature: object) -> None:
    with pytest.raises(ChainValueError):
        require_signature(signature)
