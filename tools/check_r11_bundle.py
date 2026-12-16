"""Offline consistency check for extracted TV5 R11 CI artifacts.

Supports historical F01-F05 and the expanded F01-F08 plus R04 inventory. Detailed
scenario oracles remain scoped to F01-F05; this checks evidence structure only.
No runtime or acceptance decision is made.
"""
import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

TESTS = (
    "test_r11_f01_manager_restart_recovers_queued_job",
    "test_r11_f02_manager_restart_preserves_post_allocation_identity",
    "test_r11_f03_simulator_restart_recovers_running_attempt",
    "test_r11_f04_callback_ack_loss_retries_identical_bytes_after_api_restart",
    "test_r11_f05_api_restart_replays_committed_idempotent_admission",
)

LEGACY_CASES = tuple(f"R11-F0{i}" for i in range(1, 6))
EXPANDED_CASES = (
    *LEGACY_CASES,
    "R04-RESTART-AFTER-DEADLINE",
    "R11-F06",
    "R11-F07",
    "R11-F08",
)
_JUNIT_NAMES = {
    **dict(zip(LEGACY_CASES, TESTS, strict=True)),
    "R04-RESTART-AFTER-DEADLINE": "test_r04_restart_after_deadline_prefers_authoritative_on_time_receipt",
    "R11-F06": "test_r11_f06_saturation_backpressure_preserves_and_resumes_durable_work",
    "R11-F07": "test_r11_f07_sigterm_during_active_dispatch_retains_durable_work",
    "R11-F08": "test_r11_f08_postgres_outage_fails_closed_and_reconciles_original_attempt",
}
# Keep this mapping aligned with gpu_marketplace.jobs.reputation_policy.classify_verified_values.
# SYSTEM_FAULT is intentionally absent because it has no accepted signed Worker result.
_OUTCOME_DECISIONS = {
    ("SUCCESS", None): (
        "COMPLETED", None, "SUCCESS",
        {"successful_jobs": 1, "worker_fault_jobs": 0},
    ),
    ("FAILED", "WORKER_FAULT"): (
        "FAILED", "WORKER_FAULT", "WORKER_FAULT",
        {"successful_jobs": 0, "worker_fault_jobs": 1},
    ),
    ("FAILED", "JOB_FAULT"): (
        "FAILED", "JOB_FAULT", "NONE",
        {"successful_jobs": 0, "worker_fault_jobs": 0},
    ),
}
_F07_BUDGET_PENDING = "PASS_SCENARIO_BUDGET_PENDING"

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
    for key in ("attempt_id", "event_id", "result_id"):
        _require(_nonempty(state.get(key)), f"final state {key} is absent")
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
    for key in ("job_id", "listing_id", "attempt_id", "event_id", "result_id"):
        _require(_nonempty(signature.get(key)), f"verified signed-result {key} is absent")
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


def _check_outcome_consistency(before: dict, final: dict) -> None:
    signed = final.get("signed_result_verification")
    effects = final.get("once_only_business_effects")
    _require(isinstance(signed, dict) and isinstance(effects, dict),
             "missing verified protected outcome or once-only effects")
    signed_outcome = signed.get("outcome")
    signed_reason = signed.get("failure_reason")
    decision = _OUTCOME_DECISIONS.get((signed_outcome, signed_reason))
    _require(decision is not None, "unsupported verified protected outcome")
    expected_status, expected_reason, expected_category, expected_delta = decision
    _require(final.get("job_status") == expected_status
             and final.get("job_failure_reason") == expected_reason,
             "terminal status or failure reason contradicts verified protected outcome")
    _require(final.get("reputation_category") == expected_category
             and effects.get("reputation_category") == expected_category,
             "reputation category contradicts verified protected outcome")
    if "protected_outcome" in effects or "protected_failure_reason" in effects:
        _require(effects.get("protected_outcome") == signed_outcome
                 and effects.get("protected_failure_reason") == signed_reason,
                 "recorded protected outcome differs from verified signed outcome")
    recorded_delta = effects.get("reputation_aggregate_delta")
    _require(type(recorded_delta) is dict
             and set(recorded_delta) == {"successful_jobs", "worker_fault_jobs"}
             and all(type(value) is int for value in recorded_delta.values())
             and recorded_delta == expected_delta,
             "recorded reputation delta contradicts verified protected outcome")
    for field in ("reputation_successful_jobs", "reputation_worker_fault_jobs"):
        _require(type(before.get(field)) is int and before[field] >= 0,
                 f"initial {field} is missing or invalid")
        _require(type(final.get(field)) is int and final[field] >= 0,
                 f"final {field} is missing or invalid")
    actual_delta = {
        "successful_jobs": final["reputation_successful_jobs"] - before["reputation_successful_jobs"],
        "worker_fault_jobs": final["reputation_worker_fault_jobs"] - before["reputation_worker_fault_jobs"],
    }
    _require(actual_delta == expected_delta,
             "database reputation aggregate delta contradicts verified protected outcome")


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
    final = case["state_final"]
    _check_outcome_consistency(before, final)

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

    if name in {"R11-F01", "R11-F03", "R11-F05"}:
        runnable_field = "state_before" if name == "R11-F03" else "state_runnable"
        _check_runnable(case, job_id=job_id, listing_id=listing_id, state_field=runnable_field)
        boundary_field = "active_execution_boundary" if name == "R11-F03" else "active_simulation_boundary"
        boundary = case.get(boundary_field)
        _require(isinstance(boundary, dict) and boundary.get("phase") == "production-simulate-entered"
                 and boundary.get("job_id") == job_id,
                 "production simulation boundary is absent or belongs to another Job")
        runnable = case[runnable_field]
        if name != "R11-F03":
            for key in ("attempt_id", "event_id"):
                _require(_nonempty(final.get(key)) and final.get(key) == runnable.get(key),
                         f"{key} identity changed after recovery")

    if name == "R11-F01":
        _require(before.get("job_status") == "QUEUED" and before.get("attempt_count") == 0,
                 "Manager-kill boundary was not queued before allocation")
        for key in ("attempt_id", "event_id"):
            value = case.get(f"{key}_after")
            _require(_nonempty(value) and value == case["state_runnable"].get(key)
                     and value == final.get(key),
                     f"F01 recovered {key} identity is missing or inconsistent")
    elif name == "R11-F02":
        _require(before.get("job_status") == "RUNNING" and before.get("allocation_state") == "ACTIVE"
                 and before.get("attempt_count") == 1 and before.get("inbox_count") == 0,
                 "Manager-kill boundary lacks one unreceipted active allocation")
        for key in ("attempt_id", "event_id"):
            original = _require_identity(before, key, "F02 pre-restart state")
            _require(case.get(f"{key}_before") == original,
                     f"F02 recorded pre-restart {key} differs from state")
            _require(_require_identity(final, key, "F02 final state") == original,
                     f"F02 final {key} identity changed after restart")
            _require(case.get(f"{key}_after") == original,
                     f"F02 post-restart {key} identity changed")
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
    elif name == "R11-F03":
        receipt = case.get("state_receipt")
        _require(isinstance(receipt, dict), "F03 accepted receipt state is absent")
        for key in ("attempt_id", "event_id"):
            original = _require_identity(before, key, "F03 pre-restart state")
            _require(case.get(f"{key}_before") == original
                     and _require_identity(receipt, key, "F03 receipt state") == original
                     and _require_identity(final, key, "F03 final state") == original,
                     f"F03 {key} identity changed between execution, receipt and final state")
        result_id = _require_identity(receipt, "result_id", "F03 accepted receipt")
        _require(receipt.get("job_id") == job_id and receipt.get("job_listing_id") == listing_id
                 and receipt.get("inbox_count") == 1 and receipt.get("inbox_state") == "ACCEPTED"
                 and _require_identity(final, "result_id", "F03 final state") == result_id,
                 "F03 receipt-to-final result identity or accepted receipt differs")
        hashes = case.get("callback_request_hashes")
        _require(isinstance(hashes, list) and bool(hashes) and all(_sha256(value) for value in hashes)
                 and len(set(hashes)) == 1 and case.get("callback_hashes_consistent") is True
                 and case.get("callback_observation_count", 0) >= 1,
                 "F03 callback observations are absent or payload hashes differ")
        _require(_nonempty(case.get("callback_api_generation"))
                 and case.get("callback_scenario") == name,
                 "F03 callback API generation or scenario is absent")
    elif name == "R11-F04":
        _require(before.get("job_status") == "RUNNING" and before.get("inbox_count") == 1,
                 "F04 API-kill boundary lacks a durable receipt")
        for key in ("attempt_id", "event_id"):
            original = _require_identity(before, key, "F04 pre-restart state")
            _require(case.get(f"{key}_before") == original,
                     f"F04 recorded pre-restart {key} differs from state")
            _require(_require_identity(final, key, "F04 final state") == original,
                     f"F04 final {key} identity differs from original execution")
        original_result = _require_identity(before, "result_id", "F04 pre-restart state")
        _require(_require_identity(final, "result_id", "F04 final state") == original_result,
                 "F04 final result_id identity differs from original receipt")
        receipt = case.get("durable_receipt_before_restart")
        _require(isinstance(receipt, dict), "F04 durable receipt evidence is absent")
        result_id = _require_identity(receipt, "result_id", "F04 durable receipt")
        _require(result_id == before.get("result_id") == final.get("result_id")
                 and receipt.get("inbox_count") == 1 and _sha256(receipt.get("payload_sha256")),
                 "F04 durable receipt identity or payload digest is absent or inconsistent")
        hashes = case.get("callback_request_hashes")
        _require(isinstance(hashes, list) and len(hashes) >= 2 and all(_sha256(value) for value in hashes)
                 and len(set(hashes)) == 1 and hashes[0] == receipt.get("payload_sha256")
                 and case.get("callback_hashes_consistent") is True,
                 "F04 callback retry did not preserve identical request bytes")
        response = case.get("restarted_api_response")
        _require(isinstance(response, dict) and response.get("phase") == "upstream-response"
                 and response.get("upstream_status") == 202
                 and response.get("response_receipt_status") == "DUPLICATE"
                 and response.get("response_result_id") == result_id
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


def _require_identity(state: dict, key: str, label: str) -> str:
    value = state.get(key)
    _require(_nonempty(value), f"{label} {key} identity is absent")
    return value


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

    cases = manifest.get("cases")
    _require(isinstance(cases, list), "missing case inventory")
    names = tuple(case.get("case") if isinstance(case, dict) else None for case in cases)
    if names == LEGACY_CASES:
        inventory = LEGACY_CASES
        junit_label = "R11 F01-F05"
    elif names == EXPANDED_CASES:
        inventory = EXPANDED_CASES
        junit_label = "R11 expanded inventory (detailed oracles F01-F05)"
    else:
        raise ValueError("unexpected, duplicate or incomplete recovery case inventory")

    for case in cases:
        name = case["case"]
        expected_status = _F07_BUDGET_PENDING if name == "R11-F07" else "PASS"
        _require(case.get("status") == expected_status,
                 f"{name} status must be {expected_status}")
        if any(case.get(k) != v for k, v in expected.items()):
            raise ValueError(f"case provenance mismatch: {name}")
        if json.loads((root / (name.lower() + ".json")).read_bytes()) != case:
            raise ValueError(f"case differs from manifest: {name}")
        if name in LEGACY_CASES:
            _check_case_evidence(case)

    report = root / "r11-results.junit.xml"
    junit_names = [case.get("name", "") for case in ElementTree.parse(report).iter("testcase")]
    expected_junit = [_JUNIT_NAMES[name] for name in inventory]
    _require(len(junit_names) == len(set(junit_names))
             and Counter(junit_names) == Counter(expected_junit),
             "unexpected or incomplete JUnit case inventory")
    subprocess.run(
        [sys.executable, str(Path(__file__).with_name("verify_junit_evidence.py")),
         str(report), junit_label], check=True,
    )
    if inventory == EXPANDED_CASES:
        print("PASS: expanded inventory checked; detailed scenario oracles cover F01-F05 only; "
              "F06/F07/F08/R04 are inventory/JUnit-validated only; F07 budget remains pending; "
              "this is not runtime acceptance")
    else:
        print("PASS: legacy F01-F05 inventory and detailed scenario evidence checked; "
              "this is not runtime acceptance")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--checkout", required=True)
    args = parser.parse_args()
    check(args.directory, args.source, args.checkout)
