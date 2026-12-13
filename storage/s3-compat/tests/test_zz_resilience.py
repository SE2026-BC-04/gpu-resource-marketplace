"""Timeout, restart and persistence against the real container. Runs last: it disturbs the backend."""

from __future__ import annotations

import datetime as dt
import io
import os
import time

import pytest
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import BotoCoreError, ClientError

from conftest import BUCKET, FINAL, LOCK_BUCKET, VERSIONED_BUCKET, sha256_hex

MIB = 1024 * 1024
pytestmark = pytest.mark.disruptive


def test_client_times_out_when_backend_stalls_and_recovers(backend, key):
    client = backend.client("backend", read_timeout=2, connect_timeout=2, retries=1)
    client.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}", Body=b"before")
    backend.compose("pause", "seaweedfs")
    try:
        started = time.monotonic()
        with pytest.raises((BotoCoreError, ClientError)) as info:
            client.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}")
        elapsed = time.monotonic() - started
        assert not isinstance(info.value, ClientError), "a stalled backend must surface as a transport timeout"
        assert elapsed < 15, f"timeout not bounded: {elapsed:.1f}s"
    finally:
        backend.compose("unpause", "seaweedfs")
    backend.wait_ready()
    fresh = backend.client("backend")
    assert fresh.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}")["Body"].read() == b"before"


def test_connection_refused_while_stopped_is_a_fast_bounded_failure(backend):
    client = backend.client("backend", read_timeout=2, connect_timeout=2, retries=1)
    backend.compose("stop", "seaweedfs")
    try:
        started = time.monotonic()
        with pytest.raises(BotoCoreError):
            client.list_buckets()
        assert time.monotonic() - started < 15
    finally:
        backend.compose("start", "seaweedfs")
    backend.wait_ready()


def _seed(backend, key):
    admin = backend.client("backend")
    plain = os.urandom(2 * MIB + 5)
    big = os.urandom(12 * MIB)
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/plain-{key}", Body=plain, Metadata={"digest": sha256_hex(plain)})
    admin.upload_fileobj(io.BytesIO(big), BUCKET, f"{FINAL}/a/big-{key}",
                         Config=TransferConfig(multipart_threshold=5 * MIB, multipart_chunksize=5 * MIB))
    v1 = admin.put_object(Bucket=VERSIONED_BUCKET, Key=f"rv-{key}", Body=b"v1")["VersionId"]
    v2 = admin.put_object(Bucket=VERSIONED_BUCKET, Key=f"rv-{key}", Body=b"v2")["VersionId"]
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)
    locked = admin.put_object(Bucket=LOCK_BUCKET, Key=f"rl-{key}", Body=b"held", ObjectLockMode="COMPLIANCE",
                              ObjectLockRetainUntilDate=until)["VersionId"]
    return {"plain": plain, "big": big, "v1": v1, "v2": v2, "locked": locked}


def _verify(backend, key, seed):
    admin = backend.client("backend")
    plain = admin.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/plain-{key}")
    assert sha256_hex(plain["Body"].read()) == sha256_hex(seed["plain"])
    assert plain["Metadata"]["digest"] == sha256_hex(seed["plain"])
    assert sha256_hex(admin.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/big-{key}")["Body"].read()) == sha256_hex(seed["big"])
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=f"rv-{key}", VersionId=seed["v1"])["Body"].read() == b"v1"
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=f"rv-{key}")["Body"].read() == b"v2"
    head = admin.head_object(Bucket=LOCK_BUCKET, Key=f"rl-{key}", VersionId=seed["locked"])
    assert head["ObjectLockMode"] == "COMPLIANCE"
    with pytest.raises(ClientError) as info:
        admin.delete_object(Bucket=LOCK_BUCKET, Key=f"rl-{key}", VersionId=seed["locked"])
    assert info.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403
    # access control survives too: identities come from the mounted config, anonymous is still denied
    from conftest import http

    assert http("GET", f"{backend.endpoint}/{BUCKET}/{FINAL}/a/plain-{key}") == 403
    with pytest.raises(ClientError) as info:
        backend.client("tenant_a").get_object(Bucket=BUCKET, Key=f"{FINAL}/b/none")
    assert info.value.response["ResponseMetadata"]["HTTPStatusCode"] == 403


def test_data_survives_container_restart(backend, key):
    seed = _seed(backend, key)
    backend.compose("restart", "seaweedfs")
    backend.wait_ready()
    _verify(backend, key, seed)


def test_data_survives_container_recreate_with_the_same_volume(backend, key):
    seed = _seed(backend, key)
    backend.compose("down")  # removes containers and network, keeps the named volume
    backend.compose("up", "-d", "--wait", "--wait-timeout", "120")
    backend.wait_ready()
    _verify(backend, key, seed)


def test_incomplete_multipart_upload_survives_restart_and_can_be_cleaned(backend, key):
    admin = backend.client("backend")
    obj = f"{FINAL}/a/mp-{key}"
    upload = admin.create_multipart_upload(Bucket=BUCKET, Key=obj)["UploadId"]
    etag = admin.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=1, Body=os.urandom(5 * MIB))["ETag"]
    backend.compose("restart", "seaweedfs")
    backend.wait_ready()
    admin = backend.client("backend")
    assert upload in {u["UploadId"] for u in admin.list_multipart_uploads(Bucket=BUCKET, Prefix=obj).get("Uploads", [])}
    admin.complete_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload, MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": etag}]})
    assert admin.head_object(Bucket=BUCKET, Key=obj)["ContentLength"] == 5 * MIB
