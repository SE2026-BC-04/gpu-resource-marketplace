"""TV5 consumer composition with #273's PostgreSQL and SeaweedFS providers.

The provider implementation is intentionally not vendored into this PR. The
module skips on main until ``repositories.escrow_intents`` lands in #273. Once
available, PostgreSQL fixtures are reused from the provider suite and object
bytes use the configured disposable SeaweedFS bucket; these are consumer to
provider regressions, not replacements for TV2's adapter tests.
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

pytest.importorskip(
    "gpu_marketplace.repositories.escrow_intents",
    reason="NOT_RUN: native consumer/provider regression requires pending PR #273",
)

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentStoreFailure,
    AttachmentStoreOperation,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown
from gpu_marketplace.escrow_intents.consumer import EscrowIntentConsumer
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from gpu_marketplace.storage.ports import (
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    IntentState,
    ReserveUpload,
)
from gpu_marketplace.storage.s3_store import S3ObjectStore
from sqlalchemy import text
from test_escrow_intent_store_postgres import (
    database,
    logins,
    market,
    owner,
    publish,
    storage,
    store,
    terms,
    unit,
)
from test_escrow_intent_store_postgres import (
    new_intent as provider_new_intent,
)
from test_schema_constraints import add_user
from test_storage_artifact_store_postgres import real_backend

_CONTENT = b"tv5-e-intent-native-attachment\n"
_SHA256 = hashlib.sha256(_CONTENT).hexdigest()


@pytest.fixture
def provider_fixtures(request) -> SimpleNamespace:
    """Use only TV2's published native fixture entry points; do not duplicate setup."""
    return SimpleNamespace(
        database=request.getfixturevalue(database.__name__),
        market=request.getfixturevalue(market.__name__),
        store=request.getfixturevalue(store.__name__),
        storage=request.getfixturevalue(storage.__name__),
        unit=request.getfixturevalue(unit.__name__),
        owner=request.getfixturevalue(owner.__name__),
        logins=request.getfixturevalue(logins.__name__),
    )


@pytest.fixture
def seaweedfs_artifact_store(provider_fixtures) -> S3ArtifactStore:
    """Use the provider's disposable SeaweedFS configuration and real S3 store."""
    client, bucket = real_backend()
    return S3ArtifactStore(provider_fixtures.storage, S3ObjectStore(client, bucket))


def _principal(client_id: UUID) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(user_id=client_id, role="CLIENT")


def _consumer(intent_store, artifact_store) -> EscrowIntentConsumer:
    return EscrowIntentConsumer(
        store=intent_store,
        attachments=AttachmentConsumer(store=artifact_store),
    )


def _upload(
    artifact_store: S3ArtifactStore,
    principal: AuthenticatedPrincipal,
    *,
    purpose: ArtifactPurpose,
    request_key: str,
):
    request = ReserveUpload(
        purpose=purpose,
        size_bytes=len(_CONTENT),
        sha256=_SHA256,
        content_type="text/plain",
        request_key=request_key,
    )
    reservation = artifact_store.reserve_upload(principal=principal, request=request)
    artifact_store.upload(
        principal=principal,
        reservation_id=reservation.reservation_id,
        chunks=(_CONTENT,),
    )
    return artifact_store.finalize_upload(
        principal=principal,
        reservation_id=reservation.reservation_id,
    )


def _count(database, query: str, **parameters: object) -> int:
    with database.connect() as connection:
        return int(connection.execute(text(query), parameters).scalar_one())


def test_authenticated_client_owns_exact_replay_and_conflict(
    provider_fixtures,
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    with providers.database.begin() as connection:
        other_client_id = UUID(add_user(connection, "CLIENT"))
    client = _principal(client_id)
    other_client = _principal(other_client_id)
    consumer = _consumer(providers.store, providers.storage)
    request = {
        "request_key": "tv5-native-owner-key",
        "listing_id": listing_id,
        "requested_gpu_count": 1,
        "duration_seconds": 60,
        "attachment_object_id": None,
    }

    created = consumer.create_intent(principal=client, **request)
    replay = consumer.create_intent(principal=client, **request)
    changed = consumer.create_intent(
        principal=client, **{**request, "duration_seconds": 61}
    )

    assert created.result.value == "CREATED"
    assert created.intent is not None
    assert replay.result.value == "REPLAYED" and replay.intent == created.intent
    assert changed.result.value == "IDEMPOTENCY_CONFLICT" and changed.intent is None
    assert (
        consumer.read_intent(principal=other_client, intent_id=created.intent.intent_id)
        is None
    )

    other = consumer.create_intent(principal=other_client, **request)
    assert other.result.value == "CREATED" and other.intent is not None
    assert other.intent.intent_id != created.intent.intent_id
    assert other.intent.request.client_id == other_client_id


def test_existing_temp_job_is_pinned_by_full_ref_without_snapshot(
    provider_fixtures, seaweedfs_artifact_store
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    principal = _principal(client_id)
    selected = _upload(
        seaweedfs_artifact_store,
        principal,
        purpose=ArtifactPurpose.TEMP_JOB,
        request_key=f"tv5-temp-upload-{uuid4()}",
    )
    consumer = _consumer(providers.store, seaweedfs_artifact_store)

    outcome = consumer.create_intent(
        principal=principal,
        request_key="tv5-native-temp-pin",
        listing_id=listing_id,
        requested_gpu_count=1,
        duration_seconds=60,
        attachment_object_id=selected.ref.object_id,
    )

    assert outcome.result.value == "CREATED" and outcome.intent is not None
    record = consumer.read_intent(
        principal=principal, intent_id=outcome.intent.intent_id
    )
    assert record is not None and record.pinned == selected.ref
    assert record.pinned.object_id == selected.ref.object_id
    assert record.pinned.content_version == selected.ref.content_version
    assert record.pinned.sha256 == selected.ref.sha256
    assert record.pinned.size_bytes == selected.ref.size_bytes
    assert record.intent.state is IntentState.PENDING
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_objects WHERE request_key = :key",
            key=f"eintent-snapshot:{outcome.intent.intent_id}",
        )
        == 0
    )
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_attachment_pins WHERE intent_id = :id",
            id=outcome.intent.intent_id,
        )
        == 1
    )


def test_durable_snapshot_is_reused_after_source_deletion_without_duplicate_pin(
    provider_fixtures, seaweedfs_artifact_store
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    principal = _principal(client_id)
    source = _upload(
        seaweedfs_artifact_store,
        principal,
        purpose=ArtifactPurpose.DURABLE_USER,
        request_key=f"tv5-durable-upload-{uuid4()}",
    )
    request = provider_new_intent(
        providers.market,
        request_key="tv5-native-source-delete",
        attachment_object_id=source.ref.object_id,
    )
    created = providers.store.create_intent(request)
    assert created.intent is not None
    snapshot_key = f"eintent-snapshot:{created.intent.intent_id}"
    snapshot = seaweedfs_artifact_store.snapshot_to_temp(
        principal=principal, source=source.ref, request_key=snapshot_key
    )
    assert (
        seaweedfs_artifact_store.delete(
            principal=principal, object_id=source.ref.object_id
        )
        is ArtifactState.DELETED
    )

    consumer = _consumer(providers.store, seaweedfs_artifact_store)
    first = consumer.create_intent(
        principal=principal,
        request_key=request.request_key,
        listing_id=listing_id,
        requested_gpu_count=request.requested_gpu_count,
        duration_seconds=request.duration_seconds,
        attachment_object_id=source.ref.object_id,
    )
    replay = consumer.create_intent(
        principal=principal,
        request_key=request.request_key,
        listing_id=listing_id,
        requested_gpu_count=request.requested_gpu_count,
        duration_seconds=request.duration_seconds,
        attachment_object_id=source.ref.object_id,
    )

    assert first.result.value == "REPLAYED" and first.intent == created.intent
    assert replay.result.value == "REPLAYED" and replay.intent == created.intent
    record = consumer.read_intent(
        principal=principal, intent_id=created.intent.intent_id
    )
    assert record is not None and record.pinned == snapshot.ref
    assert record.pinned.object_id != source.ref.object_id
    assert record.pinned.content_version == snapshot.ref.content_version
    assert record.pinned.sha256 == snapshot.ref.sha256 == source.ref.sha256
    assert record.pinned.size_bytes == snapshot.ref.size_bytes == source.ref.size_bytes
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_objects WHERE request_key = :key",
            key=snapshot_key,
        )
        == 1
    )
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_attachment_pins WHERE intent_id = :id",
            id=created.intent.intent_id,
        )
        == 1
    )


def test_snapshot_with_wrong_source_lineage_is_rejected_before_pin(
    provider_fixtures, seaweedfs_artifact_store
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    principal = _principal(client_id)
    selected_source = _upload(
        seaweedfs_artifact_store,
        principal,
        purpose=ArtifactPurpose.DURABLE_USER,
        request_key=f"tv5-selected-source-{uuid4()}",
    )
    wrong_source = _upload(
        seaweedfs_artifact_store,
        principal,
        purpose=ArtifactPurpose.DURABLE_USER,
        request_key=f"tv5-wrong-source-{uuid4()}",
    )
    request = provider_new_intent(
        providers.market,
        request_key="tv5-native-wrong-lineage",
        attachment_object_id=selected_source.ref.object_id,
    )
    created = providers.store.create_intent(request)
    assert created.intent is not None
    snapshot_key = f"eintent-snapshot:{created.intent.intent_id}"
    seaweedfs_artifact_store.snapshot_to_temp(
        principal=principal, source=wrong_source.ref, request_key=snapshot_key
    )

    consumer = _consumer(providers.store, seaweedfs_artifact_store)
    with pytest.raises(AttachmentStoreFailure) as caught:
        consumer.create_intent(
            principal=principal,
            request_key=request.request_key,
            listing_id=listing_id,
            requested_gpu_count=request.requested_gpu_count,
            duration_seconds=request.duration_seconds,
            attachment_object_id=selected_source.ref.object_id,
        )

    assert caught.value.operation is AttachmentStoreOperation.FIND_SNAPSHOT
    assert caught.value.code is ArtifactErrorCode.IDEMPOTENCY_CONFLICT
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_attachment_pins WHERE intent_id = :id",
            id=created.intent.intent_id,
        )
        == 0
    )
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM storage_objects WHERE request_key = :key",
            key=snapshot_key,
        )
        == 1
    )


class _CommittedCreateWithLostAck:
    """Inject only the lost response; every operation still reaches the real provider."""

    def __init__(self, delegate) -> None:
        self._delegate = delegate
        self.create_calls = 0

    def create_intent(self, new):
        self.create_calls += 1
        result = self._delegate.create_intent(new)
        if self.create_calls == 1:
            raise CommitOutcomeUnknown()
        return result

    def __getattr__(self, name: str):
        return getattr(self._delegate, name)


def test_consumer_recovers_committed_create_after_lost_ack(
    provider_fixtures,
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    principal = _principal(client_id)
    ambiguous = _CommittedCreateWithLostAck(providers.store)
    consumer = _consumer(ambiguous, providers.storage)

    outcome = consumer.create_intent(
        principal=principal,
        request_key="tv5-native-create-lost-ack",
        listing_id=listing_id,
        requested_gpu_count=1,
        duration_seconds=60,
        attachment_object_id=None,
    )

    assert outcome.result.value == "REPLAYED" and outcome.intent is not None
    assert ambiguous.create_calls == 1
    assert (
        _count(
            providers.database,
            "SELECT count(*) FROM escrow_intents WHERE client_id = :client AND request_key = :key",
            client=client_id,
            key="tv5-native-create-lost-ack",
        )
        == 1
    )
    assert outcome.intent.state is IntentState.PENDING


def test_signature_free_intent_readback_after_provider_publication(
    provider_fixtures,
) -> None:
    providers = provider_fixtures
    client_id, listing_id = providers.market
    principal = _principal(client_id)
    consumer = _consumer(providers.store, providers.storage)
    created = consumer.create_intent(
        principal=principal,
        request_key="tv5-native-signature-free-read",
        listing_id=listing_id,
        requested_gpu_count=1,
        duration_seconds=60,
        attachment_object_id=None,
    )
    assert created.intent is not None
    published = publish(
        providers.store,
        client_id,
        created.intent.intent_id,
        terms(attachment=None),
    )
    assert published.quote is not None

    record = consumer.read_intent(
        principal=principal, intent_id=created.intent.intent_id
    )

    assert record is not None and record.quote is not None
    assert record.quote.published is True
    assert record.quote.terms == published.quote.terms
    assert not hasattr(record.quote, "signature")
