"""Escrow intent and attachment pin tables.

Declarative mirror of migration ``0023_escrow_intent_schema``. The guard and grants live in that revision; the value
types of the adapter are in ``gpu_marketplace.escrow_intents.ports``.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import TIMESTAMPTZ, UUID_PK


class EscrowIntent(Base):
    __tablename__ = "escrow_intents"
    __table_args__ = (
        PrimaryKeyConstraint("intent_id", name="pk_escrow_intents"),
        ForeignKeyConstraint(["client_id"], ["users.id"], name="fk_escrow_intents_client", ondelete="RESTRICT"),
        UniqueConstraint("client_id", "request_key", name="uq_escrow_intents_client_request_key"),
        UniqueConstraint("job_id", name="uq_escrow_intents_job"),
        CheckConstraint(
            "requested_gpu_count > 0 AND duration_seconds > 0 AND admit_by > created_at",
            name="ck_escrow_intents_request",
        ),
        CheckConstraint("(quote_committed_at IS NULL) = (escrow_id IS NULL)", name="ck_escrow_intents_quote_together"),
        CheckConstraint("price_version > 0 AND listing_version > 0", name="ck_escrow_intents_quote_values"),
        CheckConstraint("(signature IS NULL) = (quote_published_at IS NULL)", name="ck_escrow_intents_signature"),
        CheckConstraint("state IN ('PENDING', 'ADMITTED', 'ABORTED_NO_JOB')", name="ck_escrow_intents_state"),
        CheckConstraint("(state = 'PENDING') = (decided_at IS NULL)", name="ck_escrow_intents_decision"),
        Index(
            "uq_escrow_intents_escrow", "chain_id", "contract", "deployment_id", "escrow_id",
            unique=True, postgresql_where=text("quote_committed_at IS NOT NULL"),
        ),
        # Revision 0027: the settlement discovery cursor (decided_at, intent_id) over decided intents.
        Index(
            "ix_escrow_intents_settle_discovery", "decided_at", "intent_id",
            postgresql_where=text("state IN ('ADMITTED', 'ABORTED_NO_JOB')"),
        ),
    )

    intent_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    client_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    request_key: Mapped[str] = mapped_column(String(128))
    listing_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    requested_gpu_count: Mapped[int] = mapped_column(Integer)
    duration_seconds: Mapped[int] = mapped_column(Integer)
    attachment_object_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    admit_by: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    quote_committed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    request_sha256: Mapped[bytes | None] = mapped_column(LargeBinary)
    price_per_gpu_second_base_units: Mapped[int | None] = mapped_column(Numeric)
    price_version: Mapped[int | None] = mapped_column(BigInteger)
    listing_version: Mapped[int | None] = mapped_column(BigInteger)
    chain_id: Mapped[int | None] = mapped_column(BigInteger)
    contract: Mapped[bytes | None] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes | None] = mapped_column(LargeBinary)
    escrow_id: Mapped[bytes | None] = mapped_column(LargeBinary)
    payer: Mapped[bytes | None] = mapped_column(LargeBinary)
    payee: Mapped[bytes | None] = mapped_column(LargeBinary)
    amount: Mapped[int | None] = mapped_column(Numeric)
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
    provider_ref: Mapped[bytes | None] = mapped_column(LargeBinary)
    provider_version: Mapped[int | None] = mapped_column(BigInteger)
    payer_binding_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    payer_binding_version: Mapped[int | None] = mapped_column(BigInteger)
    signature: Mapped[bytes | None] = mapped_column(LargeBinary)
    quote_published_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    state: Mapped[str] = mapped_column(Text, server_default=text("'PENDING'"))
    decided_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)


class StorageAttachmentPin(Base):
    __tablename__ = "storage_attachment_pins"
    __table_args__ = (
        PrimaryKeyConstraint("intent_id", name="pk_storage_attachment_pins"),
        ForeignKeyConstraint(
            ["intent_id"], ["escrow_intents.intent_id"],
            name="fk_storage_attachment_pins_intent", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["object_id"], ["storage_objects.id"], name="fk_storage_attachment_pins_object", ondelete="RESTRICT"
        ),
        CheckConstraint("content_version <> '' AND size_bytes > 0", name="ck_storage_attachment_pins_content"),
        Index("ix_storage_attachment_pins_object", "object_id"),
    )

    intent_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    object_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    content_version: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    pinned_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=text("clock_timestamp()"))
