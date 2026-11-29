"""PROPOSED Inbox port of the callback handler (B-IF-02), as a typing Protocol.

``ingest_signed_result`` is implemented later by the TV2 Inbox adapter (P2C-11). This module
contains types only: no database, SQL, clock or signature code. Every result type is
an immutable dataclass; the names follow ``P2B_UOW_INTERFACES.md`` B-IF-02 and are
``PROPOSED_FOR_ACK``. ``DependencyUnavailable`` is the port's own answer for an outage; a
``CommitOutcomeUnknown`` that the port could not reconcile is reported the same way to HTTP.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class UntrustedContext:
    """Identifiers CLAIMED by the callback envelope. None of them is authenticated.

    The port binds them against the persisted active attempt; the worker and listing
    identity that is finally trusted comes from the locked Job row, never from the body.
    """

    result_id: UUID
    job_id: UUID
    attempt_id: UUID
    worker_id: UUID


class IneligibleReason(str, Enum):
    UNBOUND = "unbound"
    NOT_RUNNING = "not_running"
    LATE = "late"


@dataclass(frozen=True, slots=True)
class Stored:
    inbox_id: UUID
    received_at: datetime


@dataclass(frozen=True, slots=True)
class ExactDuplicate:
    pass


@dataclass(frozen=True, slots=True)
class Collision:
    pass


@dataclass(frozen=True, slots=True)
class Ineligible:
    reason: IneligibleReason


@dataclass(frozen=True, slots=True)
class DependencyUnavailable:
    pass


@dataclass(frozen=True, slots=True)
class CommitOutcomeUnknown:
    pass


IngestOutcome = (
    Stored | ExactDuplicate | Collision | Ineligible | DependencyUnavailable | CommitOutcomeUnknown
)


class ResultIngressPort(Protocol):
    """``PROPOSED_FOR_ACK`` (TV2, TV5, TV1). Synchronous: the adapter uses synchronous transactions."""

    def ingest_signed_result(
        self, raw: bytes, ctx: UntrustedContext, listing_hint: UUID
    ) -> IngestOutcome: ...
