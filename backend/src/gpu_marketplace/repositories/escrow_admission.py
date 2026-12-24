"""B-ADMIT persistence: thin ``IntentAdmission`` and ``IntentAbort`` adapters (PROPOSED, inert, not wired).

``DEC-P3-BADMIT-PREPARATION-01`` and the capability decision of TV1 on #292 are the contract. The boundary is two
``SECURITY DEFINER`` functions of the G3 candidate (``TV2_B_ADMIT_G3_CANDIDATE.md`` section 4.4, exact text in
``common/admission_capability.py``; ``backend/tests/b_admit_candidate_sql.py`` holds only the deployment and G4 parameters
of the tests). Migration
``0026_b_admit_admission`` installs them with the pin, freshness, cutover and abort parameters inert; against a database
below that revision both adapters fail with ``IntentStoreUnavailable`` and write nothing.

* ``PostgresIntentAdmission`` (the API unit of work) calls ``fn_admit_intent``. The function takes the canonical locks,
  re-reads every fact after the last wait and writes the Job, the reference, the ``JOB_SUBMIT`` audit event and the
  immutable ``ADMITTED`` decision in the one transaction. The API login holds no ``UPDATE`` on the decision columns.
* ``PostgresIntentAbort`` (the Manager unit of work) calls ``fn_abort_intent``, which rechecks eligibility under the
  intent row lock.

What stays here, because it cannot be computed in the database: the simulation reference (the oracle algorithm), the
Job id it is derived from, the typed result and the unknown-``COMMIT`` mapping. The reference fields are confined to the
existing approved contract of Phase 2 ``POST /jobs`` (the same trusted API process computes them with
``create_simulation_reference``; the table CHECKs fix their shape; no protected oracle material is read or exposed). The
caller supplies no deployment or kind: both come from the database pin. The Listing, its Worker, the count and the
duration the caller passes are compared with the locked rows.

Not here yet, and named so: the provider and payee fence and the registry stream fence (B04B-P #295).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import text

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, require
from gpu_marketplace.escrow_intents.admission import (
    AbortOutcome,
    AbortResult,
    AdmitOutcome,
    AdmitResult,
    TrustedStateFailure,
)
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable
from gpu_marketplace.jobs.reference import create_simulation_reference
from gpu_marketplace.repositories.unit_of_work import (
    Abandoned,
    CommitRolledBack,
    Committed,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

T = TypeVar("T")

_LOCATE = text(
    "SELECT i.listing_id, i.requested_gpu_count, i.duration_seconds, l.worker_id FROM escrow_intents i"
    " JOIN gpu_listings l ON l.id = i.listing_id WHERE i.intent_id = :id AND i.client_id = :client"
)
_ADMIT = text(
    "SELECT r_result, r_job FROM public.fn_admit_intent(:intent, :client, :correlation, :job, :worker,"
    " :count, :duration, :seed, :algorithm, :outcome, :reason, :digest)"
)
_ABORT = text("SELECT r_result, r_job FROM public.fn_abort_intent(:intent)")


def _write(unit: PostgresUnitOfWork, body: Callable[[Transaction], T]) -> T:
    try:
        result = unit.write(body)
    except DependencyUnavailable:
        raise IntentStoreUnavailable from None
    if isinstance(result, Committed):
        return result.value
    if isinstance(result, (CommitRolledBack, Abandoned)):
        raise IntentStoreUnavailable  # proven rolled back: nothing durable, the decision is still open
    raise CommitOutcomeUnknown  # read the decision back with ``read_intent``; never resend blindly


def _result(kind: type[Any], name: str) -> Any:
    if name == "TRUSTED_STATE_FAILURE":
        raise TrustedStateFailure  # a contradiction or an unverifiable stream; the function wrote nothing
    try:
        return kind(name)
    except ValueError:
        raise TrustedStateFailure from None


class PostgresIntentAdmission:
    """ADMIT only. Build it on the API unit of work."""

    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        """The pinned JobEscrow deployment is a database fact (``fn_job_escrow_pin``), never an argument."""
        self._unit = unit_of_work

    def admit(self, *, intent_id: UUID, client_id: UUID, correlation_id: UUID) -> AdmitOutcome:
        require(isinstance(intent_id, UUID) and isinstance(client_id, UUID), "ids")
        require(isinstance(correlation_id, UUID), "correlation_id")

        def body(tx: Transaction) -> AdmitOutcome:
            located = tx.execute(_LOCATE, {"id": intent_id, "client": client_id}).first()
            if located is None:
                return AdmitOutcome(AdmitResult.INTENT_NOT_FOUND, None)
            job_id = uuid4()
            reference = create_simulation_reference(
                job_id=job_id,
                listing_id=located.listing_id,
                worker_id=located.worker_id,
                requested_gpu_count=located.requested_gpu_count,
                duration_seconds=located.duration_seconds,
            )
            row = tx.execute(
                _ADMIT,
                {
                    "intent": intent_id,
                    "client": client_id,
                    "correlation": correlation_id,
                    "job": job_id,
                    "worker": located.worker_id,
                    "count": located.requested_gpu_count,
                    "duration": located.duration_seconds,
                    "seed": reference.seed_value,
                    "algorithm": reference.algorithm_version,
                    "outcome": reference.expected_outcome,
                    "reason": reference.expected_failure_reason,
                    "digest": reference.expected_digest,
                },
            ).one()
            return AdmitOutcome(_result(AdmitResult, row.r_result), row.r_job)

        return _write(self._unit, body)


class PostgresIntentAbort:
    """ABORT only. Build it on the Manager unit of work."""

    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit = unit_of_work

    def abort(self, *, intent_id: UUID) -> AbortOutcome:
        require(isinstance(intent_id, UUID), "intent_id")

        def body(tx: Transaction) -> AbortOutcome:
            row = tx.execute(_ABORT, {"intent": intent_id}).one()
            return AbortOutcome(_result(AbortResult, row.r_result), row.r_job)

        return _write(self._unit, body)
