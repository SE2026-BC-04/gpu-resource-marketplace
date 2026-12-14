"""Synthetic evidence parser tests. No process recovery is exercised."""
import json
import copy
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from tools.check_r11_bundle import TESTS, _check_case_evidence, check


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
            "job_status": "COMPLETED", "job_id": job_id, "job_listing_id": listing_id,
            "attempt_id": "attempt-1", "event_id": "event-1", "result_id": "result-1",
            "reputation_category": "SUCCESS",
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
                "result_id": "result-1",
                "envelope_sha256": "a" * 64, "signed_payload_sha256": "b" * 64,
                "signature_sha256": "c" * 64,
            },
            "once_only_business_effects": {
                "released_once": True, "capacity_matches_active_allocations": True,
                "allocation_rows": 1, "final_allocated_gpu_count": 0, "terminal_effect_count": 1,
                "outbox_effect_count": 1, "outbox_state": "ACKED", "accepted_receipt_count": 1,
                "reputation_contribution_count": 1, "reputation_category": "SUCCESS",
            },
        }

    @classmethod
    def _case(cls, name, ids):
        job_id, listing_id = f"job-{name}", f"listing-{name}"
        before = {"job_id": job_id, "job_listing_id": listing_id, "job_status": "QUEUED",
                  "attempt_count": 0, "reference_count": 1, "attempt_id": None,
                  "event_id": None, "inbox_count": 0}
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
            case.update(attempt_id_after="attempt-1", event_id_after="event-1",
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
            case.update(state_receipt=final, callback_request_hashes=["d" * 64],
                        callback_hashes_consistent=True, callback_observation_count=1,
                        callback_api_generation="api-generation", callback_scenario=name)
        elif name == "R11-F04":
            before.update(job_status="RUNNING", attempt_id="attempt-1", event_id="event-1",
                          inbox_count=1, result_id="result-1")
            case.update(durable_receipt_before_restart={"result_id": "result-1", "inbox_count": 1,
                            "payload_sha256": "e" * 64},
                        callback_request_hashes=["e" * 64, "e" * 64], callback_hashes_consistent=True,
                        restarted_api_response={"phase": "upstream-response", "upstream_status": 202,
                            "response_receipt_status": "DUPLICATE", "response_result_id": "result-1",
                            "body_sha256": "e" * 64}, first_ack_dropped_status=502,
                        api_generation_before="api-old", api_generation_after="api-new")
        else:
            case.update(idempotent_replay_status=200, same_job_id=True, lost_response_observed=True)
        return case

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
