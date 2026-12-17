"""F08 external recovery must never conceal a second or unrelated failure."""

import json
import subprocess

import pytest

from tools.r11_process_recovery import _R11Runtime


@pytest.fixture
def recovery(monkeypatch):
    runtime = object.__new__(_R11Runtime)
    state = dict(Status="exited", Pid=0, ExitCode=1, StartedAt="original", OOMKilled=False)
    events = [
        dict(event="bounded_executor_operation_failed", exception_type="DependencyUnavailable"),
        dict(event="manager_group_fatal", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
        dict(event="manager_supervisor_failed", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
    ]
    starts = []

    def docker(args, **kwargs):
        assert "old" in args
        if args[1] == "inspect":
            return subprocess.CompletedProcess(args, 0, json.dumps(state), "")
        assert args[1] == "logs" and "original" in args
        return subprocess.CompletedProcess(args, 0, "\n".join(map(json.dumps, events)), "")

    monkeypatch.setattr(subprocess, "run", docker)
    runtime._restart = lambda service: (starts.append(service) or "old", "22 running")
    runtime._service_started_at = lambda cid: "replacement"
    return runtime, state, events, starts


def test_external_recovery_requires_fatal_exit_and_preserves_generation_evidence(recovery):
    runtime, state, events, starts = recovery
    record = {}
    runtime._recover_f08_manager("old", "11 running", "original", record)
    assert starts == ["manager"]
    assert record["old_exit_code"] == 1
    assert record["new_started_at"] == "replacement"
    with pytest.raises(AssertionError):
        runtime._recover_f08_manager("old", "11 running", "original", record)
    assert starts == ["manager"]


@pytest.mark.parametrize("change", [
    {"ExitCode": 0}, {"Pid": 11}, {"OOMKilled": True}, {"StartedAt": "other"},
    {"Status": "dead"}, {"ExitCode": 137},
])
def test_external_recovery_refuses_uncertain_exit(recovery, change):
    runtime, state, events, starts = recovery
    state.update(change)
    with pytest.raises(AssertionError):
        runtime._recover_f08_manager("old", "11 running", "original", {})
    assert not starts


def test_external_recovery_leaves_running_manager_alone(recovery):
    runtime, state, events, starts = recovery
    state.update(Status="running", Pid=11, ExitCode=0)
    runtime._recover_f08_manager("old", "11 running", "original", {})
    assert not starts


def test_external_recovery_refuses_unrelated_fatal(recovery):
    runtime, state, events, starts = recovery
    events[1]["error_type"] = "ValueError"
    with pytest.raises(AssertionError):
        runtime._recover_f08_manager("old", "11 running", "original", {})
    assert not starts


def test_external_recovery_rejects_same_generation(recovery):
    runtime, state, events, starts = recovery
    runtime._service_started_at = lambda cid: "original"
    with pytest.raises(AssertionError, match="distinct"):
        runtime._recover_f08_manager("old", "11 running", "original", {})
    assert starts == ["manager"]


def test_external_recovery_requires_both_fatal_records(recovery):
    runtime, state, events, starts = recovery
    events.pop()
    with pytest.raises(AssertionError):
        runtime._recover_f08_manager("old", "11 running", "original", {})
    assert not starts


def test_external_recovery_accepts_observed_inbox_outage(recovery):
    runtime, state, events, starts = recovery
    for item in events[1:]:
        item.update(manager_group="inbox_verification_finalization_deadline",
                    error_type="DependencyUnavailable")
    runtime._recover_f08_manager("old", "11 running", "original", {})
    assert starts == ["manager"]
