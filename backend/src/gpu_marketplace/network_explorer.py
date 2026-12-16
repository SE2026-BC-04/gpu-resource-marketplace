"""Public, read-only DTOs for the network/explorer API.

Only finalized persisted facts belong in this response. Pending intents, internal row IDs,
operator quarantine details, and database error text are never represented here.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum
from typing import Any, Literal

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
    """Public identity projection for one C-ABI contract entry."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    address: str = Field(pattern=r"^0x[0-9a-fA-F]{40}$")
    version: str = Field(min_length=1)
    stream_deployment_id: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    reused: bool | None = None
    prior_manifest_deployment_id: str | None = Field(
        default=None,
        pattern=r"^0x[0-9a-fA-F]{64}$",
    )

    @model_validator(mode="after")
    def validate_stream_identity(self) -> PublicContractDeployment:
        if int(self.address[2:], 16) == 0:
            raise ValueError("contract address must be non-zero")
        if int(self.stream_deployment_id[2:], 16) == 0:
            raise ValueError("contract stream deployment ID must be non-zero")
        if self.prior_manifest_deployment_id is not None and int(
            self.prior_manifest_deployment_id[2:], 16
        ) == 0:
            raise ValueError("prior manifest deployment ID must be non-zero")
        if self.reused is True:
            if self.prior_manifest_deployment_id != self.stream_deployment_id:
                raise ValueError("reused contract identity must match its prior manifest")
        elif self.prior_manifest_deployment_id is not None:
            raise ValueError("prior manifest identity is only valid for a reused contract")
        return self


class PublicNetworkManifest(BaseModel):
    """Public projection derived from an already validated C-ABI manifest.

    The public DTO keeps the manifest's top-level deployment identity and the original
    constructor deployment identity for each contract stream. It intentionally omits
    governance, provenance, and configuration details that the explorer does not need.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    manifest_version: Literal[1]
    revision: int = Field(ge=1)
    manifest_class: Literal["placeholder-fixture", "anvil-verification", "release"]
    deployment_id: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")
    previous_deployment_id: str | None = Field(
        pattern=r"^0x[0-9a-fA-F]{64}$"
    )
    environment: Literal["anvil", "sepolia"]
    chain_id: Literal[31337, 11155111]
    contracts: dict[str, PublicContractDeployment]

    @classmethod
    def from_validated_cabi(
        cls,
        document: Mapping[str, Any],
    ) -> PublicNetworkManifest:
        """Project canonical fields from a C-ABI document after its source validator ran.

        This method is not a replacement for C-ABI schema or semantic validation. Callers
        must pass the exact validated manifest document; required identity fields are still
        checked here before they can affect public projection reads.
        """
        try:
            raw_contracts = document["contracts"]
            if not isinstance(raw_contracts, Mapping):
                raise TypeError
            expected_contracts = {contract.value for contract in ExplorerContract}
            if set(raw_contracts) != expected_contracts:
                raise ValueError

            public_contracts: dict[str, dict[str, Any]] = {}
            for contract in ExplorerContract:
                raw_contract = raw_contracts[contract.value]
                if not isinstance(raw_contract, Mapping):
                    raise TypeError
                provenance = raw_contract["provenance"]
                if not isinstance(provenance, Mapping):
                    raise TypeError
                constructor_args = provenance["constructorArgs"]
                if not isinstance(constructor_args, Mapping):
                    raise TypeError
                public_entry: dict[str, Any] = {
                    "address": raw_contract["address"],
                    "version": raw_contract["version"],
                    "stream_deployment_id": constructor_args["deploymentId_"],
                }
                if contract is ExplorerContract.COMPUTE_TOKEN:
                    public_entry["reused"] = raw_contract["reused"]
                    prior_manifest = raw_contract.get("priorManifest")
                    if prior_manifest is not None:
                        if not isinstance(prior_manifest, Mapping):
                            raise TypeError
                        public_entry["prior_manifest_deployment_id"] = prior_manifest[
                            "deploymentId"
                        ]
                public_contracts[contract.value] = public_entry

            public_document = {
                "manifest_version": document["manifestVersion"],
                "revision": document["revision"],
                "manifest_class": document["manifestClass"],
                "deployment_id": document["deploymentId"],
                "previous_deployment_id": document["previousDeploymentId"],
                "environment": document["environment"],
                "chain_id": document["chainId"],
                "contracts": public_contracts,
            }
        except (KeyError, TypeError, ValueError):
            raise ValueError("C-ABI manifest is missing canonical public identity fields") from None

        # Keep Pydantic's structured validation errors intact for callers and tests.
        return cls.model_validate(public_document)

    @model_validator(mode="after")
    def validate_manifest_identity(self) -> PublicNetworkManifest:
        if int(self.deployment_id[2:], 16) == 0:
            raise ValueError("manifest deployment ID must be non-zero")
        if self.previous_deployment_id is not None and int(
            self.previous_deployment_id[2:], 16
        ) == 0:
            raise ValueError("previous deployment ID must be non-zero")
        if (self.environment, self.chain_id) not in {
            ("anvil", 31337),
            ("sepolia", 11155111),
        }:
            raise ValueError("manifest environment and chain ID do not match")
        expected_contracts = {item.value for item in ExplorerContract}
        if set(self.contracts) != expected_contracts:
            raise ValueError("manifest must bind every canonical contract")
        for name, contract in self.contracts.items():
            if name == ExplorerContract.COMPUTE_TOKEN.value:
                if contract.reused is None:
                    raise ValueError("ComputeToken reuse state is required")
                if contract.reused:
                    if self.previous_deployment_id is None:
                        raise ValueError("reused ComputeToken requires a previous deployment")
                    if contract.stream_deployment_id != contract.prior_manifest_deployment_id:
                        raise ValueError("reused ComputeToken must retain prior stream identity")
                elif contract.stream_deployment_id != self.deployment_id:
                    raise ValueError("new ComputeToken must use current deployment identity")
            else:
                if contract.reused is not None or contract.prior_manifest_deployment_id is not None:
                    raise ValueError("reuse metadata is only valid for ComputeToken")
                if contract.stream_deployment_id != self.deployment_id:
                    raise ValueError("contract stream identity must match its deployment")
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
