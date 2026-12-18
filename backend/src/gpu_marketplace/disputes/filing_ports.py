"""Typed port of ``TX-OPEN-DISPUTE`` (B-DIS). Types only; the PostgreSQL adapter is ``repositories.dispute_filing``.

The caller passes the authenticated requester, the Job and the free text. It never passes a status, a decision, a
filing time or a receipt id: those come from the transaction. Whatever is refused wrote nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from gpu_marketplace.disputes.policy import FilingRefusal


@dataclass(frozen=True, slots=True)
class FilingRequest:
    requester_id: UUID
    job_id: UUID
    reason: str = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.requester_id) is not UUID or type(self.job_id) is not UUID:
            raise TypeError("requester_id and job_id must be UUIDs")
        # Trimming and the 1000 character limit are API validation (api-contract 10); the port only needs text.
        if type(self.reason) is not str or not self.reason:
            raise ValueError("reason must be a nonempty string")


@dataclass(frozen=True, slots=True)
class Filed:
    dispute_id: UUID
    job_id: UUID


@dataclass(frozen=True, slots=True)
class FilingRefused:
    reason: FilingRefusal


class DisputeFiling(Protocol):
    def file(self, request: FilingRequest) -> Filed | FilingRefused:
        """Insert one OPEN Dispute or refuse. Raises ``DependencyUnavailable`` for a storage fault, and
        ``CommitOutcomeUnknown`` when the COMMIT cannot be confirmed (the caller must not retry blindly: a retry
        returns ``ALREADY_FILED`` if the first commit was durable)."""
        ...
