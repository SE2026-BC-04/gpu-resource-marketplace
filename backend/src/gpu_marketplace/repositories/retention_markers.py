"""PostgreSQL writer of the retention exception of an OPEN Dispute (B-CLEAN, ADR-006 decisions 1 and 2).

The rules are ``jobs.retention_policy`` (``marker_obligation``, ``marker_due``); this module supplies the facts under the
locks and stores the answer. It decides no Dispute, releases no hold and deletes nothing.

``advance`` is one ``READ COMMITTED`` write transaction under the native Manager login: the Job row, then its Dispute
row (the order of the resolver and of the purge), then the marker and, after the last wait, the database clock. It
either raises the marker, records a due WARNING or CRITICAL, closes the marker of a resolved Dispute, or writes nothing.
Replays and concurrent callers therefore write each step once.

``*_raised_at`` is the durable record of an alert. A caller logs an alert only from a returned outcome or from ``read``
after an unknown COMMIT, so a log line may repeat; the record does not.

Uses only the grants of ``0016``, ``0027`` and ``0028``. Nothing calls it yet: the sweep cadence and the Manager wiring
are TV1's (``PENDING_PARAMS``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.jobs.retention_policy import (
    JobRetentionFacts,
    MarkerAction,
    MarkerFacts,
    MarkerObligation,
    marker_due,
    marker_obligation,
)
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    Abandon,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

MAX_DISCOVERY = 1000

_LOCK_JOB = text("SELECT status, terminal_at FROM public.jobs WHERE id = :job FOR UPDATE")
_LOCK_DISPUTE = text("SELECT id, status, resolved_at FROM public.disputes WHERE job_id = :job FOR UPDATE")
_MARKER_COLUMNS = "status, detected_at, warning_raised_at, critical_raised_at"
_LOCK_MARKER = text(f"SELECT {_MARKER_COLUMNS} FROM public.retention_exceptions WHERE job_id = :job FOR UPDATE")
_READ_MARKER = text(f"SELECT {_MARKER_COLUMNS} FROM public.retention_exceptions WHERE job_id = :job")
_NOW = text("SELECT pg_catalog.clock_timestamp()")
_INSERT = text(
    "INSERT INTO public.retention_exceptions "
    "(job_id, dispute_id, reason_code, detected_at, warning_due_at, critical_due_at) VALUES (:job, :dispute, "
    "'UNRESOLVED_DISPUTE', CAST(:now AS timestamptz), CAST(:now AS timestamptz) + interval '1 hour', "
    "CAST(:now AS timestamptz) + interval '24 hours')"
)
_RAISE = text(
    "UPDATE public.retention_exceptions SET "
    "warning_raised_at = COALESCE(warning_raised_at, CAST(:warning AS timestamptz)), "
    "critical_raised_at = COALESCE(critical_raised_at, CAST(:critical AS timestamptz)) "
    "WHERE job_id = :job AND status = 'OPEN'"
)
_CLOSE = text(
    "UPDATE public.retention_exceptions SET status = 'CLOSED', resolved_at = CAST(:resolved AS timestamptz), "
    "closed_at = CAST(:now AS timestamptz) WHERE job_id = :job AND status = 'OPEN'"
)
# Jobs that owe a step, oldest identifier first. Advisory: ``advance`` decides again under the locks. A CLOSED marker
# beside an OPEN Dispute is listed so that it is reported.
_DISCOVER = text(
    "SELECT d.job_id FROM public.disputes AS d JOIN public.jobs AS j ON j.id = d.job_id "
    "LEFT JOIN public.retention_exceptions AS e ON e.job_id = d.job_id "
    "WHERE (CAST(:after AS uuid) IS NULL OR d.job_id > CAST(:after AS uuid)) AND ("
    "(d.status = 'OPEN' AND j.terminal_at <= pg_catalog.statement_timestamp() - interval '552 hours' AND ("
    "e.job_id IS NULL OR e.status <> 'OPEN' "
    "OR (e.warning_raised_at IS NULL AND e.warning_due_at <= pg_catalog.statement_timestamp()) "
    "OR (e.critical_raised_at IS NULL AND e.critical_due_at <= pg_catalog.statement_timestamp()))) "
    "OR (d.status = 'RESOLVED' AND e.status = 'OPEN')) "
    "ORDER BY d.job_id LIMIT :limit"
)


class MarkerResult(StrEnum):
    NOT_FOUND = "NOT_FOUND"  # no such Job (any more)
    NOT_OWED = "NOT_OWED"  # no marker, and none is due
    CURRENT = "CURRENT"  # the marker exists and nothing is due
    RAISED = "RAISED"  # this call stored the marker
    ESCALATED = "ESCALATED"  # this call recorded the alerts in ``alerts``
    CLOSED = "CLOSED"  # this call closed the marker of a resolved Dispute
    ANOMALY = "ANOMALY"  # contradictory or unreadable evidence: nothing written, the hold stays, an operator looks


@dataclass(frozen=True, slots=True)
class MarkerOutcome:
    result: MarkerResult
    alerts: tuple[MarkerAction, ...] = ()  # ESCALATED only: RAISE_WARNING, RAISE_CRITICAL or both


@dataclass(frozen=True, slots=True)
class StoredMarker:
    status: str
    detected_at: datetime
    warning_raised_at: datetime | None
    critical_raised_at: datetime | None


def _advance(tx: Transaction, job_id: UUID) -> MarkerOutcome | Abandon[MarkerOutcome]:
    def nothing(result: MarkerResult) -> Abandon[MarkerOutcome]:
        return Abandon(MarkerOutcome(result))

    key: dict[str, Any] = {"job": job_id}
    job = tx.execute(_LOCK_JOB, key).one_or_none()
    if job is None:
        return nothing(MarkerResult.NOT_FOUND)
    dispute = tx.execute(_LOCK_DISPUTE, key).one_or_none()
    marker = tx.execute(_LOCK_MARKER, key).one_or_none()
    now = tx.execute(_NOW).scalar_one()  # after the last lock wait

    if marker is None:
        facts = JobRetentionFacts(
            status=job.status,
            terminal_at=job.terminal_at,
            security_hold=None,  # the three below are not read by ``marker_obligation``
            settlement_settled=None,
            allocation_released=None,
            dispute_status=None if dispute is None else dispute.status,
        )
        obligation = marker_obligation(facts, now)
        if obligation is MarkerObligation.NONE:
            return nothing(MarkerResult.NOT_OWED)
        if obligation is not MarkerObligation.REQUIRED:
            return nothing(MarkerResult.ANOMALY)
        tx.execute(_INSERT, key | {"dispute": dispute.id, "now": now})
        return MarkerOutcome(MarkerResult.RAISED)

    due = marker_due(
        MarkerFacts(
            status=marker.status,
            detected_at=marker.detected_at,
            warning_raised_at=marker.warning_raised_at,
            critical_raised_at=marker.critical_raised_at,
            dispute_status=None if dispute is None else dispute.status,
        ),
        now,
    )
    if not due:
        return nothing(MarkerResult.CURRENT)
    if MarkerAction.RECONCILE in due:
        return nothing(MarkerResult.ANOMALY)
    if MarkerAction.CLOSE in due:
        tx.execute(_CLOSE, key | {"resolved": dispute.resolved_at, "now": now})
        return MarkerOutcome(MarkerResult.CLOSED)
    tx.execute(
        _RAISE,
        key
        | {
            "warning": now if MarkerAction.RAISE_WARNING in due else None,
            "critical": now if MarkerAction.RAISE_CRITICAL in due else None,
        },
    )
    return MarkerOutcome(MarkerResult.ESCALATED, due)


class PostgresRetentionMarkers:
    """``sessions`` must connect as the native login ``gpm_manager_app``; any other login is ``DependencyUnavailable``.

    ``wrap_unit_of_work`` lets the Manager run each unit of work through its own admission.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        wrap_unit_of_work: Callable[[PostgresUnitOfWork], Any] | None = None,
    ) -> None:
        unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        self._uow = unit if wrap_unit_of_work is None else wrap_unit_of_work(unit)

    def discover(self, *, limit: int, after: UUID | None = None) -> tuple[UUID, ...]:
        """At most ``limit`` Jobs that owe a step, after the keyset cursor. A Job that cannot advance does not block
        the ones behind it as long as the caller moves the cursor."""
        if type(limit) is not int or not 1 <= limit <= MAX_DISCOVERY:
            raise ValueError(f"limit must be an integer in [1, {MAX_DISCOVERY}]")
        return self._uow.read(
            lambda tx: tuple(tx.execute(_DISCOVER, {"after": after, "limit": limit}).scalars().all())
        )

    def advance(self, job_id: UUID, *, report: UowCleanupReportSink | None = None) -> MarkerOutcome:
        """Store the step the Job owes now. Raises ``CommitOutcomeUnknown`` when the COMMIT cannot be confirmed: use
        ``read``, or call again, which writes only what is still owed."""
        result = self._uow.write(lambda tx: _advance(tx, job_id), report=report)
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown()
        if isinstance(result, CommitRolledBack):
            raise DependencyUnavailable(sqlstate=result.sqlstate)
        return result.value

    def read(self, job_id: UUID) -> StoredMarker | None:
        """The stored marker: the readback after an unknown COMMIT."""

        def body(tx: Transaction) -> StoredMarker | None:
            row = tx.execute(_READ_MARKER, {"job": job_id}).one_or_none()
            return None if row is None else StoredMarker(*row)

        return self._uow.read(body)


__all__ = [
    "MAX_DISCOVERY",
    "MarkerOutcome",
    "MarkerResult",
    "PostgresRetentionMarkers",
    "StoredMarker",
]
