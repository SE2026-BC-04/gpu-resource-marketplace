from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.cd.workflow_policy import ROOT, validate_workflows
from tools.ci.route_checks import (
    BACKEND_FAST_TEST_PATHS,
    FAST_JOB_BY_LANE,
    FAST_ONLY_JOBS,
    FULL_GATE_JOBS,
    LANES,
    MANAGER_FAST_TEST_PATHS,
    backend_fast_test_paths,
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
        ("synchronize", ["backend/src/gpu_marketplace/jobs/models.py"], "fast", {"backend"}),
        ("synchronize", ["backend/tests/test_jobs_foundation.py"], "fast", {"backend"}),
        ("synchronize", ["simulator/src/dispatch.py"], "fast", {"simulator"}),
        ("synchronize", ["frontend/src/App.tsx"], "fast", {"frontend"}),
        ("synchronize", ["backend/src/gpu_marketplace/manager/a.py", "frontend/src/App.tsx"], "full", set(LANES)),
        ("synchronize", ["backend/src/gpu_marketplace/common/db.py"], "full", set(LANES)),
        ("synchronize", ["backend/src/gpu_marketplace/api/app.py"], "full", set(LANES)),
        ("synchronize", ["backend/src/gpu_marketplace/listings/service.py"], "full", set(LANES)),
        ("synchronize", ["backend/pyproject.toml"], "full", set(LANES)),
        ("synchronize", ["backend/uv.lock"], "full", set(LANES)),
        ("synchronize", ["frontend/package-lock.json"], "full", set(LANES)),
        ("synchronize", ["simulator/pyproject.toml"], "full", set(LANES)),
        ("synchronize", [".github/workflows/ci-cd.yml"], "full", set(LANES)),
        ("synchronize", ["backend/tests/test_manager_revision_read_postgres.py"], "full", set(LANES)),
        ("synchronize", ["backend/../../.github/workflows/ci-cd.yml"], "full", set(LANES)),
        ("synchronize", ["README.md"], "full", set(LANES)),
        ("synchronize", ["contracts/src/ComputeToken.sol"], "full", set(LANES)),
        ("synchronize", ["contracts/test/ComputeToken.t.sol"], "full", set(LANES)),
        ("synchronize", ["frontend/src/App.tsx", "contracts/src/ComputeToken.sol"], "full", set(LANES)),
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


def test_backend_fast_suite_is_explicit_and_excludes_database_and_browser_tests() -> None:
    root = Path(__file__).resolve().parents[2]
    assert BACKEND_FAST_TEST_PATHS
    assert all(path.startswith("backend/tests/") for path in BACKEND_FAST_TEST_PATHS)
    assert all(
        "postgres" not in path.lower() and "e2e" not in path.lower()
        for path in BACKEND_FAST_TEST_PATHS
    )
    assert all(
        "TestClient" not in (root / path).read_text(encoding="utf-8")
        for path in BACKEND_FAST_TEST_PATHS
    )
    assert all((root / path).is_file() for path in backend_fast_test_paths(root))


def test_ci_workflow_embedded_python_steps_compile() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci-cd.yml").read_text())
    for job_name in ("backend-fast", "quality-gate"):
        steps = workflow["jobs"][job_name]["steps"]
        scripts = [str(step.get("run", "")) for step in steps]
        matching_scripts = [
            re.search(r"python - <<'PY'\n(.*?)\nPY(?:\n|$)", script, re.DOTALL)
            for script in scripts
        ]
        snippets = [match.group(1) for match in matching_scripts if match]
        assert snippets, f"{job_name} must contain a Python heredoc"
        for index, snippet in enumerate(snippets):
            compile(snippet, f"{job_name}-heredoc-{index}", "exec")


def test_pr_source_context_uses_actual_synthetic_merge_parents(tmp_path) -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci-cd.yml").read_text())
    validate_steps = workflow["jobs"]["validate"]["steps"]
    source_step = next(step for step in validate_steps if step.get("id") == "source")
    repository = tmp_path / "repo"
    repository.mkdir()

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(repository), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip()

    git("init", "--quiet")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (repository / "base.txt").write_text("base\n", encoding="utf-8")
    git("add", "base.txt")
    git("commit", "--quiet", "-m", "base")
    base_sha = git("rev-parse", "HEAD")

    git("checkout", "--quiet", "-b", "stale-base")
    (repository / "stale.txt").write_text("stale event ref\n", encoding="utf-8")
    git("add", "stale.txt")
    git("commit", "--quiet", "-m", "stale base")
    stale_base_sha = git("rev-parse", "HEAD")

    git("checkout", "--quiet", base_sha)
    (repository / "source.txt").write_text("pull request source\n", encoding="utf-8")
    git("add", "source.txt")
    git("commit", "--quiet", "-m", "source")
    source_sha = git("rev-parse", "HEAD")
    merge_tree = git("rev-parse", f"{source_sha}^{{tree}}")
    merge_sha = git("commit-tree", merge_tree, "-p", base_sha, "-p", source_sha)
    git("update-ref", "refs/heads/merge", merge_sha)
    advanced_sha = git("commit-tree", merge_tree, "-p", source_sha, "-m", "advanced PR head")
    git("update-ref", "refs/pull/1/head", advanced_sha)

    shallow_repository = tmp_path / "shallow-repo"
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--depth=1",
            "--branch",
            "merge",
            f"file://{repository}",
            str(shallow_repository),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    output_path = tmp_path / "github-output"
    summary_path = tmp_path / "github-summary"
    env = {
        **os.environ,
        "EVENT_NAME": "pull_request",
        "EVENT_SHA": merge_sha,
        "PR_HEAD_SHA": source_sha,
        "PR_BASE_SHA": stale_base_sha,
        "PR_NUMBER": "1",
        "GITHUB_OUTPUT": str(output_path),
        "GITHUB_STEP_SUMMARY": str(summary_path),
    }
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", source_step["run"]],
        cwd=shallow_repository,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    context = json.loads(
        (shallow_repository / "artifacts" / "source-context.json").read_text(encoding="utf-8")
    )
    assert context["source_commit_sha"] == source_sha
    assert context["source_tree_sha"] == merge_tree
    assert context["base_commit_sha"] == base_sha
    assert context["base_tree_sha"] == git("rev-parse", f"{base_sha}^{{tree}}")
    assert context["tested_merge_commit_sha"] == merge_sha
    assert context["tested_tree_sha"] == merge_tree
    assert context["tested_merge_tree_sha"] == merge_tree



@pytest.mark.parametrize("mismatched_source", [False, True])
def test_concurrency_provenance_uses_tested_merge_parents(
    tmp_path, mismatched_source: bool
) -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "test-concurrency.yml").read_text()
    )
    steps = workflow["jobs"]["repeated-races"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "input")

    repository = tmp_path / "repo"
    repository.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(repository), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "--quiet")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    (repository / "base").write_text("base\\n")
    git("add", "base")
    git("commit", "--quiet", "-m", "base")
    actual_base = git("rev-parse", "HEAD")

    git("checkout", "--quiet", "-b", "stale-base")
    (repository / "old").write_text("outdated metadata\\n")
    git("add", "old")
    git("commit", "--quiet", "-m", "stale metadata base")
    stale_base = git("rev-parse", "HEAD")

    git("checkout", "--quiet", actual_base)
    (repository / "source").write_text("source\\n")
    git("add", "source")
    git("commit", "--quiet", "-m", "source")
    source_sha = git("rev-parse", "HEAD")

    merge_tree = git("rev-parse", "HEAD^{tree}")
    merge_sha = git("commit-tree", merge_tree, "-p", actual_base, "-p", source_sha)
    git("checkout", "--quiet", "--detach", merge_sha)

    summary = tmp_path / "summary"
    output = tmp_path / "output"
    env = {
        **os.environ,
        "EVENT_NAME": "pull_request",
        "REQUESTED_SHA": merge_sha,
        "EVENT_SHA": merge_sha,
        "SOURCE_COMMIT_SHA": stale_base if mismatched_source else source_sha,
        "BASE_COMMIT_SHA": stale_base,
        "REPEAT_COUNT": "1",
        "PR_REPEAT_COUNT": "3",
        "PR_DRAFT": "false",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    run = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        check=False,  # The negative case intentionally expects a nonzero exit.
        cwd=repository,
        env=env,
        capture_output=True,
        text=True,
    )
    if mismatched_source:
        assert run.returncode != 0
        assert "source SHA does not match merge parent" in run.stderr
    else:
        assert run.returncode == 0, run.stderr
        evidence = summary.read_text(encoding="utf-8")
        assert f"Base commit SHA: {actual_base}" in evidence
        assert f"Source commit SHA: {source_sha}" in evidence
        assert f"Tested merge commit SHA: {merge_sha}" in evidence
        assert f"Base commit SHA: {stale_base}" not in evidence
        assert "repeat_count=3" in output.read_text(encoding="utf-8")


def test_backend_fast_selector_is_stable_for_partial_checkouts(tmp_path) -> None:
    selected = ("backend/tests/test_jobs_foundation.py", "backend/tests/test_identity_tokens.py")
    for test_path in reversed(selected):
        path = tmp_path / test_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert backend_fast_test_paths(tmp_path) == tuple(
        test_path for test_path in BACKEND_FAST_TEST_PATHS if test_path in selected
    )


def _results(*, mode: str, selected: set[str]) -> dict[str, str]:
    results = {job: "success" for job in FULL_GATE_JOBS}
    results.update({job: "skipped" for job in FAST_ONLY_JOBS})
    if mode == "fast":
        results = {job: "skipped" for job in FULL_GATE_JOBS}
        results.update({job: "skipped" for job in FAST_ONLY_JOBS})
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


def test_full_gate_requires_every_full_job_and_skips_fast_only_jobs() -> None:
    results = _results(mode="full", selected=set())
    assert quality_gate_failures("full", set(), results) == {}
    results["backend-postgres"] = "skipped"
    assert quality_gate_failures("full", set(), results)["backend-postgres"] == {
        "expected": "success",
        "actual": "skipped",
    }


@pytest.mark.parametrize("bad_result", ["failure", "cancelled", "timed_out", "skipped", "missing"])
def test_full_gate_rejects_every_non_success_required_job_result(bad_result: str) -> None:
    results = _results(mode="full", selected=set())
    results["compose-integration"] = bad_result
    assert quality_gate_failures("full", set(), results)["compose-integration"] == {
        "expected": "success",
        "actual": bad_result,
    }


@pytest.mark.parametrize("bad_result", ["failure", "cancelled", "skipped", "missing"])
def test_full_gate_rejects_every_non_success_contracts_result(bad_result: str) -> None:
    results = _results(mode="full", selected=set())
    results["contracts-foundry"] = bad_result
    assert quality_gate_failures("full", set(), results) == {
        "contracts-foundry": {"expected": "success", "actual": bad_result}
    }


@pytest.mark.parametrize("lane", LANES)
def test_fast_gate_expects_the_contracts_job_to_be_skipped(lane: str) -> None:
    results = _results(mode="fast", selected={lane})
    assert results["contracts-foundry"] == "skipped"
    assert quality_gate_failures("fast", {lane}, results) == {}


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("        run: forge test\n", "        run: forge test || true\n", "must run: forge test"),
        (
            (
                "    # A change under contracts/ or .github/ never routes to Fast CI, so every such change runs this job.\n"
                "    if: needs.route.outputs.mode != 'fast'\n"
            ),
            "    if: false\n",
            "include the contracts Foundry job",
        ),
    ],
)
def test_workflow_policy_rejects_a_weakened_contracts_job(tmp_path, old: str, new: str, message: str) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "ci-cd.yml"
    content = workflow.read_text(encoding="utf-8")
    assert content.count(old) == 1
    workflow.write_text(content.replace(old, new), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        validate_workflows(tmp_path)


def test_full_gate_rejects_a_missing_required_job_result() -> None:
    results = _results(mode="full", selected=set())
    del results["compose-integration"]
    assert quality_gate_failures("full", set(), results)["compose-integration"] == {
        "expected": "success",
        "actual": "missing",
    }


@pytest.mark.parametrize("fast_only_job", FAST_ONLY_JOBS)
def test_full_gate_requires_fast_only_jobs_to_be_skipped(fast_only_job: str) -> None:
    results = _results(mode="full", selected=set())
    results[fast_only_job] = "success"
    assert quality_gate_failures("full", set(), results)[fast_only_job] == {
        "expected": "skipped",
        "actual": "success",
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


def test_workflow_policy_rejects_event_base_sha_for_pr_provenance(tmp_path) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "ci-cd.yml"
    content = workflow.read_text(encoding="utf-8")
    content = content.replace(
        "          PR_NUMBER: ${{ github.event.pull_request.number || '' }}\n",
        "          PR_NUMBER: ${{ github.event.pull_request.number || '' }}\n"
        "          PR_BASE_SHA: ${{ github.event.pull_request.base.sha || '' }}\n",
        1,
    )
    workflow.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="actual tested merge parent"):
        validate_workflows(tmp_path)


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


def test_workflow_policy_rejects_backend_fast_provisioning_postgres(tmp_path) -> None:
    _copy_workflows(tmp_path)
    workflow = tmp_path / ".github" / "workflows" / "ci-cd.yml"
    content = workflow.read_text(encoding="utf-8")
    content = content.replace(
        "      - name: Install only the locked backend test environment",
        "      - name: Start PostgreSQL\n        run: docker compose up -d\n      - name: Install only the locked backend test environment",
        1,
    )
    workflow.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="must not provision PostgreSQL"):
        validate_workflows(tmp_path)


@pytest.mark.parametrize(
    "path",
    ["storage/s3-compat/compose.yaml", "storage/s3-compat/tests/test_objects.py", "storage/s3-compat/uv.lock"],
)
def test_storage_gate_changes_route_to_full_ci(path: str) -> None:
    mode, _ = classify_run("pull_request", draft=True, action="synchronize", paths=[path])
    assert mode == "full"

def test_compose_source_verification_fetches_event_bound_commit() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci-cd.yml").read_text())
    scripts = [str(step.get("run", "")) for step in workflow["jobs"]["compose-integration"]["steps"]]
    verify = next(script for script in scripts if "fetched_source_sha" in script)
    assert 'git fetch --no-tags --depth=1 origin "$source_commit_sha"' in verify
    assert 'test "$fetched_source_sha" = "$source_commit_sha"' in verify
    assert 'refs/pull/${PR_NUMBER}/head' not in verify
