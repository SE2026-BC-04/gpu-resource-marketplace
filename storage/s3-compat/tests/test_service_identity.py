"""Least privilege: what a non-Admin object credential can and cannot do, and what only Admin can."""

from __future__ import annotations

import datetime as dt

import pytest
from botocore.exceptions import ClientError

from conftest import BUCKET, FINAL, LOCK_BUCKET, VERSIONED_BUCKET, error_code, http, status


def refused(call) -> None:
    with pytest.raises(ClientError) as info:
        call()
    assert status(info.value) == 403, info.value.response["Error"]


def retained(admin, name: str, mode: str) -> str:
    return admin.put_object(
        Bucket=LOCK_BUCKET, Key=name, Body=b"r", ObjectLockMode=mode,
        ObjectLockRetainUntilDate=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1),
    )["VersionId"]


def test_service_identity_performs_the_object_primitives(service, key):
    src, dst = f"{FINAL}/a/{key}", f"{FINAL}/a/{key}-copy"
    service.put_object(Bucket=BUCKET, Key=src, Body=b"svc")
    assert service.get_object(Bucket=BUCKET, Key=src)["Body"].read() == b"svc"
    assert service.head_object(Bucket=BUCKET, Key=src)["ContentLength"] == 3
    service.copy_object(Bucket=BUCKET, Key=dst, CopySource={"Bucket": BUCKET, "Key": src})
    assert service.list_objects_v2(Bucket=BUCKET, Prefix=src)["KeyCount"] == 2
    service.delete_object(Bucket=BUCKET, Key=dst)
    upload = service.create_multipart_upload(Bucket=BUCKET, Key=dst)["UploadId"]
    service.upload_part(Bucket=BUCKET, Key=dst, UploadId=upload, PartNumber=1, Body=b"p")
    assert upload in {u["UploadId"] for u in service.list_multipart_uploads(Bucket=BUCKET, Prefix=dst)["Uploads"]}
    service.abort_multipart_upload(Bucket=BUCKET, Key=dst, UploadId=upload)
    version = service.put_object(Bucket=VERSIONED_BUCKET, Key=src, Body=b"v")["VersionId"]
    assert service.list_object_versions(Bucket=VERSIONED_BUCKET, Prefix=src)["Versions"]
    service.delete_object(Bucket=VERSIONED_BUCKET, Key=src, VersionId=version)


def test_service_identity_cannot_publish_or_administer(backend, service, key):
    obj = f"{FINAL}/a/{key}"
    service.put_object(Bucket=BUCKET, Key=obj, Body=b"x")
    policy = ('{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":"*",'
              f'"Action":"s3:GetObject","Resource":"arn:aws:s3:::{BUCKET}/*"}}]}}')
    for call in (
        lambda: service.put_object_acl(Bucket=BUCKET, Key=obj, ACL="public-read"),
        lambda: service.put_object(Bucket=BUCKET, Key=f"{obj}-p", Body=b"x", ACL="public-read"),
        lambda: service.put_bucket_acl(Bucket=BUCKET, ACL="public-read"),
        lambda: service.put_bucket_policy(Bucket=BUCKET, Policy=policy),
        lambda: service.put_bucket_versioning(Bucket=VERSIONED_BUCKET,
                                              VersioningConfiguration={"Status": "Suspended"}),
        lambda: service.put_bucket_lifecycle_configuration(Bucket=BUCKET, LifecycleConfiguration={"Rules": [
            {"ID": "x", "Status": "Enabled", "Filter": {"Prefix": "none/"}, "Expiration": {"Days": 1}}]}),
        lambda: service.create_bucket(Bucket=f"svc-made-{key}"),
        lambda: service.delete_bucket(Bucket=BUCKET),
    ):
        refused(call)
    assert http("GET", f"{backend.endpoint}/{BUCKET}/{obj}") == 403


def test_service_identity_cannot_bypass_retention_or_release_a_legal_hold(admin, service, key):
    for mode in ("GOVERNANCE", "COMPLIANCE"):
        name = f"{mode}-{key}"
        version = retained(admin, name, mode)
        refused(lambda: service.delete_object(
            Bucket=LOCK_BUCKET, Key=name, VersionId=version, BypassGovernanceRetention=True))
        assert admin.head_object(Bucket=LOCK_BUCKET, Key=name, VersionId=version)["ContentLength"] == 1
    name = f"hold-{key}"
    version = admin.put_object(Bucket=LOCK_BUCKET, Key=name, Body=b"h")["VersionId"]
    admin.put_object_legal_hold(Bucket=LOCK_BUCKET, Key=name, VersionId=version, LegalHold={"Status": "ON"})
    refused(lambda: service.put_object_legal_hold(
        Bucket=LOCK_BUCKET, Key=name, VersionId=version, LegalHold={"Status": "OFF"}))
    refused(lambda: service.delete_object(Bucket=LOCK_BUCKET, Key=name, VersionId=version))


def test_service_identity_cannot_set_retention_on_upload(service, key):
    """Limitation: writing Object Lock retention needs more than the object verbs granted here."""
    refused(lambda: retained(service, f"svc-set-{key}", "GOVERNANCE"))


def test_admin_identity_can_bypass_governance_but_not_compliance(admin, key):
    """Characterization: GOVERNANCE retention is not immutable against a privileged credential."""
    governed = retained(admin, f"gov-{key}", "GOVERNANCE")
    admin.delete_object(Bucket=LOCK_BUCKET, Key=f"gov-{key}", VersionId=governed, BypassGovernanceRetention=True)
    with pytest.raises(ClientError) as info:
        admin.get_object(Bucket=LOCK_BUCKET, Key=f"gov-{key}", VersionId=governed)
    assert error_code(info.value) == "NoSuchVersion"
    compliant = retained(admin, f"comp-{key}", "COMPLIANCE")
    refused(lambda: admin.delete_object(
        Bucket=LOCK_BUCKET, Key=f"comp-{key}", VersionId=compliant, BypassGovernanceRetention=True))
