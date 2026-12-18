"""The comparison rule (C04A). Pure: no database, no clock, no logging.

It is the only copy of the rule. An adapter behind ``DisputeComparisonPort`` calls it after reading the rows, and the
dispute resolution may call it inside its own transaction. Neither input carries the reference seed, and no field of
either appears in a ``repr``, a result or an error.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass, field
from uuid import UUID

from gpu_marketplace.disputes.comparison_ports import (
    Compared,
    Comparison,
    DisputeSubject,
    Refusal,
    Refused,
)
from gpu_marketplace.jobs.reference import ALGORITHM_VERSION
from gpu_marketplace.jobs.reputation_policy import (
    ReputationCategory,
    classify_verified_values,
)

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")

# Revision of the rule below. A verdict is bound to it; change it with every change of the rule.
COMPARISON_RULE_REVISION = "c04a-1"


@dataclass(frozen=True, slots=True)
class ReceiptFields:
    """The accepted receipt as stored in ``signed_results``. No signature is verified again."""

    job_id: UUID
    result_id: UUID
    outcome: str = field(repr=False)
    failure_reason: str | None = field(repr=False)
    result_digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ReferenceFields:
    """The row of ``simulation_references`` without ``seed_value``."""

    job_id: UUID
    algorithm_version: str = field(repr=False)
    expected_outcome: str = field(repr=False)
    expected_failure_reason: str | None = field(repr=False)
    expected_digest: str = field(repr=False)


def category(outcome: str, failure_reason: str | None) -> ReputationCategory:
    """Contribution category of an outcome, by the same mapping the finalizer uses.

    Raises ``ValueError`` or ``TypeError`` for a pair that is not a signed-result outcome.
    """
    return ReputationCategory(classify_verified_values(outcome, failure_reason).contribution_category)


def _well_formed(outcome: str, failure_reason: str | None, digest: str) -> bool:
    try:
        category(outcome, failure_reason)
    except (TypeError, ValueError):
        return False
    return type(digest) is str and _DIGEST.fullmatch(digest) is not None


def compare_fields(
    subject: DisputeSubject,
    receipt: ReceiptFields | None,
    reference: ReferenceFields | None,
) -> Compared | Refused:
    """``MATCH`` only if outcome, failure reason and result digest all equal the reference."""
    if receipt is None:
        return Refused(subject, Refusal.EVIDENCE_UNAVAILABLE)
    if (receipt.job_id, receipt.result_id) != (subject.job_id, subject.result_id):
        return Refused(subject, Refusal.IDENTITY_MISMATCH)
    if reference is None:
        return Refused(subject, Refusal.REFERENCE_UNAVAILABLE)
    if reference.job_id != subject.job_id:
        return Refused(subject, Refusal.IDENTITY_MISMATCH)
    if not _well_formed(receipt.outcome, receipt.failure_reason, receipt.result_digest):
        return Refused(subject, Refusal.EVIDENCE_UNAVAILABLE)
    if reference.algorithm_version != ALGORITHM_VERSION or not _well_formed(
        reference.expected_outcome, reference.expected_failure_reason, reference.expected_digest
    ):
        return Refused(subject, Refusal.REFERENCE_UNSUPPORTED)

    # Every field is compared, so the time taken does not depend on which one differs.
    equal = [
        hmac.compare_digest(claimed.encode(), expected.encode())
        for claimed, expected in (
            (receipt.outcome, reference.expected_outcome),
            (receipt.failure_reason or "", reference.expected_failure_reason or ""),
            (receipt.result_digest, reference.expected_digest),
        )
    ]
    return Compared(subject, Comparison.MATCH if all(equal) else Comparison.MISMATCH)
