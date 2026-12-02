"""TV2-P2B-14 preparation: pins on the pinned dependencies that the Gate A decision rests on.

These tests pass today and prove **nothing about** ``finalize_one``, which does not exist. They show what a
verified receipt and the Inbox schema do and do not guarantee, and that the fixtures of the contract tests are
valid. The contract tests are in ``test_finalization_repository_contract_postgres.py``.
"""

from __future__ import annotations

import dataclasses
import json
import uuid
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.domain.evidence import ResultInbox, SignedResult
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    RejectionCodeV1,
    VerifiedV1Receipt,
    read_signed_key_id_v1,
)
from gpu_marketplace.result_verification.wire_v1 import extract_signed_parts_v1
from test_finalization_repository_support import (
    LIMITS,
    OTHER_DIGEST,
    add_candidate,
    manager_engine,  # noqa: F401 - pytest fixture
    manager_uow,
    payload_for,
    seed_running_job,
    signed_envelope,
    snapshot,
    verify,
)

# Carrier attribute, signed payload member, and a different value that still satisfies the signed_results CHECKs.
CARRIED_VALUES = [
    ("schema_version", "schema_version", "2"),
    ("outcome", "outcome", "FAILED"),
    ("failure_reason", "failure_reason", "WORKER_FAULT"),
    ("result_digest", "result_digest", OTHER_DIGEST),
    ("finished_at_wire", "finished_at", "2031-01-01T00:00:00.000000Z"),
    ("key_id", "key_id", "99999999-9999-4999-8999-999999999999"),
]


def _case(**overrides: object) -> tuple[bytes, str, dict]:
    ids = {name: str(uuid.uuid4()) for name in ("job_id", "attempt_id", "worker_id", "listing_id", "key_id")}
    payload = payload_for(**ids, **overrides)  # type: ignore[arg-type]
    return signed_envelope(payload), str(uuid.uuid4()), payload


@pytest.mark.parametrize(
    ("outcome", "reason"), [("SUCCESS", None), ("FAILED", "WORKER_FAULT"), ("FAILED", "JOB_FAULT")]
)
def test_the_signed_fixtures_are_accepted_by_the_pinned_verifier(outcome: str, reason: str | None) -> None:
    raw, inbox_id, payload = _case(outcome=outcome, failure_reason=reason)

    receipt = verify(raw, inbox_id, payload)

    assert type(receipt) is VerifiedV1Receipt
    assert (receipt.outcome, receipt.failure_reason) == (outcome, reason)


def test_a_fixture_with_a_broken_signature_is_a_definitive_rejection() -> None:
    _, inbox_id, payload = _case()

    receipt = verify(signed_envelope(payload, valid=False), inbox_id, payload)

    assert type(receipt) is RejectedV1Receipt
    assert receipt.rejection_code is RejectionCodeV1.INVALID_SIGNATURE


@pytest.mark.parametrize(("attribute", "member", "forged"), CARRIED_VALUES, ids=[v[0] for v in CARRIED_VALUES])
def test_a_modified_carried_value_leaves_every_b_if_07_equality_check_satisfied(
    attribute: str, member: str, forged: str
) -> None:
    """Gate A: identities, hash, signed payload and signature all still match the stored bytes."""
    raw, inbox_id, payload = _case()
    honest = verify(raw, inbox_id, payload)

    value: object = UUID(forged) if attribute == "key_id" else forged
    modified = dataclasses.replace(honest, **{attribute: value})

    for name in ("inbox_id", "result_id", "envelope_sha256", "job_id", "attempt_id", "worker_id", "listing_id"):
        assert getattr(modified, name) == getattr(honest, name)
    assert (modified.payload_jcs_raw, modified.signature_raw) == extract_signed_parts_v1(raw, **LIMITS)
    assert str(getattr(modified, attribute)) != str(json.loads(modified.payload_jcs_raw)[member])


def test_a_definitive_code_can_be_swapped_on_a_rejection_carrier() -> None:
    """Gate A companion: nothing on the carrier or the Inbox row reproduces the code without re-verifying."""
    _, inbox_id, payload = _case()
    honest = verify(signed_envelope(payload, valid=False), inbox_id, payload)

    modified = dataclasses.replace(honest, rejection_code=RejectionCodeV1.UNKNOWN_KEY)

    assert dataclasses.replace(modified, rejection_code=honest.rejection_code) == honest
    assert modified.rejection_code is not honest.rejection_code


def test_the_inbox_row_stores_none_of_the_carried_verdict_values_or_the_key_id() -> None:
    """So a locked recheck of ``key_id`` and of every carried value has to read the signed bytes."""
    inbox = set(ResultInbox.__table__.columns.keys())
    persisted_from_carrier = {"key_id", "schema_version", "outcome", "failure_reason", "result_digest"}
    persisted_from_carrier.add("finished_at_wire")

    assert persisted_from_carrier <= set(SignedResult.__table__.columns.keys())
    assert inbox.isdisjoint(persisted_from_carrier)


def test_the_key_id_can_be_re_derived_from_the_retained_bytes() -> None:
    raw, inbox_id, payload = _case()
    receipt = verify(raw, inbox_id, payload)

    assert read_signed_key_id_v1(raw, envelope_sha256=receipt.envelope_sha256, **LIMITS) == receipt.key_id


def test_the_contract_fixtures_seed_a_running_graph_the_native_manager_can_read(
    migrated_database_with_teardown: Engine, manager_engine: Engine  # noqa: F811
) -> None:
    with migrated_database_with_teardown.begin() as owner:
        job = seed_running_job(owner)
        candidate = add_candidate(owner, job)

    state = snapshot(migrated_database_with_teardown, job)
    assert state["job"][0]["status"] == "RUNNING"
    assert state["allocation"][0]["state"] == "ACTIVE"
    assert state["listing"][0]["allocated_gpu_count"] == 1
    assert [row["state"] for row in state["inbox"]] == ["PENDING"]
    assert state["signed"] == state["contribution"] == state["aggregate"] == []
    assert candidate.received_at < job.hard_deadline_at

    seen = manager_uow(manager_engine).read(
        lambda tx: tx.execute(
            text("SELECT current_user, session_user, count(*) FROM result_inbox WHERE id = :id"),
            {"id": candidate.inbox_id},
        ).one()
    )
    assert tuple(seen) == ("gpm_manager_app", "gpm_manager_app", 1)
