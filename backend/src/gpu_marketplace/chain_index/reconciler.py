"""Read-only reconciliation of one quarantined JobEscrow stream: inventory, finalized block, chain reads, report.

The database unit of work ends before the first RPC call. Nothing is written, sent, lifted or authorized. The same
database content and chain answers give the same bytes.

RPC work is sequential and has no total deadline: one block read per stored block below the finalized height, stopping
at the first divergent or unreadable one, then one ``getEscrow`` per stored escrow. A healthy prefix is therefore as
long as the projection, so this is meant for the disposable profile only.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from gpu_marketplace.chain_accounts.siwe_v1 import keccak256
from gpu_marketplace.chain_index.finality_source import (
    FinalitySource,
    observe_finalized_block,
)
from gpu_marketplace.chain_index.recovery_report import (
    BlockRef,
    ChainReading,
    EscrowValue,
    RecoveryReport,
    build_recovery_report,
    decode_get_escrow,
)
from gpu_marketplace.common.a_rpc_manifest import ManifestValidationResult
from gpu_marketplace.common.a_rpc_readonly import BlockRef as RpcBlockRef
from gpu_marketplace.common.a_rpc_readonly import JsonRpcReadClient, RpcFailure
from gpu_marketplace.common.manifest_streams import manifest_streams
from gpu_marketplace.repositories.recovery_inventory import read_recovery_inventory
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork

_GET_ESCROW = keccak256(b"getEscrow(bytes32)")[:4]


async def reconcile_quarantined_escrow_stream(
    unit_of_work: PostgresUnitOfWork,
    rpc: JsonRpcReadClient,
    validation: ManifestValidationResult | None,
    *,
    manifest_sha256: str,
    source: FinalitySource,
    checkpoint_file: Path | None = None,
) -> RecoveryReport | None:
    """Return the report, or ``None`` when the manifest is unproven or the stream is not quarantined.

    Raises ``InventoryUnavailable`` when the database read did not complete.
    """
    streams = manifest_streams(validation, manifest_sha256=manifest_sha256)
    if streams is None:
        return None
    stream = streams.job_escrow
    inventory = await asyncio.to_thread(read_recovery_inventory, unit_of_work, stream)
    if inventory is None:
        return None
    finality = await observe_finalized_block(
        rpc,
        validation,
        manifest_sha256=manifest_sha256,
        source=source,
        checkpoint_file=checkpoint_file,
    )

    blocks = [
        BlockRef(row["block_number"], row["block_hash"]) for row in inventory.blocks
    ]
    escrows = {
        row["escrow_id"]: EscrowValue(
            row["state"],
            row["payer"],
            row["payee"],
            int(row["amount"]),
            int(row["expires_at"]),
        )
        for row in inventory.escrows
    }
    at: BlockRef | None = None
    canonical: dict[int, bytes | None] = {}
    readings: dict[bytes, ChainReading] = {}
    if finality.number is not None:
        at = BlockRef(finality.number, finality.block_hash)
        canonical[at.number] = at.block_hash
        # Ascending order: the proof ends at the first block it cannot confirm, so no later block is asked for.
        for block in blocks:
            if block.number >= at.number:
                break
            try:
                seen = await rpc.get_block_by_number(block.number)
            except RpcFailure:
                canonical[block.number] = None
                break
            canonical[block.number] = bytes.fromhex(seen.block_hash[2:])
            if canonical[block.number] != block.block_hash:
                break
        pinned = RpcBlockRef(at.number, "0x" + at.block_hash.hex())
        for escrow_id in escrows:
            try:
                data = await rpc.eth_call(
                    "0x" + stream.contract.hex(), _GET_ESCROW + escrow_id, pinned
                )
                value = decode_get_escrow(data)
            except RpcFailure:
                value = None
            readings[escrow_id] = ChainReading(at.block_hash, value)

    return build_recovery_report(
        validation,
        manifest_sha256=manifest_sha256,
        quarantine_reason=inventory.checkpoint["quarantine_reason"],
        generation=inventory.checkpoint["generation"],
        verified_block=at,
        finality=finality,
        stored_blocks=blocks,
        canonical_hashes=canonical,
        stored_escrows=escrows,
        chain_readings=readings,
        inventory=inventory,
    )
