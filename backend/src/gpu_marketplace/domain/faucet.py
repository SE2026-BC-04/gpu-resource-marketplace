"""C-FAUCET durable claim reservation table.

Declarative mirror of migration ``0030_c_faucet_store``. The database triggers and grants remain owned by the
migration; this mapping keeps SQLAlchemy's complete schema metadata aligned with the installed schema.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import TIMESTAMPTZ, UUID_PK


class FaucetClaim(Base):
    __tablename__ = "faucet_claims"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_faucet_claims"),
        ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_faucet_claims_user", ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["wallet_binding_id"], ["wallet_bindings.id"], name="fk_faucet_claims_binding", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["chain_id", "token_contract", "deployment_id", "claim_id"],
            [
                "chain_actions.chain_id",
                "chain_actions.target_contract",
                "chain_actions.deployment_id",
                "chain_actions.action_id",
            ],
            name="fk_faucet_claims_action",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("user_id", "request_key", name="uq_faucet_claims_request_key"),
        UniqueConstraint("claim_id", name="uq_faucet_claims_claim_id"),
        CheckConstraint(
            "chain_id >= 0 AND octet_length(token_contract) = 20"
            " AND token_contract <> decode(repeat('00', 20), 'hex')"
            " AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex')"
            " AND octet_length(claim_id) = 32 AND claim_id <> decode(repeat('00', 32), 'hex')"
            " AND octet_length(request_fingerprint) = 32"
            " AND octet_length(recipient) = 20 AND recipient <> decode(repeat('00', 20), 'hex')"
            " AND amount = trunc(amount) AND amount > 0"
            " AND amount <= 115792089237316195423570985008687907853269984665640564039457584007913129639935"
            " AND claim_epoch >= 0 AND version >= 1",
            name="ck_faucet_claims_values",
        ),
        CheckConstraint(
            "claim_epoch::numeric * 86400 < expires_at"
            " AND expires_at::numeric <= (claim_epoch::numeric + 1) * 86400",
            name="ck_faucet_claims_expiry",
        ),
        CheckConstraint("state IN ('RESERVED', 'MINTED', 'RELEASED')", name="ck_faucet_claims_state"),
        Index(
            "ix_faucet_claims_account",
            "chain_id",
            "token_contract",
            "deployment_id",
            "user_id",
            "created_at",
            postgresql_where=text("state <> 'RELEASED'"),
        ),
        Index(
            "ix_faucet_claims_wallet",
            "chain_id",
            "token_contract",
            "deployment_id",
            "recipient",
            "created_at",
            postgresql_where=text("state <> 'RELEASED'"),
        ),
        Index(
            "ix_faucet_claims_epoch",
            "chain_id",
            "token_contract",
            "deployment_id",
            "claim_epoch",
            postgresql_where=text("state <> 'RELEASED'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    request_key: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    request_fingerprint: Mapped[bytes] = mapped_column(LargeBinary)
    wallet_binding_id: Mapped[uuid.UUID] = mapped_column(UUID_PK)
    chain_id: Mapped[int] = mapped_column(BigInteger)
    token_contract: Mapped[bytes] = mapped_column(LargeBinary)
    deployment_id: Mapped[bytes] = mapped_column(LargeBinary)
    claim_id: Mapped[bytes] = mapped_column(LargeBinary)
    recipient: Mapped[bytes] = mapped_column(LargeBinary)
    amount: Mapped[Decimal] = mapped_column(Numeric)
    claim_epoch: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(8), server_default=text("'RESERVED'"))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=text("clock_timestamp()"))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
