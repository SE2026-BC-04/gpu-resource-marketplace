"""Upload/download, range, metadata, digest, copy, delete and path handling on the real backend."""

from __future__ import annotations

import base64
import hashlib
import os
import time

import pytest
from boto3.s3.transfer import TransferConfig
from botocore.exceptions import ClientError

from conftest import BUCKET, FINAL, STAGING, error_code, sha256_hex, status

MIB = 1024 * 1024


def b64_sha256(data: bytes) -> str:
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_upload_download_roundtrip_and_digest(admin, key):
    data = os.urandom(3 * MIB + 17)
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=data)
    got = admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read()
    assert sha256_hex(got) == sha256_hex(data) and len(got) == len(data)


def test_zero_byte_and_binary_content(admin, key):
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/empty-{key}", Body=b"")
    assert admin.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/empty-{key}")["Body"].read() == b""
    blob = bytes(range(256)) * 64
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/bin-{key}", Body=blob)
    assert admin.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/bin-{key}")["Body"].read() == blob


def test_range_reads(admin, key):
    data = bytes(i % 251 for i in range(100_000))
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=data)
    part = admin.get_object(Bucket=BUCKET, Key=obj, Range="bytes=1000-1999")
    assert part["Body"].read() == data[1000:2000] and part["ContentRange"] == "bytes 1000-1999/100000"
    assert admin.get_object(Bucket=BUCKET, Key=obj, Range="bytes=-10")["Body"].read() == data[-10:]
    assert admin.get_object(Bucket=BUCKET, Key=obj, Range="bytes=99990-")["Body"].read() == data[99990:]
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=BUCKET, Key=obj, Range="bytes=200000-300000")
    assert status(info.value) == 416


def test_metadata_roundtrip_and_head(admin, key):
    obj = f"{FINAL}/a/{key}"
    admin.put_object(
        Bucket=BUCKET,
        Key=obj,
        Body=b"meta",
        ContentType="application/x-gpm-test",
        Metadata={"owner": "tenant-a", "sha256": sha256_hex(b"meta")},
    )
    head = admin.head_object(Bucket=BUCKET, Key=obj)
    assert head["ContentLength"] == 4
    assert head["ContentType"] == "application/x-gpm-test"
    assert head["Metadata"] == {"owner": "tenant-a", "sha256": sha256_hex(b"meta")}
    assert head["LastModified"] and head["ETag"]


def test_sha256_checksum_is_verified_on_put(admin, key):
    data = b"checksum-me"
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=data, ChecksumSHA256=b64_sha256(data))
    assert admin.head_object(Bucket=BUCKET, Key=obj, ChecksumMode="ENABLED")["ChecksumSHA256"] == b64_sha256(data)
    with pytest.raises(ClientError) as info:
        admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/bad-{key}", Body=data, ChecksumSHA256=b64_sha256(b"other"))
    assert error_code(info.value) == "BadDigest"
    with pytest.raises(ClientError) as info:
        admin.head_object(Bucket=BUCKET, Key=f"{FINAL}/a/bad-{key}")
    assert status(info.value) == 404  # rejected upload left no object behind


def test_content_md5_mismatch_is_rejected(admin, key):
    with pytest.raises(ClientError) as info:
        admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}", Body=b"abc", ContentMD5=base64.b64encode(b"x" * 16).decode())
    assert error_code(info.value) == "BadDigest"


def test_single_put_etag_is_md5_but_digest_authority_is_sha256(admin, key):
    data = os.urandom(1024)
    obj = f"{FINAL}/a/{key}"
    etag = admin.put_object(Bucket=BUCKET, Key=obj, Body=data)["ETag"].strip('"')
    assert etag == hashlib.md5(data).hexdigest()  # holds only for single PUT; never rely on it for multipart


def test_multipart_etag_is_not_a_content_digest_and_bytes_survive(admin, key):
    data = os.urandom(12 * MIB)
    obj = f"{FINAL}/a/{key}"
    admin.upload_fileobj(
        __import__("io").BytesIO(data),
        BUCKET,
        obj,
        Config=TransferConfig(multipart_threshold=5 * MIB, multipart_chunksize=5 * MIB),
    )
    etag = admin.head_object(Bucket=BUCKET, Key=obj)["ETag"].strip('"')
    assert "-" in etag and etag != hashlib.md5(data).hexdigest()
    assert sha256_hex(admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read()) == sha256_hex(data)


def test_max_file_size_50mib_within_resource_bounds(backend, admin, key):
    data = os.urandom(50 * MIB)
    obj = f"{FINAL}/a/{key}"
    started = time.monotonic()
    admin.upload_fileobj(
        __import__("io").BytesIO(data), BUCKET, obj,
        Config=TransferConfig(multipart_threshold=8 * MIB, multipart_chunksize=8 * MIB, max_concurrency=4),
    )
    body = admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read()
    elapsed = time.monotonic() - started
    assert sha256_hex(body) == sha256_hex(data)
    assert elapsed < 120, f"50 MiB roundtrip took {elapsed:.1f}s"
    stats = backend.compose("ps", "-q", "seaweedfs").stdout.strip()
    import subprocess

    mem = subprocess.run(
        ["docker", "stats", "--no-stream", "--format", "{{.MemPerc}}", stats], capture_output=True, text=True, check=True
    ).stdout.strip().rstrip("%")
    assert float(mem) < 90, f"container memory {mem}% of its 1.5 GiB limit"


def test_server_side_copy_is_independent_of_the_source(admin, key):
    data = os.urandom(MIB)
    src, dst = f"{FINAL}/a/src-{key}", f"{FINAL}/a/dst-{key}"
    admin.put_object(Bucket=BUCKET, Key=src, Body=data, Metadata={"k": "v"}, ContentType="application/octet-stream")
    admin.copy_object(Bucket=BUCKET, Key=dst, CopySource={"Bucket": BUCKET, "Key": src})
    head = admin.head_object(Bucket=BUCKET, Key=dst)
    assert head["Metadata"] == {"k": "v"} and head["ContentLength"] == len(data)
    admin.delete_object(Bucket=BUCKET, Key=src)
    with pytest.raises(ClientError) as info:
        admin.head_object(Bucket=BUCKET, Key=src)
    assert status(info.value) == 404
    assert sha256_hex(admin.get_object(Bucket=BUCKET, Key=dst)["Body"].read()) == sha256_hex(data)


def test_copy_replace_metadata_and_overwrite_independence(admin, key):
    src, dst = f"{FINAL}/a/s-{key}", f"{FINAL}/a/d-{key}"
    admin.put_object(Bucket=BUCKET, Key=src, Body=b"one", Metadata={"state": "orig"})
    admin.copy_object(
        Bucket=BUCKET, Key=dst, CopySource={"Bucket": BUCKET, "Key": src},
        MetadataDirective="REPLACE", Metadata={"state": "snapshot"},
    )
    admin.put_object(Bucket=BUCKET, Key=src, Body=b"two")  # overwrite original
    assert admin.get_object(Bucket=BUCKET, Key=dst)["Body"].read() == b"one"
    assert admin.head_object(Bucket=BUCKET, Key=dst)["Metadata"] == {"state": "snapshot"}


def test_copy_of_missing_source_fails_without_creating_target(admin, key):
    with pytest.raises(ClientError) as info:
        admin.copy_object(Bucket=BUCKET, Key=f"{FINAL}/a/dst-{key}", CopySource={"Bucket": BUCKET, "Key": f"{FINAL}/a/none-{key}"})
    assert error_code(info.value) == "NoSuchKey"
    with pytest.raises(ClientError):
        admin.head_object(Bucket=BUCKET, Key=f"{FINAL}/a/dst-{key}")


def test_tenant_promotion_copy_staging_to_final_is_backend_only(tenant_a, admin, key):
    stage, final = f"{STAGING}/a/{key}", f"{FINAL}/a/{key}"
    tenant_a.put_object(Bucket=BUCKET, Key=stage, Body=b"staged")
    with pytest.raises(ClientError) as info:
        tenant_a.copy_object(Bucket=BUCKET, Key=final, CopySource={"Bucket": BUCKET, "Key": stage})
    assert status(info.value) == 403
    admin.copy_object(Bucket=BUCKET, Key=final, CopySource={"Bucket": BUCKET, "Key": stage})
    assert tenant_a.get_object(Bucket=BUCKET, Key=final)["Body"].read() == b"staged"


def test_delete_is_idempotent_and_removes_the_object(admin, key):
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"x")
    assert admin.delete_object(Bucket=BUCKET, Key=obj)["ResponseMetadata"]["HTTPStatusCode"] == 204
    assert admin.delete_object(Bucket=BUCKET, Key=obj)["ResponseMetadata"]["HTTPStatusCode"] == 204
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=BUCKET, Key=obj)
    assert error_code(info.value) == "NoSuchKey"
    assert obj not in {o["Key"] for o in admin.list_objects_v2(Bucket=BUCKET, Prefix=obj).get("Contents", [])}


def test_batch_delete_reports_each_key(admin, key):
    keys = [f"{FINAL}/a/batch-{key}-{i}" for i in range(5)]
    for k in keys:
        admin.put_object(Bucket=BUCKET, Key=k, Body=b"x")
    out = admin.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": k} for k in keys]})
    assert {d["Key"] for d in out["Deleted"]} == set(keys) and not out.get("Errors")


def test_listing_pagination_and_prefix(admin, key):
    prefix = f"{FINAL}/a/page-{key}/"
    for i in range(7):
        admin.put_object(Bucket=BUCKET, Key=f"{prefix}{i:02d}", Body=b"x")
    seen, token = [], None
    while True:
        kw = {"ContinuationToken": token} if token else {}
        page = admin.list_objects_v2(Bucket=BUCKET, Prefix=prefix, MaxKeys=3, **kw)
        seen += [o["Key"] for o in page.get("Contents", [])]
        token = page.get("NextContinuationToken")
        if not page["IsTruncated"]:
            break
    assert seen == [f"{prefix}{i:02d}" for i in range(7)]


@pytest.mark.parametrize(
    "bad_key",
    ["../escape", "staging/a/../../escape", "a/./b", "/leading", "a//b", "x" * 1100, "nul\x00byte"],
)
def test_path_abuse_keys_never_escape_the_tenant_prefix(tenant_a, admin, bad_key):
    """Whether rejected or stored literally, a hostile key must not land outside the caller's grant."""
    try:
        tenant_a.put_object(Bucket=BUCKET, Key=f"{STAGING}/a/{bad_key}", Body=b"x")
    except (ClientError, ValueError, Exception):  # noqa: BLE001 - SDK may refuse locally, backend may refuse remotely
        pass
    listed = {o["Key"] for o in admin.list_objects_v2(Bucket=BUCKET, MaxKeys=1000).get("Contents", [])}
    escaped = [k for k in listed if k.endswith("escape") and not k.startswith(f"{STAGING}/a/")]
    assert not escaped, escaped
    # a traversal that would resolve into tenant B's staging area must be refused
    with pytest.raises(ClientError) as info:
        tenant_a.put_object(Bucket=BUCKET, Key=f"{STAGING}/a/../b/escape", Body=b"x")
    assert status(info.value) in (400, 403)
    assert not [o for o in admin.list_objects_v2(Bucket=BUCKET, Prefix=f"{STAGING}/b/").get("Contents", []) if o["Key"].endswith("escape")]


def test_unicode_key_roundtrip(admin, key):
    obj = f"{FINAL}/a/tệp-{key}-日本.bin"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"u")
    assert admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read() == b"u"
