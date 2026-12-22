"""Per-contract stream identities of one validated, externally pinned manifest.

This is a pure derivation. It is not chain verification, freshness, quarantine
state or authorization: each consumer keeps those gates at its own boundary.
The permitted relationships are the ones the offline manifest validator accepts:
GPURegistry, JobEscrow and ResultAnchor carry the manifest ``deploymentId``;
ComputeToken carries it too, unless it is declared reused, in which case it
carries the prior deployment's identity named by ``previousDeploymentId``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import hmac
import re

import rfc8785

from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import ManifestValidationResult, ReadinessDisposition
from gpu_marketplace.common.chain_values import DeploymentKey


@dataclass(frozen=True, slots=True)
class ManifestStreams:
    compute_token: DeploymentKey
    gpu_registry: DeploymentKey
    job_escrow: DeploymentKey
    result_anchor: DeploymentKey


def _hex(value: object, size: int) -> bytes:
    if type(value) is not str or re.fullmatch(rf"0x[0-9a-fA-F]{{{size * 2}}}", value) is None:
        raise ValueError("manifest identity is malformed")
    return bytes.fromhex(value[2:])


def manifest_streams(
    validation: ManifestValidationResult | None, *, manifest_sha256: str
) -> ManifestStreams | None:
    """Return the four stream keys, or ``None`` when anything is unproven.

    ``manifest_sha256`` is the JCS SHA-256 pinned by the trusted composition
    root; it must not be computed from the same untrusted input.
    """
    if (
        type(validation) is not ManifestValidationResult
        or type(validation.readiness) is not ReadinessDisposition
        or validation.readiness is ReadinessDisposition.NEVER_READY
        or type(manifest_sha256) is not str
        or re.fullmatch(r"[0-9a-f]{64}", manifest_sha256) is None
    ):
        return None
    try:
        manifest = _thaw(validation.manifest)
        if not hmac.compare_digest(hashlib.sha256(rfc8785.dumps(manifest)).hexdigest(), manifest_sha256):
            return None
        chain_id = manifest["chainId"]
        current = _hex(manifest["deploymentId"], 32)
        contracts = manifest["contracts"]
        token = contracts["ComputeToken"]
        token_id = current
        if token.get("reused") is True:
            token_id = _hex(token["priorManifest"]["deploymentId"], 32)
            if token_id == current or token_id != _hex(manifest["previousDeploymentId"], 32):
                return None
        elif token.get("reused", False) is not False or token.get("priorManifest") is not None:
            return None

        def stream(name: str, expected: bytes) -> DeploymentKey:
            record: Mapping[str, object] = contracts[name]
            if _hex(record["provenance"]["constructorArgs"]["deploymentId_"], 32) != expected:
                raise ValueError("constructor identity is not a permitted relationship")
            return DeploymentKey(chain_id, _hex(record["address"], 20), expected)

        streams = ManifestStreams(
            compute_token=stream("ComputeToken", token_id),
            gpu_registry=stream("GPURegistry", current),
            job_escrow=stream("JobEscrow", current),
            result_anchor=stream("ResultAnchor", current),
        )
        escrow = manifest["config"]["escrow"]
        if (
            _hex(escrow["token"], 20) != streams.compute_token.contract
            or _hex(escrow["registry"], 20) != streams.gpu_registry.contract
            or len({streams.compute_token.contract, streams.gpu_registry.contract,
                    streams.job_escrow.contract, streams.result_anchor.contract}) != 4
        ):
            return None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return streams
