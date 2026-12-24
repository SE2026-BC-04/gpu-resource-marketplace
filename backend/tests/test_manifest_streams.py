"""Per-contract stream identities: permitted relationships and fail-closed refusals."""
import copy
from dataclasses import replace
import hashlib
import json
from pathlib import Path

import pytest
import rfc8785

from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose, ManifestValidationError, PinnedPriorManifest, ReadinessDisposition,
    load_and_validate_manifest_json,
)
from gpu_marketplace.common.manifest_streams import manifest_streams

FIXTURES = Path(__file__).parent / "fixtures/a02a"
ANVIL = json.loads((FIXTURES / "manifest_synthetic_anvil_verification.json").read_text(encoding="utf-8"))
NEW_ID = "0x" + "a1b2c3d4" * 8


def _digest(document):
    return hashlib.sha256(rfc8785.dumps(document)).hexdigest()


def _validate(document, prior=None):
    return load_and_validate_manifest_json(
        json.dumps(document), purpose=ManifestPurpose.ANVIL_VERIFICATION, prior_manifests=prior
    )


def _reused_document():
    """A successor deployment that keeps the prior ComputeToken."""
    old_id = ANVIL["deploymentId"]
    document = copy.deepcopy(ANVIL)
    document["deploymentId"] = document["commitment"]["deploymentId"] = NEW_ID
    document["previousDeploymentId"] = old_id
    for name in ("GPURegistry", "JobEscrow", "ResultAnchor"):
        document["contracts"][name]["provenance"]["constructorArgs"]["deploymentId_"] = NEW_ID
    token = document["contracts"]["ComputeToken"]
    token["reused"] = True
    token["priorManifest"] = {
        "deploymentId": old_id, "manifestSha256": "0x" + _digest(ANVIL), "repositoryCommit": "ab" * 20,
    }
    prior = PinnedPriorManifest.from_pinned_bytes(
        json.dumps(ANVIL).encode(), expected_sha256=_digest(ANVIL), repository_commit="ab" * 20
    )
    return document, {old_id: prior}


def _derive(result):
    return manifest_streams(result, manifest_sha256=_digest(_thaw(result.manifest)))


def _tampered(result, mutate):
    """A hand-built result that skipped the validator, pinned to its own bytes."""
    document = _thaw(result.manifest)
    mutate(document)
    return _derive(replace(result, manifest=document))


def test_fresh_deployment_gives_one_identity_and_four_distinct_contracts():
    streams = _derive(_validate(ANVIL))
    keys = (streams.compute_token, streams.gpu_registry, streams.job_escrow, streams.result_anchor)
    assert {key.deployment_id for key in keys} == {bytes.fromhex(ANVIL["deploymentId"][2:])}
    assert len({key.contract for key in keys}) == 4
    assert {key.chain_id for key in keys} == {ANVIL["chainId"]}
    for key, name in zip(keys, ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")):
        assert key.contract == bytes.fromhex(ANVIL["contracts"][name]["address"][2:])


def test_reused_token_keeps_its_prior_identity_only_for_the_token():
    document, prior = _reused_document()
    streams = _derive(_validate(document, prior))
    assert streams.compute_token.deployment_id == bytes.fromhex(ANVIL["deploymentId"][2:])
    for key in (streams.gpu_registry, streams.job_escrow, streams.result_anchor):
        assert key.deployment_id == bytes.fromhex(NEW_ID[2:])


@pytest.mark.parametrize("name", ["GPURegistry", "JobEscrow", "ResultAnchor", "ComputeToken"])
def test_an_undeclared_distinct_identity_is_refused_by_validator_and_derivation(name):
    def mutate(document):
        document["contracts"][name]["provenance"]["constructorArgs"]["deploymentId_"] = NEW_ID

    document = copy.deepcopy(ANVIL)
    mutate(document)
    with pytest.raises(ManifestValidationError):
        _validate(document)
    assert _tampered(_validate(ANVIL), mutate) is None


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(previousDeploymentId="0x" + "5a" * 31 + "01"),
    lambda d: d["contracts"]["ComputeToken"]["priorManifest"].update(deploymentId=d["deploymentId"]),
    lambda d: d["contracts"]["ComputeToken"].pop("priorManifest"),
    lambda d: d["contracts"]["ComputeToken"].update(reused=False),
    lambda d: d["contracts"]["ComputeToken"].update(reused="true"),
    lambda d: d["contracts"]["JobEscrow"]["provenance"]["constructorArgs"].update(
        deploymentId_=d["previousDeploymentId"]),
])
def test_reused_token_relationship_is_exact(mutate):
    document, prior = _reused_document()
    assert _tampered(_validate(document, prior), mutate) is None


@pytest.mark.parametrize("mutate", [
    lambda d: d["contracts"].pop("GPURegistry"),
    lambda d: d["contracts"]["JobEscrow"].pop("address"),
    lambda d: d["contracts"]["JobEscrow"].update(address=d["contracts"]["GPURegistry"]["address"]),
    lambda d: d["config"]["escrow"].update(registry=d["contracts"]["ResultAnchor"]["address"]),
    lambda d: d["config"]["escrow"].update(token=d["contracts"]["ResultAnchor"]["address"]),
    lambda d: d.update(deploymentId=None),
    lambda d: d.update(deploymentId="0x" + "00" * 32),
    lambda d: d.update(chainId="31337"),
])
def test_missing_or_inconsistent_identity_is_refused(mutate):
    assert _tampered(_validate(ANVIL), mutate) is None


def test_pin_and_validation_provenance_are_required():
    result = _validate(ANVIL)
    pin = _digest(_thaw(result.manifest))
    assert manifest_streams(result, manifest_sha256="0" * 64) is None
    assert manifest_streams(result, manifest_sha256=pin.upper()) is None
    assert manifest_streams(None, manifest_sha256=pin) is None
    assert manifest_streams(ANVIL, manifest_sha256=pin) is None
    assert manifest_streams(replace(result, readiness=ReadinessDisposition.NEVER_READY), manifest_sha256=pin) is None
    assert manifest_streams(replace(result, readiness="requires-rpc-verification"), manifest_sha256=pin) is None
