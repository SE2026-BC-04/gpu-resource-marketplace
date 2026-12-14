"""Synthetic evidence parser tests. No process recovery is exercised."""
import copy
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools.check_r11_bundle import (
    EXPANDED_CASES,
    TESTS,
    _JUNIT_NAMES,
    _OUTCOME_DECISIONS,
    _check_case_evidence,
    check,
)


class BundleTests(unittest.TestCase):
    @staticmethod
    def _runnable(job_id, listing_id):
        return {
            "job_status": "RUNNING", "job_id": job_id, "job_listing_id": listing_id,
            "attempt_id": "attempt-1", "event_id": "event-1", "attempt_count": 1,
            "allocation_count": 1, "outbox_count": 1, "inbox_count": 0,
            "signed_result_count": 0, "reputation_count": 0, "reference_count": 1,
            "allocation_state": "ACTIVE", "allocation_listing_id": listing_id,
            "listing_allocated_gpu_count": 1, "listing_active_gpu_sum": 1,
        }

    @staticmethod
    def _final(job_id, listing_id):
        return {
            "job_status": "COMPLETED", "job_failure_reason": None,
            "job_id": job_id, "job_listing_id": listing_id,
            "attempt_id": "attempt-1", "event_id": "event-1", "result_id": "result-1",
            "reputation_category": "SUCCESS", "reputation_successful_jobs": 1,
            "reputation_worker_fault_jobs": 0,
            "terminal_at": "2026-01-01T00:00:01Z", "allocation_released_at": "2026-01-01T00:00:01Z",
            "attempt_count": 1, "allocation_count": 1, "outbox_count": 1, "inbox_count": 1,
            "signed_result_count": 1, "reputation_count": 1, "reference_count": 1,
            "inbox_state": "ACCEPTED", "outbox_state": "ACKED", "allocation_state": "RELEASED",
            "listing_allocated_gpu_count": 0, "listing_active_gpu_sum": 0,
            "listing_active_allocation_count": 0,
            "signed_result_verification": {
                "signature_verified_by_production_v1_verifier": True,
                "trusted_key_binding_verified": True, "original_job_attempt_binding_verified": True,
                "protected_reference_outcome_match": True, "job_id": job_id,
                "listing_id": listing_id, "attempt_id": "attempt-1", "event_id": "event-1",
                "result_id": "result-1", "outcome": "SUCCESS", "failure_reason": None,
                "envelope_sha256": "a" * 64, "signed_payload_sha256": "b" * 64,
                "signature_sha256": "c" * 64,
            },
            "once_only_business_effects": {
                "released_once": True, "capacity_matches_active_allocations": True,
                "allocation_rows": 1, "final_allocated_gpu_count": 0, "terminal_effect_count": 1,
                "outbox_effect_count": 1, "outbox_state": "ACKED", "accepted_receipt_count": 1,
                "reputation_contribution_count": 1, "reputation_category": "SUCCESS",
                "protected_outcome": "SUCCESS", "protected_failure_reason": None,
                "reputation_aggregate_delta": {"successful_jobs": 1, "worker_fault_jobs": 0},
            },
        }

    @classmethod
    def _case(cls, name, ids):
        job_id, listing_id = f"job-{name}", f"listing-{name}"
        before = {"job_id": job_id, "job_listing_id": listing_id, "job_status": "QUEUED",
                  "attempt_count": 0, "reference_count": 1, "attempt_id": None,
                  "event_id": None, "inbox_count": 0,
                  "reputation_successful_jobs": 0, "reputation_worker_fault_jobs": 0}
        final = cls._final(job_id, listing_id)
        case = dict(ids, case=name, status="PASS", job_id=job_id, listing_id=listing_id,
                    state_before=before, state_final=final,
                    kill={"service": {"R11-F01": "manager", "R11-F02": "manager",
                                      "R11-F03": "simulator", "R11-F04": "api",
                                      "R11-F05": "api"}[name], "container_id": "container",
                          "process_before": "123 running", "process_after_kill": "0 exited"},
                    recovery_monotonic_seconds=3.5, restarted_container_id="container-new",
                    restarted_process="124 running")
        runnable = cls._runnable(job_id, listing_id)
        predicate = {key: True for key in (
            "job_identity_match", "listing_mapping_match", "attempt_identity_present",
            "event_identity_present", "allocation_mapping_match", "capacity_accounting_match",
            "terminal_effect_absent", "receipt_effect_absent", "reputation_effect_absent",
            "reference_present", "deadline_pair_valid",
        )}
        predicate.update(attempt_count=1, outbox_count=1, active_allocation_count=1,
                         idempotent_admission_count=1)
        boundary = {"phase": "production-simulate-entered", "job_id": job_id}
        if name in {"R11-F01", "R11-F03", "R11-F05"}:
            case.update(state_runnable=runnable, durable_recovery_predicate=predicate,
                        **{"active_execution_boundary" if name == "R11-F03"
                           else "active_simulation_boundary": boundary})
        if name == "R11-F01":
            case.update(attempt_id_after="attempt-1", event_id_after="event-1")
        elif name == "R11-F02":
            before.update(job_status="RUNNING", attempt_id="attempt-1", event_id="event-1",
                          allocation_state="ACTIVE", attempt_count=1)
            case.update(attempt_id_before="attempt-1", event_id_before="event-1",
                        attempt_id_after="attempt-1", event_id_after="event-1",
                        dispatch_ack_withheld_after_kill=True,
                        manager_after_restart={"container_id": "container-new", "process": "124 running"},
                        dispatch_boundary_observation={"phase": "upstream-response",
                            "request_path": "/internal/v1/executions", "upstream_status": 202,
                            "job_id": job_id, "attempt_id": "attempt-1", "outbox_event_id": "event-1"},
                        callback_boundary_observation={"phase": "held-before-upstream",
                            "scenario": name})
        elif name == "R11-F03":
            before.update(job_status="RUNNING", attempt_id="attempt-1", event_id="event-1",
                          attempt_count=1, allocation_count=1, outbox_count=1, inbox_count=0,
                          signed_result_count=0, reputation_count=0, allocation_state="ACTIVE",
                          allocation_listing_id=listing_id, listing_allocated_gpu_count=1,
                          listing_active_gpu_sum=1)
            case.update(attempt_id_before="attempt-1", event_id_before="event-1",
                        state_receipt=copy.deepcopy(final), callback_request_hashes=["d" * 64],
                        callback_hashes_consistent=True, callback_observation_count=1,
                        callback_api_generation="api-generation", callback_scenario=name)
        elif name == "R11-F04":
            before.update(job_status="RUNNING", attempt_id="attempt-1", event_id="event-1",
                          inbox_count=1, result_id="result-1")
            case.update(attempt_id_before="attempt-1", event_id_before="event-1",
                        durable_receipt_before_restart={"result_id": "result-1", "inbox_count": 1,
                            "payload_sha256": "e" * 64},
                        callback_request_hashes=["e" * 64, "e" * 64], callback_hashes_consistent=True,
                        restarted_api_response={"phase": "upstream-response", "upstream_status": 202,
                            "response_receipt_status": "DUPLICATE", "response_result_id": "result-1",
                            "body_sha256": "e" * 64}, first_ack_dropped_status=502,
                        api_generation_before="api-old", api_generation_after="api-new")
        else:
            case.update(idempotent_replay_status=200, same_job_id=True, lost_response_observed=True)
        return case

    @staticmethod
    def _set_outcome(case, outcome, reason):
        status, failure_reason, category, delta = _OUTCOME_DECISIONS[(outcome, reason)]
        before = case["state_before"]
        final = case["state_final"]
        final["job_status"] = status
        final["job_failure_reason"] = failure_reason
        final["reputation_category"] = category
        final["reputation_successful_jobs"] = before["reputation_successful_jobs"] + delta["successful_jobs"]
        final["reputation_worker_fault_jobs"] = before["reputation_worker_fault_jobs"] + delta["worker_fault_jobs"]
        signed = final["signed_result_verification"]
        signed["outcome"] = outcome
        signed["failure_reason"] = reason
        effects = final["once_only_business_effects"]
        effects["protected_outcome"] = outcome
        effects["protected_failure_reason"] = reason
        effects["reputation_category"] = category
        effects["reputation_aggregate_delta"] = delta
        if case.get("case") == "R11-F03":
            case["state_receipt"] = copy.deepcopy(final)

    def _include_expanded_inventory(self):
        for name in EXPANDED_CASES[5:]:
            status = "PASS_SCENARIO_BUDGET_PENDING" if name == "R11-F07" else "PASS"
            case = dict(self.ids, case=name, status=status)
            self.data["cases"].append(case)
            (self.root / (name.lower() + ".json")).write_text(json.dumps(case))
        xml = "".join(
            f'<testcase name="{_JUNIT_NAMES[name]}"/>' for name in EXPANDED_CASES
        )
        self.report.write_text(f"<testsuite>{xml}</testsuite>")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sha, tree = subprocess.check_output(
            ["git", "show", "-s", "--format=%H %T", "HEAD"], text=True
        ).split()
        ids = dict(source_sha=self.sha, tested_commit_sha=self.sha,
                   source_tree=tree, tested_tree=tree, compose_project="fixture")
        cases = []
        for i in range(1, 6):
            case = self._case(f"R11-F0{i}", ids)
            cases.append(case)
            (self.root / f"r11-f0{i}.json").write_text(json.dumps(case))
        self.ids = ids
        self.data = dict(ids, scoped_cleanup="PASS", cleanup_error_types=[], cases=cases)
        xml = "".join(f'<testcase name="{name}"/>' for name in TESTS)
        self.report = self.root / "r11-results.junit.xml"
        self.report.write_text(f"<testsuite>{xml}</testsuite>")

    def verify(self):
        (self.root / "r11-manifest.json").write_text(json.dumps(self.data))
        check(self.root, self.sha, self.sha)

    def _set_revisions(self, source, checkout, source_tree, tested_tree):
        ids = dict(
            source_sha=source,
            tested_commit_sha=checkout,
            source_tree=source_tree,
            tested_tree=tested_tree,
            compose_project="fixture",
        )
        self.data.update(ids)
        for index, case in enumerate(self.data["cases"], start=1):
            case.update(ids)
            (self.root / f"r11-f0{index}.json").write_text(json.dumps(case))

    def test_trial_merge_is_bound_to_source_parent(self):
        source = self.sha
        checkout = "c" * 40
        tested_tree = "d" * 40
        self._set_revisions(source, checkout, self.data["source_tree"], tested_tree)
        (self.root / "r11-manifest.json").write_text(json.dumps(self.data))
        with patch(
            "tools.check_r11_bundle.subprocess.check_output",
            side_effect=[self.data["source_tree"], tested_tree, f"{'e' * 40} {source}"],
        ):
            check(self.root, source, checkout)

    def test_trial_merge_rejects_wrong_source_parent(self):
        source = self.sha
        checkout = "c" * 40
        tested_tree = "d" * 40
        self._set_revisions(source, checkout, self.data["source_tree"], tested_tree)
        (self.root / "r11-manifest.json").write_text(json.dumps(self.data))
        with patch(
            "tools.check_r11_bundle.subprocess.check_output",
            side_effect=[self.data["source_tree"], tested_tree, f"{source} {'e' * 40}"],
        ), self.assertRaisesRegex(ValueError, "not the trial merge"):
            check(self.root, source, checkout)

    def test_verified_protected_outcomes_accept_success_worker_fault_and_job_fault(self):
        for outcome, reason in (("SUCCESS", None), ("FAILED", "WORKER_FAULT"),
                                ("FAILED", "JOB_FAULT")):
            with self.subTest(outcome=outcome, reason=reason):
                case = self._case("R11-F01", self.ids)
                self._set_outcome(case, outcome, reason)
                _check_case_evidence(case)

    def test_legacy_outcome_uses_verified_signature_without_duplicate_effect_fields(self):
        case = self._case("R11-F01", self.ids)
        effects = case["state_final"]["once_only_business_effects"]
        effects.pop("protected_outcome")
        effects.pop("protected_failure_reason")
        _check_case_evidence(case)

    def test_terminal_and_reputation_evidence_must_match_verified_outcome(self):
        mutations = (
            ("job_status", "FAILED", "terminal status or failure reason"),
            ("job_failure_reason", "WORKER_FAULT", "terminal status or failure reason"),
            ("reputation_category", "NONE", "reputation category"),
        )
        for field, value, message in mutations:
            with self.subTest(field=field):
                case = self._case("R11-F01", self.ids)
                final = case["state_final"]
                final[field] = value
                if field == "reputation_category":
                    final["once_only_business_effects"]["reputation_category"] = value
                with self.assertRaisesRegex(ValueError, message):
                    _check_case_evidence(case)

    def test_reputation_delta_must_match_signed_outcome_and_database_aggregates(self):
        case = self._case("R11-F01", self.ids)
        case["state_final"]["once_only_business_effects"]["reputation_aggregate_delta"] = {
            "successful_jobs": 0, "worker_fault_jobs": 1,
        }
        with self.assertRaisesRegex(ValueError, "reputation delta"):
            _check_case_evidence(case)

        case = self._case("R11-F01", self.ids)
        case["state_final"]["reputation_successful_jobs"] = 0
        with self.assertRaisesRegex(ValueError, "database reputation aggregate delta"):
            _check_case_evidence(case)

    def test_unsupported_or_contradictory_signed_outcome_is_rejected(self):
        case = self._case("R11-F01", self.ids)
        case["state_final"]["signed_result_verification"]["outcome"] = "FAILED"
        case["state_final"]["signed_result_verification"]["failure_reason"] = "SYSTEM_FAULT"
        with self.assertRaisesRegex(ValueError, "unsupported verified protected outcome"):
            _check_case_evidence(case)

    def test_f02_final_attempt_and_event_must_remain_bound_to_original(self):
        for key in ("attempt_id", "event_id"):
            with self.subTest(identity=key):
                case = self._case("R11-F02", self.ids)
                changed = f"changed-{key}"
                case["state_final"][key] = changed
                case["state_final"]["signed_result_verification"][key] = changed
                with self.assertRaisesRegex(ValueError, f"F02 final {key} identity changed"):
                    _check_case_evidence(case)

    def test_f02_rejects_missing_identity_even_when_later_fields_match(self):
        case = self._case("R11-F02", self.ids)
        case["state_before"]["attempt_id"] = None
        with self.assertRaisesRegex(ValueError, "F02 pre-restart state attempt_id identity is absent"):
            _check_case_evidence(case)

    def test_f03_receipt_attempt_event_and_result_are_bound_to_final(self):
        for key in ("attempt_id", "event_id", "result_id"):
            with self.subTest(identity=key):
                case = self._case("R11-F03", self.ids)
                changed = f"changed-{key}"
                case["state_final"][key] = changed
                case["state_final"]["signed_result_verification"][key] = changed
                message = (
                    f"F03 {key} identity changed"
                    if key != "result_id"
                    else "F03 receipt-to-final result identity"
                )
                with self.assertRaisesRegex(ValueError, message):
                    _check_case_evidence(case)

    def test_f03_requires_nonempty_result_identity_in_receipt(self):
        case = self._case("R11-F03", self.ids)
        case["state_receipt"]["result_id"] = None
        with self.assertRaisesRegex(ValueError, "F03 accepted receipt result_id identity is absent"):
            _check_case_evidence(case)

    def test_f04_requires_nonempty_durable_receipt_identity(self):
        case = self._case("R11-F04", self.ids)
        case["durable_receipt_before_restart"]["result_id"] = None
        with self.assertRaisesRegex(ValueError, "F04 durable receipt result_id identity is absent"):
            _check_case_evidence(case)

    def test_f04_final_identity_must_match_original_execution_and_receipt(self):
        for key in ("attempt_id", "event_id", "result_id"):
            with self.subTest(identity=key):
                case = self._case("R11-F04", self.ids)
                changed = f"changed-{key}"
                case["state_final"][key] = changed
                case["state_final"]["signed_result_verification"][key] = changed
                with self.assertRaisesRegex(ValueError, f"F04 final {key} identity differs"):
                    _check_case_evidence(case)

    def test_expanded_bundle_inventory_is_supported_and_labeled(self):
        self._include_expanded_inventory()
        output = io.StringIO()
        with redirect_stdout(output):
            self.verify()
        self.assertIn("detailed scenario oracles cover F01-F05 only", output.getvalue())
        self.assertIn("F07 budget remains pending", output.getvalue())
        self.assertIn("this is not runtime acceptance", output.getvalue())

    def test_expanded_bundle_rejects_failed_or_incomplete_case_inventory(self):
        self._include_expanded_inventory()
        self.data["cases"][-1]["status"] = "FAIL"
        with self.assertRaisesRegex(ValueError, "R11-F08 status must be PASS"):
            self.verify()

        self.data["cases"][-1]["status"] = "PASS"
        self.data["cases"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete recovery case inventory"):
            self.verify()

    def test_budget_pending_status_is_only_accepted_for_f07(self):
        self._include_expanded_inventory()
        case = next(case for case in self.data["cases"] if case["case"] == "R11-F06")
        case["status"] = "PASS_SCENARIO_BUDGET_PENDING"
        with self.assertRaisesRegex(ValueError, "R11-F06 status must be PASS"):
            self.verify()

    def test_expanded_manifest_rejects_unrecognized_case(self):
        self._include_expanded_inventory()
        case = dict(self.ids, case="R11-F09", status="PASS")
        self.data["cases"].append(case)
        with self.assertRaisesRegex(ValueError, "case inventory"):
            self.verify()

    def test_expanded_junit_rejects_skipped_case(self):
        self._include_expanded_inventory()
        first = f'<testcase name="{_JUNIT_NAMES[EXPANDED_CASES[0]]}"/>'
        self.report.write_text(self.report.read_text().replace(
            first, first.replace("/>", "><skipped/></testcase>")
        ))
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_expanded_junit_rejects_unknown_case(self):
        self._include_expanded_inventory()
        self.report.write_text(self.report.read_text().replace(
            "</testsuite>", '<testcase name="unexpected"/></testsuite>'
        ))
        with self.assertRaisesRegex(ValueError, "unexpected or incomplete JUnit"):
            self.verify()

    def test_complete_then_skipped(self):
        self.verify()
        self.report.write_text(self.report.read_text().replace(
            "/>", "><skipped/></testcase>", 1))
        with self.assertRaises(subprocess.CalledProcessError):
            self.verify()

    def test_stale_case(self):
        self.data["cases"][0]["tested_tree"] = "0" * 40
        with self.assertRaisesRegex(ValueError, "provenance"):
            self.verify()

    def test_failed_cleanup(self):
        self.data["cleanup_error_types"].append("TimeoutError")
        with self.assertRaisesRegex(ValueError, "cleanup"):
            self.verify()

    def test_missing_case(self):
        self.data["cases"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.verify()

    def test_altered_file(self):
        (self.root / "r11-f05.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.verify()

    def test_pass_without_recovery_observation_is_rejected(self):
        self.data["cases"][0].pop("active_simulation_boundary")
        (self.root / "r11-f01.json").write_text(json.dumps(self.data["cases"][0]))
        with self.assertRaisesRegex(ValueError, "simulation boundary"):
            self.verify()

    def test_each_case_requires_its_scenario_observation(self):
        missing_fields = (
            "durable_recovery_predicate",
            "dispatch_boundary_observation",
            "callback_request_hashes",
            "restarted_api_response",
            "idempotent_replay_status",
        )
        for case, field in zip(self.data["cases"], missing_fields):
            with self.subTest(case=case["case"], field=field):
                incomplete = copy.deepcopy(case)
                incomplete.pop(field)
                with self.assertRaisesRegex(ValueError, "scenario evidence"):
                    _check_case_evidence(incomplete)
