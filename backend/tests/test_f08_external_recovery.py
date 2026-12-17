"""F08 external recovery must never conceal a second or unrelated failure."""

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from tools import r11_manager_trace
from tools.r11_process_recovery import _R11Runtime

OUTAGE_STARTED_AT = "2026-12-17T00:00:01+00:00"


@pytest.fixture
def recovery(monkeypatch):
    runtime = object.__new__(_R11Runtime)
    state = dict(Status="exited", Pid=0, ExitCode=1, StartedAt="original",
                 FinishedAt="2026-12-17T00:00:05+00:00", OOMKilled=False)
    events = [
        dict(timestamp="2026-12-17T00:00:01.500000+00:00",
             event="r11_manager_operation_failed", manager_operation_id=9,
             instrumentation="r11_manager_trace_v1",
             manager_lane="scheduler", exception_type="OperationalError"),
        dict(timestamp="2026-12-17T00:00:02+00:00",
             event="bounded_executor_operation_failed", operation_id=17,
             exception_type="DependencyUnavailable"),
        dict(timestamp="2026-12-17T00:00:03+00:00",
             event="manager_group_fatal", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
        dict(timestamp="2026-12-17T00:00:04+00:00",
             event="manager_supervisor_failed", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
    ]
    starts = []

    def docker(args, **kwargs):
        assert "old" in args
        if args[1] == "inspect":
            return subprocess.CompletedProcess(args, 0, json.dumps(state), "")
        assert args[1] == "logs" and OUTAGE_STARTED_AT in args
        return subprocess.CompletedProcess(args, 0, "\n".join(map(json.dumps, events)), "")

    monkeypatch.setattr(subprocess, "run", docker)
    runtime._restart = lambda service, *, wait_timeout=120: (
        starts.append((service, wait_timeout)) or "old", "22 running"
    )
    runtime._service_started_at = lambda cid: "replacement"
    return runtime, state, events, starts


def recover(
    runtime, record, *, outage=OUTAGE_STARTED_AT, deadline=None, process="11 running"
):
    return runtime._recover_f08_manager(
        "old", process, "original", outage,
        deadline if deadline is not None else time.monotonic() + 120,
        record,
    )


def test_external_recovery_requires_fatal_exit_and_preserves_generation_evidence(recovery):
    runtime, state, events, starts = recovery
    record = {}
    recover(runtime, record)
    assert starts and starts[0][0] == "manager"
    assert record["old_exit_code"] == 1
    assert record["new_started_at"] == "replacement"
    assert record["manager_operation_id"] == 9
    assert record["manager_operation_lane"] == "scheduler"
    assert record["executor_operation_id"] == 17
    with pytest.raises(AssertionError):
        recover(runtime, record)
    assert len(starts) == 1


@pytest.mark.parametrize("change", [
    {"ExitCode": 0}, {"Pid": 11}, {"OOMKilled": True}, {"StartedAt": "other"},
    {"Status": "dead"}, {"ExitCode": 137},
])
def test_external_recovery_refuses_uncertain_exit(recovery, change):
    runtime, state, events, starts = recovery
    state.update(change)
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_leaves_running_manager_alone(recovery):
    runtime, state, events, starts = recovery
    state.update(Status="running", Pid=11, ExitCode=0)
    recover(runtime, {})
    assert not starts


def test_external_recovery_requires_observed_original_process(recovery):
    runtime, state, events, starts = recovery
    with pytest.raises(AssertionError, match="original Manager process"):
        recover(runtime, {}, process="0 exited")
    assert not starts


def test_external_recovery_refuses_unrelated_fatal(recovery):
    runtime, state, events, starts = recovery
    events[2]["error_type"] = "ValueError"
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_rejects_same_generation(recovery):
    runtime, state, events, starts = recovery
    runtime._service_started_at = lambda cid: "original"
    with pytest.raises(AssertionError, match="distinct"):
        recover(runtime, {})
    assert starts and starts[0][0] == "manager"


def test_external_recovery_requires_both_fatal_records(recovery):
    runtime, state, events, starts = recovery
    events.pop()
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_accepts_observed_inbox_outage(recovery):
    runtime, state, events, starts = recovery
    events[0].update(manager_lane="finalization_deadline",
                     exception_type="DependencyUnavailable")
    for item in events[1:]:
        item.update(manager_group="inbox_verification_finalization_deadline",
                    error_type="DependencyUnavailable")
    recover(runtime, {})
    assert starts and starts[0][0] == "manager"


def test_external_recovery_rejects_dependency_failure_before_outage(recovery):
    runtime, state, events, starts = recovery
    events[0]["timestamp"] = "2026-12-17T00:00:00+00:00"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_failure_before_fatal_sequence(recovery):
    runtime, state, events, starts = recovery
    events[0]["timestamp"] = "2026-12-17T00:00:04+00:00"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_one_identified_dependency_operation(recovery):
    runtime, state, events, starts = recovery
    events[0]["manager_operation_id"] = None
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_failure_lane_to_match_fatal_group(recovery):
    runtime, state, events, starts = recovery
    events[0]["manager_lane"] = "outbox"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_refuses_ambiguous_worker_failures(recovery):
    runtime, state, events, starts = recovery
    events.insert(1, dict(
        timestamp="2026-12-17T00:00:02.500000+00:00",
        event="bounded_executor_operation_failed", operation_id=18,
        exception_type="DependencyUnavailable",
    ))
    with pytest.raises(AssertionError, match="observed outage path"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_does_not_restart_after_replacement_start_failure(recovery):
    runtime, state, events, starts = recovery

    def failed_restart(service, *, wait_timeout=120):
        starts.append((service, wait_timeout))
        raise subprocess.CalledProcessError(1, ["docker", "compose", "up", service])

    runtime._restart = failed_restart
    record = {}
    with pytest.raises(subprocess.CalledProcessError):
        recover(runtime, record)
    assert record["manager_operation_id"] == 9
    assert record["executor_operation_id"] == 17
    assert len(starts) == 1
    with pytest.raises(AssertionError, match="single-use"):
        recover(runtime, record)
    assert len(starts) == 1


def test_external_recovery_respects_remaining_original_deadline(recovery):
    runtime, state, events, starts = recovery
    with pytest.raises(AssertionError, match="deadline expired"):
        recover(runtime, {}, deadline=time.monotonic() - 1)
    assert not starts


def test_external_recovery_bounds_replacement_to_remaining_deadline(recovery):
    runtime, state, events, starts = recovery
    recover(runtime, {}, deadline=time.monotonic() + 10)
    assert starts[0][0] == "manager"
    assert 1 <= starts[0][1] <= 10


def test_r11_manager_trace_preserves_operation_failure_and_identity(monkeypatch, capsys):
    sink = SimpleNamespace(_operation_id=42)

    def submit_db(self, lane, resources, operation, /, *args, **kwargs):
        return operation(sink, *args, **kwargs)

    monkeypatch.setattr(r11_manager_trace, "_submit_db", submit_db)

    def fail_operation(received_sink):
        assert received_sink is sink
        raise RuntimeError("sentinel")

    with pytest.raises(RuntimeError, match="sentinel"):
        r11_manager_trace._traced_submit_db(
            object(), SimpleNamespace(value="scheduler"), object(), fail_operation
        )
    event = json.loads(capsys.readouterr().out)
    assert event["event"] == "r11_manager_operation_failed"
    assert event["instrumentation"] == "r11_manager_trace_v1"
    assert event["manager_operation_id"] == 42
    assert event["manager_lane"] == "scheduler"
    assert event["exception_type"] == "RuntimeError"
    assert event["timestamp"]
