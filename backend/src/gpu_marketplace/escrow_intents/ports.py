"""PROPOSED escrow intent port for D-QUOTE and E-INTENT (interface §2.2.1, ``DEC-P3-EINTENT-IMPLEMENTATION-01``,
``DEC-P3-EINTENT-CONTRACT-02``).

``0023_escrow_intent_schema`` and ``repositories/escrow_intents.py`` implement it. TV4 computes the fingerprint and the quote terms and signs outside database
locks; TV5 orchestrates create, publish and recovery; TV2 implements this port.

* The client id comes from the authenticated Client principal, never from a request body.
* A quote has two writes: ``commit_quote`` stores the terms, TV4 signs them outside any transaction, and
  ``publish_quote`` stores the signature after a fenced re-check. A signature leaves the store only through
  ``publish_quote`` and ``release_quote``, and only while the intent is PENDING, before ``admit_by`` and with a current
  payer binding.
* ``intent_id`` and ``admit_by`` come from the server and the database clock.
* Every write raises ``CommitOutcomeUnknown`` when its commit cannot be confirmed. Never resend blindly: read back
  first. A readback takes the lock the write holds, so ``None`` means rolled back, also when no row exists. A published
  quote is recovered with ``release_quote``. Committed terms with no signature may be signed again, exactly as stored,
  after the caller's policy checks.
* Listing fence (D-LIST, ``0024_listing_versions``): ``commit_quote``, ``publish_quote`` and ``release_quote`` read the
  locked Listing and refuse with ``LISTING_UNAVAILABLE`` (Worker held, not ACTIVE or no funded price) or
  ``LISTING_CHANGED`` (a version or the price differs, or at commit the count or amount does not fit).
* Provider fence (B04B-P, TV1 decision on #282, comment ``7777971897``): a NEW ``commit_quote`` (no terms stored
  yet) also refuses with ``PROVIDER_STALE`` unless the Listing's Worker has exactly the finalized, active, unpending
  registration ``terms.provider_ref`` / ``provider_version`` / ``payee`` on the pinned registry stream, bound to the
  Worker account's ACTIVE binding, under an unquarantined checkpoint whose head is verified within the approved
  freshness bound. Without a registry pin or an approved bound (``PENDING_PARAMS``) every NEW commit refuses. Replay of
  stored terms, ``publish_quote`` and ``release_quote`` are unchanged; B-ADMIT rechecks provider and payee itself. Funded
  issuance stays on HOLD until the bound is approved and a route is composed.
* Any other store failure raises ``IntentStoreUnavailable`` with nothing durable.
* Passing ``admit_by`` decides nothing by itself: no pin is released and nothing is refunded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.common.chain_values import (
    MAX_UINT256,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)
from gpu_marketplace.storage.ports import AttachmentRef, IntentState

_REQUEST_KEY = re.compile(r"[ -~]{8,128}")  # same set as Job submission
_MAX_INT32 = 2**31 - 1


class IntentStoreUnavailable(Exception):
    """The store failed with nothing durable. Carries no SQL, key or value."""


def require_request_key(request_key: object) -> None:
    require(type(request_key) is str and _REQUEST_KEY.fullmatch(request_key) is not None, "request_key")


@dataclass(frozen=True)
class NewIntent:
    """Every field is compared on replay."""

    client_id: UUID
    request_key: str  # scoped to the client
    listing_id: UUID
    requested_gpu_count: int
    duration_seconds: int
    # The client's chosen object. The pin names it, or a TEMP_JOB snapshot copied from it.
    attachment_object_id: UUID | None

    def __post_init__(self) -> None:
        require(isinstance(self.client_id, UUID), "client_id")
        require_request_key(self.request_key)
        require(isinstance(self.listing_id, UUID), "listing_id")
        require_int(self.requested_gpu_count, "requested_gpu_count", minimum=1, maximum=_MAX_INT32)
        require_int(self.duration_seconds, "duration_seconds", minimum=1, maximum=_MAX_INT32)
        require(self.attachment_object_id is None or isinstance(self.attachment_object_id, UUID), "attachment_object_id")


@dataclass(frozen=True)
class Intent:
    intent_id: UUID
    request: NewIntent
    state: IntentState
    created_at: datetime
    admit_by: datetime  # database time; a quote and an admission are refused at or after it
    # The immutable decision, as the signature-free owner readback shows it: ``job_id`` is set exactly when the state
    # is ADMITTED and ``decided_at`` exactly when it is not PENDING. After a purge ``job_id`` may name a Job that no
    # longer exists; the readback never invents one (B-CLEAN owns the retained form).
    decided_at: datetime | None = None
    job_id: UUID | None = None


class CreateResult(StrEnum):
    CREATED = "CREATED"
    REPLAYED = "REPLAYED"  # the same request; the original intent, whatever its state
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"  # the key holds another request; nothing changed
    LISTING_NOT_FOUND = "LISTING_NOT_FOUND"


@dataclass(frozen=True)
class CreateOutcome:
    result: CreateResult
    intent: Intent | None  # set for CREATED and REPLAYED


@dataclass(frozen=True)
class QuoteTerms:
    """The quote snapshot, stored once per intent before signing. All of it is the replay identity.

    ``request_sha256`` is TV4's canonical quote request fingerprint. ``expires_at`` is chain time in Unix seconds and is
    never compared with ``admit_by``.
    """

    request_sha256: bytes
    price_per_gpu_second_base_units: int
    price_version: int
    listing_version: int
    deployment: DeploymentKey
    escrow_id: bytes  # one intent only, never reused
    payer: bytes
    payee: bytes
    amount: int
    expires_at: int
    provider_ref: bytes
    provider_version: int
    payer_binding_id: UUID
    payer_binding_version: int
    attachment: AttachmentRef | None  # must equal the pin of the intent

    def __post_init__(self) -> None:
        require_bytes(self.request_sha256, 32, "request_sha256")
        require_int(
            self.price_per_gpu_second_base_units, "price_per_gpu_second_base_units", minimum=1, maximum=MAX_UINT256
        )
        require_int(self.price_version, "price_version", minimum=1)
        require_int(self.listing_version, "listing_version", minimum=1)
        require(isinstance(self.deployment, DeploymentKey), "deployment")
        require_bytes(self.escrow_id, 32, "escrow_id", nonzero=True)
        require_bytes(self.payer, 20, "payer", nonzero=True)
        require_bytes(self.payee, 20, "payee", nonzero=True)
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require_int(self.expires_at, "expires_at", minimum=1)
        require_bytes(self.provider_ref, 32, "provider_ref", nonzero=True)
        require_int(self.provider_version, "provider_version", minimum=1)
        require(isinstance(self.payer_binding_id, UUID), "payer_binding_id")
        require_int(self.payer_binding_version, "payer_binding_version", minimum=1)
        require(self.attachment is None or isinstance(self.attachment, AttachmentRef), "attachment")


def require_signature(signature: object) -> None:
    require_bytes(signature, 65, "signature", nonzero=True)


@dataclass(frozen=True)
class CommittedQuote:
    """The stored snapshot as a readback shows it. It never carries the signature."""

    terms: QuoteTerms
    committed_at: datetime
    published: bool  # a signature is stored; get it with ``release_quote``


@dataclass(frozen=True)
class SignedQuote:
    terms: QuoteTerms
    signature: bytes
    committed_at: datetime
    published_at: datetime


class QuoteResult(StrEnum):
    COMMITTED = "COMMITTED"
    ALREADY_COMMITTED = "ALREADY_COMMITTED"  # equal terms
    PUBLISHED = "PUBLISHED"
    ALREADY_PUBLISHED = "ALREADY_PUBLISHED"  # the stored terms and signature, whatever signature was passed
    QUOTE_CONFLICT = "QUOTE_CONFLICT"  # other terms are stored, or the escrow_id belongs to another intent
    INTENT_NOT_FOUND = "INTENT_NOT_FOUND"  # unknown or another client's
    NOT_PENDING = "NOT_PENDING"
    DEADLINE_PASSED = "DEADLINE_PASSED"
    # terms.payer, payer_binding_id and payer_binding_version are not the client's ACTIVE binding on the chain
    PAYER_BINDING_STALE = "PAYER_BINDING_STALE"
    # The Listing's Worker is under a security hold, or the Listing is not ACTIVE or has no funded price. The hold is
    # not exposed: it has the same name as a pause.
    LISTING_UNAVAILABLE = "LISTING_UNAVAILABLE"
    # The Listing's versions or price differ from the terms (permanent for stored terms), or at commit the count or
    # amount does not fit it.
    LISTING_CHANGED = "LISTING_CHANGED"
    # NEW commit only: the Worker's registration on the pinned registry stream is not exactly the terms' provider_ref,
    # provider_version and payee in a current state (missing, inactive, pending, unbound, quarantined, unverified or
    # older than the bound, or no bound is approved). Which of these it was is not exposed.
    PROVIDER_STALE = "PROVIDER_STALE"
    PIN_MISMATCH = "PIN_MISMATCH"  # the pin is missing or differs from terms.attachment
    NOT_COMMITTED = "NOT_COMMITTED"  # no terms are stored
    NOT_PUBLISHED = "NOT_PUBLISHED"  # no signature is stored


@dataclass(frozen=True)
class CommitQuoteOutcome:
    result: QuoteResult
    quote: CommittedQuote | None  # set for COMMITTED and ALREADY_COMMITTED


@dataclass(frozen=True)
class PublishOutcome:
    result: QuoteResult
    quote: SignedQuote | None  # set for PUBLISHED and ALREADY_PUBLISHED


@dataclass(frozen=True)
class IntentRecord:
    intent: Intent
    pinned: AttachmentRef | None
    quote: CommittedQuote | None


class EscrowIntentStore(Protocol):
    """The three quote calls refuse in this order: ``INTENT_NOT_FOUND``, ``QUOTE_CONFLICT`` (commit only),
    ``NOT_PENDING``, ``DEADLINE_PASSED``, ``PAYER_BINDING_STALE``, ``LISTING_UNAVAILABLE``, ``LISTING_CHANGED``, then
    ``PROVIDER_STALE`` (a NEW commit only). The clock, the bindings, the Listing and the provider are read after every
    lock wait, and a refusal returns no quote. Nothing is repriced.
    """

    def create_intent(self, new: NewIntent) -> CreateOutcome: ...

    def commit_quote(self, *, intent_id: UUID, client_id: UUID, terms: QuoteTerms) -> CommitQuoteOutcome:
        """Store the snapshot once, before signing."""
        ...

    def publish_quote(self, *, intent_id: UUID, client_id: UUID, signature: bytes) -> PublishOutcome:
        """Store the signature over the committed terms once. The fenced re-check of ``SIGNING.md``."""
        ...

    def release_quote(self, *, intent_id: UUID, client_id: UUID) -> PublishOutcome:
        """The published quote again, under the same re-check. The way to repeat or recover a publication."""
        ...

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        """For recovery and reconciliation, also after a deadline or a decision."""
        ...

    def read_intent_by_key(self, *, client_id: UUID, request_key: str) -> IntentRecord | None:
        """Waits for a concurrent ``create_intent`` of the same key, also when no row exists yet."""
        ...
