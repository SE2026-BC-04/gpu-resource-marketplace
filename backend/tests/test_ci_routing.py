from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.cd.workflow_policy import ROOT, validate_workflows
from tools.ci.route_checks import (
    FAST_JOB_BY_LANE,
    FULL_GATE_JOBS,
    LANES,
    MANAGER_FAST_TEST_PATHS,
    checkpoint_paths,
    classify_run,
    manager_fast_test_paths,
    quality_gate_failures,
    validate_manual_target,
)


@pytest.mark.parametrize(
    ("action", "paths", "mode", "selected"),
    [
        ("synchronize", ["backend/src/gpu_marketplace/manager/admission.py"], "fast", {"manager"}),
        ("synchronize", ["backend/tests/test_manager_resource_admission.py"], "fast", {"manager"}),
        ("synchronize", ["simulator/src/dispatch.py"], "fast", {"simulator"}),
        ("synchronize", ["frontend/src/App.tsx"], "fast", {"frontend"}),
        ("synchronize", ["backend/src/gpu_marketplace/manager/a.py", "frontend/src/App.tsx"], "full", set(LANES)),
        ("synchronize", ["backend/src/gpu_marketplace/common/db.py"], "full", set(LANES)),
        ("synchronize", ["backend/pyproject.toml"], "full", set(LANES)),
        ("synchronize", ["backend/uv.lock"], "full", set(LANES)),
        ("synchronize", ["frontend/package-lock.json"], "full", set(LANES)),
        ("synchronize", ["simulator/pyproject.toml"], "full", set(LANES)),
        ("synchronize", [".github/workflows/ci-cd.yml"], "full", set(LANES)),
        ("synchronize", ["backend/tests/test_manager_revision_read_postgres.py"], "full", set(LANES)),
        ("synchronize", ["backend/../../.github/workflows/ci-cd.yml"], "full", set(LANES)),
        ("synchronize", ["README.md"], "full", set(LANES)),
        ("synchronize", [], "full", set(LANES)),
        ("synchronize", None, "full", set(LANES)),
        ("opened", ["backend/src/gpu_marketplace/manager/admission.py"], "full", set(LANES)),
        ("reopened", ["backend/src/gpu_marketplace/manager/admission.py"], "full", set(LANES)),
        ("ready_for_review", ["backend/src/gpu_marketplace/manager/admission.py"], "full", set(LANES)),
    ],
)
def test_draft_fast_routing_uses_only_safe_single_checkpoint_paths(
    action: str,
    paths: list[str] | None,
    mode: str,
    selected: set[str],
) -> None:
    actual_mode, actual_selected = classify_run(
        "pull_request", draft=True, action=action, paths=paths
    )
    assert actual_mode == mode
    assert actual_selected == selected


def test_checkpoint_diff_covers_all_commits_in_the_latest_push(monkeypatch) -> None:
    before = "b" * 40
    after = "a" * 40
    calls: list[list[str]] = []

    def fake_run(command: list[str], *, check: bool, capture_output: bool, text: bool):
        calls.append(command)
        assert command == ["git", "merge-base", "--is-ancestor", before, after]
        return subprocess.CompletedProcess(command, 0, "", "")

    def fake_check_output(command: list[str], *, text: bool) -> str:
        calls.append(command)
        return "backend/src/gpu_marketplace/manager/admission.py\nbackend/tests/test_manager_fast_ci.py\n"

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    assert checkpoint_paths(before, after, expected_head_sha=after) == [
        "backend/src/gpu_marketplace/manager/admission.py",
        "backend/tests/test_manager_fast_ci.py",
    ]
    assert calls[1] == ["git", "diff", "--name-only", "--no-renames", before, after]


@pytest.mark.parametrize(
    ("before", "after", "expected_head"),
    [
        ("0" * 40, "a" * 40, "a" * 40),
        ("b" * 40, "a" * 40, "c" * 40),
        ("not-a-sha", "a" * 40, "a" * 40),
    ],
)
def test_checkpoint_diff_fails_full_when_push_bounds_are_unknown_or_mismatched(
    monkeypatch, before: str, after: str, expected_head: str
) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 1, "", ""))
    assert checkpoint_paths(before, after, expected_head_sha=expected_head) is None


def test_checkpoint_diff_fails_full_when_git_cannot_resolve_paths(monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(subprocess, "check_output", fail)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "", ""))
    assert checkpoint_paths("b" * 40, "a" * 40, expected_head_sha="a" * 40) is None


def test_checkpoint_diff_fails_full_when_push_range_is_not_ancestral(monkeypatch) -> None:
    def not_ancestor(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(subprocess, "run", not_ancestor)
    assert checkpoint_paths("b" * 40, "a" * 40, expected_head_sha="a" * 40) is None


def test_manager_fast_allowlist_covers_current_111_outbox_consumer_tests() -> None:
    expected = {
        "backend/tests/test_manager_outbox_claim_runtime.py",
        "backend/tests/test_manager_outbox_executor.py",
        "backend/tests/test_manager_outbox_repair_runtime.py",
        "backend/tests/test_manager_db_ownership_composition.py",
    }
    assert expected <= set(MANAGER_FAST_TEST_PATHS)


def test_manager_fast_paths_select_only_files_present_in_this_checkout(tmp_path) -> None:
    existing = MANAGER_FAST_TEST_PATHS[0]
    (tmp_path / existing).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / existing).write_text("", encoding="utf-8")
    assert manager_fast_test_paths(tmp_path) == (existing,)


def _results(*, mode: str, selected: set[str]) -> dict[str, str]:
    results = {job: "success" for job in FULL_GATE_JOBS}
    results["manager-fast"] = "skipped"
    if mode == "fast":
        results = {job: "skipped" for job in FULL_GATE_JOBS}
        results["manager-fast"] = "skipped"
        results["route"] = "success"
        for lane in selected:
            results[FAST_JOB_BY_LANE[lane]] = "success"
    return results


@pytest.mark.parametrize("lane", LANES)
def test_fast_gate_accepts_only_actual_selected_lane_outcomes(lane: str) -> None:
    results = _results(mode="fast", selected={lane})
    assert quality_gate_failures("fast", {lane}, results) == {}


def test_fast_gate_rejects_skipped_selected_lane_and_successful_unselected_lane() -> None:
    selected = {"manager"}
    results = _results(mode="fast", selected=selected)
    results["manager-fast"] = "skipped"
    assert quality_gate_failures("fast", selected, results)["manager-fast"] == {
        "expected": "success",
        "actual": "skipped",
    }

    results = _results(mode="fast", selected=selected)
    results["frontend"] = "success"
    assert quality_gate_failures("fast", selected, results)["frontend"] == {
        "expected": "skipped",
        "actual": "success",
    }


@pytest.mark.parametrize("bad_result", ["failure", "cancelled", "missing"])
def test_fast_gate_rejects_failure_cancellation_and_missing_result(bad_result: str) -> None:
    results = _results(mode="fast", selected={"manager"})
    results["manager-fast"] = bad_result
    assert quality_gate_failures("fast", {"manager"}, results)["manager-fast"]["actual"] == bad_result


def test_full_gate_requires_every_full_job_and_skips_manager_fast_job() -> None:
    results = _results(mode="full", selected=set())
    assert quality_gate_failures("full", set(), results) == {}
    results["backend-postgres"] = "skipped"
    assert quality_gate_failures("full", set(), results)["backend-postgres"] == {
        "expected": "success",
        "actual": "skipped",
    }


def test_manual_full_ci_requires_the_exact_checked_out_sha() -> None:
    sha = "a" * 40
    validate_manual_target("workflow_dispatch", sha, sha)
    with pytest.raises(ValueError, match="40-character"):
        validate_manual_target("workflow_dispatch", "not-a-sha", sha)
    with pytest.raises(ValueError, match="does not match"):
        validate_manual_target("workflow_dispatch", sha, "b" * 40)


def test_workflow_policy_accepts_fast_full_and_exact_sha_contracts() -> None:
    validate_workflows()


def test_workflow_passes_exact_synchronize_push_bounds_and_shard_identity() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci-cd.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    route_steps = {step.get("name"): step for step in jobs["route"]["steps"]}
    route_env = route_steps["Route conservatively from changed paths"]["env"]
    backend_job = jobs["backend-postgres"]
    database_step = {step.get("name"): step for step in backend_job["steps"]}[
        "Create per-run disposable database identity"
    ]

    assert route_env["BEFORE_SHA"] == "${{ github.event.before || '' }}"
    assert route_env["AFTER_SHA"] == "${{ github.event.after || '' }}"
    assert backend_job["env"]["GPM_TEST_SHARD"] == "${{ strategy.job-index }}/${{ strategy.job-total }}"
    assert "${GPM_TEST_SHARD%%/*}" in database_step["run"]


def _copy_workflows(root: Path) -> None:
    target = root / ".github" / "workflows"
    target.mkdir(parents=True)
    source = ROOT / ".github" / "workflows"
    for name in ("ci-cd.yml", "test-concurrency.yml"):
        shutil.copyfile(source / name, target / name)
    route_dir = root / "tools" / "ci"
    route_dir.mkdir(parents=True)
    shutil.copyfile(ROOT / "tools" / "ci" / "route_checks.py", route_dir / "route_checks.py")


def test_workflow_policy_rejects_fast_ci_impersonating_the_required_gate(tmp_path) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "ci-cd.yml"
    content = workflow.read_text(encoding="utf-8")
    content = content.replace(
        "${{ needs.route.outputs.mode == 'fast' && 'Draft Fast CI (not merge gate)' || 'Required technical quality gate' }}",
        "Required technical quality gate",
    )
    workflow.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="distinct check name"):
        validate_workflows(tmp_path)


def test_workflow_policy_requires_three_round_checkpoint_and_pr_only_cancellation(tmp_path) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "test-concurrency.yml"
    content = workflow.read_text(encoding="utf-8")
    content = content.replace("types: [opened, reopened, synchronize, ready_for_review]", "types: [opened, reopened, synchronize]", 1)
    workflow.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="Ready for review"):
        validate_workflows(tmp_path)


def test_workflow_policy_requires_every_checkout_to_follow_exact_manual_sha(tmp_path) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "ci-cd.yml"
    content = workflow.read_text(encoding="utf-8")
    content = content.replace("ref: ${{ inputs.commit_sha || github.sha }}", "ref: ${{ github.sha }}", 1)
    workflow.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="every CI/CD checkout"):
        validate_workflows(tmp_path)
