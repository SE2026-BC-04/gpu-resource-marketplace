"""T3, T4 and T5 of ``TV3_FINALIZED_REORG_RECOVERY_DESIGN.md`` for the pure report, on PostgreSQL 16 and Anvil.

Test only, on the rig and the r7 scenario of ``test_relay_indexer_reorg_native``: a finalized, indexed SETTLE is
reorganised away on one Anvil node, the Indexer quarantines the stream and the projection stays PAID while the chain says
BOUND. The inventory is read by ``recovery_drill_support``, not by a shipped adapter; the manifest is the synthetic
fixture with the rig's addresses, so its pin is not independent; the finality depth is the rig's test value. It is not a
multi-node or production reorg proof. Skipped with the shared NOT_RUN reason without the disposable services.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import rfc8785
import test_relay_indexer_anvil_native as anvil_rig
from faucet.test_faucet_anvil_native import LIMITS, make_finisher, store  # noqa: F401 - fixtures
from recovery_drill_support import build
from test_builders_anvil_native import selector
from test_chain_relay_postgres import engines  # noqa: F401 - fixtures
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
    checkpoints,
    index_fault,
    reorg_to,
    snapshot,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    _expected_domain_separator,
    load_and_validate_manifest_json,
)
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

_FIXTURE = Path(__file__).parent / "fixtures/a02a/manifest_synthetic_anvil_verification.json"
_TABLES = ("chain_escrows", "chain_actions", "chain_events", "chain_blocks", "indexer_checkpoints", "chain_tx_attempts")


@pytest.fixture
def pinned_rig(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    """The shared rig, deployed under the synthetic fixture's deployment ID instead of the repeated-byte placeholder."""
    pin = json.loads(anvil_rig.PIN.read_text(encoding="utf-8"))
    pin["deploymentId"] = json.loads(_FIXTURE.read_text(encoding="utf-8"))["deploymentId"]
    patched = tmp_path / "pin.json"
    patched.write_text(json.dumps(pin), encoding="utf-8")
    monkeypatch.setattr(anvil_rig, "PIN", patched)
    return request.getfixturevalue("rig")


def _test_manifest(rig: Rig) -> tuple[str, str]:
    """The synthetic fixture carrying this run's deployment ID and addresses, through the real offline validator."""
    source = _FIXTURE.read_text(encoding="utf-8")
    fixture = json.loads(source)
    assert bytes.fromhex(fixture["deploymentId"][2:]) == rig.chain.deployment_id
    escrow = "0x" + rig.chain.addresses["JobEscrow"].hex()
    swaps = {record["address"]: "0x" + rig.chain.addresses[name].hex() for name, record in fixture["contracts"].items()}
    swaps[fixture["eip712"]["domainSeparator"]] = _expected_domain_separator(fixture["chainId"], escrow)
    for old, new in swaps.items():
        source = source.replace(old, new)
    validation = load_and_validate_manifest_json(source, purpose=ManifestPurpose.ANVIL_VERIFICATION)
    return source, hashlib.sha256(rfc8785.dumps(_thaw(validation.manifest))).hexdigest()


def _database_image(rig: Rig) -> list:
    return [rig.rows(f"SELECT t::text FROM {table} AS t ORDER BY 1") for table in _TABLES]


def test_t3_t4_t5_the_report_over_a_reorged_settle(pinned_rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = pinned_rig
    escrow_id = _bound_escrow(rig)
    action, ref, relay = _settle(rig, escrow_id, Decision.PAY)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None
    reorg_to(rig, before, FINALITY_DEPTH + 2)
    assert index_fault(rig) == "FINALIZED_REORG"

    # ``Rig.index`` stops at the first faulted stream, and ComputeToken comes first: JobEscrow is not quarantined yet.
    token, escrow = rig.chain.addresses["ComputeToken"], rig.chain.addresses["JobEscrow"]
    reasons = {contract: reason for contract, (_, reason) in checkpoints(rig).items()}
    assert reasons[token] == "FINALIZED_REORG" and reasons[escrow] is None
    # Each stream has its own task in the Manager; run the real Indexer on the JobEscrow stream alone.
    escrow_only = [config for config in rig.configs() if config.stream.contract == escrow]
    with monkeypatch.context() as patch:
        patch.setattr(rig, "configs", lambda: escrow_only)
        assert index_fault(rig) == "FINALIZED_REORG"
    assert checkpoints(rig)[escrow][1] == "FINALIZED_REORG"

    manifest_json, pin = _test_manifest(rig)
    engine = rig.engines["relay"]
    rpc_url = str(rig.chain.rpc._client.base_url)
    arguments = {
        "manifest_json": manifest_json,
        "manifest_sha256": pin,
        "finality_depth": FINALITY_DEPTH,
    }
    method = selector("getEscrow(bytes32)")
    image, sent = _database_image(rig), len(rig.sent)

    report = build(engine, rpc_url, selector=method, **arguments)
    document = json.loads(report.canonical_bytes)

    # T3: one MISMATCH, database PAID against chain BOUND, on a proof that names the replaced block.
    assert document["summary"] == {"MATCH": 0, "MISMATCH": 1, "UNKNOWN": 0}
    (row,) = document["escrows"]
    assert row["escrowId"] == "0x" + escrow_id.hex() and row["differs"] == ["state"]
    assert (row["database"]["state"], row["chain"]["state"]) == ("PAID", "BOUND")
    assert document["quarantine"]["reason"] == "FINALIZED_REORG"
    assert document["finality"] == {"source": "SIMULATED_CHECKPOINT", "simulated": True, "reason": None}
    assert document["canonicalProof"]["status"] == "DIVERGED"
    divergent = document["canonicalProof"]["firstDivergentBlock"]
    assert all(
        block["number"] < divergent
        or block["hash"] != rig.chain.rpc("eth_getBlockByNumber", hex(block["number"]), False)["hash"]
        for block in document["canonicalProof"]["storedBlocks"]
        if block["number"] == divergent
    )

    # T4: an RPC error, an empty answer and a height below the verified block are UNKNOWN, with no chain value.
    for changes in ({"call_block": b"\x11" * 32}, {"call_target": bytes(19) + b"\x01"}, {"finalized_offset": 1}):
        unknown = json.loads(build(engine, rpc_url, selector=method, **arguments, **changes).canonical_bytes)
        assert unknown["summary"] == {"MATCH": 0, "MISMATCH": 0, "UNKNOWN": 1}
        assert unknown["escrows"][0]["chain"] is None

    # T5: the same bytes twice and from a new process that reads the database and the chain again.
    assert build(engine, rpc_url, selector=method, **arguments) == report
    child = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("recovery_drill_support.py"))],
        input=json.dumps(
            arguments
            | {
                "database_url": engine.url.render_as_string(hide_password=False),
                "rpc_url": rpc_url,
                "selector": method.hex(),
            }
        ),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert bytes.fromhex(child.stdout) == report.canonical_bytes

    # The dependent stays closed: the relay neither closes nor re-sends the settle.
    assert rig.step(relay, ref) == "WAIT"

    # Nothing was written and nothing was sent.
    assert _database_image(rig) == image and len(rig.sent) == sent
    assert rig.action_state(action.action_id) == ("PENDING", 1)
