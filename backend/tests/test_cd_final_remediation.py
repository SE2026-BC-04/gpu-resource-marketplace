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
