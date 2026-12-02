from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools.cd.deploy_controller import (
    DeploymentInputs,
    DockerComposeOperations,
    DeploymentBlocked,
    validate_migration_compatibility,
)


ROOT = Path(__file__).resolve().parents[2]


def test_deployment_runner_requires_explicit_isolation_decisions() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci-cd.yml").read_text(encoding="utf-8")

    assert "vars.GPM_DEPLOY_RUNNER_TRUST_APPROVED == 'true'" in workflow
    assert "vars.GPM_DEPLOY_RUNNER_IDENTITY_REF != ''" in workflow
    assert "vars.GPM_DEPLOY_RUNNER_IDENTITY_REF != 'PENDING'" in workflow
    assert "vars.GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF != ''" in workflow
    assert "vars.GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF != 'PENDING'" in workflow
    assert "vars.GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF != ''" in workflow
    assert "vars.GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF != 'PENDING'" in workflow
    assert "runner.environment" not in workflow


def test_rollback_compatibility_rejects_changed_effective_configuration() -> None:
    previous = {
        "tested_commit_sha": "0" * 40,
        "expected_alembic_head": "old_schema",
        "deployment_config_identity": "sha256:" + "a" * 64,
    }
    release = {
        "tested_commit_sha": "1" * 40,
        "expected_alembic_head": "new_schema",
        "deployment_config_identity": "sha256:" + "b" * 64,
    }
    policy = {
        "migration_compatibility_decision_ref": "migration-decision",
        "migration_compatibility": {
            "compatible": True,
            "decision_ref": "migration-decision",
            "from_revision": "old_schema",
            "to_revision": "new_schema",
            "target_release_sha": "1" * 40,
        },
        "rollback_compatibility_decision_ref": "rollback-decision",
        "rollback_compatibility": {
            "compatible": True,
            "decision_ref": "rollback-decision",
            "previous_release_sha": "0" * 40,
            "target_release_sha": "1" * 40,
            "previous_schema_head": "old_schema",
            "target_schema_head": "new_schema",
            "previous_deployment_config_identity": "sha256:" + "a" * 64,
            "target_deployment_config_identity": "sha256:" + "b" * 64,
            "current_database_revision": "new_schema",
        },
    }

    with pytest.raises(DeploymentBlocked, match="rollback compatibility"):
        validate_migration_compatibility(policy, "old_schema", release, previous)


def test_deployment_source_is_checked_before_controller_import() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci-cd.yml").read_text(encoding="utf-8")
    deploy_start = workflow.index("  deploy-and-record:")
    deploy_workflow = workflow[deploy_start:]

    assert "path: ${{ runner.temp }}/gpm-release-artifact" in deploy_workflow
    assert "git rev-parse HEAD" in deploy_workflow
    assert "git rev-parse 'HEAD^{tree}'" in deploy_workflow
    assert "git status --porcelain --untracked-files=all --ignored" in deploy_workflow
    assert "python3 -m tools.cd.deploy_controller" in deploy_workflow


def test_compose_host_command_has_an_explicit_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = DeploymentInputs(
        enabled="false", phase2_enabled="false", repository="repo",
        public_api_origin="https://market.example", release_manifest=tmp_path / "release.json",
        deploy_env_file=tmp_path / "deploy.env", api_env_file=tmp_path / "api.env",
        manager_env_file=tmp_path / "manager.env", postgres_env_file=tmp_path / "postgres.env",
        migration_env_file=tmp_path / "migration.env", backup_evidence_file=tmp_path / "backup.json",
        deployment_policy_file=tmp_path / "policy.json", compose_root=tmp_path,
        state_directory=tmp_path / "state", lock_file=tmp_path / "lock",
        project_name="gpm-test", postgres_volume="gpm-test-db", expected_host_id="test-host",
        expected_release_sha="1" * 40, expected_workflow_run_id="123", expected_workflow_attempt="1",
    )
    operations = DockerComposeOperations(inputs)
    inputs.state_directory.mkdir(mode=0o700)
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-test"}
    operations.operation_budgets = {"compose_read": 4}
    observed: dict[str, object] = {}

    def completed(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        observed.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", completed)
    operations._compose("config")

    assert isinstance(observed.get("timeout"), (int, float))
    assert observed["timeout"] > 0


def test_controller_rejects_unapproved_or_pending_runner_references() -> None:
    from tools.cd.deploy_controller import validate_runner_trust

    approved = {
        "GPM_DEPLOY_RUNNER_TRUST_APPROVED": "true",
        "GPM_DEPLOY_RUNNER_IDENTITY_REF": "decision/runner",
        "GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF": "decision/isolation",
        "GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF": "decision/docker",
    }
    assert validate_runner_trust(approved) == "decision/runner"
    for key in (
        "GPM_DEPLOY_RUNNER_IDENTITY_REF",
        "GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF",
        "GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF",
    ):
        pending = dict(approved, **{key: "PENDING"})
        with pytest.raises(DeploymentBlocked, match="runner identity and isolation"):
            validate_runner_trust(pending)
    unapproved = dict(approved, GPM_DEPLOY_RUNNER_TRUST_APPROVED="false")
    with pytest.raises(DeploymentBlocked, match="runner identity and isolation"):
        validate_runner_trust(unapproved)


@pytest.mark.parametrize("mismatch", ["tree", "untracked"])
def test_controller_checks_tested_tree_and_rejects_untrusted_checkout_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str,
) -> None:
    from tools.cd.deploy_controller import _verify_release_order

    release = {"tested_commit_sha": "1" * 40, "tested_tree_sha": "2" * 40}

    def git_result(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[-1:] == ["HEAD"]:
            return subprocess.CompletedProcess(command, 0, release["tested_commit_sha"], "")
        if command[-2:] == ["rev-parse", "HEAD^{tree}"]:
            tree = "f" * 40 if mismatch == "tree" else release["tested_tree_sha"]
            return subprocess.CompletedProcess(command, 0, tree, "")
        if command[-1:] == ["--ignored"]:
            status = "?? compose.override.yaml\n" if mismatch == "untracked" else ""
            return subprocess.CompletedProcess(command, 0, status, "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("tools.cd.deploy_controller._run_bounded", git_result)
    expected = "checkout tree" if mismatch == "tree" else "untracked source/configuration"
    with pytest.raises(DeploymentBlocked, match=expected):
        _verify_release_order(tmp_path, None, release, timeout=5)


def test_deployment_configuration_identity_tracks_approved_config_revision(
    tmp_path: Path,
) -> None:
    from tools.cd.deploy_controller import _deployment_config_identity

    for relative in ("compose.deploy.yaml", "tools/cd/deploy_controller.py", "tools/cd/compose_contract.py"):
        source = tmp_path / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(relative, encoding="utf-8")
    config = {"services": {"api": {"image": "backend@sha256:abc",
                                     "environment": {"DATABASE_URL": "secret-value"}}}}
    env = {
        "GPM_DEPLOY_API_ENV_FILE": "/protected/api.env",
        "GPU_MARKETPLACE_PUBLIC_API_URL": "https://market.example",
    }
    first = _deployment_config_identity(
        tmp_path, {"deployment_config_revision": "host-config-7"}, config, env,
    )
    changed_image_and_secrets = {"services": {"api": {
        "image": "backend@sha256:def", "environment": {"DATABASE_URL": "rotated-secret"},
    }}}
    same_approved_config = _deployment_config_identity(
        tmp_path, {"deployment_config_revision": "host-config-7"}, changed_image_and_secrets, env,
    )
    changed_revision = _deployment_config_identity(
        tmp_path, {"deployment_config_revision": "host-config-8"}, config, env,
    )
    changed_effective_compose = _deployment_config_identity(
        tmp_path,
        {"deployment_config_revision": "host-config-7"},
        {"services": {"api": {"image": "backend@sha256:abc", "ports": ["127.0.0.1:28001:8000"]}}},
        env,
    )

    assert first == same_approved_config
    assert first != changed_revision
    assert first != changed_effective_compose
    assert "secret-value" not in first and "rotated-secret" not in same_approved_config


@pytest.mark.parametrize("invalid", [0, -1, float("nan"), float("inf"), True])
def test_host_operation_budget_requires_positive_finite_owner_values(invalid: float) -> None:
    from tools.cd.deploy_controller import validate_operation_budgets

    budgets = {
        "source_verification": 1,
        "docker": invalid,
        "compose_read": 1,
        "compose_mutation": 1,
        "migration": 1,
        "recovery": 1,
    }
    with pytest.raises(DeploymentBlocked, match="positive finite"):
        validate_operation_budgets({"operation_budgets_seconds": budgets})


def test_readiness_deadline_caps_host_command_and_prevents_late_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    operations = DockerComposeOperations(DeploymentInputs(
        enabled="false", phase2_enabled="false", repository="repo",
        public_api_origin="https://market.example", release_manifest=tmp_path / "release.json",
        deploy_env_file=tmp_path / "deploy.env", api_env_file=tmp_path / "api.env",
        manager_env_file=tmp_path / "manager.env", postgres_env_file=tmp_path / "postgres.env",
        migration_env_file=tmp_path / "migration.env", backup_evidence_file=tmp_path / "backup.json",
        deployment_policy_file=tmp_path / "policy.json", compose_root=tmp_path,
        state_directory=tmp_path / "state", lock_file=tmp_path / "lock",
        project_name="gpm-test", postgres_volume="gpm-test-db", expected_host_id="test-host",
        expected_release_sha="1" * 40, expected_workflow_run_id="123", expected_workflow_attempt="1",
    ))
    operations.operation_budgets = {
        "source_verification": 10, "docker": 20, "compose_read": 30,
        "compose_mutation": 40, "migration": 50, "recovery": 60,
    }
    monkeypatch.setattr("tools.cd.deploy_controller.time.monotonic", lambda: 10.0)
    seen: dict[str, object] = {}

    def completes(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", completes)
    operations._run_command(
        ["docker", "compose", "ps"], "compose_read", "readiness probe", deadline=10.5,
    )
    assert seen["timeout"] == pytest.approx(0.5)
    with pytest.raises(DeploymentBlocked, match="no remaining approved budget"):
        operations._run_command(
            ["docker", "compose", "ps"], "compose_read", "readiness probe", deadline=9.0,
        )
