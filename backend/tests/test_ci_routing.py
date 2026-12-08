from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tools.ci.route_checks import classify_run, validate_manual_target
from tools.cd.workflow_policy import ROOT, validate_workflows


@pytest.mark.parametrize(
    ("event", "draft", "action", "paths", "mode", "selected"),
    [
        ("pull_request", True, "synchronize", ["backend/src/app.py", "backend/tests/test_app.py"], "fast", {"backend"}),
        ("pull_request", True, "opened", ["simulator/src/dispatch.py"], "fast", {"simulator"}),
        ("pull_request", True, "synchronize", ["frontend/src/App.tsx"], "fast", {"frontend"}),
        ("pull_request", True, "synchronize", ["backend/src/app.py", "frontend/src/App.tsx"], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "synchronize", ["backend/src/app.py", "compose.yaml"], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "synchronize", ["backend/../../.github/workflows/ci-cd.yml"], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "synchronize", ["README.md"], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "synchronize", [], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "synchronize", None, "full", {"backend", "simulator", "frontend"}),
        ("pull_request", True, "ready_for_review", ["backend/src/app.py"], "full", {"backend", "simulator", "frontend"}),
        ("pull_request", False, "synchronize", ["frontend/src/App.tsx"], "full", {"backend", "simulator", "frontend"}),
        ("workflow_dispatch", False, "", None, "full", {"backend", "simulator", "frontend"}),
        ("push", False, "", None, "full", {"backend", "simulator", "frontend"}),
    ],
)
def test_draft_fast_routing_isolates_one_known_subsystem_and_fails_full_on_ambiguity(
    event: str,
    draft: bool,
    action: str,
    paths: list[str] | None,
    mode: str,
    selected: set[str],
) -> None:
    actual_mode, actual_selected = classify_run(event, draft=draft, action=action, paths=paths)
    assert actual_mode == mode
    assert actual_selected == selected


def test_manual_full_ci_requires_the_exact_checked_out_sha() -> None:
    sha = "a" * 40
    validate_manual_target("workflow_dispatch", sha, sha)
    with pytest.raises(ValueError, match="40-character"):
        validate_manual_target("workflow_dispatch", "not-a-sha", sha)
    with pytest.raises(ValueError, match="does not match"):
        validate_manual_target("workflow_dispatch", sha, "b" * 40)


def test_workflow_policy_accepts_fast_full_and_exact_sha_contracts() -> None:
    validate_workflows()


def _copy_workflows(root: Path) -> None:
    target = root / ".github" / "workflows"
    target.mkdir(parents=True)
    source = ROOT / ".github" / "workflows"
    for name in ("ci-cd.yml", "test-concurrency.yml"):
        shutil.copyfile(source / name, target / name)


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
