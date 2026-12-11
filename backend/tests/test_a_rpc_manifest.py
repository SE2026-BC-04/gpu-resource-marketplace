from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    ReadinessDisposition,
    PinnedPriorManifest,
    _git_blob_sha1 as application_git_blob_sha1,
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


def _git_blob_sha1(raw: bytes) -> str:
    normalized = raw.replace(b"\r\n", b"\n")
    return hashlib.sha1(
        b"blob " + str(len(normalized)).encode("ascii") + b"\0" + normalized
    ).hexdigest()


def test_manifest_vector_fixture_matches_the_exact_approved_cabi_blob() -> None:
    raw = (FIXTURES / "manifest_negative.json").read_bytes()
    assert _git_blob_sha1(raw) == "6cb87abf4e3c802bc663a0d57b28ee082f43e5fc"


def test_application_cabi_blob_pin_accepts_windows_checkout_line_endings() -> None:
    source_bytes = b'{"pinned":true}\n'
    windows_checkout_bytes = source_bytes.replace(b"\n", b"\r\n")

    assert application_git_blob_sha1(windows_checkout_bytes) == _git_blob_sha1(source_bytes)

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
    assert artifacts.source_revision == "7ab0304f6a5220ae604b264def977690a6985d7b"
    assert artifacts.source_tree == "cea55210a1f150bd2de454a5df34cce575aa9e04"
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


@pytest.mark.parametrize("amount", [0, -1, "01", "+1", "1e3", 1.5])
def test_amounts_must_be_canonical_decimal_strings(amount: Any) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["config"]["faucet"]["claimAmountBaseUnits"] = amount
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)
    assert raised.value.code == "E_AMOUNT_NOT_CANONICAL"


@pytest.mark.parametrize(
    ("field", "valid_token", "invalid_token", "expected_code"),
    [
        ("manifestVersion", '"manifestVersion":1', '"manifestVersion":1.0', "E_SCHEMA"),
        ("manifestVersion", '"manifestVersion":1', '"manifestVersion":1e0', "E_SCHEMA"),
        ("revision", '"revision":1', '"revision":1.0', "E_SCHEMA"),
        ("revision", '"revision":1', '"revision":1e0', "E_SCHEMA"),
        ("chainId", '"chainId":31337', '"chainId":31337.0', "E_CHAIN_NOT_ALLOWED"),
        ("chainId", '"chainId":31337', '"chainId":3.1337e4', "E_CHAIN_NOT_ALLOWED"),
        ("decimals", '"decimals":18', '"decimals":18.0', "E_SCHEMA"),
        ("decimals", '"decimals":18', '"decimals":1.8e1', "E_SCHEMA"),
    ],
)
def test_exact_integer_fields_reject_float_and_exponent_tokens(
    field: str, valid_token: str, invalid_token: str, expected_code: str
) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    raw = json.dumps(manifest, separators=(",", ":"))
    assert valid_token in raw, field
    raw = raw.replace(valid_token, invalid_token, 1)

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(raw, purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == expected_code


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("chainId", True, "E_CHAIN_NOT_ALLOWED"),
        ("manifestVersion", True, "E_SCHEMA"),
        ("revision", True, "E_SCHEMA"),
        ("decimals", True, "E_SCHEMA"),
    ],
)
def test_exact_integer_fields_reject_boolean_values(
    field: str, value: bool, expected_code: str
) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    if field == "decimals":
        manifest["config"]["token"][field] = value
    else:
        manifest[field] = value

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == expected_code


@pytest.mark.parametrize(
    ("field", "value", "expected_code"),
    [
        ("chainId", [], "E_CHAIN_NOT_ALLOWED"),
        ("chainId", {"unexpected": 1}, "E_CHAIN_NOT_ALLOWED"),
        ("manifestClass", [], "E_MANIFEST_CLASS"),
        ("manifestClass", {"unexpected": True}, "E_MANIFEST_CLASS"),
    ],
)
def test_unhashable_chain_and_manifest_class_are_rejected_stably(
    field: str, value: Any, expected_code: str
) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest[field] = value

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == expected_code


def test_invalid_utf8_is_normalized_at_the_public_validation_boundary() -> None:
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(b"\xff{\"manifestVersion\":1}", purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_INVALID_JSON"


def test_oversized_decimal_amount_is_rejected_before_integer_conversion() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["config"]["faucet"]["claimAmountBaseUnits"] = "9" * 5000

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_AMOUNT_UINT256_OVERFLOW"


def test_uint256_decimal_boundary_accepts_max_and_rejects_max_plus_one() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    maximum = str((1 << 256) - 1)
    manifest["config"]["token"]["supplyCapBaseUnits"] = maximum
    manifest["config"]["faucet"]["claimAmountBaseUnits"] = maximum
    manifest["config"]["faucet"]["dailyCapBaseUnits"] = maximum

    result = load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)
    assert result.readiness is ReadinessDisposition.NEVER_READY

    manifest["config"]["token"]["supplyCapBaseUnits"] = str((1 << 256))
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_AMOUNT_UINT256_OVERFLOW"


def test_latest_cabi_manifest_vector_revision_has_87_cases() -> None:
    cases = {case["id"]: case for case in _MANIFEST_VECTORS["cases"]}
    assert len(cases) == 87
    assert cases["P-08"]["expect"] == []
    assert cases["N-66"]["expect"] == ["E_AMOUNT_COHERENCE"]
    assert cases["N-67"]["expect"] == ["E_AMOUNT_COHERENCE"]
    assert cases["N-68"]["expect"] == ["E_FAUCET_ZERO"]
    assert cases["N-69"]["expect"] == ["E_FAUCET_ZERO"]


@pytest.mark.parametrize("field", ["claimAmountBaseUnits", "dailyCapBaseUnits"])
def test_zero_faucet_amount_uses_the_contract_error_code(field: str) -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["config"]["faucet"][field] = "0"

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_FAUCET_ZERO"


def test_claim_daily_and_supply_cap_may_be_equal() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    exact_cap = manifest["config"]["token"]["supplyCapBaseUnits"]
    manifest["config"]["faucet"]["claimAmountBaseUnits"] = exact_cap
    manifest["config"]["faucet"]["dailyCapBaseUnits"] = exact_cap

    result = load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert result.readiness is ReadinessDisposition.NEVER_READY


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


def test_outgoing_quote_signer_must_be_distinct_from_deployers() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["quoteSigners"]["outgoing"] = [
        {"address": "0x1212121212121212121212121212121212121212", "latestIssuedExpiresAt": 1}
    ]
    positive = load_and_validate_manifest_json(
        json.dumps(manifest), purpose=ManifestPurpose.FIXTURE
    )
    assert positive.readiness is ReadinessDisposition.NEVER_READY

    deployer_collision = copy.deepcopy(manifest)
    deployer_collision["quoteSigners"]["outgoing"][0]["address"] = (
        deployer_collision["contracts"]["ComputeToken"]["provenance"]["deployer"]["address"]
    )
    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(
            json.dumps(deployer_collision), purpose=ManifestPurpose.FIXTURE
        )
    assert raised.value.code == "E_DEPLOYER_HOLDS_ROLE"


def _valid_reused_candidate() -> tuple[dict[str, Any], dict[str, PinnedPriorManifest]]:
    vectors = _read_fixture("manifest_negative.json")
    bases, anvil = _vector_bases(vectors)
    reused = _apply_patch(bases["anvil"], vectors["reusedTokenPatch"])
    return reused, _pinned_prior(anvil, reused)


def test_reused_token_retains_its_original_deployment_identity() -> None:
    reused, prior = _valid_reused_candidate()
    result = load_and_validate_manifest_json(
        json.dumps(reused), purpose=ManifestPurpose.FIXTURE, prior_manifests=prior
    )
    original_id = result.manifest["contracts"]["ComputeToken"]["provenance"]["constructorArgs"]["deploymentId_"]
    assert original_id == result.manifest["previousDeploymentId"]
    assert original_id == result.manifest["contracts"]["ComputeToken"]["priorManifest"]["deploymentId"]
    assert original_id != result.manifest["deploymentId"]


def test_previous_deployment_id_must_not_equal_current_for_new_deployment() -> None:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    manifest["previousDeploymentId"] = manifest["deploymentId"]

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_DEPLOYMENT_ID"


def test_previous_deployment_id_must_not_equal_current_for_reused_token() -> None:
    reused, prior = _valid_reused_candidate()
    original_id = reused["previousDeploymentId"]
    reused["deploymentId"] = original_id
    reused["commitment"]["deploymentId"] = original_id
    for contract in ("GPURegistry", "JobEscrow", "ResultAnchor"):
        reused["contracts"][contract]["provenance"]["constructorArgs"]["deploymentId_"] = original_id

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(
            json.dumps(reused), purpose=ManifestPurpose.FIXTURE, prior_manifests=prior
        )

    assert raised.value.code == "E_DEPLOYMENT_ID"


def _manifest_with_pending_delay(new_delay_seconds: int, effect_schedule: int) -> dict[str, Any]:
    manifest = _read_fixture("manifest_fixture_anvil.json")
    state = manifest["contracts"]["ComputeToken"]["governanceState"]
    state["pendingDefaultAdminDelay"] = {
        "newDelaySeconds": new_delay_seconds,
        "effectSchedule": effect_schedule,
    }
    manifest["governanceChanges"] = [
        {
            "contract": "ComputeToken",
            "reference": "deterministic test fixture",
            "approvedAt": "2000-01-01T00:00:00Z",
            "resultingState": copy.deepcopy(state),
        }
    ]
    return manifest


@pytest.mark.parametrize(
    ("field", "other_field"),
    [("newDelaySeconds", "effectSchedule"), ("effectSchedule", "newDelaySeconds")],
)
def test_pending_admin_delay_uint48_maximum_is_accepted(field: str, other_field: str) -> None:
    maximum = (1 << 48) - 1
    values = {field: maximum, other_field: 1}
    manifest = _manifest_with_pending_delay(
        values["newDelaySeconds"], values["effectSchedule"]
    )

    result = load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert result.readiness is ReadinessDisposition.NEVER_READY


@pytest.mark.parametrize(
    ("field", "other_field"),
    [("newDelaySeconds", "effectSchedule"), ("effectSchedule", "newDelaySeconds")],
)
def test_pending_admin_delay_values_above_uint48_are_rejected(field: str, other_field: str) -> None:
    maximum = (1 << 48) - 1
    values = {field: maximum + 1, other_field: 1}
    manifest = _manifest_with_pending_delay(
        values["newDelaySeconds"], values["effectSchedule"]
    )

    with pytest.raises(ManifestValidationError) as raised:
        load_and_validate_manifest_json(json.dumps(manifest), purpose=ManifestPurpose.FIXTURE)

    assert raised.value.code == "E_UINT_RANGE"


def test_reused_token_observation_uses_original_identity_and_rejects_current_identity() -> None:
    vectors = _read_fixture("manifest_negative.json")
    reused, prior = _valid_reused_candidate()
    result = load_and_validate_manifest_json(
        json.dumps(reused), purpose=ManifestPurpose.FIXTURE, prior_manifests=prior
    )
    original_id = result.manifest["contracts"]["ComputeToken"]["provenance"]["constructorArgs"]["deploymentId_"]
    assert original_id != result.manifest["deploymentId"]

    observation = copy.deepcopy(vectors["observation"])
    for contract in ("GPURegistry", "JobEscrow", "ResultAnchor"):
        observation["getters"][contract]["deploymentId"] = result.manifest["deploymentId"]
    assert observation["getters"]["ComputeToken"]["deploymentId"] == original_id
    compare_synthetic_observation(result, observation)

    incorrect_observation = copy.deepcopy(observation)
    incorrect_observation["getters"]["ComputeToken"]["deploymentId"] = result.manifest["deploymentId"]
    with pytest.raises(ManifestValidationError) as raised:
        compare_synthetic_observation(result, incorrect_observation)
    assert raised.value.code == "E_OBSERVED_GETTER"
