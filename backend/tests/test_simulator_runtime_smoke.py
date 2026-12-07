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
