"""P2E-17 pure reputation classification; no DB or finalization effects."""

from dataclasses import replace

import pytest

import fixtures_p2c16 as fx
from gpu_marketplace.jobs.reputation_policy import (
    ReputationCategory,
    classify_verified_receipt,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    VerifiedV1Receipt,
)


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        (fx.success_case(), ReputationCategory.SUCCESS),
        (fx.worker_fault_case(), ReputationCategory.WORKER_FAULT),
        (fx.job_fault_case(), ReputationCategory.NONE),
    ],
)
def test_verified_receipt_maps_to_phase2_contribution_category(case, expected):
    receipt = fx.verify_case(case)
    assert type(receipt) is VerifiedV1Receipt

    assert classify_verified_receipt(receipt) is expected


@pytest.mark.parametrize(
    ("outcome", "failure_reason"),
    [
        ("SUCCESS", "WORKER_FAULT"),
        ("FAILED", None),
        ("FAILED", "SYSTEM_FAULT"),
        ("UNKNOWN", None),
    ],
)
def test_inconsistent_verified_claim_fails_closed(outcome, failure_reason):
    receipt = fx.verify_case(fx.success_case())
    assert type(receipt) is VerifiedV1Receipt

    tampered = replace(receipt, outcome=outcome, failure_reason=failure_reason)
    with pytest.raises(ValueError, match="inconsistent signed outcome"):
        classify_verified_receipt(tampered)


def test_rejected_receipt_cannot_be_classified_as_a_contribution():
    rejected = fx.verify_case(fx.invalid_signature_case())
    assert type(rejected) is RejectedV1Receipt

    with pytest.raises(TypeError, match="VerifiedV1Receipt"):
        classify_verified_receipt(rejected)


def test_untyped_claim_cannot_be_classified():
    with pytest.raises(TypeError, match="VerifiedV1Receipt"):
        classify_verified_receipt({"outcome": "SUCCESS", "failure_reason": None})
