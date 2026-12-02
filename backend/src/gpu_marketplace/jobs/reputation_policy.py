"""Pure Phase 2 reputation classification for a verified Signed Result V1.

This module classifies a verifier receipt only. It does not authorize Job
finalization, release resources, create a contribution row, or update lifetime
aggregates. Those effects remain owned by the transaction-scoped finalizer.
"""

from enum import StrEnum

from gpu_marketplace.result_verification.verifier_v1 import VerifiedV1Receipt


class ReputationCategory(StrEnum):
    """Phase 2 contribution categories persisted by the owning UoW."""

    SUCCESS = "SUCCESS"
    WORKER_FAULT = "WORKER_FAULT"
    NONE = "NONE"


def classify_verified_receipt(receipt: VerifiedV1Receipt) -> ReputationCategory:
    """Map a verified V1 claim to its initial contribution category.

    SYSTEM_FAULT is intentionally absent: it is a Manager deadline fallback
    without a signed Worker receipt and cannot enter this function. Rejected
    receipts and untyped values fail closed. The finalizer must still recheck
    provenance and locked state and enforce once-only persistence.
    """
    if type(receipt) is not VerifiedV1Receipt:
        raise TypeError("receipt must be a VerifiedV1Receipt")

    claim = (receipt.outcome, receipt.failure_reason)
    if claim == ("SUCCESS", None):
        return ReputationCategory.SUCCESS
    if claim == ("FAILED", "WORKER_FAULT"):
        return ReputationCategory.WORKER_FAULT
    if claim == ("FAILED", "JOB_FAULT"):
        return ReputationCategory.NONE
    raise ValueError("verified receipt has an inconsistent signed outcome")
