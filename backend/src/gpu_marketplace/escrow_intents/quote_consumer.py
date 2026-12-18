"""TV5 orchestration over the canonical quote mapper, signer, and intent store.

This service is deliberately not wired into the API composition root. The
current intent-store implementation does not yet fence provider/payee
currentness; quote issuance must remain inert until that provider fence and the
runtime composition gates are present.

The only route to a usable signature is a successful ``publish_quote`` or
``release_quote`` result. ``IntentRecord`` is signature-free and is used only
for authoritative recovery.
"""

from __future__ import annotations

import hmac
from uuid import UUID

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown

from .ports import (
    CommitQuoteOutcome,
    CommittedQuote,
    EscrowIntentStore,
    IntentRecord,
    PublishOutcome,
    QuoteResult,
    QuoteTerms,
    SignedQuote,
    require_signature,
)
from .quote_fingerprint import quote_request_sha256
from .quote_signing import QuoteSigner
from .quote_terms_policy import (
    QuoteDeploymentPins,
    QuoteTermsRefusal,
    ScopedCurrentBinding,
    TrustedQuotePreparationSnapshot,
    prepare_quote_terms,
)

_MAPPER_REFUSAL_NAMES = frozenset(
    {
        "INTENT_NOT_FOUND",
        "LISTING_CHANGED",
        "LISTING_UNAVAILABLE",
        "PAYER_BINDING_STALE",
        "PIN_MISMATCH",
        "PROVIDER_STALE",
    }
)


def _mapper_refusal_result(refusal: QuoteTermsRefusal) -> QuoteResult | None:
    """Map only mapper reasons that have a canonical store result shape."""
    if len(refusal.args) != 1 or type(refusal.args[0]) is not str:
        return None
    name = refusal.args[0]
    if name not in _MAPPER_REFUSAL_NAMES:
        return None
    try:
        return QuoteResult(name)
    except ValueError:
        # PROVIDER_STALE is mapped once that canonical QuoteResult lands.
        return None


class QuoteConsumerContractViolation(RuntimeError):
    """A canonical dependency returned inconsistent immutable quote data."""

    def __init__(self) -> None:
        super().__init__("QUOTE_CONTRACT_VIOLATION")


class QuoteSigningUnavailable(RuntimeError):
    """A redacted signing failure; never includes signer or key details."""

    def __init__(self) -> None:
        super().__init__("QUOTE_SIGNING_UNAVAILABLE")


class QuoteConsumer:
    """Commit, sign, publish and recover one existing Client-owned intent.

    All preparation inputs are trusted server-side values from the canonical
    TV2 snapshot and Agent C manifest composition. They are not request DTOs.
    This class has no HTTP/router registration and is not safe to activate until
    the store's provider/payee fence is implemented and verified.
    """

    def __init__(self, *, store: EscrowIntentStore, signer: QuoteSigner) -> None:
        self._store = store
        self._signer = signer

    def publish_for_intent(
        self,
        *,
        intent_id: UUID,
        authenticated_client_id: UUID,
        snapshot: TrustedQuotePreparationSnapshot,
        payer_binding: ScopedCurrentBinding | None,
        pins: QuoteDeploymentPins,
        token_supply_cap_base_units: str,
        escrow_id: bytes,
        expires_at: int,
    ) -> PublishOutcome:
        """Publish or recover a quote without repricing an existing commit.

        ``authenticated_client_id`` is taken from the authenticated principal.
        ``escrow_id`` and ``expires_at`` are trusted server policy outputs;
        ``expires_at`` is chain time and is never compared with DB ``admit_by``.
        """
        record = self._read_owned(
            intent_id=intent_id, client_id=authenticated_client_id
        )
        if record is None:
            return PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)

        if record.quote is not None:
            committed = self._validate_committed(record, record.quote)
        else:
            try:
                candidate = prepare_quote_terms(
                    record=record,
                    authenticated_client_id=authenticated_client_id,
                    snapshot=snapshot,
                    payer_binding=payer_binding,
                    pins=pins,
                    token_supply_cap_base_units=token_supply_cap_base_units,
                    escrow_id=escrow_id,
                    expires_at=expires_at,
                )
            except QuoteTermsRefusal as exc:
                refusal = _mapper_refusal_result(exc)
                if refusal is None:
                    raise
                return PublishOutcome(refusal, None)
            committed, refusal = self._commit_or_recover(
                intent_id=intent_id,
                client_id=authenticated_client_id,
                candidate=candidate,
            )
            if refusal is not None:
                return PublishOutcome(refusal, None)
            if committed is None:
                raise QuoteConsumerContractViolation

        if committed.published:
            return self._release(
                intent_id=intent_id,
                client_id=authenticated_client_id,
                expected=committed,
            )

        signature = self._sign(committed.terms)
        return self._publish(
            intent_id=intent_id,
            client_id=authenticated_client_id,
            expected=committed,
            signature=signature,
        )

    def _commit_or_recover(
        self, *, intent_id: UUID, client_id: UUID, candidate: QuoteTerms
    ) -> tuple[CommittedQuote | None, QuoteResult | None]:
        """Retry only after authoritative readback proved the quote is absent."""
        for attempt in range(2):
            try:
                outcome = self._store.commit_quote(
                    intent_id=intent_id, client_id=client_id, terms=candidate
                )
            except CommitOutcomeUnknown:
                record = self._read_owned(intent_id=intent_id, client_id=client_id)
                if record is None:
                    raise CommitOutcomeUnknown from None
                if record.quote is not None:
                    return self._validate_committed(record, record.quote), None
                if attempt == 0:
                    continue
                raise CommitOutcomeUnknown from None

            if not isinstance(outcome, CommitQuoteOutcome) or not isinstance(
                outcome.result, QuoteResult
            ):
                raise QuoteConsumerContractViolation
            if outcome.result in {QuoteResult.COMMITTED, QuoteResult.ALREADY_COMMITTED}:
                if not isinstance(outcome.quote, CommittedQuote):
                    raise QuoteConsumerContractViolation
                committed = self._validate_committed_for_intent(
                    intent_id, client_id, outcome.quote
                )
                if committed.terms != candidate:
                    raise QuoteConsumerContractViolation
                return committed, None
            if outcome.quote is not None:
                raise QuoteConsumerContractViolation
            if outcome.result is QuoteResult.QUOTE_CONFLICT:
                # The competing first writer may have committed this same
                # immutable intent with server-generated escrow/expiry values.
                # Reuse only a self-consistent authoritative row; never reprice.
                record = self._read_owned(intent_id=intent_id, client_id=client_id)
                if record is not None and record.quote is not None:
                    return self._validate_committed(record, record.quote), None
            return None, outcome.result

        raise QuoteConsumerContractViolation

    def _publish(
        self,
        *,
        intent_id: UUID,
        client_id: UUID,
        expected: CommittedQuote,
        signature: bytes,
    ) -> PublishOutcome:
        for attempt in range(2):
            try:
                outcome = self._store.publish_quote(
                    intent_id=intent_id, client_id=client_id, signature=signature
                )
            except CommitOutcomeUnknown:
                record = self._read_owned(intent_id=intent_id, client_id=client_id)
                committed = self._readback_quote(record, expected)
                if committed.published:
                    # The read is signature-free. Recover it only through the
                    # store's currentness-fenced release operation.
                    return self._release(
                        intent_id=intent_id, client_id=client_id, expected=committed
                    )
                if attempt == 0:
                    # Readback proved publication rolled back; reuse the same
                    # in-memory signature over the same stored terms.
                    continue
                raise CommitOutcomeUnknown from None
            return self._validate_publish_outcome(outcome, expected)
        raise CommitOutcomeUnknown from None

    def _release(
        self, *, intent_id: UUID, client_id: UUID, expected: CommittedQuote
    ) -> PublishOutcome:
        for attempt in range(2):
            try:
                outcome = self._store.release_quote(
                    intent_id=intent_id, client_id=client_id
                )
            except CommitOutcomeUnknown:
                record = self._read_owned(intent_id=intent_id, client_id=client_id)
                committed = self._readback_quote(record, expected)
                if not committed.published:
                    raise CommitOutcomeUnknown from None
                if attempt == 0:
                    continue
                raise CommitOutcomeUnknown from None
            return self._validate_publish_outcome(outcome, expected)
        raise CommitOutcomeUnknown from None

    def _read_owned(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        record = self._store.read_intent(intent_id=intent_id, client_id=client_id)
        if record is None:
            return None
        if not isinstance(record, IntentRecord):
            raise QuoteConsumerContractViolation
        if record.intent.intent_id != intent_id:
            raise QuoteConsumerContractViolation
        # The canonical store returns None for another Client. Suppress data if
        # a faulty adapter violates that owner-scoped contract.
        if record.intent.request.client_id != client_id:
            return None
        return record

    def _validate_committed(
        self, record: IntentRecord, committed: CommittedQuote
    ) -> CommittedQuote:
        if (
            not isinstance(committed, CommittedQuote)
            or not isinstance(committed.terms, QuoteTerms)
            or type(committed.published) is not bool
        ):
            raise QuoteConsumerContractViolation
        if committed.terms.attachment != record.pinned:
            raise QuoteConsumerContractViolation
        try:
            expected_fingerprint = quote_request_sha256(
                intent_id=record.intent.intent_id,
                request=record.intent.request,
                terms=committed.terms,
            )
        except (TypeError, ValueError):
            raise QuoteConsumerContractViolation from None
        if not hmac.compare_digest(
            expected_fingerprint, committed.terms.request_sha256
        ):
            raise QuoteConsumerContractViolation
        return committed

    def _validate_committed_for_intent(
        self, intent_id: UUID, client_id: UUID, committed: CommittedQuote
    ) -> CommittedQuote:
        record = self._read_owned(intent_id=intent_id, client_id=client_id)
        if record is None or record.quote is None:
            raise QuoteConsumerContractViolation
        returned = self._validate_committed(record, committed)
        stored = self._validate_committed(record, record.quote)
        if returned.terms != stored.terms:
            raise QuoteConsumerContractViolation
        # A concurrent caller may publish between commit_quote's response and
        # this readback. Observe the stored publication flag before deciding to
        # sign; the signature itself remains unavailable on IntentRecord.
        return stored

    def _readback_quote(
        self, record: IntentRecord | None, expected: CommittedQuote
    ) -> CommittedQuote:
        if record is None or record.quote is None:
            raise CommitOutcomeUnknown from None
        committed = self._validate_committed(record, record.quote)
        if committed.terms != expected.terms:
            raise QuoteConsumerContractViolation
        return committed

    def _validate_publish_outcome(
        self, outcome: PublishOutcome, expected: CommittedQuote
    ) -> PublishOutcome:
        if not isinstance(outcome, PublishOutcome) or not isinstance(
            outcome.result, QuoteResult
        ):
            raise QuoteConsumerContractViolation
        if outcome.result in {QuoteResult.PUBLISHED, QuoteResult.ALREADY_PUBLISHED}:
            signed = outcome.quote
            if not isinstance(signed, SignedQuote):
                raise QuoteConsumerContractViolation
            if signed.terms != expected.terms:
                raise QuoteConsumerContractViolation
            try:
                require_signature(signed.signature)
            except (TypeError, ValueError):
                raise QuoteConsumerContractViolation from None
            return outcome
        if outcome.quote is not None:
            # Refusals must never carry a usable signature across this seam.
            raise QuoteConsumerContractViolation
        return outcome

    def _sign(self, terms: QuoteTerms) -> bytes:
        try:
            signature = self._signer.sign(terms)
            require_signature(signature)
        except Exception:  # noqa: BLE001 - redact arbitrary signer/key-provider failures
            # Discard provider details, including any accidental secret text.
            raise QuoteSigningUnavailable from None
        return signature
