"""TV3-P2C-16 preparation: checks of the shared fixtures only.

Pure tests: no database, HTTP, Session, clock or thread. They show that each
fixture is what its label says it is. They are NOT evidence for any P2C-16
concurrency, crash, deadline or finalization case; those stay BLOCKED / NOT_RUN
(docs/development/handoffs/phase2/TV3_P2C16_CROSS_OWNER_MATRIX.md).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest

import fixtures_p2c16 as fx
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    RejectionCodeV1,
    VerifiedV1Receipt,
)
from gpu_marketplace.result_verification.wire_v1 import (
    SignedV1WireError,
    WireErrorCode,
    parse_signed_envelope_v1,
)

# Pinned so that a change of the test key, identifiers, serialization or signing is noticed.
SUCCESS_ENVELOPE_SHA256 = "79988a938a7e2e43541319b8b5ad85733e88e7bf3fe1831dd675ac44bd85099e"


def test_envelopes_are_byte_for_byte_deterministic() -> None:
    assert fx.success_case().raw == fx.success_case().raw
    assert hashlib.sha256(fx.success_case().raw).hexdigest() == SUCCESS_ENVELOPE_SHA256


@pytest.mark.parametrize(
    ("factory", "outcome", "failure_reason"),
    [
        (fx.success_case, "SUCCESS", None),
        (fx.worker_fault_case, "FAILED", "WORKER_FAULT"),
        (fx.job_fault_case, "FAILED", "JOB_FAULT"),
    ],
)
def test_valid_cases_verify_with_the_labelled_verdict(factory, outcome, failure_reason) -> None:
    case = factory()
    receipt = fx.verify_case(case)
    assert type(receipt) is VerifiedV1Receipt
    assert (receipt.outcome, receipt.failure_reason) == (outcome, failure_reason)
    assert receipt.envelope_sha256 == hashlib.sha256(case.raw).digest()
    assert (receipt.job_id, receipt.attempt_id) == (fx.JOB_ID, fx.ATTEMPT_ID)


@pytest.mark.parametrize(
    ("factory", "code"),
    [
        (fx.invalid_signature_case, RejectionCodeV1.INVALID_SIGNATURE),
        (fx.context_mismatch_case, RejectionCodeV1.CONTEXT_MISMATCH),
        (fx.unknown_key_case, RejectionCodeV1.UNKNOWN_KEY),
        (fx.key_worker_mismatch_case, RejectionCodeV1.KEY_WORKER_MISMATCH),
    ],
)
def test_rejected_cases_parse_but_are_rejected_with_the_labelled_code(factory, code) -> None:
    case = factory()
    parse_signed_envelope_v1(case.raw, **fx.LIMITS)  # ingress would admit these bytes
    receipt = fx.verify_case(case)
    assert type(receipt) is RejectedV1Receipt
    assert receipt.rejection_code is code


def test_malformed_envelope_is_a_wire_error() -> None:
    with pytest.raises(SignedV1WireError) as error:
        parse_signed_envelope_v1(fx.malformed_envelope(), **fx.LIMITS)
    assert error.value.code is WireErrorCode.DUPLICATE_MEMBER


def test_reencoded_pair_shares_result_id_and_signed_content_but_not_bytes() -> None:
    first, second = fx.same_result_id_reencoded_pair()
    assert first.raw != second.raw
    assert hashlib.sha256(first.raw).digest() != hashlib.sha256(second.raw).digest()
    assert json.loads(first.raw) == json.loads(second.raw)
    one, two = fx.verify_case(first), fx.verify_case(second)
    assert type(one) is type(two) is VerifiedV1Receipt
    assert one.result_id == two.result_id
    assert one.payload_jcs_raw == two.payload_jcs_raw
    assert one.signature_raw == two.signature_raw


def test_conflicting_pair_shares_result_id_but_signs_different_claims() -> None:
    first, second = fx.same_result_id_conflicting_pair()
    one, two = fx.verify_case(first), fx.verify_case(second)
    assert type(one) is type(two) is VerifiedV1Receipt
    assert one.result_id == two.result_id
    assert (one.job_id, one.attempt_id) == (two.job_id, two.attempt_id)
    assert (one.outcome, two.outcome) == ("SUCCESS", "FAILED")
    assert one.payload_jcs_raw != two.payload_jcs_raw


def test_two_result_ids_pair_is_two_valid_claims_for_one_attempt() -> None:
    first, second = fx.two_result_ids_pair()
    one, two = fx.verify_case(first), fx.verify_case(second)
    assert type(one) is type(two) is VerifiedV1Receipt
    assert one.result_id != two.result_id
    assert one.inbox_id != two.inbox_id
    assert (one.job_id, one.attempt_id) == (two.job_id, two.attempt_id)


def test_invalid_first_valid_later_sequence() -> None:
    cases = fx.invalid_then_valid_sequence(invalid_count=3)
    receipts = [fx.verify_case(case) for case in cases]
    assert [type(receipt) for receipt in receipts] == [RejectedV1Receipt] * 3 + [VerifiedV1Receipt]
    assert len({receipt.result_id for receipt in receipts}) == 4
    assert len({receipt.inbox_id for receipt in receipts}) == 4
    assert {receipt.job_id for receipt in receipts} == {fx.JOB_ID}


@pytest.mark.parametrize("invalid_count", [0, -1, True])
def test_invalid_first_sequence_needs_at_least_one_invalid(invalid_count) -> None:
    with pytest.raises(ValueError):
        fx.invalid_then_valid_sequence(invalid_count=invalid_count)


def test_deadline_instants_are_one_microsecond_around_the_deadline() -> None:
    deadline = datetime(2030, 1, 1, tzinfo=timezone.utc)
    instants = fx.deadline_instants(deadline)
    assert [(item.label, item.received_at - deadline, item.on_time) for item in instants] == [
        ("deadline-1us", timedelta(microseconds=-1), True),
        ("deadline", timedelta(0), False),
        ("deadline+1us", timedelta(microseconds=1), False),
    ]


def test_deadline_instants_refuse_a_naive_datetime() -> None:
    with pytest.raises(ValueError):
        fx.deadline_instants(datetime(2030, 1, 1))
