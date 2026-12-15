"""D-QUOTE: assemble one immutable QuoteTerms snapshot from trusted reads.

TV5 owns create/commit/publish/release recovery. TV2 owns authoritative Listing,
provider and wallet fences. This pure policy never reads a database or releases a
signature; its output is a candidate for the fenced ``commit_quote`` call only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts, prepare_listing_quote
from gpu_marketplace.storage.ports import IntentState

from .ports import IntentRecord, QuoteTerms
from .quote_fingerprint import quote_request_sha256


class QuoteTermsRefusal(ValueError):
    """Internal policy reason only; public HTTP mapping is still to be frozen."""


@dataclass(frozen=True)
class TrustedListingQuoteSnapshot:
    listing_id: UUID
    worker_id: UUID
    facts: ListingQuoteFacts


@dataclass(frozen=True)
class TrustedProviderQuoteSnapshot:
    """A finalized registry projection, not a Client-supplied payee."""

    worker_id: UUID
    deployment: DeploymentKey
    provider_ref: bytes
    provider_version: int
    payee: bytes
    chain_active: bool


def prepare_quote_terms(
    *,
    record: IntentRecord,
    authenticated_client_id: UUID,
    listing: TrustedListingQuoteSnapshot,
    payer_binding: CurrentBinding | None,
    provider: TrustedProviderQuoteSnapshot,
    deployment: DeploymentKey,
    token_supply_cap_base_units: str,
    escrow_id: bytes,
    expires_at: int,
) -> QuoteTerms:
    """Build exact terms once, before storage and signing, without reusing old terms.

    The caller must source ``record`` with client ownership, ``listing`` from an
    authoritative Listing read, ``provider`` from finalized registry state,
    ``payer_binding`` from the wallet store, and expiry from trusted chain policy.
    It must separately prove pin provenance and use the store's locked fences.
    """
    if not isinstance(record, IntentRecord) or not isinstance(authenticated_client_id, UUID):
        raise QuoteTermsRefusal("INVALID_TRUSTED_CONTEXT")
    intent = record.intent
    request = intent.request
    if request.client_id != authenticated_client_id:
        raise QuoteTermsRefusal("INTENT_NOT_FOUND")
    if intent.state != IntentState.PENDING or record.quote is not None:
        raise QuoteTermsRefusal("USE_COMMITTED_TERMS")
    if not isinstance(listing, TrustedListingQuoteSnapshot) or listing.listing_id != request.listing_id:
        raise QuoteTermsRefusal("LISTING_CHANGED")
    if not isinstance(deployment, DeploymentKey) or not isinstance(provider, TrustedProviderQuoteSnapshot):
        raise QuoteTermsRefusal("PROVIDER_STALE")
    if (
        provider.worker_id != listing.worker_id
        or provider.deployment != deployment
        or provider.chain_active is not True
    ):
        raise QuoteTermsRefusal("PROVIDER_STALE")
    if not isinstance(payer_binding, CurrentBinding):
        raise QuoteTermsRefusal("PAYER_BINDING_STALE")
    if (request.attachment_object_id is None) != (record.pinned is None):
        raise QuoteTermsRefusal("PIN_MISMATCH")

    prepared = prepare_listing_quote(
        facts=listing.facts,
        gpu_count=request.requested_gpu_count,
        duration_seconds=request.duration_seconds,
        token_supply_cap_base_units=token_supply_cap_base_units,
    )
    terms = QuoteTerms(
        request_sha256=b"\x00" * 32,
        price_per_gpu_second_base_units=int(prepared.listing.price_per_gpu_second_base_units),
        price_version=prepared.listing.price_version,
        listing_version=prepared.listing.listing_version,
        deployment=deployment,
        escrow_id=escrow_id,
        payer=payer_binding.address,
        payee=provider.payee,
        amount=int(prepared.amount_base_units),
        expires_at=expires_at,
        provider_ref=provider.provider_ref,
        provider_version=provider.provider_version,
        payer_binding_id=payer_binding.binding_id,
        payer_binding_version=payer_binding.version,
        attachment=record.pinned,
    )
    return replace(
        terms,
        request_sha256=quote_request_sha256(intent_id=intent.intent_id, request=request, terms=terms),
    )
