"""Typed internal TX-ALLOCATE boundary; proof provenance belongs to Manager."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID


BlockedReason = Literal[
    "LISTING_NOT_ACTIVE", "HEAD_DOES_NOT_FIT", "SIGNER_NOT_READY", "WORKER_SECURITY_HOLD"
]
NoopReason = Literal["NO_QUEUED_HEAD", "LISTING_NOT_FOUND", "LOCK_BUSY"]


@dataclass(frozen=True, slots=True)
class SignerReadiness:
    worker_id: UUID
    key_id: UUID
    public_key_fingerprint: str
    proof_expires_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.worker_id, UUID) or not isinstance(self.key_id, UUID):
            raise ValueError("signer identities must be UUIDs")
        fingerprint = self.public_key_fingerprint
        if not isinstance(fingerprint, str) or len(fingerprint) != 64 or any(
            character not in "0123456789abcdef" for character in fingerprint
        ):
            raise ValueError("fingerprint must be lowercase SHA-256 hex")
        if (
            not isinstance(self.proof_expires_at, datetime)
            or self.proof_expires_at.utcoffset() is None
        ):
            raise ValueError("proof expiry must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Allocated:
    job_id: UUID
    attempt_id: UUID
    event_id: UUID


@dataclass(frozen=True, slots=True)
class Blocked:
    reason: BlockedReason


@dataclass(frozen=True, slots=True)
class Noop:
    reason: NoopReason


@dataclass(frozen=True, slots=True)
class CommitOutcomeUnknown:
    listing_id: UUID
    job_id: UUID
    attempt_id: UUID
    event_id: UUID


AllocationOutcome = Allocated | Blocked | Noop | CommitOutcomeUnknown
