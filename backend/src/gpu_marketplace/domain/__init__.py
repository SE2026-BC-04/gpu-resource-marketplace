"""Importing this package registers every Phase 1B, Phase 2B R1, Phase 3 dispute and storage mapping on ``Base.metadata``."""

from gpu_marketplace.domain.audit import AuditEvent
from gpu_marketplace.domain.base import Base
from gpu_marketplace.domain.disputes import Dispute, RetentionException
from gpu_marketplace.domain.evidence import JobReputationContribution, ResultInbox, SignedResult
from gpu_marketplace.domain.execution import Allocation, ExecutionAttempt, ExecutionOutbox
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
from gpu_marketplace.domain.storage import StorageObject, StorageOperation, StorageQuota

__all__ = [
    "Allocation",
    "AuditEvent",
    "Base",
    "Dispute",
    "ExecutionAttempt",
    "ExecutionOutbox",
    "GpuListing",
    "Job",
    "JobReputationContribution",
    "ResultInbox",
    "RetentionException",
    "Role",
    "SignedResult",
    "SimulationReference",
    "StorageObject",
    "StorageOperation",
    "StorageQuota",
    "User",
    "UserRole",
    "Worker",
    "WorkerPublicKey",
    "WorkerReputationAggregate",
]
