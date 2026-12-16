"""Consumer behavior against the proposed typed port and test-only stores.

These tests verify TV5 orchestration only. They do not establish PostgreSQL
serialization, attachment durability, quote signing, funding, or B-ADMIT.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import RLock
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentStoreFailure,
    AttachmentStoreOperation,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.escrow_intents.consumer import EscrowIntentConsumer
from gpu_marketplace.escrow_intents.ports import (
    CommittedQuote,
    CreateOutcome,
    CreateResult,
    Intent,
    IntentRecord,
    IntentStoreUnavailable,
    NewIntent,
    QuoteTerms,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentPin,
    AttachmentRef,
    IntentState,
    ObjectManifest,
)

_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
_CONTENT = b"attachment bytes"
_DIGEST = sha256(_CONTENT).hexdigest()


class MemoryIntentStore:
    """A test double for consumer results, not a persistence implementation."""

    def __init__(self, *, deadline_delta: timedelta = timedelta(minutes=10)) -> None:
        self._lock = RLock()
        self._by_key: dict[tuple[UUID, str], UUID] = {}
        self._records: dict[UUID, IntentRecord] = {}
        self.deadline_delta = deadline_delta
        self.create_calls = 0
        self.read_key_calls = 0
        self.read_calls = 0
        self.unknown_create: str | None = None
        self.readback_unavailable = False
        self.create_unavailable = False
        self.corrupt_persisted_pin = False
        self.publish_calls = 0
        self.admission_calls = 0
        self.release_calls = 0
        self.refund_calls = 0

    def create_intent(self, new: NewIntent) -> CreateOutcome:
        with self._lock:
            self.create_calls += 1
            if self.create_unavailable:
                raise IntentStoreUnavailable()
            unknown = self.unknown_create
            if unknown in {"rollback", "rollback_twice"}:
                self.unknown_create = (
                    "rollback" if unknown == "rollback_twice" else None
                )
                raise CommitOutcomeUnknown()

            key = (new.client_id, new.request_key)
            existing_id = self._by_key.get(key)
            if existing_id is not None:
                existing = self._records[existing_id].intent
                result = (
                    CreateResult.REPLAYED
                    if existing.request == new
                    else CreateResult.IDEMPOTENCY_CONFLICT
                )
                outcome = CreateOutcome(
                    result, existing if result is CreateResult.REPLAYED else None
                )
            else:
                intent = Intent(
                    intent_id=uuid4(),
                    request=new,
                    state=IntentState.PENDING,
                    created_at=_NOW,
                    admit_by=_NOW + self.deadline_delta,
                )
                self._by_key[key] = intent.intent_id
                self._records[intent.intent_id] = IntentRecord(
                    intent=intent, pinned=None, quote=None
                )
                outcome = CreateOutcome(CreateResult.CREATED, intent)

            if unknown == "committed":
                self.unknown_create = None
                raise CommitOutcomeUnknown()
            if unknown == "rollback_twice":
                self.unknown_create = "rollback"
                raise CommitOutcomeUnknown()
            return outcome

    def read_intent(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        with self._lock:
            self.read_calls += 1
            record = self._records.get(intent_id)
            if record is None or record.intent.request.client_id != client_id:
                return None
            return record

    def read_intent_by_key(
        self, *, client_id: UUID, request_key: str
    ) -> IntentRecord | None:
        with self._lock:
            self.read_key_calls += 1
            if self.readback_unavailable:
                raise IntentStoreUnavailable()
            intent_id = self._by_key.get((client_id, request_key))
            return self._records.get(intent_id) if intent_id is not None else None

    def store_pin(self, *, intent_id: UUID, pin: AttachmentPin) -> None:
        with self._lock:
            record = self._records[intent_id]
            ref = (
                replace(pin.ref, content_version="wrong-version")
                if self.corrupt_persisted_pin
                else pin.ref
            )
            self._records[intent_id] = replace(record, pinned=ref)

    def read_by_key(self, *, client_id: UUID, request_key: str) -> IntentRecord | None:
        with self._lock:
            intent_id = self._by_key.get((client_id, request_key))
            return self._records.get(intent_id) if intent_id is not None else None

    def read_by_id(self, *, intent_id: UUID, client_id: UUID) -> IntentRecord | None:
        with self._lock:
            record = self._records.get(intent_id)
            if record is None or record.intent.request.client_id != client_id:
                return None
            return record


class MemoryArtifactStore:
    """Small in-memory ArtifactStore test double for the canonical consumer."""

    def __init__(self, *, intents: MemoryIntentStore) -> None:
        self._lock = RLock()
        self._intents = intents
        self.manifests: dict[UUID, ObjectManifest] = {}
        self.snapshots: dict[
            tuple[UUID, str], tuple[AttachmentRef, ObjectManifest]
        ] = {}
        self.pins: dict[UUID, AttachmentPin] = {}
        self.get_calls = 0
        self.snapshot_calls = 0
        self.find_snapshot_calls = 0
        self.pin_calls = 0
        self.corrupt_returned_pin = False
        self.get_error_code: ArtifactErrorCode | None = None
        self.pin_error_once: ArtifactErrorCode | None = None
        self.snapshot_outcome_unknown = False
        self.delete_source_on_first_find = False

    def add_durable(self, *, owner_id: UUID) -> AttachmentRef:
        ref = AttachmentRef(uuid4(), "durable-v1", _DIGEST, len(_CONTENT))
        self.manifests[ref.object_id] = ObjectManifest(
            ref=ref,
            owner_id=owner_id,
            purpose=ArtifactPurpose.DURABLE_USER,
            state=ArtifactState.AVAILABLE,
            content_type="application/octet-stream",
            created_at=_NOW,
        )
        return ref

    def add_temp_job(self, *, owner_id: UUID) -> AttachmentRef:
        ref = AttachmentRef(uuid4(), "temp-job-v1", _DIGEST, len(_CONTENT))
        self.manifests[ref.object_id] = ObjectManifest(
            ref=ref,
            owner_id=owner_id,
            purpose=ArtifactPurpose.TEMP_JOB,
            state=ArtifactState.AVAILABLE,
            content_type="application/octet-stream",
            created_at=_NOW,
        )
        return ref

    def get_manifest(
        self, *, principal: AuthenticatedPrincipal, object_id: UUID
    ) -> ObjectManifest:
        with self._lock:
            self.get_calls += 1
            if self.get_error_code is not None:
                raise ArtifactError(self.get_error_code)
            manifest = self.manifests.get(object_id)
            if manifest is None or manifest.owner_id != principal.user_id:
                raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
            return manifest

    def snapshot_to_temp(
        self,
        *,
        principal: AuthenticatedPrincipal,
        source: AttachmentRef,
        request_key: str,
    ) -> ObjectManifest:
        with self._lock:
            self.snapshot_calls += 1
            key = (principal.user_id, request_key)
            existing = self.snapshots.get(key)
            if existing is not None:
                old_source, snapshot = existing
                if old_source != source:
                    raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
                return snapshot
            source_manifest = self.manifests.get(source.object_id)
            if (
                source_manifest is None
                or source_manifest.owner_id != principal.user_id
                or source_manifest.ref != source
                or source_manifest.purpose is not ArtifactPurpose.DURABLE_USER
                or source_manifest.state is not ArtifactState.AVAILABLE
            ):
                raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            temp_ref = AttachmentRef(
                object_id=uuid5(NAMESPACE_URL, f"{principal.user_id}:{request_key}"),
                content_version="temp-v1",
                sha256=source.sha256,
                size_bytes=source.size_bytes,
            )
            manifest = ObjectManifest(
                ref=temp_ref,
                owner_id=principal.user_id,
                purpose=ArtifactPurpose.TEMP_JOB,
                state=ArtifactState.AVAILABLE,
                content_type="application/octet-stream",
                created_at=_NOW,
            )
            self.manifests[temp_ref.object_id] = manifest
            self.snapshots[key] = (source, manifest)
            if self.snapshot_outcome_unknown:
                self.snapshot_outcome_unknown = False
                self.manifests.pop(source.object_id, None)
                raise ArtifactError(ArtifactErrorCode.STORAGE_UNAVAILABLE)
            return manifest

    def find_snapshot(
        self,
        *,
        principal: AuthenticatedPrincipal,
        source_object_id: UUID,
        request_key: str,
    ) -> ObjectManifest | None:
        with self._lock:
            self.find_snapshot_calls += 1
            key = (principal.user_id, request_key)
            existing = self.snapshots.get(key)
            if existing is not None:
                source, snapshot = existing
                if source.object_id != source_object_id:
                    raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
                if snapshot.state in {
                    ArtifactState.DELETE_PENDING,
                    ArtifactState.DELETED,
                }:
                    raise ArtifactError(ArtifactErrorCode.OBJECT_NOT_FOUND)
                return snapshot if snapshot.state is ArtifactState.AVAILABLE else None
            if self.delete_source_on_first_find:
                self.delete_source_on_first_find = False
                self.manifests.pop(source_object_id, None)
            return None

    def pin_attachment(
        self,
        *,
        principal: AuthenticatedPrincipal,
        intent_id: UUID,
        ref: AttachmentRef,
    ) -> AttachmentPin:
        with self._lock:
            self.pin_calls += 1
            if self.pin_error_once is not None:
                code = self.pin_error_once
                self.pin_error_once = None
                raise ArtifactError(code)
            existing = self.pins.get(intent_id)
            if existing is not None:
                if existing.ref != ref:
                    raise ArtifactError(ArtifactErrorCode.IDEMPOTENCY_CONFLICT)
                return existing
            record = self._intents.read_by_id(
                intent_id=intent_id, client_id=principal.user_id
            )
            if (
                record is None
                or record.intent.state is not IntentState.PENDING
                or record.intent.admit_by <= _NOW
            ):
                raise ArtifactError(ArtifactErrorCode.INTENT_NOT_PINNABLE)
            manifest = self.manifests.get(ref.object_id)
            if (
                manifest is None
                or manifest.owner_id != principal.user_id
                or manifest.ref != ref
                or manifest.purpose is not ArtifactPurpose.TEMP_JOB
            ):
                raise ArtifactError(ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
            pin = AttachmentPin(intent_id=intent_id, ref=ref)
            self.pins[intent_id] = pin
            self._intents.store_pin(intent_id=intent_id, pin=pin)
            if self.corrupt_returned_pin:
                return replace(pin, ref=replace(ref, content_version="corrupt"))
            return pin


def _principal(
    user_id: UUID | None = None, role: str = "CLIENT"
) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(user_id=user_id or uuid4(), role=role)  # type: ignore[arg-type]


def _service(
    *,
    store: MemoryIntentStore | None = None,
    artifacts: MemoryArtifactStore | None = None,
) -> tuple[EscrowIntentConsumer, MemoryIntentStore, MemoryArtifactStore]:
    intent_store = store or MemoryIntentStore()
    artifact_store = artifacts or MemoryArtifactStore(intents=intent_store)
    return (
        EscrowIntentConsumer(
            store=intent_store,
            attachments=AttachmentConsumer(store=artifact_store),
        ),
        intent_store,
        artifact_store,
    )


def _create(
    consumer: EscrowIntentConsumer,
    principal: AuthenticatedPrincipal,
    *,
    request_key: str = "intent-key-01",
    listing_id: UUID | None = None,
    gpu_count: int = 2,
    duration: int = 300,
    attachment_object_id: UUID | None = None,
) -> CreateOutcome:
    return consumer.create_intent(
        principal=principal,
        request_key=request_key,
        listing_id=listing_id or UUID("00000000-0000-4000-8000-000000000001"),
        requested_gpu_count=gpu_count,
        duration_seconds=duration,
        attachment_object_id=attachment_object_id,
    )


def _committed_quote(*, published: bool = False) -> CommittedQuote:
    return CommittedQuote(
        terms=QuoteTerms(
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
        ),
        committed_at=_NOW,
        published=published,
    )


@pytest.mark.parametrize("published", [False, True])
def test_read_intent_exposes_signature_free_quote_metadata(published: bool) -> None:
    consumer, store, _ = _service()
    client = _principal()
    created = _create(consumer, client)
    assert created.intent is not None
    stored_quote = _committed_quote(published=published)
    with store._lock:
        record = store._records[created.intent.intent_id]
        store._records[created.intent.intent_id] = replace(record, quote=stored_quote)

    public_record = consumer.read_intent(
        principal=client, intent_id=created.intent.intent_id
    )

    assert public_record is not None
    assert public_record.intent == created.intent
    assert public_record.quote == stored_quote
    assert isinstance(public_record.quote, CommittedQuote)
    assert public_record.quote.published is published
    assert not hasattr(public_record.quote, "signature")
    assert (
        store.read_intent(
            intent_id=created.intent.intent_id, client_id=client.user_id
        ).quote
        == stored_quote
    )


@pytest.mark.parametrize(
    "malformed_quote",
    [
        replace(_committed_quote(), terms=object()),
        replace(_committed_quote(), committed_at="not-a-timestamp"),
        replace(_committed_quote(), published="yes"),
    ],
)
def test_malformed_stored_quote_fails_closed(
    malformed_quote: CommittedQuote,
) -> None:
    consumer, store, _ = _service()
    client = _principal()
    created = _create(consumer, client)
    assert created.intent is not None
    with store._lock:
        record = store._records[created.intent.intent_id]
        store._records[created.intent.intent_id] = replace(
            record, quote=malformed_quote
        )

    with pytest.raises(IntentStoreUnavailable):
        consumer.read_intent(principal=client, intent_id=created.intent.intent_id)


def test_create_derives_client_identity_and_scopes_same_key_per_client() -> None:
    consumer, store, _ = _service()
    first_client = _principal()
    second_client = _principal()

    first = _create(consumer, first_client)
    second = _create(consumer, second_client)

    assert first.result is CreateResult.CREATED
    assert second.result is CreateResult.CREATED
    assert first.intent is not None and second.intent is not None
    assert first.intent.request.client_id == first_client.user_id
    assert second.intent.request.client_id == second_client.user_id
    assert first.intent.intent_id != second.intent.intent_id
    assert store.create_calls == 2


@pytest.mark.parametrize(
    "changed",
    [
        {"listing_id": UUID("00000000-0000-4000-8000-000000000002")},
        {"gpu_count": 3},
        {"duration": 301},
    ],
)
def test_exact_replay_preserves_server_identity_and_changed_request_conflicts(
    changed: dict[str, object],
) -> None:
    consumer, store, _ = _service()
    client = _principal()
    first = _create(consumer, client)
    assert first.intent is not None

    replay = _create(consumer, client)
    conflicting = _create(consumer, client, **changed)

    assert replay.result is CreateResult.REPLAYED
    assert replay.intent == first.intent
    assert conflicting.result is CreateResult.IDEMPOTENCY_CONFLICT
    assert conflicting.intent is None
    assert store.read_calls >= 2


def test_nullable_attachment_does_not_query_storage_and_never_admits_job() -> None:
    consumer, store, artifacts = _service()
    client = _principal()

    outcome = _create(consumer, client, attachment_object_id=None)

    assert outcome.result is CreateResult.CREATED
    assert outcome.intent is not None
    record = consumer.read_intent(principal=client, intent_id=outcome.intent.intent_id)
    assert record is not None
    assert record.pinned is None
    assert artifacts.get_calls == artifacts.snapshot_calls == artifacts.pin_calls == 0
    assert store.publish_calls == store.admission_calls == 0
    assert record.intent.state is IntentState.PENDING


def test_attachment_pin_replay_uses_full_immutable_ref_and_stable_snapshot_key() -> (
    None
):
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    first = _create(consumer, client, attachment_object_id=source.object_id)
    replay = _create(consumer, client, attachment_object_id=source.object_id)

    assert first.intent is not None and replay.intent == first.intent
    assert replay.result is CreateResult.REPLAYED
    record = consumer.read_intent(principal=client, intent_id=first.intent.intent_id)
    assert record is not None and record.pinned is not None
    pin = artifacts.pins[first.intent.intent_id]
    assert record.pinned == pin.ref
    assert record.pinned.object_id != source.object_id
    assert record.pinned.content_version == "temp-v1"
    assert record.pinned.sha256 == source.sha256
    assert record.pinned.size_bytes == source.size_bytes
    assert artifacts.snapshot_calls == artifacts.pin_calls == 1


def test_preexisting_temp_job_attachment_is_pinned_without_snapshot() -> None:
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    selected = artifacts.add_temp_job(owner_id=client.user_id)

    created = _create(consumer, client, attachment_object_id=selected.object_id)

    assert created.result is CreateResult.CREATED
    assert created.intent is not None
    record = consumer.read_intent(principal=client, intent_id=created.intent.intent_id)
    assert record is not None and record.pinned == selected
    assert artifacts.find_snapshot_calls == 1
    assert artifacts.snapshot_calls == 0
    assert artifacts.pin_calls == 1


def test_existing_snapshot_is_found_and_pinned_without_reading_deleted_source() -> None:
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)
    intent = store.create_intent(
        NewIntent(
            client.user_id,
            "intent-key-01",
            UUID("00000000-0000-4000-8000-000000000001"),
            2,
            300,
            source.object_id,
        )
    ).intent
    assert intent is not None
    snapshot = artifacts.snapshot_to_temp(
        principal=client,
        source=source,
        request_key=f"eintent-snapshot:{intent.intent_id}",
    )
    del artifacts.manifests[source.object_id]
    prior_snapshot_calls = artifacts.snapshot_calls

    replay = _create(consumer, client, attachment_object_id=source.object_id)

    assert replay.result is CreateResult.REPLAYED
    assert replay.intent == intent
    assert (
        store.read_by_id(intent_id=intent.intent_id, client_id=client.user_id).pinned
        == snapshot.ref
    )
    assert snapshot.ref.object_id != source.object_id
    assert artifacts.find_snapshot_calls == 1
    assert artifacts.get_calls == 0
    assert artifacts.snapshot_calls == prior_snapshot_calls
    assert artifacts.pin_calls == 1


def test_snapshot_source_deleted_after_lookup_gets_one_bounded_recovery_lookup() -> (
    None
):
    consumer, store, artifacts = _service()
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)
    artifacts.delete_source_on_first_find = True

    with pytest.raises(AttachmentStoreFailure) as failure:
        _create(consumer, client, attachment_object_id=source.object_id)

    assert failure.value.operation is AttachmentStoreOperation.GET_MANIFEST
    assert failure.value.code is ArtifactErrorCode.OBJECT_NOT_FOUND
    record = store.read_by_key(client_id=client.user_id, request_key="intent-key-01")
    assert record is not None and record.pinned is None
    assert artifacts.find_snapshot_calls == 2
    assert artifacts.get_calls == 1
    assert artifacts.snapshot_calls == artifacts.pin_calls == 0


def test_wrong_snapshot_source_lineage_fails_before_source_read_or_pin() -> None:
    consumer, store, artifacts = _service()
    client = _principal()
    selected = artifacts.add_durable(owner_id=client.user_id)
    other = artifacts.add_durable(owner_id=client.user_id)
    intent = store.create_intent(
        NewIntent(
            client.user_id,
            "intent-key-01",
            UUID("00000000-0000-4000-8000-000000000001"),
            2,
            300,
            selected.object_id,
        )
    ).intent
    assert intent is not None
    other_snapshot = artifacts.snapshot_to_temp(
        principal=client,
        source=other,
        request_key=f"eintent-snapshot:{intent.intent_id}",
    )
    artifacts.manifests.pop(selected.object_id)

    with pytest.raises(AttachmentStoreFailure) as failure:
        _create(consumer, client, attachment_object_id=selected.object_id)

    assert failure.value.operation is AttachmentStoreOperation.FIND_SNAPSHOT
    assert failure.value.code is ArtifactErrorCode.IDEMPOTENCY_CONFLICT
    assert other_snapshot.ref.object_id != selected.object_id
    assert artifacts.get_calls == artifacts.pin_calls == 0
    assert artifacts.snapshot_calls == 1
    assert (
        store.read_by_id(intent_id=intent.intent_id, client_id=client.user_id).pinned
        is None
    )


def test_unknown_snapshot_commit_is_recovered_without_duplicate_copy() -> None:
    consumer, store, artifacts = _service()
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)
    artifacts.snapshot_outcome_unknown = True

    result = _create(consumer, client, attachment_object_id=source.object_id)

    assert result.result is CreateResult.CREATED
    assert result.intent is not None
    pinned = store.read_by_id(
        intent_id=result.intent.intent_id, client_id=client.user_id
    ).pinned
    assert pinned is not None and pinned.object_id != source.object_id
    assert pinned.sha256 == source.sha256 and pinned.size_bytes == source.size_bytes
    assert artifacts.find_snapshot_calls == 2
    assert artifacts.get_calls == 1
    assert artifacts.snapshot_calls == artifacts.pin_calls == 1


def test_snapshot_pin_failure_then_source_deletion_replays_same_full_ref() -> None:
    consumer, store, artifacts = _service()
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)
    artifacts.pin_error_once = ArtifactErrorCode.STORAGE_UNAVAILABLE

    with pytest.raises(AttachmentStoreFailure):
        _create(consumer, client, attachment_object_id=source.object_id)
    snapshot = artifacts.snapshots[
        (
            client.user_id,
            f"eintent-snapshot:{store.read_by_key(client_id=client.user_id, request_key='intent-key-01').intent.intent_id}",
        )
    ][1]
    artifacts.manifests.pop(source.object_id)

    replay = _create(consumer, client, attachment_object_id=source.object_id)

    assert replay.result is CreateResult.REPLAYED
    record = store.read_by_id(
        intent_id=replay.intent.intent_id, client_id=client.user_id
    )
    assert record.pinned == snapshot.ref
    assert record.pinned.object_id != source.object_id
    assert artifacts.get_calls == 1
    assert artifacts.find_snapshot_calls == 2
    assert artifacts.snapshot_calls == 1
    assert artifacts.pin_calls == 2


def test_changed_selected_attachment_object_id_conflicts_without_second_pin() -> None:
    consumer, store, artifacts = _service()
    client = _principal()
    selected = artifacts.add_durable(owner_id=client.user_id)
    replacement = artifacts.add_durable(owner_id=client.user_id)

    created = _create(consumer, client, attachment_object_id=selected.object_id)
    changed = _create(consumer, client, attachment_object_id=replacement.object_id)

    assert created.result is CreateResult.CREATED
    assert changed.result is CreateResult.IDEMPOTENCY_CONFLICT
    assert changed.intent is None
    assert artifacts.snapshot_calls == artifacts.pin_calls == 1
    assert store.create_calls == 2


def test_cross_client_read_is_indistinguishable_from_absent_intent() -> None:
    consumer, _, _ = _service()
    owner = _principal()
    foreign = _principal()
    created = _create(consumer, owner)
    assert created.intent is not None

    assert (
        consumer.read_intent(principal=foreign, intent_id=created.intent.intent_id)
        is None
    )


def test_non_client_cannot_create_intent_or_reach_store() -> None:
    consumer, store, artifacts = _service()

    with pytest.raises(AttachmentConsumerError):
        _create(consumer, _principal(role="WORKER"))

    assert store.create_calls == 0
    assert artifacts.get_calls == artifacts.snapshot_calls == artifacts.pin_calls == 0


def test_intent_provider_unavailable_fails_closed_before_attachment_io() -> None:
    store = MemoryIntentStore()
    store.create_unavailable = True
    consumer, _, artifacts = _service(store=store)

    with pytest.raises(IntentStoreUnavailable):
        _create(consumer, _principal())

    assert store.create_calls == 1
    assert artifacts.get_calls == artifacts.snapshot_calls == artifacts.pin_calls == 0


def test_attachment_provider_unavailable_leaves_intent_pending_without_admission() -> (
    None
):
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)
    artifacts.get_error_code = ArtifactErrorCode.STORAGE_UNAVAILABLE

    with pytest.raises(AttachmentStoreFailure) as failure:
        _create(consumer, client, attachment_object_id=source.object_id)

    assert failure.value.operation is AttachmentStoreOperation.GET_MANIFEST
    record = store.read_by_key(client_id=client.user_id, request_key="intent-key-01")
    assert record is not None and record.intent.state is IntentState.PENDING
    assert record.pinned is None
    assert artifacts.snapshot_calls == artifacts.pin_calls == 0
    assert store.publish_calls == store.admission_calls == 0


def test_commit_unknown_with_committed_readback_replays_without_second_create() -> None:
    store = MemoryIntentStore()
    store.unknown_create = "committed"
    consumer, _, artifacts = _service(store=store)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    result = _create(consumer, client, attachment_object_id=source.object_id)

    assert result.result is CreateResult.REPLAYED
    assert result.intent is not None
    assert store.create_calls == 1
    assert store.read_key_calls == 1
    assert (
        store.read_by_key(client_id=client.user_id, request_key="intent-key-01")
        is not None
    )
    assert artifacts.pin_calls == 1


def test_commit_unknown_absent_readback_proves_rollback_before_one_same_key_retry() -> (
    None
):
    store = MemoryIntentStore()
    store.unknown_create = "rollback"
    consumer, _, _ = _service(store=store)
    client = _principal()

    result = _create(consumer, client)

    assert result.result is CreateResult.CREATED
    assert result.intent is not None
    assert store.create_calls == 2
    assert store.read_key_calls == 1


def test_unavailable_commit_unknown_readback_fails_closed_without_retry() -> None:
    store = MemoryIntentStore()
    store.unknown_create = "committed"
    store.readback_unavailable = True
    consumer, _, artifacts = _service(store=store)

    with pytest.raises(IntentStoreUnavailable):
        _create(consumer, _principal())

    assert store.create_calls == 1
    assert store.read_key_calls == 1
    assert artifacts.snapshot_calls == artifacts.pin_calls == 0


def test_repeated_unknown_commit_after_proven_rollback_returns_unavailable() -> None:
    store = MemoryIntentStore()
    store.unknown_create = "rollback_twice"
    consumer, _, artifacts = _service(store=store)

    with pytest.raises(IntentStoreUnavailable):
        _create(consumer, _principal())

    assert store.create_calls == 2
    assert store.read_key_calls == 2
    assert artifacts.snapshot_calls == artifacts.pin_calls == 0


def test_expired_pending_intent_does_not_release_pin_or_refund() -> None:
    store = MemoryIntentStore(deadline_delta=timedelta(seconds=-1))
    consumer, _, artifacts = _service(store=store)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    with pytest.raises(AttachmentStoreFailure) as failure:
        _create(consumer, client, attachment_object_id=source.object_id)

    assert failure.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    record = store.read_by_key(client_id=client.user_id, request_key="intent-key-01")
    assert record is not None
    assert record.intent.state is IntentState.PENDING
    assert record.pinned is None
    assert store.release_calls == store.refund_calls == store.admission_calls == 0
    assert store.publish_calls == 0


def test_mismatched_pin_identity_is_not_accepted_as_durable_readback() -> None:
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    artifacts.corrupt_returned_pin = True
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    with pytest.raises(AttachmentConsumerError):
        _create(consumer, client, attachment_object_id=source.object_id)


def test_persisted_pin_must_equal_full_ref_returned_by_attachment_consumer() -> None:
    store = MemoryIntentStore()
    store.corrupt_persisted_pin = True
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    with pytest.raises(IntentStoreUnavailable):
        _create(consumer, client, attachment_object_id=source.object_id)

    assert artifacts.pin_calls == 1


def test_concurrent_same_client_create_replays_one_intent_and_one_snapshot() -> None:
    store = MemoryIntentStore()
    artifacts = MemoryArtifactStore(intents=store)
    consumer, _, _ = _service(store=store, artifacts=artifacts)
    client = _principal()
    source = artifacts.add_durable(owner_id=client.user_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: _create(
                    consumer, client, attachment_object_id=source.object_id
                ),
                range(2),
            )
        )

    assert {item.result for item in results} == {
        CreateResult.CREATED,
        CreateResult.REPLAYED,
    }
    assert results[0].intent == results[1].intent
    assert store.create_calls == 2
    assert len(artifacts.snapshots) == len(artifacts.pins) == 1
    assert store.publish_calls == store.admission_calls == 0
