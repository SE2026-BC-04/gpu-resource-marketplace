"""Versioning/exact-version delete, object lock, presigned URL TTL and multipart lifecycle (real backend)."""

from __future__ import annotations

import datetime as dt
import os
import time

import pytest
from botocore.exceptions import ClientError

from conftest import BUCKET, FINAL, LOCK_BUCKET, STAGING, VERSIONED_BUCKET, error_code, http, sha256_hex, status

MIB = 1024 * 1024


def test_exact_version_delete_makes_that_version_unreadable_through_s3(admin, key):
    obj = f"v-{key}"
    v1 = admin.put_object(Bucket=VERSIONED_BUCKET, Key=obj, Body=b"one")["VersionId"]
    v2 = admin.put_object(Bucket=VERSIONED_BUCKET, Key=obj, Body=b"two")["VersionId"]
    assert v1 != v2
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=v1)["Body"].read() == b"one"
    admin.delete_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=v1)
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=v1)
    assert error_code(info.value) == "NoSuchVersion"
    listed = admin.list_object_versions(Bucket=VERSIONED_BUCKET, Prefix=obj)
    assert [v["VersionId"] for v in listed["Versions"]] == [v2]
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj)["Body"].read() == b"two"


def test_plain_delete_only_adds_a_marker_and_keeps_versions(admin, key):
    obj = f"m-{key}"
    v1 = admin.put_object(Bucket=VERSIONED_BUCKET, Key=obj, Body=b"keep")["VersionId"]
    admin.delete_object(Bucket=VERSIONED_BUCKET, Key=obj)
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj)
    assert status(info.value) == 404
    listed = admin.list_object_versions(Bucket=VERSIONED_BUCKET, Prefix=obj)
    assert listed.get("DeleteMarkers"), "plain delete must create a delete marker"
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=v1)["Body"].read() == b"keep"
    # versions AND markers disappear from the S3 view only when deleted by exact id (disk reclaim unmeasured)
    for item in listed["Versions"] + listed["DeleteMarkers"]:
        admin.delete_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=item["VersionId"])
    after = admin.list_object_versions(Bucket=VERSIONED_BUCKET, Prefix=obj)
    assert not after.get("Versions") and not after.get("DeleteMarkers")


def test_overwrite_creates_new_version_and_old_bytes_stay_addressable(admin, key):
    obj = f"o-{key}"
    first = admin.put_object(Bucket=VERSIONED_BUCKET, Key=obj, Body=b"immutable-original")["VersionId"]
    admin.put_object(Bucket=VERSIONED_BUCKET, Key=obj, Body=b"overwritten")
    assert admin.get_object(Bucket=VERSIONED_BUCKET, Key=obj, VersionId=first)["Body"].read() == b"immutable-original"


def test_object_lock_blocks_deleting_a_retained_version(admin, key):
    obj = f"lock-{key}"
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
    version = admin.put_object(
        Bucket=LOCK_BUCKET, Key=obj, Body=b"evidence", ObjectLockMode="GOVERNANCE", ObjectLockRetainUntilDate=until
    )["VersionId"]
    with pytest.raises(ClientError) as info:
        admin.delete_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)
    assert status(info.value) == 403
    assert admin.get_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)["Body"].read() == b"evidence"
    head = admin.head_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)
    assert head["ObjectLockMode"] == "GOVERNANCE" and head["ObjectLockRetainUntilDate"] > dt.datetime.now(dt.timezone.utc)
    # overwriting writes a NEW version; the retained one is untouched
    admin.put_object(Bucket=LOCK_BUCKET, Key=obj, Body=b"newer")
    assert admin.get_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)["Body"].read() == b"evidence"


def test_object_lock_legal_hold_blocks_delete_until_released(admin, key):
    obj = f"hold-{key}"
    version = admin.put_object(Bucket=LOCK_BUCKET, Key=obj, Body=b"held")["VersionId"]
    admin.put_object_legal_hold(Bucket=LOCK_BUCKET, Key=obj, VersionId=version, LegalHold={"Status": "ON"})
    with pytest.raises(ClientError) as info:
        admin.delete_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)
    assert status(info.value) == 403
    admin.put_object_legal_hold(Bucket=LOCK_BUCKET, Key=obj, VersionId=version, LegalHold={"Status": "OFF"})
    admin.delete_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=LOCK_BUCKET, Key=obj, VersionId=version)
    assert error_code(info.value) == "NoSuchVersion"


def test_presigned_get_works_for_holder_and_is_bound_to_request(backend, admin, key):
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"presigned")
    url = admin.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": obj}, ExpiresIn=300)
    assert http("GET", url) == 200
    assert http("GET", url.replace(f"/{key}?", f"/{key}x?")) == 403          # different object
    assert http("GET", url.replace("X-Amz-Expires=300", "X-Amz-Expires=900")) == 403  # extended TTL
    assert http("PUT", url, b"x") == 403                                     # method-bound
    assert http("GET", url.split("&X-Amz-Signature=")[0]) in (400, 403)      # signature stripped


def test_presigned_url_cannot_exceed_issuer_authority(tenant_a, admin, key):
    other = f"{STAGING}/b/{key}"
    admin.put_object(Bucket=BUCKET, Key=other, Body=b"b-private")
    url = tenant_a.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": other}, ExpiresIn=300)
    assert http("GET", url) == 403
    put = tenant_a.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": f"{STAGING}/b/{key}-w"}, ExpiresIn=300)
    assert http("PUT", put, b"x") == 403
    ok = tenant_a.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": f"{STAGING}/a/{key}-w"}, ExpiresIn=300)
    assert http("PUT", ok, b"x") == 200


def test_presigned_ttl_is_enforced_within_a_bounded_grace(admin, key):
    """Measured behaviour, not AWS-exact: the URL works inside its TTL and is dead shortly after it.

    The design already forbids claiming immediate revocation (proxy for strict access-time auth); this
    pins the observed grace so an upgrade that widens it fails the gate.
    """
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"ttl")
    ttl = 2
    url = admin.generate_presigned_url("get_object", Params={"Bucket": BUCKET, "Key": obj}, ExpiresIn=ttl)
    issued = time.monotonic()
    assert http("GET", url) == 200
    dead_after = None
    while time.monotonic() - issued < ttl + 20:
        if http("GET", url) == 403:
            dead_after = time.monotonic() - issued
            break
        time.sleep(0.5)
    assert dead_after is not None, "presigned URL still valid 20s past its TTL"
    assert dead_after >= ttl - 1.5, f"URL died at {dead_after:.1f}s, before its {ttl}s TTL"
    assert dead_after <= ttl + 12, f"grace beyond TTL too large: {dead_after:.1f}s for ttl={ttl}s"


def test_expired_presigned_put_is_refused(admin, key):
    """Expiry evidence only. Staging-to-final immutability is proven in test_promotion.py."""
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"final-bytes")
    url = admin.generate_presigned_url("put_object", Params={"Bucket": BUCKET, "Key": obj}, ExpiresIn=1)
    time.sleep(12)
    assert http("PUT", url, b"stale-writer") == 403
    assert admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read() == b"final-bytes"


def test_multipart_complete_and_part_integrity(admin, key):
    obj = f"{FINAL}/a/{key}"
    parts_data = [os.urandom(5 * MIB), os.urandom(5 * MIB), os.urandom(123)]
    upload = admin.create_multipart_upload(Bucket=BUCKET, Key=obj)["UploadId"]
    done = []
    for number, chunk in enumerate(parts_data, start=1):
        etag = admin.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=number, Body=chunk)["ETag"]
        done.append({"PartNumber": number, "ETag": etag})
    assert [p["PartNumber"] for p in admin.list_parts(Bucket=BUCKET, Key=obj, UploadId=upload)["Parts"]] == [1, 2, 3]
    with pytest.raises(ClientError):
        admin.head_object(Bucket=BUCKET, Key=obj)  # invisible until complete
    admin.complete_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload, MultipartUpload={"Parts": done})
    assert sha256_hex(admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read()) == sha256_hex(b"".join(parts_data))
    assert upload not in {u["UploadId"] for u in admin.list_multipart_uploads(Bucket=BUCKET).get("Uploads", [])}


def test_multipart_abort_leaves_no_object_and_no_listed_upload(admin, key):
    obj = f"{FINAL}/a/{key}"
    upload = admin.create_multipart_upload(Bucket=BUCKET, Key=obj)["UploadId"]
    admin.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=1, Body=os.urandom(5 * MIB))
    assert upload in {u["UploadId"] for u in admin.list_multipart_uploads(Bucket=BUCKET, Prefix=obj).get("Uploads", [])}
    admin.abort_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload)
    assert upload not in {u["UploadId"] for u in admin.list_multipart_uploads(Bucket=BUCKET, Prefix=obj).get("Uploads", [])}
    with pytest.raises(ClientError) as info:
        admin.head_object(Bucket=BUCKET, Key=obj)
    assert status(info.value) == 404
    with pytest.raises(ClientError) as info:
        admin.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=2, Body=b"late")
    assert error_code(info.value) == "NoSuchUpload"


def test_orphan_multipart_is_discoverable_for_cleanup(admin, key):
    obj = f"{STAGING}/a/orphan-{key}"
    upload = admin.create_multipart_upload(Bucket=BUCKET, Key=obj)["UploadId"]
    admin.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=1, Body=os.urandom(5 * MIB))
    found = [u for u in admin.list_multipart_uploads(Bucket=BUCKET, Prefix=f"{STAGING}/a/orphan-").get("Uploads", []) if u["UploadId"] == upload]
    assert found and found[0]["Key"] == obj and found[0]["Initiated"]
    admin.abort_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload)


def test_tenant_cannot_touch_another_tenants_multipart_upload(tenant_a, tenant_b, key):
    obj = f"{STAGING}/a/{key}"
    upload = tenant_a.create_multipart_upload(Bucket=BUCKET, Key=obj)["UploadId"]
    with pytest.raises(ClientError) as info:
        tenant_b.upload_part(Bucket=BUCKET, Key=obj, UploadId=upload, PartNumber=1, Body=b"x" * 10)
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        tenant_b.abort_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload)
    assert status(info.value) == 403
    tenant_a.abort_multipart_upload(Bucket=BUCKET, Key=obj, UploadId=upload)
