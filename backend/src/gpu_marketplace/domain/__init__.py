"""Importing this package registers every approved table mapping through migration 0030 on ``Base.metadata``."""

from gpu_marketplace.domain.audit import AuditEvent
from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.chain_index import (
    ChainBlock,
    ChainEscrow,
    ChainEvent,
    IndexerCheckpoint,
    IndexerInitializationChange,
)
from gpu_marketplace.domain.chain_relay import ChainAction, ChainNonceLane, ChainTxAttempt
from gpu_marketplace.domain.disputes import Dispute, RetentionException
from gpu_marketplace.domain.escrow_intents import EscrowIntent, StorageAttachmentPin
from gpu_marketplace.domain.evidence import JobReputationContribution, ResultInbox, SignedResult
from gpu_marketplace.domain.execution import Allocation, ExecutionAttempt, ExecutionOutbox
from gpu_marketplace.domain.faucet import FaucetClaim
from gpu_marketplace.domain.identity import (
    Role,
    User,
    UserRole,
    Worker,
    WorkerPublicKey,
    WorkerReputationAggregate,
)
from gpu_marketplace.domain.jobs import Job, SimulationReference
from gpu_marketplace.domain.listings import GpuListing
from gpu_marketplace.domain.provider_registrations import IndexerStreamVerification, ProviderRegistration
from gpu_marketplace.domain.storage import StorageObject, StorageOperation, StorageQuota
from gpu_marketplace.domain.wallet import WalletBinding, WalletChallenge

__all__ = [
    "Allocation",
    "AuditEvent",
    "Base",
    "ChainAction",
    "ChainBlock",
    "ChainEscrow",
    "ChainEvent",
    "ChainNonceLane",
    "ChainTxAttempt",
    "Dispute",
    "EscrowIntent",
    "ExecutionAttempt",
    "ExecutionOutbox",
    "FaucetClaim",
    "GpuListing",
    "IndexerCheckpoint",
    "IndexerInitializationChange",
    "IndexerStreamVerification",
    "Job",
    "JobReputationContribution",
    "ProviderRegistration",
    "ResultInbox",
    "RetentionException",
    "Role",
    "SignedResult",
    "SimulationReference",
    "StorageAttachmentPin",
    "StorageObject",
    "StorageOperation",
    "StorageQuota",
    "User",
    "UserRole",
    "WalletBinding",
    "WalletChallenge",
    "Worker",
    "WorkerPublicKey",
    "WorkerReputationAggregate",
]
