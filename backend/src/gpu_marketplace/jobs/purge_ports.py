"""Persistence port for the retention purge of one terminal Job (``DEC-P2B-CLOSEOUT-15``).

The Manager coordinates the purge; the provider behind this port runs it under the dedicated purge identity. Choosing
which Jobs to try, scheduling and wiring belong to the caller. The delete is final: there is no retry inside the port.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink


class PurgeStatus(StrEnum):
    PURGED = "PURGED"  # the delete committed
    NOT_FOUND = "NOT_FOUND"  # no such Job; nothing was written
    REFUSED = "REFUSED"  # a rule keeps the Job; nothing was written
    BUSY = "BUSY"  # a lock wait or deadlock; nothing was written, a later call may be made
    UNAVAILABLE = "UNAVAILABLE"  # the database or its configuration; nothing was committed
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"  # the COMMIT may be durable: reconcile, never resend blindly


class PurgeRefusal(StrEnum):
    NOT_TERMINAL = "NOT_TERMINAL"
    NOT_EXPIRED = "NOT_EXPIRED"  # less than 552 hours since terminal_at, by the database clock
    SECURITY_HELD = "SECURITY_HELD"
    FENCE_UNREADABLE = "FENCE_UNREADABLE"
    SETTLEMENT_HELD = "SETTLEMENT_HELD"
    ALLOCATION_ACTIVE = "ALLOCATION_ACTIVE"  # not released: nothing is released or repaired here
    LOCATOR_CHANGED = "LOCATOR_CHANGED"
    DISPUTE_HELD = "DISPUTE_HELD"  # an OPEN Dispute keeps the whole graph (trg_disputes_guard_delete)
    GUARD_REFUSED = "GUARD_REFUSED"  # the database delete guard, the last line of defence


class PurgeState(StrEnum):
    PRESENT = "PRESENT"
    ABSENT = "ABSENT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class PurgeOutcome:
    status: PurgeStatus
    reason: PurgeRefusal | None = None  # set exactly for REFUSED

    def __post_init__(self) -> None:
        if (self.status is PurgeStatus.REFUSED) != (self.reason is not None):
            raise ValueError("a reason belongs to REFUSED and only to it")

    @classmethod
    def purged(cls) -> PurgeOutcome:
        return cls(PurgeStatus.PURGED)

    @classmethod
    def not_found(cls) -> PurgeOutcome:
        return cls(PurgeStatus.NOT_FOUND)

    @classmethod
    def refused(cls, reason: PurgeRefusal) -> PurgeOutcome:
        return cls(PurgeStatus.REFUSED, reason)

    @classmethod
    def busy(cls) -> PurgeOutcome:
        return cls(PurgeStatus.BUSY)

    @classmethod
    def unavailable(cls) -> PurgeOutcome:
        return cls(PurgeStatus.UNAVAILABLE)

    @classmethod
    def outcome_unknown(cls) -> PurgeOutcome:
        return cls(PurgeStatus.OUTCOME_UNKNOWN)


class JobPurge(Protocol):
    """``report`` is the owner-issued one-shot cleanup sink of the call, published once before anything leaves.

    A cleanup fault or a failing sink never changes what is known about the ``COMMIT``. A process-control exception
    after a ``COMMIT`` carries the result as ``uow_commit``.
    """

    def purge(self, job_id: UUID, *, report: UowCleanupReportSink | None = None) -> PurgeOutcome:
        """Delete one expired terminal Job and everything that cascades from it, in one transaction."""
        ...

    def reconcile(self, job_id: UUID, *, report: UowCleanupReportSink | None = None) -> PurgeState:
        """Read only. After ``OUTCOME_UNKNOWN`` only ``PRESENT`` allows a new, fully rechecked ``purge``."""
        ...
