"""P2E-17 pure reputation classification; no DB or finalization effects."""

import ast
import inspect
from dataclasses import FrozenInstanceError, fields, replace
from typing import get_type_hints

import pytest

import fixtures_p2c16 as fx
import gpu_marketplace.jobs.reputation_policy as policy
from gpu_marketplace.jobs.reputation_policy import (
    FinalizationDecision,
    ReputationCategory,
    classify_verified_receipt,
    classify_verified_values,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    VerifiedV1Receipt,
)


@pytest.mark.parametrize(
    ("outcome", "failure_reason", "expected"),
    [
        (
            "SUCCESS",
            None,
            FinalizationDecision("COMPLETED", None, "SUCCESS"),
        ),
        (
            "FAILED",
            "WORKER_FAULT",
            FinalizationDecision("FAILED", "WORKER_FAULT", "WORKER_FAULT"),
        ),
        (
            "FAILED",
            "JOB_FAULT",
            FinalizationDecision("FAILED", "JOB_FAULT", "NONE"),
        ),
    ],
)
def test_verified_values_map_to_complete_terminal_decisions(
    outcome, failure_reason, expected
):
    decision = classify_verified_values(outcome, failure_reason)

    assert type(decision) is FinalizationDecision
    assert decision == expected
    assert classify_verified_values(outcome, failure_reason) == decision


def test_finalization_decision_matches_tv2_neutral_contract_shape():
    assert FinalizationDecision is policy.FinalizationDecision
    assert [field.name for field in fields(FinalizationDecision)] == [
        "job_status",
        "job_failure_reason",
        "contribution_category",
    ]
    assert get_type_hints(FinalizationDecision) == {
        "job_status": str,
        "job_failure_reason": str | None,
        "contribution_category": str,
    }

    decision = classify_verified_values("SUCCESS", None)
    assert not hasattr(decision, "__dict__")
    with pytest.raises(FrozenInstanceError):
        decision.job_status = "FAILED"


@pytest.mark.parametrize(
    ("job_status", "job_failure_reason", "contribution_category", "message"),
    [
        ("RUNNING", None, "SUCCESS", "COMPLETED or FAILED"),
        ("FAILED", "JOB_FAULT", "INVALID", "unknown contribution category"),
    ],
)
def test_finalization_decision_preserves_tv2_constructor_validation(
    job_status, job_failure_reason, contribution_category, message
):
    with pytest.raises(ValueError, match=message):
        FinalizationDecision(job_status, job_failure_reason, contribution_category)


@pytest.mark.parametrize(
    ("outcome", "failure_reason"),
    [
        ("SUCCESS", "WORKER_FAULT"),
        ("SUCCESS", "JOB_FAULT"),
        ("SUCCESS", "SYSTEM_FAULT"),
        ("FAILED", None),
        ("FAILED", "SYSTEM_FAULT"),
        ("FAILED", "UNKNOWN_FAULT"),
        ("UNKNOWN", None),
        ("", None),
    ],
)
def test_unapproved_signed_value_pairs_fail_closed(outcome, failure_reason):
    with pytest.raises(ValueError, match="unsupported signed outcome/failure_reason"):
        classify_verified_values(outcome, failure_reason)


@pytest.mark.parametrize(
    ("outcome", "failure_reason"),
    [
        (None, None),
        (True, None),
        (1, None),
        ("SUCCESS", False),
        ("FAILED", 7),
        ("FAILED", object()),
    ],
)
def test_untyped_values_are_rejected_without_coercion(outcome, failure_reason):
    with pytest.raises(TypeError, match="outcome and failure_reason must be exact strings"):
        classify_verified_values(outcome, failure_reason)


def test_receipt_wrapper_delegates_to_the_canonical_value_mapping(monkeypatch):
    receipt = fx.verify_case(fx.success_case())
    assert type(receipt) is VerifiedV1Receipt
    calls = []

    def canonical_spy(outcome, failure_reason):
        calls.append((outcome, failure_reason))
        return FinalizationDecision("FAILED", "WORKER_FAULT", "WORKER_FAULT")

    monkeypatch.setattr(policy, "classify_verified_values", canonical_spy)

    assert classify_verified_receipt(receipt) is ReputationCategory.WORKER_FAULT
    assert calls == [(receipt.outcome, receipt.failure_reason)]


def test_policy_module_does_not_import_database_or_repository_modules():
    module_ast = ast.parse(inspect.getsource(policy))
    imports = []
    for node in ast.walk(module_ast):
        if isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)

    assert not any(
        name == "sqlalchemy"
        or name.startswith("sqlalchemy.")
        or name.startswith("gpu_marketplace.repositories")
        for name in imports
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
