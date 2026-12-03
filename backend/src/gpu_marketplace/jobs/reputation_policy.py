"""Pure Phase 2 reputation classification for a verified Signed Result V1.

The value-based policy is the canonical GA-7 mapping intended for the TV2
finalizer after it imports this shared type. The receipt adapter remains for
existing callers. Neither function verifies provenance or performs persistence,
resource release, or aggregate updates.
"""

from dataclasses import dataclass
from enum import StrEnum

from gpu_marketplace.result_verification.verifier_v1 import VerifiedV1Receipt


class ReputationCategory(StrEnum):
    """Phase 2 contribution categories persisted by the owning UoW."""

    SUCCESS = "SUCCESS"
    WORKER_FAULT = "WORKER_FAULT"
    NONE = "NONE"


@dataclass(frozen=True, slots=True)
class FinalizationDecision:
    """Complete terminal decision shared with the transaction-scoped finalizer."""

    job_status: str
    job_failure_reason: str | None
    contribution_category: str

    def __post_init__(self) -> None:
        # Keep the neutral contract validation used by TV2's current consumer.
        if self.job_status not in ("COMPLETED", "FAILED"):
            raise ValueError("a verified result ends the Job COMPLETED or FAILED")
        if self.contribution_category not in ("SUCCESS", "WORKER_FAULT", "NONE"):
            raise ValueError("unknown contribution category")


def classify_verified_values(
    outcome: str,
    failure_reason: str | None,
) -> FinalizationDecision:
    """Map an already trusted/re-derived signed claim to the full terminal decision.

    This function is deterministic and side-effect free. It deliberately accepts
    exact built-in strings only: malformed or unsupported claims fail closed.
    ``SYSTEM_FAULT`` is a Manager fallback and is never a signed-result outcome.
    """
    if type(outcome) is not str or (failure_reason is not None and type(failure_reason) is not str):
        raise TypeError("outcome and failure_reason must be exact strings or None")

    claim = (outcome, failure_reason)
    if claim == ("SUCCESS", None):
        return FinalizationDecision("COMPLETED", None, "SUCCESS")
    if claim == ("FAILED", "WORKER_FAULT"):
        return FinalizationDecision("FAILED", "WORKER_FAULT", "WORKER_FAULT")
    if claim == ("FAILED", "JOB_FAULT"):
        return FinalizationDecision("FAILED", "JOB_FAULT", "NONE")
    raise ValueError("unsupported signed outcome/failure_reason")


def classify_verified_receipt(receipt: VerifiedV1Receipt) -> ReputationCategory:
    """Map a verified V1 claim to its initial contribution category.

    SYSTEM_FAULT is intentionally absent: it is a Manager deadline fallback
    without a signed Worker receipt and cannot enter this function. Rejected
    receipts and untyped values fail closed. The finalizer must still recheck
    provenance and locked state and enforce once-only persistence.
    """
    if type(receipt) is not VerifiedV1Receipt:
        raise TypeError("receipt must be a VerifiedV1Receipt")

    try:
        decision = classify_verified_values(receipt.outcome, receipt.failure_reason)
    except (TypeError, ValueError) as error:
        # Preserve the public receipt adapter's established fail-closed error.
        raise ValueError("verified receipt has an inconsistent signed outcome") from error
    return ReputationCategory(decision.contribution_category)
