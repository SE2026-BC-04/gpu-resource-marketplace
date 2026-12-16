"""Public, read-only DTOs for the network/explorer API.

Only finalized persisted facts belong in this response. Pending intents, internal row IDs,
operator quarantine details, and database error text are never represented here.
"""
from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

class ExplorerContract(StrEnum):
    COMPUTE_TOKEN = "ComputeToken"
    GPU_REGISTRY = "GPURegistry"
    JOB_ESCROW = "JobEscrow"
    RESULT_ANCHOR = "ResultAnchor"

class ProjectionStatus(StrEnum):
    PENDING = "pending"
    FINALIZED = "finalized"
    STALE = "stale"
    QUARANTINED = "quarantined"
    UNAVAILABLE = "unavailable"

class ProjectionReason(StrEnum):
    STREAM_NOT_STARTED = "stream_not_started"
    FRESHNESS_UNVERIFIED = "freshness_unverified"
    FRESHNESS_STALE = "freshness_stale"
    CHECKPOINT_QUARANTINED = "checkpoint_quarantined"
    MANIFEST_UNCONFIGURED = "manifest_unconfigured"
    DATABASE_UNAVAILABLE = "database_unavailable"
    PROJECTION_NOT_LANDED = "projection_not_landed"

class EscrowState(StrEnum):
    FUNDED = "FUNDED"
    BOUND = "BOUND"
    PAID = "PAID"
    REFUNDED = "REFUNDED"

class PublicContractDeployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    address: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    deployment_id: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")

class PublicNetworkManifest(BaseModel):
    """Validated public subset of a real deployment manifest; there are no defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    chain_id: int = Field(gt=0)
    network: str = Field(min_length=1, max_length=64)
    contracts: dict[str, PublicContractDeployment]

    @model_validator(mode="after")
    def require_all_contracts(self) -> PublicNetworkManifest:
        if set(self.contracts) != {item.value for item in ExplorerContract}:
            raise ValueError("manifest must bind every canonical contract")
        return self

class ExplorerCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    block_number: int = Field(ge=0)
    block_hash: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    generation: int = Field(ge=0)

FreshnessCheck = Callable[[ExplorerContract, ExplorerCheckpoint], bool]

class ExplorerEventReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    tx_hash: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    log_index: int = Field(ge=0)

class ExplorerEscrow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    escrow_id: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    payer: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    payee: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    amount_base_units: str = Field(pattern=r"^[1-9][0-9]*$")
    expires_at: int = Field(ge=0)
    state: EscrowState
    funding_event: ExplorerEventReference
    binding_event: ExplorerEventReference | None = None
    terminal_event: ExplorerEventReference | None = None

class ExplorerStream(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    contract: ExplorerContract
    status: ProjectionStatus
    reason: ProjectionReason | None = None
    checkpoint: ExplorerCheckpoint | None = None
    escrows: tuple[ExplorerEscrow, ...] = ()
    next_after_escrow_id: str | None = Field(default=None, pattern=r"^0x[0-9a-fA-F]{64}$")

class NetworkExplorerSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal[1]
    manifest: PublicNetworkManifest | None
    streams: tuple[ExplorerStream, ...]

    @model_validator(mode="after")
    def require_canonical_stream_order(self) -> NetworkExplorerSnapshot:
        order = tuple(item.contract for item in self.streams)
        if order != tuple(ExplorerContract):
            raise ValueError("streams must contain each canonical contract in order")
        return self
