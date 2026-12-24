"""The projection inventory of one quarantined JobEscrow stream (TV2 read contract ``8023520223``, TV1 D1).

One ``read`` unit of work under ``gpm_relay_app``: the shared stream fence first, then the checkpoint, blocks, escrows,
events and actions with their attempts. No row lock, no other advisory lock, no write and no RPC. ``signed_tx`` and
``calldata`` are not read. The inventory is the projection up to the checkpoint block: it is not a complete on-chain
inventory and it holds no business row.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.repositories.unit_of_work import (
    RELAY_IDENTITY,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

_STREAM = (
    "chain_id = :chain_id AND contract = :contract AND deployment_id = :deployment_id"
)
_FENCE = text("SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))")
_CHECKPOINT = text(
    "SELECT deploy_block_number, block_number, block_hash, generation, quarantine_reason"
    f" FROM indexer_checkpoints WHERE {_STREAM}"
)
_BLOCKS = text(
    f"SELECT block_number, block_hash, parent_hash FROM chain_blocks WHERE {_STREAM} ORDER BY block_number"
)
_ESCROWS = text(
    "SELECT escrow_id, payer, payee, amount, expires_at, state, funding_tx_hash, funding_log_index,"
    " binding_tx_hash, binding_log_index, terminal_tx_hash, terminal_log_index, version"
    f" FROM chain_escrows WHERE {_STREAM} ORDER BY escrow_id"
)
_EVENTS = text(
    "SELECT tx_hash, log_index, block_number, block_hash"
    f" FROM chain_events WHERE {_STREAM} ORDER BY block_number, log_index"
)
_ACTIONS = text(
    "SELECT a.id, a.action_id, a.kind, a.state, a.quarantine_reason, a.obligation_id, a.expected_digest,"
    " a.close_block_number, a.close_block_hash, a.event_tx_hash, a.event_log_index, a.version,"
    " t.seq AS attempt_seq, t.id AS attempt_id, t.action_ref, t.signer, t.nonce, t.tx_hash, t.replaces, t.outcome,"
    " t.block_number AS attempt_block_number, t.block_hash AS attempt_block_hash, t.receipt_status,"
    " t.event_tx_hash AS attempt_event_tx_hash, t.event_log_index AS attempt_event_log_index"
    " FROM chain_actions AS a LEFT JOIN chain_tx_attempts AS t ON t.action_ref = a.id"
    " WHERE a.chain_id = :chain_id AND a.target_contract = :contract AND a.deployment_id = :deployment_id"
    " ORDER BY a.action_id, a.id, t.seq"
)


class InventoryUnavailable(Exception):
    """The read did not complete: there is no inventory and no partial one."""


@dataclass(frozen=True, slots=True)
class RecoveryInventory:
    stream: DeploymentKey
    checkpoint: dict[str, Any]
    blocks: tuple[dict[str, Any], ...]
    escrows: tuple[dict[str, Any], ...]
    events: tuple[dict[str, Any], ...]
    actions: tuple[dict[str, Any], ...]


def read_recovery_inventory(
    unit_of_work: PostgresUnitOfWork, stream: DeploymentKey
) -> RecoveryInventory | None:
    """Return the inventory, or ``None`` when the stream has no checkpoint or is not quarantined."""
    if unit_of_work._identity is not RELAY_IDENTITY:
        raise ValueError(
            "the recovery inventory requires the gpm_relay_app database identity"
        )
    key = {
        "chain_id": stream.chain_id,
        "contract": stream.contract,
        "deployment_id": stream.deployment_id,
    }
    name = f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"

    def rows(tx: Transaction, statement: Any) -> tuple[dict[str, Any], ...]:
        return tuple(
            {
                column: bytes(value) if isinstance(value, memoryview) else value
                for column, value in row._mapping.items()
            }
            for row in tx.execute(statement, key)
        )

    def body(tx: Transaction) -> RecoveryInventory | None:
        tx.execute(_FENCE, {"name": name})
        checkpoint = rows(tx, _CHECKPOINT)
        if not checkpoint or checkpoint[0]["quarantine_reason"] is None:
            return None
        return RecoveryInventory(
            stream,
            checkpoint[0],
            rows(tx, _BLOCKS),
            rows(tx, _ESCROWS),
            rows(tx, _EVENTS),
            rows(tx, _ACTIONS),
        )

    try:
        return unit_of_work.read(body)
    except DependencyUnavailable:
        raise InventoryUnavailable from None
