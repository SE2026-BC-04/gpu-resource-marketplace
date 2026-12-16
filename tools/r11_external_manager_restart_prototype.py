"""Disposable external-Manager-restart experiment after an R11-F08 outage.

This is a separate executable scenario, not a change to the R11-F08 oracle or
production Compose restart policy. It runs only on the existing GitHub-hosted
R11 test environment and uses the same test-owned project/volume safeguards.
"""

from __future__ import annotations

import subprocess
import threading
import time
from typing import Any
from uuid import uuid4

from tools.r11_process_recovery import ROOT, _R11Runtime, _execute_case, r11_runtime


def _stopped_manager_state(container_id: str) -> tuple[str, int, int]:
    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Status}} {{.State.Pid}} {{.State.ExitCode}}", container_id],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    parts = inspected.stdout.strip().split()
    if inspected.returncode or len(parts) != 3:
        raise AssertionError("Prototype could not inspect the test-owned Manager generation")
    try:
        status, pid, exit_code = parts[0], int(parts[1]), int(parts[2])
    except ValueError:
        raise AssertionError("Prototype Manager process state was malformed") from None
    return status, pid, exit_code


def _wait_for_failed_manager(container_id: str) -> dict[str, Any]:
    # This is an experiment coordination bound, not the existing R11 terminal
    # deadline. The outage is kept open until the old process is provably gone.
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status, pid, exit_code = _stopped_manager_state(container_id)
        if status == "exited" and pid == 0 and exit_code != 0:
            return {"container_id": container_id, "status": status, "pid": pid, "exit_code": exit_code}
        if status not in {"running", "exited"}:
            raise AssertionError("Prototype Manager entered an unexpected process state")
        threading.Event().wait(0.2)
    raise AssertionError("Prototype did not observe a failed old Manager during the PostgreSQL outage")


def _case_external_restart(runtime: _R11Runtime) -> None:
    # The test-only fault proxy accepts the registered R11-F08 scenario. The
    # experiment has its own case/artifact name but exercises that same gate.
    runtime.execution_state.arm("hold-simulation", scenario="R11-F08")
    listing_id, job_id, details = runtime._listing_and_job(duration=2)
    runtime.execution_state.wait_reached()
    before = runtime._job_state(job_id)
    durable = runtime._assert_durable_runnable(
        before, job_id=job_id, listing_id=listing_id, idempotency_key=details["key"]
    )
    old_id, old_process = runtime._service_pid("manager")
    old_started_at = runtime._service_started_at(old_id)
    volumes_before = runtime._project_volumes()
    if len(volumes_before) != 1:
        raise AssertionError("Prototype requires one test-owned PostgreSQL volume")

    postgres_kill = runtime._kill("postgres")
    ready_down = runtime._http_status(runtime.api_base + "/health/ready")
    if ready_down["status"] != 503:
        raise AssertionError("Prototype API readiness did not fail closed during the outage")
    failed_key = f"p0-f08-external-{uuid4()}"
    rejected = runtime._http_status(
        runtime.api_base + "/api/v1/jobs", method="POST", token=runtime.client_token,
        idempotency_key=failed_key,
        body={"listing_id": listing_id, "gpu_count": 1, "duration_seconds": 2},
    )
    if rejected["status"] != 503:
        raise AssertionError("Prototype accepted a new Job during the PostgreSQL outage")

    old_stopped = _wait_for_failed_manager(old_id)
    postgres_id, postgres_process = runtime._restart("postgres")
    if runtime._project_volumes() != volumes_before:
        raise AssertionError("Prototype PostgreSQL restart did not preserve its durable volume")
    runtime._wait_api_ready()
    if runtime._submission_count(failed_key) != 0:
        raise AssertionError("Prototype outage rejection became a durable admission")
    restored = runtime._job_state(job_id)
    if (
        restored is None or restored["job_status"] != "RUNNING"
        or restored["attempt_id"] != before["attempt_id"]
        or restored["event_id"] != before["event_id"]
        or restored["allocation_state"] != "ACTIVE"
        or restored["terminal_at"] is not None
    ):
        raise AssertionError("Prototype PostgreSQL restore changed the original durable attempt")

    runtime.execution_state.release.set()
    pending = runtime._wait_for(
        job_id,
        lambda row: row["inbox_count"] == 1 and row["inbox_state"] == "PENDING",
        timeout=30,
        description="original Inbox pending with old Manager stopped",
    )
    if pending["attempt_id"] != before["attempt_id"] or pending["event_id"] != before["event_id"]:
        raise AssertionError("Prototype callback was not tied to the original attempt")

    restart_started = time.monotonic()
    new_id, new_process = runtime._restart("manager")
    new_started_at = runtime._service_started_at(new_id)
    if new_started_at == old_started_at or new_process == old_process:
        raise AssertionError("Prototype did not prove a distinct Manager process generation")
    if runtime._http_status(runtime.api_base + "/health/ready")["status"] != 200:
        raise AssertionError("Prototype API readiness did not recover before reconciliation")
    final = runtime._wait_terminal(
        job_id, reputation_before=details["reputation_before"], timeout=120
    )
    elapsed = time.monotonic() - restart_started
    if elapsed > 120:
        raise AssertionError("Prototype reconciliation exceeded the existing 120-second R11 bound")
    if (
        final["attempt_id"] != before["attempt_id"]
        or final["event_id"] != before["event_id"]
        or final["attempt_count"] != 1
        or final["allocation_count"] != 1
        or final["inbox_count"] != 1
        or final["signed_result_count"] != 1
        or final["reputation_count"] != 1
        or final["allocation_released_at"] is None
    ):
        raise AssertionError("Prototype restart duplicated or lost an original business effect")

    runtime._write_case({
        "case": "P0-F08-EXTERNAL-RESTART-PROTOTYPE",
        "status": "PASS_PROTOTYPE_ONLY",
        "durable_recovery_predicate": durable,
        "postgres_kill": postgres_kill,
        "postgres_restart": {"container_id": postgres_id, "process": postgres_process},
        "project_volume_identities_before": volumes_before,
        "old_manager": {"container_id": old_id, "process": old_process,
                        "started_at": old_started_at, "stopped": old_stopped},
        "new_manager": {"container_id": new_id, "process": new_process,
                        "started_at": new_started_at},
        "pending_inbox_before_manager_restart": runtime._json_state(pending),
        "state_final": runtime._json_state(final),
        "reconciliation_seconds": elapsed,
    })


def test_external_manager_restart_reconciles_original_f08_attempt(
    r11_runtime: _R11Runtime,
) -> None:
    _execute_case(r11_runtime, "P0-F08-EXTERNAL-RESTART-PROTOTYPE", lambda: _case_external_restart(r11_runtime))
