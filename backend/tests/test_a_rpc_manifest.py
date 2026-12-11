from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    ReadinessDisposition,
    PinnedPriorManifest,
    callable_abi_sha256,
    compare_synthetic_observation,
    load_and_validate_manifest_json,
    load_cabi_artifacts,
    validate_abi_candidate,
)


FIXTURES = Path(__file__).parent / "fixtures" / "a02a"


def _read_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _pointer_parent(document: Any, pointer: str) -> tuple[Any, str]:
    parts = [part.replace("~1", "/").replace("~0", "~") for part in pointer.split("/")[1:]]
    parent = document
    for part in parts[:-1]:
        parent = parent[int(part)] if isinstance(parent, list) else parent[part]
    return parent, parts[-1]


def _apply_patch(document: Any, patch: list[dict[str, Any]]) -> Any:
    result = copy.deepcopy(document)
    for operation in patch:
        parent, key = _pointer_parent(result, operation["path"])
        if operation["op"] == "remove":
            if isinstance(parent, list):
                parent.pop(int(key))
            else:
                del parent[key]
        elif operation["op"] == "add":
            if isinstance(parent, list):
                if key == "-":
                    parent.append(copy.deepcopy(operation["value"]))
                else:
                    parent.insert(int(key), copy.deepcopy(operation["value"]))
            else:
                parent[key] = copy.deepcopy(operation["value"])
        elif operation["op"] == "replace":
            if isinstance(parent, list):
                parent[int(key)] = copy.deepcopy(operation["value"])
            else:
                parent[key] = copy.deepcopy(operation["value"])
        else:  # pragma: no cover - the pinned vector declares only add/remove/replace
            raise AssertionError(f"unsupported pinned JSON patch operation: {operation['op']}")
    return result


def _vector_bases(vectors: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    anvil = _read_fixture("manifest_fixture_anvil.json")
    bases = {
        "anvil": anvil,
        "sepoliaShape": _apply_patch(anvil, vectors["sepoliaShapePatch"]),
        "reusedToken": _apply_patch(anvil, vectors["reusedTokenPatch"]),
        "anvilVerification": _read_fixture("manifest_synthetic_anvil_verification.json"),
        "release": _read_fixture("manifest_release_template.json"),
    }
    return bases, anvil


def _pinned_prior(anvil: dict[str, Any], _reused_manifest: dict[str, Any]) -> dict[str, PinnedPriorManifest]:
    prior_json = json.dumps(anvil, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {
        "0x" + "dd" * 32: PinnedPriorManifest.from_pinned_bytes(
            prior_json,
            # These values are fixed by the pinned test vector; they are not
            # read from the untrusted candidate's priorManifest object.
            expected_sha256="b08ac271a6f0aaae14925daa2b6630678e886be8b200257b2633d6c0e3df24e4",
            repository_commit="ab" * 20,
        )
    }


_MANIFEST_VECTORS = _read_fixture("manifest_negative.json")


@pytest.mark.parametrize("case", _MANIFEST_VECTORS["cases"], ids=lambda case: case["id"])
def test_application_validator_matches_all_pinned_manifest_cases(case: dict[str, Any]) -> None:
    bases, anvil = _vector_bases(_MANIFEST_VECTORS)
    base_document = _read_fixture(case["file"]) if case.get("file") else bases[case["base"]]
    document = _apply_patch(base_document, case.get("patch", []))
    purpose = ManifestPurpose(case["mode"])
    prior_manifests = _pinned_prior(anvil, document) if document.get("contracts", {}).get("ComputeToken", {}).get("reused") else {}
    expected = case.get("expect", [])

    if case["id"].startswith("O-"):
        result = load_and_validate_manifest_json(
            json.dumps(document), purpose=purpose, prior_manifests=prior_manifests
        )
        assert expected
        observation = _apply_patch(
            _MANIFEST_VECTORS["observation"], case.get("observationPatch", [])
        )
        with pytest.raises(ManifestValidationError) as raised:
            compare_synthetic_observation(result, observation)
        assert [raised.value.code] == expected
        assert result.readiness is not ReadinessDisposition.READY
        return

    if expected:
        with pytest.raises(ManifestValidationError) as raised:
            load_and_validate_manifest_json(
                json.dumps(document), purpose=purpose, prior_manifests=prior_manifests
            )
        assert [raised.value.code] == expected
        return

    result = load_and_validate_manifest_json(
        json.dumps(document), purpose=purpose, prior_manifests=prior_manifests
    )
    assert result.readiness is not ReadinessDisposition.READY
    if case.get("observationPatch") is not None:
        observation_base = (
            _MANIFEST_VECTORS["anvilVerificationObservation"]
            if case["base"] == "anvilVerification"
            else _MANIFEST_VECTORS["observation"]
        )
        compare_synthetic_observation(
            result,
            _apply_patch(observation_base, case["observationPatch"]),
        )


def test_cabi_snapshot_is_exact_and_abi_artifacts_match_their_pins() -> None:
    artifacts = load_cabi_artifacts()
    assert artifacts.source_revision == "1d7626a85dea9d1b3aaaedc4e71c2784588597fe"
    assert artifacts.source_tree == "fa76b94f3b450ea76b09ea2ac16ce5eaad88d8c2"
    assert artifacts.source_status == "PROPOSED_NOT_FROZEN"
    for name, abi in artifacts.abis.items():
        expected = artifacts.signatures["contracts"][name]["abiSha256"][2:]
        assert callable_abi_sha256(abi) == expected


_ABI_COMPARE_CASES = _read_fixture("abi_compare_cases.json")


@pytest.mark.parametrize("case", _ABI_COMPARE_CASES["cases"], ids=lambda case: case["id"])
def test_application_callable_abi_verifier_covers_all_six_cabi_cases(case: dict[str, Any]) -> None:
    baseline = [
        {
            "type": "function",
            "name": "valueOf",
            "inputs": [{"name": "id", "type": "bytes32"}],
            "outputs": [{"name": "value", "type": "uint256"}],
            "stateMutability": "view",
        }
    ]
    pinned_constructor = [
        {"type": item.rsplit(" ", 1)[0], "name": item.rsplit(" ", 1)[1]}
        for item in _ABI_COMPARE_CASES["pinnedConstructor"]
    ]
    candidate = copy.deepcopy(baseline)
    candidate.append({"type": "constructor", "inputs": copy.deepcopy(pinned_constructor)})

    if case["id"] == "C-02":
        candidate[1]["inputs"][1]["type"] = "uint128"
    elif case["id"] == "C-03":
        candidate[1]["inputs"][1], candidate[1]["inputs"][2] = candidate[1]["inputs"][2], candidate[1]["inputs"][1]
    elif case["id"] == "C-04":
        candidate.insert(0, {"type": "function", "name": "extra", "inputs": [], "outputs": [], "stateMutability": "nonpayable"})
    elif case["id"] == "C-05":
        candidate.append({"type": "receive", "stateMutability": "payable"})
    elif case["id"] == "C-06":
        candidate.append({"type": "fallback", "stateMutability": "nonpayable"})

    if case["expect"]:
        with pytest.raises(ManifestValidationError) as raised:
            validate_abi_candidate(
                candidate,
                expected_sha256=callable_abi_sha256(baseline),
                constructor=pinned_constructor,
            )
        assert [raised.value.code] == case["expect"]
    else:
        validate_abi_candidate(
            candidate,
            expected_sha256=callable_abi_sha256(baseline),
            constructor=pinned_constructor,
        )


def test_duplicate_json_members_and_non_json_numbers_are_rejected() -> None:
    with pytest.raises(ManifestValidationError, match="duplicate") as duplicate:
        load_and_validate_manifest_json('{"manifestVersion":1,"manifestVersion":1}', purpose=ManifestPurpose.FIXTURE)
    assert duplicate.value.code == "E_DUPLICATE_KEY"
    with pytest.raises(ManifestValidationError) as non_json:
        load_and_validate_manifest_json('{"value":NaN}', purpose=ManifestPurpose.FIXTURE)
    assert non_json.value.code == "E_INVALID_JSON"


def test_untrusted_prior_manifest_is_not_accepted_without_an_external_pin() -> None:
    anvil = _read_fixture("manifest_fixture_anvil.json")
    vectors = _read_fixture("manifest_negative.json")
    reused = _apply_patch(anvil, vectors["reusedTokenPatch"])
    raw = json.dumps(reused)
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(raw, purpose=ManifestPurpose.FIXTURE)
    assert raised.value.code == "E_PRIOR_MANIFEST_MISSING"

    ref = reused["contracts"]["ComputeToken"]["priorManifest"]
    untrusted = copy.deepcopy(anvil)
    untrusted["config"]["token"]["name"] = "attacker supplied prior manifest"
    altered_bytes = json.dumps(untrusted, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ManifestValidationError) as mismatch:
        PinnedPriorManifest.from_pinned_bytes(
            altered_bytes,
            expected_sha256="b08ac271a6f0aaae14925daa2b6630678e886be8b200257b2633d6c0e3df24e4",
            repository_commit="ab" * 20,
        )
    assert mismatch.value.code == "E_PRIOR_MANIFEST_MISSING"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pendingDefaultAdmin", None),
        ("defaultAdminDelaySeconds", 1),
        ("pendingDefaultAdminDelay", None),
    ],
)
def test_current_governance_state_fields_are_rejected_from_constructor_args(
    field: str, value: Any
) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["contracts"]["ComputeToken"]["provenance"]["constructorArgs"][field] = value

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_GOVERNANCE_AS_CONSTRUCTOR"


def test_manifest_result_is_deeply_immutable_and_never_claims_readiness() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    result = load_and_validate_manifest_json(
        json.dumps(manifest), purpose=ManifestPurpose.FIXTURE
    )
    assert result.readiness is ReadinessDisposition.NEVER_READY
    with pytest.raises(TypeError):
        result.manifest["revision"] = 2  # type: ignore[index]
    with pytest.raises(TypeError):
        result.manifest["contracts"]["ComputeToken"]["address"] = "0x" + "12" * 20  # type: ignore[index]
    with pytest.raises((AttributeError, TypeError)):
        result.manifest["roles"].append({})  # type: ignore[attr-defined]


@pytest.mark.parametrize("amount", [0, -1, "0", "01", "+1", "1e3", 1.5])
def test_amounts_must_be_canonical_decimal_strings(amount: Any) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["config"]["faucet"]["claimAmountBaseUnits"] = amount
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)
    assert raised.value.code == "E_AMOUNT_NOT_CANONICAL"


def test_artifact_provenance_and_manifest_hashes_fail_closed() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["contracts"]["JobEscrow"]["provenance"]["build"]["abiSha256"] = "0x" + "00" * 32
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)
    assert raised.value.code == "E_ABI_HASH"

    missing = _read_fixture("manifest_fixture_anvil.json")
    del missing["contracts"]["ComputeToken"]["provenance"]
    with pytest.raises(ManifestValidationError) as missing_provenance:
        load_and_validate_manifest_json(json.dumps(missing), purpose=ManifestPurpose.FIXTURE)
    assert missing_provenance.value.code in {"E_MISSING_IMMUTABLE", "E_SCHEMA"}


def test_release_approval_strings_are_untrusted_and_offline_validation_is_not_readiness() -> None:
    release = _read_fixture("manifest_release_template.json")
    with pytest.raises(ManifestValidationError) as pending:
        load_and_validate_manifest_json(json.dumps(release), purpose=ManifestPurpose.RELEASE)
    assert pending.value.code == "E_PENDING_PARAMS"

    manifest = _read_fixture("manifest_synthetic_anvil_verification.json")
    manifest["manifestClass"] = "release"
    manifest["environment"] = "sepolia"
    manifest["chainId"] = 11155111
    manifest["approval"] = {"reference": "TV1 approved", "approvedAt": "2000-01-01T00:00:00Z"}
    with pytest.raises(ManifestValidationError) as approval:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.RELEASE)
    assert approval.value.code == "E_RELEASE_NOT_AUTHORIZED"


def test_synthetic_observation_comparison_never_confers_chain_verification() -> None:
    vectors = _read_fixture("manifest_negative.json")
    manifest = _read_fixture("manifest_synthetic_anvil_verification.json")
    result = load_and_validate_manifest_json(
        json.dumps(manifest), purpose=ManifestPurpose.ANVIL_VERIFICATION
    )
    assert result.readiness is ReadinessDisposition.REQUIRES_RPC_VERIFICATION
    compare_synthetic_observation(result, vectors["anvilVerificationObservation"])
    assert result.readiness is ReadinessDisposition.REQUIRES_RPC_VERIFICATION

