"""Stream identities of the deployment-pinned manifest, for a trusted composition root.

The pin authority is the deployment-controlled external file the Relay composition already reads
(``chain_relay.manifest_authority``): there is no second authority, default or environment fallback. The manifest
bytes are read once, validated and matched to the pin, then derived by ``manifest_streams``.

This is a pure derivation. It is not chain verification, freshness, quarantine state or authorization, and nothing
composes it yet: the owner of the composition decides where it is called.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from gpu_marketplace.chain_relay.manifest_authority import (
    ManifestAuthorityRefusal,
    _read_current_pin,
)
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.manifest_streams import ManifestStreams, manifest_streams

_CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")


@dataclass(frozen=True, slots=True)
class PinnedManifest:
    chain_id: int
    deployment_id: str
    manifest_sha256: str
    provenance_revision: str
    streams: ManifestStreams


def read_pinned_manifest(
    *, current_pin_file: str | Path, manifest_file: str | Path, purpose: ManifestPurpose
) -> PinnedManifest:
    """Return the pinned identities, or raise ``ManifestAuthorityRefusal`` with a value-free code.

    ``current_pin_file`` is deployment-controlled composition configuration, independent of the manifest. ``purpose`` is
    the composition's own environment and has no default.
    """
    pin = _read_current_pin(Path(current_pin_file))
    try:
        raw = Path(manifest_file).read_bytes()
    except OSError:
        raise ManifestAuthorityRefusal("manifest_unreadable") from None
    try:
        validation = load_and_validate_manifest_json(raw, purpose=purpose)
    except (ManifestValidationError, TypeError, ValueError):
        raise ManifestAuthorityRefusal("manifest_invalid") from None

    manifest = validation.manifest
    if (
        manifest.get("chainId") != pin["chainId"]
        or manifest.get("deploymentId") != pin["deploymentId"]
    ):
        raise ManifestAuthorityRefusal("external_pin_mismatch")
    streams = manifest_streams(validation, manifest_sha256=str(pin["manifestSha256"]))
    if streams is None:
        raise ManifestAuthorityRefusal("external_pin_mismatch")
    for name in _CONTRACTS:
        if (
            manifest["contracts"][name]["provenance"].get("sourceCommit")
            != pin["provenanceRevision"]
        ):
            raise ManifestAuthorityRefusal("provenance_revision_mismatch")
    return PinnedManifest(
        chain_id=int(pin["chainId"]),
        deployment_id=str(pin["deploymentId"]),
        manifest_sha256=str(pin["manifestSha256"]),
        provenance_revision=str(pin["provenanceRevision"]),
        streams=streams,
    )
