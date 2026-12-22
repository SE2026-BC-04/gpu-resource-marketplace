"""TV3 D2: produce a SYNTHETIC DISPOSABLE Anvil manifest, validate it, then break the chain and expect fail-closed.

Needs a real Anvil, Node, the pinned forge artifacts (contracts/out) and contracts/node_modules. Without them every test
here is reported NOT_RUN (pytest skip) with the one shared reason below. Nothing here is a real or production manifest.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from Crypto.Hash import keccak

from gpu_marketplace.common.a_rpc_disposable_manifest import (
    CLASSIFICATION,
    DisposableManifestFailure,
    DisposableManifestValidation,
    validate_disposable_manifest,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
PRODUCER = CONTRACTS / "tools" / "produce_disposable_manifest.mjs"
FORGE_OUT = CONTRACTS / "out"
MNEMONIC = "test test test test test test test test test test test junk"
F = DisposableManifestFailure


def _anvil_binary() -> str | None:
    return os.environ.get("ANVIL_BIN") or shutil.which("anvil")


def _not_run_reason() -> str | None:
    if _anvil_binary() is None:
        return "NOT_RUN: no anvil binary (set ANVIL_BIN or put anvil on PATH)"
    if shutil.which("node") is None:
        return "NOT_RUN: no node binary"
    if not (CONTRACTS / "node_modules" / "@noble").exists() or not all(
        (FORGE_OUT / f"{n}.sol" / f"{n}.json").exists()
        for n in ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
    ):
        return "NOT_RUN: contracts/node_modules or the pinned forge artifacts (contracts/out) are missing; run npm ci and forge build"
    return None


NOT_RUN = _not_run_reason()
pytestmark = pytest.mark.skipif(NOT_RUN is not None, reason=NOT_RUN or "")


def _keccak(data: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=data).digest()


@dataclass
class Anvil:
    process: subprocess.Popen[str]
    url: str

    def rpc(self, method: str, params: list[Any] | None = None) -> Any:
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []}
        payload = httpx.post(self.url, json=body, timeout=10).json()
        assert "error" not in payload, payload
        return payload["result"]

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)


def _start_anvil(chain_id: int = 31337) -> Anvil:
    # Port 0: the OS picks a free port, which Anvil prints. Loopback only. Stopped by the fixture that started it.
    process = subprocess.Popen(
        [
            _anvil_binary() or "anvil",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--chain-id",
            str(chain_id),
            "--hardfork",
            "cancun",
            "--accounts",
            "10",
            "--balance",
            "10000",
            "--mnemonic",
            MNEMONIC,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.monotonic() + 15
    seen = ""
    assert process.stdout is not None
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        seen += line
        match = re.search(r"Listening on 127\.0\.0\.1:(\d+)", line)
        if match:
            # Keep draining the pipe: an unread pipe fills up and blocks Anvil mid-request.
            threading.Thread(target=lambda: [None for _ in process.stdout], daemon=True).start()
            return Anvil(process, f"http://127.0.0.1:{match.group(1)}")
        if process.poll() is not None:
            break
    process.kill()
    raise AssertionError("anvil did not report a loopback port: " + seen[-300:])


def _produce(url: str, out_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", str(PRODUCER), "--rpc-url", url, "--out-dir", str(out_dir)],
        check=False,
        cwd=CONTRACTS,
        capture_output=True,
        text=True,
        timeout=180,
    )


@dataclass
class Produced:
    manifest: Path
    evidence: Path
    ledger: Path
    deployment_id: str

    def validate(self, url: str, forge_out_dir: Path | None = FORGE_OUT) -> DisposableManifestValidation:
        return asyncio.run(
            validate_disposable_manifest(self.manifest, self.evidence, self.ledger, url, forge_out_dir=forge_out_dir)
        )


def _produced_from(output: subprocess.CompletedProcess[str]) -> Produced:
    assert output.returncode == 0, output.stderr
    result = json.loads(output.stdout)
    return Produced(
        Path(result["manifestPath"]), Path(result["evidencePath"]), Path(result["ledgerPath"]), result["deploymentId"]
    )


@pytest.fixture(scope="module")
def chain(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Anvil, Produced, Path]]:
    anvil = _start_anvil()
    out_dir = tmp_path_factory.mktemp("disposable-manifest")
    try:
        produced = _produced_from(_produce(anvil.url, out_dir))
        yield anvil, produced, out_dir
    finally:
        anvil.stop()


@pytest.fixture
def drift(chain: tuple[Anvil, Produced, Path]) -> Iterator[tuple[Anvil, Produced]]:
    """Each drift test mutates the chain and is rolled back to the freshly produced state afterwards."""
    anvil, produced, _ = chain
    snapshot = anvil.rpc("evm_snapshot")
    try:
        yield anvil, produced
    finally:
        assert anvil.rpc("evm_revert", [snapshot]) is True


def _manifest(produced: Produced) -> dict[str, Any]:
    return json.loads(produced.manifest.read_text("utf-8"))


def _copy_set(produced: Produced, target: Path) -> Produced:
    target.mkdir()
    paths = []
    for path in (produced.manifest, produced.evidence, produced.ledger):
        shutil.copy(path, target / path.name)
        os.chmod(target / path.name, 0o644)
        paths.append(target / path.name)
    return Produced(*paths, produced.deployment_id)


def test_produce_then_validate_ok_and_never_release_ready(chain: tuple[Anvil, Produced, Path]) -> None:
    anvil, produced, _ = chain
    result = produced.validate(anvil.url)
    assert result.ok, result
    assert result.failure is None
    assert result.deployment_id == produced.deployment_id
    assert result.chain_id == 31337
    assert result.compiled_artifact_checked is True
    assert result.classification == CLASSIFICATION
    assert result.release_ready is False
    assert result.readiness.value != "ready"
    manifest = _manifest(produced)
    assert manifest["manifestClass"] == "anvil-verification" and manifest["environment"] == "anvil"
    assert manifest["deploymentId"] != "0x" + "00" * 32
    assert manifest["chainId"] == int(anvil.rpc("eth_chainId"), 16)
    for name, record in manifest["contracts"].items():
        code = bytes.fromhex(anvil.rpc("eth_getCode", [record["address"], "latest"])[2:])
        assert "0x" + _keccak(code).hex() == record["provenance"]["build"]["runtimeBytecodeKeccak256"], name
        receipt = anvil.rpc("eth_getTransactionReceipt", [record["provenance"]["deployTxHash"]])
        assert receipt["contractAddress"].lower() == record["address"]
        assert int(receipt["blockNumber"], 16) == record["provenance"]["deployBlock"]


def test_outputs_carry_no_key_material_and_are_marked_synthetic(chain: tuple[Anvil, Produced, Path]) -> None:
    _, produced, _ = chain
    evidence = json.loads(produced.evidence.read_text("utf-8"))
    assert evidence["classification"] == CLASSIFICATION
    text = produced.manifest.read_text("utf-8") + produced.evidence.read_text("utf-8")
    assert not re.search(r"private|mnemonic|secret|seed", text, re.IGNORECASE)
    assert MNEMONIC not in text
    # The role holders are the node's own unlocked accounts and the deployer holds nothing.
    manifest = _manifest(produced)
    assert manifest["contracts"]["JobEscrow"]["provenance"]["deployer"]["address"] not in {
        r["holder"] for r in manifest["roles"]
    }


def test_files_are_versioned_and_never_overwritten(chain: tuple[Anvil, Produced, Path]) -> None:
    _anvil, produced, out_dir = chain
    assert re.fullmatch(r"disposable-anvil-manifest\.[0-9a-f]{16}\.r1\.json", produced.manifest.name)
    assert (
        not os.access(produced.manifest, os.W_OK) or os.name == "nt"
    )  # read-only mode; Windows ignores the write bit for owners
    with pytest.raises(FileExistsError):
        produced.manifest.open("x")
    assert len(list(out_dir.glob("*.r1.json"))) >= 1


def test_code_hash_drift_fails_closed(drift: tuple[Anvil, Produced]) -> None:
    anvil, produced = drift
    address = _manifest(produced)["contracts"]["JobEscrow"]["address"]
    code = anvil.rpc("eth_getCode", [address, "latest"])
    anvil.rpc("anvil_setCode", [address, code[:-2] + ("00" if code[-2:] != "00" else "01")])
    result = produced.validate(anvil.url)
    assert not result.ok and result.failure is F.CODE_HASH_DRIFT


def test_address_without_code_fails_closed(drift: tuple[Anvil, Produced]) -> None:
    anvil, produced = drift
    anvil.rpc("anvil_setCode", [_manifest(produced)["contracts"]["ResultAnchor"]["address"], "0x"])
    result = produced.validate(anvil.url)
    assert not result.ok and result.failure is F.MISSING_CODE


def _role_tx(anvil: Anvil, produced: Produced, selector: str, contract: str, role: str, account: str) -> None:
    manifest = _manifest(produced)
    governance = manifest["governance"]["address"]
    role_id = _keccak(role.encode()).hex()
    data = "0x" + selector + role_id + account[2:].lower().rjust(64, "0")
    tx = anvil.rpc(
        "eth_sendTransaction",
        [{"from": governance, "to": manifest["contracts"][contract]["address"], "data": data, "gas": "0x100000"}],
    )
    for _ in range(100):
        receipt = anvil.rpc("eth_getTransactionReceipt", [tx])
        if receipt:
            assert receipt["status"] == "0x1"
            return
        time.sleep(0.02)
    raise AssertionError("no receipt")


def test_role_holder_revoked_fails_closed(drift: tuple[Anvil, Produced]) -> None:
    anvil, produced = drift
    holder = next(r["holder"] for r in _manifest(produced)["roles"] if r["role"] == "QUOTE_SIGNER_ROLE")
    _role_tx(anvil, produced, "d547741f", "JobEscrow", "QUOTE_SIGNER_ROLE", holder)  # revokeRole
    result = produced.validate(anvil.url)
    assert not result.ok and result.failure is F.ROLE_HOLDER_DRIFT


def test_extra_role_holder_fails_closed(drift: tuple[Anvil, Produced]) -> None:
    anvil, produced = drift
    stranger = anvil.rpc("eth_accounts")[8]
    _role_tx(anvil, produced, "2f2ff15d", "JobEscrow", "PAUSER_ROLE", stranger)  # grantRole to an unlisted account
    result = produced.validate(anvil.url)
    assert not result.ok and result.failure in {F.ROLE_HOLDER_DRIFT, F.ONCHAIN_STATE_DRIFT}


def test_chain_id_mismatch_fails_closed(chain: tuple[Anvil, Produced, Path]) -> None:
    _, produced, _ = chain
    other = _start_anvil(chain_id=1337)
    try:
        result = produced.validate(other.url)
    finally:
        other.stop()
    assert not result.ok and result.failure is F.CHAIN_ID_MISMATCH


def test_producer_refuses_a_non_31337_chain_and_a_remote_endpoint(tmp_path: Path) -> None:
    other = _start_anvil(chain_id=1337)
    try:
        refused = _produce(other.url, tmp_path / "wrong-chain")
    finally:
        other.stop()
    assert refused.returncode != 0 and "31337" in refused.stderr
    remote = _produce("http://example.invalid:8545", tmp_path / "remote")
    assert remote.returncode != 0 and "loopback" in remote.stderr
    assert not list((tmp_path / "wrong-chain").glob("*.json")) and not list((tmp_path / "remote").glob("*.json"))


def test_reset_and_redeploy_gets_a_new_id_and_the_old_manifest_fails(tmp_path: Path) -> None:
    first_anvil = _start_anvil()
    try:
        first = _produced_from(_produce(first_anvil.url, tmp_path))
        assert first.validate(first_anvil.url).ok
    finally:
        first_anvil.stop()
    time.sleep(1.2)  # a restarted Anvil gets a new genesis timestamp
    second_anvil = _start_anvil()
    try:
        old_on_new = first.validate(second_anvil.url)
        assert not old_on_new.ok and old_on_new.failure in {F.CHAIN_RESET, F.MISSING_CODE}
        second = _produced_from(_produce(second_anvil.url, tmp_path))
        assert second.deployment_id != first.deployment_id and second.deployment_id != "0x" + "00" * 32
        # same deployer nonce on a fresh chain: the contract addresses repeat, the deployment id must not
        assert (
            _manifest(second)["contracts"]["ComputeToken"]["address"]
            == _manifest(first)["contracts"]["ComputeToken"]["address"]
        )
        assert second.validate(second_anvil.url).ok
        still_old = first.validate(second_anvil.url)
        assert not still_old.ok and still_old.failure is F.CHAIN_RESET
        assert len(second.ledger.read_text("utf-8").splitlines()) == 2
    finally:
        second_anvil.stop()


def test_deployment_id_reuse_in_the_ledger_fails_closed(chain: tuple[Anvil, Produced, Path], tmp_path: Path) -> None:
    anvil, produced, _ = chain
    copy = _copy_set(produced, tmp_path / "reuse")
    line = copy.ledger.read_text("utf-8").splitlines()[0]
    copy.ledger.write_text(line + "\n" + line + "\n", "utf-8")
    result = copy.validate(anvil.url)
    assert not result.ok and result.failure is F.DEPLOYMENT_ID_REUSED


def test_missing_ledger_entry_fails_closed(chain: tuple[Anvil, Produced, Path], tmp_path: Path) -> None:
    anvil, produced, _ = chain
    copy = _copy_set(produced, tmp_path / "noledger")
    copy.ledger.write_text("", "utf-8")
    result = copy.validate(anvil.url)
    assert not result.ok and result.failure is F.LEDGER_INVALID


def test_schema_violation_fails_closed(chain: tuple[Anvil, Produced, Path], tmp_path: Path) -> None:
    anvil, produced, _ = chain
    copy = _copy_set(produced, tmp_path / "schema")
    document = _manifest(copy)
    document["unexpectedField"] = 1
    copy.manifest.write_text(json.dumps(document), "utf-8")
    result = copy.validate(anvil.url)
    assert not result.ok and result.failure is F.SCHEMA_VIOLATION


def test_manifest_tampering_and_derivation_tampering_fail_closed(
    chain: tuple[Anvil, Produced, Path], tmp_path: Path
) -> None:
    anvil, produced, _ = chain
    copy = _copy_set(produced, tmp_path / "tamper")
    document = _manifest(copy)
    document["createdAt"] = "2001-01-01T00:00:00Z"  # schema-valid, but not the bytes that were recorded
    copy.manifest.write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    assert copy.validate(anvil.url).failure is F.MANIFEST_TAMPERED
    other = _copy_set(produced, tmp_path / "derivation")
    evidence = json.loads(other.evidence.read_text("utf-8"))
    evidence["deploymentIdDerivation"]["nonce"] = "0x" + "11" * 16
    other.evidence.write_text(json.dumps(evidence, indent=2) + "\n", "utf-8")
    assert other.validate(anvil.url).failure is F.DEPLOYMENT_ID_DERIVATION


def test_modified_compiled_artifact_fails_closed(chain: tuple[Anvil, Produced, Path], tmp_path: Path) -> None:
    anvil, produced, _ = chain
    forge_copy = tmp_path / "forge-out"
    for name in ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"):
        (forge_copy / f"{name}.sol").mkdir(parents=True)
        shutil.copy(FORGE_OUT / f"{name}.sol" / f"{name}.json", forge_copy / f"{name}.sol" / f"{name}.json")
    path = forge_copy / "GPURegistry.sol" / "GPURegistry.json"
    artifact = json.loads(path.read_text("utf-8"))
    artifact["deployedBytecode"]["object"] = artifact["deployedBytecode"]["object"][:-2] + "ff"
    path.write_text(json.dumps(artifact), "utf-8")
    result = produced.validate(anvil.url, forge_out_dir=forge_copy)
    assert not result.ok and result.failure is F.COMPILED_HASH_MISMATCH
    assert produced.validate(anvil.url, forge_out_dir=None).compiled_artifact_checked is False


def test_unreachable_chain_fails_closed(tmp_path: Path) -> None:
    anvil = _start_anvil()
    try:
        produced = _produced_from(_produce(anvil.url, tmp_path))
    finally:
        anvil.stop()
    result = produced.validate(anvil.url)
    assert not result.ok and result.failure is F.RPC_UNAVAILABLE
