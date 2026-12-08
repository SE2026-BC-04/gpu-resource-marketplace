from __future__ import annotations

import importlib.util
from pathlib import Path
import pytest
import sys

from tools.compose_smoke import parse_compose_ps_json_lines

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
_SMOKE_SPEC = importlib.util.spec_from_file_location(
    "gpu_marketplace_simulator_runtime_smoke", TOOLS / "simulator_runtime_smoke.py"
)
assert _SMOKE_SPEC is not None and _SMOKE_SPEC.loader is not None
simulator_runtime_smoke = importlib.util.module_from_spec(_SMOKE_SPEC)
_SMOKE_SPEC.loader.exec_module(simulator_runtime_smoke)


def test_compose_ps_json_lines_parse_as_service_objects() -> None:
    output = (
        '{"Service":"api","State":"running","Health":"healthy"}\n'
        '{"Service":"manager","State":"running","Health":"healthy"}\n'
    )
    assert parse_compose_ps_json_lines(output) == [
        {"Service": "api", "State": "running", "Health": "healthy"},
        {"Service": "manager", "State": "running", "Health": "healthy"},
    ]


@pytest.mark.parametrize("output", ["", "not-json\n", "[]\n"])
def test_compose_ps_rejects_empty_invalid_or_non_object_output(output: str) -> None:
    with pytest.raises(RuntimeError, match="Compose ps returned"):
        parse_compose_ps_json_lines(output)


def test_business_state_failure_evidence_is_bounded_and_does_not_expose_identifiers() -> None:
    private_detail = "worker private key failure text"
    result_id = "1f0f7ce2-2c29-4c01-8fbb-803c267e8055"
    state = (
        "FAILED",
        private_detail,
        "CLOSED",
        "COMMITTED",
        "ACKED",
        "ACCEPTED",
        result_id,
        "RELEASED",
    )

    evidence = simulator_runtime_smoke._safe_business_state_evidence(state)

    assert evidence == {
        "job": "FAILED",
        "failure_reason_present": True,
        "settlement": "CLOSED",
        "settlement_closed_as": "COMMITTED",
        "outbox": "ACKED",
        "inbox": "ACCEPTED",
        "signed_result": "present",
        "allocation": "RELEASED",
    }
    assert private_detail not in repr(evidence)
    assert result_id not in repr(evidence)
    assert simulator_runtime_smoke._safe_business_state_evidence(None) == {"row": "absent"}


@pytest.mark.parametrize(
    ("outcome", "signed_reason", "expected_reason", "job_status", "job_reason"),
    [
        ("SUCCESS", None, None, "COMPLETED", None),
        ("FAILED", "WORKER_FAULT", "WORKER_FAULT", "FAILED", "WORKER_FAULT"),
        ("FAILED", "JOB_FAULT", "JOB_FAULT", "FAILED", "JOB_FAULT"),
    ],
)
def test_business_state_accepts_only_canonical_reference_finalization_mapping(
    outcome: str,
    signed_reason: str | None,
    expected_reason: str | None,
    job_status: str,
    job_reason: str | None,
) -> None:
    state = (
        job_status,
        job_reason,
        "CLOSED",
        "COMMITTED",
        "ACKED",
        "ACCEPTED",
        "result-id",
        "RELEASED",
        outcome,
        signed_reason,
        outcome,
        expected_reason,
    )

    assert simulator_runtime_smoke._business_state_matches_reference(state)

    mismapped_state = (*state[:1], "WORKER_FAULT" if job_reason is None else None, *state[2:])
    assert not simulator_runtime_smoke._business_state_matches_reference(mismapped_state)


def test_business_state_rejects_signed_result_that_differs_from_protected_reference() -> None:
    state = (
        "FAILED",
        "WORKER_FAULT",
        "CLOSED",
        "COMMITTED",
        "ACKED",
        "ACCEPTED",
        "result-id",
        "RELEASED",
        "FAILED",
        "WORKER_FAULT",
        "SUCCESS",
        None,
    )

    assert not simulator_runtime_smoke._business_state_matches_reference(state)


def test_business_state_rejects_unrecognized_signed_outcome() -> None:
    state = (
        "COMPLETED",
        None,
        "CLOSED",
        "COMMITTED",
        "ACKED",
        "ACCEPTED",
        "result-id",
        "RELEASED",
        "UNKNOWN",
        None,
        "UNKNOWN",
        None,
    )

    assert not simulator_runtime_smoke._business_state_matches_reference(state)
