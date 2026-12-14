"""Offline consistency check for extracted TV5 F01-F05 CI artifacts.

Use a trusted artifact and independently supplied source and checkout IDs.
This checks evidence structure only. No runtime or acceptance decision.
"""
import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree

TESTS = (
    "test_r11_f01_manager_restart_recovers_queued_job",
    "test_r11_f02_manager_restart_preserves_post_allocation_identity",
    "test_r11_f03_simulator_restart_recovers_running_attempt",
    "test_r11_f04_callback_ack_loss_retries_identical_bytes_after_api_restart",
    "test_r11_f05_api_restart_replays_committed_idempotent_admission",
)

_PREDICATE_TRUE_FIELDS = (
    "job_identity_match",
    "listing_mapping_match",
    "attempt_identity_present",
    "event_identity_present",
    "allocation_mapping_match",
    "capacity_accounting_match",
    "terminal_effect_absent",
    "receipt_effect_absent",
    "reputation_effect_absent",
    "reference_present",
    "deadline_pair_valid",
)
_TERMINAL_STATUSES = {"COMPLETED", "FAILED"}
_KILLED_SERVICES = {
    "R11-F01": "manager",
    "R11-F02": "manager",
    "R11-F03": "simulator",
    "R11-F04": "api",
    "R11-F05": "api",
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(f"scenario evidence: {message}")


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _sha256(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _check_final_state(case: dict, *, job_id: str, listing_id: str) -> None:
    state = case.get("state_final")
    _require(isinstance(state, dict), "missing final database state")
    _require(state.get("job_id") == job_id and state.get("job_listing_id") == listing_id,
             "final state identity differs")
    _require(state.get("job_status") in _TERMINAL_STATUSES and _nonempty(state.get("terminal_at")),
             "Job did not reach a terminal state")
    _require(state.get("allocation_state") == "RELEASED"
             and state.get("allocation_released_at") == state.get("terminal_at"),
             "allocation release is absent or not tied to terminal time")
    for key in ("attempt_count", "allocation_count", "outbox_count", "inbox_count",
                "signed_result_count", "reputation_count", "reference_count"):
        _require(state.get(key) == 1, f"final state {key} is not exactly one")
    _require(state.get("inbox_state") == "ACCEPTED"
             and state.get("outbox_state") in {"ACKED", "EXHAUSTED"},
             "final receipt or dispatch state is not settled")
    _require(state.get("listing_allocated_gpu_count") == 0
             and state.get("listing_active_gpu_sum") == 0
             and state.get("listing_active_allocation_count") == 0,
             "final Listing capacity was not released")

    signature = state.get("signed_result_verification")
    _require(isinstance(signature, dict), "missing signed-result verification")
    for key in ("signature_verified_by_production_v1_verifier", "trusted_key_binding_verified",
                "original_job_attempt_binding_verified", "protected_reference_outcome_match"):
        _require(signature.get(key) is True, f"signed-result verification {key} is not true")
    _require(signature.get("job_id") == job_id and signature.get("listing_id") == listing_id
             and signature.get("attempt_id") == state.get("attempt_id")
             and signature.get("event_id") == state.get("event_id")
             and signature.get("result_id") == state.get("result_id"),
             "signed-result identity differs")
    for key in ("envelope_sha256", "signed_payload_sha256", "signature_sha256"):
        _require(_sha256(signature.get(key)), f"signed-result {key} is missing or malformed")

    once = state.get("once_only_business_effects")
    _require(isinstance(once, dict), "missing once-only business-effect evidence")
    _require(once.get("outbox_state") == state.get("outbox_state")
             and once.get("reputation_category") == state.get("reputation_category"),
             "once-only outcome differs from final database state")
    for key in ("released_once", "capacity_matches_active_allocations"):
        _require(once.get(key) is True, f"once-only effect {key} is not true")
    for key in ("allocation_rows", "final_allocated_gpu_count", "terminal_effect_count",
                "outbox_effect_count", "accepted_receipt_count", "reputation_contribution_count"):
        expected = 0 if key == "final_allocated_gpu_count" else 1
        _require(once.get(key) == expected, f"once-only effect {key} is not {expected}")


def _check_runnable(case: dict, *, job_id: str, listing_id: str, state_field: str = "state_runnable") -> None:
    state = case.get(state_field)
    _require(isinstance(state, dict), "missing recovered runnable database state")
    _require(state.get("job_status") == "RUNNING" and state.get("job_id") == job_id
             and state.get("job_listing_id") == listing_id and state.get("allocation_state") == "ACTIVE",
             "recovered state is not the original RUNNING Job and active allocation")
    _require(state.get("attempt_count") == 1 and state.get("allocation_count") == 1
             and state.get("outbox_count") == 1 and state.get("inbox_count") == 0
             and state.get("signed_result_count") == 0 and state.get("reputation_count") == 0
             and state.get("reference_count") == 1,
             "recovered state has missing or duplicate effects")
    _require(_nonempty(state.get("attempt_id")) and _nonempty(state.get("event_id")),
             "recovered Attempt/Event identity is absent")
    _require(state.get("allocation_listing_id") == listing_id
             and state.get("listing_allocated_gpu_count") == state.get("listing_active_gpu_sum") == 1,
             "recovered allocation or capacity mapping differs")

    predicate = case.get("durable_recovery_predicate")
    _require(isinstance(predicate, dict), "missing durable-recovery predicate")
    for key in _PREDICATE_TRUE_FIELDS:
        _require(predicate.get(key) is True, f"durable-recovery predicate {key} is not true")
    for key in ("attempt_count", "outbox_count", "active_allocation_count", "idempotent_admission_count"):
        _require(predicate.get(key) == 1, f"durable-recovery predicate {key} is not one")


def _check_case_evidence(case: dict) -> None:
    name = case["case"]
    job_id = case.get("job_id")
    listing_id = case.get("listing_id")
    _require(_nonempty(job_id) and _nonempty(listing_id), "missing Job or Listing identity")
    before = case.get("state_before")
    _require(isinstance(before, dict) and before.get("job_id") == job_id
             and before.get("job_listing_id") == listing_id,
             "missing initial database state or identity mismatch")
    _check_final_state(case, job_id=job_id, listing_id=listing_id)

    kill = case.get("kill")
    _require(isinstance(kill, dict) and kill.get("service") == _KILLED_SERVICES[name]
             and _nonempty(kill.get("container_id")) and _nonempty(kill.get("process_before"))
             and isinstance(kill.get("process_after_kill"), str)
             and "exited" in kill["process_after_kill"].lower(),
             "missing or mismatched process-termination observation")
    elapsed = case.get("recovery_monotonic_seconds")
    _require(type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 <= elapsed <= 120,
             "recovery duration is missing or exceeds 120 seconds")
    if name == "R11-F02":
        restarted = case.get("manager_after_restart")
        _require(isinstance(restarted, dict) and _nonempty(restarted.get("container_id"))
                 and _nonempty(restarted.get("process")),
                 "missing restarted Manager process identity")
    else:
        _require(_nonempty(case.get("restarted_container_id")) and _nonempty(case.get("restarted_process")),
                 "missing restarted process identity")

    final = case["state_final"]
    if name in {"R11-F01", "R11-F03", "R11-F05"}:
        runnable_field = "state_before" if name == "R11-F03" else "state_runnable"
        _check_runnable(case, job_id=job_id, listing_id=listing_id, state_field=runnable_field)
        boundary_field = "active_execution_boundary" if name == "R11-F03" else "active_simulation_boundary"
        boundary = case.get(boundary_field)
        _require(isinstance(boundary, dict) and boundary.get("phase") == "production-simulate-entered"
                 and boundary.get("job_id") == job_id,
                 "production simulation boundary is absent or belongs to another Job")
        _require(final.get("attempt_id") == case[runnable_field].get("attempt_id")
                 and final.get("event_id") == case[runnable_field].get("event_id"),
                 "Attempt/Event identity changed after recovery")

    if name == "R11-F01":
        _require(before.get("job_status") == "QUEUED" and before.get("attempt_count") == 0,
                 "Manager-kill boundary was not queued before allocation")
        _require(case.get("attempt_id_after") == case["state_runnable"].get("attempt_id")
                 and case.get("event_id_after") == case["state_runnable"].get("event_id"),
                 "F01 recovered Attempt/Event IDs are missing or inconsistent")
    elif name == "R11-F02":
        _require(before.get("job_status") == "RUNNING" and before.get("allocation_state") == "ACTIVE"
                 and before.get("attempt_count") == 1 and before.get("inbox_count") == 0,
                 "Manager-kill boundary lacks one unreceipted active allocation")
        dispatch = case.get("dispatch_boundary_observation")
        callback = case.get("callback_boundary_observation")
        _require(isinstance(dispatch, dict) and dispatch.get("phase") == "upstream-response"
                 and dispatch.get("request_path") == "/internal/v1/executions"
                 and dispatch.get("upstream_status") == 202
                 and dispatch.get("job_id") == job_id
                 and dispatch.get("attempt_id") == before.get("attempt_id")
                 and dispatch.get("outbox_event_id") == before.get("event_id"),
                 "F02 dispatch observation does not identify the held original execution")
        _require(isinstance(callback, dict) and callback.get("phase") == "held-before-upstream"
                 and callback.get("scenario") == name and "client_response_status" not in callback,
                 "F02 callback was not held before upstream receipt")
        _require(case.get("dispatch_ack_withheld_after_kill") is True
                 and case.get("manager_after_restart", {}).get("process"),
                 "F02 did not record withheld dispatch ACK and restarted Manager")
        _require(case.get("attempt_id_after") == before.get("attempt_id")
                 and case.get("event_id_after") == before.get("event_id"),
                 "F02 recovery changed Attempt/Event identity")
    elif name == "R11-F03":
        receipt = case.get("state_receipt")
        _require(isinstance(receipt, dict) and receipt.get("job_id") == job_id
                 and receipt.get("job_listing_id") == listing_id
                 and receipt.get("inbox_count") == 1 and receipt.get("inbox_state") == "ACCEPTED"
                 and receipt.get("attempt_id") == before.get("attempt_id")
                 and receipt.get("event_id") == before.get("event_id"),
                 "F03 did not record an accepted receipt for the original execution")
        hashes = case.get("callback_request_hashes")
        _require(isinstance(hashes, list) and bool(hashes) and all(_sha256(value) for value in hashes)
                 and len(set(hashes)) == 1 and case.get("callback_hashes_consistent") is True
                 and case.get("callback_observation_count", 0) >= 1,
                 "F03 callback observations are absent or payload hashes differ")
        _require(_nonempty(case.get("callback_api_generation"))
                 and case.get("callback_scenario") == name,
                 "F03 callback API generation or scenario is absent")
    elif name == "R11-F04":
        _require(before.get("job_status") == "RUNNING" and before.get("inbox_count") == 1
                 and _nonempty(before.get("result_id")),
                 "F04 API-kill boundary lacks a durable receipt")
        receipt = case.get("durable_receipt_before_restart")
        _require(isinstance(receipt, dict) and receipt.get("result_id") == before.get("result_id")
                 and receipt.get("inbox_count") == 1 and _sha256(receipt.get("payload_sha256")),
                 "F04 durable receipt identity or payload digest is absent")
        hashes = case.get("callback_request_hashes")
        _require(isinstance(hashes, list) and len(hashes) >= 2 and all(_sha256(value) for value in hashes)
                 and len(set(hashes)) == 1 and hashes[0] == receipt.get("payload_sha256")
                 and case.get("callback_hashes_consistent") is True,
                 "F04 callback retry did not preserve identical request bytes")
        response = case.get("restarted_api_response")
        _require(isinstance(response, dict) and response.get("phase") == "upstream-response"
                 and response.get("upstream_status") == 202
                 and response.get("response_receipt_status") == "DUPLICATE"
                 and response.get("response_result_id") == receipt.get("result_id")
                 and response.get("body_sha256") == receipt.get("payload_sha256"),
                 "F04 restarted API did not report the same durable receipt as a duplicate")
        _require(case.get("first_ack_dropped_status") == 502
                 and _nonempty(case.get("api_generation_before"))
                 and _nonempty(case.get("api_generation_after"))
                 and case.get("api_generation_before") != case.get("api_generation_after"),
                 "F04 lost-ACK/restart boundary is not evidenced")
    elif name == "R11-F05":
        _require(before.get("job_status") == "QUEUED" and before.get("attempt_count") == 0
                 and before.get("reference_count") == 1,
                 "F05 lost-response boundary lacks one committed queued admission")
        _require(case.get("idempotent_replay_status") == 200 and case.get("same_job_id") is True
                 and case.get("lost_response_observed") is True,
                 "F05 idempotent replay did not prove response loss and same Job identity")


def check(root: Path, source: str, checkout: str) -> None:
    expected = {"source_sha": source, "tested_commit_sha": checkout}
    for key, revision in (("source_tree", source), ("tested_tree", checkout)):
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("full Git commit required")
        expected[key] = subprocess.check_output(
            ["git", "rev-parse", "--verify", revision + "^{tree}"], text=True
        ).strip()
    if source != checkout:
        parents = subprocess.check_output(
            ["git", "show", "-s", "--format=%P", checkout], text=True
        ).split()
        if len(parents) != 2 or parents[1] != source:
            raise ValueError("checkout is not the trial merge of source")
    if (root / "r11-preflight-failure.json").exists():
        raise ValueError("preflight failure")
    manifest = json.loads((root / "r11-manifest.json").read_bytes())
    if manifest.get("scoped_cleanup") != "PASS" or manifest.get("cleanup_error_types") != []:
        raise ValueError("unverified cleanup")
    project = manifest.get("compose_project")
    if not isinstance(project, str) or not project.strip():
        raise ValueError("missing Compose identity")
    expected["compose_project"] = project
    if any(manifest.get(k) != v for k, v in expected.items()):
        raise ValueError("manifest provenance mismatch")
    remaining = {f"R11-F0{i}" for i in range(1, 6)}
    for case in manifest["cases"]:
        name = case["case"]
        if name not in remaining or case.get("status") != "PASS":
            raise ValueError("unexpected, duplicate or unsuccessful case")
        remaining.remove(name)
        if any(case.get(k) != v for k, v in expected.items()):
            raise ValueError("case provenance mismatch")
        if json.loads((root / (name.lower() + ".json")).read_bytes()) != case:
            raise ValueError("case differs from manifest")
        _check_case_evidence(case)
    if remaining:
        raise ValueError("incomplete recovery suite")
    report = root / "r11-results.junit.xml"
    cases = ElementTree.parse(report).iter("testcase")
    if sorted(case.get("name", "") for case in cases) != sorted(TESTS):
        raise ValueError("unexpected JUnit case set")
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("verify_junit_evidence.py")),
         str(report), "R11 F01-F05"], check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--checkout", required=True)
    args = parser.parse_args()
    check(args.directory, args.source, args.checkout)
