"""UNIT/CONTRACT ONLY: E-ATTACH consumer tests with an in-memory ArtifactStore double.

These tests do not prove SeaweedFS, PostgreSQL quota/ACL, durability, or lifecycle
acceptance. The double models only the proposed PR #216 consumer contract.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentStoreFailure,
    AttachmentStoreOperation,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose as Purpose,
    ArtifactState as State,
    AttachmentPin as Pin,
    AttachmentRef as Ref,
    FinalizeDisposition,
    FinalizeResult,
    ObjectManifest as Manifest,
    ReserveUpload as Request,
    UploadReservation as Reservation,
)

_DIGEST = sha256(b"data").hexdigest()


class StoreError(ArtifactError):
    def __init__(self, code: str) -> None:
        super().__init__(ArtifactErrorCode(code))


class FakeArtifactStore:
    """Contract double with stable request-key, snapshot and pin replay semantics."""

    def __init__(self) -> None:
        self.reservations: dict[tuple[UUID, str, str], tuple[Request, Reservation]] = {}
        self.reservation_owners: dict[UUID, UUID] = {}
        self.manifests: dict[UUID, Manifest] = {}
        self.verifying_reservations: set[UUID] = set()
        self.pins: dict[UUID, Pin] = {}
        self.snapshots: dict[tuple[UUID, str, str], tuple[tuple[UUID, str, str, int], Manifest]] = {}
        self.reserve_calls = 0
        self.created_reservations = 0
        self.upload_calls: list[tuple[UUID, tuple[bytes, ...]]] = []
        self.staged_content: dict[UUID, bytes] = {}
        self.finalize_calls = 0
        self.snapshot_calls = 0
        self.pin_calls = 0
        self.get_manifest_calls = 0
        self.deleted_snapshot_keys: set[tuple[UUID, str, str]] = set()
        self.expired_snapshot_keys: set[tuple[UUID, str, str]] = set()
        self.unfinished_snapshot_sources: dict[
            tuple[UUID, str, str], tuple[UUID, str, str, int]
        ] = {}
        self.expire_snapshot_after_unknown_once = False
        self.terminal_intent_states: dict[UUID, str] = {}
        self.fail_after_reserve_once = False
        self.fail_after_snapshot_once = False
        self.fail_after_upload_once = False
        self.fail_after_finalize_once = False
        self.interrupt_finalize_once = False
        self.finalize_before_upload_conflict_once = False
        self.fail_after_pin_once = False
        self.upload_in_progress_once = False
        self.pin_error_code_once: str | None = None
        self.get_manifest_error_code: str | None = None
        self.upload_error: Exception | None = None
        self.secret_failure_detail = "synthetic-provider-key-material-do-not-log"
        self.corrupt_finalize_digest = False
        self.corrupt_snapshot_identity = False
        self.seen_principals: list[AuthenticatedPrincipal] = []

    def reserve_upload(self, *, principal: AuthenticatedPrincipal, request: Request) -> Reservation:
        self.seen_principals.append(principal)
        self.reserve_calls += 1
        key = (principal.user_id, "reserve_upload", request.request_key)
        existing = self.reservations.get(key)
        if existing:
            old_request, reservation = existing
            if old_request != request:
                raise StoreError("IDEMPOTENCY_CONFLICT")
            return reservation
        reservation = Reservation(uuid4(), uuid4(), datetime.now(UTC) + timedelta(minutes=1))
        self.reservations[key] = (request, reservation)
        self.reservation_owners[reservation.reservation_id] = principal.user_id
        self.created_reservations += 1
        if self.fail_after_reserve_once:
            self.fail_after_reserve_once = False
            raise StoreError("STORAGE_UNAVAILABLE")
        return reservation

    def upload(
        self,
        *,
        principal: AuthenticatedPrincipal,
        reservation_id: UUID,
        chunks: Iterable[bytes],
    ) -> None:
        self.seen_principals.append(principal)
        if self.finalize_before_upload_conflict_once:
            self.finalize_before_upload_conflict_once = False
            self.finalize_upload_result(
                principal=principal, reservation_id=reservation_id
            )
            raise StoreError("OBJECT_VERSION_CONFLICT")
        if reservation_id in self.verifying_reservations:
            raise StoreError("OBJECT_VERSION_CONFLICT")
        content = b"".join(chunks)
        self.upload_calls.append((reservation_id, tuple([content])))
        if self.upload_in_progress_once:
            self.upload_in_progress_once = False
            raise StoreError("UPLOAD_IN_PROGRESS")
        if self.reservation_owners.get(reservation_id) != principal.user_id:
            raise StoreError("OBJECT_NOT_FOUND")
        request = next(
            request for request, reservation in self.reservations.values()
            if reservation.reservation_id == reservation_id
        )
        if len(content) != request.size_bytes or sha256(content).hexdigest() != request.sha256:
            raise StoreError("DIGEST_MISMATCH")
        # Replace only with a complete validated body; never append.
        self.staged_content[reservation_id] = content
        if self.upload_error is not None:
            raise self.upload_error
        if self.fail_after_upload_once:
            self.fail_after_upload_once = False
            raise StoreError("STORAGE_UNAVAILABLE")

    def finalize_upload(
        self, *, principal: AuthenticatedPrincipal, reservation_id: UUID
    ) -> Manifest:
        self.seen_principals.append(principal)
        self.finalize_calls += 1
        request, reservation = next(
            (request, reservation)
            for request, reservation in self.reservations.values()
            if reservation.reservation_id == reservation_id
        )
        if self.reservation_owners.get(reservation_id) != principal.user_id:
            raise StoreError("OBJECT_NOT_FOUND")
        content = self.staged_content.get(reservation_id)
        if content is None:
            raise StoreError("OBJECT_VERSION_CONFLICT")
        if len(content) != request.size_bytes or sha256(content).hexdigest() != request.sha256:
            raise StoreError("DIGEST_MISMATCH")
        if self.interrupt_finalize_once:
            self.interrupt_finalize_once = False
            self.verifying_reservations.add(reservation_id)
            raise StoreError("STORAGE_UNAVAILABLE")
        self.verifying_reservations.discard(reservation_id)
        digest = "b" * 64 if self.corrupt_finalize_digest else sha256(content).hexdigest()
        ref = Ref(reservation.object_id, "store-version-01", digest, len(content))
        manifest = Manifest(
            ref,
            principal.user_id,
            request.purpose,
            State.AVAILABLE,
            "application/octet-stream",
            datetime(2026, 1, 1, tzinfo=UTC),
        )
        self.manifests[ref.object_id] = manifest
        if self.fail_after_finalize_once:
            self.fail_after_finalize_once = False
            raise StoreError("STORAGE_UNAVAILABLE")
        return manifest

    def finalize_upload_result(
        self, *, principal: AuthenticatedPrincipal, reservation_id: UUID
    ) -> FinalizeResult:
        _, reservation = next(
            (request, reservation)
            for request, reservation in self.reservations.values()
            if reservation.reservation_id == reservation_id
        )
        replayed = reservation.object_id in self.manifests
        manifest = self.finalize_upload(principal=principal, reservation_id=reservation_id)
        return FinalizeResult(
            manifest,
            FinalizeDisposition.REPLAYED if replayed else FinalizeDisposition.CREATED,
        )

    def get_manifest(self, *, principal: AuthenticatedPrincipal, object_id: UUID) -> Manifest:
        self.seen_principals.append(principal)
        self.get_manifest_calls += 1
        if self.get_manifest_error_code is not None:
            raise StoreError(self.get_manifest_error_code)
        manifest = self.manifests.get(object_id)
        if manifest is None and any(
            self.reservation_owners[reservation.reservation_id] == principal.user_id
            and reservation.object_id == object_id
            for _, reservation in self.reservations.values()
        ):
            raise StoreError("OBJECT_VERSION_CONFLICT")
        if manifest is None or manifest.owner_id != principal.user_id:
            raise StoreError("OBJECT_NOT_FOUND")
        return manifest

    def snapshot_to_temp(
        self, *, principal: AuthenticatedPrincipal, source: Ref, request_key: str
    ) -> Manifest:
        self.seen_principals.append(principal)
        self.snapshot_calls += 1
        key = (principal.user_id, "snapshot_to_temp", request_key)
        prior = self.snapshots.get(key)
        if prior is not None:
            old_source, manifest = prior
            if old_source != _identity(source):
                raise StoreError("IDEMPOTENCY_CONFLICT")
            if key in self.deleted_snapshot_keys:
                raise StoreError("OBJECT_NOT_FOUND")
            if self.fail_after_snapshot_once:
                self.fail_after_snapshot_once = False
                raise StoreError("STORAGE_UNAVAILABLE")
            return manifest
        unfinished_source = self.unfinished_snapshot_sources.get(key)
        if unfinished_source is not None:
            if unfinished_source != _identity(source):
                raise StoreError("IDEMPOTENCY_CONFLICT")
            if key in self.expired_snapshot_keys:
                raise StoreError("UPLOAD_EXPIRED")
        if self.expire_snapshot_after_unknown_once:
            self.expire_snapshot_after_unknown_once = False
            self.unfinished_snapshot_sources[key] = _identity(source)
            self.expired_snapshot_keys.add(key)
            raise StoreError("STORAGE_UNAVAILABLE")
        source_manifest = self.manifests.get(source.object_id)
        if source_manifest is None or source_manifest.owner_id != principal.user_id:
            raise StoreError("OBJECT_NOT_FOUND")
        if (
            source_manifest.ref != source
            or source_manifest.purpose is not Purpose.DURABLE_USER
            or source_manifest.state is not State.AVAILABLE
        ):
            raise StoreError("OBJECT_VERSION_CONFLICT")
        copied = Ref(
            uuid4(),
            "snapshot-version-01",
            "c" * 64 if self.corrupt_snapshot_identity else source.sha256,
            source.size_bytes,
        )
        manifest = Manifest(
            copied,
            principal.user_id,
            Purpose.TEMP_JOB,
            State.AVAILABLE,
            "application/octet-stream",
            datetime(2026, 1, 1, tzinfo=UTC),
        )
        self.manifests[copied.object_id] = manifest
        self.snapshots[key] = (_identity(source), manifest)
        if self.fail_after_snapshot_once:
            self.fail_after_snapshot_once = False
            raise StoreError("STORAGE_UNAVAILABLE")
        return manifest

    def pin_attachment(
        self, *, principal: AuthenticatedPrincipal, intent_id: UUID, ref: Ref
    ) -> Pin:
        self.seen_principals.append(principal)
        self.pin_calls += 1
        if self.pin_error_code_once is not None:
            code = self.pin_error_code_once
            self.pin_error_code_once = None
            raise StoreError(code)
        existing = self.pins.get(intent_id)
        if existing is not None:
            if existing.ref != ref:
                raise StoreError("IDEMPOTENCY_CONFLICT")
            terminal = self.terminal_intent_states.get(intent_id)
            if terminal == "ADMITTED":
                raise StoreError("ATTACHMENT_TRANSFERRED")
            if terminal == "ABORTED_NO_JOB":
                raise StoreError("ATTACHMENT_RELEASED")
            return existing
        manifest = self.get_manifest(principal=principal, object_id=ref.object_id)
        if manifest.ref != ref or manifest.purpose is not Purpose.TEMP_JOB:
            raise StoreError("OBJECT_VERSION_CONFLICT")
        pin = Pin(intent_id, ref)
        self.pins[intent_id] = pin
        if self.fail_after_pin_once:
            self.fail_after_pin_once = False
            raise StoreError("STORAGE_UNAVAILABLE")
        return pin

    def delete(self, *, principal: AuthenticatedPrincipal, object_id: UUID) -> str:
        self.seen_principals.append(principal)
        self.get_manifest(principal=principal, object_id=object_id)
        if any(pin.ref.object_id == object_id for pin in self.pins.values()):
            raise StoreError("OBJECT_HELD")
        del self.manifests[object_id]
        return State.DELETED


def _identity(ref: Ref) -> tuple[UUID, str, str, int]:
    return ref.object_id, ref.content_version, ref.sha256, ref.size_bytes


def _principal(user_id: UUID | None = None, role: str = "CLIENT") -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(user_id=user_id or uuid4(), role=role)  # type: ignore[arg-type]


def _request(*, key: str = "upload-key-01", purpose: Purpose = Purpose.TEMP_JOB) -> Request:
    return Request(purpose, 4, _DIGEST, "application/octet-stream", key)


def _saved_manifest(store: FakeArtifactStore, *, owner: AuthenticatedPrincipal, purpose: Purpose) -> Manifest:
    ref = Ref(uuid4(), "durable-v1", _DIGEST, 4)
    manifest = Manifest(
        ref,
        owner.user_id,
        purpose,
        State.AVAILABLE,
        "application/octet-stream",
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    store.manifests[ref.object_id] = manifest
    return manifest


def test_upload_uses_authenticated_owner_and_replays_same_reservation_key() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)
    request = replace(_request(), sha256=sha256(b"abcd").hexdigest())

    first = consumer.prepare_upload(principal=principal, request=request, chunks=[b"ab", b"cd"])
    second = consumer.prepare_upload(principal=principal, request=request, chunks=[b"ab", b"cd"])

    assert first == second
    assert store.created_reservations == 1
    assert store.reserve_calls == 2
    assert store.finalize_calls == 2
    assert len(store.upload_calls) == 1
    assert all(seen is principal for seen in store.seen_principals)


def test_printable_space_is_allowed_in_idempotency_key() -> None:
    principal = _principal()
    store = FakeArtifactStore()

    result = AttachmentConsumer(store=store).prepare_upload(
        principal=principal,
        request=_request(key="upload key 01"),
        chunks=[b"data"],
    )

    assert result.sha256 == _DIGEST
    assert store.created_reservations == 1


@pytest.mark.parametrize("purpose", ["TEMP_JOB", "DURABLE_USER"])
def test_upload_purpose_must_be_an_enum_member(purpose: str) -> None:
    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=FakeArtifactStore()).prepare_upload(
            principal=_principal(),
            request=replace(_request(), purpose=purpose),  # type: ignore[arg-type]
            chunks=[b"data"],
        )
    assert raised.value.code == "INVALID_ATTACHMENT"


def test_manifest_lookup_failure_is_not_treated_as_unfinalized_upload() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.get_manifest_error_code = "OBJECT_NOT_FOUND"

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).prepare_upload(
            principal=principal, request=_request(), chunks=[b"data"]
        )

    assert raised.value.code == "OBJECT_NOT_FOUND"
    assert raised.value.operation is AttachmentStoreOperation.GET_MANIFEST
    assert store.upload_calls == []
    assert store.finalize_calls == 0


@pytest.mark.parametrize("role", ["WORKER", "ADMIN", "MANAGER", "SIMULATOR"])
def test_non_client_is_rejected_before_any_store_operation(role: str) -> None:
    store = FakeArtifactStore()
    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).prepare_upload(
            principal=_principal(role=role), request=_request(), chunks=[b"data"]
        )
    assert raised.value.code == "FORBIDDEN"
    assert store.reserve_calls == 0


def test_owner_is_derived_from_principal_and_foreign_object_is_not_visible() -> None:
    owner = _principal()
    other_client = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=owner, purpose=Purpose.TEMP_JOB)

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).pin_attachment(
            principal=other_client, server_owned_intent_id=uuid4(), ref=manifest.ref
        )

    assert raised.value.code == "OBJECT_NOT_FOUND"
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.pins == {}
    assert store.seen_principals[0] is other_client


def test_storage_idempotency_conflict_is_preserved_for_reused_request_key() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)
    consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(
            principal=principal,
            request=replace(_request(), sha256="c" * 64),
            chunks=[b"data"],
        )

    assert raised.value.code == "IDEMPOTENCY_CONFLICT"
    assert raised.value.operation is AttachmentStoreOperation.RESERVE_UPLOAD
    assert store.created_reservations == 1
    assert store.finalize_calls == 1


def test_reservation_idempotency_scope_excludes_purpose() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)
    consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(
            principal=principal,
            request=_request(purpose=Purpose.DURABLE_USER),
            chunks=[b"data"],
        )

    assert raised.value.operation is AttachmentStoreOperation.RESERVE_UPLOAD
    assert raised.value.code == "IDEMPOTENCY_CONFLICT"
    assert store.created_reservations == 1


def test_uncertain_reserve_failure_retries_with_same_key_without_new_identity() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.fail_after_reserve_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    assert raised.value.code == "STORAGE_UNAVAILABLE"
    assert raised.value.operation is AttachmentStoreOperation.RESERVE_UPLOAD
    assert store.created_reservations == 1
    assert store.upload_calls == []

    result = consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    assert result.object_id == next(iter(store.reservations.values()))[1].object_id
    assert store.created_reservations == 1


def test_upload_unknown_commit_replay_replaces_full_content_on_same_reservation() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.fail_after_upload_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(
            principal=principal,
            request=replace(_request(), sha256=sha256(b"abcd").hexdigest()),
            chunks=[b"ab", b"cd"],
        )
    assert raised.value.code == "STORAGE_UNAVAILABLE"
    assert raised.value.operation is AttachmentStoreOperation.UPLOAD
    assert store.finalize_calls == 0

    result = consumer.prepare_upload(
        principal=principal,
        request=replace(_request(), sha256=sha256(b"abcd").hexdigest()),
        chunks=[b"ab", b"cd"],
    )
    reservation_id = next(iter(store.reservations.values()))[1].reservation_id
    assert result.object_id == next(iter(store.reservations.values()))[1].object_id
    assert store.staged_content[reservation_id] == b"abcd"
    assert len(store.upload_calls) == 2
    assert all(body == (b"abcd",) for _, body in store.upload_calls)
    assert store.created_reservations == 1


def test_finalize_unknown_commit_returns_same_manifest_without_reupload() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.fail_after_finalize_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    assert raised.value.operation is AttachmentStoreOperation.FINALIZE_UPLOAD
    assert raised.value.code == "STORAGE_UNAVAILABLE"

    replay = consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    manifest = next(iter(store.manifests.values()))
    assert replay == manifest.ref
    assert store.created_reservations == 1
    assert len(store.upload_calls) == 1
    assert store.finalize_calls == 2


def test_prepare_upload_result_preserves_authoritative_created_disposition() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    result = AttachmentConsumer(store=store).prepare_upload_result(
        principal=principal, request=_request(), chunks=[b"data"]
    )

    assert isinstance(result, FinalizeResult)
    assert result.disposition is FinalizeDisposition.CREATED
    assert result.manifest.ref.object_id == next(iter(store.manifests))
    assert store.finalize_calls == 1


def test_prepare_upload_result_reconciles_unknown_commit_as_replayed() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.fail_after_finalize_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload_result(
            principal=principal, request=_request(), chunks=[b"data"]
        )
    assert raised.value.operation is AttachmentStoreOperation.FINALIZE_UPLOAD
    assert raised.value.code is ArtifactErrorCode.STORAGE_UNAVAILABLE

    result = consumer.prepare_upload_result(
        principal=principal, request=_request(), chunks=[b"data"]
    )
    assert result.disposition is FinalizeDisposition.REPLAYED
    assert result.manifest.ref == next(iter(store.manifests.values())).ref
    assert len(store.upload_calls) == 1
    assert store.finalize_calls == 2


@pytest.mark.parametrize("replay_body", [b"evil", b"dat", b"data!"])
def test_prepare_upload_replay_rejects_body_that_does_not_match_declared_identity(
    replay_body: bytes,
) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)
    request = _request()
    created = consumer.prepare_upload_result(
        principal=principal, request=request, chunks=[b"data"]
    )

    with pytest.raises(AttachmentConsumerError) as raised:
        consumer.prepare_upload_result(
            principal=principal, request=request, chunks=[replay_body]
        )

    assert raised.value.code == "INVALID_ATTACHMENT"
    assert created.disposition is FinalizeDisposition.CREATED
    assert len(store.upload_calls) == 1
    assert store.finalize_calls == 1


def test_finalize_replay_resumes_verifying_state_without_reupload() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.interrupt_finalize_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    assert raised.value.code == "STORAGE_UNAVAILABLE"
    assert store.verifying_reservations

    resumed = consumer.prepare_upload(
        principal=principal, request=_request(), chunks=[b"data"]
    )

    reservation_id = next(iter(store.reservations.values()))[1].reservation_id
    assert resumed.object_id == next(iter(store.reservations.values()))[1].object_id
    assert reservation_id not in store.verifying_reservations
    assert len(store.upload_calls) == 1
    assert store.finalize_calls == 2


@pytest.mark.parametrize("replay_body", [b"evil", b"dat", b"data!"])
def test_verifying_upload_replay_rejects_body_before_finalizing(
    replay_body: bytes,
) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.interrupt_finalize_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as interrupted:
        consumer.prepare_upload_result(
            principal=principal, request=_request(), chunks=[b"data"]
        )
    assert interrupted.value.code is ArtifactErrorCode.STORAGE_UNAVAILABLE
    assert store.verifying_reservations

    with pytest.raises(AttachmentConsumerError) as rejected:
        consumer.prepare_upload_result(
            principal=principal, request=_request(), chunks=[replay_body]
        )

    assert rejected.value.code == "INVALID_ATTACHMENT"
    assert store.finalize_calls == 1
    assert len(store.upload_calls) == 1


def test_concurrent_available_replay_validates_unconsumed_body_before_finalize() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    request = _request()
    reservation = store.reserve_upload(principal=principal, request=request)
    store.staged_content[reservation.reservation_id] = b"data"
    store.finalize_before_upload_conflict_once = True

    with pytest.raises(AttachmentConsumerError) as rejected:
        AttachmentConsumer(store=store).prepare_upload_result(
            principal=principal, request=request, chunks=[b"evil"]
        )

    assert rejected.value.code == "INVALID_ATTACHMENT"
    assert reservation.object_id in store.manifests
    assert store.finalize_calls == 1
    assert store.upload_calls == []


def test_conflict_after_store_swallows_digest_error_cannot_finalize() -> None:
    principal = _principal()

    class ConflictAfterConsumingStore(FakeArtifactStore):
        def upload(self, *, principal, reservation_id: UUID, chunks) -> None:  # noqa: ANN001
            try:
                b"".join(chunks)
            except AttachmentConsumerError:
                # Model a provider that reports the concurrent object conflict
                # after its upload loop has consumed the malformed replay body.
                raise StoreError("OBJECT_VERSION_CONFLICT") from None
            raise StoreError("OBJECT_VERSION_CONFLICT")

    store = ConflictAfterConsumingStore()
    request = _request()
    reservation = store.reserve_upload(principal=principal, request=request)
    store.staged_content[reservation.reservation_id] = b"data"
    store.verifying_reservations.add(reservation.reservation_id)

    with pytest.raises(AttachmentConsumerError) as rejected:
        AttachmentConsumer(store=store).prepare_upload_result(
            principal=principal, request=request, chunks=[b"evil"]
        )

    assert rejected.value.code == "INVALID_ATTACHMENT"
    assert store.finalize_calls == 0
    assert reservation.object_id not in store.manifests


def test_changed_body_after_unknown_finalize_commit_is_rejected() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.fail_after_finalize_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as unknown:
        consumer.prepare_upload_result(
            principal=principal, request=_request(), chunks=[b"data"]
        )
    assert unknown.value.code is ArtifactErrorCode.STORAGE_UNAVAILABLE

    with pytest.raises(AttachmentConsumerError) as rejected:
        consumer.prepare_upload_result(
            principal=principal, request=_request(), chunks=[b"evil"]
        )

    assert rejected.value.code == "INVALID_ATTACHMENT"
    assert store.finalize_calls == 1
    assert len(store.upload_calls) == 1


def test_pin_unknown_commit_replays_same_server_intent_and_ref() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    server_owned_intent_id = uuid4()
    store.fail_after_pin_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.pin_attachment(
            principal=principal,
            server_owned_intent_id=server_owned_intent_id,
            ref=manifest.ref,
        )
    assert raised.value.code == "STORAGE_UNAVAILABLE"
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT

    replay = consumer.pin_attachment(
        principal=principal,
        server_owned_intent_id=server_owned_intent_id,
        ref=manifest.ref,
    )
    assert replay == store.pins[server_owned_intent_id]
    assert replay.ref == manifest.ref
    assert store.pin_calls == 2


@pytest.mark.parametrize("code", ["INTENT_NOT_FOUND", "INTENT_NOT_PINNABLE"])
def test_intent_fencing_errors_are_preserved_without_local_intent_state(code: str) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    store.pin_error_code_once = code

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).pin_attachment(
            principal=principal,
            server_owned_intent_id=uuid4(),
            ref=manifest.ref,
        )

    assert raised.value.code == code
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.pins == {}


def test_upload_in_progress_is_preserved_for_full_body_retry() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.upload_in_progress_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    assert raised.value.code == "UPLOAD_IN_PROGRESS"
    assert raised.value.operation is AttachmentStoreOperation.UPLOAD

    consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])
    reservation_id = next(iter(store.reservations.values()))[1].reservation_id
    assert store.staged_content[reservation_id] == b"data"
    assert store.created_reservations == 1


def test_upload_failure_is_reported_without_automatic_retry_or_secret_leak() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.upload_error = RuntimeError(store.secret_failure_detail)
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"data"])

    assert raised.value.operation is AttachmentStoreOperation.UPLOAD
    assert raised.value.code is None
    assert store.reserve_calls == 1
    assert len(store.upload_calls) == 1
    assert store.finalize_calls == 0
    assert store.secret_failure_detail not in str(raised.value)
    assert raised.value.__cause__ is None


def test_invalid_finalize_identity_is_rejected_before_ref_is_returned() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    store.corrupt_finalize_digest = True

    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).prepare_upload(
            principal=principal, request=_request(), chunks=[b"data"]
        )

    assert raised.value.code == "STORE_CONTRACT_VIOLATION"
    assert store.finalize_calls == 1


def test_pin_preserves_complete_ref_for_the_quote_fingerprint_owner() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    server_owned_intent_id = uuid4()

    pin = AttachmentConsumer(store=store).pin_attachment(
        principal=principal,
        server_owned_intent_id=server_owned_intent_id,
        ref=manifest.ref,
    )

    assert pin.ref == manifest.ref
    assert _identity(pin.ref) == _identity(manifest.ref)


def test_snapshot_durable_then_pin_replays_same_copy_and_pin() -> None:
    principal = _principal()
    intent_id = uuid4()
    store = FakeArtifactStore()
    source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    consumer = AttachmentConsumer(store=store)

    first = consumer.snapshot_durable_and_pin(
        principal=principal,
        server_owned_intent_id=intent_id,
        source=source.ref,
        request_key="snapshot-key-01",
    )
    second = consumer.snapshot_durable_and_pin(
        principal=principal,
        server_owned_intent_id=intent_id,
        source=source.ref,
        request_key="snapshot-key-01",
    )

    assert first == second
    assert first.intent_id == intent_id
    assert first.ref.object_id != source.ref.object_id
    assert first.ref.sha256 == source.ref.sha256
    assert first.ref.size_bytes == source.ref.size_bytes
    assert store.snapshot_calls == 2
    assert len(store.snapshots) == 1
    assert store.pin_calls == 2
    with pytest.raises((AttributeError, TypeError)):
        first.intent_id = uuid4()  # type: ignore[misc]


def test_snapshot_storage_unavailable_replay_uses_same_key_and_copy() -> None:
    principal = _principal()
    intent_id = uuid4()
    store = FakeArtifactStore()
    source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    store.fail_after_snapshot_once = True
    consumer = AttachmentConsumer(store=store)

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=intent_id,
            source=source.ref,
            request_key="snapshot-key-01",
        )
    assert raised.value.code == "STORAGE_UNAVAILABLE"
    assert raised.value.operation is AttachmentStoreOperation.SNAPSHOT_TO_TEMP
    assert store.pins == {}
    # The durable source may be validly deleted after the snapshot commit but
    # before its acknowledgement reaches this consumer.
    del store.manifests[source.ref.object_id]

    pin = consumer.snapshot_durable_and_pin(
        principal=principal,
        server_owned_intent_id=intent_id,
        source=source.ref,
        request_key="snapshot-key-01",
    )
    assert len(store.snapshots) == 1
    assert pin == store.pins[intent_id]


def test_snapshot_replay_never_resurrects_a_deleted_target() -> None:
    principal = _principal()
    intent_id = uuid4()
    store = FakeArtifactStore()
    source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    store.fail_after_snapshot_once = True
    consumer = AttachmentConsumer(store=store)
    with pytest.raises(AttachmentStoreFailure):
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=intent_id,
            source=source.ref,
            request_key="snapshot-key-01",
        )
    key = (principal.user_id, "snapshot_to_temp", "snapshot-key-01")
    store.deleted_snapshot_keys.add(key)
    del store.manifests[source.ref.object_id]

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=intent_id,
            source=source.ref,
            request_key="snapshot-key-01",
        )

    assert raised.value.code == "OBJECT_NOT_FOUND"
    assert raised.value.operation is AttachmentStoreOperation.SNAPSHOT_TO_TEMP
    assert store.snapshot_calls == 2
    assert len(store.snapshots) == 1
    assert store.pin_calls == 0


def test_expired_unfinished_snapshot_replay_is_delegated_without_new_copy() -> None:
    principal = _principal()
    intent_id = uuid4()
    store = FakeArtifactStore()
    source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    store.expire_snapshot_after_unknown_once = True
    consumer = AttachmentConsumer(store=store)
    with pytest.raises(AttachmentStoreFailure) as first:
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=intent_id,
            source=source.ref,
            request_key="snapshot-key-01",
        )
    assert first.value.code == "STORAGE_UNAVAILABLE"
    del store.manifests[source.ref.object_id]

    with pytest.raises(AttachmentStoreFailure) as replay:
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=intent_id,
            source=source.ref,
            request_key="snapshot-key-01",
        )

    assert replay.value.code == "UPLOAD_EXPIRED"
    assert replay.value.operation is AttachmentStoreOperation.SNAPSHOT_TO_TEMP
    assert store.snapshot_calls == 2
    assert not store.snapshots
    assert store.pin_calls == 0


def test_new_snapshot_source_validation_is_delegated_to_store() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    source = Ref(uuid4(), "durable-v1", _DIGEST, 4)

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=uuid4(),
            source=source,
            request_key="snapshot-key-01",
        )

    assert raised.value.code == "OBJECT_NOT_FOUND"
    assert raised.value.operation is AttachmentStoreOperation.SNAPSHOT_TO_TEMP
    assert store.snapshot_calls == 1
    assert not store.snapshots
    assert store.pin_calls == 0


def test_snapshot_request_key_cannot_be_reused_for_a_different_source() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    first_source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    second_source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    consumer = AttachmentConsumer(store=store)
    consumer.snapshot_durable_and_pin(
        principal=principal,
        server_owned_intent_id=uuid4(),
        source=first_source.ref,
        request_key="snapshot-key-01",
    )
    del store.manifests[second_source.ref.object_id]

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=uuid4(),
            source=second_source.ref,
            request_key="snapshot-key-01",
        )

    assert raised.value.code == "IDEMPOTENCY_CONFLICT"
    assert raised.value.operation is AttachmentStoreOperation.SNAPSHOT_TO_TEMP
    assert store.snapshot_calls == 2
    assert len(store.snapshots) == 1
    assert store.pin_calls == 1


@pytest.mark.parametrize(
    ("intent_state", "same_ref", "expected_code"),
    [
        ("ADMITTED", True, "ATTACHMENT_TRANSFERRED"),
        ("ABORTED_NO_JOB", True, "ATTACHMENT_RELEASED"),
        ("ADMITTED", False, "IDEMPOTENCY_CONFLICT"),
        ("ABORTED_NO_JOB", False, "IDEMPOTENCY_CONFLICT"),
    ],
)
def test_terminal_pin_replay_is_authoritative_and_never_reads_manifest(
    intent_state: str, same_ref: bool, expected_code: str
) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    first = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    second = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    intent_id = uuid4()
    historical_pin = Pin(intent_id, first.ref)
    store.pins[intent_id] = historical_pin
    store.terminal_intent_states[intent_id] = intent_state
    # A terminal replay must be decided from the durable pin/intent record even
    # if the object manifest is no longer available to this consumer.
    del store.manifests[first.ref.object_id]
    del store.manifests[second.ref.object_id]
    ref = first.ref if same_ref else second.ref
    manifest_reads = store.get_manifest_calls

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).pin_attachment(
            principal=principal, server_owned_intent_id=intent_id, ref=ref
        )

    assert raised.value.code == expected_code
    assert raised.value.code is ArtifactErrorCode(expected_code)
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.get_manifest_calls == manifest_reads
    assert store.pins[intent_id] == historical_pin
    assert store.pin_calls == 1


def test_snapshot_digest_mismatch_is_rejected_before_pin() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    source = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)
    store.corrupt_snapshot_identity = True

    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).snapshot_durable_and_pin(
            principal=principal,
            server_owned_intent_id=uuid4(),
            source=source.ref,
            request_key="snapshot-key-01",
        )

    assert raised.value.code == "STORE_CONTRACT_VIOLATION"
    assert store.pin_calls == 0


def test_different_attachment_for_existing_intent_fails_closed() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    first = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    second = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    consumer = AttachmentConsumer(store=store)
    intent_id = uuid4()
    first_pin = consumer.pin_attachment(
        principal=principal,
        server_owned_intent_id=intent_id,
        ref=first.ref,
    )

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.pin_attachment(
            principal=principal,
            server_owned_intent_id=intent_id,
            ref=second.ref,
        )

    assert raised.value.code == "IDEMPOTENCY_CONFLICT"
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.pins[intent_id] == first_pin


def test_held_object_delete_error_is_preserved_without_mutating_pin() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    consumer = AttachmentConsumer(store=store)
    intent_id = uuid4()
    pin = consumer.pin_attachment(
        principal=principal,
        server_owned_intent_id=intent_id,
        ref=manifest.ref,
    )

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.delete_owned_attachment(principal=principal, object_id=manifest.ref.object_id)

    assert raised.value.code == "OBJECT_HELD"
    assert raised.value.operation is AttachmentStoreOperation.DELETE
    assert store.manifests[manifest.ref.object_id] == manifest
    assert store.pins[intent_id] == pin


def test_unavailable_temp_object_and_wrong_owner_manifest_fail_without_pin() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    durable = _saved_manifest(store, owner=principal, purpose=Purpose.DURABLE_USER)

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).pin_attachment(
            principal=principal, server_owned_intent_id=uuid4(), ref=durable.ref
        )
    assert raised.value.code == "OBJECT_VERSION_CONFLICT"
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.pins == {}

    foreign_store = FakeArtifactStore()
    foreign_ref = _saved_manifest(
        foreign_store, owner=_principal(), purpose=Purpose.TEMP_JOB
    ).ref
    with pytest.raises(AttachmentStoreFailure) as foreign:
        AttachmentConsumer(store=foreign_store).pin_attachment(
            principal=principal, server_owned_intent_id=uuid4(), ref=foreign_ref
        )
    assert foreign.value.code == "OBJECT_NOT_FOUND"
    assert foreign.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert foreign_store.pins == {}


@pytest.mark.parametrize("field", ["content_version", "sha256", "size_bytes"])
def test_stale_attachment_identity_is_rejected_before_pin(field: str) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    manifest = _saved_manifest(store, owner=principal, purpose=Purpose.TEMP_JOB)
    if field == "content_version":
        stale_ref = replace(manifest.ref, content_version="stale-version")
    elif field == "sha256":
        stale_ref = replace(manifest.ref, sha256="d" * 64)
    else:
        stale_ref = replace(manifest.ref, size_bytes=manifest.ref.size_bytes + 1)

    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).pin_attachment(
            principal=principal, server_owned_intent_id=uuid4(), ref=stale_ref
        )

    assert raised.value.code == "OBJECT_VERSION_CONFLICT"
    assert raised.value.operation is AttachmentStoreOperation.PIN_ATTACHMENT
    assert store.pins == {}


def test_invalid_ref_shape_and_non_bytes_stream_are_rejected() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    with pytest.raises(AttachmentConsumerError):
        AttachmentConsumer(store=store).pin_attachment(
            principal=principal,
            server_owned_intent_id=uuid4(),
            ref=Ref(uuid4(), "", _DIGEST, 4),
        )  # type: ignore[arg-type]

    consumer = AttachmentConsumer(store=store)
    with pytest.raises(AttachmentConsumerError) as raised:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=["not-bytes"])  # type: ignore[list-item]
    assert raised.value.code == "INVALID_ATTACHMENT"
    assert store.finalize_calls == 0


@pytest.mark.parametrize(
    "invalid_ref",
    [
        Ref(uuid4(), "", _DIGEST, 4),
        Ref(uuid4(), "version", "A" * 64, 4),
        Ref(uuid4(), "version", "g" * 64, 4),
        Ref(uuid4(), "version", _DIGEST, True),
        Ref(uuid4(), "version", _DIGEST, 0),
    ],
)
def test_invalid_object_version_digest_or_size_is_rejected(invalid_ref: Ref) -> None:
    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=FakeArtifactStore()).pin_attachment(
            principal=_principal(), server_owned_intent_id=uuid4(), ref=invalid_ref
        )
    assert raised.value.code == "INVALID_ATTACHMENT"


def test_mutable_attachment_reference_is_rejected() -> None:
    @dataclass
    class MutableRef:
        object_id: UUID
        content_version: str
        sha256: str
        size_bytes: int

    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=FakeArtifactStore()).pin_attachment(
            principal=_principal(),
            server_owned_intent_id=uuid4(),
            ref=MutableRef(uuid4(), "v1", _DIGEST, 4),  # type: ignore[arg-type]
        )
    assert raised.value.code == "INVALID_ATTACHMENT"


@pytest.mark.parametrize("state", [State.DELETE_PENDING, State.DELETED])
def test_delete_accepts_only_documented_success_states(
    state: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeArtifactStore()
    monkeypatch.setattr(store, "delete", lambda **kwargs: state)
    assert AttachmentConsumer(store=store).delete_owned_attachment(
        principal=_principal(), object_id=uuid4()
    ) == state


@pytest.mark.parametrize("state", ["", "AVAILABLE", "STAGING", "RESERVED", "VERIFYING", "UNKNOWN", None, 1])
def test_delete_rejects_non_delete_states(
    state: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeArtifactStore()
    monkeypatch.setattr(store, "delete", lambda **kwargs: state)
    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).delete_owned_attachment(
            principal=_principal(), object_id=uuid4()
        )
    assert raised.value.code == "STORE_CONTRACT_VIOLATION"


def test_delete_rejects_string_that_mimics_canonical_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeArtifactStore()
    monkeypatch.setattr(store, "delete", lambda **kwargs: "DELETED")

    with pytest.raises(AttachmentConsumerError) as raised:
        AttachmentConsumer(store=store).delete_owned_attachment(
            principal=_principal(), object_id=uuid4()
        )

    assert raised.value.code == "STORE_CONTRACT_VIOLATION"


def test_delete_preserves_canonical_state_value(monkeypatch: pytest.MonkeyPatch) -> None:
    store = FakeArtifactStore()
    monkeypatch.setattr(store, "delete", lambda **kwargs: State.DELETE_PENDING)

    result = AttachmentConsumer(store=store).delete_owned_attachment(
        principal=_principal(), object_id=uuid4()
    )

    assert result is State.DELETE_PENDING


@pytest.mark.parametrize("invalid_content", [b"", b"dat", b"data!", b"xxxx"])
def test_invalid_upload_content_never_finalizes_and_full_retry_works(
    invalid_content: bytes,
) -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)
    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(
            principal=principal, request=_request(), chunks=[invalid_content]
        )
    assert raised.value.code == "DIGEST_MISMATCH"
    assert raised.value.operation is AttachmentStoreOperation.UPLOAD
    assert store.finalize_calls == 0
    assert not store.staged_content
    assert not store.manifests

    ref = consumer.prepare_upload(
        principal=principal, request=_request(), chunks=[b"da", b"ta"]
    )
    assert ref.sha256 == sha256(b"data").hexdigest()
    assert ref.size_bytes == 4
    assert store.created_reservations == 1
    assert len(store.staged_content) == 1


@pytest.mark.parametrize("corrupt_content", [b"dat", b"data!", b"xxxx"])
def test_finalize_checks_actual_staged_bytes(corrupt_content: bytes) -> None:
    class CorruptStagingStore(FakeArtifactStore):
        def upload(
            self, *, principal: AuthenticatedPrincipal, reservation_id: UUID,
            chunks: Iterable[bytes],
        ) -> None:
            super().upload(principal=principal, reservation_id=reservation_id, chunks=chunks)
            self.staged_content[reservation_id] = corrupt_content

    store = CorruptStagingStore()
    with pytest.raises(AttachmentStoreFailure) as raised:
        AttachmentConsumer(store=store).prepare_upload(
            principal=_principal(), request=_request(), chunks=[b"data"]
        )
    assert raised.value.operation is AttachmentStoreOperation.FINALIZE_UPLOAD
    assert raised.value.code == "DIGEST_MISMATCH"
    assert not store.manifests


def test_interrupted_stream_requires_full_content_retry() -> None:
    principal = _principal()
    store = FakeArtifactStore()
    consumer = AttachmentConsumer(store=store)

    def broken_stream() -> Iterable[bytes]:
        yield b"da"
        raise RuntimeError("synthetic interrupted stream")

    with pytest.raises(AttachmentStoreFailure) as raised:
        consumer.prepare_upload(
            principal=principal, request=_request(), chunks=broken_stream()
        )
    assert raised.value.operation is AttachmentStoreOperation.UPLOAD
    assert not store.staged_content
    assert store.finalize_calls == 0

    with pytest.raises(AttachmentStoreFailure) as incomplete:
        consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"ta"])
    assert incomplete.value.code == "DIGEST_MISMATCH"
    assert not store.staged_content
    assert store.finalize_calls == 0

    consumer.prepare_upload(principal=principal, request=_request(), chunks=[b"da", b"ta"])
    assert list(store.staged_content.values()) == [b"data"]
    assert store.created_reservations == 1
