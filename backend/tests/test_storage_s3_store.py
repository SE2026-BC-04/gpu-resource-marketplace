"""``S3ObjectStore`` against the pinned SeaweedFS of ``storage/s3-compat``. NOT_RUN without an endpoint.

Set ``GPM_STORAGE_TEST_S3_ENDPOINT``, ``GPM_STORAGE_TEST_S3_ACCESS_KEY``, ``GPM_STORAGE_TEST_S3_SECRET_KEY`` and
``GPM_STORAGE_TEST_S3_BUCKET`` (an existing, versioned, disposable bucket).
"""

from __future__ import annotations

import hashlib
import io
import os
from uuid import uuid4

import pytest

from gpu_marketplace.storage.s3_store import S3ObjectStore, StoreRejected, s3_client

_NAMES = ("ENDPOINT", "ACCESS_KEY", "SECRET_KEY", "BUCKET")
pytestmark = pytest.mark.skipif(
    any(f"GPM_STORAGE_TEST_S3_{name}" not in os.environ for name in _NAMES),
    reason="NOT_RUN: no disposable S3 backend configured",
)


@pytest.fixture
def store() -> S3ObjectStore:
    values = {name: os.environ[f"GPM_STORAGE_TEST_S3_{name}"] for name in _NAMES}
    client = s3_client(
        endpoint_url=values["ENDPOINT"], access_key=values["ACCESS_KEY"], secret_key=values["SECRET_KEY"]
    )
    return S3ObjectStore(client, values["BUCKET"])


def put(store: S3ObjectStore, key: str, data: bytes, sha256: str | None = None) -> str:
    return store.put(
        key, io.BytesIO(data), size=len(data), sha256=sha256 or hashlib.sha256(data).hexdigest(),
        content_type="text/plain",
    )


def test_versions_conditional_promotion_and_exact_delete(store: S3ObjectStore) -> None:
    name = uuid4().hex
    staging, final = f"staging/{name}", f"final/{name}"
    first = put(store, staging, b"one")
    second = put(store, staging, b"two")

    promoted = store.copy_once(staging, first, final)
    again = store.copy_once(staging, second, final)

    assert again == promoted
    assert b"".join(store.read(final, promoted)) == b"one"
    assert set(store.versions(staging)) == {first, second}
    store.delete_version(staging, first)
    store.delete_version(staging, second)
    store.delete_version(final, promoted)
    assert store.versions(staging) == store.versions(final) == []


def test_a_wrong_checksum_is_a_definite_refusal_and_leaves_no_version(store: S3ObjectStore) -> None:
    key = f"staging/{uuid4().hex}"

    with pytest.raises(StoreRejected):
        put(store, key, b"data", sha256=hashlib.sha256(b"other").hexdigest())

    assert store.versions(key) == []
