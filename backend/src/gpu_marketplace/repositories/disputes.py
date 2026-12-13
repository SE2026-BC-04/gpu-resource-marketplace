"""Read a persisted Dispute through the restricted API login and a single UoW snapshot."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork, Transaction

DisputeStatus = Literal["OPEN", "RESOLVED"]
DisputeDecision = Literal["UPHELD", "REJECTED"] | None

_DISPUTE_COLUMNS = (
    "id",
    "job_id",
    "status",
    "decision",
    "reason",
    "filed_at",
    "resolved_at",
    "decision_reason",
)

_READ_VISIBLE_DISPUTE = text(
    "SELECT d.id, d.job_id, d.status, d.decision, "
    "CASE WHEN :role = 'WORKER' THEN NULL ELSE d.reason END AS reason, "
    "d.filed_at, d.resolved_at, "
    "CASE WHEN :role = 'WORKER' THEN NULL ELSE d.decision_reason END AS decision_reason "
    "FROM public.disputes AS d "
    "JOIN public.jobs AS j ON j.id = d.job_id "
    "WHERE d.job_id = :job_id AND ("
    "(:role = 'ADMIN') OR "
    "(:role = 'CLIENT' AND j.client_id = :principal_id) OR "
    "(:role = 'WORKER' AND EXISTS ("
    "SELECT 1 FROM public.workers AS w "
    "WHERE w.id = j.worker_id AND w.user_id = :principal_id"
    "))"
    ") LIMIT 1"
)


class DisputeReadUnavailable(Exception):
    """The database returned a malformed persisted projection."""


@dataclass(frozen=True, slots=True)
class DisputeReadRecord:
    id: UUID
    job_id: UUID
    status: DisputeStatus
    decision: DisputeDecision
    reason: str | None
    filed_at: datetime
    resolved_at: datetime | None
    decision_reason: str | None


class PostgresDisputeReader:
    """Read one role-visible Dispute as ``gpm_api_app``; no protected evidence is selected."""

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=API_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def read_visible(
        self,
        *,
        job_id: UUID,
        principal: AuthenticatedPrincipal,
        report: UowCleanupReportSink | None = None,
    ) -> DisputeReadRecord | None:
        """Return no row for both absent and unauthorized Jobs, preventing an existence oracle."""
        if type(principal) is not AuthenticatedPrincipal or principal.role not in {
            "CLIENT",
            "WORKER",
            "ADMIN",
        }:
            return None
        return self._unit.read(
            lambda transaction: self._read(
                transaction,
                job_id=job_id,
                principal=principal,
            ),
            report=report,
        )

    @staticmethod
    def _read(
        transaction: Transaction,
        *,
        job_id: UUID,
        principal: AuthenticatedPrincipal,
    ) -> DisputeReadRecord | None:
        row = transaction.execute(
            _READ_VISIBLE_DISPUTE,
            {
                "job_id": job_id,
                "principal_id": principal.user_id,
                "role": principal.role,
            },
        ).mappings().one_or_none()
        if row is None:
            return None
        if not isinstance(row, Mapping) or set(row.keys()) != set(_DISPUTE_COLUMNS):
            raise DisputeReadUnavailable() from None
        status = row["status"]
        decision = row["decision"]
        if status not in {"OPEN", "RESOLVED"} or decision not in {None, "UPHELD", "REJECTED"}:
            raise DisputeReadUnavailable() from None
        return DisputeReadRecord(
            id=row["id"],
            job_id=row["job_id"],
            status=status,
            decision=decision,
            reason=row["reason"],
            filed_at=row["filed_at"],
            resolved_at=row["resolved_at"],
            decision_reason=row["decision_reason"],
        )
