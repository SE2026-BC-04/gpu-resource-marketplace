"""B-STORE download contract for E-ATTACH consumers (PR #304): bounded reads, nested close, bounded total bytes.

These cases run the real ``S3ArtifactStore.download()`` over the real ``S3ObjectStore.read()`` with a fake S3 client.
The fake keeps a reference to every inner iterator it hands out, so a passing close cannot come from garbage
collection. No database or object store is needed.
"""

from __future__ import annotations

import hashlib
import io
import tracemalloc
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from botocore.exceptions import ReadTimeoutError
from botocore.response import StreamingBody
from urllib3.response import HTTPResponse

from gpu_marketplace.storage import ports
from gpu_marketplace.storage.artifact_store import S3ArtifactStore
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    AttachmentRef,
    ObjectManifest,
)
from gpu_marketplace.storage.s3_store import S3ObjectStore

OWNER = uuid4()
CHUNK = 64 * 1024


class Client:
    role = "CLIENT"
    user_id = OWNER


class Repository:
    def __init__(self, data: bytes) -> None:
        self.manifest = ObjectManifest(
            ref=AttachmentRef(
                object_id=uuid4(),
                content_version="v1",
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
            ),
            owner_id=OWNER,
            purpose=ArtifactPurpose.TEMP_JOB,
            state=ArtifactState.AVAILABLE,
            content_type="application/octet-stream",
            created_at=datetime(2026, 12, 18, tzinfo=UTC),
        )

    def get_manifest(self, owner_id: UUID, object_id: UUID) -> ObjectManifest:
        assert (owner_id, object_id) == (OWNER, self.manifest.ref.object_id)
        return self.manifest


class Body:
    """An S3 response body that records every read size and close."""

    def __init__(self, data: bytes, *, fail_after: int | None = None) -> None:
        self._data = io.BytesIO(data)
        self.amounts: list[int] = []
        self.close_calls = 0
        self._fail_after = fail_after

    def read(self, amount: int) -> bytes:
        self.amounts.append(amount)
        if self._fail_after is not None and len(self.amounts) > self._fail_after:
            raise ReadTimeoutError(endpoint_url="http://store.invalid")
        return self._data.read(amount)

    def close(self) -> None:
        self.close_calls += 1


class S3:
    def __init__(self, body: object) -> None:
        self.body = body
        self.requests = 0

    def get_object(self, **_: object) -> dict[str, object]:
        self.requests += 1
        return {"Body": self.body}


class RetainingObjects(S3ObjectStore):
    """Keeps every inner iterator alive, as a caller frame or a traceback could."""

    def __init__(self, client: S3) -> None:
        super().__init__(client, "bucket")
        self.opened: list[object] = []

    def read(self, key: str, version: str):
        inner = super().read(key, version)
        self.opened.append(inner)
        return inner


def build(
    data: bytes, served: bytes | None = None, **body: object
) -> tuple[S3ArtifactStore, Repository, S3, Body]:
    repository = Repository(data)
    raw = Body(data if served is None else served, **body)
    client = S3(raw)
    return (
        S3ArtifactStore(repository, RetainingObjects(client)),
        repository,
        client,
        raw,
    )  # type: ignore[arg-type]


def open_download(store: S3ArtifactStore, repository: Repository):
    return store.download(
        principal=Client(), object_id=repository.manifest.ref.object_id
    )


def test_closing_after_a_partial_read_closes_the_response_body() -> None:
    store, repository, _, body = build(b"a" * (3 * CHUNK))
    stream = open_download(store, repository)

    assert next(stream) == b"a" * CHUNK
    stream.close()

    assert body.close_calls == 1


def test_closing_before_the_first_read_opens_nothing() -> None:
    store, repository, client, body = build(b"a" * CHUNK)

    open_download(store, repository).close()

    assert (client.requests, body.close_calls) == (0, 0)


def test_a_complete_read_closes_the_body_once() -> None:
    data = bytes(range(256)) * 1000
    store, repository, _, body = build(data)

    assert b"".join(open_download(store, repository)) == data
    assert body.close_calls == 1


def test_a_read_failure_is_storage_unavailable_and_closes_the_body() -> None:
    store, repository, _, body = build(b"a" * (3 * CHUNK), fail_after=1)
    stream = open_download(store, repository)
    next(stream)

    with pytest.raises(ArtifactError) as raised:
        next(stream)

    assert raised.value.code is ArtifactErrorCode.STORAGE_UNAVAILABLE
    assert body.close_calls == 1


def test_same_length_wrong_bytes_are_a_digest_mismatch_and_close_the_body() -> None:
    store, repository, _, body = build(b"a" * CHUNK, served=b"b" * CHUNK)

    with pytest.raises(ArtifactError) as raised:
        b"".join(open_download(store, repository))

    assert raised.value.code is ArtifactErrorCode.DIGEST_MISMATCH
    assert body.close_calls == 1


def test_bytes_past_the_recorded_size_stop_the_read_at_once() -> None:
    declared = b"a" * (2 * CHUNK)
    store, repository, _, body = build(declared, served=declared + b"a" * (100 * CHUNK))
    received = 0

    with pytest.raises(ArtifactError) as raised:
        for chunk in open_download(store, repository):
            received += len(chunk)

    assert raised.value.code is ArtifactErrorCode.DIGEST_MISMATCH
    assert received <= len(declared)  # nothing past the recorded size is handed out
    assert len(body.amounts) == 3  # two full chunks, then the first byte too many
    assert body.close_calls == 1


def test_every_read_and_every_chunk_is_bounded_by_the_published_chunk_size() -> None:
    store, repository, _, body = build(bytes(range(256)) * (5 * CHUNK // 256 + 7))

    chunks = list(open_download(store, repository))

    assert ports.DOWNLOAD_CHUNK_BYTES == CHUNK
    assert set(body.amounts) == {ports.DOWNLOAD_CHUNK_BYTES}
    assert max(map(len, chunks)) <= ports.DOWNLOAD_CHUNK_BYTES


def test_one_advance_allocates_no_more_than_the_published_provider_peak() -> None:
    """The real botocore ``StreamingBody`` over a urllib3 response, as ``get_object`` returns it."""
    size = 4 * 1024 * 1024
    data = bytes(range(256)) * (size // 256)
    raw = HTTPResponse(
        body=io.BytesIO(data),
        preload_content=False,
        decode_content=False,
        headers={"content-length": str(size)},
    )
    store, repository, _, _ = build(data)
    store._objects._client.body = StreamingBody(raw, size)  # type: ignore[attr-defined]
    stream = open_download(store, repository)
    peak = 0
    tracemalloc.start()
    try:
        while True:
            tracemalloc.reset_peak()
            before, _ = tracemalloc.get_traced_memory()
            try:
                chunk = next(stream)
            except StopIteration:
                break
            peak = max(peak, tracemalloc.get_traced_memory()[1] - before)
            del chunk
    finally:
        tracemalloc.stop()

    assert 0 < peak <= ports.DOWNLOAD_PROVIDER_PEAK_BYTES
