"""B04B finalized escrow projection tables.

Declarative mirror of migration ``0020_chain_index_schema``. Guards, the deferred checkpoint requirement and grants live
in that revision; the value types of the adapter are in ``gpu_marketplace.chain_index.ports``.
"""

from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base

_STREAM = ("chain_id", "contract", "deployment_id")


def _zero(size: int) -> str:
    return f"decode(repeat('00', {size}), 'hex')"


def _stream_check(table: str) -> CheckConstraint:
    return CheckConstraint(
        f"chain_id >= 0 AND octet_length(contract) = 20 AND contract <> {_zero(20)}"
        f" AND octet_length(deployment_id) = 32 AND deployment_id <> {_zero(32)}",
        name=f"ck_{table}_stream",
    )


def _bytes32(column: str) -> str:
    return f"octet_length({column}) = 32 AND {column} <> {_zero(32)}"


def _address(column: str) -> str:
    return f"octet_length({column}) = 20 AND {column} <> {_zero(20)}"


_AMOUNT = f"amount = trunc(amount) AND amount > 0 AND amount <= {2**256 - 1}"


def _event_key(table: str, name: str, prefix: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        [*_STREAM, f"{prefix}tx_hash", f"{prefix}log_index"],
        [f"chain_events.{column}" for column in (*_STREAM, "tx_hash", "log_index")],
        name=f"fk_{table}_{name}",
        ondelete="RESTRICT",
    )


def _block_key(table: str, name: str, columns: tuple[str, ...], targets: tuple[str, ...]) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        [*_STREAM, *columns],
        [f"chain_blocks.{column}" for column in (*_STREAM, *targets)],
        name=f"fk_{table}_{name}",
        ondelete="RESTRICT",
    )


class ChainBlock(Base):
    __tablename__ = "chain_blocks"
    __table_args__ = (
        PrimaryKeyConstraint(*_STREAM, "block_number", name="pk_chain_blocks"),
        UniqueConstraint(*_STREAM, "block_number", "block_hash", name="uq_chain_blocks_hash"),
        _stream_check("chain_blocks"),
        CheckConstraint(
            "block_number >= 0 AND block_timestamp >= 0 AND octet_length(block_hash) = 32"
            " AND octet_length(parent_hash) = 32",
            name="ck_chain_blocks_values",
        ),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    block_number: Mapped[int] = mapped_column(BigInteger)
    block_hash: Mapped[bytes] = mapped_column(LargeBinary)
    parent_hash: Mapped[bytes] = mapped_column(LargeBinary)
    block_timestamp: Mapped[int] = mapped_column(BigInteger)


class ChainEvent(Base):
    __tablename__ = "chain_events"
    __table_args__ = (
        PrimaryKeyConstraint("chain_id", "tx_hash", "log_index", name="pk_chain_events"),
        UniqueConstraint(*_STREAM, "tx_hash", "log_index", name="uq_chain_events_stream"),
        _block_key("chain_events", "block", ("block_number", "block_hash"), ("block_number", "block_hash")),
        CheckConstraint("log_index >= 0 AND octet_length(tx_hash) = 32", name="ck_chain_events_values"),
        CheckConstraint(
            "COALESCE(array_ndims(topics), 0) = 1 AND cardinality(topics) BETWEEN 1 AND 4"
            " AND array_position(topics, NULL) IS NULL"
            " AND octet_length(topics[array_lower(topics, 1)]) = 32"
            " AND (cardinality(topics) < 2 OR octet_length(topics[array_lower(topics, 1) + 1]) = 32)"
            " AND (cardinality(topics) < 3 OR octet_length(topics[array_lower(topics, 1) + 2]) = 32)"
            " AND (cardinality(topics) < 4 OR octet_length(topics[array_lower(topics, 1) + 3]) = 32)",
            name="ck_chain_events_topics",
        ),
        CheckConstraint(
            "(action_id IS NULL) = (action_digest IS NULL) AND (action_id IS NULL OR ("
            f"{_bytes32('action_id')} AND {_bytes32('action_digest')}))",
            name="ck_chain_events_action",
        ),
        Index("ix_chain_events_block", *_STREAM, "block_number", "log_index"),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    tx_hash: Mapped[bytes] = mapped_column(LargeBinary)
    log_index: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    block_number: Mapped[int] = mapped_column(BigInteger)
    block_hash: Mapped[bytes] = mapped_column(LargeBinary)
    topics: Mapped[list[bytes]] = mapped_column(ARRAY(LargeBinary))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    action_id: Mapped[bytes | None] = mapped_column(LargeBinary)
    action_digest: Mapped[bytes | None] = mapped_column(LargeBinary)


class IndexerCheckpoint(Base):
    __tablename__ = "indexer_checkpoints"
    __table_args__ = (
        PrimaryKeyConstraint(*_STREAM, name="pk_indexer_checkpoints"),
        _block_key("indexer_checkpoints", "block", ("block_number", "block_hash"), ("block_number", "block_hash")),
        _block_key("indexer_checkpoints", "deploy_block", ("deploy_block_number",), ("block_number",)),
        _stream_check("indexer_checkpoints"),
        CheckConstraint(
            "deploy_block_number >= 0 AND block_number >= deploy_block_number AND generation >= 0"
            " AND octet_length(block_hash) = 32",
            name="ck_indexer_checkpoints_position",
        ),
        CheckConstraint(
            "quarantine_reason ~ '^[A-Z][A-Z0-9_]{0,63}$'", name="ck_indexer_checkpoints_quarantine_reason"
        ),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    deploy_block_number: Mapped[int] = mapped_column(BigInteger)
    block_number: Mapped[int] = mapped_column(BigInteger)
    block_hash: Mapped[bytes] = mapped_column(LargeBinary)
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    quarantine_reason: Mapped[str | None] = mapped_column(String(64))


class ChainEscrow(Base):
    __tablename__ = "chain_escrows"
    __table_args__ = (
        PrimaryKeyConstraint(*_STREAM, "escrow_id", name="pk_chain_escrows"),
        _event_key("chain_escrows", "funding_event", "funding_"),
        _event_key("chain_escrows", "binding_event", "binding_"),
        _event_key("chain_escrows", "terminal_event", "terminal_"),
        CheckConstraint(
            f"{_bytes32('escrow_id')} AND {_address('payer')} AND {_address('payee')} AND {_AMOUNT}"
            " AND expires_at >= 0",
            name="ck_chain_escrows_terms",
        ),
        CheckConstraint(
            "version >= 1 AND (binding_tx_hash IS NULL) = (binding_log_index IS NULL)"
            " AND (terminal_tx_hash IS NULL) = (terminal_log_index IS NULL)"
            " AND ((state = 1 AND binding_tx_hash IS NULL AND terminal_tx_hash IS NULL)"
            " OR (state = 2 AND binding_tx_hash IS NOT NULL AND terminal_tx_hash IS NULL)"
            " OR (state = 3 AND binding_tx_hash IS NOT NULL AND terminal_tx_hash IS NOT NULL)"
            " OR (state = 4 AND terminal_tx_hash IS NOT NULL))",
            name="ck_chain_escrows_state_events",
        ),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    escrow_id: Mapped[bytes] = mapped_column(LargeBinary)
    payer: Mapped[bytes] = mapped_column(LargeBinary)
    payee: Mapped[bytes] = mapped_column(LargeBinary)
    amount: Mapped[Decimal] = mapped_column(Numeric)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[int] = mapped_column(SmallInteger)
    funding_tx_hash: Mapped[bytes] = mapped_column(LargeBinary)
    funding_log_index: Mapped[int] = mapped_column(BigInteger)
    binding_tx_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    binding_log_index: Mapped[int | None] = mapped_column(BigInteger)
    terminal_tx_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    terminal_log_index: Mapped[int | None] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))


class IndexerInitializationChange(Base):
    __tablename__ = "indexer_initialization_changes"
    __table_args__ = (
        PrimaryKeyConstraint("chain_id", "tx_hash", "log_index", name="pk_indexer_initialization_changes"),
        _event_key("indexer_initialization_changes", "event", ""),
        CheckConstraint(
            f"change IN ('FUNDED', 'BOUND', 'PAID', 'REFUNDED') AND {_bytes32('escrow_id')}"
            " AND CASE WHEN change = 'FUNDED' THEN num_nulls(payer, payee, amount, expires_at) = 0"
            f" AND {_address('payer')} AND {_address('payee')} AND {_AMOUNT} AND expires_at >= 0"
            " ELSE num_nonnulls(payer, payee, amount, expires_at) = 0 END",
            name="ck_indexer_initialization_changes_terms",
        ),
        Index("ix_indexer_initialization_changes_stream", *_STREAM),
    )

    chain_id: Mapped[int] = mapped_column(BigInteger)
    tx_hash: Mapped[bytes] = mapped_column(LargeBinary)
    log_index: Mapped[int] = mapped_column(BigInteger)
    contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    escrow_id: Mapped[bytes] = mapped_column(LargeBinary)
    change: Mapped[str] = mapped_column(Text)
    payer: Mapped[bytes | None] = mapped_column(LargeBinary)
    payee: Mapped[bytes | None] = mapped_column(LargeBinary)
    amount: Mapped[Decimal | None] = mapped_column(Numeric)
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
