from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import NotRequired, get_origin, get_type_hints

import pytest
from gpu_marketplace.common.phase2_runtime_config import (
    PARAMETER_CATALOG,
    Phase2RuntimeConfig,
    RuntimeManifestInput,
    RuntimeParameterErrorCode,
    RuntimeParameterInput,
    RuntimeParameterValidationError,
    RuntimeProfile,
    validate_phase2_runtime_config,
)
from gpu_marketplace.common.phase2_runtime_config import (
    __all__ as PUBLIC_API,
)

SOURCE_REVISION = "c64e8bf8a5df0630513932d56ca704e970bc142a"
_UNSET = object()
EXPECTED_PARAMETER_IDS = frozenset(
    {
        "manager.executor.max_workers",
        "manager.executor.max_pending",
        "manager.candidate.executor_id",
        "manager.deadline.executor_id",
        "manager.candidate.max_workers",
        "manager.candidate.reserved_workers",
        "manager.deadline.max_workers",
        "manager.deadline.reserved_workers",
        "manager.candidate.max_pending",
        "manager.deadline.max_pending",
        "postgres.manager.pool_size",
        "postgres.server.max_connections",
        "postgres.api.pool_size",
        "postgres.manager.max_overflow",
        "postgres.manager.pool_timeout_seconds",
        "postgres.lock_timeout_ms",
        "postgres.statement_timeout_ms",
        "postgres.retry_attempts",
        "postgres.retry_backoff_seconds",
        "manager.operation.observation_timeout_seconds",
        "manager.admission.wait_timeout_seconds",
        "finalization.candidate_page_size",
        "finalization.due_job_page_size",
        "finalization.verifier_retry_attempts",
        "finalization.verifier_retry_backoff_seconds",
        "scheduler.scan_limit",
        "outbox.batch_limit",
        "manager.drain_timeout_seconds",
        "manager.stall_threshold_seconds",
        "manager.startup.retry_attempts",
        "manager.startup.retry_window_seconds",
        "dependency.retry_spacing_seconds",
        "dependency.alert_after_seconds",
        "callback.raw_body_max_bytes",
        "callback.json_max_depth",
        "callback.request_max_bytes",
        "callback.response_max_bytes",
        "callback.max_attempts",
        "simulator.cache.max_entries",
        "simulator.cache.max_total_bytes",
        "simulator.cache.max_entry_bytes",
        "simulator.cache.ttl_seconds",
        "simulator.cache.evict_inflight",
        "simulator.producer_concurrency",
        "simulator.admission.max_outstanding",
        "simulator.callback.max_inflight",
        "simulator.admission.max_workers",
        "simulator.callback.queue_limit",
        "simulator.drain_timeout_seconds",
        "signer_proof.ttl_seconds",
        "signer_proof.nonce_lifetime_seconds",
        "signer_proof.http_timeout_seconds",
        "signer_proof.unavailable_retry_seconds",
        "signer_proof.concurrency_per_worker",
        "d19.repair_lease_seconds",
        "d19.repair_backoff_seconds",
        "d19.max_repairs",
        "gate_b.recovery_log.max_entries",
        "gate_b.recovery_log.max_bytes",
        "gate_b.recovery_log.evidence_ref_max_length",
        "gate_b.recovery.sla_duration",
    }
)


def _sample_value(parameter_id: str) -> int | float | bool | str:
    spec = PARAMETER_CATALOG[parameter_id]
    if spec.value_kind == "bool":
        return False
    if spec.value_kind == "text":
        return f"{parameter_id}-pool"
    minimum = spec.minimum or 0
    return minimum if spec.value_kind == "int" else float(minimum)


def _parameter(
    parameter_id: str,
    *,
    profile: RuntimeProfile = RuntimeProfile.TEST_PROFILE,
    value: object = _UNSET,
) -> dict[str, object]:
    spec = PARAMETER_CATALOG[parameter_id]
    parameter: dict[str, object] = {
        "value": _sample_value(parameter_id) if value is _UNSET else value,
        "unit": spec.unit,
        "owner": spec.owner,
        "status": profile.value,
        "source_ref": "TV1 A9 deterministic validation fixture",
    }
    if profile is RuntimeProfile.APPROVED_PRODUCTION:
        parameter.update(
            measurement_ref="measurement://test-fixture",
            tv1_approval_ref="decision://test-fixture",
            owner_ack_ref="ack://test-fixture",
        )
    return parameter


def _manifest(
    parameters: dict[str, dict[str, object]] | None = None,
    *,
    profile: RuntimeProfile = RuntimeProfile.TEST_PROFILE,
) -> dict[str, object]:
    return {
        "profile": profile.value,
        "source_revision": SOURCE_REVISION,
        "parameters": parameters
        or {"manager.executor.max_workers": _parameter("manager.executor.max_workers", profile=profile)},
    }


def _expect_error(
    manifest: object,
    code: RuntimeParameterErrorCode,
    path: str,
) -> RuntimeParameterValidationError:
    with pytest.raises(RuntimeParameterValidationError) as raised:
        validate_phase2_runtime_config(manifest)  # type: ignore[arg-type]
    assert raised.value.code is code
    assert raised.value.path == path
    return raised.value


def test_public_api_has_typed_manifest_input_and_immutable_result() -> None:
    hints = get_type_hints(validate_phase2_runtime_config)
    assert hints["values"] is RuntimeManifestInput
    assert hints["return"] is Phase2RuntimeConfig
    assert set(PUBLIC_API) == {
        "PARAMETER_CATALOG",
        "ParameterScalar",
        "ParameterSpec",
        "Phase2RuntimeConfig",
        "RuntimeManifestInput",
        "RuntimeParameter",
        "RuntimeParameterErrorCode",
        "RuntimeParameterInput",
        "RuntimeParameterValidationError",
        "RuntimeProfile",
        "validate_phase2_runtime_config",
    }
    assert RuntimeManifestInput.__required_keys__ == {
        "profile",
        "source_revision",
        "parameters",
    }
    assert set(get_type_hints(RuntimeParameterInput, include_extras=True)) == {
        "value",
        "unit",
        "owner",
        "status",
        "source_ref",
        "measurement_ref",
        "tv1_approval_ref",
        "owner_ack_ref",
    }
    parameter_hints = get_type_hints(RuntimeParameterInput, include_extras=True)
    assert all(
        get_origin(parameter_hints[key]) is NotRequired
        for key in ("measurement_ref", "tv1_approval_ref", "owner_ack_ref")
    )
    result = validate_phase2_runtime_config(_manifest())  # type: ignore[arg-type]
    assert result.profile is RuntimeProfile.TEST_PROFILE
    with pytest.raises(TypeError):
        result.parameters["other"] = result.parameters["manager.executor.max_workers"]  # type: ignore[index]


def test_catalog_matches_the_normative_61_parameter_crosswalk() -> None:
    assert len(PARAMETER_CATALOG) == 61
    assert frozenset(PARAMETER_CATALOG) == EXPECTED_PARAMETER_IDS
    assert all(spec.unit and spec.owner and spec.source_ids for spec in PARAMETER_CATALOG.values())
    assert all(len(spec.source_ids) == len(set(spec.source_ids)) for spec in PARAMETER_CATALOG.values())
    unresolved = {
        parameter_id
        for parameter_id, spec in PARAMETER_CATALOG.items()
        if not spec.production_unit_resolved
    }
    assert unresolved == {
        "gate_b.recovery_log.evidence_ref_max_length",
        "gate_b.recovery.sla_duration",
    }
    assert {field.name for field in fields(next(iter(PARAMETER_CATALOG.values())))} == {
        "unit",
        "owner",
        "source_ids",
        "value_kind",
        "minimum",
        "production_unit_resolved",
    }


@pytest.mark.parametrize("parameter_id", sorted(EXPECTED_PARAMETER_IDS))
def test_each_catalog_parameter_accepts_an_explicit_minimum_sample(parameter_id: str) -> None:
    config = validate_phase2_runtime_config(
        _manifest({parameter_id: _parameter(parameter_id)})  # type: ignore[arg-type]
    )
    assert config.parameters[parameter_id].parameter_id == parameter_id


@pytest.mark.parametrize(
    "manifest, path",
    [
        ({"profile": "TEST_PROFILE", "source_revision": SOURCE_REVISION}, "$"),
        (
            {
                "profile": "TEST_PROFILE",
                "source_revision": SOURCE_REVISION,
                "parameters": {"manager.executor.max_workers": {}},
                "debug": True,
            },
            "$",
        ),
    ],
)
def test_missing_or_unknown_root_fields_fail_closed(manifest: object, path: str) -> None:
    _expect_error(manifest, RuntimeParameterErrorCode.INVALID_MANIFEST_SHAPE, path)


@pytest.mark.parametrize("profile", ["unknown", None, 17])
def test_unknown_profile_is_rejected(profile: object) -> None:
    manifest = _manifest()
    manifest["profile"] = profile
    _expect_error(manifest, RuntimeParameterErrorCode.UNSUPPORTED_PROFILE, "$.profile")


@pytest.mark.parametrize("revision", ["c64e8bf", "C64E8BF8A5DF0630513932D56CA704E970BC142A", "x" * 40, None])
def test_source_revision_must_be_full_lowercase_git_sha(revision: object) -> None:
    manifest = _manifest()
    manifest["source_revision"] = revision
    _expect_error(
        manifest,
        RuntimeParameterErrorCode.INVALID_SOURCE_REVISION,
        "$.source_revision",
    )


@pytest.mark.parametrize("parameters", [{}, None, []])
def test_parameter_collection_must_be_a_non_empty_mapping(parameters: object) -> None:
    manifest = _manifest()
    manifest["parameters"] = parameters
    _expect_error(manifest, RuntimeParameterErrorCode.INVALID_PARAMETERS, "$.parameters")


def test_unknown_parameter_id_is_rejected_without_echoing_input() -> None:
    secret_like_id = "unknown-parameter-value-do-not-echo"
    error = _expect_error(
        _manifest({secret_like_id: {}}),
        RuntimeParameterErrorCode.UNKNOWN_PARAMETER,
        "$.parameters",
    )
    assert secret_like_id not in str(error)


@pytest.mark.parametrize("missing", ["value", "unit", "owner", "status", "source_ref"])
def test_required_parameter_metadata_cannot_be_omitted(missing: str) -> None:
    parameter = _parameter("manager.executor.max_workers")
    del parameter[missing]
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.MISSING_PARAMETER_FIELDS,
        "$.parameters.manager.executor.max_workers",
    )


def test_unknown_parameter_metadata_is_rejected() -> None:
    parameter = _parameter("manager.executor.max_workers")
    parameter["fallback"] = 8
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.UNKNOWN_PARAMETER_FIELDS,
        "$.parameters.manager.executor.max_workers",
    )


def test_provenance_references_must_be_non_empty() -> None:
    parameter = _parameter("manager.executor.max_workers")
    parameter["source_ref"] = "   "
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.INVALID_METADATA,
        "$.parameters.manager.executor.max_workers.source_ref",
    )


@pytest.mark.parametrize(
    "evidence_field",
    ["measurement_ref", "tv1_approval_ref", "owner_ack_ref"],
)
def test_optional_evidence_if_supplied_must_be_non_empty(evidence_field: str) -> None:
    parameter = _parameter("manager.executor.max_workers")
    parameter[evidence_field] = " "
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.INVALID_METADATA,
        f"$.parameters.manager.executor.max_workers.{evidence_field}",
    )


@pytest.mark.parametrize("status", ["UNKNOWN", None])
def test_unknown_parameter_status_is_rejected(status: object) -> None:
    parameter = _parameter("manager.executor.max_workers")
    parameter["status"] = status
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.UNSUPPORTED_STATUS,
        "$.parameters.manager.executor.max_workers.status",
    )


@pytest.mark.parametrize(
    "manifest_profile, parameter_profile",
    [
        (RuntimeProfile.TEST_PROFILE, RuntimeProfile.BENCHMARK_CANDIDATE),
        (RuntimeProfile.BENCHMARK_CANDIDATE, RuntimeProfile.TEST_PROFILE),
        (RuntimeProfile.APPROVED_PRODUCTION, RuntimeProfile.TEST_PROFILE),
    ],
)
def test_profiles_cannot_be_mixed_or_promoted_by_status_mismatch(
    manifest_profile: RuntimeProfile,
    parameter_profile: RuntimeProfile,
) -> None:
    if manifest_profile is RuntimeProfile.APPROVED_PRODUCTION:
        parameters = {
            parameter_id: _parameter(parameter_id, profile=parameter_profile)
            for parameter_id in PARAMETER_CATALOG
        }
    else:
        parameters = {
            "manager.executor.max_workers": _parameter(
                "manager.executor.max_workers",
                profile=parameter_profile,
            )
        }
    _expect_error(
        _manifest(parameters, profile=manifest_profile),
        RuntimeParameterErrorCode.PROFILE_MISMATCH,
        "$.parameters.manager.executor.max_workers.status",
    )


@pytest.mark.parametrize("metadata", [("unit", "milliseconds"), ("owner", "TV2")])
def test_catalog_owner_and_unit_are_authoritative(metadata: tuple[str, str]) -> None:
    parameter = _parameter("manager.executor.max_workers")
    parameter[metadata[0]] = metadata[1]
    _expect_error(
        _manifest({"manager.executor.max_workers": parameter}),
        RuntimeParameterErrorCode.METADATA_MISMATCH,
        "$.parameters.manager.executor.max_workers",
    )


@pytest.mark.parametrize(
    "parameter_id, value",
    [
        ("manager.executor.max_workers", True),
        ("manager.executor.max_workers", 1.0),
        ("postgres.manager.pool_timeout_seconds", "0.5"),
        ("manager.candidate.executor_id", "   "),
        ("simulator.cache.evict_inflight", 0),
        ("manager.executor.max_workers", None),
    ],
)
def test_invalid_types_and_empty_text_are_rejected(parameter_id: str, value: object) -> None:
    code = (
        RuntimeParameterErrorCode.INVALID_METADATA
        if parameter_id.endswith("executor_id") and value == "   "
        else RuntimeParameterErrorCode.INVALID_VALUE_TYPE
    )
    _expect_error(
        _manifest({parameter_id: _parameter(parameter_id, value=value)}),  # type: ignore[arg-type]
        code,
        f"$.parameters.{parameter_id}.value",
    )


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), float("-inf"), 10**10000],
    ids=["nan", "positive-infinity", "negative-infinity", "unrepresentable-integer"],
)
def test_non_finite_or_unrepresentable_number_is_rejected(value: object) -> None:
    _expect_error(
        _manifest(
            {
                "postgres.manager.pool_timeout_seconds": _parameter(
                    "postgres.manager.pool_timeout_seconds",
                    value=value,
                )
            }
        ),
        RuntimeParameterErrorCode.NON_FINITE_VALUE,
        "$.parameters.postgres.manager.pool_timeout_seconds.value",
    )


def test_numeric_below_minimum_is_rejected_and_value_is_not_leaked() -> None:
    sentinel = -123456789
    error = _expect_error(
        _manifest(
            {
                "manager.executor.max_workers": _parameter(
                    "manager.executor.max_workers",
                    value=sentinel,
                )
            }
        ),
        RuntimeParameterErrorCode.BELOW_MINIMUM,
        "$.parameters.manager.executor.max_workers.value",
    )
    assert str(sentinel) not in str(error)


@pytest.mark.parametrize(
    "parameter_id, value",
    [
        ("postgres.lock_timeout_ms", 1000),
        ("manager.candidate.executor_id", "same-pool"),
        ("manager.candidate.max_workers", 1),
        ("simulator.cache.evict_inflight", True),
    ],
)
def test_cross_parameter_invariants_fail_closed(parameter_id: str, value: object) -> None:
    parameters = {
        parameter_id: _parameter(parameter_id, value=value),  # type: ignore[arg-type]
    }
    if parameter_id == "postgres.lock_timeout_ms":
        parameters["postgres.statement_timeout_ms"] = _parameter(
            "postgres.statement_timeout_ms", value=1000
        )
    elif parameter_id == "manager.candidate.executor_id":
        parameters["manager.deadline.executor_id"] = _parameter(
            "manager.deadline.executor_id", value="same-pool"
        )
    elif parameter_id == "manager.candidate.max_workers":
        parameters["manager.candidate.reserved_workers"] = _parameter(
            "manager.candidate.reserved_workers", value=2
        )
    _expect_error(
        _manifest(parameters),
        RuntimeParameterErrorCode.CROSS_PARAMETER_CONSTRAINT,
        "$.parameters"
        if parameter_id != "simulator.cache.evict_inflight"
        else "$.parameters.simulator.cache.evict_inflight",
    )


@pytest.mark.parametrize(
    "profile, filename",
    [
        (RuntimeProfile.TEST_PROFILE, "test_profile.example.json"),
        (RuntimeProfile.BENCHMARK_CANDIDATE, "benchmark_candidate.example.json"),
    ],
)
def test_checked_in_handoff_manifests_validate_as_non_production_profiles(
    profile: RuntimeProfile,
    filename: str,
) -> None:
    repository_root = Path(__file__).parents[2]
    manifest = json.loads(
        (repository_root / "docs/development/handoffs/phase2/manifests" / filename).read_text(
            encoding="utf-8"
        )
    )
    validated = validate_phase2_runtime_config(manifest)
    assert validated.profile is profile
    assert validated.parameters


def test_production_requires_complete_parameter_coverage() -> None:
    _expect_error(
        _manifest(profile=RuntimeProfile.APPROVED_PRODUCTION),
        RuntimeParameterErrorCode.MISSING_PRODUCTION_PARAMETERS,
        "$.parameters",
    )


@pytest.mark.parametrize(
    "evidence_field",
    ["measurement_ref", "tv1_approval_ref", "owner_ack_ref"],
)
def test_production_requires_each_kind_of_approval_evidence(evidence_field: str) -> None:
    parameters = {
        parameter_id: _parameter(parameter_id, profile=RuntimeProfile.APPROVED_PRODUCTION)
        for parameter_id in PARAMETER_CATALOG
    }
    del parameters["manager.executor.max_workers"][evidence_field]
    error = _expect_error(
        _manifest(parameters, profile=RuntimeProfile.APPROVED_PRODUCTION),
        RuntimeParameterErrorCode.MISSING_PRODUCTION_EVIDENCE,
        f"$.parameters.manager.executor.max_workers.{evidence_field}",
    )
    assert "test-fixture" not in str(error)


def test_complete_production_manifest_stays_blocked_by_unresolved_gate_b_units() -> None:
    parameters = {
        parameter_id: _parameter(parameter_id, profile=RuntimeProfile.APPROVED_PRODUCTION)
        for parameter_id in PARAMETER_CATALOG
    }
    _expect_error(
        _manifest(parameters, profile=RuntimeProfile.APPROVED_PRODUCTION),
        RuntimeParameterErrorCode.UNRESOLVED_PRODUCTION_UNITS,
        "$.parameters",
    )


def test_production_manifest_cannot_consume_test_profile_entries() -> None:
    parameters = {
        parameter_id: _parameter(parameter_id, profile=RuntimeProfile.TEST_PROFILE)
        for parameter_id in PARAMETER_CATALOG
    }
    _expect_error(
        _manifest(parameters, profile=RuntimeProfile.APPROVED_PRODUCTION),
        RuntimeParameterErrorCode.PROFILE_MISMATCH,
        "$.parameters.manager.executor.max_workers.status",
    )
