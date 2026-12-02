"""The one table from an Inbox port answer to the callback HTTP answer (TV3-P2C-11).

Status and code names come from API Contract section 13.2, Phase 2C section 6.2 and the
``B-IF-02`` table, as accepted by ``DEC-P2C-INGRESS-01``. Both functions are pure. Only
``Stored`` and ``ExactDuplicate``, which the port returns after a confirmed durable outcome,
become ``202``. A returned value outside ``IngestOutcome`` (a fault object included), an
unknown reason and every raised exception fail closed as ``503``. A log code is one of a
fixed set: never exception text, a class name, bytes or a traceback.
"""

from __future__ import annotations

from dataclasses import dataclass

from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    Stored,
)


@dataclass(frozen=True, slots=True)
class CallbackHttpResult:
    status_code: int
    log_code: str
    code: str | None = None
    message: str | None = None
    receipt_status: str | None = None


def _unavailable(log_code: str) -> CallbackHttpResult:
    return CallbackHttpResult(
        503, log_code, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable."
    )


def _not_acceptable(log_code: str) -> CallbackHttpResult:
    return CallbackHttpResult(409, log_code, "RESULT_NOT_ACCEPTABLE", "Result not acceptable.")


def map_ingest_result(result: object) -> CallbackHttpResult:
    """Map a value the port RETURNED to the HTTP answer."""
    if isinstance(result, Stored):
        return CallbackHttpResult(202, "STORED", receipt_status="STORED")
    if isinstance(result, ExactDuplicate):
        return CallbackHttpResult(202, "DUPLICATE", receipt_status="DUPLICATE")
    if isinstance(result, Collision):
        return CallbackHttpResult(
            409, "COLLISION", "RESULT_ID_COLLISION", "Result identifier conflict."
        )
    if isinstance(result, Ineligible):
        if result.reason is IneligibleReason.UNBOUND:
            return CallbackHttpResult(
                404, "INELIGIBLE_UNBOUND", "RESULT_CONTEXT_NOT_FOUND", "Result context not found."
            )
        if result.reason is IneligibleReason.NOT_RUNNING:
            return _not_acceptable("INELIGIBLE_NOT_RUNNING")
        if result.reason is IneligibleReason.LATE:
            return _not_acceptable("INELIGIBLE_LATE")
    return _unavailable("UNEXPECTED_PORT_RESULT")


def map_ingest_fault(fault: Exception) -> CallbackHttpResult:
    """Map an exception the port RAISED. Nothing of the exception is kept."""
    if isinstance(fault, CommitOutcomeUnknown):
        return _unavailable("COMMIT_OUTCOME_UNKNOWN")
    if isinstance(fault, DependencyUnavailable):
        return _unavailable("DEPENDENCY_UNAVAILABLE")
    return _unavailable("PORT_FAULT")
