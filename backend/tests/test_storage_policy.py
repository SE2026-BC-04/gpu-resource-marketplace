"""Pure B-STORE rules from the PROPOSED attachment port: no database, no object store."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from gpu_marketplace.storage import policy
from gpu_marketplace.storage.ports import (
    ArtifactError,
    ArtifactErrorCode as Code,
    ArtifactPurpose,
    ArtifactState as State,
    AttachmentRef,
    ObjectManifest,
    ReserveUpload,
)

REQUEST = ReserveUpload(
    purpose=ArtifactPurpose.TEMP_JOB,
    size_bytes=10,
    sha256="a" * 64,
    content_type="application/json",
    request_key="request-0001",
)
OWNER = uuid4()
MANIFEST = ObjectManifest(
    ref=AttachmentRef(object_id=uuid4(), content_version="v1", sha256="a" * 64, size_bytes=10),
    owner_id=OWNER,
    purpose=ArtifactPurpose.TEMP_JOB,
    state=State.AVAILABLE,
    content_type="application/json",
    created_at=datetime(2026, 12, 11, tzinfo=UTC),
)


def rejected(code: Code, call) -> None:
    with pytest.raises(ArtifactError) as caught:
        call()
    assert caught.value.code is code


@pytest.mark.parametrize("size", [1, 100])
def test_upload_request_within_the_file_limit_is_accepted(size):
    policy.validate_reserve(replace(REQUEST, size_bytes=size), max_file_bytes=100)


@pytest.mark.parametrize(
    "change",
    [
        {"size_bytes": 0},
        {"size_bytes": -1},
        {"size_bytes": 101},
        {"size_bytes": True},
        {"sha256": "A" * 64},
        {"sha256": "a" * 63},
        {"sha256": "g" * 64},
        {"content_type": ""},
        {"request_key": "short"},
        {"request_key": "k" * 129},
        {"request_key": "request 0001"},
        {"request_key": "requést-0001"},
        {"request_key": "request-0001\n"},
    ],
)
def test_invalid_upload_request_is_rejected(change):
    rejected(
        Code.VALIDATION_ERROR,
        lambda: policy.validate_reserve(replace(REQUEST, **change), max_file_bytes=100),
    )


def test_quota_allows_filling_exactly_to_the_limit():
    policy.check_quota(limit=100, used=60, reserved=30, requested=10)


def test_quota_counts_reserved_bytes():
    rejected(
        Code.QUOTA_EXCEEDED,
        lambda: policy.check_quota(limit=100, used=60, reserved=30, requested=11),
    )


@pytest.mark.parametrize("name", ["limit", "used", "reserved", "requested"])
def test_negative_quota_counter_is_a_programming_error(name):
    counters = {"limit": 100, "used": 0, "reserved": 0, "requested": 1, name: -1}
    with pytest.raises(ValueError):
        policy.check_quota(**counters)


ALLOWED = {
    (State.RESERVED, State.STAGING),
    (State.STAGING, State.VERIFYING),
    (State.VERIFYING, State.AVAILABLE),
    (State.RESERVED, State.DELETE_PENDING),
    (State.STAGING, State.DELETE_PENDING),
    (State.VERIFYING, State.DELETE_PENDING),
    (State.AVAILABLE, State.DELETE_PENDING),
    (State.DELETE_PENDING, State.DELETED),
}


@pytest.mark.parametrize("current", list(State))
@pytest.mark.parametrize("target", list(State))
def test_only_the_listed_lifecycle_transitions_are_allowed(current, target):
    if (current, target) in ALLOWED:
        policy.check_transition(current, target)
    else:
        rejected(
            Code.OBJECT_VERSION_CONFLICT,
            lambda: policy.check_transition(current, target),
        )


def test_owner_may_attach_the_exact_available_temp_object():
    policy.check_attachable(MANIFEST, client_id=OWNER, ref=MANIFEST.ref)


@pytest.mark.parametrize("state", [State.DELETE_PENDING, State.DELETED])
def test_another_users_object_looks_missing_in_every_state(state):
    rejected(
        Code.OBJECT_NOT_FOUND,
        lambda: policy.check_attachable(
            replace(MANIFEST, state=state), client_id=uuid4(), ref=MANIFEST.ref
        ),
    )


def test_deleted_object_looks_missing_to_its_owner():
    rejected(
        Code.OBJECT_NOT_FOUND,
        lambda: policy.check_attachable(
            replace(MANIFEST, state=State.DELETED), client_id=OWNER, ref=MANIFEST.ref
        ),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"state": State.RESERVED},
        {"state": State.STAGING},
        {"state": State.VERIFYING},
        {"state": State.DELETE_PENDING},
        {"purpose": ArtifactPurpose.DURABLE_USER},
    ],
)
def test_only_an_available_temp_object_is_attachable(change):
    rejected(
        Code.OBJECT_VERSION_CONFLICT,
        lambda: policy.check_attachable(
            replace(MANIFEST, **change), client_id=OWNER, ref=MANIFEST.ref
        ),
    )


@pytest.mark.parametrize(
    "change",
    [{"object_id": uuid4()}, {"content_version": "v2"}, {"sha256": "b" * 64}, {"size_bytes": 11}],
)
def test_attachment_must_match_the_stored_content_identity(change):
    rejected(
        Code.OBJECT_VERSION_CONFLICT,
        lambda: policy.check_attachable(
            MANIFEST, client_id=OWNER, ref=replace(MANIFEST.ref, **change)
        ),
    )
