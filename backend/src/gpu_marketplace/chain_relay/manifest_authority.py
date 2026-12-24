"""Composition-owned authority for one disposable Relay manifest.

The deployment pin is read from a separately controlled file. Callers provide
file locations and an RPC endpoint, never validation DTOs, observations, or a
digest that could authorize their own input. This module is only the
disposable Anvil composition seam; it does not mount Faucet or establish
production readiness.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import rfc8785

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.transaction_validation import (
    RelayManifestBinding,
)
from gpu_marketplace.common.a_rpc_disposable_manifest import (
    validate_disposable_manifest,
)
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    ManifestValidationResult,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.manifest_streams import manifest_streams

_PIN_KEYS = frozenset({"chainId", "deploymentId", "manifestSha256", "provenanceRevision"})
_CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
_ROLE_RECORDS = {
    p.SignerRole.FAUCET_MINTER: ("ComputeToken", "FAUCET_MINTER_ROLE"),
    p.SignerRole.REGISTRAR: ("GPURegistry", "REGISTRAR_ROLE"),
    p.SignerRole.BINDER: ("JobEscrow", "BINDER_ROLE"),
    p.SignerRole.SETTLEMENT: ("JobEscrow", "SETTLEMENT_ROLE"),
    p.SignerRole.ANCHOR_PUBLISHER: ("ResultAnchor", "ANCHOR_PUBLISHER_ROLE"),
}


class ManifestAuthorityRefusal(ValueError):
    """A value-free refusal safe to surface at a composition boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"disposable manifest authority refused ({code})")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def read_current_pin(path: Path) -> Mapping[str, object]:
    """The one reader of the deployment pin file (D11): a regular, non-group-writable file, or a refusal."""
    try:
        metadata = path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022:
            raise ManifestAuthorityRefusal("pin_source_uncontrolled")
        raw = path.read_bytes()
        pin = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)
    except ManifestAuthorityRefusal:
        raise
    except (OSError, UnicodeDecodeError, ValueError, TypeError):
        raise ManifestAuthorityRefusal("pin_missing_or_invalid") from None
    if not isinstance(pin, dict) or set(pin) != _PIN_KEYS:
        raise ManifestAuthorityRefusal("pin_shape_invalid")
    if (
        type(pin["chainId"]) is not int
        or pin["chainId"] <= 0
        or type(pin["deploymentId"]) is not str
        or re.fullmatch(r"0x[0-9a-f]{64}", pin["deploymentId"]) is None
        or type(pin["manifestSha256"]) is not str
        or re.fullmatch(r"[0-9a-f]{64}", pin["manifestSha256"]) is None
        or type(pin["provenanceRevision"]) is not str
        or re.fullmatch(r"[0-9a-f]{40}", pin["provenanceRevision"]) is None
    ):
        raise ManifestAuthorityRefusal("pin_shape_invalid")
    return pin


def _address(value: object, field: str) -> bytes:
    if type(value) is not str or re.fullmatch(r"0x[0-9a-fA-F]{40}", value) is None:
        raise ManifestAuthorityRefusal(field)
    address = bytes.fromhex(value[2:])
    if not any(address):
        raise ManifestAuthorityRefusal(field)
    return address


def _binding_from_manifest(
    manifest: Mapping[str, Any],
    streams,
    *,
    chain_id: int,
    deployment_id: bytes,
) -> RelayManifestBinding:
    contracts_by_stream = {
        "ComputeToken": streams.compute_token,
        "GPURegistry": streams.gpu_registry,
        "JobEscrow": streams.job_escrow,
        "ResultAnchor": streams.result_anchor,
    }
    if any(
        stream.chain_id != chain_id
        or stream.deployment_id != deployment_id
        for stream in contracts_by_stream.values()
    ):
        raise ManifestAuthorityRefusal("stream_identity_mismatch")
    contracts = {name: stream.contract for name, stream in contracts_by_stream.items()}
    role_rows = manifest.get("roles")
    if not isinstance(role_rows, (list, tuple)):
        raise ManifestAuthorityRefusal("role_evidence_invalid")
    holders: dict[p.SignerRole, bytes] = {}
    for role, (contract, role_name) in _ROLE_RECORDS.items():
        matching = [
            row
            for row in role_rows
            if isinstance(row, Mapping)
            and row.get("contract") == contract
            and row.get("role") == role_name
        ]
        if len(matching) != 1:
            raise ManifestAuthorityRefusal("role_evidence_invalid")
        holders[role] = _address(matching[0].get("holder"), "role_evidence_invalid")
    if len(set(holders.values())) != len(holders):
        raise ManifestAuthorityRefusal("role_evidence_invalid")
    lanes = {role: p.LaneKey(chain_id, holder) for role, holder in holders.items()}
    return RelayManifestBinding(
        chain_id,
        deployment_id,
        contracts,
        {role: contract for role, (contract, _role_name) in _ROLE_RECORDS.items()},
        holders,
        lanes,
    )


async def build_disposable_relay_manifest_binding(
    *,
    current_pin_file: str | Path,
    manifest_file: str | Path,
    evidence_file: str | Path,
    ledger_file: str | Path,
    rpc_url: str,
    forge_out_dir: str | Path,
) -> RelayManifestBinding:
    """Read and validate the pin, exact manifest bytes, artifacts, D2 evidence and RPC state.

    ``current_pin_file`` is deployment-controlled composition configuration,
    independent of the manifest/evidence/ledger. The function deliberately
    accepts no validation result, RPC observation, or caller digest.
    """
    pin = read_current_pin(Path(current_pin_file))
    manifest_path = Path(manifest_file)
    try:
        raw = manifest_path.read_bytes()
    except OSError:
        raise ManifestAuthorityRefusal("manifest_unreadable") from None
    try:
        validation = load_and_validate_manifest_json(
            raw,
            purpose=ManifestPurpose.ANVIL_VERIFICATION,
        )
    except (ManifestValidationError, TypeError, ValueError):
        raise ManifestAuthorityRefusal("manifest_invalid") from None
    if type(validation) is not ManifestValidationResult:
        raise ManifestAuthorityRefusal("manifest_invalid")

    manifest = validation.manifest
    current = manifest.get("deploymentId")
    chain_id = manifest.get("chainId")
    try:
        canonical_sha = hashlib.sha256(rfc8785.dumps(json.loads(raw))).hexdigest()
    except (TypeError, ValueError):
        raise ManifestAuthorityRefusal("manifest_invalid") from None
    if (
        type(chain_id) is not int
        or chain_id != pin["chainId"]
        or current != pin["deploymentId"]
        or canonical_sha != pin["manifestSha256"]
    ):
        raise ManifestAuthorityRefusal("external_pin_mismatch")

    contract_records = manifest.get("contracts")
    if not isinstance(contract_records, Mapping):
        raise ManifestAuthorityRefusal("manifest_invalid")
    token = contract_records.get("ComputeToken")
    if (
        not isinstance(token, Mapping)
        or token.get("reused") is not False
        or token.get("priorManifest") is not None
    ):
        raise ManifestAuthorityRefusal("compute_token_reuse_unsupported")
    for name in _CONTRACTS:
        record = contract_records.get(name)
        provenance = record.get("provenance") if isinstance(record, Mapping) else None
        if (
            not isinstance(provenance, Mapping)
            or provenance.get("sourceCommit") != pin["provenanceRevision"]
        ):
            raise ManifestAuthorityRefusal("provenance_revision_mismatch")

    d2 = await validate_disposable_manifest(
        manifest_path,
        evidence_file,
        ledger_file,
        rpc_url,
        forge_out_dir=forge_out_dir,
    )
    try:
        after_raw = manifest_path.read_bytes()
    except OSError:
        raise ManifestAuthorityRefusal("manifest_unreadable") from None
    file_sha = hashlib.sha256(raw).hexdigest()
    if (
        not d2.ok
        or not d2.compiled_artifact_checked
        or d2.manifest_sha256 != pin["manifestSha256"]
        or d2.manifest_file_sha256 != file_sha
        or hashlib.sha256(after_raw).hexdigest() != file_sha
        or d2.deployment_id != pin["deploymentId"]
        or d2.chain_id != pin["chainId"]
        or d2.observed_block is None
    ):
        raise ManifestAuthorityRefusal("d2_or_rpc_validation_failed")

    streams = manifest_streams(validation, manifest_sha256=pin["manifestSha256"])
    if streams is None:
        raise ManifestAuthorityRefusal("stream_identity_mismatch")
    deployment_id = bytes.fromhex(str(pin["deploymentId"])[2:])
    try:
        return _binding_from_manifest(
            manifest,
            streams,
            chain_id=pin["chainId"],
            deployment_id=deployment_id,
        )
    except ManifestAuthorityRefusal:
        raise
    except (TypeError, ValueError, KeyError):
        raise ManifestAuthorityRefusal("binding_invalid") from None
