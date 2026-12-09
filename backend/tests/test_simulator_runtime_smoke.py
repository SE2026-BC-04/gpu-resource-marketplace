from __future__ import annotations

import importlib.util
import json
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


def test_browser_progress_reader_accepts_canonical_job_identity_and_redacts_it(tmp_path: Path) -> None:
    progress_path = tmp_path / "browser-progress.json"
    job_id = "1f0f7ce2-2c29-4c01-8fbb-803c267e8055"
    progress_path.write_text(
        json.dumps(
            {
                "listingId": "d7e09823-36ec-4a57-9e9c-d4fa0cb9480a",
                "jobId": job_id,
                "listingRequestId": "90acbc1d-9c77-420a-84b4-4d31512fe43a",
                "jobRequestId": "786e9e2b-f587-4c77-a5ae-3c494492a5f4",
                "readStatus": "QUEUED",
            }
        ),
        encoding="utf-8",
    )

    progress = simulator_runtime_smoke._read_browser_progress(progress_path)
    evidence = simulator_runtime_smoke._safe_browser_progress_evidence(progress)

    assert progress is not None and progress["jobId"] == job_id
    assert evidence == {"browser_read_status": "QUEUED", "browser_job_identity_present": True}
    assert job_id not in repr(evidence)


@pytest.mark.parametrize(
    "read_status",
    ["secret-value", "completed", "QUEUED\nprivate detail", "ALLOCATED"],
)
def test_browser_progress_reader_rejects_unrecognized_status_without_exposing_values(
    tmp_path: Path, read_status: str
) -> None:
    progress_path = tmp_path / "browser-progress.json"
    progress_path.write_text(
        json.dumps(
            {
                "listingId": "d7e09823-36ec-4a57-9e9c-d4fa0cb9480a",
                "jobId": "1f0f7ce2-2c29-4c01-8fbb-803c267e8055",
                "listingRequestId": "90acbc1d-9c77-420a-84b4-4d31512fe43a",
                "jobRequestId": "786e9e2b-f587-4c77-a5ae-3c494492a5f4",
                "readStatus": read_status,
            }
        ),
        encoding="utf-8",
    )

    assert simulator_runtime_smoke._read_browser_progress(progress_path) is None


def test_browser_journey_failure_reports_allowlisted_state_only() -> None:
    job_id = "1f0f7ce2-2c29-4c01-8fbb-803c267e8055"
    state = (
        "QUEUED",
        "private failure detail",
        "IDLE",
        None,
        "PENDING",
        None,
        None,
        None,
    )
    browser_progress = {"jobId": job_id, "readStatus": "QUEUED"}

    failure = simulator_runtime_smoke._BusinessStateFailure(
        "T16_BROWSER_JOURNEY_FAILED",
        state,
        browser_progress=browser_progress,
    )

    assert failure.evidence == {
        "job": "QUEUED",
        "failure_reason_present": True,
        "settlement": "IDLE",
        "settlement_closed_as": "OTHER",
        "outbox": "PENDING",
        "inbox": "OTHER",
        "signed_result": "absent",
        "allocation": "OTHER",
        "browser_read_status": "QUEUED",
        "browser_job_identity_present": True,
    }
    assert job_id not in repr(failure.evidence)
    assert "private failure detail" not in repr(failure.evidence)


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
    evidence = simulator_runtime_smoke._safe_business_state_evidence(state)
    assert evidence["signed_matches_reference"] is False
    assert evidence["canonical_mapping_matches"] is False
    assert evidence["signed_outcome"] == "FAILED"
    assert evidence["signed_failure_reason"] == "WORKER_FAULT"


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


@pytest.mark.parametrize(
    ("job_status", "job_reason", "outcome", "signed_reason", "reference_outcome", "reference_reason"),
    [
        ("COMPLETED", None, "SUCCESS", None, "SUCCESS", None),
        ("FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT"),
        ("FAILED", "JOB_FAULT", "FAILED", "JOB_FAULT", "FAILED", "JOB_FAULT"),
    ],
)
def test_browser_terminal_status_is_bound_to_signed_and_protected_reference(
    job_status: str,
    job_reason: str | None,
    outcome: str,
    signed_reason: str | None,
    reference_outcome: str,
    reference_reason: str | None,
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
        reference_outcome,
        reference_reason,
    )

    assert simulator_runtime_smoke._browser_terminal_status_matches_reference(
        state, job_status
    )


def test_browser_terminal_status_rejects_untrusted_or_mismapped_failure() -> None:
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

    assert not simulator_runtime_smoke._browser_terminal_status_matches_reference(
        state, "FAILED"
    )
    assert not simulator_runtime_smoke._browser_terminal_status_matches_reference(
        state, "COMPLETED"
    )
    assert not simulator_runtime_smoke._browser_terminal_status_matches_reference(
        state, "CANCELLED"
    )


def test_business_failure_evidence_reports_signed_codes_and_reference_match_only() -> None:
    state = (
        "FAILED",
        "WORKER_FAULT",
        "CLOSED",
        "COMMITTED",
        "ACKED",
        "ACCEPTED",
        "result-id-private",
        "RELEASED",
        "FAILED",
        "WORKER_FAULT",
        "FAILED",
        "WORKER_FAULT",
    )

    evidence = simulator_runtime_smoke._safe_business_state_evidence(state)

    assert evidence["signed_outcome"] == "FAILED"
    assert evidence["signed_failure_reason"] == "WORKER_FAULT"
    assert evidence["signed_matches_reference"] is True
    assert evidence["canonical_mapping_matches"] is True
    assert "reference_expected_outcome" not in evidence
    assert "reference_expected_failure_reason" not in evidence
    assert "result-id-private" not in repr(evidence)
