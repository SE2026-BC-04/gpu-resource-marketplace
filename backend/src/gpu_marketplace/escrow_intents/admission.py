"""PROPOSED admission and abort port for B-ADMIT (``DEC-P3-BADMIT-PREPARATION-01`` Q1, Q9, Q10, Q11).

Pure: no database import. ``repositories/escrow_admission.py`` implements it. Nothing here is wired into a route, a
Manager loop or a composition root, and no funded runtime may use it before the gates listed in
``docs/development/handoffs/phase3/TV2_B_ADMIT_PREPARATION.md`` (D-LIST, B04B-P, the G3 candidate, G4).

* ``admit`` is the ADMIT write point: one ``QUEUED`` Job, one simulation reference, one ``JOB_SUBMIT`` audit event and
  one immutable ``ADMITTED`` decision in one commit. It allocates nothing and writes no ``BIND``.
* ``abort`` is the durable no-Job decision. It never runs on expiry alone: ``admit_by`` passed is a candidate predicate
  for the caller, not a release.
* A decided intent replays its stored decision without a fresh commercial check.
* A retryable "not finalized yet" is a result. A verified mismatch, a quarantined or unverifiable stream, or a store
  failure is ``TrustedStateFailure`` (an ``IntentStoreUnavailable``): never a Client validation error and never a
  decision.
* Both calls raise ``CommitOutcomeUnknown`` when the commit cannot be confirmed. Read back with
  ``EscrowIntentStore.read_intent`` (the lock the write holds) before any repeat.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable


class TrustedStateFailure(IntentStoreUnavailable):
    """Trusted state contradicts the intent or cannot be verified. Nothing is durable and nothing is decided."""


class AdmitResult(StrEnum):
    ADMITTED = "ADMITTED"
    ALREADY_ADMITTED = "ALREADY_ADMITTED"  # the stored decision, with its job_id
    ALREADY_ABORTED = "ALREADY_ABORTED"  # the stored decision; no Job exists
    INTENT_NOT_FOUND = "INTENT_NOT_FOUND"  # unknown or another client's
    DEADLINE_PASSED = "DEADLINE_PASSED"
    PAYER_BINDING_STALE = "PAYER_BINDING_STALE"
    NOT_COMMITTED = "NOT_COMMITTED"
    NOT_PUBLISHED = "NOT_PUBLISHED"
    LISTING_UNAVAILABLE = "LISTING_UNAVAILABLE"  # also a held Worker: the hold flag is never exposed
    LISTING_CHANGED = "LISTING_CHANGED"
    PROVIDER_STALE = "PROVIDER_STALE"
    PIN_MISMATCH = "PIN_MISMATCH"
    ESCROW_NOT_FINALIZED = "ESCROW_NOT_FINALIZED"  # retryable: no finalized BOUND yet


class AbortResult(StrEnum):
    ABORTED = "ABORTED"
    ALREADY_ABORTED = "ALREADY_ABORTED"
    ALREADY_ADMITTED = "ALREADY_ADMITTED"  # a Job exists: nothing is aborted
    INTENT_NOT_FOUND = "INTENT_NOT_FOUND"


@dataclass(frozen=True)
class AdmitOutcome:
    result: AdmitResult
    job_id: UUID | None  # set for ADMITTED and ALREADY_ADMITTED


@dataclass(frozen=True)
class AbortOutcome:
    result: AbortResult
    job_id: UUID | None  # set for ALREADY_ADMITTED only


class IntentAdmission(Protocol):
    def admit(self, *, intent_id: UUID, client_id: UUID, correlation_id: UUID) -> AdmitOutcome:
        """The client id comes from the authenticated principal, never from a request body."""
        ...

    def abort(self, *, intent_id: UUID) -> AbortOutcome:
        """The maintenance decision path. Held back from the Client API by the capability that may call it."""
        ...
