"""The reconciler on a real reorged settle: TV2's read contract, a simulated-finality checkpoint, PostgreSQL and Anvil."""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from faucet.test_faucet_anvil_native import make_finisher, store  # noqa: F401 - fixtures
from recovery_drill_support import _POLICY
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker
from test_chain_relay_postgres import engines  # noqa: F401 - fixtures
from test_recovery_report_drill_anvil_native import (  # noqa: F401 - fixtures
    _database_image,
    _test_manifest,
    pinned_rig,
)
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures
    _ENABLED,
    FINALITY_DEPTH,
    NOT_RUN_REASON,
    Rig,
    chain,
    database,
    rig,
)
from test_relay_indexer_reorg_native import (
    _bound_escrow,
    _settle,
    index_fault,
    reorg_to,
    snapshot,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

from gpu_marketplace.chain_index.finality_source import FinalitySource
from gpu_marketplace.chain_index.reconciler import reconcile_quarantined_escrow_stream
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.a_rpc_readonly import JsonRpcReadClient
from gpu_marketplace.repositories.recovery_inventory import read_recovery_inventory
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    PostgresUnitOfWork,
)
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)


def _unit(engine, identity=RELAY_IDENTITY) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessionmaker(engine),
        identity=identity,
        lock_timeout_ms=2_000,
        statement_timeout_ms=5_000,
    )


def test_the_reconciler_reads_the_contract_inventory_and_writes_nothing(
    pinned_rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rig = pinned_rig
    escrow_id = _bound_escrow(rig)
    action, ref, relay = _settle(rig, escrow_id, Decision.PAY)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    rig.mine()
    rig.step(relay, ref)
    escrow = rig.chain.addresses["JobEscrow"]
    escrow_only = [
        config for config in rig.configs() if config.stream.contract == escrow
    ]
    (stream,) = [config.stream for config in escrow_only]
    unit = _unit(rig.engines["relay"])
    assert read_recovery_inventory(unit, stream) is None  # not quarantined
    with monkeypatch.context() as patch:
        patch.setattr(rig, "configs", lambda: escrow_only)
        assert index_fault(rig) is None
        reorg_to(rig, before, FINALITY_DEPTH + 2)
        assert index_fault(rig) == "FINALIZED_REORG"
    with pytest.raises(ValueError):
        read_recovery_inventory(_unit(rig.engines["relay"], MANAGER_IDENTITY), stream)

    manifest_json, pin = _test_manifest(rig)
    validation = load_and_validate_manifest_json(
        manifest_json, purpose=ManifestPurpose.ANVIL_VERIFICATION
    )
    rpc_url = str(rig.chain.rpc._client.base_url)
    height = int(rig.chain.rpc("eth_blockNumber"), 16) - FINALITY_DEPTH
    checkpoint = tmp_path / "checkpoint.json"
    checkpoint.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "simulatedFinality": True,
                "chainId": stream.chain_id,
                "manifestSha256": pin,
                "deploymentId": "0x" + stream.deployment_id.hex(),
                "blockNumber": height,
                "blockHash": rig.chain.rpc("eth_getBlockByNumber", hex(height), False)[
                    "hash"
                ],
            }
        ),
        encoding="utf-8",
    )

    def run(**changes):
        arguments = {
            "manifest_sha256": pin,
            "source": FinalitySource.SIMULATED_CHECKPOINT,
            "checkpoint_file": checkpoint,
        } | changes

        async def scenario():
            client = JsonRpcReadClient(rpc_url, _POLICY)
            try:
                return await reconcile_quarantined_escrow_stream(
                    unit, client, validation, **arguments
                )
            finally:
                await client.aclose()

        return asyncio.run(scenario())

    image, sent = _database_image(rig), len(rig.sent)
    report = run()
    document = json.loads(report.canonical_bytes)
    assert document["summary"] == {"MATCH": 0, "MISMATCH": 1, "UNKNOWN": 0}
    assert document["canonicalProof"]["status"] == "DIVERGED"
    assert (
        document["inventoryScope"] == "PROJECTION_UP_TO_CHECKPOINT"
        and len(document["limits"]) == 3
    )
    assert document["finality"]["simulated"] is True
    assert document["events"] and "0x" + action.action_id.hex() in {
        row["action_id"] for row in document["actions"]
    }
    (stored,) = document["projectionEscrows"]
    assert {"funding_tx_hash", "binding_tx_hash", "terminal_tx_hash", "version"} <= set(stored)
    assert all(row["parent_hash"] for row in document["projectionBlocks"])
    assert not {"signed_tx", "calldata"} & {
        column for row in document["actions"] for column in row
    }
    assert run() == report

    unknown = json.loads(run(checkpoint_file=tmp_path / "absent.json").canonical_bytes)
    assert unknown["summary"] == {"MATCH": 0, "MISMATCH": 0, "UNKNOWN": 1}
    assert unknown["verifiedBlock"] is None and unknown["finalizedHeight"] is None
    assert unknown["finality"]["reason"] == "CHECKPOINT_UNREADABLE"

    # The shared fence waits for a writer holding the stream exclusively, then times out: no partial inventory.
    name = f"chain_index:{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}"
    with rig.engines["relay"].begin() as writer:
        writer.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:n, 0))"), {"n": name}
        )
        with pytest.raises(Exception, match="^$") as refused:
            read_recovery_inventory(unit, stream)
        assert type(refused.value).__name__ == "InventoryUnavailable"

    assert _database_image(rig) == image and len(rig.sent) == sent
