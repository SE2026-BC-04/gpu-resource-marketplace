"""B-STORE ``storage_objects``, ``storage_operations`` and ``storage_quotas``.

Declarative mirror of migration ``0019_storage_schema``. The lifecycle rules are in ``gpu_marketplace.storage.policy``
and the transactions in the storage repository; the schema stores the rows and enforces their shape.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    ForeignKey,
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


class StorageObject(Base):
    __tablename__ = "storage_objects"
    __table_args__ = (
        UniqueConstraint("owner_id", "origin", "request_key", name="uq_storage_objects_owner_origin_request_key"),
        CheckConstraint("purpose IN ('TEMP_JOB', 'DURABLE_USER')", name="ck_storage_objects_purpose"),
        CheckConstraint(
            "state IN ('RESERVED', 'STAGING', 'VERIFYING', 'AVAILABLE', 'DELETE_PENDING', 'DELETED')",
            name="ck_storage_objects_state",
        ),
        CheckConstraint("origin IN ('UPLOAD', 'SNAPSHOT')", name="ck_storage_objects_origin"),
        CheckConstraint("size_bytes > 0", name="ck_storage_objects_size"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="ck_storage_objects_sha256"),
        CheckConstraint("attempts >= 0 AND generation >= 0", name="ck_storage_objects_attempts"),
        CheckConstraint(
            "(origin = 'SNAPSHOT') = (source_object_id IS NOT NULL AND source_content_version IS NOT NULL)",
            name="ck_storage_objects_snapshot_source",
        ),
        CheckConstraint(
            "state <> 'AVAILABLE' OR content_version IS NOT NULL", name="ck_storage_objects_available_has_version"
        ),
        CheckConstraint("(state = 'DELETED') = (deleted_at IS NOT NULL)", name="ck_storage_objects_deleted_at"),
        Index("ix_storage_objects_state_reserved_until", "state", "reserved_until"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK, ForeignKey("users.id", name="fk_storage_objects_owner", ondelete="RESTRICT")
    )
    purpose: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, server_default=text("'RESERVED'"))
    origin: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    content_type: Mapped[str] = mapped_column(String(127))
    source_object_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID_PK, ForeignKey("storage_objects.id", name="fk_storage_objects_source", ondelete="RESTRICT")
    )
    source_content_version: Mapped[str | None] = mapped_column(Text)
    staging_version_id: Mapped[str | None] = mapped_column(Text)
    content_version: Mapped[str | None] = mapped_column(Text)
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    reserved_until: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    available_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    delete_requested_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
    deleted_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)


class StorageOperation(Base):
    __tablename__ = "storage_operations"
    __table_args__ = (
        UniqueConstraint("object_id", "generation", name="uq_storage_operations_object_generation"),
        CheckConstraint("kind IN ('UPLOAD', 'PROMOTE', 'SNAPSHOT_COPY', 'REMOVE')", name="ck_storage_operations_kind"),
        CheckConstraint("state IN ('OPEN', 'CLOSED')", name="ck_storage_operations_state"),
        CheckConstraint("generation > 0 AND charged_bytes >= 0", name="ck_storage_operations_generation"),
        CheckConstraint("(state = 'CLOSED') = (closed_at IS NOT NULL)", name="ck_storage_operations_closed_at"),
        Index("ix_storage_operations_open", "object_id", postgresql_where=text("state = 'OPEN'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    object_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK, ForeignKey("storage_objects.id", name="fk_storage_operations_object", ondelete="RESTRICT")
    )
    generation: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text, server_default=text("'OPEN'"))
    lease_expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    charged_bytes: Mapped[int] = mapped_column(BigInteger)
    version_id: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    closed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)


class StorageQuota(Base):
    __tablename__ = "storage_quotas"
    __table_args__ = (
        CheckConstraint(
            "(scope = 'GLOBAL' AND owner_id IS NULL AND purpose IS NULL) "
            "OR (scope = 'OWNER' AND owner_id IS NOT NULL AND purpose IN ('TEMP_JOB', 'DURABLE_USER'))",
            name="ck_storage_quotas_scope",
        ),
        CheckConstraint(
            "used_bytes >= 0 AND reserved_bytes >= 0 AND physical_bytes >= 0", name="ck_storage_quotas_nonnegative"
        ),
        CheckConstraint("scope = 'GLOBAL' OR physical_bytes = 0", name="ck_storage_quotas_physical_is_global"),
        Index(
            "uq_storage_quotas_owner_purpose",
            "owner_id",
            "purpose",
            unique=True,
            postgresql_where=text("scope = 'OWNER'"),
        ),
        Index("uq_storage_quotas_global", "scope", unique=True, postgresql_where=text("scope = 'GLOBAL'")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    scope: Mapped[str] = mapped_column(Text)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID_PK, ForeignKey("users.id", name="fk_storage_quotas_owner", ondelete="RESTRICT")
    )
    purpose: Mapped[str | None] = mapped_column(Text)
    used_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    reserved_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    physical_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
