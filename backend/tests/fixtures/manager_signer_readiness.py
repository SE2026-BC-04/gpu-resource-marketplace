"""Shape-only G1 fixture. It carries no real key material or proof."""

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TestOnlySignerReadinessShape:
    """Test DTO shape only; this value cannot attest to signer readiness."""

    test_marker: ClassVar[str] = "TEST_ONLY_NOT_PROOF"
    worker_id: UUID
    key_id: UUID
    public_key_fingerprint: str
    proof_expires_at: datetime


def make_test_only_signer_readiness_shape(
    *,
    proof_expires_at: datetime,
) -> TestOnlySignerReadinessShape:
    """Create deterministic, non-cryptographic fields for isolated tests."""
    return TestOnlySignerReadinessShape(
        worker_id=UUID("00000000-0000-4000-8000-000000000001"),
        key_id=UUID("00000000-0000-4000-8000-000000000002"),
        public_key_fingerprint="0" * 64,
        proof_expires_at=proof_expires_at,
    )
