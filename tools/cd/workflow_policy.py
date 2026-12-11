"""Structural security checks for the two approved GitHub Actions workflows."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REQUIRED_CI = {
    "route", "validate", "backend-fast", "backend-postgres", "manager-fast", "simulator", "frontend",
    "storage-s3-compat", "contracts-foundry", "compose-integration", "image-archive-roundtrip", "local-setup-powershell",
    "quality-gate", "verified-main-artifact",
}
SHA_PIN = re.compile(r"[^/@\s]+/[^@\s]+@[0-9a-f]{40}$")


def _load(path: Path) -> dict:
    result = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    if not isinstance(result, dict):
        raise TypeError(f"workflow root is not a mapping: {path.name}")
    return result


def validate_workflows(root: Path = ROOT) -> None:
    workflow_dir = root / ".github" / "workflows"
    workflow_paths = list(workflow_dir.glob("*.yml")) + list(workflow_dir.glob("*.yaml"))
    files = sorted(path.name for path in workflow_paths)
    if files != ["ci-cd.yml", "test-concurrency.yml"]:
        raise ValueError("repository must retain exactly the primary and concurrency workflows")
    ci = _load(workflow_dir / "ci-cd.yml")
    triggers = ci.get("on") or {}
    pull_request = triggers.get("pull_request") or {}
    if "ready_for_review" not in (pull_request.get("types") or []):
        raise ValueError("ready-for-review must start Full CI without needing a source commit")
    manual = (triggers.get("workflow_dispatch") or {}).get("inputs") or {}
    commit_input = manual.get("commit_sha") or {}
    if commit_input.get("required") != "true" or commit_input.get("type") != "string":
        raise ValueError("manual Full CI must require an exact SHA input")
    concurrency = ci.get("concurrency") or {}
    if "inputs.commit_sha" not in str(concurrency.get("group", "")):
        raise ValueError("manual exact-SHA runs must have an SHA-specific concurrency group")
    if concurrency.get("cancel-in-progress") != "${{ github.event_name == 'pull_request' }}":
        raise ValueError("only superseded pull-request CI runs may be cancelled")
    all_docs = {path.name: path.read_text(encoding="utf-8") for path in workflow_paths}
    for name, content in all_docs.items():
        if re.search(r"(?m)^\s*pull_request_target\s*:", content):
            raise ValueError(f"{name} must not use pull_request_target")
        for line_no, line in enumerate(content.splitlines(), 1):
            match = re.match(r"\s*-?\s*uses:\s*(\S+)", line)
            if match and not match.group(1).startswith("./") and not SHA_PIN.fullmatch(match.group(1)):
                raise ValueError(f"{name}:{line_no} action is not pinned to a full commit SHA")
    permissions = ci.get("permissions") or {}
    if permissions != {"contents": "read"}:
        raise ValueError("workflow-wide permissions must remain contents: read")
    jobs = ci.get("jobs") or {}
    missing = REQUIRED_CI - set(jobs)
    if missing:
        raise ValueError("existing mandatory CI jobs are missing: " + ", ".join(sorted(missing)))
    if set(jobs) - REQUIRED_CI != {"publish-verified-images", "deploy-and-record"}:
        raise ValueError("CI/CD must retain exactly the two separately gated CD jobs")
    route = jobs["route"]
    if not all(name in (route.get("outputs") or {}) for name in ("mode", "backend", "manager", "simulator", "frontend")):
        raise ValueError("changed-path router must publish the selected CI mode and subsystem outputs")
    if "needs.route.outputs.mode != 'fast'" not in str(jobs["backend-postgres"].get("if", "")):
        raise ValueError("Full backend/PostgreSQL verification must not run as a Fast lane")
    backend = jobs["backend-postgres"]
    matrix = (backend.get("strategy") or {}).get("matrix") or {}
    shards = matrix.get("shard") or []
    if shards != ["1", "2", "3", "4"] or (backend.get("strategy") or {}).get("fail-fast") != "false":
        raise ValueError("Full backend/PostgreSQL CI must run four non-cancelling shards")
    if (backend.get("env") or {}).get("GPM_TEST_SHARD") != "${{ strategy.job-index }}/${{ strategy.job-total }}":
        raise ValueError("each backend shard must derive its index and total from the matrix")
    backend_steps = backend.get("steps") or []
    backend_names = [str(step.get("name", "")) for step in backend_steps]
    sanitize_index = next(
        (index for index, name in enumerate(backend_names) if "Sanitize backend test report" in name),
        None,
    )
    upload_index = next(
        (
            index for index, step in enumerate(backend_steps)
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        ),
        None,
    )
    if sanitize_index is None or upload_index is None or sanitize_index >= upload_index:
        raise ValueError("backend JUnit reports must be sanitized before shard artifacts upload")
    if "${{ strategy.job-index }}" not in str((backend_steps[upload_index].get("with") or {}).get("name", "")):
        raise ValueError("backend shard artifacts must have unique names")
    project_step = next(
        (step for step in backend_steps if "Create per-run disposable database identity" in str(step.get("name", ""))),
        None,
    )
    if not project_step or "${GPM_TEST_SHARD%%/*}" not in str(project_step.get("run", "")):
        raise ValueError("each backend shard must own a unique disposable PostgreSQL project")
    for name, lane in (
        ("backend-fast", "backend"),
        ("manager-fast", "manager"),
        ("simulator", "simulator"),
        ("frontend", "frontend"),
    ):
        if f"needs.route.outputs.{lane}" not in str((jobs[name] or {}).get("if", "")):
            raise ValueError(f"draft Fast CI must route {name} through its subsystem dependency")
    backend_fast_text = "\n".join(
        str(step.get("run", "")) + str(step.get("name", ""))
        for step in jobs["backend-fast"].get("steps") or []
    ).lower()
    if any(marker in backend_fast_text for marker in ("docker", "postgres", "playwright", "chromium", "npm ci")):
        raise ValueError("Backend Fast lane must not provision PostgreSQL or browser E2E dependencies")
    if "backend_fast_test_paths" not in backend_fast_text or "verify_junit_evidence.py" not in backend_fast_text:
        raise ValueError("Backend Fast must run the explicit unit allowlist and verify non-empty test evidence")
    backend_fast_uploads = [
        step for step in jobs["backend-fast"].get("steps") or []
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    if len(backend_fast_uploads) != 1 or (
        (backend_fast_uploads[0].get("with") or {}).get("if-no-files-found") != "error"
    ):
        raise ValueError("Backend Fast must fail if its required JUnit artifact is missing")
    manager_fast_text = "\n".join(
        str(step.get("run", "")) + str(step.get("name", ""))
        for step in jobs["manager-fast"].get("steps") or []
    ).lower()
    if any(marker in manager_fast_text for marker in ("docker", "postgres", "playwright", "chromium", "npm ci")):
        raise ValueError("Manager Fast lane must not provision PostgreSQL or browser E2E dependencies")
    if "manager_fast_test_paths" not in manager_fast_text or "pytest" not in manager_fast_text:
        raise ValueError("Manager Fast must run only allowlisted unit test files present in this checkout")
    if "GPM_TEST_SHARD" in manager_fast_text:
        raise ValueError("Manager Fast must not start the Full-CI PostgreSQL shard matrix")
    route_source = (root / "tools" / "ci" / "route_checks.py").read_text(encoding="utf-8")
    if "MANAGER_FAST_TEST_PATHS" not in route_source:
        raise ValueError("focused Manager unit test selection must be explicit and shared with CI")
    if jobs["contracts-foundry"].get("if") != "needs.route.outputs.mode != 'fast'":
        raise ValueError("every Full CI run must include the contracts Foundry job")
    contracts_commands = [str(step.get("run", "")).strip() for step in jobs["contracts-foundry"].get("steps") or []]
    for command in (
        "npm ci", "forge fmt --check", "forge build", "forge test",
        "node tools/check_abi.mjs", "node tools/check_digests.mjs",
    ):
        if command not in contracts_commands:
            raise ValueError(f"contracts Foundry job must run: {command}")
    if "needs.route.outputs.mode != 'fast'" not in str(jobs["compose-integration"].get("if", "")):
        raise ValueError("Compose integration must remain Full-CI-only")
    validate_source = next(
        (step for step in jobs["validate"].get("steps") or [] if step.get("id") == "source"),
        None,
    )
    if not validate_source:
        raise ValueError("Full CI must record source provenance from the tested merge commit")
    validate_source_text = str(validate_source.get("run", ""))
    if (
        "PR_BASE_SHA" in (validate_source.get("env") or {})
        or "github.event.pull_request.base.sha" in validate_source_text
    ):
        raise ValueError("PR provenance base must come from the actual tested merge parent")
    for fragment in (
        'git cat-file -p "$tested_merge_sha"',
        'test "${#merge_parents[@]}" -eq 2',
        'base_sha="${merge_parents[0]}"',
        'source_sha="${merge_parents[1]}"',
        'test "$source_sha" = "$PR_HEAD_SHA"',
        'git fetch --no-tags --depth=1 origin "$base_sha"',
        'source_tree_sha="$(git rev-parse "${source_sha}^{tree}")"',
        'base_tree_sha="$(git rev-parse "${base_sha}^{tree}")"',
        '"tested_merge_tree_sha": tested_merge_tree_sha or None',
    ):
        if fragment not in validate_source_text:
            raise ValueError("PR source context must verify the exact synthetic merge parents and their trees")
    compose_source = next(
        (
            step
            for step in jobs["compose-integration"].get("steps") or []
            if step.get("id") == "image-source"
        ),
        None,
    )
    if not compose_source:
        raise ValueError("Compose provenance must record source and base commit identities")
    compose_source_text = str(compose_source.get("run", ""))
    if (
        "BASE_COMMIT_SHA" in (compose_source.get("env") or {})
        or "github.event.pull_request.base.sha" in compose_source_text
    ):
        raise ValueError("Compose provenance base must come from the actual tested merge parent")
    for fragment in (
        'git cat-file -p "$TESTED_COMMIT_SHA"',
        'base_commit_sha="${merge_parents[0]}"',
        'source_commit_sha="${merge_parents[1]}"',
        'test "$source_commit_sha" = "$SOURCE_COMMIT_SHA"',
        'git fetch --no-tags --depth=1 origin "$base_commit_sha"',
        'source_tree_sha="$(git rev-parse "$source_commit_sha^{tree}")"',
        'base_tree_sha="$(git rev-parse "$base_commit_sha^{tree}")"',
    ):
        if fragment not in compose_source_text:
            raise ValueError("Compose provenance must bind image evidence to the synthetic merge parents")
    compose_outputs = jobs["compose-integration"].get("outputs") or {}
    if not all(name in compose_outputs for name in ("source_commit_sha", "base_commit_sha")):
        raise ValueError("Compose must expose exact source and base commit identities to archive verification")
    archive_steps = jobs["image-archive-roundtrip"].get("steps") or []
    archive_verify = next(
        (step for step in archive_steps if "Verify archive transfer, provenance" in str(step.get("name", ""))),
        None,
    )
    archive_env = (archive_verify or {}).get("env") or {}
    if (
        archive_env.get("SOURCE_COMMIT_SHA")
        != "${{ needs.compose-integration.outputs.source_commit_sha }}"
        or archive_env.get("BASE_COMMIT_SHA")
        != "${{ needs.compose-integration.outputs.base_commit_sha }}"
    ):
        raise ValueError("image archive verification must consume parent identities from Compose provenance")
    for job in jobs.values():
        for step in job.get("steps") or []:
            if (str(step.get("uses", "")).startswith("actions/checkout@")
                    and (step.get("with") or {}).get("ref") != "${{ inputs.commit_sha || github.sha }}"):
                raise ValueError("every CI/CD checkout must use the exact manual SHA or event SHA")
    gate = jobs["quality-gate"]
    if (gate.get("name") != "${{ needs.route.outputs.mode == 'fast' && 'Draft Fast CI (not merge gate)' || 'Required technical quality gate' }}"
            or gate.get("if") != "always()"):
        raise ValueError("Fast CI must have a distinct check name and cannot impersonate the required Full CI gate")
    expected_gate = REQUIRED_CI - {"quality-gate", "verified-main-artifact"}
    if set(gate.get("needs") or []) != expected_gate:
        raise ValueError("required quality gate dependencies changed or omit mandatory verification")
    gate_script = "\n".join(str(step.get("run", "")) for step in gate.get("steps") or [])
    for fragment in ("quality_gate_failures", "this check is not the merge gate", "Full CI"):
        if fragment not in gate_script:
            raise ValueError("draft Fast CI must verify selected work while keeping Full CI as the only merge gate")

    concurrency_path = workflow_dir / "test-concurrency.yml"
    concurrency_workflow = _load(concurrency_path)
    concurrency_triggers = concurrency_workflow.get("on") or {}
    concurrency_pr = concurrency_triggers.get("pull_request") or {}
    if "ready_for_review" not in (concurrency_pr.get("types") or []):
        raise ValueError("acceptance concurrency repetitions must run on Ready for review")
    concurrency_group = (concurrency_workflow.get("concurrency") or {})
    if concurrency_group.get("cancel-in-progress") != "${{ github.event_name == 'pull_request' }}":
        raise ValueError("manual and non-PR concurrency evidence must not be cancelled")
    concurrency_text = concurrency_path.read_text(encoding="utf-8")
    if "PR_REPEAT_COUNT: ${{ github.event.pull_request.draft && '1' || '3' }}" not in concurrency_text:
        raise ValueError("draft race checks may be reduced, but Ready-for-review must retain three repetitions")
    for fragment in (
        "Draft risk evidence (not acceptance)",
        "Ready three-round acceptance checkpoint",
        "Manual exact-SHA repetition evidence",
    ):
        if fragment not in concurrency_text:
            raise ValueError("concurrency summary must distinguish draft, Ready, and manual evidence")
    for job_name, job in jobs.items():
        job_permissions = job.get("permissions") or {}
        writes = {key: value for key, value in job_permissions.items() if str(value).lower() == "write"}
        if writes and job_name != "publish-verified-images":
            raise ValueError(f"unauthorized write permission in job {job_name}")
        if "queue" in (job.get("concurrency") or {}) and job_name != "publish-verified-images":
            raise ValueError(f"unsupported concurrency queue in job {job_name}")

    publisher = jobs.get("publish-verified-images")
    if not publisher:
        raise ValueError("verified image publisher job is missing")
    if set(publisher.get("permissions") or {}) != {"contents", "packages"}:
        raise ValueError("publisher must have only contents and package permissions")
    if publisher["permissions"].get("contents") != "read" or publisher["permissions"].get("packages") != "write":
        raise ValueError("only the publisher may receive packages: write")
    if set(publisher.get("needs") or []) != {"quality-gate", "compose-integration", "image-archive-roundtrip"}:
        raise ValueError("publisher must wait for the required gate and same-run archive evidence")
    condition = str(publisher.get("if", ""))
    for fragment in ("github.event_name", "refs/heads/main", "GPM_REGISTRY_PUBLISH_ENABLED",
                     "quality-gate.result", "image-archive-roundtrip.result"):
        if fragment not in condition:
            raise ValueError("publisher activation condition is incomplete")
    publisher_concurrency = publisher.get("concurrency") or {}
    if (not publisher_concurrency.get("group")
            or publisher_concurrency.get("queue") != "max"
            or publisher_concurrency.get("cancel-in-progress") != "false"):
        raise ValueError("publisher must use queue: max and preserve serialized active publications")

    deploy = jobs.get("deploy-and-record")
    if not deploy:
        raise ValueError("deployment controller job is missing")
    if deploy.get("permissions") not in (None, {"contents": "read"}):
        raise ValueError("deployment job must not receive additional GitHub write permissions")
    if set(deploy.get("needs") or []) != {"publish-verified-images"}:
        raise ValueError("deployment must consume a complete verified publication")
    deploy_condition = str(deploy.get("if", ""))
    required_deploy_gates = (
        "github.event_name", "refs/heads/main", "github.repository",
        "vars.GPM_DEPLOY_ENABLED == 'true'",
        "vars.GPM_DEPLOY_RUNNER_TRUST_APPROVED == 'true'",
        "vars.GPM_DEPLOY_RUNNER_IDENTITY_REF != ''",
        "vars.GPM_DEPLOY_RUNNER_IDENTITY_REF != 'PENDING'",
        "vars.GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF != ''",
        "vars.GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF != 'PENDING'",
        "vars.GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF != ''",
        "vars.GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF != 'PENDING'",
    )
    if any(fragment not in deploy_condition for fragment in required_deploy_gates):
        raise ValueError("deployment must be main-only and fail closed on explicit runner trust decisions")
    workflow_text = "\n".join(all_docs.values())
    if "runner.environment" in workflow_text or "GPM_DEPLOY_RUNNER_KIND" in workflow_text:
        raise ValueError("runner labels/environment metadata must not be treated as deployment isolation evidence")
    deploy_steps = deploy.get("steps") or []
    download_steps = [step for step in deploy_steps if step.get("uses", "").startswith("actions/download-artifact@")]
    if len(download_steps) != 1 or "runner.temp" not in str(download_steps[0].get("with", {}).get("path", "")):
        raise ValueError("deployment release artifact must stay outside the trusted source checkout")
    command_steps = [step for step in deploy_steps if "Verify manifest checksum" in str(step.get("name", ""))]
    if len(command_steps) != 1:
        raise ValueError("deployment must verify source identity before loading the controller")
    command_script = str(command_steps[0].get("run", ""))
    for fragment in (
        "tested_tree_sha", "git rev-parse HEAD", "git rev-parse 'HEAD^{tree}'",
        "git status --porcelain --untracked-files=all --ignored", "PYTHONDONTWRITEBYTECODE",
    ):
        if fragment not in command_script + "\n" + str(command_steps[0].get("env", {})):
            raise ValueError("deployment must verify exact source identity and reject untrusted checkout files")
    if "deployments: write" in "\n".join(all_docs.values()):
        raise ValueError("deployment permissions must not be granted to CI")


def main() -> int:
    try:
        validate_workflows()
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        print(f"FAIL: workflow security policy validation ({type(exc).__name__})", file=sys.stderr)
        return 1
    print("PASS: two-workflow structure, conservative Fast/Full routing, exact-SHA provenance, required gate, and separately gated CD jobs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
