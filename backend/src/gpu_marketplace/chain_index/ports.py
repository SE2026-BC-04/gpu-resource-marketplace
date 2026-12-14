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


class EscrowState(StrEnum):
    FUNDED = "FUNDED"
    BOUND = "BOUND"
    PAID = "PAID"
    REFUNDED = "REFUNDED"


@dataclass(frozen=True)
class EscrowProjection:
    """Exact persisted escrow row used to reconcile atomic deployment initialization."""

    escrow_id: bytes
    payer: bytes
    payee: bytes
    amount: int
    expires_at: int
    state: EscrowState
    funding_event: tuple[bytes, int]
    binding_event: tuple[bytes, int] | None
    terminal_event: tuple[bytes, int] | None
    version: int

    def __post_init__(self) -> None:
        require_bytes(self.escrow_id, 32, "escrow_id", nonzero=True)
        require_bytes(self.payer, 20, "payer", nonzero=True)
        require_bytes(self.payee, 20, "payee", nonzero=True)
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require_int(self.expires_at, "expires_at")
        require(isinstance(self.state, EscrowState), "state")
        for name in ("funding_event", "binding_event", "terminal_event"):
            key = getattr(self, name)
            if key is not None:
                require(type(key) is tuple and len(key) == 2, name)
                require_bytes(key[0], 32, f"{name}.tx_hash")
                require_int(key[1], f"{name}.log_index")
        require(self.funding_event is not None, "funding_event")
        require_int(self.version, "version", minimum=1)
        require(
            (self.state is EscrowState.FUNDED and self.binding_event is None and self.terminal_event is None)
            or (self.state is EscrowState.BOUND and self.binding_event is not None and self.terminal_event is None)
            or (self.state is EscrowState.PAID and self.binding_event is not None and self.terminal_event is not None)
            or (self.state is EscrowState.REFUNDED and self.terminal_event is not None),
            "state_events",
        )


def initial_escrow_projections(changes: tuple[EscrowChange, ...]) -> tuple[EscrowProjection, ...]:
    """Derive exact escrow rows from an ordered deployment-block transition sequence."""
    projections: dict[bytes, EscrowProjection] = {}
    for change in changes:
        key = (change.tx_hash, change.log_index)
        current = projections.get(change.escrow_id)
        if isinstance(change.change, Funded):
            require(current is None, "duplicate_funding")
            fact = change.change
            projections[change.escrow_id] = EscrowProjection(
                change.escrow_id, fact.payer, fact.payee, fact.amount, fact.expires_at,
                EscrowState.FUNDED, key, None, None, 1,
            )
        elif isinstance(change.change, Bound):
            require(current is not None and current.state is EscrowState.FUNDED, "invalid_binding")
            projections[change.escrow_id] = EscrowProjection(
                current.escrow_id, current.payer, current.payee, current.amount, current.expires_at,
                EscrowState.BOUND, current.funding_event, key, None, current.version + 1,
            )
        elif isinstance(change.change, Paid):
            require(current is not None and current.state is EscrowState.BOUND, "invalid_payment")
            projections[change.escrow_id] = EscrowProjection(
                current.escrow_id, current.payer, current.payee, current.amount, current.expires_at,
                EscrowState.PAID, current.funding_event, current.binding_event, key, current.version + 1,
            )
        else:
            require(current is not None and current.state in {EscrowState.FUNDED, EscrowState.BOUND}, "invalid_refund")
            projections[change.escrow_id] = EscrowProjection(
                current.escrow_id, current.payer, current.payee, current.amount, current.expires_at,
                EscrowState.REFUNDED, current.funding_event, current.binding_event, key, current.version + 1,
            )
    return tuple(projections[key] for key in sorted(projections))


def check_initialization_shape(
    block: FinalizedBlock, events: tuple[FinalizedEvent, ...], changes: tuple[EscrowChange, ...]
) -> None:
    """Validate complete, ordered deployment-block facts before atomic initialization."""
    check_batch_shape(block.number - 1, (block,), events)
    event_keys = {(event.tx_hash, event.log_index) for event in events}
    change_keys = [(change.tx_hash, change.log_index) for change in changes]
    require(len(change_keys) == len(set(change_keys)) and all(key in event_keys for key in change_keys), "changes")
    event_blocks = {(event.tx_hash, event.log_index): event.block_number for event in events}
    positions = [(event_blocks[key], key[1]) for key in change_keys]
    require(positions == sorted(positions), "changes")
    initial_escrow_projections(changes)


@dataclass(frozen=True)
class InitializationProof:
    """Immutable deployment-time facts and projections committed atomically at initialization."""

    stream: DeploymentKey
    block: FinalizedBlock
    events: tuple[FinalizedEvent, ...]
    projection_changes: tuple[EscrowChange, ...]
    escrow_projections: tuple[EscrowProjection, ...]


def expected_initialization_proof(
    stream: DeploymentKey,
    block: FinalizedBlock,
    events: tuple[FinalizedEvent, ...],
    changes: tuple[EscrowChange, ...],
) -> InitializationProof:
    """Build the exact immutable initialization proof expected from the provider."""
    return InitializationProof(stream, block, events, changes, initial_escrow_projections(changes))


@dataclass(frozen=True)
class InitializationReadback:
    """Current checkpoint plus immutable initialization proof, unaffected by later escrow transitions."""

    checkpoint: Checkpoint | None
    proof: InitializationProof | None


def initialization_applied(
    stored: InitializationReadback,
    stream: DeploymentKey,
    block: FinalizedBlock,
    events: tuple[FinalizedEvent, ...],
    changes: tuple[EscrowChange, ...],
) -> bool:
    """Accept exact immutable initialization facts at a healthy checkpoint that may have advanced."""
    checkpoint = stored.checkpoint
    return (
        checkpoint is not None
        and checkpoint.stream == stream
        and checkpoint.block_number >= block.number
        and checkpoint.generation == 0
        and checkpoint.quarantine_reason is None
        and (checkpoint.block_number != block.number or checkpoint.block_hash == block.block_hash)
        and stored.proof == expected_initialization_proof(stream, block, events, changes)
    )


def initialization_escrow_ids(changes: tuple[EscrowChange, ...]) -> tuple[bytes, ...]:
    """The exact projection-key set required in the immutable initialization proof."""
    return tuple(sorted({change.escrow_id for change in changes}))


def initialization_absent(stored: InitializationReadback) -> bool:
    """An empty checkpoint/proof snapshot proves that atomic initialization did not commit."""
    return stored.checkpoint is None and stored.proof is None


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
    """Stored facts for an apply_finalized block range, read after taking the checkpoint lock."""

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

    def start_stream(
        self,
        stream: DeploymentKey,
        block: FinalizedBlock,
        events: tuple[FinalizedEvent, ...],
        projection_changes: tuple[EscrowChange, ...],
    ) -> StartResult:
        """Atomically create generation-0 checkpoint, deployment block, events and escrow rows.

        The adapter serializes initialization by deployment key. All facts are committed in one transaction or
        rolled back together. Exact repeats return ALREADY_RECORDED without reapplying projections; differing facts
        return CONFLICT. Raises CommitOutcomeUnknown; reconcile with read_initialization before any retry.
        """
        ...

    def read_initialization(
        self, stream: DeploymentKey, deploy_block: int, escrow_ids: tuple[bytes, ...]
    ) -> InitializationReadback:
        """Read current checkpoint and exact immutable initialization proof under one lock.

        The proof includes the block, ordered events, original projection changes and deployment-time escrow
        snapshots for the requested escrow_ids. It is committed atomically with initial checkpoint, block, events
        and live projections, and is never rewritten by later transitions. Do not reconstruct it from mutable rows.
        """
        ...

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
        """Readback for an ``apply_finalized`` block range."""
        ...
