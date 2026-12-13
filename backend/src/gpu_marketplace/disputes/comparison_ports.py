"""Types of the dispute comparison port (C04A).

A caller passes identity only, never a claim or a reference, and gets back a match, a mismatch or a refusal. A refusal
is never a decision: the Dispute stays ``OPEN``. The adapter, its login, grants and view belong to ``B-DIS``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class DisputeSubject:
    """``result_id`` is ``disputes.signed_result_id``, the accepted receipt the Dispute is about."""

    dispute_id: UUID
    job_id: UUID
    result_id: UUID

    def __post_init__(self) -> None:
        if not all(type(value) is UUID for value in (self.dispute_id, self.job_id, self.result_id)):
            raise TypeError("dispute_id, job_id and result_id must be UUIDs")


class Comparison(StrEnum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"


class Refusal(StrEnum):
    SUBJECT_NOT_ELIGIBLE = "SUBJECT_NOT_ELIGIBLE"  # unknown or not OPEN
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    EVIDENCE_UNAVAILABLE = "EVIDENCE_UNAVAILABLE"  # receipt missing or not a valid V1 claim
    REFERENCE_UNAVAILABLE = "REFERENCE_UNAVAILABLE"
    REFERENCE_UNSUPPORTED = "REFERENCE_UNSUPPORTED"  # other algorithm version or malformed
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class Compared:
    subject: DisputeSubject
    comparison: Comparison

    def __post_init__(self) -> None:
        if type(self.subject) is not DisputeSubject or type(self.comparison) is not Comparison:
            raise TypeError("Compared takes a DisputeSubject and a Comparison")


@dataclass(frozen=True, slots=True)
class Refused:
    subject: DisputeSubject
    reason: Refusal

    def __post_init__(self) -> None:
        if type(self.subject) is not DisputeSubject or type(self.reason) is not Refusal:
            raise TypeError("Refused takes a DisputeSubject and a Refusal")


class DisputeComparisonPort(Protocol):
    def compare(self, subject: DisputeSubject) -> Compared | Refused: ...
