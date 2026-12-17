"""B04B-P provider registration projection tables.

Declarative mirror of migration ``0025_provider_registrations``. The guards, the grants and the readiness pins live in
that revision; the value types of the adapter are in ``gpu_marketplace.repositories.provider_registrations``.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import TIMESTAMPTZ, UUID_PK

_STREAM = ("chain_id", "contract", "deployment_id")


def _zero(size: int) -> str:
    return f"decode(repeat('00', {size}), 'hex')"


class ProviderRegistration(Base):
    __tablename__ = "provider_registrations"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_provider_registrations"),
        UniqueConstraint(*_STREAM, "provider_ref", name="uq_provider_registrations_ref"),
        UniqueConstraint(*_STREAM, "worker_id", name="uq_provider_registrations_worker"),
        ForeignKeyConstraint(
            ["worker_id"], ["workers.id"], name="fk_provider_registrations_worker", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["wallet_binding_id"], ["wallet_bindings.id"], name="fk_provider_registrations_binding",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["pending_binding_id"], ["wallet_bindings.id"], name="fk_provider_registrations_pending_binding",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [*_STREAM, "tx_hash", "log_index"],
            [f"chain_events.{column}" for column in (*_STREAM, "tx_hash", "log_index")],
            name="fk_provider_registrations_event",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [*_STREAM, "pending_action_id"],
            ["chain_actions.chain_id", "chain_actions.target_contract", "chain_actions.deployment_id",
             "chain_actions.action_id"],
            name="fk_provider_registrations_action",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            f"coalesce(chain_id >= 0 AND octet_length(contract) = 20 AND contract <> {_zero(20)}"
            f" AND octet_length(deployment_id) = 32 AND deployment_id <> {_zero(32)}"
            f" AND octet_length(provider_ref) = 32 AND provider_ref <> {_zero(32)}, false)",
            name="ck_provider_registrations_identity",
        ),
        CheckConstraint(
            "coalesce(chain_version >= 0 AND version >= 1 AND (chain_version > 0 OR NOT chain_active)"
            " AND num_nonnulls(wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash, log_index)"
            " = CASE WHEN chain_version = 0 THEN 0 ELSE 6 END"
            f" AND (wallet IS NULL OR (octet_length(wallet) = 20 AND wallet <> {_zero(20)}))"
            " AND (wallet_binding_version IS NULL OR wallet_binding_version >= 1)"
            " AND (block_number IS NULL OR block_number >= 0)"
            " AND (tx_hash IS NULL OR octet_length(tx_hash) = 32)"
            " AND (log_index IS NULL OR log_index >= 0), false)",
            name="ck_provider_registrations_projection",
        ),
        CheckConstraint(
            "coalesce((pending_action_id IS NULL AND num_nonnulls(pending_kind, pending_action_digest,"
            " pending_expected_version, pending_binding_id, pending_binding_version, pending_wallet) = 0)"
            " OR (pending_action_id IS NOT NULL AND octet_length(pending_action_id) = 32"
            f" AND pending_action_id <> {_zero(32)} AND pending_kind IS NOT NULL"
            " AND pending_kind IN ('REGISTER', 'UPDATE', 'DEACTIVATE', 'REACTIVATE')"
            " AND pending_action_digest IS NOT NULL AND octet_length(pending_action_digest) = 32"
            f" AND pending_action_digest <> {_zero(32)}"
            " AND pending_expected_version IS NOT NULL AND pending_expected_version >= 0"
            " AND (pending_kind = 'REGISTER') = (pending_expected_version = 0)"
            " AND CASE WHEN pending_kind = 'DEACTIVATE'"
            " THEN num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 0"
            " ELSE num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 3"
            " AND pending_binding_version >= 1 AND octet_length(pending_wallet) = 20"
            f" AND pending_wallet <> {_zero(20)} END), false)",
            name="ck_provider_registrations_pending",
        ),
        Index(
            "uq_provider_registrations_pending_action", *_STREAM, "pending_action_id",
            unique=True, postgresql_where=text("pending_action_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    worker_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    provider_ref: Mapped[bytes] = mapped_column(LargeBinary)
    chain_version: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    chain_active: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    wallet: Mapped[bytes | None] = mapped_column(LargeBinary)
    wallet_binding_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    wallet_binding_version: Mapped[int | None] = mapped_column(BigInteger)
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    tx_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    log_index: Mapped[int | None] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    pending_action_id: Mapped[bytes | None] = mapped_column(LargeBinary)
    pending_kind: Mapped[str | None] = mapped_column(String(10))
    pending_action_digest: Mapped[bytes | None] = mapped_column(LargeBinary)
    pending_expected_version: Mapped[int | None] = mapped_column(BigInteger)
    pending_binding_id: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    pending_binding_version: Mapped[int | None] = mapped_column(BigInteger)
    pending_wallet: Mapped[bytes | None] = mapped_column(LargeBinary)


class IndexerStreamVerification(Base):
    __tablename__ = "indexer_stream_verifications"
    __table_args__ = (
        PrimaryKeyConstraint(*_STREAM, name="pk_indexer_stream_verifications"),
        ForeignKeyConstraint(
            list(_STREAM),
            [f"indexer_checkpoints.{column}" for column in _STREAM],
            name="fk_indexer_stream_verifications_checkpoint",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [*_STREAM, "verified_block_number", "verified_block_hash"],
            [f"chain_blocks.{column}" for column in (*_STREAM, "block_number", "block_hash")],
            name="fk_indexer_stream_verifications_block",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            f"coalesce(chain_id >= 0 AND octet_length(contract) = 20 AND contract <> {_zero(20)}"
            f" AND octet_length(deployment_id) = 32 AND deployment_id <> {_zero(32)}"
            " AND verified_block_number >= 0 AND octet_length(verified_block_hash) = 32"
            " AND verified_generation >= 0, false)",
            name="ck_indexer_stream_verifications_values",
        ),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    verified_block_number: Mapped[int] = mapped_column(BigInteger)
    verified_block_hash: Mapped[bytes] = mapped_column(LargeBinary)
    verified_generation: Mapped[int] = mapped_column(BigInteger)
    verified_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=text("clock_timestamp()"))
