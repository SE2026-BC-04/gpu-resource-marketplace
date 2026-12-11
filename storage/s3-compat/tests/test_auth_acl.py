"""Authentication, private bucket and tenant/prefix access control against the real backend."""

from __future__ import annotations

import boto3
import pytest
from botocore.client import Config
from botocore.exceptions import ClientError

from conftest import BUCKET, FINAL, SCRATCH_BUCKET, STAGING, error_code, http, status


def denied(exc: ClientError) -> bool:
    return status(exc) == 403 and error_code(exc) in {"AccessDenied", "SignatureDoesNotMatch", "InvalidAccessKeyId"}


def test_valid_credentials_authenticate(backend, admin):
    assert BUCKET in {b["Name"] for b in admin.list_buckets()["Buckets"]}


def test_wrong_secret_is_rejected(backend, key):
    ident = backend.identities["backend"]
    bad = boto3.client(
        "s3",
        endpoint_url=backend.endpoint,
        aws_access_key_id=ident.access_key,
        aws_secret_access_key="0" * 48,
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
    )
    with pytest.raises(ClientError) as info:
        bad.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}", Body=b"x")
    assert error_code(info.value) == "SignatureDoesNotMatch" and status(info.value) == 403


def test_unknown_access_key_is_rejected(backend):
    bad = boto3.client(
        "s3",
        endpoint_url=backend.endpoint,
        aws_access_key_id="AKNOSUCHKEY00000000",
        aws_secret_access_key="1" * 48,
        region_name="us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"max_attempts": 1}),
    )
    with pytest.raises(ClientError) as info:
        bad.list_objects_v2(Bucket=BUCKET)
    assert status(info.value) == 403 and error_code(info.value) == "InvalidAccessKeyId"


def test_anonymous_cannot_read_write_or_list(backend, admin, key):
    obj = f"{FINAL}/a/{key}"
    admin.put_object(Bucket=BUCKET, Key=obj, Body=b"private")
    base = f"{backend.endpoint}/{BUCKET}"
    assert http("GET", f"{base}/{obj}") == 403
    assert http("HEAD", f"{base}/{obj}") == 403
    assert http("PUT", f"{base}/{FINAL}/a/anon-{key}", b"x") == 403
    assert http("DELETE", f"{base}/{obj}") == 403
    assert http("GET", f"{base}?list-type=2") == 403
    assert http("GET", f"{backend.endpoint}/") == 403
    assert admin.get_object(Bucket=BUCKET, Key=obj)["Body"].read() == b"private"  # anonymous DELETE had no effect


def test_buckets_are_private_by_default(admin):
    for bucket in (BUCKET, SCRATCH_BUCKET):
        grants = admin.get_bucket_acl(Bucket=bucket)["Grants"]
        assert grants and all(g["Grantee"].get("Type") == "CanonicalUser" for g in grants)
        assert not any("AllUsers" in g["Grantee"].get("URI", "") for g in grants)


def test_tenant_reads_and_writes_only_own_prefixes(tenant_a, tenant_b, admin, key):
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}", Body=b"a-final")
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/b/{key}", Body=b"b-final")
    tenant_a.put_object(Bucket=BUCKET, Key=f"{STAGING}/a/{key}", Body=b"a-stage")
    assert tenant_a.get_object(Bucket=BUCKET, Key=f"{STAGING}/a/{key}")["Body"].read() == b"a-stage"
    assert tenant_a.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}")["Body"].read() == b"a-final"
    # cross-tenant read, write, list, delete, head
    for call, kwargs in (
        (tenant_a.get_object, {"Key": f"{FINAL}/b/{key}"}),
        (tenant_a.head_object, {"Key": f"{FINAL}/b/{key}"}),
        (tenant_a.put_object, {"Key": f"{STAGING}/b/{key}", "Body": b"x"}),
        (tenant_a.delete_object, {"Key": f"{STAGING}/b/{key}"}),
        (tenant_b.get_object, {"Key": f"{STAGING}/a/{key}"}),
    ):
        with pytest.raises(ClientError) as info:
            call(Bucket=BUCKET, **kwargs)
        assert status(info.value) in (403,), (call.__name__, info.value.response["Error"])
    assert tenant_a.list_objects_v2(Bucket=BUCKET, Prefix=f"{FINAL}/a/")["KeyCount"] >= 1
    for prefix in (f"{FINAL}/b/", f"{STAGING}/b/", ""):
        with pytest.raises(ClientError) as info:
            tenant_a.list_objects_v2(Bucket=BUCKET, Prefix=prefix)
        assert status(info.value) == 403


def test_tenant_cannot_write_final_prefix(tenant_a, key):
    """Final objects are not user-writable: tenants may only stage; promotion is a backend action."""
    with pytest.raises(ClientError) as info:
        tenant_a.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}", Body=b"overwrite")
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        tenant_a.delete_object(Bucket=BUCKET, Key=f"{FINAL}/a/{key}")
    assert status(info.value) == 403


def test_tenant_cannot_cross_tenant_copy(tenant_a, admin, key):
    admin.put_object(Bucket=BUCKET, Key=f"{STAGING}/b/{key}", Body=b"b-private")
    with pytest.raises(ClientError) as info:
        tenant_a.copy_object(
            Bucket=BUCKET, Key=f"{STAGING}/a/{key}", CopySource={"Bucket": BUCKET, "Key": f"{STAGING}/b/{key}"}
        )
    assert status(info.value) == 403


def test_tenant_cannot_administer_buckets_or_acls(tenant_a, key):
    with pytest.raises(ClientError) as info:
        tenant_a.create_bucket(Bucket=f"tenant-made-{key}")
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        tenant_a.delete_bucket(Bucket=BUCKET)
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        tenant_a.put_bucket_acl(Bucket=BUCKET, ACL="public-read")
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        tenant_a.put_object(Bucket=BUCKET, Key=f"{STAGING}/a/pub-{key}", Body=b"x", ACL="public-read")
    assert status(info.value) == 403
    assert tenant_a.list_buckets()["Buckets"] == []  # no bucket-name disclosure


def test_read_only_identity_cannot_mutate(reader, admin, key):
    admin.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/ro-{key}", Body=b"ro")
    assert reader.get_object(Bucket=BUCKET, Key=f"{FINAL}/a/ro-{key}")["Body"].read() == b"ro"
    with pytest.raises(ClientError) as info:
        reader.put_object(Bucket=BUCKET, Key=f"{FINAL}/a/ro2-{key}", Body=b"x")
    assert status(info.value) == 403
    with pytest.raises(ClientError) as info:
        reader.delete_object(Bucket=BUCKET, Key=f"{FINAL}/a/ro-{key}")
    assert status(info.value) == 403


def test_admin_identity_can_publish_objects_so_it_must_stay_backend_only(backend, admin, key):
    """Characterization: the Admin identity CAN make a bucket public (ACL APIs are honoured).

    Consequence for B-STORE: the backend credential is the only holder of this power and the storage
    adapter must never call Put*Acl. Uses a scratch bucket so no other test sees a public object.
    """
    obj = f"leak-{key}"
    admin.put_object(Bucket=SCRATCH_BUCKET, Key=obj, Body=b"x")
    url = f"{backend.endpoint}/{SCRATCH_BUCKET}/{obj}"
    assert http("GET", url) == 403
    try:
        admin.put_object_acl(Bucket=SCRATCH_BUCKET, Key=obj, ACL="public-read")
        assert http("GET", url) == 200
    finally:
        admin.put_object_acl(Bucket=SCRATCH_BUCKET, Key=obj, ACL="private")
    assert http("GET", url) == 403
