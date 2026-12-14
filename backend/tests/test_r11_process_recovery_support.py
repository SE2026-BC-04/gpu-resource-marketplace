"""Unit checks for the non-root bind mounts used by the R11 E2E harness."""

from __future__ import annotations

import hashlib
import json
import socket
import stat
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

import pytest

from tools.r11_fault_proxy import R11FaultProxy, _Barrier, _select_simulator_upstream
from tools.r11_process_recovery import (
    _MANAGER_SIGNER_PROBE,
    _PROXY_CONTROL_PROBE,
    _R04_DIAGNOSTIC_PREFIX,
    _arm_execution_success_barrier,
    _callback_observations_for_scenario,
    _execute_case,
    _execution_ack_for_scenario,
    _f06_backpressure_observation,
    _make_container_readable_profile,
    _r04_finalization_diagnostic,
    _R11Runtime,
    _RemoteProxyState,
    _remove_r11_test_material,
    _safe_callback_observations,
)


def test_generated_runtime_profile_is_readable_by_nonroot_container_uid(tmp_path):
    profile = tmp_path / "runtime.test-profile.json"
    profile.write_text('{"profile":"TEST_PROFILE"}', encoding="utf-8")
    profile.chmod(stat.S_IRUSR | stat.S_IWUSR)

    _make_container_readable_profile(profile)

    mode = stat.S_IMODE(profile.stat().st_mode)
    assert mode == 0o644
    assert mode & stat.S_IROTH
    assert not mode & stat.S_IWOTH


def test_manager_signer_probe_uses_production_readiness_path():
    compile(_MANAGER_SIGNER_PROBE, "<r11-manager-signer-probe>", "exec")
    assert "PostgresActiveWorkerKeyReadV1" in _MANAGER_SIGNER_PROBE
    assert "SignerProofHttpTransport" in _MANAGER_SIGNER_PROBE
    assert "SignerReadinessVerifier" in _MANAGER_SIGNER_PROBE
    assert "type(error).__name__" in _MANAGER_SIGNER_PROBE
    assert "type(current).__name__" in _MANAGER_SIGNER_PROBE
    assert "socket.create_connection" in _MANAGER_SIGNER_PROBE
    assert "getattr(current, 'errno', None)" in _MANAGER_SIGNER_PROBE
    assert "target.hostname" in _MANAGER_SIGNER_PROBE
    assert "print(error)" not in _MANAGER_SIGNER_PROBE


def test_r11_fault_proxy_is_reachable_inside_the_disposable_compose_network():
    root = Path(__file__).resolve().parents[2]
    overlay = (root / "compose.r11-process-recovery-test.yaml").read_text(encoding="utf-8")
    harness = (root / "tools/r11_process_recovery.py").read_text(encoding="utf-8")

    assert "  r11-proxy:" in overlay
    assert "  simulator-secondary:" in overlay
    assert "R11_PROXY_SECONDARY_WORKER_ID" in overlay
    assert "R11_SECONDARY_SIGNER_BUNDLE_HOST_PATH" in overlay
    assert "networks: [app]" in overlay
    assert "http://r11-proxy:8080" in harness
    assert "host.docker.internal" not in overlay
    assert "R11_HOST_GATEWAY" not in harness
    assert "r11_simulator_entry.py" in overlay
    shim = (root / "tools/r11_simulator_entry.py").read_text(encoding="utf-8")
    assert "runtime_composition.simulate = _r11_observed_simulate" in shim
    assert "frame.f_code is _production_simulate.__code__" in shim
    assert "sys.settrace(_r11_simulation_trace)" in shim
    compile((root / "tools/r11_simulator_entry.py").read_text(encoding="utf-8"),
            "<r11-simulator-entry>", "exec")


def test_r11_proxy_control_stays_internal_and_is_token_protected():
    root = Path(__file__).resolve().parents[2]
    overlay = (root / "compose.r11-process-recovery-test.yaml").read_text(encoding="utf-8")
    harness = (root / "tools/r11_process_recovery.py").read_text(encoding="utf-8")
    proxy = (root / "tools/r11_fault_proxy.py").read_text(encoding="utf-8")

    assert "ports:" not in overlay
    assert "127.0.0.1:8081" in harness
    assert "self.execution_state.configure(proxy_control_token)" in harness
    assert "control_port: int = 8081" in proxy
    assert "R11_PROXY_CONTROL_TOKEN" in overlay
    assert '"R11_PROXY_CONTROL_TOKEN": proxy_control_token' in harness
    assert '"R11_PROXY_CONTROL_URL"' in harness
    assert '"r11-proxy", "python", "-c", _PROXY_CONTROL_PROBE' in harness
    assert "_RemoteProxyState" in harness
    compile(_PROXY_CONTROL_PROBE, "<r11-proxy-control-probe>", "exec")


def test_remote_proxy_state_uses_scoped_control_callback():
    calls = []

    def control(channel, method, action, token, payload):
        calls.append((channel, method, action, token, payload))
        if action == "wait-reached":
            return {"reached": True}
        if action == "wait-callback-duplicate":
            return {"matched": True, "observation_count": 2}
        if action == "state":
            return {
                "observations": [{"body_bytes": 12}],
                "observation_count": 1,
                "observations_truncated": False,
                "body_sha256_first": None,
                "body_sha256_consistent": True,
            }
        return {"ok": True}

    state = _RemoteProxyState("callback", control)
    state.configure("synthetic-r11-token")
    state.arm("hold-callback-ack")
    state.wait_reached()
    state.wait_for_duplicate_response("33333333-3333-4333-8333-333333333333", timeout=10.0)
    state.release.set()

    assert state.snapshot() == {
        "observations": [{"body_bytes": 12}],
        "observation_count": 1,
        "observations_truncated": False,
        "body_sha256_first": None,
        "body_sha256_consistent": True,
    }
    assert calls == [
        ("callback", "POST", "arm", "synthetic-r11-token", {"mode": "hold-callback-ack"}),
        ("callback", "POST", "wait-reached", "synthetic-r11-token", {"timeout": 30.0}),
        ("callback", "POST", "wait-callback-duplicate", "synthetic-r11-token",
         {"result_id": "33333333-3333-4333-8333-333333333333", "timeout": 10.0}),
        ("callback", "POST", "release", "synthetic-r11-token", {}),
        ("callback", "GET", "state", "synthetic-r11-token", {}),
    ]


def test_proxy_control_exec_keeps_token_out_of_docker_arguments():
    runtime = object.__new__(_R11Runtime)
    captured = {}

    def compose(*args, process_env=None):
        captured["args"] = args
        captured["env"] = process_env
        return subprocess.CompletedProcess(args, 0, stdout='{"status":200,"body":{"armed":true}}', stderr="")

    runtime._compose = compose
    runtime._require = lambda result, _label: result

    response = runtime._proxy_control_request(
        "dispatch", "POST", "arm", "synthetic-r11-control-token", {"mode": "hold-dispatch-ack"}
    )

    assert response == {"armed": True}
    assert "r11-proxy" in captured["args"]
    assert "R11_PROXY_CONTROL_TOKEN" in captured["args"]
    assert "synthetic-r11-control-token" not in captured["args"]
    assert captured["env"]["R11_PROXY_CONTROL_URL"].startswith("http://127.0.0.1:8081/")
    assert captured["env"]["R11_PROXY_CONTROL_TOKEN"] == "synthetic-r11-control-token"


def test_proxy_control_exec_allows_api_generation_binding():
    runtime = object.__new__(_R11Runtime)
    captured = {}

    def compose(*args, process_env=None):
        captured["args"] = args
        captured["env"] = process_env
        return subprocess.CompletedProcess(
            args, 0, stdout='{"status":200,"body":{"configured":true}}', stderr=""
        )

    runtime._compose = compose
    runtime._require = lambda result, _label: result
    generation = "api-container:123:0123456789abcdef"

    response = runtime._proxy_control_request(
        "callback", "POST", "set-api-generation", "synthetic-r11-control-token",
        {"generation": generation},
    )

    assert response == {"configured": True}
    assert captured["env"]["R11_PROXY_CONTROL_URL"].endswith(
        "/callback/set-api-generation"
    )
    assert captured["env"]["R11_PROXY_CONTROL_PAYLOAD"] == json.dumps(
        {"generation": generation}, separators=(",", ":")
    )


def test_once_only_business_failure_names_the_failed_durable_invariant():
    runtime = object.__new__(_R11Runtime)
    state = {
        "job_status": "COMPLETED",
        "terminal_at": "terminal",
        "attempt_count": 2,
        "allocation_count": 1,
        "outbox_count": 1,
        "inbox_count": 1,
        "signed_result_count": 1,
        "reputation_count": 1,
        "reference_count": 1,
        "outbox_state": "ACKED",
        "inbox_state": "ACCEPTED",
        "allocation_state": "RELEASED",
        "allocation_released_at": "released",
        "listing_allocated_gpu_count": 0,
        "listing_active_gpu_sum": 0,
        "listing_active_allocation_count": 0,
        "listing_total_gpu_count": 1,
        "reputation_successful_jobs": 1,
        "reputation_worker_fault_jobs": 0,
        "reputation_category": "SUCCESS",
    }

    with pytest.raises(AssertionError, match="invariant failed: attempt_count"):
        runtime._assert_once_only_business_effects(
            state,
            reputation_before={"successful_jobs": 0, "worker_fault_jobs": 0},
            signed_result_verification=_verified_result("SUCCESS", None),
        )


def _verified_result(outcome, failure_reason):
    return {
        "signature_verified_by_production_v1_verifier": True,
        "protected_reference_outcome_match": True,
        "outcome": outcome,
        "failure_reason": failure_reason,
    }


def _once_only_state(status, failure_reason, category, reputation_delta):
    return {
        "job_status": status, "job_failure_reason": failure_reason,
        "terminal_at": "terminal", "attempt_count": 1,
        "allocation_count": 1, "outbox_count": 1, "inbox_count": 1,
        "signed_result_count": 1, "reputation_count": 1, "reference_count": 1,
        "outbox_state": "ACKED", "inbox_state": "ACCEPTED",
        "allocation_state": "RELEASED", "allocation_released_at": "released",
        "listing_allocated_gpu_count": 0, "listing_active_gpu_sum": 0,
        "listing_active_allocation_count": 0, "listing_total_gpu_count": 1,
        "reputation_successful_jobs": reputation_delta["successful_jobs"],
        "reputation_worker_fault_jobs": reputation_delta["worker_fault_jobs"],
        "reputation_category": category,
    }


@pytest.mark.parametrize(
    ("outcome", "failure_reason", "status", "category", "delta"),
    [
        ("SUCCESS", None, "COMPLETED", "SUCCESS", {"successful_jobs": 1, "worker_fault_jobs": 0}),
        ("FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT", {"successful_jobs": 0, "worker_fault_jobs": 1}),
        ("FAILED", "JOB_FAULT", "FAILED", "NONE", {"successful_jobs": 0, "worker_fault_jobs": 0}),
    ],
)
def test_once_only_reputation_delta_matches_verified_signed_outcome(
    outcome, failure_reason, status, category, delta
):
    runtime = object.__new__(_R11Runtime)
    state = _once_only_state(status, failure_reason, category, delta)

    observed = runtime._assert_once_only_business_effects(
        state,
        reputation_before={"successful_jobs": 0, "worker_fault_jobs": 0},
        signed_result_verification=_verified_result(outcome, failure_reason),
    )

    assert observed["reputation_category"] == category
    assert observed["reputation_aggregate_delta"] == delta
    assert observed["protected_outcome"] == outcome


@pytest.mark.parametrize(
    "outcomes",
    [
        (("SUCCESS", None), ("FAILED", "WORKER_FAULT")),
        (("SUCCESS", None), ("FAILED", "JOB_FAULT")),
        (("FAILED", "WORKER_FAULT"), ("FAILED", "JOB_FAULT")),
    ],
)
def test_f06_once_only_oracle_accepts_mixed_outcomes_across_two_jobs(outcomes):
    runtime = object.__new__(_R11Runtime)
    expected_categories = {
        ("SUCCESS", None): ("COMPLETED", "SUCCESS", {"successful_jobs": 1, "worker_fault_jobs": 0}),
        ("FAILED", "WORKER_FAULT"): ("FAILED", "WORKER_FAULT", {"successful_jobs": 0, "worker_fault_jobs": 1}),
        ("FAILED", "JOB_FAULT"): ("FAILED", "NONE", {"successful_jobs": 0, "worker_fault_jobs": 0}),
    }
    observed_deltas = []
    for outcome, failure_reason in outcomes:
        status, category, delta = expected_categories[(outcome, failure_reason)]
        state = _once_only_state(status, failure_reason, category, delta)
        observed = runtime._assert_once_only_business_effects(
            state,
            reputation_before={"successful_jobs": 0, "worker_fault_jobs": 0},
            signed_result_verification=_verified_result(outcome, failure_reason),
        )
        observed_deltas.append(observed["reputation_aggregate_delta"])

    assert observed_deltas == [expected_categories[outcome][2] for outcome in outcomes]


def test_durable_runnable_failure_records_exact_predicates_and_safe_state():
    written = []
    runtime = SimpleNamespace(
        _submission_count=lambda _key: 1,
        _write_case=written.append,
        _json_state=_R11Runtime._json_state,
    )
    state = {
        "job_id": "job-id",
        "job_listing_id": "listing-id",
        "job_status": "RUNNING",
        "terminal_at": None,
        "started_at": "started",
        "attempt_count": 1,
        "allocation_count": 2,
        "outbox_count": 1,
        "inbox_count": 0,
        "signed_result_count": 0,
        "reputation_count": 0,
        "reference_count": 1,
        "allocation_state": "ACTIVE",
        "allocation_listing_id": "listing-id",
        "allocation_gpu_count": 1,
        "outbox_state": "CLAIMED",
        "listing_allocated_gpu_count": 1,
        "listing_active_gpu_sum": 1,
        "listing_active_allocation_count": 1,
        "listing_total_gpu_count": 1,
        "attempt_id": "attempt-id",
        "event_id": "event-id",
        "finish_due_at": datetime(2026, 1, 1, tzinfo=UTC),
        "hard_deadline_at": datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=120),
        "outbox_delivery_attempts": 0,
    }

    with pytest.raises(AssertionError, match="failed predicates: one_allocation"):
        _R11Runtime._assert_durable_runnable(
            runtime, state, job_id="job-id", listing_id="listing-id", idempotency_key="key"
        )

    assert written == [{
        "case": "R11 durable runnable predicate diagnostic",
        "status": "FAIL",
        "job_id": "job-id",
        "listing_id": "listing-id",
        "failed_predicates": ["one_allocation"],
        "state": _R11Runtime._json_state(state),
    }]


def test_r11_cleanup_removes_nested_test_signer_material(tmp_path):
    generated = tmp_path / "generated"
    nested = generated / "secondary-worker"
    nested.mkdir(parents=True)
    (nested / "registration.json").write_text("test-only material", encoding="utf-8")
    env_file = tmp_path / "r11.env"
    env_file.write_text("TEST_ONLY=1\n", encoding="utf-8")

    _remove_r11_test_material(generated, env_file)

    assert not generated.exists()
    assert not env_file.exists()


def test_r11_case_artifact_retains_only_allowlisted_invariant_diagnostics():
    written = []
    runtime = SimpleNamespace(_write_case=written.append)
    message = (
        "R210 once-only terminal, release, capacity, Inbox or Outbox invariant failed: "
        "attempt_count, allocation_count"
    )

    def fail_case():
        raise AssertionError(message)

    with pytest.raises(AssertionError, match="attempt_count, allocation_count"):
        _execute_case(runtime, "R11-F02", fail_case)

    assert written == [{
        "case": "R11-F02",
        "status": "FAIL",
        "error_type": "AssertionError",
        "failed_invariants": "attempt_count, allocation_count",
    }]


def test_r04_finalization_diagnostic_accepts_original_on_time_receipt():
    deadline = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    running = {"attempt_id": "attempt-1", "event_id": "event-1"}
    receipt = {"result_id": "result-1"}
    final = {
        "job_status": "COMPLETED",
        "job_failure_reason": None,
        "attempt_id": "attempt-1",
        "event_id": "event-1",
        "result_id": "result-1",
        "inbox_received_at": deadline - timedelta(microseconds=1),
        "hard_deadline_at": deadline,
        "signed_result_verification": {
            **_verified_result("SUCCESS", None),
            "result_id": "result-1",
        },
        "once_only_business_effects": {
            "reputation_category": "SUCCESS",
            "reputation_aggregate_delta": {"successful_jobs": 1, "worker_fault_jobs": 0},
        },
    }

    diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)

    assert diagnostic["failed_predicates"] == []
    assert diagnostic["observed"]["inbox_received_at"] == (
        deadline - timedelta(microseconds=1)
    ).isoformat()


def test_r04_finalization_diagnostic_compares_result_uuid_representations_by_identity():
    deadline = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    result_id = UUID("2f6f2db1-d5c1-4d2b-9641-d67eb77c8322")
    running = {"attempt_id": "attempt-1", "event_id": "event-1"}
    receipt = {"result_id": result_id}
    final = {
        "job_status": "COMPLETED",
        "job_failure_reason": None,
        "attempt_id": "attempt-1",
        "event_id": "event-1",
        "result_id": result_id,
        "inbox_received_at": deadline - timedelta(microseconds=1),
        "hard_deadline_at": deadline,
        "signed_result_verification": {
            **_verified_result("SUCCESS", None),
            "result_id": str(result_id),
        },
        "once_only_business_effects": {
            "reputation_category": "SUCCESS",
            "reputation_aggregate_delta": {"successful_jobs": 1, "worker_fault_jobs": 0},
        },
    }

    diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)

    assert diagnostic["failed_predicates"] == []
    assert diagnostic["expected"]["result_id"] == str(result_id)


@pytest.mark.parametrize(
    ("outcome", "failure_reason", "job_status", "category", "reputation_delta"),
    [
        ("SUCCESS", None, "COMPLETED", "SUCCESS", {"successful_jobs": 1, "worker_fault_jobs": 0}),
        ("FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT", {"successful_jobs": 0, "worker_fault_jobs": 1}),
        ("FAILED", "JOB_FAULT", "FAILED", "NONE", {"successful_jobs": 0, "worker_fault_jobs": 0}),
    ],
)
def test_r04_finalization_diagnostic_accepts_each_protected_reference_outcome(
    outcome, failure_reason, job_status, category, reputation_delta
):
    deadline = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    running = {"attempt_id": "attempt-1", "event_id": "event-1"}
    receipt = {"result_id": "result-1"}
    final = {
        "job_status": job_status,
        "job_failure_reason": failure_reason,
        "attempt_id": "attempt-1",
        "event_id": "event-1",
        "result_id": "result-1",
        "inbox_received_at": deadline - timedelta(microseconds=1),
        "hard_deadline_at": deadline,
        "signed_result_verification": {
            "signature_verified_by_production_v1_verifier": True,
            "protected_reference_outcome_match": True,
            "outcome": outcome,
            "failure_reason": failure_reason,
            "result_id": "result-1",
        },
        "once_only_business_effects": {
            "reputation_category": category,
            "reputation_aggregate_delta": reputation_delta,
        },
    }

    diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)

    assert diagnostic["failed_predicates"] == []
    assert diagnostic["expected"]["outcome"] == outcome
    assert diagnostic["expected"]["failure_reason"] == failure_reason
    assert diagnostic["expected"]["job_status"] == job_status
    assert diagnostic["expected"]["job_failure_reason"] == failure_reason
    assert diagnostic["expected"]["reputation_category"] == category
    assert diagnostic["expected"]["reputation_aggregate_delta"] == reputation_delta


@pytest.mark.parametrize(
    ("field", "value", "failed_predicate"),
    [
        ("job_status", "FAILED", "terminal_mapping_matches_protected_outcome"),
        ("job_failure_reason", "JOB_FAULT", "terminal_mapping_matches_protected_outcome"),
    ],
)
def test_r04_finalization_diagnostic_rejects_terminal_mapping_drift(field, value, failed_predicate):
    deadline = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    running = {"attempt_id": "attempt-1", "event_id": "event-1"}
    receipt = {"result_id": "result-1"}
    final = {
        "job_status": "COMPLETED",
        "job_failure_reason": None,
        "attempt_id": "attempt-1",
        "event_id": "event-1",
        "result_id": "result-1",
        "inbox_received_at": deadline - timedelta(microseconds=1),
        "hard_deadline_at": deadline,
        "signed_result_verification": {
            **_verified_result("SUCCESS", None),
            "result_id": "result-1",
        },
        "once_only_business_effects": {
            "reputation_category": "SUCCESS",
            "reputation_aggregate_delta": {"successful_jobs": 1, "worker_fault_jobs": 0},
        },
    }
    final[field] = value

    diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)

    assert diagnostic["failed_predicates"] == [failed_predicate]


def test_r04_failure_artifact_identifies_only_failed_allowlisted_predicates():
    written = []
    runtime = SimpleNamespace(_write_case=written.append)
    deadline = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    running = {"attempt_id": "attempt-1", "event_id": "event-1"}
    receipt = {"result_id": "result-1"}
    final = {
        "job_status": "FAILED",
        "job_failure_reason": "SYSTEM_FAULT",
        "attempt_id": "attempt-1",
        "event_id": "event-1",
        "result_id": "different-result",
        "inbox_received_at": deadline + timedelta(microseconds=1),
        "hard_deadline_at": deadline,
        "signed_result_verification": {
            **_verified_result("SUCCESS", None),
            "result_id": "different-result",
        },
        "once_only_business_effects": {
            "reputation_category": "SUCCESS",
            "reputation_aggregate_delta": {"successful_jobs": 1, "worker_fault_jobs": 0},
        },
    }
    diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)

    def fail_case():
        raise AssertionError(
            _R04_DIAGNOSTIC_PREFIX
            + json.dumps(diagnostic, sort_keys=True, separators=(",", ":"))
        )

    with pytest.raises(AssertionError, match="R04 authoritative on-time receipt"):
        _execute_case(runtime, "R04-RESTART-AFTER-DEADLINE", fail_case)

    assert written == [{
        "case": "R04-RESTART-AFTER-DEADLINE",
        "status": "FAIL",
        "error_type": "AssertionError",
        "finalization_diagnostic": {
            **diagnostic,
            "failed_predicates": [
                "accepted_signed_result_matches_original_result",
                "terminal_mapping_matches_protected_outcome",
                "result_identity_preserved",
                "authoritative_inbox_time_before_deadline",
            ],
        },
    }]


def test_f06_accepts_bounded_backpressure_with_durable_job_still_queued():
    states = (
        {
            "job_status": "RUNNING", "attempt_count": 1, "allocation_count": 1,
            "outbox_count": 1, "outbox_state": "CLAIMED", "terminal_at": None,
            "worker_id": "worker-1",
        },
        {
            "job_status": "QUEUED", "attempt_count": 0, "allocation_count": 0,
            "outbox_count": 0, "outbox_state": None, "terminal_at": None,
            "worker_id": "worker-2",
        },
    )

    assert _f06_backpressure_observation(states, outbox_limit=1) == {
        "claimed_outbox_operations": 1,
        "pending_outbox_operations": 0,
        "queued_before_allocation": 1,
        "durable_backlog_operations": 1,
    }


def test_f06_accepts_pending_outbox_backlog_and_rejects_excess_claims():
    claimed = {
        "job_status": "RUNNING", "attempt_count": 1, "allocation_count": 1,
        "outbox_count": 1, "outbox_state": "CLAIMED", "terminal_at": None,
    }
    pending = {
        "job_status": "RUNNING", "attempt_count": 1, "allocation_count": 1,
        "outbox_count": 1, "outbox_state": "PENDING", "terminal_at": None,
    }

    assert _f06_backpressure_observation((claimed, pending), outbox_limit=1) == {
        "claimed_outbox_operations": 1,
        "pending_outbox_operations": 1,
        "queued_before_allocation": 0,
        "durable_backlog_operations": 1,
    }
    assert _f06_backpressure_observation((claimed, claimed), outbox_limit=1) is None


def test_f06_execution_ack_selection_ignores_signer_proof_response():
    observations = [
        {
            "scenario": "R11-F06",
            "phase": "upstream-response",
            "request_path": "/internal/v1/signer-proof",
            "upstream_status": 200,
        },
        {
            "scenario": "R11-F06",
            "phase": "upstream-response",
            "request_path": "/internal/v1/executions",
            "upstream_status": 202,
        },
    ]

    assert _execution_ack_for_scenario(observations, "R11-F06") == observations[1]


@pytest.mark.parametrize("scenario", ["R11-F06", "R11-F07"])
def test_f06_f07_dispatch_barrier_is_scoped_to_execution_path(scenario):
    calls = []

    class DispatchState:
        def arm(self, mode, *, scenario=None, expected_path=None):
            calls.append((mode, scenario, expected_path))

    state = DispatchState()
    _arm_execution_success_barrier(state, scenario=scenario)

    assert calls == [(
        "hold-dispatch-success",
        scenario,
        "/internal/v1/executions",
    )]


def test_r11_secondary_simulator_routing_requires_exact_worker_identity():
    primary = ("simulator", 8080)
    secondary = ("simulator-secondary", 8080)
    worker_id = "2f1a2b3c-4d5e-4f60-8a7b-9c0d1e2f3a4b"

    assert _select_simulator_upstream(
        "/internal/v1/executions",
        json.dumps({"worker_id": worker_id}).encode(),
        primary=primary,
        secondary=secondary,
        secondary_worker_id=worker_id,
    ) == secondary
    assert _select_simulator_upstream(
        "/internal/v1/signer-proof",
        json.dumps({"worker_id": worker_id}).encode(),
        primary=primary,
        secondary=secondary,
        secondary_worker_id=worker_id,
    ) == secondary
    assert _select_simulator_upstream(
        "/internal/v1/executions",
        json.dumps({"worker_id": worker_id.upper()}).encode(),
        primary=primary,
        secondary=secondary,
        secondary_worker_id=worker_id,
    ) == primary
    assert _select_simulator_upstream(
        "/internal/v1/results/callback",
        json.dumps({"worker_id": worker_id}).encode(),
        primary=primary,
        secondary=secondary,
        secondary_worker_id=worker_id,
    ) == primary


def test_failed_r11_case_releases_all_fault_barriers():
    written = []

    class Release:
        def __init__(self):
            self.calls = 0

        def set(self):
            self.calls += 1

    runtime = SimpleNamespace(
        _write_case=written.append,
        dispatch_state=SimpleNamespace(release=Release()),
        callback_state=SimpleNamespace(release=Release()),
        execution_state=SimpleNamespace(release=Release()),
    )

    def fail_case():
        raise RuntimeError("synthetic case failure")

    with pytest.raises(RuntimeError, match="synthetic case failure"):
        _execute_case(runtime, "R11-F06", fail_case)

    assert [state.release.calls for state in (
        runtime.dispatch_state, runtime.callback_state, runtime.execution_state,
    )] == [1, 1, 1]
    assert written == [{"case": "R11-F06", "status": "FAIL", "error_type": "RuntimeError"}]


def test_r11_case_artifact_uses_portable_filename_for_diagnostic_case(tmp_path):
    runtime = object.__new__(_R11Runtime)
    runtime.evidence_dir = tmp_path
    runtime.results = []

    runtime._write_case({"case": "terminal:33333333-3333-4333-8333-333333333333", "status": "FAIL"})

    artifact_paths = list(tmp_path.iterdir())
    assert len(artifact_paths) == 1
    assert artifact_paths[0].name == "terminal_33333333-3333-4333-8333-333333333333.json"
    assert json.loads(artifact_paths[0].read_text(encoding="utf-8")) == {
        "case": "terminal:33333333-3333-4333-8333-333333333333",
        "status": "FAIL",
    }


def test_f02_waits_for_terminal_outbox_settlement_before_final_business_invariants():
    runtime = object.__new__(_R11Runtime)
    states = [
        {"job_status": "COMPLETED", "outbox_state": "PENDING"},
        {"job_status": "COMPLETED", "outbox_state": "EXHAUSTED", "outbox_delivery_attempts": 0},
    ]
    calls = []

    def wait_for(_job_id, predicate, *, timeout, description):
        state = states.pop(0)
        calls.append((timeout, description))
        assert predicate(state)
        return state

    runtime._wait_for = wait_for
    result = runtime._wait_terminal_outbox_settled(
        "33333333-3333-4333-8333-333333333333", timeout=10
    )

    assert result["outbox_state"] == "EXHAUSTED"
    assert result["outbox_delivery_attempts"] == 0
    assert len(calls) == 2
    assert calls[0][1] == "terminal:33333333-3333-4333-8333-333333333333"
    assert calls[1][1] == "terminal result with settled Outbox"
    assert 0 < calls[1][0] <= calls[0][0]


@pytest.mark.parametrize("outbox_state", ["ACKED", "EXHAUSTED"])
def test_once_only_business_effects_accept_contractual_terminal_outbox_states(outbox_state):
    runtime = object.__new__(_R11Runtime)
    state = {
        "job_status": "COMPLETED", "job_failure_reason": None,
        "terminal_at": "terminal", "attempt_count": 1,
        "allocation_count": 1, "outbox_count": 1, "inbox_count": 1,
        "signed_result_count": 1, "reputation_count": 1, "reference_count": 1,
        "outbox_state": outbox_state, "inbox_state": "ACCEPTED",
        "allocation_state": "RELEASED", "allocation_released_at": "released",
        "listing_allocated_gpu_count": 0, "listing_active_gpu_sum": 0,
        "listing_active_allocation_count": 0, "listing_total_gpu_count": 1,
        "reputation_successful_jobs": 1, "reputation_worker_fault_jobs": 0,
        "reputation_category": "SUCCESS",
    }

    observed = runtime._assert_once_only_business_effects(
        state,
        reputation_before={"successful_jobs": 0, "worker_fault_jobs": 0},
        signed_result_verification=_verified_result("SUCCESS", None),
    )

    assert observed["outbox_state"] == outbox_state
    assert observed["terminal_effect_count"] == 1
    assert observed["allocation_rows"] == 1
    assert observed["accepted_receipt_count"] == 1
    assert observed["reputation_contribution_count"] == 1


def test_f04_pauses_callback_sender_until_restarted_api_generation_is_bound():
    runtime = object.__new__(_R11Runtime)
    events = []
    runtime._pause = lambda service: events.append(("pause", service))
    runtime._unpause = lambda service: events.append(("unpause", service))
    runtime.callback_state = SimpleNamespace(
        release=SimpleNamespace(set=lambda: events.append(("release", "lost-ack")))
    )

    with runtime._paused_simulator_for_callback_restart() as resume_sender:
        events.append(("bind", "restarted-api-generation"))
        resume_sender()
        events.append(("retry", "enabled"))
        resume_sender()

    assert events == [
        ("pause", "simulator"),
        ("bind", "restarted-api-generation"),
        ("release", "lost-ack"),
        ("unpause", "simulator"),
        ("retry", "enabled"),
    ]


def test_proxy_observation_snapshot_is_bounded_and_tracks_all_request_hashes():
    state = _Barrier()
    for index in range(40):
        state.observe(body_sha256="same-digest", body_bytes=512, phase="upstream-response", index=index)

    snapshot = state.snapshot()

    assert snapshot["observation_count"] == 40
    assert snapshot["observations_truncated"] is True
    assert len(snapshot["observations"]) <= 32
    assert snapshot["body_sha256_consistent"] is True

    state.observe(body_sha256="different-digest", body_bytes=512, phase="upstream-response")
    assert state.snapshot()["body_sha256_consistent"] is False


def test_proxy_waits_until_the_exact_duplicate_callback_response_is_observed():
    state = _Barrier()
    result_id = "33333333-3333-4333-8333-333333333333"
    state.observe(
        body_sha256="same", body_bytes=10, phase="upstream-response", upstream_status=202,
        upstream_content_type="application/json", response_receipt_status="STORED",
        response_result_id=result_id,
    )
    assert state.wait_for_callback_duplicate(result_id, timeout=0.01) is False

    observed = []
    waiter_started = threading.Event()

    def wait_for_second_observation():
        waiter_started.set()
        observed.append(state.wait_for_callback_duplicate(result_id, timeout=2.0))

    waiter = threading.Thread(target=wait_for_second_observation)
    waiter.start()
    assert waiter_started.wait(timeout=1.0)
    state.observe(
        body_sha256="same", body_bytes=11, phase="upstream-response", upstream_status=503,
        upstream_content_type="application/json",
    )
    state.observe(
        body_sha256="same", body_bytes=12, phase="upstream-response", upstream_status=202,
        upstream_content_type="application/json; charset=utf-8",
        response_receipt_status="DUPLICATE", response_result_id=result_id,
    )
    waiter.join(timeout=1.0)

    assert not waiter.is_alive()
    assert observed == [True]
    assert state.snapshot()["observation_count"] == 3


def test_callback_duplicate_from_old_api_generation_does_not_satisfy_restart_oracle():
    state = _Barrier()
    state.set_api_generation("new-api-container:402")
    state.observe(
        body_sha256="same-callback-bytes",
        phase="upstream-response",
        scenario="R11-F04",
        upstream_status=202,
        upstream_content_type="application/json",
        response_receipt_status="DUPLICATE",
        response_result_id="33333333-3333-4333-8333-333333333333",
        api_generation="old-api-container:301",
    )

    assert state.wait_for_callback_duplicate(
        "33333333-3333-4333-8333-333333333333",
        timeout=0.01,
        api_generation="new-api-container:402",
        body_sha256="same-callback-bytes",
    ) is False

    from tools.r11_process_recovery import _require_f04_duplicate_response

    with pytest.raises(AssertionError, match="restarted API generation"):
        _require_f04_duplicate_response(
            state.snapshot()["observations"],
            api_generation="new-api-container:402",
            result_id="33333333-3333-4333-8333-333333333333",
            payload_sha256="same-callback-bytes",
        )

    restarted_duplicate = {
        **state.snapshot()["observations"][0],
        "api_generation": "new-api-container:402",
    }
    state.observe(**restarted_duplicate)
    assert state.wait_for_callback_duplicate(
        "33333333-3333-4333-8333-333333333333",
        timeout=0.01,
        api_generation="new-api-container:402",
        body_sha256="same-callback-bytes",
    ) is True
    assert _require_f04_duplicate_response(
        state.snapshot()["observations"],
        api_generation="new-api-container:402",
        result_id="33333333-3333-4333-8333-333333333333",
        payload_sha256="same-callback-bytes",
    ) == restarted_duplicate


def test_f04_withheld_stored_ack_is_observed_by_callback_client():
    result_id = "33333333-3333-4333-8333-333333333333"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({
                "receipt_status": "STORED",
                "result_id": result_id,
            }).encode("utf-8")
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    state = proxy._states["callback"]
    state.arm("hold-callback-ack", scenario="R11-F04")
    state.set_api_generation("api-container:101:0123456789abcdef")
    client_result = []
    body = b'{"signed_result":"synthetic"}'

    def send_callback():
        request = Request(
            f"http://127.0.0.1:{proxy._data_server.server_port}/internal/v1/results/callback",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=3) as response:
                client_result.append((response.status, response.read()))
        except HTTPError as error:
            client_result.append((error.code, error.read()))

    client = threading.Thread(target=send_callback, daemon=True)
    try:
        client.start()
        assert state.reached.wait(timeout=2)
        held = state.snapshot()["observations"]
        assert len(held) == 1
        assert held[0]["upstream_status"] == 202
        assert held[0]["response_receipt_status"] == "STORED"
        assert "client_response_status" not in held[0]
        assert client.is_alive(), "callback client must still be awaiting the held STORED ACK"

        state.release_barrier()
        client.join(timeout=2)
        assert not client.is_alive()
        assert client_result == [(502, b"")]
        assert state.wait_for_client_response_write(
            hashlib.sha256(body).hexdigest(), timeout=1
        ) is True

        released = state.snapshot()["observations"][0]
        assert released["client_response_status"] == 502
        assert released["client_response_write_completed"] is True
        assert "client_response_receipt_status" not in released
    finally:
        state.release_barrier()
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


def test_callback_observation_keeps_arrival_scenario_across_concurrent_rearm():
    upstream_received = threading.Event()
    release_upstream = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            upstream_received.set()
            assert release_upstream.wait(timeout=3)
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    state = proxy._states["callback"]
    old_generation = "api-container:101:0123456789abcdef"
    state.arm("observe", scenario="R11-F02")
    state.set_api_generation(old_generation)
    client_result = []
    body = b'{"signed_result":"in-flight-old-scenario"}'

    def send_callback():
        request = Request(
            f"http://127.0.0.1:{proxy._data_server.server_port}/internal/v1/results/callback",
            data=body,
            method="POST",
        )
        with urlopen(request, timeout=4) as response:
            client_result.append(response.status)

    client = threading.Thread(target=send_callback, daemon=True)
    try:
        client.start()
        assert upstream_received.wait(timeout=2)
        state.arm("observe", scenario="R11-F03")
        state.set_api_generation("api-container:202:fedcba9876543210")
        release_upstream.set()
        client.join(timeout=3)
        assert not client.is_alive()
        assert client_result == [202]

        observations = state.snapshot()["observations"]
        assert len(observations) == 1
        assert observations[0]["scenario"] == "R11-F02"
        assert observations[0]["api_generation"] == old_generation
        assert observations[0]["body_sha256"] == hashlib.sha256(body).hexdigest()
        assert not _callback_observations_for_scenario(
            state.snapshot(), "R11-F03"
        )
    finally:
        release_upstream.set()
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


def test_api_generation_binds_container_pid_and_started_at():
    from tools.r11_process_recovery import _api_process_generation

    first = _api_process_generation(
        "abc123def456", "101 running", "2026-12-11T10:00:00.000000000Z"
    )
    restarted = _api_process_generation(
        "abc123def456", "202 running", "2026-12-11T10:01:00.000000000Z"
    )
    reused_pid = _api_process_generation(
        "abc123def456", "101 running", "2026-12-11T10:01:00.000000000Z"
    )

    assert first.startswith("abc123def456:101:")
    assert restarted.startswith("abc123def456:202:")
    assert first != restarted
    assert first != reused_pid
    with pytest.raises(AssertionError, match="running test-owned process"):
        _api_process_generation("abc123def456", "0 exited", "2026-12-11T10:00:00Z")


def test_dispatch_ack_barrier_does_not_hold_signer_proof_route():
    requests_seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests_seen.append((self.path, body))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    data_url = f"http://127.0.0.1:{proxy._data_server.server_port}"
    state = proxy._states["dispatch"]
    signer_status = []

    def send(path, destination):
        request = Request(data_url + path, data=b"{}", method="POST")
        try:
            with urlopen(request, timeout=3) as response:
                destination.append(response.status)
        except HTTPError as error:
            destination.append(error.code)

    try:
        state.arm("hold-dispatch-ack")
        signer = threading.Thread(
            target=send,
            args=("/internal/v1/signer-proof", signer_status),
            daemon=True,
        )
        signer.start()
        signer.join(timeout=2)

        assert not signer.is_alive(), "signer-proof must not consume the execution ACK barrier"
        assert signer_status == [200]
        assert not state.reached.is_set()

        execution_status = []
        execution = threading.Thread(
            target=send,
            args=("/internal/v1/executions", execution_status),
            daemon=True,
        )
        execution.start()
        assert state.reached.wait(timeout=2)
        state.release_barrier()
        execution.join(timeout=3)
        assert not execution.is_alive()
        assert execution_status == [502]
        assert [path for path, _body in requests_seen] == [
            "/internal/v1/signer-proof",
            "/internal/v1/executions",
        ]
    finally:
        state.release_barrier()
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


def test_dispatch_success_barrier_releases_the_original_upstream_ack():
    requests_seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            requests_seen.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"accepted":true}'
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    data_url = f"http://127.0.0.1:{proxy._data_server.server_port}"
    result = []

    def control(action, payload):
        request = Request(
            control_url + f"/__r11/control/v1/dispatch/{action}",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": "Bearer r11-test-control-token",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            return json.loads(response.read())

    def dispatch():
        request = Request(
            data_url + "/internal/v1/executions",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=3) as response:
            result.append((response.status, response.read()))

    sender = threading.Thread(target=dispatch, daemon=True)
    try:
        assert control("arm", {
            "mode": "hold-dispatch-success",
            "scenario": "R11-F06",
        }) == {"armed": True}
        sender.start()
        state = proxy._states["dispatch"]
        assert state.reached.wait(timeout=2)
        held = state.snapshot()["observations"]
        assert requests_seen == ["/internal/v1/executions"]
        assert result == [], "Manager must still be waiting at the controlled ACK boundary"
        assert len(held) == 1 and held[0]["upstream_status"] == 202
        assert held[0]["scenario"] == "R11-F06"
        assert "client_response_status" not in held[0]

        assert control("release", {}) == {"released": True}
        sender.join(timeout=2)
        assert not sender.is_alive()
        assert result == [(202, b'{"accepted":true}')]
    finally:
        proxy._states["dispatch"].release_barrier()
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


def test_f03_callback_hash_selection_excludes_f02_observations():
    class CallbackState:
        def __init__(self):
            self.observations = [{"scenario": "R11-F02", "body_sha256": "f02-only-digest"}]
            self.api_generation = None

        def snapshot(self):
            return {
                "observations": [dict(item) for item in self.observations],
                "observation_count": len(self.observations),
                "observations_truncated": False,
                "body_sha256_first": self.observations[0]["body_sha256"] if self.observations else None,
                "body_sha256_consistent": len({item["body_sha256"] for item in self.observations}) <= 1,
            }

        def arm(self, mode, *, scenario=None, expected_path=None):
            assert mode == "observe"
            assert scenario == "R11-F03"
            assert expected_path is None
            self.observations.clear()
            self.api_generation = None

        def set_api_generation(self, generation):
            self.api_generation = generation

    attempt_id = "33333333-3333-4333-8333-333333333333"
    event_id = "44444444-4444-4444-8444-444444444444"
    running = {"attempt_id": attempt_id, "event_id": event_id, "job_status": "RUNNING"}
    accepted = {**running, "inbox_count": 1, "inbox_state": "ACCEPTED"}
    callback_state = CallbackState()
    execution_state = SimpleNamespace(
        observations=[{"phase": "production-simulate-entered", "job_id": "job-1"}],
        arm=lambda *_args, **_kwargs: None,
        wait_reached=lambda: None,
        snapshot=lambda: {"observations": [{
            "phase": "production-simulate-entered", "job_id": "job-1",
        }]},
        release=SimpleNamespace(set=lambda: None),
    )
    runtime = object.__new__(_R11Runtime)
    runtime.callback_state = callback_state
    runtime.execution_state = execution_state
    runtime.results = []
    runtime._service_pid = lambda _service: ("api-container", "123 running")
    runtime._service_started_at = lambda _container: "2026-12-11T10:00:00.000000000Z"
    runtime._listing_and_job = lambda **_kwargs: (
        "listing-1", "job-1", {"key": "key-1", "reputation_before": {}}
    )
    runtime._job_state = lambda _job_id: running
    runtime._assert_durable_runnable = lambda *_args, **_kwargs: {"identity_match": True}
    runtime._case_start = lambda name, job_id, listing_id: {
        "case": name, "job_id": job_id, "listing_id": listing_id,
    }
    runtime._kill = lambda _service: {"kill_monotonic": time.monotonic()}
    runtime._restart = lambda _service: ("simulator-new", "123 running")

    def wait_for(_job_id, predicate, **_kwargs):
        assert predicate(accepted)
        return accepted

    def wait_terminal(_job_id, **_kwargs):
        callback_state.observations.append({
            "scenario": "R11-F03",
            "api_generation": callback_state.api_generation,
            "body_sha256": "f03-only-digest",
        })
        return accepted

    records = []
    runtime._wait_for = wait_for
    runtime._wait_terminal = wait_terminal
    runtime._write_case = records.append

    _R11Runtime.case_f03(runtime)

    assert records[0]["callback_request_hashes"] == ["f03-only-digest"]
    assert records[0]["callback_observation_count"] == 1
    assert records[0]["callback_api_generation"].startswith("api-container:123:")


def test_callback_failure_observations_exclude_raw_or_secret_fields():
    safe = _safe_callback_observations([{
        "body_sha256": "digest",
        "response_receipt_status": "DUPLICATE",
        "response_result_id": "33333333-3333-4333-8333-333333333333",
        "Authorization": "Bearer synthetic-secret",
        "raw_body": "signed-envelope-bytes",
        "private_key": "synthetic-private-key",
    }])

    assert safe == [{
        "body_sha256": "digest",
        "response_receipt_status": "DUPLICATE",
        "response_result_id": "33333333-3333-4333-8333-333333333333",
    }]
    assert "synthetic-secret" not in json.dumps(safe)
    assert "signed-envelope-bytes" not in json.dumps(safe)
    assert "synthetic-private-key" not in json.dumps(safe)


def test_callback_response_observation_records_contract_fields_without_raw_body():
    result_id = "33333333-3333-4333-8333-333333333333"
    body = json.dumps({"receipt_status": "DUPLICATE", "result_id": result_id}).encode()

    observation = R11FaultProxy._response_observation(
        202, {"Content-Type": "application/json"}, body
    )

    assert observation == {
        "upstream_status": 202,
        "upstream_content_type": "application/json",
        "upstream_response_bytes": len(body),
        "upstream_response_sha256": hashlib.sha256(body).hexdigest(),
        "response_receipt_status": "DUPLICATE",
        "response_result_id": result_id,
    }
    assert body.decode() not in json.dumps(observation)


def test_r11_simulator_receives_only_the_generated_manager_dispatch_credential():
    root = Path(__file__).resolve().parents[2]
    overlay = (root / "compose.r11-process-recovery-test.yaml").read_text(encoding="utf-8")

    assert "SIMULATOR_MANAGER_DISPATCH_TOKEN:" in overlay
    assert "${GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN:?" in overlay


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def test_r11_proxy_control_is_authenticated_and_routes_to_fixed_upstreams():
    received = {"simulator": [], "api": []}

    def upstream(name):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                received[name].append((self.path, body))
                response = json.dumps({"upstream": name}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, thread

    simulator, simulator_thread = upstream("simulator")
    api, api_thread = upstream("api")
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{simulator.server_port}",
        api_origin=f"http://127.0.0.1:{api.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    data_url = f"http://127.0.0.1:{proxy._data_server.server_port}"
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    try:
        with pytest.raises(HTTPError) as unauthorized:
            urlopen(control_url + "/__r11/control/v1/dispatch/state", timeout=2)
        assert unauthorized.value.code == 401

        for path, expected in (
            ("/internal/v1/executions", "simulator"),
            ("/internal/v1/signer-proof", "simulator"),
            ("/internal/v1/results/callback", "api"),
        ):
            body = b'{"r11":"body"}'
            request = Request(
                data_url + path,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=2) as response:
                assert response.status == 200
                assert json.loads(response.read()) == {"upstream": expected}
            assert received[expected][-1] == (path, body)

        unknown = Request(data_url + "/internal/v1/not-approved", data=b"{}", method="POST")
        with pytest.raises(HTTPError) as rejected:
            urlopen(unknown, timeout=2)
        assert rejected.value.code == 404
        assert len(received["simulator"]) == 2
        assert len(received["api"]) == 1
    finally:
        proxy.close()
        for server, thread in ((simulator, simulator_thread), (api, api_thread)):
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def test_r11_proxy_fault_barrier_records_hash_and_waits_for_release():
    reached_upstream = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            reached_upstream.set()
            response = b'{"accepted":true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    data_url = f"http://127.0.0.1:{proxy._data_server.server_port}"
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    token = "Bearer r11-test-control-token"
    body = b'{"receipt":"opaque"}'
    outcome: list[int] = []
    try:
        arm = Request(
            control_url + "/__r11/control/v1/callback/arm",
            data=b'{"mode":"drop-before-forward"}',
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(arm, timeout=2) as response:
            assert json.loads(response.read()) == {"armed": True}

        def send_callback():
            request = Request(
                data_url + "/internal/v1/results/callback",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urlopen(request, timeout=5)
            except HTTPError as error:
                outcome.append(error.code)

        sender = threading.Thread(target=send_callback, daemon=True)
        sender.start()
        wait = Request(
            control_url + "/__r11/control/v1/callback/wait-reached",
            data=b'{"timeout":3}',
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(wait, timeout=4) as response:
            assert json.loads(response.read()) == {"reached": True}
        assert not reached_upstream.is_set()

        release = Request(
            control_url + "/__r11/control/v1/callback/release",
            data=b"{}",
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(release, timeout=2) as response:
            assert json.loads(response.read()) == {"released": True}
        sender.join(timeout=3)
        assert not sender.is_alive()
        assert outcome == [502]
        assert not reached_upstream.is_set()

        state = Request(
            control_url + "/__r11/control/v1/callback/state",
            headers={"Authorization": token},
        )
        with urlopen(state, timeout=2) as response:
            snapshot = json.loads(response.read())
        assert snapshot == {
            "observations": [{
                "body_sha256": hashlib.sha256(body).hexdigest(),
                "body_bytes": len(body),
                "phase": "held-before-upstream",
                "request_path": "/internal/v1/results/callback",
                "client_response_status": 502,
                "client_response_write_completed": True,
            }],
            "observation_count": 1,
            "observations_truncated": False,
            "body_sha256_first": hashlib.sha256(body).hexdigest(),
            "body_sha256_consistent": True,
        }
    finally:
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


def test_callback_ack_loss_status_stays_attached_to_its_request_under_concurrency():
    requests_seen = []
    requests_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with requests_lock:
                requests_seen.append(body)
                ordinal = len(requests_seen)
            receipt_status = "STORED" if ordinal == 1 else "DUPLICATE"
            response = json.dumps({
                "receipt_status": receipt_status,
                "result_id": "33333333-3333-4333-8333-333333333333",
            }).encode()
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin=f"http://127.0.0.1:{upstream.server_port}",
        api_origin=f"http://127.0.0.1:{upstream.server_port}",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    data_url = f"http://127.0.0.1:{proxy._data_server.server_port}"
    body = b'{"immutable":"callback"}'
    first_client_status = []

    def send_callback() -> None:
        request = Request(
            data_url + "/internal/v1/results/callback",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                first_client_status.append(response.status)
        except HTTPError as error:
            first_client_status.append(error.code)

    try:
        proxy._states["callback"].arm("hold-callback-ack")
        first = threading.Thread(target=send_callback)
        first.start()
        assert proxy._states["callback"].reached.wait(timeout=2)

        duplicate_request = Request(
            data_url + "/internal/v1/results/callback",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(duplicate_request, timeout=2) as response:
            duplicate_body = json.loads(response.read())
            assert response.status == 202
        assert duplicate_body["receipt_status"] == "DUPLICATE"
        assert duplicate_body["result_id"] == "33333333-3333-4333-8333-333333333333"

        proxy._states["callback"].release.set()
        first.join(timeout=2)

        snapshot = proxy._states["callback"].snapshot()
        observations = snapshot["observations"]
        assert not first.is_alive()
        assert first_client_status == [502]
        assert requests_seen == [body, body]
        assert observations[0]["response_receipt_status"] == "STORED"
        assert observations[0]["client_response_status"] == 502
        assert observations[1]["response_receipt_status"] == "DUPLICATE"
        assert "client_response_status" not in observations[1]
    finally:
        proxy._states["callback"].release.set()
        proxy.close()
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


@pytest.mark.parametrize(
    "scenario",
    [
        "R11-F01",
        "R11-F02",
        "R11-F03",
        "R11-F04",
        "R11-F05",
        "R04-RESTART-AFTER-DEADLINE",
        "R11-F06",
        "R11-F07",
        "R11-F08",
    ],
)
def test_r11_proxy_control_accepts_registered_recovery_scenarios(scenario):
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin="http://127.0.0.1:9",
        api_origin="http://127.0.0.1:9",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    try:
        arm = Request(
            control_url + "/__r11/control/v1/execution/arm",
            data=json.dumps({"mode": "hold-simulation", "scenario": scenario}).encode(),
            headers={
                "Authorization": "Bearer r11-test-control-token",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(arm, timeout=2) as response:
            assert json.loads(response.read()) == {"armed": True}
    finally:
        proxy.close()


def test_r11_proxy_control_rejects_unregistered_recovery_scenario():
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin="http://127.0.0.1:9",
        api_origin="http://127.0.0.1:9",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    try:
        arm = Request(
            control_url + "/__r11/control/v1/execution/arm",
            data=json.dumps({"mode": "hold-simulation", "scenario": "R11-UNREGISTERED"}).encode(),
            headers={
                "Authorization": "Bearer r11-test-control-token",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with pytest.raises(HTTPError) as failure:
            urlopen(arm, timeout=2)
        assert failure.value.code == 400
    finally:
        proxy.close()


def test_r11_execution_barrier_proves_original_job_entered_simulation_before_release():
    proxy = R11FaultProxy(
        control_token="r11-test-control-token",
        simulator_origin="http://127.0.0.1:9",
        api_origin="http://127.0.0.1:9",
        data_port=_free_port(),
        control_port=_free_port(),
        listen_host="127.0.0.1",
    )
    proxy.start()
    control_url = f"http://127.0.0.1:{proxy._control_server.server_port}"
    token = "Bearer r11-test-control-token"
    job_id = "33333333-3333-4333-8333-333333333333"
    response_box = []
    try:
        arm = Request(
            control_url + "/__r11/control/v1/execution/arm",
            data=b'{"mode":"hold-simulation"}',
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(arm, timeout=2) as response:
            assert json.loads(response.read()) == {"armed": True}

        def enter_simulation():
            request = Request(
                control_url + "/__r11/control/v1/execution/enter",
                data=json.dumps({"job_id": job_id}).encode(),
                headers={"Authorization": token, "Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                response_box.append(json.loads(response.read()))

        sender = threading.Thread(target=enter_simulation, daemon=True)
        sender.start()
        wait = Request(
            control_url + "/__r11/control/v1/execution/wait-reached",
            data=b'{"timeout":2}',
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(wait, timeout=3) as response:
            assert json.loads(response.read()) == {"reached": True}

        state = Request(control_url + "/__r11/control/v1/execution/state", headers={"Authorization": token})
        with urlopen(state, timeout=2) as response:
            snapshot = json.loads(response.read())
        assert snapshot["observation_count"] == 1
        assert snapshot["observations"] == [{
            "phase": "production-simulate-entered",
            "job_id": job_id,
        }]

        release = Request(
            control_url + "/__r11/control/v1/execution/release",
            data=b"{}",
            headers={"Authorization": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(release, timeout=2) as response:
            assert json.loads(response.read()) == {"released": True}
        sender.join(timeout=2)
        assert not sender.is_alive()
        assert response_box == [{"held": True}]
    finally:
        proxy.close()
