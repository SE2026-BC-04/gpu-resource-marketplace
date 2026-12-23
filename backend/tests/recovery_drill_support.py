"""Test-only reader for the R-A2/R-B drill: collects the report inputs from a disposable PostgreSQL and Anvil.

It is not the reconciler's inventory adapter. It reads one stream with the existing relay login in a READ ONLY,
REPEATABLE READ transaction, and the chain through JSON-RPC. Run as a script it reads its arguments as JSON on stdin,
so that a second process can rebuild the report from the database and the chain alone.
"""

from __future__ import annotations

import json
import sys

import httpx
from gpu_marketplace.chain_index.recovery_report import (
    BlockRef,
    ChainReading,
    EscrowValue,
    RecoveryReport,
    build_recovery_report,
    decode_get_escrow,
)
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    load_and_validate_manifest_json,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

_STREAM = "chain_id = :chain AND contract = :contract AND deployment_id = :deployment"


def rpc(url: str, method: str, *params: object) -> object:
    """The JSON-RPC result, or ``None`` when the node answers with an error."""
    answer = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}, timeout=10)
    return answer.json().get("result")


def build(
    engine: Engine,
    rpc_url: str,
    *,
    manifest_json: str,
    manifest_sha256: str,
    selector: bytes,
    finality_depth: int,
    finalized_offset: int = 0,
    call_target: bytes | None = None,
    call_block: bytes | None = None,
) -> RecoveryReport:
    """``finalized_offset`` lowers the finalized height. ``call_target`` makes every escrow read return no data and
    ``call_block`` names an unknown block, so the node answers every escrow read with an error."""
    validation = load_and_validate_manifest_json(manifest_json, purpose=ManifestPurpose.ANVIL_VERIFICATION)
    escrow = validation.manifest["contracts"]["JobEscrow"]
    contract = bytes.fromhex(escrow["address"][2:])
    deployment = bytes.fromhex(validation.manifest["deploymentId"][2:])
    key = {"chain": validation.manifest["chainId"], "contract": contract, "deployment": deployment}

    with engine.connect().execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True) as c:
        checkpoint = c.execute(
            text(f"SELECT generation, quarantine_reason FROM indexer_checkpoints WHERE {_STREAM}"), key
        ).one()
        blocks = [
            BlockRef(number, bytes(value))
            for number, value in c.execute(
                text(f"SELECT block_number, block_hash FROM chain_blocks WHERE {_STREAM}"), key
            )
        ]
        stored = {
            bytes(row.escrow_id): EscrowValue(
                row.state, bytes(row.payer), bytes(row.payee), int(row.amount), int(row.expires_at)
            )
            for row in c.execute(
                text(f"SELECT escrow_id, state, payer, payee, amount, expires_at FROM chain_escrows WHERE {_STREAM}"),
                key,
            )
        }

    finalized = int(rpc(rpc_url, "eth_blockNumber"), 16) - finality_depth - finalized_offset

    def canonical(number: int) -> bytes | None:
        block = rpc(rpc_url, "eth_getBlockByNumber", hex(number), False) if number <= finalized else None
        return None if block is None else bytes.fromhex(block["hash"][2:])

    verified = int(rpc(rpc_url, "eth_blockNumber"), 16) - finality_depth
    at = BlockRef(verified, bytes.fromhex(rpc(rpc_url, "eth_getBlockByNumber", hex(verified), False)["hash"][2:]))
    target = "0x" + (call_target or contract).hex()
    readings = {}
    for escrow_id in stored:
        data = rpc(
            rpc_url,
            "eth_call",
            {"to": target, "data": "0x" + (selector + escrow_id).hex()},
            {"blockHash": "0x" + (call_block or at.block_hash).hex()},
        )
        value = None if data is None else decode_get_escrow(bytes.fromhex(data[2:]))
        readings[escrow_id] = ChainReading(at.block_hash, value)

    report = build_recovery_report(
        validation,
        manifest_sha256=manifest_sha256,
        quarantine_reason=checkpoint.quarantine_reason,
        generation=checkpoint.generation,
        verified_block=at,
        finalized_height=finalized,
        stored_blocks=blocks,
        canonical_hashes={block.number: canonical(block.number) for block in blocks} | {at.number: canonical(at.number)},
        stored_escrows=stored,
        chain_readings=readings,
    )
    assert report is not None
    return report


if __name__ == "__main__":
    arguments = json.loads(sys.stdin.read())
    sys.stdout.write(
        build(
            create_engine(arguments.pop("database_url")),
            arguments.pop("rpc_url"),
            selector=bytes.fromhex(arguments.pop("selector")),
            **arguments,
        ).canonical_bytes.hex()
    )
