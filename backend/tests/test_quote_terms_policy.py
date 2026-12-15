from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import CommittedQuote, Intent, IntentRecord, NewIntent
from gpu_marketplace.escrow_intents.quote_fingerprint import quote_request_sha256
from gpu_marketplace.escrow_intents.quote_terms_policy import (
    QuoteTermsRefusal,
    TrustedListingQuoteSnapshot,
    TrustedProviderQuoteSnapshot,
    prepare_quote_terms,
)
from gpu_marketplace.pricing.amount import AmountCalculationError
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts
from gpu_marketplace.storage.ports import AttachmentRef, IntentState


CLIENT = UUID("11111111-1111-4111-8111-111111111111")
LISTING = UUID("22222222-2222-4222-8222-222222222222")
WORKER = UUID("33333333-3333-4333-8333-333333333333")
INTENT = UUID("44444444-4444-4444-8444-444444444444")
SOURCE = UUID("55555555-5555-4555-8555-555555555555")
PIN = UUID("66666666-6666-4666-8666-666666666666")
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def context(*, attachment=False):
    deployment = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)
    record = IntentRecord(
        intent=Intent(
            intent_id=INTENT,
            request=NewIntent(CLIENT, "quote-key-1", LISTING, 2, 60, SOURCE if attachment else None),
            state=IntentState.PENDING,
            created_at=NOW,
            admit_by=NOW + timedelta(hours=1),
        ),
        pinned=AttachmentRef(PIN, "v1", "ab" * 32, 12) if attachment else None,
        quote=None,
    )
    listing = TrustedListingQuoteSnapshot(
        listing_id=LISTING,
        worker_id=WORKER,
        facts=ListingQuoteFacts("A100", 80, 4, "ACTIVE", "7", 3, 2),
    )
    provider = TrustedProviderQuoteSnapshot(WORKER, deployment, b"\x33" * 32, 5, b"\x44" * 20, True)
    binding = CurrentBinding(UUID("77777777-7777-4777-8777-777777777777"), b"\x55" * 20, 6)
    return dict(
        record=record,
        authenticated_client_id=CLIENT,
        listing=listing,
        payer_binding=binding,
        provider=provider,
        deployment=deployment,
        token_supply_cap_base_units="1000000",
        escrow_id=b"\x66" * 32,
        expires_at=1_800_000_000,
    )


@pytest.mark.parametrize("attachment", [False, True])
def test_builds_exact_terms_and_fingerprint_from_intent_and_trusted_facts(attachment):
    kwargs = context(attachment=attachment)
    terms = prepare_quote_terms(**kwargs)
    assert terms.amount == 840
    assert terms.price_per_gpu_second_base_units == 7
    assert (terms.listing_version, terms.price_version) == (3, 2)
    assert terms.payer == kwargs["payer_binding"].address
    assert terms.payee == kwargs["provider"].payee
    assert terms.attachment == kwargs["record"].pinned
    assert terms.request_sha256 == quote_request_sha256(
        intent_id=INTENT, request=kwargs["record"].intent.request, terms=terms
    )


def test_rejects_wrong_client_and_listing_identity():
    kwargs = context()
    kwargs["authenticated_client_id"] = WORKER
    with pytest.raises(QuoteTermsRefusal, match="INTENT_NOT_FOUND"):
        prepare_quote_terms(**kwargs)
    kwargs = context()
    kwargs["listing"] = replace(kwargs["listing"], listing_id=WORKER)
    with pytest.raises(QuoteTermsRefusal, match="LISTING_CHANGED"):
        prepare_quote_terms(**kwargs)


@pytest.mark.parametrize("change", [
    lambda p: replace(p, worker_id=CLIENT),
    lambda p: replace(p, deployment=DeploymentKey(1, b"\x11" * 20, b"\x22" * 32)),
    lambda p: replace(p, chain_active=False),
])
def test_rejects_provider_mismatch_or_inactive(change):
    kwargs = context()
    kwargs["provider"] = change(kwargs["provider"])
    with pytest.raises(QuoteTermsRefusal, match="PROVIDER_STALE"):
        prepare_quote_terms(**kwargs)


def test_rejects_missing_payer_or_pin_mismatch():
    kwargs = context()
    kwargs["payer_binding"] = None
    with pytest.raises(QuoteTermsRefusal, match="PAYER_BINDING_STALE"):
        prepare_quote_terms(**kwargs)
    kwargs = context(attachment=True)
    kwargs["record"] = replace(kwargs["record"], pinned=None)
    with pytest.raises(QuoteTermsRefusal, match="PIN_MISMATCH"):
        prepare_quote_terms(**kwargs)


def test_refuses_paused_listing_and_amount_above_manifest_cap():
    kwargs = context()
    kwargs["listing"] = replace(kwargs["listing"], facts=replace(kwargs["listing"].facts, status="PAUSED"))
    with pytest.raises(ValueError, match="LISTING_NOT_QUOTABLE"):
        prepare_quote_terms(**kwargs)
    kwargs = context()
    kwargs["token_supply_cap_base_units"] = "839"
    with pytest.raises(AmountCalculationError, match="AMOUNT_ABOVE_CAP"):
        prepare_quote_terms(**kwargs)


def test_never_reprices_or_replaces_committed_terms():
    kwargs = context()
    terms = prepare_quote_terms(**kwargs)
    kwargs["record"] = replace(
        kwargs["record"], quote=CommittedQuote(terms, NOW, False)
    )
    with pytest.raises(QuoteTermsRefusal, match="USE_COMMITTED_TERMS"):
        prepare_quote_terms(**kwargs)
    kwargs = context()
    kwargs["record"] = replace(kwargs["record"], intent=replace(kwargs["record"].intent, state=IntentState.ADMITTED))
    with pytest.raises(QuoteTermsRefusal, match="USE_COMMITTED_TERMS"):
        prepare_quote_terms(**kwargs)
