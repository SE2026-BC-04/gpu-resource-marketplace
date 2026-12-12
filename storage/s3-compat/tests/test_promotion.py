"""Staging upload to immutable final object, using only S3 primitives (no B-STORE code, no database)."""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from conftest import BUCKET, FINAL, STAGING, VERSIONED_BUCKET, error_code, http, sha256_hex, status

ORIGINAL = b"verified snapshot bytes"
REPLAY = b"attacker bytes sent through the same still-valid URL"


def promote(service, source_key: str, source_version: str, final_key: str) -> str:
    """Create the final object from one exact source version, only if it does not exist yet."""
    return service.copy_object(
        Bucket=VERSIONED_BUCKET,
        Key=final_key,
        CopySource={"Bucket": VERSIONED_BUCKET, "Key": source_key, "VersionId": source_version},
        IfNoneMatch="*",
    )["VersionId"]


def test_replayed_staging_url_cannot_change_the_promoted_final_object(backend, tenant_a, tenant_b, service, key):
    stage, final = f"{STAGING}/a/{key}", f"{FINAL}/a/{key}"
    url = tenant_a.generate_presigned_url(
        "put_object", Params={"Bucket": VERSIONED_BUCKET, "Key": stage}, ExpiresIn=300
    )
    assert http("PUT", url, ORIGINAL) == 200
    source = service.head_object(Bucket=VERSIONED_BUCKET, Key=stage)["VersionId"]
    verified = service.get_object(Bucket=VERSIONED_BUCKET, Key=stage, VersionId=source)["Body"].read()
    assert sha256_hex(verified) == sha256_hex(ORIGINAL)
    final_version = promote(service, stage, source, final)

    assert http("PUT", url, REPLAY) == 200  # the URL is still valid: only staging gets a new version
    assert service.get_object(Bucket=VERSIONED_BUCKET, Key=stage)["Body"].read() == REPLAY

    def assert_final_unchanged() -> None:
        current = service.get_object(Bucket=VERSIONED_BUCKET, Key=final)
        assert current["VersionId"] == final_version
        assert sha256_hex(current["Body"].read()) == sha256_hex(ORIGINAL)
        listed = service.list_object_versions(Bucket=VERSIONED_BUCKET, Prefix=final)
        versions = [v["VersionId"] for v in listed["Versions"] if v["Key"] == final]  # the prefix also matches -again
        assert versions == [final_version]
        assert not [m for m in listed.get("DeleteMarkers", []) if m["Key"] == final]

    assert_final_unchanged()
    # copying by the verified version id still yields the verified bytes, not the replayed ones
    promote(service, stage, source, f"{final}-again")
    assert service.get_object(Bucket=VERSIONED_BUCKET, Key=f"{final}-again")["Body"].read() == ORIGINAL
    # a second promotion onto an existing final object is refused
    latest = service.head_object(Bucket=VERSIONED_BUCKET, Key=stage)["VersionId"]
    with pytest.raises(ClientError) as info:
        promote(service, stage, latest, final)
    assert error_code(info.value) == "PreconditionFailed"

    copy_source = {"Bucket": VERSIONED_BUCKET, "Key": stage, "VersionId": latest}
    for label, call in {
        "put": lambda: tenant_a.put_object(Bucket=VERSIONED_BUCKET, Key=final, Body=REPLAY),
        "copy": lambda: tenant_a.copy_object(Bucket=VERSIONED_BUCKET, Key=final, CopySource=copy_source),
        "delete": lambda: tenant_a.delete_object(Bucket=VERSIONED_BUCKET, Key=final),
        "delete_version": lambda: tenant_a.delete_object(Bucket=VERSIONED_BUCKET, Key=final, VersionId=final_version),
        "other_read": lambda: tenant_b.get_object(Bucket=VERSIONED_BUCKET, Key=final, VersionId=final_version),
        "other_stage_read": lambda: tenant_b.get_object(Bucket=VERSIONED_BUCKET, Key=stage, VersionId=source),
        "other_copy": lambda: tenant_b.copy_object(
            Bucket=VERSIONED_BUCKET, Key=f"{STAGING}/b/{key}", CopySource=copy_source
        ),
    }.items():
        with pytest.raises(ClientError) as info:
            call()
        assert status(info.value) == 403, label
    assert_final_unchanged()
    assert tenant_a.get_object(Bucket=VERSIONED_BUCKET, Key=final)["Body"].read() == ORIGINAL


@pytest.mark.parametrize("bucket", [BUCKET, VERSIONED_BUCKET])
def test_conditional_copy_and_put_are_enforced(service, key, bucket):
    """CopySourceIfMatch and If-None-Match: usable for snapshots when a source is not versioned."""
    source, target = f"{STAGING}/a/{key}", f"{FINAL}/a/{key}"
    verified = service.put_object(Bucket=bucket, Key=source, Body=ORIGINAL)["ETag"]
    current = service.put_object(Bucket=bucket, Key=source, Body=REPLAY)["ETag"]
    copy_source = {"Bucket": bucket, "Key": source}
    with pytest.raises(ClientError) as info:
        service.copy_object(Bucket=bucket, Key=target, CopySource=copy_source, CopySourceIfMatch=verified)
    assert error_code(info.value) == "PreconditionFailed"
    with pytest.raises(ClientError) as info:
        service.head_object(Bucket=bucket, Key=target)
    assert status(info.value) == 404
    service.copy_object(Bucket=bucket, Key=target, CopySource=copy_source, CopySourceIfMatch=current,
                        IfNoneMatch="*")
    for overwrite in (
        lambda: service.put_object(Bucket=bucket, Key=target, Body=ORIGINAL, IfNoneMatch="*"),
        lambda: service.copy_object(Bucket=bucket, Key=target, CopySource=copy_source, IfNoneMatch="*"),
    ):
        with pytest.raises(ClientError) as info:
            overwrite()
        assert error_code(info.value) == "PreconditionFailed"
    assert service.get_object(Bucket=bucket, Key=target)["Body"].read() == REPLAY
