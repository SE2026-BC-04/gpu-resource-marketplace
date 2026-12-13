"""Phase 3 ``disputes`` and ``retention_exceptions`` (B-DIS-SCHEMA).

Declarative mirror of migration ``0016_dispute_schema`` (database design 9.2 tables 14 and 17). Nothing here decides
eligibility or an outcome: the filing window, the comparison and the resolution are transactions of later, separately
authorized work. The schema stores the rows and enforces their shape.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import NEW_UUID, NOW, TIMESTAMPTZ, UUID_PK


class Dispute(Base):
    __tablename__ = "disputes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "signed_result_id"],
            ["signed_results.job_id", "signed_results.result_id"],
            name="fk_disputes_signed_result",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["job_id", "client_id"], ["jobs.id", "jobs.client_id"], name="fk_disputes_job_client", ondelete="CASCADE"
        ),
        UniqueConstraint("job_id", name="uq_disputes_job_id"),
        UniqueConstraint("job_id", "id", name="uq_disputes_job_id_id"),
        CheckConstraint("status IN ('OPEN','RESOLVED')", name="ck_disputes_status"),
        CheckConstraint("decision IS NULL OR decision IN ('UPHELD','REJECTED')", name="ck_disputes_decision"),
        CheckConstraint(
            "COALESCE((status = 'OPEN' AND decision IS NULL AND resolved_at IS NULL) "
            "OR (status = 'RESOLVED' AND decision IS NOT NULL AND resolved_at IS NOT NULL), false)",
            name="ck_disputes_state",
        ),
        CheckConstraint("resolution_attempts >= 0", name="ck_disputes_resolution_attempts"),
        Index("ix_disputes_open_retry", "next_retry_at", "id", postgresql_where=text("status = 'OPEN'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK, ForeignKey("jobs.id", name="fk_disputes_job_id", ondelete="CASCADE")
    )
    signed_result_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(8), server_default=text("'OPEN'"))
    decision: Mapped[str | None] = mapped_column(String(8))
    # Read at insert time, after the filing transaction took the Job lock; the API has no privilege on it.
    filed_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    resolved_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    decision_reason: Mapped[str | None] = mapped_column(Text)
    # The only adjudication retry clock; retention_exceptions keeps no second one.
    next_retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    resolution_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class RetentionException(Base):
    __tablename__ = "retention_exceptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "dispute_id"],
            ["disputes.job_id", "disputes.id"],
            name="fk_retention_exceptions_dispute",
            ondelete="CASCADE",
        ),
        UniqueConstraint("dispute_id", name="uq_retention_exceptions_dispute_id"),
        CheckConstraint("status IN ('OPEN','CLOSED')", name="ck_retention_exceptions_status"),
        CheckConstraint("reason_code = 'UNRESOLVED_DISPUTE'", name="ck_retention_exceptions_reason_code"),
        CheckConstraint(
            "warning_due_at = detected_at + interval '1 hour' AND critical_due_at = detected_at + interval '24 hours'",
            name="ck_retention_exceptions_clocks",
        ),
        CheckConstraint("status = 'OPEN' OR closed_at IS NOT NULL", name="ck_retention_exceptions_closed"),
        Index(
            "ix_retention_exceptions_open_critical",
            "critical_due_at",
            "job_id",
            postgresql_where=text("status = 'OPEN'"),
        ),
    )

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK,
        ForeignKey("jobs.id", name="fk_retention_exceptions_job_id", ondelete="CASCADE"),
        primary_key=True,
    )
    dispute_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    status: Mapped[str] = mapped_column(String(8), server_default=text("'OPEN'"))
    reason_code: Mapped[str] = mapped_column(String(48))
    detected_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    warning_due_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    warning_raised_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    critical_due_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    critical_raised_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    last_retry_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    resolved_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
