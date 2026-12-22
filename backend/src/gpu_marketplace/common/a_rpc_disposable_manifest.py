"""Validator of a SYNTHETIC DISPOSABLE Anvil deployment manifest (TV3 D2, DEC-P3-TV3-CACC-MANIFEST-02 section 4).

The manifest is produced by ``contracts/tools/produce_disposable_manifest.mjs`` and is NOT a real, release or
production manifest. This module adds no authority of its own: the manifest schema and semantic rules stay in
``a_rpc_manifest`` and the chain comparison stays in ``a_rpc_chain_verifier``. It only adds what those two cannot know:
the producer's evidence file (deployment-id derivation, genesis and deployment block identities, compiled artifact
hashes), the append-only ledger (a deployment id is used once), and a typed fail-closed result.

Every check is read-only. A drift never raises to the caller; it returns a failed ``DisposableManifestValidation``.
A passing result is verification of a disposable local chain only: ``release_ready`` is always False.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx
import rfc8785
from Crypto.Hash import keccak

from gpu_marketplace.common.a_rpc_chain_verifier import (
    _call_getter,
    _encode_has_role,
    verify_manifest_snapshot,
)
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    ReadinessDisposition,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.a_rpc_readonly import (
    BlockRef,
    JsonRpcReadClient,
    RpcFailure,
    RpcPolicy,
)

CLASSIFICATION = "SYNTHETIC_DISPOSABLE_NOT_REAL_NOT_PRODUCTION"
DEPLOYMENT_ID_DOMAIN = "FOXISM:DISPOSABLE-DEPLOYMENT:V1"
_CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
_ZERO32 = "0x" + "00" * 32
_HASH = re.compile(r"0x[0-9a-f]{64}\Z")
_MAX_ROLE_EVENTS = 256


class DisposableManifestFailure(StrEnum):
    FILE_UNREADABLE = "file_unreadable"
    SCHEMA_VIOLATION = "schema_violation"
    EVIDENCE_INVALID = "evidence_invalid"
    MANIFEST_TAMPERED = "manifest_tampered"
    LEDGER_INVALID = "ledger_invalid"
    DEPLOYMENT_ID_REUSED = "deployment_id_reused"
    DEPLOYMENT_ID_DERIVATION = "deployment_id_derivation"
    RPC_UNAVAILABLE = "rpc_unavailable"
    CHAIN_ID_MISMATCH = "chain_id_mismatch"
    CHAIN_RESET = "chain_reset"
    MISSING_CODE = "missing_code"
    CODE_HASH_DRIFT = "code_hash_drift"
    COMPILED_HASH_MISMATCH = "compiled_hash_mismatch"
    PROVENANCE_MISMATCH = "provenance_mismatch"
    ROLE_HOLDER_DRIFT = "role_holder_drift"
    ONCHAIN_STATE_DRIFT = "onchain_state_drift"
    UNEXPECTED_ERROR = "unexpected_error"


@dataclass(frozen=True, slots=True)
class DisposableManifestValidation:
    ok: bool
    failure: DisposableManifestFailure | None
    detail: str
    deployment_id: str | None = None
    chain_id: int | None = None
    manifest_file_sha256: str | None = None
    manifest_sha256: str | None = None  # SHA-256 of the RFC 8785 form: the digest the API/indexer contexts carry
    observed_block: BlockRef | None = None
    compiled_artifact_checked: bool = False
    readiness: ReadinessDisposition = ReadinessDisposition.NEVER_READY
    # Constants, kept in the result so no consumer can read a pass as more than it is.
    classification: str = CLASSIFICATION
    release_ready: bool = False


class _Drift(Exception):
    def __init__(self, failure: DisposableManifestFailure, detail: str) -> None:
        self.failure = failure
        super().__init__(detail)


def _keccak(raw: bytes) -> str:
    return "0x" + keccak.new(digest_bits=256, data=raw).hexdigest()


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _load_json(path: Path) -> tuple[bytes, Any]:
    try:
        raw = path.read_bytes()
        return raw, json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, UnicodeDecodeError):
        raise _Drift(DisposableManifestFailure.FILE_UNREADABLE, f"{path.name} is missing or not strict JSON") from None


def derive_deployment_id(derivation: dict[str, Any]) -> str:
    """Recompute the producer's id: keccak256(domain || chainId || genesis || head || headNumber || nonce || unixMs)."""
    try:
        parts = (
            derivation["domain"].encode("utf-8"),
            int(derivation["chainId"]).to_bytes(32, "big"),
            bytes.fromhex(derivation["genesisHash"][2:]),
            bytes.fromhex(derivation["headHash"][2:]),
            int(derivation["headNumber"]).to_bytes(32, "big"),
            bytes.fromhex(derivation["nonce"][2:]),
            int(derivation["unixMs"]).to_bytes(8, "big"),
        )
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise _Drift(DisposableManifestFailure.EVIDENCE_INVALID, "deployment id derivation is malformed") from None
    if (
        derivation["domain"] != DEPLOYMENT_ID_DOMAIN
        or len(parts[2]) != 32
        or len(parts[3]) != 32
        or len(parts[5]) != 16
    ):
        raise _Drift(DisposableManifestFailure.EVIDENCE_INVALID, "deployment id derivation has the wrong shape")
    return _keccak(b"".join(parts))


def _check_files(manifest_path: Path, evidence_path: Path, ledger_path: Path) -> tuple[Any, Any, str, str, str]:
    manifest_raw, manifest_doc = _load_json(manifest_path)
    evidence_raw, evidence = _load_json(evidence_path)
    if not isinstance(evidence, dict) or evidence.get("classification") != CLASSIFICATION:
        raise _Drift(
            DisposableManifestFailure.EVIDENCE_INVALID, "evidence is missing or not marked synthetic disposable"
        )
    try:
        result = load_and_validate_manifest_json(manifest_raw, purpose=ManifestPurpose.ANVIL_VERIFICATION)
    except ManifestValidationError as error:
        raise _Drift(
            DisposableManifestFailure.SCHEMA_VIOLATION, f"manifest rejected by the C-ABI parser ({error.code})"
        ) from None
    file_sha = hashlib.sha256(manifest_raw).hexdigest()
    if evidence.get("manifestFileSha256") != file_sha:
        raise _Drift(DisposableManifestFailure.MANIFEST_TAMPERED, "manifest bytes differ from the recorded digest")
    deployment_id = manifest_doc.get("deploymentId")
    if (
        deployment_id in (None, _ZERO32)
        or not isinstance(deployment_id, str)
        or evidence.get("deploymentId") != deployment_id
    ):
        raise _Drift(
            DisposableManifestFailure.DEPLOYMENT_ID_DERIVATION, "deployment id is zero or differs from the evidence"
        )
    if derive_deployment_id(evidence.get("deploymentIdDerivation") or {}) != deployment_id:
        raise _Drift(
            DisposableManifestFailure.DEPLOYMENT_ID_DERIVATION, "deployment id does not follow from its recorded inputs"
        )
    if evidence["deploymentIdDerivation"]["chainId"] != manifest_doc.get("chainId"):
        raise _Drift(
            DisposableManifestFailure.DEPLOYMENT_ID_DERIVATION, "derivation chain id differs from the manifest"
        )

    try:
        entries = [
            json.loads(line, object_pairs_hook=_unique) for line in ledger_path.read_text("utf-8").splitlines() if line
        ]
    except (OSError, ValueError):
        raise _Drift(DisposableManifestFailure.LEDGER_INVALID, "ledger is missing or malformed") from None
    mine = [e for e in entries if isinstance(e, dict) and e.get("deploymentId") == deployment_id]
    if len(mine) != 1:
        failure = (
            DisposableManifestFailure.DEPLOYMENT_ID_REUSED
            if len(mine) > 1
            else DisposableManifestFailure.LEDGER_INVALID
        )
        raise _Drift(failure, f"deployment id appears {len(mine)} times in the ledger")
    if len({e.get("deploymentId") for e in entries if isinstance(e, dict)}) != len(entries):
        raise _Drift(DisposableManifestFailure.DEPLOYMENT_ID_REUSED, "the ledger holds a repeated deployment id")
    if (
        mine[0].get("manifestFileSha256") != file_sha
        or mine[0].get("evidenceFileSha256") != hashlib.sha256(evidence_raw).hexdigest()
        or mine[0].get("genesisHash") != evidence["chain"]["genesisHash"]
    ):
        raise _Drift(DisposableManifestFailure.LEDGER_INVALID, "ledger entry differs from the manifest and evidence")
    return result, evidence, file_sha, hashlib.sha256(rfc8785.dumps(manifest_doc)).hexdigest(), deployment_id


def _zero_immutables(hex_code: str, references: dict[str, Any] | None) -> bytes:
    data = bytearray(bytes.fromhex(hex_code.removeprefix("0x")))
    for slots in (references or {}).values():
        for slot in slots:
            data[slot["start"] : slot["start"] + slot["length"]] = bytes(slot["length"])
    return bytes(data)


async def _raw_rpc(http: httpx.AsyncClient, url: str, method: str, params: list[object]) -> Any:
    try:
        response = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        raise _Drift(DisposableManifestFailure.RPC_UNAVAILABLE, "chain read failed") from None
    if response.status_code != 200 or not isinstance(payload, dict) or "error" in payload:
        raise _Drift(DisposableManifestFailure.RPC_UNAVAILABLE, "chain read was refused")
    return payload.get("result")


async def _validate(
    manifest_path: Path, evidence_path: Path, ledger_path: Path, rpc_url: str, forge_out_dir: Path | None
) -> DisposableManifestValidation:
    result, evidence, file_sha, jcs_sha, deployment_id = _check_files(manifest_path, evidence_path, ledger_path)
    manifest = result.manifest
    policy = RpcPolicy(
        connect_timeout_seconds=2.0,
        read_timeout_seconds=5.0,
        write_timeout_seconds=2.0,
        pool_timeout_seconds=2.0,
        operation_timeout_seconds=30.0,
        max_attempts=2,
        max_in_flight=2,
        max_response_bytes=4 * 1024 * 1024,
        max_request_bytes=64 * 1024,
        retry_delay_seconds=0.1,
    )
    host = httpx.URL(rpc_url).host
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise _Drift(
            DisposableManifestFailure.RPC_UNAVAILABLE, "a disposable manifest is validated against loopback Anvil only"
        )
    async with (
        JsonRpcReadClient(rpc_url, policy) as client,
        httpx.AsyncClient(timeout=5.0, follow_redirects=False) as http,
    ):
        try:
            chain_id = await client.get_chain_id()
        except RpcFailure:
            raise _Drift(DisposableManifestFailure.RPC_UNAVAILABLE, "chain id could not be read") from None
        if chain_id != manifest["chainId"]:
            raise _Drift(DisposableManifestFailure.CHAIN_ID_MISMATCH, "observed chain id differs from the manifest")
        try:
            genesis = await client.get_block_by_number(0)
            if genesis.block_hash != evidence["chain"]["genesisHash"]:
                raise _Drift(
                    DisposableManifestFailure.CHAIN_RESET, "genesis block differs: the chain was reset or replaced"
                )
            for name in _CONTRACTS:
                record = evidence["contracts"][name]
                block = await client.get_block_by_number(record["deployBlock"])
                if block.block_hash != record["deployBlockHash"]:
                    raise _Drift(DisposableManifestFailure.CHAIN_RESET, f"{name} deployment block identity differs")
            readback = evidence["readback"]
            if (await client.get_block_by_number(readback["blockNumber"])).block_hash != readback["blockHash"]:
                raise _Drift(DisposableManifestFailure.CHAIN_RESET, "readback block identity differs")
            head_number = await _head_number(http, rpc_url)
            head = await client.get_block_by_number(head_number)

            for name in _CONTRACTS:
                record = manifest["contracts"][name]
                address = record["address"]
                code = await client.get_code(address, head)
                if not code:
                    raise _Drift(DisposableManifestFailure.MISSING_CODE, f"{name} address holds no code")
                if _keccak(code) != record["provenance"]["build"]["runtimeBytecodeKeccak256"]:
                    raise _Drift(DisposableManifestFailure.CODE_HASH_DRIFT, f"{name} runtime code hash drifted")
                await _check_deployment_tx(
                    http, rpc_url, name, record, evidence["contracts"][name], evidence["accounts"]["deployer"]
                )
        except RpcFailure:
            raise _Drift(DisposableManifestFailure.RPC_UNAVAILABLE, "chain read failed") from None

        compiled_checked = await _check_compiled(client, head, manifest, evidence, forge_out_dir)

        try:
            await verify_manifest_snapshot(client, result, block_number=head.number, max_role_events=_MAX_ROLE_EVENTS)
        except RpcFailure:
            failure = DisposableManifestFailure.ONCHAIN_STATE_DRIFT
            detail = "getters, governance state or role membership differ from the manifest"
            if not await _roles_match(client, head, manifest):
                failure, detail = DisposableManifestFailure.ROLE_HOLDER_DRIFT, "a role holder differs from the manifest"
            raise _Drift(failure, detail) from None
    return DisposableManifestValidation(
        ok=True,
        failure=None,
        detail="disposable local chain matches the manifest; this is not a release or production verification",
        deployment_id=deployment_id,
        chain_id=chain_id,
        manifest_file_sha256=file_sha,
        manifest_sha256=jcs_sha,
        observed_block=head,
        compiled_artifact_checked=compiled_checked,
        readiness=result.readiness,
    )


async def _head_number(http: httpx.AsyncClient, url: str) -> int:
    value = await _raw_rpc(http, url, "eth_blockNumber", [])
    if not isinstance(value, str) or not re.fullmatch(r"0x(?:0|[1-9a-f][0-9a-f]*)", value):
        raise _Drift(DisposableManifestFailure.RPC_UNAVAILABLE, "head block number is malformed")
    return int(value, 16)


async def _check_deployment_tx(
    http: httpx.AsyncClient, url: str, name: str, record: Any, observed: Any, deployer: str
) -> None:
    provenance = record["provenance"]
    tx = await _raw_rpc(http, url, "eth_getTransactionByHash", [provenance["deployTxHash"]])
    receipt = await _raw_rpc(http, url, "eth_getTransactionReceipt", [provenance["deployTxHash"]])
    ok = (
        isinstance(tx, dict)
        and isinstance(receipt, dict)
        and str(tx.get("from")).lower() == provenance["deployer"]["address"].lower() == deployer.lower()
        and str(receipt.get("contractAddress")).lower() == record["address"].lower()
        and receipt.get("status") == "0x1"
        and int(str(receipt.get("blockNumber")), 16) == provenance["deployBlock"] == observed["deployBlock"]
        and str(receipt.get("blockHash")).lower() == observed["deployBlockHash"]
    )
    if not ok:
        raise _Drift(
            DisposableManifestFailure.PROVENANCE_MISMATCH,
            f"{name} deployment transaction does not match its provenance",
        )


async def _check_compiled(
    client: JsonRpcReadClient, head: BlockRef, manifest: Any, evidence: Any, forge_out_dir: Path | None
) -> bool:
    """Compare the on-chain runtime with the pinned forge artifact (outside Solidity immutables)."""
    if forge_out_dir is None:
        return False
    for name in _CONTRACTS:
        path = forge_out_dir / f"{name}.sol" / f"{name}.json"
        try:
            raw = path.read_bytes()
            artifact = json.loads(raw)
            deployed = artifact["deployedBytecode"]
            compiled = _keccak(_zero_immutables(deployed["object"], deployed.get("immutableReferences")))
            onchain = await client.get_code(manifest["contracts"][name]["address"], head)
        except (OSError, ValueError, KeyError):
            raise _Drift(
                DisposableManifestFailure.COMPILED_HASH_MISMATCH, f"{name} forge artifact is unreadable"
            ) from None
        stripped = _keccak(_zero_immutables("0x" + onchain.hex(), deployed.get("immutableReferences")))
        record = evidence["contracts"][name]
        if (
            hashlib.sha256(raw).hexdigest() != record["artifactSha256"]
            or compiled != record["compiledRuntimeKeccak256OutsideImmutables"]
            or stripped != compiled
        ):
            raise _Drift(
                DisposableManifestFailure.COMPILED_HASH_MISMATCH, f"{name} differs from the pinned compiled artifact"
            )
    return True


async def _roles_match(client: JsonRpcReadClient, head: BlockRef, manifest: Any) -> bool:
    """hasRole probe for the manifest's own holders; used only to name a role drift."""
    role_ids: dict[tuple[str, str], bytes] = {}
    for row in manifest["roles"]:
        contract, role, holder = row["contract"], row["role"], row["holder"]
        address = manifest["contracts"][contract]["address"]
        try:
            if role == "DEFAULT_ADMIN_ROLE":
                role_id = bytes(32)
            elif (contract, role) in role_ids:
                role_id = role_ids[(contract, role)]
            else:
                role_id = bytes((await _call_getter(client, contract, address, role, head))[0])
            role_ids[(contract, role)] = role_id
            granted = (
                await _call_getter(
                    client, contract, address, "hasRole", head, arguments=_encode_has_role(role_id, holder)
                )
            )[0]
        except (RpcFailure, ValueError, TypeError):
            return False
        if granted is not True:
            return False
    return True


async def validate_disposable_manifest(
    manifest_path: str | Path,
    evidence_path: str | Path,
    ledger_path: str | Path,
    rpc_url: str,
    *,
    forge_out_dir: str | Path | None = None,
) -> DisposableManifestValidation:
    """Re-read the chain and return a typed result. Any drift or error fails closed; nothing here raises on drift."""
    try:
        return await _validate(
            Path(manifest_path),
            Path(evidence_path),
            Path(ledger_path),
            rpc_url,
            Path(forge_out_dir) if forge_out_dir else None,
        )
    except _Drift as drift:
        return DisposableManifestValidation(ok=False, failure=drift.failure, detail=str(drift))
    except Exception:  # noqa: BLE001 - fail closed on anything unforeseen, without leaking its text
        return DisposableManifestValidation(
            ok=False,
            failure=DisposableManifestFailure.UNEXPECTED_ERROR,
            detail="validation failed closed on an unexpected error",
        )


def main(argv: list[str] | None = None) -> int:
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Validate a synthetic disposable Anvil manifest against its chain.")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--forge-out-dir")
    args = parser.parse_args(argv)
    outcome = asyncio.run(
        validate_disposable_manifest(
            args.manifest, args.evidence, args.ledger, args.rpc_url, forge_out_dir=args.forge_out_dir
        )
    )
    print(
        json.dumps(
            {
                "ok": outcome.ok,
                "failure": outcome.failure.value if outcome.failure else None,
                "detail": outcome.detail,
                "deploymentId": outcome.deployment_id,
                "chainId": outcome.chain_id,
                "manifestSha256": outcome.manifest_sha256,
                "compiledArtifactChecked": outcome.compiled_artifact_checked,
                "classification": outcome.classification,
                "releaseReady": outcome.release_ready,
            }
        )
    )
    return 0 if outcome.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
