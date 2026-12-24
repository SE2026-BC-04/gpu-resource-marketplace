"""D2 does not support a reused ComputeToken (TV1 #338 comment 7985406859): it is refused before any chain read.

No Anvil, Node or forge artifacts are needed. The manifest is the synthetic A02A vector, not a real deployment.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from gpu_marketplace.common.a_rpc_disposable_manifest import (
    CLASSIFICATION,
    DisposableManifestFailure,
    DisposableManifestValidation,
    validate_disposable_manifest,
)

VECTOR = Path(__file__).parent / "fixtures" / "a02a" / "manifest_synthetic_anvil_verification.json"


def _validate(tmp_path: Path, manifest: dict) -> DisposableManifestValidation:
    paths = [tmp_path / name for name in ("manifest.json", "evidence.json", "ledger.jsonl")]
    paths[0].write_text(json.dumps(manifest), encoding="utf-8")
    paths[1].write_text(json.dumps({"classification": CLASSIFICATION}), encoding="utf-8")
    paths[2].write_text("", encoding="utf-8")
    return asyncio.run(validate_disposable_manifest(*paths, "http://127.0.0.1:1"))


@pytest.mark.parametrize("reused", [False, True], ids=["fresh-control", "reused"])
def test_a_reused_compute_token_is_refused(tmp_path: Path, reused: bool) -> None:
    manifest = json.loads(VECTOR.read_text("utf-8"))
    if reused:
        prior_id = "0x" + bytes(range(1, 33)).hex()
        manifest["previousDeploymentId"] = prior_id
        manifest["contracts"]["ComputeToken"]["reused"] = True
        manifest["contracts"]["ComputeToken"]["priorManifest"] = {
            "deploymentId": prior_id,
            "manifestSha256": "0x" + bytes(range(33, 65)).hex(),
            "repositoryCommit": bytes(range(65, 85)).hex(),
        }
    outcome = _validate(tmp_path, manifest)
    assert not outcome.ok
    if reused:
        assert outcome.failure is DisposableManifestFailure.SCHEMA_VIOLATION
        assert "E_PRIOR_MANIFEST_MISSING" in outcome.detail
    else:  # the parser accepts the unchanged vector; it stops later, at the evidence digest
        assert outcome.failure is DisposableManifestFailure.MANIFEST_TAMPERED
