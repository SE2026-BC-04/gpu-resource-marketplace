from __future__ import annotations

import json
from pathlib import Path

import pytest

from gpu_marketplace.common.a_rpc_anvil_profile import (
    AnvilProfileFailure,
    AnvilProfileFailureCode,
    assess_anvil_manifest,
    load_anvil_profile,
)
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    load_and_validate_manifest_json,
)

FIXTURES = Path(__file__).parent / "fixtures" / "a02a"
PROFILE = Path(__file__).parent / "fixtures" / "a02b" / "anvil_profile.json"


def test_profile_pins_frozen_cabi_and_tv3_foundry_toolchain_without_claiming_deployment() -> None:
    profile = load_anvil_profile(PROFILE)
    result = load_and_validate_manifest_json(
        (FIXTURES / "manifest_synthetic_anvil_verification.json").read_text(),
        purpose=ManifestPurpose.ANVIL_VERIFICATION,
    )

    assessment = assess_anvil_manifest(profile, result)

    assert profile.profile_status == "PREPARATION_ONLY"
    assert profile.chain_id == 31337
    assert profile.cabi_revision == "26240d0b366cf02d55961deaed22a7b107434d14"
    assert profile.cabi_tree == "fe0316fa721a437ed1b44d77ce4e5a48f7caafc6"
    assert profile.cabi_status == "FROZEN"
    assert profile.foundry_source_revision == "7d3da6867791843e7fc4d9a50c50f29108403023"
    assert profile.foundry_source_tree == "afb8dd9d8d1765f165db17d39852068400e38d34"
    assert profile.foundry_toolchain_blob == "53f9166aefe0a2299584bfe6707f3b6b71ff3e87"
    assert profile.foundry_version == "v1.10.1"
    assert profile.foundry_commit == "7c15a1dd0ca75f2b4d6d7961ac55aacbe5cf6378"
    assert assessment.status == "BLOCKED_MISSING_CONTRACT_ARTIFACTS"
    assert profile.available_implementations == ("ComputeToken", "GPURegistry", "ResultAnchor")
    assert profile.implementation_sources == (
        ("ComputeToken", 211, "7d3da6867791843e7fc4d9a50c50f29108403023", "afb8dd9d8d1765f165db17d39852068400e38d34"),
        ("GPURegistry", 211, "7d3da6867791843e7fc4d9a50c50f29108403023", "afb8dd9d8d1765f165db17d39852068400e38d34"),
        ("ResultAnchor", 232, "1eec439f7a208096ee78a02ce60668ddd5bd1169", "9bb62d4e5f43f20f2ae0b096a9ecb2f01212b658"),
    )
    assert assessment.missing_contracts == ("JobEscrow",)
    assert assessment.deployment_allowed is False


def test_profile_rejects_placeholder_fixture_manifest_class() -> None:
    profile = load_anvil_profile(PROFILE)
    fixture = load_and_validate_manifest_json(
        (FIXTURES / "manifest_fixture_anvil.json").read_text(),
        purpose=ManifestPurpose.FIXTURE,
    )

    with pytest.raises(AnvilProfileFailure) as raised:
        assess_anvil_manifest(profile, fixture)

    assert raised.value.code is AnvilProfileFailureCode.MANIFEST_CLASS


def test_profile_fails_closed_if_cabi_pin_or_missing_contract_boundary_changes(tmp_path: Path) -> None:
    raw = json.loads(PROFILE.read_text())
    raw["cabi"]["revision"] = "0" * 40
    path = tmp_path / "mutated_anvil_profile.json"
    path.write_text(json.dumps(raw))
    try:
        with pytest.raises(AnvilProfileFailure) as raised:
            load_anvil_profile(path)
    finally:
        path.unlink()

    assert raised.value.code is AnvilProfileFailureCode.PROVENANCE

    raw = json.loads(PROFILE.read_text())
    raw["implementationSources"][2]["tree"] = "0" * 40
    path.write_text(json.dumps(raw))
    try:
        with pytest.raises(AnvilProfileFailure) as raised:
            load_anvil_profile(path)
    finally:
        path.unlink()

    assert raised.value.code is AnvilProfileFailureCode.PROVENANCE

    raw = json.loads(PROFILE.read_text())
    raw["cabi"]["status"] = "PROPOSED_NOT_FROZEN"
    path.write_text(json.dumps(raw))
    try:
        with pytest.raises(AnvilProfileFailure) as raised:
            load_anvil_profile(path)
    finally:
        path.unlink()

    assert raised.value.code is AnvilProfileFailureCode.PROVENANCE

    raw = json.loads(PROFILE.read_text())
    raw["deploymentAllowed"] = True
    path.write_text(json.dumps(raw))
    try:
        with pytest.raises(AnvilProfileFailure) as raised:
            load_anvil_profile(path)
    finally:
        path.unlink()

    assert raised.value.code is AnvilProfileFailureCode.DEPENDENCY


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("unhashable-available", AnvilProfileFailureCode.DEPENDENCY),
        ("unhashable-missing", AnvilProfileFailureCode.DEPENDENCY),
        ("duplicate-available", AnvilProfileFailureCode.DEPENDENCY),
        ("duplicate-missing", AnvilProfileFailureCode.DEPENDENCY),
        ("boolean-chain-id", AnvilProfileFailureCode.CHAIN_ID),
        ("integral-float-chain-id", AnvilProfileFailureCode.CHAIN_ID),
    ],
)
def test_malformed_contract_entries_and_chain_ids_fail_with_typed_profile_error(
    tmp_path: Path,
    case: str,
    expected_code: AnvilProfileFailureCode,
) -> None:
    raw = json.loads(PROFILE.read_text())
    if case == "unhashable-available":
        raw["availableImplementations"] = [{"contract": "ComputeToken"}, "GPURegistry"]
    elif case == "unhashable-missing":
        raw["missingImplementations"] = [{"contract": "JobEscrow"}, "ResultAnchor"]
    elif case == "duplicate-available":
        raw["availableImplementations"] = ["ComputeToken", "GPURegistry", "GPURegistry"]
    elif case == "duplicate-missing":
        raw["missingImplementations"] = ["JobEscrow", "ResultAnchor", "ResultAnchor"]
    elif case == "boolean-chain-id":
        raw["chainId"] = True
    elif case == "integral-float-chain-id":
        raw["chainId"] = 31337.0
    path = tmp_path / "malformed_anvil_profile.json"
    path.write_text(json.dumps(raw))

    with pytest.raises(AnvilProfileFailure) as raised:
        load_anvil_profile(path)

    assert raised.value.code is expected_code
    assert raw["deploymentAllowed"] is False
