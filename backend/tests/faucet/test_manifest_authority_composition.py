from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import rfc8785
from gpu_marketplace.chain_relay import manifest_authority as authority
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationResult,
    ReadinessDisposition,
)
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.common.manifest_streams import ManifestStreams

_DEPLOYMENT = "0x" + "11" * 32
_REVISION = "22" * 20
_ADDRESSES = {
    "ComputeToken": "0x" + "01" * 20,
    "GPURegistry": "0x" + "02" * 20,
    "JobEscrow": "0x" + "03" * 20,
    "ResultAnchor": "0x" + "04" * 20,
}
_ROLE_ROWS = (
    ("ComputeToken", "FAUCET_MINTER_ROLE", "0x" + "11" * 20),
    ("GPURegistry", "REGISTRAR_ROLE", "0x" + "22" * 20),
    ("JobEscrow", "BINDER_ROLE", "0x" + "33" * 20),
    ("JobEscrow", "SETTLEMENT_ROLE", "0x" + "44" * 20),
    ("ResultAnchor", "ANCHOR_PUBLISHER_ROLE", "0x" + "55" * 20),
)


@pytest.fixture
def real_disposable_deployment(tmp_path):
    """Start a fresh loopback Anvil and use the repository's real D2 producer."""
    from test_a_rpc_disposable_manifest import (
        NOT_RUN,
        _produce,
        _produced_from,
        _start_anvil,
    )

    if NOT_RUN is not None:
        pytest.skip(NOT_RUN)
    anvil = _start_anvil()
    try:
        produced = _produced_from(_produce(anvil.url, tmp_path))
        yield anvil, produced
    finally:
        anvil.stop()


def _manifest(*, reused: bool = False) -> dict:
    return {
        "chainId": 31337,
        "deploymentId": _DEPLOYMENT,
        "contracts": {
            name: {
                "address": address,
                "reused": reused if name == "ComputeToken" else None,
                "priorManifest": {"deploymentId": "0x" + "99" * 32}
                if name == "ComputeToken" and reused
                else None,
                "provenance": {"sourceCommit": _REVISION},
            }
            for name, address in _ADDRESSES.items()
        },
        "roles": [
            {"contract": contract, "role": role, "holder": holder}
            for contract, role, holder in _ROLE_ROWS
        ],
    }


def _streams() -> ManifestStreams:
    return ManifestStreams(
        DeploymentKey(31337, bytes.fromhex("01" * 20), bytes.fromhex("11" * 32)),
        DeploymentKey(31337, bytes.fromhex("02" * 20), bytes.fromhex("11" * 32)),
        DeploymentKey(31337, bytes.fromhex("03" * 20), bytes.fromhex("11" * 32)),
        DeploymentKey(31337, bytes.fromhex("04" * 20), bytes.fromhex("11" * 32)),
    )


def _write_inputs(tmp_path: Path, *, reused: bool = False):
    manifest = _manifest(reused=reused)
    raw = json.dumps(manifest, separators=(",", ":")).encode()
    digest = hashlib.sha256(rfc8785.dumps(manifest)).hexdigest()
    pin = tmp_path / "current-manifest-pin.json"
    pin.write_text(
        json.dumps(
            {
                "chainId": 31337,
                "deploymentId": _DEPLOYMENT,
                "manifestSha256": digest,
                "provenanceRevision": _REVISION,
            }
        ),
        encoding="utf-8",
    )
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_bytes(raw)
    evidence = tmp_path / "evidence.json"
    evidence.write_text("{}", encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("{}\n", encoding="utf-8")
    return manifest, raw, digest, pin, manifest_file, evidence, ledger


def _install_canonical_stubs(monkeypatch, manifest, digest, *, d2_overrides=None):
    result = ManifestValidationResult(
        manifest,
        ManifestPurpose.ANVIL_VERIFICATION,
        ReadinessDisposition.REQUIRES_RPC_VERIFICATION,
    )
    monkeypatch.setattr(
        authority,
        "load_and_validate_manifest_json",
        lambda raw, *, purpose: result,
    )
    monkeypatch.setattr(authority, "manifest_streams", lambda validation, *, manifest_sha256: _streams())
    overrides = dict(d2_overrides or {})
    fields = {
        "ok": True,
        "compiled_artifact_checked": True,
        "manifest_sha256": digest,
        "manifest_file_sha256": None,
        "deployment_id": _DEPLOYMENT,
        "chain_id": 31337,
        "observed_block": object(),
    }
    fields.update(overrides)

    async def validate(manifest_path, evidence_path, ledger_path, rpc_url, *, forge_out_dir):
        assert rpc_url == "http://127.0.0.1:8545"
        assert Path(forge_out_dir).name == "out"
        if fields["manifest_file_sha256"] is None:
            fields["manifest_file_sha256"] = hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest()
        return SimpleNamespace(**fields)

    monkeypatch.setattr(authority, "validate_disposable_manifest", validate)


def _build(args, monkeypatch):
    from gpu_marketplace.manager.composition import ManagerOwnedResources

    monkeypatch.setenv("GPU_MARKETPLACE_FAUCET_CURRENT_MANIFEST_PIN_FILE", str(args["pin"].resolve()))
    owner = object.__new__(ManagerOwnedResources)

    async def invoke():
        return await owner.load_disposable_faucet_manifest_binding(
            manifest_file=args["manifest_file"],
            evidence_file=args["evidence"],
            ledger_file=args["ledger"],
            rpc_url="http://127.0.0.1:8545",
            forge_out_dir=Path("/disposable/out"),
        )

    return asyncio.run(
        invoke()
    )


def test_external_pin_composition_builds_exact_fresh_manifest_binding(tmp_path, monkeypatch):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path)
    _install_canonical_stubs(monkeypatch, manifest, digest)
    binding = _build(
        {
            "pin": pin,
            "manifest_file": manifest_file,
            "evidence": evidence,
            "ledger": ledger,
        },
        monkeypatch,
    )
    assert binding.chain_id == 31337
    assert binding.deployment_id == bytes.fromhex("11" * 32)
    assert {name: value.hex() for name, value in binding.contracts.items()} == {
        name: bytes.fromhex(address.removeprefix("0x")).hex()
        for name, address in _ADDRESSES.items()
    }
    assert set(binding.role_holders) == set(p.SignerRole)


def test_real_fresh_anvil_manifest_is_bound_only_after_canonical_d2_and_rpc_validation(
    tmp_path, monkeypatch, real_disposable_deployment
):
    from gpu_marketplace.manager.composition import ManagerOwnedResources
    from test_a_rpc_disposable_manifest import FORGE_OUT

    anvil, produced = real_disposable_deployment
    manifest_bytes = produced.manifest.read_bytes()
    manifest = json.loads(manifest_bytes)
    revisions = {
        record["provenance"]["sourceCommit"]
        for record in manifest["contracts"].values()
    }
    assert len(revisions) == 1
    pin = tmp_path / "trusted-current-manifest-pin.json"
    pin.write_text(
        json.dumps(
            {
                "chainId": manifest["chainId"],
                "deploymentId": manifest["deploymentId"],
                "manifestSha256": hashlib.sha256(rfc8785.dumps(manifest)).hexdigest(),
                "provenanceRevision": revisions.pop(),
            }
        ),
        encoding="utf-8",
    )
    pin.chmod(0o600)
    owner = object.__new__(ManagerOwnedResources)
    monkeypatch.setenv("GPU_MARKETPLACE_FAUCET_CURRENT_MANIFEST_PIN_FILE", str(pin.resolve()))

    async def invoke():
        return await owner.load_disposable_faucet_manifest_binding(
            manifest_file=produced.manifest,
            evidence_file=produced.evidence,
            ledger_file=produced.ledger,
            rpc_url=anvil.url,
            forge_out_dir=FORGE_OUT,
        )

    binding = asyncio.run(invoke())
    assert binding.chain_id == int(anvil.rpc("eth_chainId"), 16)
    assert binding.deployment_id.hex() == manifest["deploymentId"][2:]
    assert {
        name: "0x" + address.hex() for name, address in binding.contracts.items()
    } == {
        name: record["address"]
        for name, record in manifest["contracts"].items()
    }
    assert manifest["contracts"]["ComputeToken"]["reused"] is False

    evidence_root = os.environ.get("TV5_ANVIL_EVIDENCE_DIR")
    if evidence_root:
        run_dir = Path(evidence_root) / f"manifest-{manifest['deploymentId'][2:18]}"
        run_dir.mkdir(parents=True, exist_ok=False)
        retained = [produced.manifest, produced.evidence, produced.ledger, pin]
        for source in retained:
            shutil.copyfile(source, run_dir / source.name)
        artifact_hashes = {
            name: hashlib.sha256((FORGE_OUT / f"{name}.sol" / f"{name}.json").read_bytes()).hexdigest()
            for name in _ADDRESSES
        }
        metadata = {
            "candidateTree": os.environ.get("TV5_CANDIDATE_TREE", "uncommitted-test-tree"),
            "chainId": binding.chain_id,
            "deploymentId": "0x" + binding.deployment_id.hex(),
            "rpcEndpoint": anvil.url,
            "manifestCanonicalSha256": hashlib.sha256(rfc8785.dumps(manifest)).hexdigest(),
            "manifestFileSha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "evidenceFileSha256": hashlib.sha256(produced.evidence.read_bytes()).hexdigest(),
            "ledgerFileSha256": hashlib.sha256(produced.ledger.read_bytes()).hexdigest(),
            "currentPinFileSha256": hashlib.sha256(pin.read_bytes()).hexdigest(),
            "compiledArtifactsSha256": artifact_hashes,
            "classification": manifest["manifestClass"],
            "releaseReady": False,
        }
        (run_dir / "provenance.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        names = [source.name for source in retained] + ["provenance.json"]
        (run_dir / "SHA256SUMS").write_text(
            "".join(
                f"{hashlib.sha256((run_dir / name).read_bytes()).hexdigest()}  {name}\n"
                for name in names
            ),
            encoding="utf-8",
        )


def test_composition_api_does_not_accept_caller_built_validation_or_pin_dto():
    names = set(inspect.signature(authority.build_disposable_relay_manifest_binding).parameters)
    assert names == {
        "current_pin_file",
        "manifest_file",
        "evidence_file",
        "ledger_file",
        "rpc_url",
        "forge_out_dir",
    }
    with pytest.raises(TypeError):
        authority.build_disposable_relay_manifest_binding(validation=object())
    from gpu_marketplace.manager.composition import ManagerOwnedResources
    owner_names = set(inspect.signature(ManagerOwnedResources.load_disposable_faucet_manifest_binding).parameters)
    assert "current_pin_file" not in owner_names
    assert "validation" not in owner_names and "manifest_sha256" not in owner_names


def test_missing_or_mismatched_external_pin_fails_closed(tmp_path, monkeypatch):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path)
    _install_canonical_stubs(monkeypatch, manifest, digest)
    pin.unlink()
    with pytest.raises(authority.ManifestAuthorityRefusal) as missing:
        _build(
            {
                "pin": pin,
                "manifest_file": manifest_file,
                "evidence": evidence,
                "ledger": ledger,
            },
            monkeypatch,
        )
    assert missing.value.code == "pin_missing_or_invalid"

    pin.write_text(
        json.dumps(
            {
                "chainId": 31337,
                "deploymentId": "0x" + "88" * 32,
                "manifestSha256": digest,
                "provenanceRevision": _REVISION,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(authority.ManifestAuthorityRefusal) as wrong:
        _build(
            {
                "pin": pin,
                "manifest_file": manifest_file,
                "evidence": evidence,
                "ledger": ledger,
            },
            monkeypatch,
        )
    assert wrong.value.code == "external_pin_mismatch"


def test_wrong_external_digest_or_provenance_revision_fails_closed(tmp_path, monkeypatch):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path)
    _install_canonical_stubs(monkeypatch, manifest, digest)
    pin.write_text(
        json.dumps(
            {
                "chainId": 31337,
                "deploymentId": _DEPLOYMENT,
                "manifestSha256": "aa" * 32,
                "provenanceRevision": _REVISION,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(authority.ManifestAuthorityRefusal) as wrong_digest:
        _build({"pin": pin, "manifest_file": manifest_file, "evidence": evidence, "ledger": ledger}, monkeypatch)
    assert wrong_digest.value.code == "external_pin_mismatch"

    manifest["contracts"]["JobEscrow"]["provenance"]["sourceCommit"] = "33" * 20
    raw = json.dumps(manifest, separators=(",", ":")).encode()
    manifest_file.write_bytes(raw)
    new_digest = hashlib.sha256(rfc8785.dumps(manifest)).hexdigest()
    pin.write_text(
        json.dumps(
            {
                "chainId": 31337,
                "deploymentId": _DEPLOYMENT,
                "manifestSha256": new_digest,
                "provenanceRevision": _REVISION,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(authority.ManifestAuthorityRefusal) as wrong_revision:
        _build({"pin": pin, "manifest_file": manifest_file, "evidence": evidence, "ledger": ledger}, monkeypatch)
    assert wrong_revision.value.code == "provenance_revision_mismatch"


def test_reused_compute_token_is_refused_without_prior_pin(tmp_path, monkeypatch):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path, reused=True)
    _install_canonical_stubs(monkeypatch, manifest, digest)
    with pytest.raises(authority.ManifestAuthorityRefusal) as refused:
        _build(
            {
                "pin": pin,
                "manifest_file": manifest_file,
                "evidence": evidence,
                "ledger": ledger,
            },
            monkeypatch,
        )
    assert refused.value.code == "compute_token_reuse_unsupported"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"ok": False}, "d2_or_rpc_validation_failed"),
        ({"compiled_artifact_checked": False}, "d2_or_rpc_validation_failed"),
        ({"deployment_id": "0x" + "88" * 32}, "d2_or_rpc_validation_failed"),
        ({"chain_id": 1}, "d2_or_rpc_validation_failed"),
        ({"manifest_file_sha256": "aa" * 32}, "d2_or_rpc_validation_failed"),
    ],
)
def test_artifact_or_rpc_identity_mismatch_fails_closed(tmp_path, monkeypatch, overrides, code):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path)
    _install_canonical_stubs(monkeypatch, manifest, digest, d2_overrides=overrides)
    with pytest.raises(authority.ManifestAuthorityRefusal) as refused:
        _build(
            {
                "pin": pin,
                "manifest_file": manifest_file,
                "evidence": evidence,
                "ledger": ledger,
            },
            monkeypatch,
        )
    assert refused.value.code == code


def test_each_contract_stream_identity_is_checked_against_the_external_pin(tmp_path, monkeypatch):
    manifest, _raw, digest, pin, manifest_file, evidence, ledger = _write_inputs(tmp_path)
    _install_canonical_stubs(monkeypatch, manifest, digest)
    streams = _streams()
    monkeypatch.setattr(
        authority,
        "manifest_streams",
        lambda validation, *, manifest_sha256: ManifestStreams(
            streams.compute_token,
            streams.gpu_registry,
            DeploymentKey(31337, bytes.fromhex("03" * 20), bytes.fromhex("99" * 32)),
            streams.result_anchor,
        ),
    )
    with pytest.raises(authority.ManifestAuthorityRefusal) as refused:
        _build({"pin": pin, "manifest_file": manifest_file, "evidence": evidence, "ledger": ledger}, monkeypatch)
    assert refused.value.code == "stream_identity_mismatch"
