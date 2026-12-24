"""``storage/artifact_store.py`` over the real repository and PostgreSQL, with an in-memory object store.

The fake keeps versions like a versioned bucket and can lose an answer after writing. The ``seaweedfs`` cases run the
same tests over ``S3ObjectStore`` and are NOT_RUN without the ``GPM_STORAGE_TEST_S3_*`` variables; point them at the
pinned SeaweedFS of ``storage/s3-compat`` with its non-Admin ``service`` identity and a versioned, disposable bucket.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import BinaryIO
from uuid import UUID

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from sqlalchemy import text

from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from gpu_marketplace.storage.ports import (
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    FinalizeDisposition,
    ReserveUpload,
)
from gpu_marketplace.storage.s3_store import S3ObjectStore, StoreRejected, StoreUnknown, s3_client
from test_storage_repository_postgres import (  # noqa: F401 - fixtures
    LIMITS,
    database,
    ledger,
    logins,
    make_repository,
    new_client,
    owner,
    rejected,
    rolled_out,
    script,
)

DATA = b"x" * 100
SHA = hashlib.sha256(DATA).hexdigest()


class FakeObjects:
    def __init__(self) -> None:
        self.data: dict[str, list[tuple[str, bytes]]] = {}
        self.writes = 0
        self.lose_next_answer = False
        self.refuse_next = False
        self.fail_next_read = False

    def _store(self, key: str, body: bytes) -> str:
        if self.refuse_next:
            self.refuse_next = False
            raise StoreRejected()
        self.writes += 1
        version = f"v{self.writes}"
        self.data.setdefault(key, []).append((version, body))
        if self.lose_next_answer:
            self.lose_next_answer = False
            raise StoreUnknown()
        return version

    def put(self, key: str, body: BinaryIO, *, size: int, sha256: str, content_type: str) -> str:
        return self._store(key, body.read())

    def copy_once(self, source_key: str, source_version: str, key: str) -> str:
        if self.data.get(key):
            return self.data[key][-1][0]
        return self._store(key, b"".join(self.read(source_key, source_version)))

    def read(self, key: str, version: str):  # noqa: ANN201
        if self.fail_next_read and key.startswith("final/"):
            self.fail_next_read = False
            raise StoreUnknown()
        yield dict(self.data[key])[version]

    def versions(self, key: str) -> list[str]:
        return [version for version, _ in self.data.get(key, [])]

    def delete_version(self, key: str, version: str) -> None:
        self.data[key] = [row for row in self.data[key] if row[0] != version]


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    role: str = "CLIENT"


def real_backend() -> tuple[object, str]:
    names = ("ENDPOINT", "ACCESS_KEY", "SECRET_KEY", "BUCKET")
    if any(f"GPM_STORAGE_TEST_S3_{name}" not in os.environ for name in names):
        pytest.skip("NOT_RUN: no disposable S3 backend configured")
    values = {name: os.environ[f"GPM_STORAGE_TEST_S3_{name}"] for name in names}
    connection = s3_client(
        endpoint_url=values["ENDPOINT"], access_key=values["ACCESS_KEY"], secret_key=values["SECRET_KEY"]
    )
    return connection, values["BUCKET"]


class FaultyObjects(S3ObjectStore):
    """The real store with the fake's faults: a refusal before the write, or an answer lost after it."""

    writes = 0
    lose_next_answer = False
    refuse_next = False

    def _faulty(self, write):  # noqa: ANN001, ANN202
        if self.refuse_next:
            self.refuse_next = False
            raise StoreRejected()
        self.writes += 1
        version = write()
        if self.lose_next_answer:
            self.lose_next_answer = False
            raise StoreUnknown()
        return version

    def put(self, key: str, body: BinaryIO, *, size: int, sha256: str, content_type: str) -> str:
        write = super().put
        return self._faulty(lambda: write(key, body, size=size, sha256=sha256, content_type=content_type))

    def copy_once(self, source_key: str, source_version: str, key: str) -> str:
        write = super().copy_once
        return self._faulty(lambda: write(source_key, source_version, key))


@pytest.fixture
def objects(request: pytest.FixtureRequest):  # noqa: ANN201
    if getattr(request, "param", "fake") == "fake":
        return FakeObjects()
    return FaultyObjects(*real_backend())


on_both_stores = pytest.mark.parametrize("objects", ("fake", "seaweedfs"), indirect=True)


@pytest.fixture
def store(make_repository, objects: FakeObjects) -> S3ArtifactStore:  # noqa: ANN001, F811
    return S3ArtifactStore(make_repository(replace(LIMITS, lease=timedelta(microseconds=1))), objects)


@pytest.fixture
def client(database) -> Principal:  # noqa: ANN001, F811
    return Principal(new_client(database))


def reserve(store: S3ArtifactStore, client: Principal):  # noqa: ANN201
    request = ReserveUpload(ArtifactPurpose.TEMP_JOB, 100, SHA, "text/plain", "request-key-1")
    return store.reserve_upload(principal=client, request=request)


def upload(store: S3ArtifactStore, client: Principal, reservation, chunks=(DATA[:40], DATA[40:])) -> None:  # noqa: ANN001
    store.upload(principal=client, reservation_id=reservation.reservation_id, chunks=chunks)


def finalize(store: S3ArtifactStore, client: Principal, reservation):  # noqa: ANN001, ANN201
    return store.finalize_upload(principal=client, reservation_id=reservation.reservation_id)


def download(store: S3ArtifactStore, client: Principal, object_id: UUID) -> bytes:
    return b"".join(store.download(principal=client, object_id=object_id))


def test_finalize_result_is_created_once_then_replayed_with_the_same_manifest(database, store, client) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)

    first = store.finalize_upload_result(principal=client, reservation_id=reservation.reservation_id)
    second = store.finalize_upload_result(principal=client, reservation_id=reservation.reservation_id)

    assert first.disposition is FinalizeDisposition.CREATED
    assert second.disposition is FinalizeDisposition.REPLAYED
    assert first.manifest == second.manifest == finalize(store, client, reservation)  # the old method still answers
    assert ledger(database, client.user_id) == (100, 0, 0)


def test_upload_finalize_and_download(database, store, client) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)
    manifest = finalize(store, client, reservation)

    assert manifest.state is ArtifactState.AVAILABLE
    assert finalize(store, client, reservation) == manifest
    assert download(store, client, reservation.object_id) == DATA
    assert ledger(database, client.user_id) == (100, 0, 0)


@pytest.mark.parametrize("chunks", ((b"y" * 100,), (b"x" * 99,), (b"x" * 101,)))
def test_wrong_bytes_write_nothing_and_can_be_retried(store, client, objects, chunks) -> None:  # noqa: ANN001
    reservation = reserve(store, client)

    rejected(lambda: upload(store, client, reservation, chunks), ArtifactErrorCode.DIGEST_MISMATCH)

    assert objects.writes == 0
    upload(store, client, reservation)


def test_a_refused_write_is_closed_and_an_unknown_one_stays_open(database, store, client, objects) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    objects.refuse_next = True
    rejected(lambda: upload(store, client, reservation), ArtifactErrorCode.STORAGE_UNAVAILABLE)
    assert store.delete(principal=client, object_id=reservation.object_id) is ArtifactState.DELETED

    second = store.reserve_upload(
        principal=client,
        request=ReserveUpload(ArtifactPurpose.TEMP_JOB, 100, SHA, "text/plain", "request-key-2"),
    )
    objects.lose_next_answer = True
    rejected(lambda: upload(store, client, second), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    # the writer is silent: the object stays pending and charged, although its visible version is removed
    assert store.delete(principal=client, object_id=second.object_id) is ArtifactState.DELETE_PENDING
    assert ledger(database) == (0, 0, 200)


def test_an_interrupted_promotion_reconciles_to_one_final_version(store, client, objects) -> None:  # noqa: ANN001
    reservation = reserve(store, client)
    upload(store, client, reservation)
    objects.lose_next_answer = True
    rejected(lambda: finalize(store, client, reservation), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    manifest = finalize(store, client, reservation)

    assert manifest.state is ArtifactState.AVAILABLE
    assert len(objects.versions(f"final/{reservation.object_id}")) == 1


def test_a_failed_verification_read_does_not_block_delete(database, store, client, objects) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)
    objects.fail_next_read = True  # the copy was answered; only the read after it fails
    rejected(lambda: finalize(store, client, reservation), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    assert finalize(store, client, reservation).state is ArtifactState.AVAILABLE
    assert store.delete(principal=client, object_id=reservation.object_id) is ArtifactState.DELETED
    assert ledger(database) == (0, 0, 0)


def test_a_digest_mismatch_is_never_published_and_can_be_deleted(database, store, client, objects) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)
    key = f"staging/{reservation.object_id}"
    objects.data[key] = [(objects.data[key][0][0], b"y" * 100)]

    for _ in range(2):
        rejected(lambda: finalize(store, client, reservation), ArtifactErrorCode.DIGEST_MISMATCH)

    assert store.delete(principal=client, object_id=reservation.object_id) is ArtifactState.DELETED
    assert ledger(database) == (0, 0, 0)


def test_a_refused_copy_stays_refused_when_the_listing_fails() -> None:
    class Client:
        def copy_object(self, **_: object) -> dict[str, object]:
            raise ClientError(
                {"ResponseMetadata": {"HTTPStatusCode": 412}, "Error": {"Code": "PreconditionFailed"}}, "CopyObject"
            )

        def get_paginator(self, _: str) -> object:
            raise EndpointConnectionError(endpoint_url="http://store.invalid")

    with pytest.raises(StoreRejected):
        S3ObjectStore(Client(), "bucket").copy_once("staging/x", "v1", "final/x")


def test_delete_removes_every_version_and_hides_the_object(database, store, client, objects) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)
    finalize(store, client, reservation)
    other = Principal(new_client(database))
    rejected(lambda: download(store, other, reservation.object_id), ArtifactErrorCode.OBJECT_NOT_FOUND)
    rejected(
        lambda: store.delete(principal=other, object_id=reservation.object_id), ArtifactErrorCode.OBJECT_NOT_FOUND
    )

    assert store.delete(principal=client, object_id=reservation.object_id) is ArtifactState.DELETED

    assert all(not versions for versions in objects.data.values())
    assert ledger(database) == (0, 0, 0)
    rejected(lambda: download(store, client, reservation.object_id), ArtifactErrorCode.OBJECT_NOT_FOUND)


def test_round_trip_on_the_real_backend(database, make_repository, client) -> None:  # noqa: ANN001, F811
    """The same adapter over ``S3ObjectStore``; NOT_RUN without a disposable S3 backend."""
    objects = S3ObjectStore(*real_backend())
    store = S3ArtifactStore(make_repository(), objects)

    reservation = reserve(store, client)
    upload(store, client, reservation)
    manifest = finalize(store, client, reservation)

    assert finalize(store, client, reservation) == manifest
    assert download(store, client, reservation.object_id) == DATA
    assert store.delete(principal=client, object_id=reservation.object_id) is ArtifactState.DELETED
    assert objects.versions(f"final/{reservation.object_id}") == []
    assert ledger(database) == (0, 0, 0)


class Untouchable:
    """A repository or object store that fails on any call."""

    def __getattr__(self, name: str):  # noqa: ANN204
        def call(*_: object, **__: object) -> None:
            raise AssertionError(f"{name} was called")

        return call


@pytest.mark.parametrize("role", ("WORKER", "ADMIN"))
def test_only_a_client_is_served_even_with_the_owners_id(database, store, client, objects, role) -> None:  # noqa: ANN001, F811
    reservation = reserve(store, client)
    upload(store, client, reservation)
    ref = finalize(store, client, reservation).ref
    intruder = Principal(client.user_id, role)
    before = (ledger(database), objects.writes, {key: list(rows) for key, rows in objects.data.items()})
    request = ReserveUpload(ArtifactPurpose.TEMP_JOB, 100, SHA, "text/plain", "request-key-9")

    for target in (S3ArtifactStore(Untouchable(), Untouchable()), store):
        for call in (
            lambda: target.reserve_upload(principal=intruder, request=request),
            lambda: upload(target, intruder, reservation),
            lambda: finalize(target, intruder, reservation),
            lambda: target.get_manifest(principal=intruder, object_id=ref.object_id),
            lambda: target.download(principal=intruder, object_id=ref.object_id),
            lambda: snapshot(target, intruder, ref),
            lambda: target.find_snapshot(
                principal=intruder, source_object_id=ref.object_id, request_key="snapshot-key-1"
            ),
            lambda: target.delete(principal=intruder, object_id=ref.object_id),
            lambda: target.pin_attachment(principal=intruder, intent_id=client.user_id, ref=ref),
        ):
            rejected(call, ArtifactErrorCode.OBJECT_NOT_FOUND)

    assert (ledger(database), objects.writes, {key: list(rows) for key, rows in objects.data.items()}) == before
    assert download(store, client, ref.object_id) == DATA


# --- snapshot_to_temp -----------------------------------------------------------------


def durable(store: S3ArtifactStore, client: Principal, key: str = "durable-key-1"):  # noqa: ANN201
    request = ReserveUpload(ArtifactPurpose.DURABLE_USER, 100, SHA, "text/plain", key)
    reservation = store.reserve_upload(principal=client, request=request)
    upload(store, client, reservation)
    return finalize(store, client, reservation)


def snapshot(store: S3ArtifactStore, client: Principal, ref, key: str = "snapshot-key-1"):  # noqa: ANN001, ANN201
    return store.snapshot_to_temp(principal=client, source=ref, request_key=key)


def used_bytes(database, client: Principal) -> dict[str, int]:  # noqa: ANN001
    with database.connect() as connection:
        rows = connection.execute(
            text("SELECT purpose, used_bytes + reserved_bytes AS total FROM storage_quotas WHERE owner_id = :owner"),
            {"owner": client.user_id},
        ).all()
    return {row.purpose: row.total for row in rows}


@on_both_stores
def test_a_snapshot_is_a_separately_charged_temporary_copy(database, store, client, objects) -> None:  # noqa: ANN001, F811
    source = durable(store, client)

    copy = snapshot(store, client, source.ref)

    assert copy.state is ArtifactState.AVAILABLE and copy.purpose is ArtifactPurpose.TEMP_JOB
    assert copy.ref.object_id != source.ref.object_id
    assert (copy.ref.sha256, copy.ref.size_bytes, copy.content_type) == (SHA, 100, "text/plain")
    assert used_bytes(database, client) == {"DURABLE_USER": 100, "TEMP_JOB": 100}
    assert ledger(database)[2] == 300
    assert snapshot(store, client, source.ref) == copy
    assert len(objects.versions(f"final/{copy.ref.object_id}")) == 1
    # deleting the durable original does not affect the snapshot, and the key still replays it
    assert store.delete(principal=client, object_id=source.ref.object_id) is ArtifactState.DELETED
    assert snapshot(store, client, source.ref) == copy
    assert download(store, client, copy.ref.object_id) == DATA
    assert store.delete(principal=client, object_id=copy.ref.object_id) is ArtifactState.DELETED
    assert ledger(database) == (0, 0, 0)
    rejected(lambda: snapshot(store, client, source.ref), ArtifactErrorCode.OBJECT_NOT_FOUND)


@on_both_stores
def test_only_the_owners_durable_object_can_be_snapshotted(database, store, client, objects) -> None:  # noqa: ANN001, F811
    source = durable(store, client)
    temporary = reserve(store, client)
    upload(store, client, temporary)
    temporary_ref = finalize(store, client, temporary).ref
    other = Principal(new_client(database))
    writes = objects.writes

    rejected(lambda: snapshot(store, other, source.ref), ArtifactErrorCode.OBJECT_NOT_FOUND)
    rejected(lambda: snapshot(store, client, temporary_ref), ArtifactErrorCode.OBJECT_VERSION_CONFLICT)
    rejected(
        lambda: snapshot(store, client, replace(source.ref, content_version="other")),
        ArtifactErrorCode.OBJECT_VERSION_CONFLICT,
    )
    rejected(lambda: snapshot(store, client, source.ref, "short"), ArtifactErrorCode.VALIDATION_ERROR)
    assert objects.writes == writes
    assert ledger(database)[2] == 400


@on_both_stores
def test_one_request_key_names_one_source(store, client) -> None:  # noqa: ANN001
    first = durable(store, client)
    second = durable(store, client, "durable-key-2")
    snapshot(store, client, first.ref)

    rejected(lambda: snapshot(store, client, second.ref), ArtifactErrorCode.IDEMPOTENCY_CONFLICT)


@on_both_stores
def test_an_unknown_copy_holds_the_source_and_reconciles_to_one_version(database, store, client, objects) -> None:  # noqa: ANN001, F811
    source = durable(store, client)
    objects.lose_next_answer = True
    rejected(lambda: snapshot(store, client, source.ref), ArtifactErrorCode.STORAGE_UNAVAILABLE)
    rejected(
        lambda: store.delete(principal=client, object_id=source.ref.object_id), ArtifactErrorCode.OBJECT_HELD
    )
    assert ledger(database)[2] == 300

    copy = snapshot(store, client, source.ref)

    assert len(objects.versions(f"final/{copy.ref.object_id}")) == 1
    assert ledger(database)[2] == 300
    assert store.delete(principal=client, object_id=source.ref.object_id) is ArtifactState.DELETED


@on_both_stores
def test_a_refused_copy_can_be_retried_under_the_same_key(store, client, objects) -> None:  # noqa: ANN001
    source = durable(store, client)
    objects.refuse_next = True
    rejected(lambda: snapshot(store, client, source.ref), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    assert snapshot(store, client, source.ref).state is ArtifactState.AVAILABLE


@on_both_stores
def test_an_expired_snapshot_releases_the_source_and_keeps_its_key(make_repository, store, client, objects) -> None:  # noqa: ANN001, F811
    source = durable(store, client)
    short = S3ArtifactStore(make_repository(replace(LIMITS, reservation_ttl=timedelta(microseconds=1))), objects)
    objects.refuse_next = True
    rejected(lambda: snapshot(short, client, source.ref), ArtifactErrorCode.STORAGE_UNAVAILABLE)

    rejected(lambda: snapshot(store, client, source.ref), ArtifactErrorCode.UPLOAD_EXPIRED)
    assert store.delete(principal=client, object_id=source.ref.object_id) is ArtifactState.DELETED


@on_both_stores
def test_a_snapshot_is_not_an_upload_reservation(make_repository, store, client, objects) -> None:  # noqa: ANN001, F811
    source = durable(store, client)
    objects.refuse_next = True
    rejected(lambda: snapshot(store, client, source.ref), ArtifactErrorCode.STORAGE_UNAVAILABLE)
    repository = make_repository()
    copy_id = repository.begin_snapshot(client.user_id, source.ref, "snapshot-key-1").object_id

    for call in (repository.begin_upload, repository.begin_finalize):
        rejected(lambda: call(client.user_id, copy_id), ArtifactErrorCode.OBJECT_NOT_FOUND)
    rejected(
        lambda: repository.begin_snapshot(client.user_id, source.ref, "snapshot-key-1"),
        ArtifactErrorCode.UPLOAD_IN_PROGRESS,
    )
