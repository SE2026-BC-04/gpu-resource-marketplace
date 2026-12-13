"""PROPOSED B04B port for the A-IDX indexer (interface §2.2, §5.2 and §5.2.1).

This slice is the escrow projection only. Provider-registration projection (B04B-P) is a separate, additive slice: until
it lands, ``apply_finalized`` carries no provider change, so the indexer must not advance the registry stream.

No adapter, table or grant exists. Every call is one transaction owned by the adapter. Only finalized facts are passed
in; deciding finality and reading the chain are the caller's, outside any database transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from gpu_marketplace.common.chain_values import (
    MAX_UINT256,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)


@dataclass(frozen=True)
class Checkpoint:
    stream: DeploymentKey
    block_number: int
    block_hash: bytes
    generation: int
    quarantine_reason: str | None  # values are proposed by A-IDX; the column check follows


@dataclass(frozen=True)
class FinalizedBlock:
    number: int
    block_hash: bytes
    parent_hash: bytes
    timestamp: int

    def __post_init__(self) -> None:
        require_int(self.number, "number")
        require_bytes(self.block_hash, 32, "block_hash")
        require_bytes(self.parent_hash, 32, "parent_hash")
        require_int(self.timestamp, "timestamp")


@dataclass(frozen=True)
class FinalizedEvent:
    """One log of a finalized block; its key is ``(chain_id, tx_hash, log_index)``."""

    tx_hash: bytes
    log_index: int
    block_number: int
    block_hash: bytes
    topics: tuple[bytes, ...]
    data: bytes
    action_id: bytes | None
    action_digest: bytes | None

    def __post_init__(self) -> None:
        require_bytes(self.tx_hash, 32, "tx_hash")
        require_int(self.log_index, "log_index")
        require_int(self.block_number, "block_number")
        require_bytes(self.block_hash, 32, "block_hash")
        require(type(self.topics) is tuple and 1 <= len(self.topics) <= 4, "topics")
        for topic in self.topics:
            require_bytes(topic, 32, "topics")
        require(type(self.data) is bytes, "data")
        require((self.action_id is None) == (self.action_digest is None), "action_digest")
        if self.action_id is not None:
            require_bytes(self.action_id, 32, "action_id", nonzero=True)
            require_bytes(self.action_digest, 32, "action_digest", nonzero=True)


@dataclass(frozen=True)
class Funded:
    payer: bytes
    payee: bytes
    amount: int
    expires_at: int

    def __post_init__(self) -> None:
        require_bytes(self.payer, 20, "payer", nonzero=True)
        require_bytes(self.payee, 20, "payee", nonzero=True)
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require_int(self.expires_at, "expires_at")


@dataclass(frozen=True)
class Bound:
    pass


@dataclass(frozen=True)
class Paid:
    pass


@dataclass(frozen=True)
class Refunded:
    pass


@dataclass(frozen=True)
class EscrowChange:
    """One transition of ``chain_escrows`` and the event of the same batch that proves it."""

    escrow_id: bytes
    tx_hash: bytes
    log_index: int
    change: Funded | Bound | Paid | Refunded

    def __post_init__(self) -> None:
        require_bytes(self.escrow_id, 32, "escrow_id", nonzero=True)
        require_bytes(self.tx_hash, 32, "tx_hash")
        require_int(self.log_index, "log_index")
        require(isinstance(self.change, Funded | Bound | Paid | Refunded), "change")


class StartResult(StrEnum):
    CREATED = "CREATED"
    ALREADY_RECORDED = "ALREADY_RECORDED"
    CONFLICT = "CONFLICT"


class ApplyResult(StrEnum):
    APPLIED = "APPLIED"
    STALE_CHECKPOINT = "STALE_CHECKPOINT"
    GAP = "GAP"
    CONFLICT = "CONFLICT"
    QUARANTINED = "QUARANTINED"


class QuarantineResult(StrEnum):
    QUARANTINED = "QUARANTINED"
    STALE_CHECKPOINT = "STALE_CHECKPOINT"


def check_batch_shape(
    expected_block: int, blocks: tuple[FinalizedBlock, ...], events: tuple[FinalizedEvent, ...]
) -> None:
    """Contiguity and ordering a batch must have before it reaches the database. Parent hashes are the store's."""
    require(len(blocks) > 0, "blocks")
    require([block.number for block in blocks] == list(range(expected_block + 1, expected_block + 1 + len(blocks))),
            "blocks")
    hashes = {block.number: block.block_hash for block in blocks}
    require(all(hashes.get(event.block_number) == event.block_hash for event in events), "events")
    positions = [(event.block_number, event.log_index) for event in events]
    require(positions == sorted(set(positions)), "events")


@dataclass(frozen=True)
class BatchReadback:
    """Stored facts for a block range, read after taking the checkpoint lock."""

    checkpoint: Checkpoint | None
    blocks: tuple[FinalizedBlock, ...]  # by number
    events: tuple[FinalizedEvent, ...]  # by (block_number, log_index)


def batch_applied(
    stored: BatchReadback, blocks: tuple[FinalizedBlock, ...], events: tuple[FinalizedEvent, ...]
) -> bool:
    """A checkpoint ahead of the batch is not enough: every block and every event column must match."""
    return (
        stored.checkpoint is not None
        and stored.checkpoint.block_number >= blocks[-1].number
        and stored.blocks == blocks
        and stored.events == events
    )


class ChainIndexStore(Protocol):
    def read_checkpoint(self, stream: DeploymentKey) -> Checkpoint | None: ...

    def start_stream(self, stream: DeploymentKey, deploy_block: int, block_hash: bytes) -> StartResult: ...

    def apply_finalized(
        self,
        stream: DeploymentKey,
        expected_generation: int,
        expected_block: int,
        blocks: tuple[FinalizedBlock, ...],
        events: tuple[FinalizedEvent, ...],
        projection_changes: tuple[EscrowChange, ...],
    ) -> ApplyResult:
        """Blocks, events, projections and the checkpoint commit together; the checkpoint row is locked first.

        Raises ``CommitOutcomeUnknown``: compare ``read_batch`` over the batch's range with ``batch_applied``.
        """
        ...

    def quarantine(self, stream: DeploymentKey, expected_generation: int, reason: str) -> QuarantineResult:
        """Raises ``CommitOutcomeUnknown``: ``read_checkpoint`` shows the reason and the raised generation."""
        ...

    def read_batch(self, stream: DeploymentKey, first_block: int, last_block: int) -> BatchReadback:
        """Readback for ``start_stream`` (the deploy block alone) and ``apply_finalized``."""
        ...
