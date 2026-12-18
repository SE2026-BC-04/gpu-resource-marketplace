"""Focused unit regressions for TV5's quote commit/sign/publish recovery."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier, RLock, get_ident
from uuid import UUID

import pytest
from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.escrow_intents import quote_consumer as quote_consumer_module
from gpu_marketplace.escrow_intents.ports import (
    CommitQuoteOutcome,
    CommittedQuote,
    CreateOutcome,
    CreateResult,
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
    PublishOutcome,
    QuoteResult,
    QuoteTerms,
    SignedQuote,
)
from gpu_marketplace.escrow_intents.quote_consumer import (
    QuoteConsumer,
    QuoteConsumerContractViolation,
    QuoteSigningUnavailable,
)
from gpu_marketplace.escrow_intents.quote_fingerprint import quote_request_sha256
from gpu_marketplace.escrow_intents.quote_terms_policy import (
    QuoteDeploymentPins,
    QuoteTermsRefusal,
    ScopedCurrentBinding,
    TrustedListingQuoteSnapshot,
    TrustedProviderQuoteSnapshot,
    TrustedQuotePreparationSnapshot,
)
from gpu_marketplace.pricing.listing_quote_policy import ListingQuoteFacts
from gpu_marketplace.storage.ports import AttachmentRef, IntentState

CLIENT = UUID("11111111-1111-4111-8111-111111111111")
OTHER_CLIENT = UUID("12121212-1212-4121-8121-121212121212")
LISTING = UUID("22222222-2222-4222-8222-222222222222")
WORKER = UUID("33333333-3333-4333-8333-333333333333")
WORKER_ACCOUNT = UUID("88888888-8888-4888-8888-888888888888")
INTENT = UUID("44444444-4444-4444-8444-444444444444")
SOURCE = UUID("55555555-5555-4555-8555-555555555555")
PIN = UUID("66666666-6666-4666-8666-666666666666")
NOW = datetime(2026, 12, 16, tzinfo=UTC)


def context(
    *,
    attachment: bool = False,
    escrow_byte: int = 0x66,
    expires_at: int = 1_800_000_000,
):
    registry = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)
    escrow = DeploymentKey(31337, b"\x12" * 20, b"\x22" * 32)
    record = IntentRecord(
        intent=Intent(
            intent_id=INTENT,
            request=NewIntent(
                CLIENT, "quote-key-1", LISTING, 2, 60, SOURCE if attachment else None
            ),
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
    worker_binding = ScopedCurrentBinding(
        WORKER_ACCOUNT,
        31337,
        CurrentBinding(UUID("99999999-9999-4999-8999-999999999999"), b"\x44" * 20, 4),
    )
    provider = TrustedProviderQuoteSnapshot(
        WORKER,
        registry,
        b"\x33" * 32,
        5,
        b"\x44" * 20,
        True,
        worker_binding.binding.binding_id,
        worker_binding.binding.version,
        worker_binding,
    )
    payer_binding = ScopedCurrentBinding(
        CLIENT,
        31337,
        CurrentBinding(UUID("77777777-7777-4777-8777-777777777777"), b"\x55" * 20, 6),
    )
    return {
        "intent_id": INTENT,
        "authenticated_client_id": CLIENT,
        "snapshot": TrustedQuotePreparationSnapshot(listing, provider),
        "payer_binding": payer_binding,
        "pins": QuoteDeploymentPins(registry, escrow),
        "token_supply_cap_base_units": "1000000",
        "escrow_id": bytes([escrow_byte]) * 32,
        "expires_at": expires_at,
        "record": record,
    }


def candidate(values: dict[str, object]) -> QuoteTerms:
    from gpu_marketplace.escrow_intents.quote_terms_policy import prepare_quote_terms

    return prepare_quote_terms(
        record=values["record"],
        authenticated_client_id=values["authenticated_client_id"],
        snapshot=values["snapshot"],
        payer_binding=values["payer_binding"],
        pins=values["pins"],
        token_supply_cap_base_units=values["token_supply_cap_base_units"],
        escrow_id=values["escrow_id"],
        expires_at=values["expires_at"],
    )


def published_record(
    values: dict[str, object], *, published: bool, signature: bytes = b"\x07" * 65
):
    terms = candidate(values)
    committed = CommittedQuote(terms, NOW, published)
    values["record"] = replace(values["record"], quote=committed)
    store = FakeQuoteStore(values["record"])
    if published:
        store.signature = signature
    return terms, store


class FakeSigner:
    def __init__(self) -> None:
        self.calls: list[QuoteTerms] = []
        self.failure: Exception | None = None
        self.lock = RLock()

    def sign(self, terms: QuoteTerms) -> bytes:
        with self.lock:
            self.calls.append(terms)
        if self.failure is not None:
            raise self.failure
        return terms.escrow_id + terms.escrow_id + b"\x1b"


class FakeQuoteStore:
    """Thread-safe test store that models only the accepted quote port contract."""

    def __init__(self, record: IntentRecord) -> None:
        self.record = record
        self.signature: bytes | None = None
        self.commit_calls = 0
        self.publish_calls = 0
        self.release_calls = 0
        self.read_calls = 0
        self.commit_unknown_before = 0
        self.commit_unknown_after = 0
        self.publish_unknown_before = 0
        self.publish_unknown_after = 0
        self.release_unknown_after = 0
        self.commit_refusal: QuoteResult | None = None
        self.publish_refusal: QuoteResult | None = None
        self.release_refusal: QuoteResult | None = None
        self.raise_store_unavailable_on_publish = False
        self.first_read_barrier: Barrier | None = None
        self._first_read_threads: set[int] = set()
        self._lock = RLock()

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        thread_id = get_ident()
        should_wait = False
        with self._lock:
            self.read_calls += 1
            snapshot = self.record
            if thread_id not in self._first_read_threads:
                self._first_read_threads.add(thread_id)
                should_wait = True
        if should_wait and self.first_read_barrier is not None:
            self.first_read_barrier.wait(timeout=3)
        if (
            snapshot.intent.intent_id != intent_id
            or snapshot.intent.request.client_id != client_id
        ):
            return None
        return snapshot

    def read_intent_by_key(
        self, *, client_id: UUID, request_key: str
    ) -> IntentRecord | None:
        if (
            self.record.intent.request.client_id != client_id
            or self.record.intent.request.request_key != request_key
        ):
            return None
        return self.record

    def create_intent(self, new: NewIntent) -> CreateOutcome:
        return CreateOutcome(CreateResult.REPLAYED, self.record.intent)

    def commit_quote(
        self, *, intent_id: UUID, client_id: UUID, terms: QuoteTerms
    ) -> CommitQuoteOutcome:
        with self._lock:
            self.commit_calls += 1
            if self.commit_unknown_before:
                self.commit_unknown_before -= 1
                raise CommitOutcomeUnknown
            if self.commit_refusal is not None:
                return CommitQuoteOutcome(self.commit_refusal, None)
            if (
                self.record.intent.intent_id != intent_id
                or self.record.intent.request.client_id != client_id
            ):
                return CommitQuoteOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            if self.record.quote is not None:
                if self.record.quote.terms == terms:
                    return CommitQuoteOutcome(
                        QuoteResult.ALREADY_COMMITTED, self.record.quote
                    )
                return CommitQuoteOutcome(QuoteResult.QUOTE_CONFLICT, None)
            self.record = replace(self.record, quote=CommittedQuote(terms, NOW, False))
            committed = self.record.quote
            if self.commit_unknown_after:
                self.commit_unknown_after -= 1
                raise CommitOutcomeUnknown
            return CommitQuoteOutcome(QuoteResult.COMMITTED, committed)

    def publish_quote(
        self, *, intent_id: UUID, client_id: UUID, signature: bytes
    ) -> PublishOutcome:
        with self._lock:
            self.publish_calls += 1
            if self.raise_store_unavailable_on_publish:
                raise IntentStoreUnavailable
            if self.publish_refusal is not None:
                return PublishOutcome(self.publish_refusal, None)
            if (
                self.record.intent.intent_id != intent_id
                or self.record.intent.request.client_id != client_id
            ):
                return PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            if self.record.quote is None:
                return PublishOutcome(QuoteResult.NOT_COMMITTED, None)
            if self.record.quote.published:
                return PublishOutcome(
                    QuoteResult.ALREADY_PUBLISHED,
                    SignedQuote(
                        self.record.quote.terms, self.signature or b"", NOW, NOW
                    ),
                )
            if self.publish_unknown_before:
                self.publish_unknown_before -= 1
                raise CommitOutcomeUnknown
            self.signature = signature
            self.record = replace(
                self.record, quote=replace(self.record.quote, published=True)
            )
            signed = SignedQuote(self.record.quote.terms, signature, NOW, NOW)
            if self.publish_unknown_after:
                self.publish_unknown_after -= 1
                raise CommitOutcomeUnknown
            return PublishOutcome(QuoteResult.PUBLISHED, signed)

    def release_quote(self, *, intent_id: UUID, client_id: UUID) -> PublishOutcome:
        with self._lock:
            self.release_calls += 1
            if self.release_refusal is not None:
                return PublishOutcome(self.release_refusal, None)
            if (
                self.record.intent.intent_id != intent_id
                or self.record.intent.request.client_id != client_id
            ):
                return PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)
            if self.record.quote is None:
                return PublishOutcome(QuoteResult.NOT_COMMITTED, None)
            if not self.record.quote.published:
                return PublishOutcome(QuoteResult.NOT_PUBLISHED, None)
            if self.release_unknown_after:
                self.release_unknown_after -= 1
                raise CommitOutcomeUnknown
            return PublishOutcome(
                QuoteResult.ALREADY_PUBLISHED,
                SignedQuote(self.record.quote.terms, self.signature or b"", NOW, NOW),
            )


def make_consumer(
    store: FakeQuoteStore, signer: FakeSigner | None = None
) -> tuple[QuoteConsumer, FakeSigner]:
    actual_signer = signer or FakeSigner()
    return QuoteConsumer(store=store, signer=actual_signer), actual_signer


def test_normal_commit_sign_publish_uses_only_stored_terms():
    values = context()
    store = FakeQuoteStore(values["record"])
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.PUBLISHED
    assert result.quote is not None
    assert result.quote.terms == store.record.quote.terms
    assert signer.calls == [result.quote.terms]
    assert store.commit_calls == store.publish_calls == 1
    assert not hasattr(
        store.read_intent(intent_id=INTENT, client_id=CLIENT).quote, "signature"
    )


def test_foreign_client_cannot_read_commit_or_receive_signature():
    values = context()
    store = FakeQuoteStore(values["record"])
    consumer, signer = make_consumer(store)
    result = consumer.publish_for_intent(
        **{
            **{
                key: value
                for key, value in values.items()
                if key not in {"record", "authenticated_client_id"}
            },
            "authenticated_client_id": OTHER_CLIENT,
        }
    )

    assert result == PublishOutcome(QuoteResult.INTENT_NOT_FOUND, None)
    assert store.commit_calls == store.publish_calls == store.release_calls == 0
    assert signer.calls == []


def test_published_replay_releases_stored_signature_without_mapper_or_resigning(
    monkeypatch,
):
    values = context()
    terms, store = published_record(values, published=True)
    consumer, signer = make_consumer(store)

    def unexpected_mapper(**_kwargs):
        raise AssertionError("committed quote must not be recomputed")

    monkeypatch.setattr(
        "gpu_marketplace.escrow_intents.quote_consumer.prepare_quote_terms",
        unexpected_mapper,
    )
    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.ALREADY_PUBLISHED
    assert result.quote is not None and result.quote.terms == terms
    assert result.quote.signature == store.signature
    assert store.commit_calls == store.publish_calls == 0
    assert store.release_calls == 1
    assert signer.calls == []


def test_committed_unpublished_replay_uses_exact_stored_terms_without_repricing(
    monkeypatch,
):
    values = context()
    terms, store = published_record(values, published=False)
    values["escrow_id"] = b"\x99" * 32
    values["expires_at"] = 1_900_000_000
    consumer, signer = make_consumer(store)

    def unexpected_mapper(**_kwargs):
        raise AssertionError("stored terms are the only replay identity")

    monkeypatch.setattr(
        "gpu_marketplace.escrow_intents.quote_consumer.prepare_quote_terms",
        unexpected_mapper,
    )
    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.PUBLISHED
    assert result.quote is not None and result.quote.terms == terms
    assert signer.calls == [terms]
    assert store.commit_calls == 0


def test_ambiguous_committed_write_recovers_authoritative_terms_without_second_commit():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.commit_unknown_after = 1
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.PUBLISHED
    assert result.quote is not None
    assert store.commit_calls == 1
    assert signer.calls == [store.record.quote.terms]


def test_ambiguous_rolled_back_commit_retries_same_candidate_after_absent_readback():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.commit_unknown_before = 1
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.PUBLISHED
    assert store.commit_calls == 2
    assert len(signer.calls) == 1
    assert store.record.quote.terms.request_sha256 == quote_request_sha256(
        intent_id=INTENT,
        request=store.record.intent.request,
        terms=store.record.quote.terms,
    )


def test_unresolved_commit_stays_unknown_and_never_signs():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.commit_unknown_before = 2
    consumer, signer = make_consumer(store)

    with pytest.raises(CommitOutcomeUnknown):
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert store.record.quote is None
    assert signer.calls == []


def test_commit_deadline_refusal_never_signs_or_returns_signature():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.commit_refusal = QuoteResult.DEADLINE_PASSED
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(QuoteResult.DEADLINE_PASSED, None)
    assert signer.calls == []
    assert store.signature is None


def test_commit_provider_stale_refusal_never_signs_or_returns_signature():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.commit_refusal = QuoteResult.PROVIDER_STALE
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(QuoteResult.PROVIDER_STALE, None)
    assert signer.calls == []
    assert store.signature is None


@pytest.mark.parametrize(
    ("reason", "result"),
    [
        ("INTENT_NOT_FOUND", QuoteResult.INTENT_NOT_FOUND),
        ("LISTING_CHANGED", QuoteResult.LISTING_CHANGED),
        ("LISTING_UNAVAILABLE", QuoteResult.LISTING_UNAVAILABLE),
        ("PAYER_BINDING_STALE", QuoteResult.PAYER_BINDING_STALE),
        ("PIN_MISMATCH", QuoteResult.PIN_MISMATCH),
        ("PROVIDER_STALE", QuoteResult.PROVIDER_STALE),
    ],
)
def test_mapper_refusal_with_store_result_uses_same_outcome_shape(
    monkeypatch, reason, result
):
    values = context()
    store = FakeQuoteStore(values["record"])
    consumer, signer = make_consumer(store)

    def refuse(**_kwargs):
        raise QuoteTermsRefusal(reason)

    monkeypatch.setattr(quote_consumer_module, "prepare_quote_terms", refuse)
    outcome = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert outcome == PublishOutcome(result, None)
    assert store.commit_calls == 0
    assert signer.calls == []
    assert store.signature is None


@pytest.mark.parametrize("reason", ["DEPENDENCY_UNAVAILABLE", "VALIDATION_ERROR"])
def test_mapper_refusal_without_store_result_remains_fail_closed(monkeypatch, reason):
    values = context()
    store = FakeQuoteStore(values["record"])
    consumer, signer = make_consumer(store)

    def refuse(**_kwargs):
        raise QuoteTermsRefusal(reason)

    monkeypatch.setattr(quote_consumer_module, "prepare_quote_terms", refuse)

    with pytest.raises(QuoteTermsRefusal, match=reason):
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert store.commit_calls == 0
    assert signer.calls == []
    assert store.signature is None


def test_stale_provider_snapshot_returns_canonical_refusal_before_commit_or_signing():
    values = context()
    values["snapshot"] = replace(values["snapshot"], provider=None)
    store = FakeQuoteStore(values["record"])
    consumer, signer = make_consumer(store)

    outcome = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert outcome == PublishOutcome(QuoteResult.PROVIDER_STALE, None)
    assert store.commit_calls == 0
    assert signer.calls == []
    assert store.publish_calls == 0


def test_stale_payer_fence_returns_no_signature():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.publish_refusal = QuoteResult.PAYER_BINDING_STALE
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(QuoteResult.PAYER_BINDING_STALE, None)
    assert len(signer.calls) == 1
    assert store.signature is None


@pytest.mark.parametrize(
    "refusal",
    [
        QuoteResult.LISTING_CHANGED,
        QuoteResult.LISTING_UNAVAILABLE,
        QuoteResult.NOT_PENDING,
        QuoteResult.DEADLINE_PASSED,
        QuoteResult.PIN_MISMATCH,
    ],
)
def test_fenced_publication_refusals_never_disclose_the_signature(refusal):
    values = context()
    store = FakeQuoteStore(values["record"])
    store.publish_refusal = refusal
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(refusal, None)
    assert store.record.quote is not None and not store.record.quote.published
    assert len(signer.calls) == 1
    assert signer.calls[0] == store.record.quote.terms
    assert store.signature is None


def test_stale_release_fence_does_not_resign_or_return_readback_signature():
    values = context()
    _, store = published_record(values, published=True)
    store.release_refusal = QuoteResult.PAYER_BINDING_STALE
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(QuoteResult.PAYER_BINDING_STALE, None)
    assert signer.calls == []
    assert store.release_calls == 1


def test_expired_published_quote_is_not_disclosed_on_replay():
    values = context()
    _, store = published_record(values, published=True)
    store.release_refusal = QuoteResult.DEADLINE_PASSED
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result == PublishOutcome(QuoteResult.DEADLINE_PASSED, None)
    assert signer.calls == []
    assert store.release_calls == 1


def test_ambiguous_publication_readback_recovers_only_via_fenced_release():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.publish_unknown_after = 1
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.ALREADY_PUBLISHED
    assert result.quote is not None and result.quote.signature == store.signature
    assert store.publish_calls == 1
    assert store.release_calls == 1
    assert signer.calls == [store.record.quote.terms]


def test_ambiguous_rolled_back_publication_reuses_same_signature_once():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.publish_unknown_before = 1
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.PUBLISHED
    assert store.publish_calls == 2
    assert len(signer.calls) == 1
    assert store.signature == result.quote.signature


def test_ambiguous_release_readback_retries_release_without_reading_signature():
    values = context()
    _, store = published_record(values, published=True)
    store.release_unknown_after = 1
    consumer, signer = make_consumer(store)

    result = consumer.publish_for_intent(
        **{key: value for key, value in values.items() if key != "record"}
    )

    assert result.result is QuoteResult.ALREADY_PUBLISHED
    assert result.quote is not None and result.quote.signature == store.signature
    assert store.release_calls == 2
    assert store.publish_calls == 0
    assert signer.calls == []


def test_signer_failure_is_redacted_and_leaves_committed_quote_unpublished():
    values = context()
    store = FakeQuoteStore(values["record"])
    signer = FakeSigner()
    signer.failure = ValueError("sensitive signer key diagnostic")
    consumer, _ = make_consumer(store, signer)

    with pytest.raises(QuoteSigningUnavailable) as exc:
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert "sensitive" not in str(exc.value)
    assert exc.value.__cause__ is None
    assert store.record.quote is not None and not store.record.quote.published
    assert store.signature is None
    assert store.publish_calls == 0


def test_store_unavailable_during_publication_does_not_return_signature():
    values = context()
    store = FakeQuoteStore(values["record"])
    store.raise_store_unavailable_on_publish = True
    consumer, _ = make_consumer(store)

    with pytest.raises(IntentStoreUnavailable):
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert store.record.quote is not None and not store.record.quote.published
    assert store.signature is None


def test_full_pin_identity_mismatch_in_stored_terms_fails_closed():
    values = context(attachment=True)
    terms = candidate(values)
    wrong_ref = AttachmentRef(
        UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"), "v2", "cd" * 32, 12
    )
    terms = replace(terms, attachment=wrong_ref, request_sha256=b"\x00" * 32)
    terms = replace(
        terms,
        request_sha256=quote_request_sha256(
            intent_id=INTENT,
            request=values["record"].intent.request,
            terms=terms,
        ),
    )
    record = replace(values["record"], quote=CommittedQuote(terms, NOW, False))
    store = FakeQuoteStore(record)
    consumer, signer = make_consumer(store)

    with pytest.raises(QuoteConsumerContractViolation):
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert signer.calls == []
    assert store.publish_calls == 0


def test_changed_immutable_request_cannot_replay_stored_fingerprint():
    values = context()
    terms, store = published_record(values, published=False)
    changed_request = replace(store.record.intent.request, duration_seconds=61)
    changed_intent = replace(store.record.intent, request=changed_request)
    store.record = replace(store.record, intent=changed_intent)
    consumer, signer = make_consumer(store)

    with pytest.raises(QuoteConsumerContractViolation):
        consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    assert terms == store.record.quote.terms
    assert terms.request_sha256 != quote_request_sha256(
        intent_id=INTENT,
        request=changed_request,
        terms=terms,
    )
    assert signer.calls == []
    assert store.publish_calls == 0


def test_concurrent_first_publication_converges_on_one_stored_quote():
    values_a = context(escrow_byte=0x61)
    values_b = context(escrow_byte=0x62, expires_at=1_800_000_001)
    store = FakeQuoteStore(values_a["record"])
    store.first_read_barrier = Barrier(2)
    consumer, signer = make_consumer(store)

    def call(values):
        return consumer.publish_for_intent(
            **{key: value for key, value in values.items() if key != "record"}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(call, values_a), pool.submit(call, values_b)]
        results = [future.result(timeout=5) for future in futures]

    assert all(
        result.result in {QuoteResult.PUBLISHED, QuoteResult.ALREADY_PUBLISHED}
        for result in results
    )
    assert all(result.quote is not None for result in results)
    assert results[0].quote.terms == results[1].quote.terms
    assert results[0].quote.signature == results[1].quote.signature
    assert store.record.quote.terms in signer.calls
    assert store.commit_calls == 2
