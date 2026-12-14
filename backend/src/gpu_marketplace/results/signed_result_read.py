"""Read an accepted immutable Signed Result through the API's scoped DB identity."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.jobs.models import JobRole
from gpu_marketplace.repositories.jobs import ALLOWED_RUNTIME_LOGINS, ALLOWED_RUNTIME_ROLES

logger = logging.getLogger(__name__)

_ROLE_CHECK_SQL = text("SELECT current_user, session_user")


@dataclass(frozen=True)
class SignedResultRecord:
    job_id: UUID
    payload_jcs_raw: bytes
    signature_raw: bytes
    accepted_at: datetime


class SignedResultReader(Protocol):
    def get_visible(
        self, *, principal: AuthenticatedPrincipal, job_id: UUID
    ) -> SignedResultRecord | None: ...


class SignedResultUnavailable(Exception):
    """The API database identity or accepted evidence could not be read safely."""


class PostgresSignedResultReader:
    """Read only the approved wire projection with ownership enforced by PostgreSQL."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def get_visible(
        self, *, principal: AuthenticatedPrincipal, job_id: UUID
    ) -> SignedResultRecord | None:
        try:
            role = JobRole(principal.role)
        except (TypeError, ValueError):
            raise SignedResultUnavailable() from None

        visibility, params = _visibility(role, principal.user_id)
        params["job_id"] = job_id
        statement = text(
            "SELECT sr.job_id, sr.payload_jcs_raw, sr.signature_raw, sr.accepted_at "
            "FROM public.signed_results AS sr "
            "JOIN public.jobs AS j ON j.id = sr.job_id "
            "WHERE sr.job_id = :job_id "
            "AND j.status IN ('COMPLETED', 'FAILED') "
            f"AND ({visibility})"
        )
        try:
            with self._sessions() as session:
                self._verify_runtime_session(session)
                row = session.execute(statement, params).mappings().one_or_none()
        except SQLAlchemyError as exc:
            logger.error(
                "signed_result_read_failed",
                extra={"error_type": type(exc).__name__},
            )
            raise SignedResultUnavailable() from None

        if row is None:
            return None
        record = SignedResultRecord(
            job_id=row["job_id"],
            payload_jcs_raw=row["payload_jcs_raw"],
            signature_raw=row["signature_raw"],
            accepted_at=row["accepted_at"],
        )
        if (
            record.job_id != job_id
            or not isinstance(record.payload_jcs_raw, bytes)
            or not isinstance(record.signature_raw, bytes)
            or len(record.signature_raw) != 64
            or not isinstance(record.accepted_at, datetime)
            or record.accepted_at.tzinfo is None
            or record.accepted_at.utcoffset() is None
        ):
            logger.error("signed_result_projection_invalid")
            raise SignedResultUnavailable()
        return record

    @staticmethod
    def _verify_runtime_session(session: Session) -> None:
        current_user, session_user = session.execute(_ROLE_CHECK_SQL).one()
        if (
            current_user not in ALLOWED_RUNTIME_ROLES
            or session_user not in ALLOWED_RUNTIME_LOGINS
        ):
            logger.error("signed_result_session_misconfigured")
            raise SignedResultUnavailable()


def _visibility(role: JobRole, user_id: UUID) -> tuple[str, dict[str, object]]:
    if role is JobRole.CLIENT:
        return "j.client_id = :principal_id", {"principal_id": user_id}
    if role is JobRole.WORKER:
        return (
            "EXISTS (SELECT 1 FROM public.workers AS w "
            "WHERE w.id = j.worker_id AND w.user_id = :principal_id)",
            {"principal_id": user_id},
        )
    if role is JobRole.ADMIN:
        return "TRUE", {}
    raise SignedResultUnavailable()
