"""The pinned manifest derivation: the deployment pin file is the only authority."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

import pytest
import rfc8785

from gpu_marketplace.chain_relay.manifest_authority import ManifestAuthorityRefusal
from gpu_marketplace.chain_relay.pinned_manifest import read_pinned_manifest
from gpu_marketplace.common.a_rpc_manifest import ManifestPurpose

FIXTURE = (
    Path(__file__).parent / "fixtures/a02a/manifest_synthetic_anvil_verification.json"
)
MANIFEST = json.loads(FIXTURE.read_text(encoding="utf-8"))
REVISION = MANIFEST["contracts"]["ComputeToken"]["provenance"]["sourceCommit"]


def _pin(**override) -> dict[str, object]:
    pin = {
        "chainId": MANIFEST["chainId"],
        "deploymentId": MANIFEST["deploymentId"],
        "manifestSha256": hashlib.sha256(rfc8785.dumps(MANIFEST)).hexdigest(),
        "provenanceRevision": REVISION,
    }
    pin.update(override)
    return pin


def _read(
    tmp_path: Path,
    pin: dict[str, object] | str,
    manifest: object = MANIFEST,
    mode: int = 0o600,
):
    pin_file = tmp_path / "pin.json"
    pin_file.write_text(
        pin if isinstance(pin, str) else json.dumps(pin), encoding="utf-8"
    )
    os.chmod(pin_file, mode)
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        manifest if isinstance(manifest, str) else json.dumps(manifest),
        encoding="utf-8",
    )
    return read_pinned_manifest(
        current_pin_file=pin_file,
        manifest_file=manifest_file,
        purpose=ManifestPurpose.ANVIL_VERIFICATION,
    )


def _refusal(tmp_path: Path, *args, **kwargs) -> str:
    with pytest.raises(ManifestAuthorityRefusal) as refused:
        _read(tmp_path, *args, **kwargs)
    return refused.value.code


def test_the_pinned_manifest_gives_registry_and_escrow_keys_of_one_deployment(
    tmp_path: Path,
) -> None:
    pinned = _read(tmp_path, _pin())
    registry, escrow = pinned.streams.gpu_registry, pinned.streams.job_escrow
    assert (registry.chain_id, registry.deployment_id) == (
        escrow.chain_id,
        escrow.deployment_id,
    )
    assert registry.contract != escrow.contract
    assert (
        registry.chain_id == pinned.chain_id
        and pinned.deployment_id == MANIFEST["deploymentId"]
    )


@pytest.mark.parametrize(
    ("override", "code"),
    [
        ({"manifestSha256": "0" * 64}, "external_pin_mismatch"),
        ({"chainId": MANIFEST["chainId"] + 1}, "external_pin_mismatch"),
        ({"deploymentId": "0x" + "12" * 32}, "external_pin_mismatch"),
        ({"provenanceRevision": "0" * 40}, "provenance_revision_mismatch"),
        ({"manifestSha256": "A" * 64}, "pin_shape_invalid"),
        ({"extra": 1}, "pin_shape_invalid"),
    ],
)
def test_a_pin_that_does_not_match_is_refused(
    tmp_path: Path, override: dict, code: str
) -> None:
    assert _refusal(tmp_path, _pin(**override)) == code


def test_changed_manifest_bytes_are_refused(tmp_path: Path) -> None:
    changed = copy.deepcopy(MANIFEST)
    changed["contracts"]["GPURegistry"]["address"] = "0x" + "34" * 20
    assert _refusal(tmp_path, _pin(), changed) in {
        "external_pin_mismatch",
        "manifest_invalid",
    }


@pytest.mark.parametrize("manifest", ["{", '{"chainId":1,"chainId":1}', "[]"])
def test_a_malformed_manifest_is_refused(tmp_path: Path, manifest: str) -> None:
    assert _refusal(tmp_path, _pin(), manifest) == "manifest_invalid"


@pytest.mark.parametrize("pin", ["", "{", '{"chainId":1,"chainId":1}'])
def test_a_malformed_pin_is_refused_without_a_fallback(
    tmp_path: Path, pin: str
) -> None:
    assert _refusal(tmp_path, pin) == "pin_missing_or_invalid"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_group_writable_pin_is_refused(tmp_path: Path) -> None:
    assert _refusal(tmp_path, _pin(), mode=0o660) == "pin_source_uncontrolled"
