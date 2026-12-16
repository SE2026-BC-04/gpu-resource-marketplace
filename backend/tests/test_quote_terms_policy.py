from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.escrow_intents.ports import CommittedQuote, Intent, IntentRecord, NewIntent
from gpu_marketplace.escrow_intents.quote_fingerprint import quote_request_sha256
from gpu_marketplace.escrow_intents.quote_terms_policy import (
    QuoteDeploymentPins,
    QuoteTermsRefusal,
    ScopedCurrentBinding,
    TrustedListingQuoteSnapshot,
    TrustedProviderQuoteSnapshot,
    TrustedQuotePreparationSnapshot,
    prepare_quote_terms,
)
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts
from gpu_marketplace.storage.ports import AttachmentRef, IntentState


CLIENT = UUID("11111111-1111-4111-8111-111111111111")
LISTING = UUID("22222222-2222-4222-8222-222222222222")
WORKER = UUID("33333333-3333-4333-8333-333333333333")
WORKER_ACCOUNT = UUID("88888888-8888-4888-8888-888888888888")
INTENT = UUID("44444444-4444-4444-8444-444444444444")
SOURCE = UUID("55555555-5555-4555-8555-555555555555")
PIN = UUID("66666666-6666-4666-8666-666666666666")
NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


def context(*, attachment=False):
    registry = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)
    escrow = DeploymentKey(31337, b"\x12" * 20, b"\x22" * 32)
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
        worker_account_id=WORKER_ACCOUNT,
        facts=ListingQuoteFacts("A100", 80, 4, "ACTIVE", "7", 3, 2),
    )
    provider_binding = ScopedCurrentBinding(
        WORKER_ACCOUNT, 31337, CurrentBinding(UUID("99999999-9999-4999-8999-999999999999"), b"\x44" * 20, 4)
    )
    provider = TrustedProviderQuoteSnapshot(
        WORKER, registry, b"\x33" * 32, 5, b"\x44" * 20, True,
        provider_binding.binding.binding_id, provider_binding.binding.version, provider_binding,
    )
    binding = ScopedCurrentBinding(
        CLIENT, 31337, CurrentBinding(UUID("77777777-7777-4777-8777-777777777777"), b"\x55" * 20, 6)
    )
    return dict(
        record=record,
        authenticated_client_id=CLIENT,
        snapshot=TrustedQuotePreparationSnapshot(listing, provider),
        payer_binding=binding,
        pins=QuoteDeploymentPins(registry, escrow),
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
    assert terms.payer == kwargs["payer_binding"].binding.address
    assert terms.payee == kwargs["snapshot"].provider.payee
    assert terms.deployment == kwargs["pins"].escrow
    assert kwargs["pins"].registry.contract != terms.deployment.contract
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
    kwargs["snapshot"] = replace(kwargs["snapshot"], listing=replace(kwargs["snapshot"].listing, listing_id=WORKER))
    with pytest.raises(QuoteTermsRefusal, match="LISTING_CHANGED"):
        prepare_quote_terms(**kwargs)


@pytest.mark.parametrize("change", [
    lambda p: replace(p, worker_id=CLIENT),
    lambda p: replace(p, registry_deployment=DeploymentKey(1, b"\x11" * 20, b"\x22" * 32)),
    lambda p: replace(p, chain_active=False),
])
def test_rejects_provider_mismatch_or_inactive(change):
    kwargs = context()
    kwargs["snapshot"] = replace(kwargs["snapshot"], provider=change(kwargs["snapshot"].provider))
    with pytest.raises(QuoteTermsRefusal, match="PROVIDER_STALE"):
        prepare_quote_terms(**kwargs)


@pytest.mark.parametrize("registry", [
    DeploymentKey(31337, b"\x13" * 20, b"\x22" * 32),  # wrong registry address
    DeploymentKey(1, b"\x11" * 20, b"\x22" * 32),  # wrong chain
    DeploymentKey(31337, b"\x11" * 20, b"\x23" * 32),  # previous generation
])
def test_rejects_unpinned_registry_projection(registry):
    kwargs = context()
    p = kwargs["snapshot"].provider
    kwargs["snapshot"] = replace(kwargs["snapshot"], provider=replace(p, registry_deployment=registry))
    with pytest.raises(QuoteTermsRefusal, match="PROVIDER_STALE"):
        prepare_quote_terms(**kwargs)


def test_rejects_swapped_registry_and_escrow_contracts():
    kwargs = context()
    p = kwargs["snapshot"].provider
    kwargs["snapshot"] = replace(kwargs["snapshot"], provider=replace(p, registry_deployment=kwargs["pins"].escrow))
    with pytest.raises(QuoteTermsRefusal, match="PROVIDER_STALE"):
        prepare_quote_terms(**kwargs)
    with pytest.raises(QuoteTermsRefusal, match="DEPENDENCY_UNAVAILABLE"):
        QuoteDeploymentPins(kwargs["pins"].registry, kwargs["pins"].registry)


@pytest.mark.parametrize("bad_pins", [None, "unverified-manifest", object()])
def test_missing_or_malformed_trusted_pins_are_dependency_unavailable(bad_pins):
    kwargs = context()
    kwargs["pins"] = bad_pins
    with pytest.raises(QuoteTermsRefusal, match="^DEPENDENCY_UNAVAILABLE$"):
        prepare_quote_terms(**kwargs)


def test_missing_authoritative_provider_is_stale_even_with_valid_pins():
    kwargs = context()
    kwargs["snapshot"] = replace(kwargs["snapshot"], provider=None)
    with pytest.raises(QuoteTermsRefusal, match="^PROVIDER_STALE$"):
        prepare_quote_terms(**kwargs)


@pytest.mark.parametrize("mutation", [
    lambda p: replace(p, registration_binding_id=CLIENT),
    lambda p: replace(p, current_binding=replace(p.current_binding, binding=replace(p.current_binding.binding, binding_id=CLIENT))),
    lambda p: replace(p, current_binding=replace(p.current_binding, binding=replace(p.current_binding.binding, version=5))),
    lambda p: replace(p, registration_binding_version=5),
    lambda p: replace(p, current_binding=replace(p.current_binding, account_id=CLIENT)),
    lambda p: replace(p, current_binding=replace(p.current_binding, chain_id=1)),
    lambda p: replace(p, current_binding=None),
    lambda p: replace(p, payee=b"\x55" * 20),
])
def test_rejects_provider_rebind_aba_wrong_owner_or_unavailable_binding(mutation):
    kwargs = context()
    p = kwargs["snapshot"].provider
    kwargs["snapshot"] = replace(kwargs["snapshot"], provider=mutation(p))
    with pytest.raises(QuoteTermsRefusal, match="PROVIDER_STALE"):
        prepare_quote_terms(**kwargs)


@pytest.mark.parametrize("change", [
    lambda b: replace(b, account_id=WORKER_ACCOUNT),
    lambda b: replace(b, chain_id=1),
])
def test_rejects_payer_binding_scope_or_rebind(change):
    kwargs = context()
    kwargs["payer_binding"] = change(kwargs["payer_binding"])
    with pytest.raises(QuoteTermsRefusal, match="PAYER_BINDING_STALE"):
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
    listing = kwargs["snapshot"].listing
    kwargs["snapshot"] = replace(kwargs["snapshot"], listing=replace(listing, facts=replace(listing.facts, status="PAUSED")))
    with pytest.raises(QuoteTermsRefusal, match="LISTING_UNAVAILABLE"):
        prepare_quote_terms(**kwargs)
    kwargs = context()
    kwargs["token_supply_cap_base_units"] = "839"
    with pytest.raises(QuoteTermsRefusal, match="VALIDATION_ERROR"):
        prepare_quote_terms(**kwargs)


def test_malformed_trusted_listing_or_config_is_dependency_failure():
    kwargs = context()
    listing = kwargs["snapshot"].listing
    kwargs["snapshot"] = replace(kwargs["snapshot"], listing=replace(listing, facts=replace(listing.facts, status="UNKNOWN")))
    with pytest.raises(QuoteTermsRefusal, match="DEPENDENCY_UNAVAILABLE"):
        prepare_quote_terms(**kwargs)
    kwargs = context()
    kwargs["token_supply_cap_base_units"] = "invalid"
    with pytest.raises(QuoteTermsRefusal, match="DEPENDENCY_UNAVAILABLE"):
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
