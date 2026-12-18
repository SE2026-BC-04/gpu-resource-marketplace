"""D-QUOTE: assemble one immutable QuoteTerms snapshot from trusted reads.

TV5 owns create/commit/publish/release recovery. TV2 owns authoritative Listing,
provider and wallet fences. This pure policy never reads a database or releases a
signature; its output is a candidate for the fenced ``commit_quote`` call only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.pricing.amount import AmountCalculationError
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts, QuoteListingRefusal, prepare_listing_quote
from gpu_marketplace.storage.ports import IntentState

from .ports import IntentRecord, QuoteTerms
from .quote_fingerprint import quote_request_sha256


class QuoteTermsRefusal(ValueError):
    """Internal policy reason only; public HTTP mapping is still to be frozen."""


@dataclass(frozen=True)
class TrustedListingQuoteSnapshot:
    listing_id: UUID
    worker_id: UUID
    worker_account_id: UUID
    facts: ListingQuoteFacts


@dataclass(frozen=True)
class TrustedProviderQuoteSnapshot:
    """Finalized GPURegistry projection and its current Worker wallet binding."""

    worker_id: UUID
    registry_deployment: DeploymentKey
    provider_ref: bytes
    provider_version: int
    payee: bytes
    chain_active: bool
    registration_binding_id: UUID
    registration_binding_version: int
    current_binding: ScopedCurrentBinding | None


@dataclass(frozen=True)
class ScopedCurrentBinding:
    """One ACTIVE binding read for the named account and chain, not a body field."""

    account_id: UUID
    chain_id: int
    binding: CurrentBinding


@dataclass(frozen=True)
class QuoteDeploymentPins:
    """GPURegistry and JobEscrow keys from one validated manifest."""

    registry: DeploymentKey
    escrow: DeploymentKey

    def __post_init__(self) -> None:
        if (
            not isinstance(self.registry, DeploymentKey)
            or not isinstance(self.escrow, DeploymentKey)
            or self.registry.chain_id != self.escrow.chain_id
            or self.registry.deployment_id != self.escrow.deployment_id
            or self.registry.contract == self.escrow.contract
        ):
            raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE")


@dataclass(frozen=True)
class TrustedQuotePreparationSnapshot:
    """Single provisional authoritative read seam; never issuance authority."""

    listing: TrustedListingQuoteSnapshot
    provider: TrustedProviderQuoteSnapshot | None


def _price_refusal(reason: str) -> str:
    if reason == "PRICE_NOT_CONFIGURED":
        return "LISTING_UNAVAILABLE"
    if reason in {"INVALID_GPU_COUNT", "INVALID_DURATION", "GPU_COUNT_EXCEEDS_LISTING_TOTAL", "AMOUNT_ABOVE_CAP"}:
        return "VALIDATION_ERROR"
    return "DEPENDENCY_UNAVAILABLE"


def prepare_quote_terms(
    *,
    record: IntentRecord,
    authenticated_client_id: UUID,
    snapshot: TrustedQuotePreparationSnapshot,
    payer_binding: ScopedCurrentBinding | None,
    pins: QuoteDeploymentPins,
    token_supply_cap_base_units: str,
    escrow_id: bytes,
    expires_at: int,
) -> QuoteTerms:
    """Build exact terms once, before storage and signing, without reusing old terms.

    The caller must source ``record`` with client ownership and ``snapshot``
    from TV2's single authoritative, owner-scoped preparation read. Both pins
    come from one validated manifest; bindings are scoped ACTIVE reads, not
    caller claims. Expiry comes from trusted chain policy. This is provisional:
    the store must recheck all facts under locks before any signature leaves.
    """
    if not isinstance(record, IntentRecord) or not isinstance(authenticated_client_id, UUID):
        raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE")
    intent = record.intent
    request = intent.request
    if request.client_id != authenticated_client_id:
        raise QuoteTermsRefusal("INTENT_NOT_FOUND")
    if intent.state != IntentState.PENDING or record.quote is not None:
        raise QuoteTermsRefusal("USE_COMMITTED_TERMS")
    if not isinstance(snapshot, TrustedQuotePreparationSnapshot) or not isinstance(snapshot.listing, TrustedListingQuoteSnapshot):
        raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE")
    listing, provider = snapshot.listing, snapshot.provider
    if listing.listing_id != request.listing_id:
        raise QuoteTermsRefusal("LISTING_CHANGED")
    if not isinstance(pins, QuoteDeploymentPins):
        raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE")
    if not isinstance(provider, TrustedProviderQuoteSnapshot):
        raise QuoteTermsRefusal("PROVIDER_STALE")
    if (
        not isinstance(listing.worker_id, UUID)
        or not isinstance(provider.worker_id, UUID)
        or provider.worker_id != listing.worker_id
        or provider.registry_deployment != pins.registry
        or provider.chain_active is not True
    ):
        raise QuoteTermsRefusal("PROVIDER_STALE")
    provider_binding = provider.current_binding
    if (
        not isinstance(listing.worker_account_id, UUID)
        or not isinstance(provider.registration_binding_id, UUID)
        or type(provider.registration_binding_version) is not int
        or provider.registration_binding_version < 1
        or not isinstance(provider_binding, ScopedCurrentBinding)
        or provider_binding.account_id != listing.worker_account_id
        or provider_binding.chain_id != pins.registry.chain_id
        or not isinstance(provider_binding.binding, CurrentBinding)
        or provider.registration_binding_id != provider_binding.binding.binding_id
        or provider.registration_binding_version != provider_binding.binding.version
        or provider.payee != provider_binding.binding.address
    ):
        raise QuoteTermsRefusal("PROVIDER_STALE")
    if (
        not isinstance(payer_binding, ScopedCurrentBinding)
        or payer_binding.account_id != authenticated_client_id
        or payer_binding.chain_id != pins.escrow.chain_id
        or not isinstance(payer_binding.binding, CurrentBinding)
    ):
        raise QuoteTermsRefusal("PAYER_BINDING_STALE")
    if (request.attachment_object_id is None) != (record.pinned is None):
        raise QuoteTermsRefusal("PIN_MISMATCH")

    if type(listing.facts) is not ListingQuoteFacts or listing.facts.status not in ("ACTIVE", "PAUSED"):
        raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE")
    try:
        prepared = prepare_listing_quote(
            facts=listing.facts,
            gpu_count=request.requested_gpu_count,
            duration_seconds=request.duration_seconds,
            token_supply_cap_base_units=token_supply_cap_base_units,
        )
    except QuoteListingRefusal as exc:
        raise QuoteTermsRefusal("LISTING_UNAVAILABLE") from exc
    except AmountCalculationError as exc:
        raise QuoteTermsRefusal(_price_refusal(exc.reason)) from exc
    try:
        terms = QuoteTerms(
        request_sha256=b"\x00" * 32,
        price_per_gpu_second_base_units=int(prepared.listing.price_per_gpu_second_base_units),
        price_version=prepared.listing.price_version,
        listing_version=prepared.listing.listing_version,
        deployment=pins.escrow,
        escrow_id=escrow_id,
        payer=payer_binding.binding.address,
        payee=provider.payee,
        amount=int(prepared.amount_base_units),
        expires_at=expires_at,
        provider_ref=provider.provider_ref,
        provider_version=provider.provider_version,
        payer_binding_id=payer_binding.binding.binding_id,
        payer_binding_version=payer_binding.binding.version,
        attachment=record.pinned,
        )
        return replace(
            terms,
            request_sha256=quote_request_sha256(intent_id=intent.intent_id, request=request, terms=terms),
        )
    except (ChainValueError, TypeError, ValueError) as exc:
        raise QuoteTermsRefusal("DEPENDENCY_UNAVAILABLE") from exc
