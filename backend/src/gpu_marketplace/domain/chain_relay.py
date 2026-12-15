"""B04D relay tables.

Declarative mirror of migration ``0022_chain_relay_schema``. Guards, row level security and grants live in that
revision; the value types of the adapter are in ``gpu_marketplace.chain_relay.ports``.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Identity,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import UUID_PK

_TIME = DateTime(timezone=True)


class ChainAction(Base):
    __tablename__ = "chain_actions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_chain_actions"),
        UniqueConstraint("chain_id", "target_contract", "deployment_id", "action_id", name="uq_chain_actions_action"),
        UniqueConstraint("id", "chain_id", "target_contract", name="uq_chain_actions_target"),
        CheckConstraint("chain_id >= 0 AND version >= 1", name="ck_chain_actions_values"),
        CheckConstraint("(kind = 'SETTLE') = (decision IS NOT NULL)", name="ck_chain_actions_kind"),
        CheckConstraint("(state = 'PENDING') = (close_block_number IS NULL)", name="ck_chain_actions_state"),
        Index(
            "uq_chain_actions_obligation", "kind", "obligation_id",
            unique=True, postgresql_where=text("kind IN ('BIND', 'SETTLE', 'PUBLISH')"),
        ),
        Index(
            "ix_chain_actions_due", "due_at", "id",
            postgresql_where=text("state = 'PENDING' AND quarantine_reason IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    target_contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    action_id: Mapped[bytes] = mapped_column(LargeBinary)
    kind: Mapped[str] = mapped_column(String(24))
    selector: Mapped[bytes] = mapped_column(LargeBinary)
    calldata: Mapped[bytes] = mapped_column(LargeBinary)
    call_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    decision: Mapped[int | None] = mapped_column(SmallInteger)
    expected_digest: Mapped[bytes] = mapped_column(LargeBinary)
    business_id: Mapped[bytes] = mapped_column(LargeBinary)
    obligation_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    state: Mapped[str] = mapped_column(String(16), server_default=text("'PENDING'"))
    quarantine_reason: Mapped[str | None] = mapped_column(String(64))
    due_at: Mapped[datetime] = mapped_column(_TIME, server_default=text("clock_timestamp()"))
    close_block_number: Mapped[int | None] = mapped_column(BigInteger)
    close_block_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    close_digest: Mapped[bytes | None] = mapped_column(LargeBinary)
    precondition_code: Mapped[str | None] = mapped_column(String(32))
    event_tx_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    event_log_index: Mapped[int | None] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    purged_at: Mapped[datetime | None] = mapped_column(_TIME)


class ChainNonceLane(Base):
    __tablename__ = "chain_nonce_lanes"
    __table_args__ = (
        PrimaryKeyConstraint("chain_id", "signer", name="pk_chain_nonce_lanes"),
        ForeignKeyConstraint(
            ["open_action_ref"], ["chain_actions.id"], name="fk_chain_nonce_lanes_open_action", ondelete="RESTRICT"
        ),
        CheckConstraint("next_nonce >= 0 AND lease_generation >= 0", name="ck_chain_nonce_lanes_values"),
        CheckConstraint("(open_nonce IS NULL) = (open_action_ref IS NULL)", name="ck_chain_nonce_lanes_open"),
        CheckConstraint("(lease_owner IS NULL) = (lease_expires_at IS NULL)", name="ck_chain_nonce_lanes_lease"),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    signer: Mapped[bytes] = mapped_column(LargeBinary)
    signer_role: Mapped[str] = mapped_column(String(24))
    next_nonce: Mapped[int] = mapped_column(BigInteger)
    open_nonce: Mapped[int | None] = mapped_column(BigInteger)
    open_action_ref: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(_TIME)
    lease_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    quarantine_reason: Mapped[str | None] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))


class ChainTxAttempt(Base):
    __tablename__ = "chain_tx_attempts"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_chain_tx_attempts"),
        ForeignKeyConstraint(
            ["action_ref", "chain_id", "target_contract"],
            ["chain_actions.id", "chain_actions.chain_id", "chain_actions.target_contract"],
            name="fk_chain_tx_attempts_action",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["chain_id", "signer"],
            ["chain_nonce_lanes.chain_id", "chain_nonce_lanes.signer"],
            name="fk_chain_tx_attempts_lane",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["replaces"], ["chain_tx_attempts.id"], name="fk_chain_tx_attempts_replaces", ondelete="RESTRICT"
        ),
        UniqueConstraint("chain_id", "tx_hash", name="uq_chain_tx_attempts_hash"),
        UniqueConstraint("replaces", name="uq_chain_tx_attempts_replaces"),
        CheckConstraint("nonce >= 0 AND octet_length(signed_tx) > 0", name="ck_chain_tx_attempts_values"),
        CheckConstraint(
            "outcome IN ('UNRESOLVED', 'MINED_SUCCESS', 'MINED_REVERTED', 'CANNOT_TAKE_EFFECT')",
            name="ck_chain_tx_attempts_outcome",
        ),
        Index(
            "uq_chain_tx_attempts_mined", "chain_id", "signer", "nonce",
            unique=True, postgresql_where=text("outcome IN ('MINED_SUCCESS', 'MINED_REVERTED')"),
        ),
        Index("ix_chain_tx_attempts_action", "action_ref", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    action_ref: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    target_contract: Mapped[bytes] = mapped_column(LargeBinary)
    signer: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[int] = mapped_column(BigInteger)
    signed_tx: Mapped[bytes] = mapped_column(LargeBinary)
    tx_hash: Mapped[bytes] = mapped_column(LargeBinary)
    replaces: Mapped[uuid.UUID | None] = mapped_column(UUID_PK)
    cleared_block_number: Mapped[int | None] = mapped_column(BigInteger)
    cleared_block_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    outcome: Mapped[str] = mapped_column(String(20), server_default=text("'UNRESOLVED'"))
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    block_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    receipt_status: Mapped[int | None] = mapped_column(SmallInteger)
    event_tx_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    event_log_index: Mapped[int | None] = mapped_column(BigInteger)
