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
    IntentFacts,
    IntentState,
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
        {"request_key": "requést-0001"},
        {"request_key": "request-0001\n"},
    ],
)
def test_invalid_upload_request_is_rejected(change):
    rejected(
        Code.VALIDATION_ERROR,
        lambda: policy.validate_reserve(replace(REQUEST, **change), max_file_bytes=100),
    )


def test_request_key_accepts_every_printable_ascii_like_job_submission():
    policy.validate_reserve(replace(REQUEST, request_key="request 0001"), max_file_bytes=100)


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


INTENT = IntentFacts(
    intent_id=uuid4(),
    client_id=OWNER,
    state=IntentState.PENDING,
    quote_published=False,
    deadline_passed=False,
)
OTHER_REF = replace(MANIFEST.ref, object_id=uuid4())


def pin(intent=INTENT, existing=None, client_id=OWNER):
    return policy.check_pinnable(
        intent, client_id=client_id, ref=MANIFEST.ref, existing=existing
    )


def test_open_intent_without_a_pin_needs_a_new_pin():
    assert pin() is False


@pytest.mark.parametrize(
    ("intent", "client_id"), [(None, OWNER), (INTENT, uuid4())], ids=["missing", "foreign"]
)
def test_missing_and_foreign_intents_look_the_same(intent, client_id):
    rejected(Code.INTENT_NOT_FOUND, lambda: pin(intent, MANIFEST.ref, client_id))


@pytest.mark.parametrize(
    "change", [{}, {"quote_published": True}, {"state": IntentState.ADMITTED}]
)
def test_same_pin_replays_even_after_the_intent_moved_on(change):
    assert pin(replace(INTENT, **change), MANIFEST.ref) is True


def test_pinned_intent_never_takes_another_attachment():
    rejected(Code.IDEMPOTENCY_CONFLICT, lambda: pin(existing=OTHER_REF))


@pytest.mark.parametrize(
    "change",
    [
        {"state": IntentState.ADMITTED},
        {"state": IntentState.ABORTED_NO_JOB},
        {"quote_published": True},
        {"deadline_passed": True},
    ],
)
def test_only_an_open_unquoted_intent_accepts_a_new_pin(change):
    rejected(Code.INTENT_NOT_PINNABLE, lambda: pin(replace(INTENT, **change)))


def test_fingerprint_identity_covers_every_field_of_the_ref():
    assert policy.attachment_identity(MANIFEST.ref) == {
        "object_id": str(MANIFEST.ref.object_id),
        "content_version": "v1",
        "sha256": "a" * 64,
        "size_bytes": 10,
    }


def test_fingerprint_marks_no_attachment_with_null():
    assert policy.attachment_identity(None) is None


def upload(state=State.RESERVED, expired=False, busy=False):
    policy.check_upload(state, expired=expired, busy=busy)


@pytest.mark.parametrize("state", [State.RESERVED, State.STAGING])
def test_upload_may_start_or_restart_before_finalize(state):
    upload(state)


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ({"state": State.VERIFYING}, Code.OBJECT_VERSION_CONFLICT),
        ({"state": State.AVAILABLE, "expired": True}, Code.OBJECT_VERSION_CONFLICT),
        ({"state": State.DELETE_PENDING}, Code.OBJECT_VERSION_CONFLICT),
        ({"state": State.DELETED}, Code.OBJECT_NOT_FOUND),
        ({"expired": True, "busy": True}, Code.UPLOAD_EXPIRED),
        ({"state": State.STAGING, "busy": True}, Code.UPLOAD_IN_PROGRESS),
    ],
)
def test_upload_rejections(case, code):
    rejected(code, lambda: upload(**case))


def finalize(state=State.STAGING, staged=True, expired=False, busy=False):
    return policy.check_finalize(state, staged=staged, expired=expired, busy=busy)


def test_finalize_of_a_staged_upload_promotes():
    assert finalize() is policy.FinalizeStep.PROMOTE


def test_finalize_of_an_interrupted_promotion_reconciles_even_after_expiry():
    assert finalize(State.VERIFYING, expired=True) is policy.FinalizeStep.RECONCILE


def test_finalize_replay_returns_the_manifest_even_after_expiry():
    assert finalize(State.AVAILABLE, expired=True) is policy.FinalizeStep.REPLAY


@pytest.mark.parametrize(
    ("case", "code"),
    [
        ({"state": State.RESERVED, "staged": False}, Code.OBJECT_VERSION_CONFLICT),
        ({"staged": False}, Code.OBJECT_VERSION_CONFLICT),
        ({"expired": True}, Code.UPLOAD_EXPIRED),
        ({"busy": True}, Code.UPLOAD_IN_PROGRESS),
        ({"state": State.VERIFYING, "busy": True}, Code.UPLOAD_IN_PROGRESS),
        ({"state": State.DELETE_PENDING}, Code.OBJECT_VERSION_CONFLICT),
        ({"state": State.DELETED}, Code.OBJECT_NOT_FOUND),
    ],
)
def test_finalize_rejections(case, code):
    rejected(code, lambda: finalize(**case))


@pytest.mark.parametrize("state", [s for s in State if s is not State.DELETED])
def test_unheld_object_may_be_deleted_in_any_live_state(state):
    policy.check_delete(state, pinned=False, copy_source=False)


@pytest.mark.parametrize("held", [{"pinned": True}, {"copy_source": True}])
def test_held_object_cannot_be_deleted(held):
    flags = {"pinned": False, "copy_source": False, **held}
    rejected(Code.OBJECT_HELD, lambda: policy.check_delete(State.AVAILABLE, **flags))


def test_deleting_a_deleted_object_looks_missing():
    rejected(
        Code.OBJECT_NOT_FOUND,
        lambda: policy.check_delete(State.DELETED, pinned=False, copy_source=False),
    )
