"""TV5's consumer orchestration for the canonical escrow-intent store.

This slice creates/replays the immutable Client-owned intent and makes the
selected durable attachment immutable before any quote work begins. Quote
policy, fingerprinting, signing, publication and B-ADMIT remain with their
canonical owners; this module has no Job/admission or release/refund capability.
"""

from __future__ import annotations

from uuid import UUID

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentConsumerErrorCode,
)
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
)
from gpu_marketplace.escrow_intents.ports import (
    CreateOutcome,
    CreateResult,
    EscrowIntentStore,
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
    QuoteTerms,
    StoredQuote,
    require_signature,
)
from gpu_marketplace.storage.ports import ArtifactPrincipal, AttachmentRef, IntentState


class EscrowIntentConsumer:
    """Create or replay an intent, then reconcile its canonical attachment pin."""

    def __init__(
        self, *, store: EscrowIntentStore, attachments: AttachmentConsumer
    ) -> None:
        self._store = store
        self._attachments = attachments

    def create_intent(
        self,
        *,
        principal: ArtifactPrincipal,
        request_key: str,
        listing_id: UUID,
        requested_gpu_count: int,
        duration_seconds: int,
        attachment_object_id: UUID | None,
    ) -> CreateOutcome:
        """Create/replay for the authenticated Client and pin its attachment.

        The principal is the sole source of ``client_id``. A confirmed rollback
        after commit-unknown permits one idempotent retry with the same key and
        immutable request. An unresolved readback never triggers another write.
        """
        self._require_client(principal)
        request = NewIntent(
            client_id=principal.user_id,
            request_key=request_key,
            listing_id=listing_id,
            requested_gpu_count=requested_gpu_count,
            duration_seconds=duration_seconds,
            attachment_object_id=attachment_object_id,
        )
        outcome = self._create_with_recovery(request)
        if outcome.intent is not None:
            self._ensure_pin(principal=principal, expected=outcome.intent)
        return outcome

    def read_intent(
        self, *, principal: ArtifactPrincipal, intent_id: UUID
    ) -> IntentRecord | None:
        """Read the Client's intent without disclosing its stored quote signature.

        A quote signature is returned only by ``publish_quote``, where the
        store applies its current payer-binding fence. Foreign IDs look absent.
        """
        self._require_client(principal)
        if not isinstance(intent_id, UUID):
            raise TypeError("intent_id")
        record = self._store.read_intent(
            intent_id=intent_id, client_id=principal.user_id
        )
        if record is None:
            return None
        validated = self._validate_record(
            record, client_id=principal.user_id, intent_id=intent_id
        )
        return IntentRecord(
            intent=validated.intent,
            pinned=validated.pinned,
            quote=None,
        )

    def _create_with_recovery(self, request: NewIntent) -> CreateOutcome:
        try:
            outcome = self._store.create_intent(request)
        except CommitOutcomeUnknown:
            record = self._store.read_intent_by_key(
                client_id=request.client_id, request_key=request.request_key
            )
            recovered = self._recovered_outcome(record, request)
            if recovered is not None:
                return recovered

            # The key read serialized behind the in-doubt writer and proved the
            # row absent. Retry once with the same immutable key/request only.
            try:
                outcome = self._store.create_intent(request)
            except CommitOutcomeUnknown:
                record = self._store.read_intent_by_key(
                    client_id=request.client_id, request_key=request.request_key
                )
                recovered = self._recovered_outcome(record, request)
                if recovered is not None:
                    return recovered
                raise IntentStoreUnavailable() from None
        return self._validate_create_outcome(outcome, request)

    def _recovered_outcome(
        self, record: IntentRecord | None, request: NewIntent
    ) -> CreateOutcome | None:
        if record is None:
            return None
        valid = self._validate_record(record, client_id=request.client_id)
        if valid.intent.request != request:
            return CreateOutcome(CreateResult.IDEMPOTENCY_CONFLICT, None)
        return CreateOutcome(CreateResult.REPLAYED, valid.intent)

    def _validate_create_outcome(
        self, outcome: CreateOutcome, request: NewIntent
    ) -> CreateOutcome:
        if not isinstance(outcome, CreateOutcome) or not isinstance(
            outcome.result, CreateResult
        ):
            raise IntentStoreUnavailable()
        if outcome.result in {CreateResult.CREATED, CreateResult.REPLAYED}:
            if (
                not isinstance(outcome.intent, Intent)
                or outcome.intent.request != request
                or not isinstance(outcome.intent.intent_id, UUID)
            ):
                raise IntentStoreUnavailable()
        elif outcome.intent is not None:
            raise IntentStoreUnavailable()
        return outcome

    def _ensure_pin(self, *, principal: ArtifactPrincipal, expected: Intent) -> None:
        record = self._store.read_intent(
            intent_id=expected.intent_id, client_id=principal.user_id
        )
        if record is None:
            raise IntentStoreUnavailable()
        current = self._validate_record(
            record, client_id=principal.user_id, intent_id=expected.intent_id
        )
        if not self._same_intent_identity(current.intent, expected):
            raise IntentStoreUnavailable()

        selected_object_id = expected.request.attachment_object_id
        if (
            selected_object_id is not None
            and current.quote is not None
            and current.pinned is None
        ):
            raise IntentStoreUnavailable()
        if current.pinned is not None:
            if selected_object_id is None:
                raise IntentStoreUnavailable()
            return
        if (
            selected_object_id is None
            or current.intent.state is not IntentState.PENDING
        ):
            return

        source = self._attachments.read_owned_durable_attachment(
            principal=principal, object_id=selected_object_id
        )
        pin = self._attachments.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=expected.intent_id,
            source=source,
            request_key=f"eintent-snapshot:{expected.intent_id}",
        )
        persisted = self._store.read_intent(
            intent_id=expected.intent_id, client_id=principal.user_id
        )
        if persisted is None:
            raise IntentStoreUnavailable()
        persisted = self._validate_record(
            persisted, client_id=principal.user_id, intent_id=expected.intent_id
        )
        if (
            not self._same_intent_identity(persisted.intent, expected)
            or persisted.pinned != pin.ref
        ):
            raise IntentStoreUnavailable()

    @staticmethod
    def _same_intent_identity(actual: Intent, expected: Intent) -> bool:
        """Ignore mutable state while checking all server-owned identity fields."""
        return (
            actual.intent_id == expected.intent_id
            and actual.request == expected.request
            and actual.created_at == expected.created_at
            and actual.admit_by == expected.admit_by
        )

    @staticmethod
    def _require_client(principal: ArtifactPrincipal) -> None:
        if (
            not isinstance(getattr(principal, "user_id", None), UUID)
            or getattr(principal, "role", None) != "CLIENT"
        ):
            raise AttachmentConsumerError(AttachmentConsumerErrorCode.FORBIDDEN)

    @staticmethod
    def _validate_record(
        record: IntentRecord,
        *,
        client_id: UUID,
        intent_id: UUID | None = None,
    ) -> IntentRecord:
        if not isinstance(record, IntentRecord) or not isinstance(
            record.intent, Intent
        ):
            raise IntentStoreUnavailable()
        intent = record.intent
        if (
            not isinstance(intent.intent_id, UUID)
            or not isinstance(intent.request, NewIntent)
            or intent.request.client_id != client_id
            or (intent_id is not None and intent.intent_id != intent_id)
        ):
            raise IntentStoreUnavailable()
        if record.pinned is not None and not isinstance(record.pinned, AttachmentRef):
            raise IntentStoreUnavailable()
        if (
            intent.request.attachment_object_id is None and record.pinned is not None
        ) or (
            intent.request.attachment_object_id is not None
            and record.quote is not None
            and record.pinned is None
        ):
            raise IntentStoreUnavailable()
        if record.quote is not None:
            try:
                quote = record.quote
                if not isinstance(quote, StoredQuote) or not isinstance(
                    quote.terms, QuoteTerms
                ):
                    raise IntentStoreUnavailable()
                require_signature(quote.signature)
                if quote.terms.attachment != record.pinned:
                    raise IntentStoreUnavailable()
            except (AttributeError, ChainValueError, TypeError):
                raise IntentStoreUnavailable() from None
        return record
