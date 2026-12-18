"""Versioned S3 operations for B-STORE, as proven by the B-S3 gate against the pinned SeaweedFS.

The bucket must be private and versioned, and the credential non-Admin. Every request is sent once: a retry inside the
client could create a version that nothing charged (``DEC-P3-BSTORE-INTERFACE-03``).

A failure is ``StoreRejected`` only when the store answered that it refused the request. Everything else is
``StoreUnknown``: the write may exist. Neither carries keys, content or the provider's text.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from typing import Any, BinaryIO, TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from gpu_marketplace.storage.ports import DOWNLOAD_CHUNK_BYTES

T = TypeVar("T")


class StoreRejected(Exception):
    """Refused by the store: nothing was created."""

    def __init__(self, *, digest_mismatch: bool = False) -> None:
        super().__init__("object store refused the request")
        self.digest_mismatch = digest_mismatch


class StoreUnknown(Exception):
    """No usable answer. A write may or may not exist."""

    def __init__(self) -> None:
        super().__init__("object store outcome unknown")


def s3_client(
    *, endpoint_url: str, access_key: str, secret_key: str, connect_timeout: float = 5, read_timeout: float = 30
) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries={"total_max_attempts": 1, "mode": "standard"},
        ),
    )


def _call(request: Callable[[], T]) -> T:
    try:
        return request()
    except ClientError as error:
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        code = error.response.get("Error", {}).get("Code", "")
        # 408 and 429 do not say that nothing was done.
        if 400 <= status < 500 and status not in (408, 429):
            raise StoreRejected(digest_mismatch=code in ("BadDigest", "XAmzContentSHA256Mismatch")) from None
        raise StoreUnknown() from None
    except BotoCoreError:
        raise StoreUnknown() from None


class S3ObjectStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    def put(self, key: str, body: BinaryIO, *, size: int, sha256: str, content_type: str) -> str:
        """The store verifies the checksum and keeps nothing on a mismatch. Returns the version id."""
        answer = _call(
            lambda: self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=body,
                ContentLength=size,
                ContentType=content_type,
                ChecksumSHA256=base64.b64encode(bytes.fromhex(sha256)).decode("ascii"),
            )
        )
        return _version(answer)

    def copy_once(self, source_key: str, source_version: str, key: str) -> str:
        """Create ``key`` from one exact source version unless it exists; either way return the version of ``key``."""
        try:
            answer = _call(
                lambda: self._client.copy_object(
                    Bucket=self._bucket,
                    Key=key,
                    CopySource={"Bucket": self._bucket, "Key": source_key, "VersionId": source_version},
                    IfNoneMatch="*",
                )
            )
        except StoreRejected as refused:
            try:
                existing = self.versions(key)
            except (StoreRejected, StoreUnknown):
                raise refused from None  # the copy itself created nothing
            if len(existing) != 1:
                raise
            return existing[0]
        return _version(answer)

    def read(self, key: str, version: str) -> Iterator[bytes]:
        body = _call(lambda: self._client.get_object(Bucket=self._bucket, Key=key, VersionId=version))["Body"]
        try:
            while chunk := _call(lambda: body.read(DOWNLOAD_CHUNK_BYTES)):
                yield chunk
        finally:
            body.close()

    def versions(self, key: str) -> list[str]:
        """Every version and delete marker of exactly this key."""

        def collect() -> list[str]:
            found: list[str] = []
            for page in self._client.get_paginator("list_object_versions").paginate(Bucket=self._bucket, Prefix=key):
                for row in [*page.get("Versions", ()), *page.get("DeleteMarkers", ())]:
                    if row["Key"] == key:
                        found.append(row["VersionId"])
            return found

        return _call(collect)

    def delete_version(self, key: str, version: str) -> None:
        _call(lambda: self._client.delete_object(Bucket=self._bucket, Key=key, VersionId=version))


def _version(answer: dict[str, Any]) -> str:
    version = answer.get("VersionId")
    if not version or version == "null":  # an unversioned bucket cannot pin content
        raise StoreUnknown()
    return version
