import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.columns import NEW_UUID, NOW, TIMESTAMPTZ, UUID_PK


class GpuListing(Base):
    __tablename__ = "gpu_listings"
    __table_args__ = (
        UniqueConstraint("id", "worker_id", name="uq_gpu_listings_id_worker_id"),
        CheckConstraint("btrim(gpu_model) <> ''", name="ck_gpu_listings_gpu_model_nonblank"),
        CheckConstraint("vram_gb > 0", name="ck_gpu_listings_vram_positive"),
        CheckConstraint("total_gpu_count > 0", name="ck_gpu_listings_total_positive"),
        CheckConstraint(
            "allocated_gpu_count >= 0 AND allocated_gpu_count <= total_gpu_count",
            name="ck_gpu_listings_allocated_range",
        ),
        CheckConstraint("status IN ('ACTIVE','PAUSED')", name="ck_gpu_listings_status"),
        CheckConstraint(
            "mock_price_per_hour IS NULL OR mock_price_per_hour >= 0",
            name="ck_gpu_listings_price_nonnegative",
        ),
        CheckConstraint(
            "price_per_gpu_second_base_units IS NULL OR (price_per_gpu_second_base_units > 0"
            " AND price_per_gpu_second_base_units <= "
            "115792089237316195423570985008687907853269984665640564039457584007913129639935"
            " AND scale(price_per_gpu_second_base_units) = 0)",
            name="ck_gpu_listings_price_base_units",
        ),
        CheckConstraint("listing_version > 0 AND price_version > 0", name="ck_gpu_listings_versions"),
        Index("ix_gpu_listings_worker_id_status", "worker_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID_PK, primary_key=True, server_default=NEW_UUID)
    worker_id: Mapped[uuid.UUID] = mapped_column(
        UUID_PK, ForeignKey("workers.id", name="fk_gpu_listings_worker_id", ondelete="RESTRICT")
    )
    gpu_model: Mapped[str] = mapped_column(String(160))
    vram_gb: Mapped[int] = mapped_column(Integer)
    total_gpu_count: Mapped[int] = mapped_column(Integer)
    allocated_gpu_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(8), server_default=text("'ACTIVE'"))
    mock_price_per_hour: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    # Migration 0024. The funded unit price is written only by the versioned write; the versions are database-owned.
    price_per_gpu_second_base_units: Mapped[Decimal | None] = mapped_column(Numeric)
    listing_version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    price_version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMPTZ, server_default=NOW)
