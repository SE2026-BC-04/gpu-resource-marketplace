"""Read the authoritative lifetime Worker reputation projection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.domain.identity import Worker, WorkerReputationAggregate
from gpu_marketplace.repositories.jobs import ALLOWED_RUNTIME_LOGINS, ALLOWED_RUNTIME_ROLES

logger = logging.getLogger(__name__)
_ROLE_CHECK_SQL = text("SELECT current_user, session_user")


@dataclass(frozen=True)
class WorkerReputationRecord:
    worker_id: UUID
    successful_jobs: int
    worker_fault_jobs: int
    updated_at: datetime


class WorkerReputationUnavailable(Exception):
    """The stored aggregate is missing or the backing store could not serve it."""


class PostgresWorkerReputationReader:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def get(self, worker_id: UUID) -> WorkerReputationRecord | None:
        """Select only the public Worker ID and the persisted aggregate columns."""
        statement = (
            select(
                Worker.id.label("worker_id"),
                WorkerReputationAggregate.worker_id.label("aggregate_worker_id"),
                WorkerReputationAggregate.successful_jobs,
                WorkerReputationAggregate.worker_fault_jobs,
                WorkerReputationAggregate.updated_at,
            )
            .select_from(Worker)
            .outerjoin(WorkerReputationAggregate, WorkerReputationAggregate.worker_id == Worker.id)
            .where(Worker.id == worker_id)
        )
        try:
            with self._sessions() as session:
                self._verify_runtime_session(session)
                row = session.execute(statement).one_or_none()
        except SQLAlchemyError as exc:
            logger.error("worker_reputation_query_failed", extra={"error_type": type(exc).__name__})
            raise WorkerReputationUnavailable() from None

        if row is None:
            return None
        if row.aggregate_worker_id is None:
            # Worker existence and aggregate provisioning are distinct. Never manufacture a
            # lifetime counter or timestamp in a public read path.
            raise WorkerReputationUnavailable()
        return WorkerReputationRecord(
            worker_id=row.worker_id,
            successful_jobs=row.successful_jobs,
            worker_fault_jobs=row.worker_fault_jobs,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _verify_runtime_session(session: Session) -> None:
        role, login = session.execute(_ROLE_CHECK_SQL).one()
        if role not in ALLOWED_RUNTIME_ROLES or login not in ALLOWED_RUNTIME_LOGINS:
            logger.error("worker_reputation_session_misconfigured")
            raise WorkerReputationUnavailable()
