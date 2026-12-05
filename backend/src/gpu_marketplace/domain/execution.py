"""Phase 2B execution tables: ``execution_attempts``, ``allocations`` and ``execution_outbox``.

Declarative mirror of migration ``0006_phase2b_schema`` (``PHASE2_SCHEMA_MATRIX.md`` sections 2-4) and of the
settlement fence slot ``0009_settlement_fence`` adds to ``execution_attempts``. It exists so
the constraint and index names stay pinned by ``test_schema_metadata.py`` and so Alembic's drift check sees no
difference. Nothing imports these classes yet: the Phase 2 transaction adapters are later, separately gated work.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import NEW_UUID, NOW, TIMESTAMPTZ, UUID_PK

# D-05 / D-13 (P1): the immutable ten-key dispatch body. The whole predicate is wrapped in COALESCE(..., false)
# because a CHECK accepts NULL, and the object test is a CASE so a scalar or array payload is a plain CHECK
# violation instead of a jsonb operator error. Only immutable jsonb operators are used: the payload's timestamps
# are never cast, so their equality with ``execution_attempts`` is a transaction rule (``P2B-DRT-18``).
DISPATCH_PAYLOAD_KEYS = (
    "'outbox_event_id','job_id','attempt_id','worker_id','listing_id','gpu_count',"
    "'duration_seconds','simulation_input','finish_due_at','hard_deadline_at'"
)
DISPATCH_PAYLOAD_SHAPE = (
    "COALESCE(CASE WHEN jsonb_typeof(dispatch_payload) = 'object' THEN "
    f"(dispatch_payload ?& ARRAY[{DISPATCH_PAYLOAD_KEYS}]) "
    f"AND ((dispatch_payload - ARRAY[{DISPATCH_PAYLOAD_KEYS}]) = '{{}}'::jsonb) "
    "AND jsonb_typeof(dispatch_payload -> 'outbox_event_id') = 'string' "
    "AND (dispatch_payload ->> 'outbox_event_id') = event_id::text "
    "AND jsonb_typeof(dispatch_payload -> 'attempt_id') = 'string' "
    "AND (dispatch_payload ->> 'attempt_id') = attempt_id::text "
    "AND jsonb_typeof(dispatch_payload -> 'job_id') = 'string' "
    "AND jsonb_typeof(dispatch_payload -> 'worker_id') = 'string' "
    "AND jsonb_typeof(dispatch_payload -> 'listing_id') = 'string' "
    "AND (dispatch_payload -> 'simulation_input') = '{\"workload_profile\":\"demo-v1\"}'::jsonb "
    "ELSE false END, false)"
)


class XID8(UserDefinedType):
    """``xid8``: the closing transaction id, which SQLAlchemy has no type for."""

    cache_ok = True

    def get_col_spec(self, **_: object) -> str:
        return "xid8"


# Mirror of the 0009 settlement slot checks.
_SETTLEMENT_IDENTITY = (
    "settlement_operation_id IS NOT NULL AND settlement_kind IS NOT NULL AND settlement_opened_at IS NOT NULL "
    "AND settlement_owner_instance IS NOT NULL"
)
_NO_SETTLEMENT_IDENTITY = (
    "settlement_operation_id IS NULL AND settlement_kind IS NULL AND settlement_inbox_id IS NULL "
    "AND settlement_result_id IS NULL AND settlement_rejection_code IS NULL AND settlement_opened_at IS NULL "
    "AND settlement_owner_instance IS NULL"
)
SETTLEMENT_KIND_SHAPE = (
    "settlement_kind IS NULL OR COALESCE(CASE settlement_kind "
    "WHEN 'FINALIZE' THEN settlement_inbox_id IS NOT NULL AND settlement_result_id IS NOT NULL "
    "AND settlement_rejection_code IS NULL "
    "WHEN 'REJECT' THEN settlement_inbox_id IS NOT NULL AND settlement_result_id IS NOT NULL "
    "AND settlement_rejection_code IN ('UNKNOWN_KEY','KEY_WORKER_MISMATCH','CONTEXT_MISMATCH','INVALID_SIGNATURE') "
    "WHEN 'FALLBACK' THEN settlement_inbox_id IS NULL AND settlement_result_id IS NULL "
    "AND settlement_rejection_code IS NULL "
    "ELSE false END, false)"
)
SETTLEMENT_STATE_SHAPE = (
    "COALESCE(CASE settlement_state "
    f"WHEN 'IDLE' THEN settlement_unresolved_reason IS NULL AND (({_NO_SETTLEMENT_IDENTITY} "
    f"AND settlement_closed_as IS NULL) OR ({_SETTLEMENT_IDENTITY} AND settlement_closed_as IS NOT NULL)) "
    f"WHEN 'OPEN' THEN {_SETTLEMENT_IDENTITY} AND settlement_closed_as IS NULL "
    "AND settlement_unresolved_reason IS NULL "
    f"WHEN 'CLOSED' THEN {_SETTLEMENT_IDENTITY} AND settlement_closed_as IN ('COMMITTED','NO_EFFECT','ROLLED_BACK') "
    "AND settlement_unresolved_reason IS NULL "
    f"WHEN 'UNRESOLVED' THEN {_SETTLEMENT_IDENTITY} AND settlement_unresolved_reason IS NOT NULL "
    "ELSE false END, false)"
)
SETTLEMENT_VALUES = (
    "COALESCE(settlement_closed_as IN ('COMMITTED','NO_EFFECT','ROLLED_BACK','LIFTED'), true) AND "
    "COALESCE(settlement_unresolved_reason IN "
    "('COMMIT_UNKNOWN','VERDICT_CHANGED','ROLLBACK_UNPROVEN','CONTRADICTION'), true) AND "
    "jsonb_typeof(settlement_recovery_log) = 'array'"
)


class ExecutionAttempt(Base):
    __tablename__ = "execution_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_execution_attempts_job_id"),
        UniqueConstraint("job_id", "attempt_id", name="uq_execution_attempts_job_id_attempt_id"),
        CheckConstraint(
            "finish_due_at > started_at AND hard_deadline_at = finish_due_at + interval '120 seconds'",
            name="ck_execution_attempts_deadlines",
        ),
        CheckConstraint(
            "settlement_state IN ('IDLE','OPEN','CLOSED','UNRESOLVED')", name="ck_execution_attempts_settlement_state"
        ),
        CheckConstraint("settlement_version >= 0", name="ck_execution_attempts_settlement_version"),
        CheckConstraint(SETTLEMENT_KIND_SHAPE, name="ck_execution_attempts_settlement_kind"),
        CheckConstraint(SETTLEMENT_STATE_SHAPE, name="ck_execution_attempts_settlement_shape"),
        CheckConstraint(SETTLEMENT_VALUES, name="ck_execution_attempts_settlement_values"),
    )

    attempt_id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK, ForeignKey("jobs.id", name="fk_execution_attempts_job_id", ondelete="CASCADE")
    )
    started_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    finish_due_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    hard_deadline_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    settlement_state: Mapped[str] = mapped_column(String(10), server_default=text("'IDLE'"))
    settlement_version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    settlement_operation_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    settlement_kind: Mapped[str | None] = mapped_column(String(8))
    settlement_inbox_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    settlement_result_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    settlement_rejection_code: Mapped[str | None] = mapped_column(String(48))
    settlement_opened_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    settlement_owner_instance: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    settlement_unresolved_reason: Mapped[str | None] = mapped_column(String(32))
    settlement_closed_as: Mapped[str | None] = mapped_column(String(16))
    settlement_closed_xid: Mapped[str | None] = mapped_column(XID8())
    settlement_recovery_log: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class Allocation(Base):
    __tablename__ = "allocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "listing_id"],
            ["jobs.id", "jobs.listing_id"],
            name="fk_allocations_job_listing",
            ondelete="CASCADE",
        ),
        UniqueConstraint("job_id", name="uq_allocations_job_id"),
        CheckConstraint("gpu_count > 0", name="ck_allocations_gpu_count_positive"),
        CheckConstraint("state IN ('ACTIVE','RELEASED')", name="ck_allocations_state"),
        CheckConstraint("(state = 'RELEASED') = (released_at IS NOT NULL)", name="ck_allocations_released_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    job_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    listing_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    gpu_count: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(8), server_default=text("'ACTIVE'"))
    # Manager trusted time: no default, the allocation transaction supplies it.
    allocated_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    released_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)


class ExecutionOutbox(Base):
    __tablename__ = "execution_outbox"
    __table_args__ = (
        UniqueConstraint("attempt_id", "event_type", name="uq_execution_outbox_attempt_id_event_type"),
        CheckConstraint("event_type IN ('EXECUTE_JOB')", name="ck_execution_outbox_event_type"),
        CheckConstraint(DISPATCH_PAYLOAD_SHAPE, name="ck_execution_outbox_payload_shape"),
        CheckConstraint("state IN ('PENDING','CLAIMED','ACKED','EXHAUSTED')", name="ck_execution_outbox_state"),
        CheckConstraint("delivery_attempts >= 0", name="ck_execution_outbox_delivery_attempts_nonneg"),
        CheckConstraint("lease_version >= 0", name="ck_execution_outbox_lease_version_nonneg"),
        # D-06: a lease exists exactly on CLAIMED rows, so an expired lease can never resurrect an ACKED or
        # EXHAUSTED row.
        CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_execution_outbox_lease_pair"),
        CheckConstraint("(state = 'CLAIMED') = (lease_owner IS NOT NULL)", name="ck_execution_outbox_state_lease"),
        CheckConstraint("(state = 'ACKED') = (acked_at IS NOT NULL)", name="ck_execution_outbox_acked_at"),
        CheckConstraint("repair_version >= 0", name="ck_execution_outbox_repair_version_nonneg"),
        CheckConstraint("repair_count >= 0", name="ck_execution_outbox_repair_count_nonneg"),
        CheckConstraint("(repair_owner IS NULL) = (repair_lease_until IS NULL)", name="ck_execution_outbox_repair_lease_pair"),
        CheckConstraint("repair_owner IS NULL OR state = 'ACKED'", name="ck_execution_outbox_repair_state_lease"),
        Index(
            "ix_execution_outbox_due",
            "next_retry_at",
            "event_id",
            postgresql_where=text("state IN ('PENDING','CLAIMED','ACKED')"),
        ),
    )

    event_id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK,
        ForeignKey("execution_attempts.attempt_id", name="fk_execution_outbox_attempt_id", ondelete="CASCADE"),
    )
    event_type: Mapped[str] = mapped_column(String(16), server_default=text("'EXECUTE_JOB'"))
    dispatch_payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(12), server_default=text("'PENDING'"))
    delivery_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_retry_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    lease_version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    acked_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    repair_owner: Mapped[str | None] = mapped_column(String(128))
    repair_lease_until: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    repair_version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    repair_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    repair_next_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
