"""Explicit Phase 2 runtime-parameter manifest validation.

This is a preparation gate, not a runtime loader. It reads no environment,
opens no services, and is not imported by Manager, API, PostgreSQL, or
Simulator composition. Every supplied value must be explicit. In particular,
an ``APPROVED_PRODUCTION`` manifest is refused until it covers the complete
catalog and carries source, measurement, TV1 approval, and owner-ack evidence
for every parameter.

Credentials, DSNs, and process-specific service settings are deliberately not
part of this cross-process capacity manifest.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import NotRequired, TypeAlias, TypedDict


class RuntimeProfile(StrEnum):
    TEST_PROFILE = "TEST_PROFILE"
    BENCHMARK_CANDIDATE = "BENCHMARK_CANDIDATE"
    APPROVED_PRODUCTION = "APPROVED_PRODUCTION"


ParameterScalar: TypeAlias = int | float | bool | str


class RuntimeParameterInput(TypedDict):
    value: ParameterScalar
    unit: str
    owner: str
    status: RuntimeProfile | str
    source_ref: str
    measurement_ref: NotRequired[str]
    tv1_approval_ref: NotRequired[str]
    owner_ack_ref: NotRequired[str]


class RuntimeManifestInput(TypedDict):
    profile: RuntimeProfile | str
    source_revision: str
    parameters: Mapping[str, RuntimeParameterInput]


class RuntimeParameterErrorCode(StrEnum):
    INVALID_MANIFEST_SHAPE = "invalid_manifest_shape"
    UNSUPPORTED_PROFILE = "unsupported_profile"
    INVALID_SOURCE_REVISION = "invalid_source_revision"
    INVALID_PARAMETERS = "invalid_parameters"
    UNKNOWN_PARAMETER = "unknown_parameter"
    MISSING_PRODUCTION_PARAMETERS = "missing_production_parameters"
    UNRESOLVED_PRODUCTION_UNITS = "unresolved_production_units"
    MISSING_PARAMETER_FIELDS = "missing_parameter_fields"
    UNKNOWN_PARAMETER_FIELDS = "unknown_parameter_fields"
    UNSUPPORTED_STATUS = "unsupported_status"
    PROFILE_MISMATCH = "profile_mismatch"
    INVALID_METADATA = "invalid_metadata"
    METADATA_MISMATCH = "metadata_mismatch"
    INVALID_VALUE_TYPE = "invalid_value_type"
    NON_FINITE_VALUE = "non_finite_value"
    BELOW_MINIMUM = "below_minimum"
    MISSING_PRODUCTION_EVIDENCE = "missing_production_evidence"
    CROSS_PARAMETER_CONSTRAINT = "cross_parameter_constraint"


class RuntimeParameterValidationError(ValueError):
    """A safe, value-free validation failure with a stable code and input path."""

    def __init__(
        self,
        code: RuntimeParameterErrorCode,
        message: str,
        *,
        path: str,
    ) -> None:
        self.code = code
        self.path = path
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    unit: str
    owner: str
    source_ids: tuple[str, ...]
    value_kind: str
    minimum: int | float | None
    production_unit_resolved: bool = True


# This registry contains metadata only: no values or production defaults.
PARAMETER_CATALOG: Mapping[str, ParameterSpec] = MappingProxyType({
    "manager.executor.max_workers": ParameterSpec(
        "workers",
        "TV1",
        ("P2A-IF-05", "B-IF-09"),
        "int",
        1,
    ),
    "manager.executor.max_pending": ParameterSpec(
        "operations",
        "TV1",
        ("P2A-IF-05", "B-IF-09"),
        "int",
        0,
    ),
    "manager.candidate.executor_id": ParameterSpec(
        "pool-id",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "text",
        None,
    ),
    "manager.deadline.executor_id": ParameterSpec(
        "pool-id",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "text",
        None,
    ),
    "manager.candidate.max_workers": ParameterSpec(
        "workers",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        1,
    ),
    "manager.candidate.reserved_workers": ParameterSpec(
        "workers",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        1,
    ),
    "manager.deadline.max_workers": ParameterSpec(
        "workers",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        1,
    ),
    "manager.deadline.reserved_workers": ParameterSpec(
        "workers",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        1,
    ),
    "manager.candidate.max_pending": ParameterSpec(
        "operations",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        0,
    ),
    "manager.deadline.max_pending": ParameterSpec(
        "operations",
        "TV1",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "int",
        0,
    ),
    "postgres.manager.pool_size": ParameterSpec(
        "connections",
        "TV1+TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        1,
    ),
    "postgres.server.max_connections": ParameterSpec(
        "connections",
        "TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        1,
    ),
    "postgres.api.pool_size": ParameterSpec(
        "connections",
        "TV1+TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        1,
    ),
    "postgres.manager.max_overflow": ParameterSpec(
        "connections",
        "TV1+TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        0,
    ),
    "postgres.manager.pool_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "number",
        0,
    ),
    "postgres.lock_timeout_ms": ParameterSpec(
        "milliseconds",
        "TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        1,
    ),
    "postgres.statement_timeout_ms": ParameterSpec(
        "milliseconds",
        "TV2",
        ("P2B-DRT-14", "B-IF-09"),
        "int",
        1,
    ),
    "postgres.retry_attempts": ParameterSpec(
        "attempts",
        "TV2",
        ("P2B-UOW-04", "RUNTIME_BUDGET.md"),
        "int",
        0,
    ),
    "postgres.retry_backoff_seconds": ParameterSpec(
        "seconds",
        "TV2",
        ("P2B-UOW-04", "RUNTIME_BUDGET.md"),
        "number",
        0,
    ),
    "manager.operation.observation_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV4",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "number",
        0,
    ),
    "manager.admission.wait_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV4",
        ("B-IF-07A", "P2B-DRT-45..49"),
        "number",
        0,
    ),
    "finalization.candidate_page_size": ParameterSpec(
        "rows",
        "TV1+TV2+TV3+TV5",
        ("B-IF-05", "B-IF-07A", "P2B-DRT-06"),
        "int",
        1,
    ),
    "finalization.due_job_page_size": ParameterSpec(
        "rows",
        "TV1+TV2+TV3+TV5",
        ("B-IF-05", "B-IF-07A", "P2B-DRT-45..49"),
        "int",
        1,
    ),
    "finalization.verifier_retry_attempts": ParameterSpec(
        "attempts",
        "TV1+TV3",
        ("P2C-DRT-25", "C-FINAL-03"),
        "int",
        0,
    ),
    "finalization.verifier_retry_backoff_seconds": ParameterSpec(
        "seconds",
        "TV1+TV3",
        ("P2C-DRT-25", "C-FINAL-03"),
        "number",
        0,
    ),
    "scheduler.scan_limit": ParameterSpec(
        "rows",
        "TV1+TV2+TV4",
        ("P2D-TX-03", "D-IF-04"),
        "int",
        1,
    ),
    "outbox.batch_limit": ParameterSpec(
        "rows",
        "TV1",
        ("P2B-DRT-08", "RUNTIME_BUDGET.md"),
        "int",
        1,
    ),
    "manager.drain_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1",
        ("P2A-OPEN-04", "P2A-IF-05"),
        "number",
        0,
    ),
    "manager.stall_threshold_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2",
        ("P2A-IF-06",),
        "number",
        0,
    ),
    "manager.startup.retry_attempts": ParameterSpec(
        "attempts",
        "TV1+TV2+TV3",
        ("P2A-IF-09", "P2A-OPEN-06"),
        "int",
        1,
    ),
    "manager.startup.retry_window_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV3",
        ("P2A-IF-09", "P2A-OPEN-06"),
        "number",
        0,
    ),
    "dependency.retry_spacing_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV3",
        ("P2C-7.9-R1/R3",),
        "number",
        0,
    ),
    "dependency.alert_after_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV3",
        ("P2C-7.9-R1/R3",),
        "number",
        0,
    ),
    "callback.raw_body_max_bytes": ParameterSpec(
        "bytes",
        "TV1+TV3+TV5",
        ("E-IF-06", "P2C-DRT-19", "D-07"),
        "int",
        1,
    ),
    "callback.json_max_depth": ParameterSpec(
        "levels",
        "TV1+TV3+TV5",
        ("E-IF-06", "P2C-DRT-19", "D-07"),
        "int",
        1,
    ),
    "callback.request_max_bytes": ParameterSpec(
        "bytes",
        "TV1+TV3+TV5",
        ("E-IF-06", "E-IF-03"),
        "int",
        1,
    ),
    "callback.response_max_bytes": ParameterSpec(
        "bytes",
        "TV1+TV3+TV5",
        ("E-IF-06", "E-IF-03"),
        "int",
        1,
    ),
    "callback.max_attempts": ParameterSpec(
        "attempts",
        "TV1+TV3+TV5",
        ("E-IF-06", "E-IF-03"),
        "int",
        1,
    ),
    "simulator.cache.max_entries": ParameterSpec(
        "entries",
        "TV1+TV5",
        ("E-IF-03", "P2E-OPEN-01"),
        "int",
        1,
    ),
    "simulator.cache.max_total_bytes": ParameterSpec(
        "bytes",
        "TV1+TV5",
        ("E-IF-03", "P2E-OPEN-01"),
        "int",
        1,
    ),
    "simulator.cache.max_entry_bytes": ParameterSpec(
        "bytes",
        "TV1+TV5",
        ("E-IF-03", "P2E-OPEN-01"),
        "int",
        1,
    ),
    "simulator.cache.ttl_seconds": ParameterSpec(
        "seconds",
        "TV1+TV5",
        ("E-IF-03", "P2E-OPEN-01"),
        "number",
        0,
    ),
    "simulator.cache.evict_inflight": ParameterSpec(
        "boolean",
        "TV1+TV5",
        ("E-IF-03", "P2E-OPEN-01"),
        "bool",
        None,
    ),
    "simulator.producer_concurrency": ParameterSpec(
        "operations",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "int",
        1,
    ),
    "simulator.admission.max_outstanding": ParameterSpec(
        "operations",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "int",
        1,
    ),
    "simulator.callback.max_inflight": ParameterSpec(
        "operations",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "int",
        1,
    ),
    "simulator.admission.max_workers": ParameterSpec(
        "workers",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "int",
        1,
    ),
    "simulator.callback.queue_limit": ParameterSpec(
        "operations",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "int",
        0,
    ),
    "simulator.drain_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1+TV5",
        ("E-IF-03", "P2E-DRT-01..04"),
        "number",
        0,
    ),
    "signer_proof.ttl_seconds": ParameterSpec(
        "seconds",
        "TV1+TV3+TV5",
        ("G1", "C-IF-07/08", "D-IF-07"),
        "number",
        0,
    ),
    "signer_proof.nonce_lifetime_seconds": ParameterSpec(
        "seconds",
        "TV1+TV3+TV5",
        ("G1", "C-IF-07/08", "D-IF-07"),
        "number",
        0,
    ),
    "signer_proof.http_timeout_seconds": ParameterSpec(
        "seconds",
        "TV1+TV3+TV5",
        ("G1", "C-IF-07/08", "D-IF-07"),
        "number",
        0,
    ),
    "signer_proof.unavailable_retry_seconds": ParameterSpec(
        "seconds",
        "TV1+TV3+TV5",
        ("G1", "C-IF-07/08", "D-IF-07"),
        "number",
        0,
    ),
    "signer_proof.concurrency_per_worker": ParameterSpec(
        "calls",
        "TV1+TV3+TV5",
        ("G1", "C-IF-07/08", "D-IF-07"),
        "int",
        1,
    ),
    "d19.repair_lease_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV5",
        ("D-19/B-IF-06R", "P2B-DRT-30..36"),
        "number",
        0,
    ),
    "d19.repair_backoff_seconds": ParameterSpec(
        "seconds",
        "TV1+TV2+TV5",
        ("D-19/B-IF-06R", "P2B-DRT-30..36"),
        "number",
        0,
    ),
    "d19.max_repairs": ParameterSpec(
        "attempts",
        "TV1+TV2+TV5",
        ("D-19/B-IF-06R", "P2B-DRT-30..36"),
        "int",
        0,
    ),
    "gate_b.recovery_log.max_entries": ParameterSpec(
        "entries",
        "TV1+TV2+TV5",
        ("Gate B B3", "DEC-P2B-GATE-B-MVP-ACCEPT-04"),
        "int",
        1,
    ),
    "gate_b.recovery_log.max_bytes": ParameterSpec(
        "bytes",
        "TV1+TV2+TV5",
        ("Gate B B3", "DEC-P2B-GATE-B-MVP-ACCEPT-04"),
        "int",
        1,
    ),
    "gate_b.recovery_log.evidence_ref_max_length": ParameterSpec(
        "characters-or-bytes-pending",
        "TV1+TV2+TV5",
        ("Gate B B3", "DEC-P2B-GATE-B-MVP-ACCEPT-04"),
        "int",
        1,
        False,
    ),
    "gate_b.recovery.sla_duration": ParameterSpec(
        "hours-or-days-pending",
        "TV1+TV2+TV5",
        ("Gate B B3", "DEC-P2B-GATE-B-MVP-ACCEPT-04"),
        "number",
        0,
        False,
    ),
})

@dataclass(frozen=True, slots=True)
class RuntimeParameter:
    parameter_id: str
    value: ParameterScalar
    unit: str
    owner: str
    status: RuntimeProfile
    source_ref: str
    measurement_ref: str | None = None
    tv1_approval_ref: str | None = None
    owner_ack_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Phase2RuntimeConfig:
    """Validated manifest; it is intentionally not a process settings object."""

    profile: RuntimeProfile
    source_revision: str
    parameters: Mapping[str, RuntimeParameter]

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ROOT_KEYS = frozenset({"profile", "source_revision", "parameters"})
_PARAMETER_KEYS = frozenset(
    {
        "value",
        "unit",
        "owner",
        "status",
        "source_ref",
        "measurement_ref",
        "tv1_approval_ref",
        "owner_ack_ref",
    }
)


def _non_empty_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.INVALID_METADATA,
            f"{label} must be non-empty text",
            path=label,
        )
    return value


def _validate_value(parameter_id: str, value: object, spec: ParameterSpec) -> ParameterScalar:
    path = f"$.parameters.{parameter_id}.value"
    if spec.value_kind == "bool":
        if type(value) is not bool:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.INVALID_VALUE_TYPE,
                f"{parameter_id} must be boolean",
                path=path,
            )
        return value
    if spec.value_kind == "text":
        return _non_empty_text(value, path)
    if spec.value_kind == "int":
        if type(value) is not int:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.INVALID_VALUE_TYPE,
                f"{parameter_id} must be an integer",
                path=path,
            )
        numeric_value: int | float = value
    else:
        if type(value) not in (int, float):
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.INVALID_VALUE_TYPE,
                f"{parameter_id} must be a finite number",
                path=path,
            )
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.NON_FINITE_VALUE,
                f"{parameter_id} must be a finite number",
                path=path,
            )
        numeric_value = value
    if spec.minimum is not None and numeric_value < spec.minimum:
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.BELOW_MINIMUM,
            f"{parameter_id} is below its permitted minimum",
            path=path,
        )
    return value


def validate_phase2_runtime_config(values: RuntimeManifestInput) -> Phase2RuntimeConfig:
    """Validate an explicit manifest; this never creates process settings.

    TEST_PROFILE and BENCHMARK_CANDIDATE may be partial. Production requires
    complete values plus evidence; it remains refused while normative units
    are unresolved. No profile can be consumed as runtime configuration by
    this module.
    """

    if not isinstance(values, Mapping) or set(values) != _ROOT_KEYS:
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.INVALID_MANIFEST_SHAPE,
            "manifest has missing or unsupported top-level fields",
            path="$",
        )
    try:
        profile = RuntimeProfile(values["profile"])
    except (TypeError, ValueError):
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.UNSUPPORTED_PROFILE,
            "profile is unsupported",
            path="$.profile",
        ) from None
    source_revision = values["source_revision"]
    if not isinstance(source_revision, str) or _SHA_RE.fullmatch(source_revision) is None:
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.INVALID_SOURCE_REVISION,
            "source_revision must be a full lowercase commit SHA",
            path="$.source_revision",
        )
    raw_parameters = values["parameters"]
    if not isinstance(raw_parameters, Mapping) or not raw_parameters:
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.INVALID_PARAMETERS,
            "parameters must be a non-empty mapping",
            path="$.parameters",
        )

    if set(raw_parameters) - PARAMETER_CATALOG.keys():
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.UNKNOWN_PARAMETER,
            "manifest contains unsupported parameter IDs",
            path="$.parameters",
        )
    if profile is RuntimeProfile.APPROVED_PRODUCTION:
        missing = PARAMETER_CATALOG.keys() - raw_parameters.keys()
        if missing:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.MISSING_PRODUCTION_PARAMETERS,
                "production manifest is missing required parameters",
                path="$.parameters",
            )

    parameters: dict[str, RuntimeParameter] = {}
    for parameter_id, raw in raw_parameters.items():
        spec = PARAMETER_CATALOG[parameter_id]
        path = f"$.parameters.{parameter_id}"
        required_fields = {"value", "unit", "owner", "status", "source_ref"}
        if not isinstance(raw, Mapping) or not required_fields.issubset(raw):
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.MISSING_PARAMETER_FIELDS,
                f"{parameter_id} is missing explicit value metadata",
                path=path,
            )
        if set(raw) - _PARAMETER_KEYS:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.UNKNOWN_PARAMETER_FIELDS,
                f"{parameter_id} contains unsupported metadata",
                path=path,
            )
        try:
            status = RuntimeProfile(raw["status"])
        except (TypeError, ValueError):
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.UNSUPPORTED_STATUS,
                f"{parameter_id} has an unsupported status",
                path=f"{path}.status",
            ) from None
        if status is not profile:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.PROFILE_MISMATCH,
                "parameter status must match the manifest profile",
                path=f"{path}.status",
            )
        unit = _non_empty_text(raw["unit"], f"{path}.unit")
        owner = _non_empty_text(raw["owner"], f"{path}.owner")
        source_ref = _non_empty_text(raw["source_ref"], f"{path}.source_ref")
        if unit != spec.unit or owner != spec.owner:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.METADATA_MISMATCH,
                f"{parameter_id} has an incompatible unit or owner",
                path=path,
            )
        value = _validate_value(parameter_id, raw["value"], spec)
        evidence_values = {
            "measurement_ref": raw.get("measurement_ref"),
            "tv1_approval_ref": raw.get("tv1_approval_ref"),
            "owner_ack_ref": raw.get("owner_ack_ref"),
        }
        for label, evidence in evidence_values.items():
            if profile is RuntimeProfile.APPROVED_PRODUCTION and evidence is None:
                raise RuntimeParameterValidationError(
                    RuntimeParameterErrorCode.MISSING_PRODUCTION_EVIDENCE,
                    f"{parameter_id} is missing required approval evidence",
                    path=f"{path}.{label}",
                )
            if evidence is not None:
                _non_empty_text(evidence, f"{path}.{label}")
        parameters[parameter_id] = RuntimeParameter(
            parameter_id=parameter_id,
            value=value,
            unit=unit,
            owner=owner,
            status=status,
            source_ref=source_ref,
            measurement_ref=evidence_values["measurement_ref"],
            tv1_approval_ref=evidence_values["tv1_approval_ref"],
            owner_ack_ref=evidence_values["owner_ack_ref"],
        )

    if profile is RuntimeProfile.APPROVED_PRODUCTION and any(
        not spec.production_unit_resolved for spec in PARAMETER_CATALOG.values()
    ):
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.UNRESOLVED_PRODUCTION_UNITS,
            "production parameter units still need owner resolution",
            path="$.parameters",
        )

    _validate_cross_parameter_rules(parameters)
    return Phase2RuntimeConfig(profile, source_revision, parameters)


def _validate_cross_parameter_rules(parameters: Mapping[str, RuntimeParameter]) -> None:
    def value(parameter_id: str) -> ParameterScalar | None:
        parameter = parameters.get(parameter_id)
        return None if parameter is None else parameter.value

    lock_timeout = value("postgres.lock_timeout_ms")
    statement_timeout = value("postgres.statement_timeout_ms")
    if (
        lock_timeout is not None
        and statement_timeout is not None
        and lock_timeout >= statement_timeout
    ):
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.CROSS_PARAMETER_CONSTRAINT,
            "lock_timeout_ms must be below statement_timeout_ms",
            path="$.parameters",
        )

    candidate_pool = value("manager.candidate.executor_id")
    deadline_pool = value("manager.deadline.executor_id")
    if (
        candidate_pool is not None
        and deadline_pool is not None
        and candidate_pool == deadline_pool
    ):
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.CROSS_PARAMETER_CONSTRAINT,
            "Candidate and Deadline pool IDs must be distinct",
            path="$.parameters",
        )

    for lane in ("candidate", "deadline"):
        workers = value(f"manager.{lane}.max_workers")
        reserved = value(f"manager.{lane}.reserved_workers")
        if workers is not None and reserved is not None and reserved > workers:
            raise RuntimeParameterValidationError(
                RuntimeParameterErrorCode.CROSS_PARAMETER_CONSTRAINT,
                f"{lane} reserved workers exceed executor capacity",
                path="$.parameters",
            )

    evict_inflight = value("simulator.cache.evict_inflight")
    if evict_inflight is True:
        raise RuntimeParameterValidationError(
            RuntimeParameterErrorCode.CROSS_PARAMETER_CONSTRAINT,
            "in-flight Simulator work cannot be evicted",
            path="$.parameters.simulator.cache.evict_inflight",
        )


__all__ = (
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
)
