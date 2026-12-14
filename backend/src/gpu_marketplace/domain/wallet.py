"""B04A wallet binding tables.

Declarative mirror of migration ``0021_wallet_binding_schema``. Guards and grants live in that revision; the value types
of the adapter are in ``gpu_marketplace.chain_accounts.ports``.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import TIMESTAMPTZ, UUID_PK

_ADDRESS = "octet_length(address) = 20 AND address <> decode(repeat('00', 20), 'hex')"


class WalletBinding(Base):
    __tablename__ = "wallet_bindings"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_wallet_bindings"),
        ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_wallet_bindings_user_id", ondelete="RESTRICT"),
        UniqueConstraint("user_id", "chain_id", "version", name="uq_wallet_bindings_version"),
        CheckConstraint(f"chain_id >= 0 AND version >= 1 AND {_ADDRESS}", name="ck_wallet_bindings_values"),
        CheckConstraint(
            "state IN ('ACTIVE', 'REVOKED') AND (state = 'ACTIVE') = (revoked_at IS NULL)",
            name="ck_wallet_bindings_state",
        ),
        Index(
            "uq_wallet_bindings_active_user", "user_id", "chain_id",
            unique=True, postgresql_where=text("state = 'ACTIVE'"),
        ),
        Index(
            "uq_wallet_bindings_active_address", "chain_id", "address",
            unique=True, postgresql_where=text("state = 'ACTIVE'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    address: Mapped[bytes] = mapped_column(LargeBinary)
    version: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(8), server_default=text("'ACTIVE'"))
    verified_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=text("clock_timestamp()"))
    revoked_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)


class WalletChallenge(Base):
    __tablename__ = "wallet_challenges"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_wallet_challenges"),
        ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_wallet_challenges_user_id", ondelete="RESTRICT"),
        UniqueConstraint("nonce_digest", name="uq_wallet_challenges_nonce_digest"),
        CheckConstraint(
            f"chain_id >= 0 AND binding_version >= 0 AND {_ADDRESS} AND domain <> '' AND message <> ''"
            " AND octet_length(nonce_digest) = 32",
            name="ck_wallet_challenges_values",
        ),
        CheckConstraint("purpose IN ('BIND', 'REBIND')", name="ck_wallet_challenges_purpose"),
        CheckConstraint(
            "expires_at > issued_at AND issued_at = date_trunc('milliseconds', issued_at)"
            " AND expires_at = date_trunc('milliseconds', expires_at)"
            " AND (consumed_at IS NULL OR consumed_at < expires_at)",
            name="ck_wallet_challenges_times",
        ),
        Index("ix_wallet_challenges_user", "user_id", "issued_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    address: Mapped[bytes] = mapped_column(LargeBinary)
    domain: Mapped[str] = mapped_column(String(255))
    purpose: Mapped[str] = mapped_column(String(8))
    binding_version: Mapped[int] = mapped_column(BigInteger)
    message: Mapped[str] = mapped_column(Text)
    nonce_digest: Mapped[bytes] = mapped_column(LargeBinary)
    issued_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ)
    consumed_at: Mapped[datetime | None] = mapped_column(TIMESTAMPTZ)
