"""Inbox port of the callback handler (B-IF-02/03/04), as a typing Protocol.

The TV2 Inbox adapter implements it later. This module contains types only: no database,
query, clock or signature code. Names follow ``P2B_UOW_INTERFACES.md``:

* ``B-IF-02``: ``ingest_signed_result(raw, ctx, listing_hint)`` and the outcomes ``Stored``,
  ``ExactDuplicate``, ``Collision`` and ``Ineligible(reason)``. Section 1 item 6 of the same
  document makes ``DependencyUnavailable`` and ``CommitOutcomeUnknown`` exceptions.
* ``B-IF-03``: the stored-receipt comparison (``ABSENT``, ``SAME``, ``DIFFERENT``) stays inside
  the adapter; no stored bytes cross this port. ``SAME`` is ``ExactDuplicate`` and
  ``DIFFERENT`` is ``Collision``.
* ``B-IF-04``: ``received_at`` is the database instant of the insert, returned in ``Stored``
  and never rewritten by a replay; worker and listing identity come from the locked Job row,
  never from the body.

Status: ``TV1_ARCHITECTURE_ACCEPTED (DEC-P2C-INGRESS-01); PROVIDER_CONFORMANCE_PENDING (TV2)``.
The decision accepts this consumer interface; it is not a TV2 attestation.

Boundary translation, owned by the TV2 adapter. The shared unit of work (PR #113) keeps its
own typed ``CommitRolledBack`` and ``CommitUnknown`` values and its own, separate
``DependencyUnavailable`` class. The adapter translates them explicitly, after cleanup:

* Only the two exceptions below cross this boundary, sanitized.
* ``CommitRolledBack`` is a KNOWN rollback, not an unknown commit: it is never raised as
  ``CommitOutcomeUnknown`` and is never a success.
* ``CommitUnknown`` needs the approved reconciliation on fresh database state, with no blind
  reinsert. Reconciled to the same newly stored receipt it may return ``Stored``; an exact
  replay returns ``ExactDuplicate``; unreconciled it raises ``CommitOutcomeUnknown``.
* A result type alone does not prove cleanup or resource ownership; the provider must.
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


class DependencyUnavailable(Exception):
    """The database or another dependency could not serve the call; nothing is claimed.

    Raised ``from None`` with no detail: no DSN, SQL, bytes, token or key.
    """


class CommitOutcomeUnknown(Exception):
    """The commit could not be confirmed and the probe could not reconcile it.

    Raised ``from None`` with no detail. Never reported as durable success.
    """


IngestOutcome = Stored | ExactDuplicate | Collision | Ineligible


class ResultIngressPort(Protocol):
    """``PROVIDER_CONFORMANCE_PENDING``. Synchronous: the adapter uses synchronous transactions.

    ``raw`` is the exact body received. An outcome is RETURNED only after the unit of work has
    committed or rolled back and closed; ``Stored`` and ``ExactDuplicate`` therefore mean the
    receipt is durable. A commit that was unknown but reconciled as the same receipt is
    ``Stored``. Failures are raised as a sanitized ``DependencyUnavailable`` or
    ``CommitOutcomeUnknown``; returning a fault object is outside this contract.
    """

    def ingest_signed_result(
        self, raw: bytes, ctx: UntrustedContext, listing_hint: UUID
    ) -> IngestOutcome:
        """Store one candidate receipt, or say why it was not stored."""
        ...
