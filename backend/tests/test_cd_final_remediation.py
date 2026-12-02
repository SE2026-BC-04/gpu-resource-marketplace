from __future__ import annotations

import json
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
    (tmp_path / "compose.deploy.yaml").write_text(
        "services:\n  api:\n    image: ${GPM_DEPLOY_BACKEND_IMAGE}\n",
        encoding="utf-8",
    )
    inputs.state_directory.mkdir(mode=0o700)
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-test"}
    operations.operation_budgets = {
        "compose_read": 4, "compose_mutation": 5, "recovery": 6,
    }
    observed: dict[str, object] = {}

    def completed(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        observed.update(kwargs)
        return subprocess.CompletedProcess(command, 0, "{}", "")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", completed)
    operations._compose("config")

    assert isinstance(observed.get("timeout"), (int, float))
    assert observed["timeout"] > 0


def test_compose_process_environment_cannot_override_release_or_approved_interpolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    inputs.state_directory.mkdir(mode=0o700)
    operations = DockerComposeOperations(inputs)
    trusted_backend = "ghcr.io/example/backend@sha256:" + "a" * 64
    operations.compose_env = {
        "GPM_DEPLOY_COMPOSE_PROJECT": "gpm-test",
        "GPM_DEPLOY_BACKEND_IMAGE": trusted_backend,
        "GPU_MARKETPLACE_PUBLIC_API_URL": "https://market.example",
    }
    operations.operation_budgets = {"compose_read": 5}
    monkeypatch.setenv("GPM_DEPLOY_BACKEND_IMAGE", "ghcr.io/attacker/backend:latest")
    monkeypatch.setenv("GPU_MARKETPLACE_PUBLIC_API_URL", "http://attacker.invalid")
    observed: dict[str, object] = {}

    def completed(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        observed.update(kwargs)
        env_file = Path(command[command.index("--env-file") + 1])
        observed["env_file_contents"] = env_file.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "{}", "")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", completed)
    operations._compose("config")

    process_env = observed.get("env")
    assert isinstance(process_env, dict)
    assert "GPM_DEPLOY_BACKEND_IMAGE" not in process_env
    assert "GPU_MARKETPLACE_PUBLIC_API_URL" not in process_env
    assert trusted_backend in str(observed["env_file_contents"])
    assert "https://market.example" in str(observed["env_file_contents"])


def test_compose_operation_budget_is_selected_by_operation_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inputs = _deployment_inputs(tmp_path)
    inputs.state_directory.mkdir(mode=0o700)
    operations = DockerComposeOperations(inputs)
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-test"}
    operations.operation_budgets = {"compose_read": 3, "compose_mutation": 7, "recovery": 11}
    calls: list[tuple[str, float]] = []

    def run(command: list[str], budget: str, operation: str, **_: object) -> subprocess.CompletedProcess[str]:
        calls.append((budget, operations.operation_budgets[budget]))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(operations, "_run_command", run)
    operations._compose("ps")
    operations.update({})
    operations._compose("up", "--detach", "--no-deps", "frontend", operation="recovery")

    assert calls == [("compose_read", 3), ("compose_mutation", 7), ("recovery", 11)]


def test_readiness_rejects_running_container_image_id_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    operations.operation_budgets = {"docker": 5, "compose_read": 5}
    operations.release = {"images": [], "expected_alembic_head": "0006_phase2b_schema"}
    operations.database_probe_release = operations.release
    operations.postgres_identity = {"container_id": "postgres-container"}
    operations.runtime_image_ids = {
        "frontend": "sha256:" + "a" * 64,
        "api": "sha256:" + "b" * 64,
        "manager": "sha256:" + "b" * 64,
        "simulator": "sha256:" + "c" * 64,
        "postgres": "sha256:" + "d" * 64,
    }
    services = [
        {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    ]
    monkeypatch.setattr("tools.cd.deploy_controller._read_protected_json", lambda _: {"readiness_timeout_seconds": 5})
    monkeypatch.setattr(
        operations, "_compose",
        lambda *args, **kwargs: subprocess.CompletedProcess(list(args), 0,
            "\n".join(json.dumps(item) for item in services), ""),
    )
    monkeypatch.setattr(
        operations, "_run_command",
        lambda command, *args, **kwargs: subprocess.CompletedProcess(command, 0, "sha256:" + "f" * 64, ""),
    )
    monkeypatch.setattr(operations, "_verify_public_ingress", lambda deadline: None)

    with pytest.raises(DeploymentBlocked, match="running container image identity"):
        operations.readiness()


def test_runtime_readiness_verifies_images_database_revision_and_config_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    operations.release = {
        "tested_commit_sha": "1" * 40,
        "expected_alembic_head": "0006_phase2b_schema",
        "deployment_config_identity": "sha256:" + "a" * 64,
    }
    operations.database_probe_release = operations.release
    operations.database_target = {
        "host": "postgres", "port": 5432,
        "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator",
    }
    operations.postgres_identity = {"container_id": "postgres-container"}
    operations.current_database_revision = "0006_phase2b_schema"
    readiness_deadline = 9999999999
    services = [
        {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    ]
    monkeypatch.setattr(
        operations, "_compose",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            list(args), 0, "\n".join(json.dumps(item) for item in services), ""),
    )
    verified: list[str] = []
    database_deadlines: list[float | None] = []
    monkeypatch.setattr(operations, "_verify_running_image_ids", lambda *_: verified.append("images"))
    def record_database_probe(*_args: object, **kwargs: object) -> None:
        verified.append("database")
        database_deadlines.append(kwargs.get("deadline"))
    monkeypatch.setattr(operations, "_probe_database_sessions", record_database_probe)
    monkeypatch.setattr(operations, "_verify_running_configuration", lambda *_args, **_kwargs: None, raising=False)
    monkeypatch.setattr(operations, "_read_current_database_revision", lambda *_args, **_kwargs: "0006_phase2b_schema")
    monkeypatch.setattr(operations, "_verify_effective_configuration", lambda *_: verified.append("configuration"))

    assert operations._verify_runtime_state(deadline=readiness_deadline, check_ingress=False)
    assert verified == ["images", "database", "configuration"]
    assert database_deadlines == [readiness_deadline]
    assert operations.current_database_revision == "0006_phase2b_schema"

    monkeypatch.setattr(operations, "_read_current_database_revision", lambda *_args, **_kwargs: "0005_phase2a_schema")
    operations.current_database_revision = "0005_phase2a_schema"
    with pytest.raises(DeploymentBlocked, match="database revision"):
        operations._verify_runtime_state(deadline=readiness_deadline, check_ingress=False)


def test_first_verified_readiness_persists_only_hashed_running_configuration_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    images = [
        {"service": "frontend", "digest_reference": "frontend@sha256:" + "a" * 64},
        {"service": "backend", "digest_reference": "backend@sha256:" + "b" * 64},
        {"service": "simulator", "digest_reference": "simulator@sha256:" + "c" * 64},
    ]
    release = {"images": images}
    operations.release = release
    operations.postgres_identity = {"configured_image": "postgres@sha256:" + "d" * 64}
    operations.operation_budgets = {"docker": 20}
    secret_value = "synthetic-secret"
    operations.approved_service_environment = {"api": {"TOKEN": secret_value}}
    services = [
        {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    ]
    image_refs = {
        "frontend": images[0]["digest_reference"], "api": images[1]["digest_reference"],
        "manager": images[1]["digest_reference"], "simulator": images[2]["digest_reference"],
        "postgres": operations.postgres_identity["configured_image"],
    }

    def inspect_container(command: list[str], *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        service = command[-1].removeprefix("container-")
        inspected = {
            "Config": {
                "Image": image_refs[service], "Env": ["MODE=production", f"TOKEN={secret_value}"],
                "Labels": {
                    "com.docker.compose.project": inputs.project_name,
                    "com.docker.compose.service": service,
                },
            },
            "HostConfig": {}, "Mounts": [], "NetworkSettings": {"Networks": {}},
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(inspected), "")

    monkeypatch.setattr(operations, "_run_command", inspect_container)
    operations._verify_running_configuration(services, deadline=9999999999)

    identity = release["runtime_config_identity"]
    assert identity["schema_version"] == 1
    assert set(identity["service_hashes"]) == {item["Service"] for item in services}
    assert all(value.startswith("sha256:") for value in identity["service_hashes"].values())
    assert "synthetic-secret" not in json.dumps(identity)

    operations.expected_runtime_config_identity = identity
    secret_value = "rotated-synthetic-secret"
    operations.approved_service_environment["api"]["TOKEN"] = secret_value
    operations._verify_running_configuration(services, deadline=9999999999)
    assert release["runtime_config_identity"] == identity
    operations.approved_service_environment["api"]["TOKEN"] = "unapproved-synthetic-secret"
    with pytest.raises(DeploymentBlocked, match="protected host configuration"):
        operations._verify_running_configuration(services, deadline=9999999999)


def test_runtime_readiness_rejects_drift_in_actual_running_container_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    services = [
        {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    ]
    postgres_image = "postgres@sha256:" + "d" * 64
    release = {
        "tested_commit_sha": "1" * 40,
        "expected_alembic_head": "0006_phase2b_schema",
        "deployment_config_identity": "sha256:" + "a" * 64,
        "images": [
            {"service": "frontend", "digest_reference": "frontend@sha256:" + "a" * 64},
            {"service": "backend", "digest_reference": "backend@sha256:" + "b" * 64},
            {"service": "simulator", "digest_reference": "simulator@sha256:" + "c" * 64},
        ],
        "runtime_config_identity": {
            "schema_version": 1,
            "service_hashes": {name: "sha256:" + "f" * 64
                               for name in ("frontend", "api", "manager", "simulator", "postgres")},
        },
    }
    operations.release = release
    operations.expected_runtime_config_identity = release["runtime_config_identity"]
    operations.database_probe_release = release
    operations.database_target = {
        "host": "postgres", "port": 5432,
        "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator",
    }
    operations.postgres_identity = {"container_id": "postgres-container", "configured_image": postgres_image}
    operations.current_database_revision = "0006_phase2b_schema"
    operations.operation_budgets = {"docker": 20}
    expected_images = {
        "frontend": release["images"][0]["digest_reference"],
        "api": release["images"][1]["digest_reference"],
        "manager": release["images"][1]["digest_reference"],
        "simulator": release["images"][2]["digest_reference"],
        "postgres": postgres_image,
    }

    monkeypatch.setattr(
        operations, "_compose",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            list(args), 0, "\n".join(json.dumps(item) for item in services), ""),
    )
    monkeypatch.setattr(operations, "_verify_running_image_ids", lambda *_: None)
    monkeypatch.setattr(operations, "_probe_database_sessions", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(operations, "_read_current_database_revision", lambda *_args, **_kwargs: "0006_phase2b_schema")
    monkeypatch.setattr(operations, "_verify_effective_configuration", lambda *_: None)

    def inspect_container(command: list[str], *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        container_id = command[-1]
        service = container_id.removeprefix("container-")
        config = {
            "Image": expected_images[service],
            "Env": ["APP_MODE=production", "TOKEN=synthetic-secret"],
            "Labels": {
                "com.docker.compose.project": inputs.project_name,
                "com.docker.compose.service": service,
                "com.docker.compose.config-hash": "a" * 64,
            },
        }
        if service == "api":
            config["Env"] = ["APP_MODE=drifted", "TOKEN=synthetic-secret"]
        inspected = {
            "Config": config, "HostConfig": {}, "Mounts": [],
            "NetworkSettings": {"Networks": {}},
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(inspected), "")

    monkeypatch.setattr(operations, "_run_command", inspect_container)
    with pytest.raises(DeploymentBlocked, match="running container configuration drifted") as error:
        operations._verify_runtime_state(deadline=9999999999, check_ingress=False)
    assert "synthetic-secret" not in str(error.value)


def test_database_probes_do_not_start_after_shared_readiness_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    operations = DockerComposeOperations(_deployment_inputs(tmp_path))
    release = {"images": [{"service": "backend", "digest_reference": "backend@sha256:" + "a" * 64}]}
    operations.release = release
    operations.database_probe_release = release
    operations.database_target = {
        "host": "postgres", "port": 5432,
        "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator",
    }
    operations.postgres_identity = {"container_id": "postgres-container"}
    operations.current_database_revision = "0006_phase2b_schema"
    operations.operation_budgets = {"docker": 20}
    services = [
        {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    ]
    started: list[list[str]] = []
    monkeypatch.setattr("tools.cd.deploy_controller.time.monotonic", lambda: 10.0)
    monkeypatch.setattr(
        operations, "_compose",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            list(args), 0, "\n".join(json.dumps(item) for item in services), ""),
    )
    monkeypatch.setattr(operations, "_verify_running_image_ids", lambda *_: None)
    monkeypatch.setattr(operations, "_read_current_database_revision", lambda *_args, **_kwargs: "0006_phase2b_schema")
    monkeypatch.setattr(operations, "_verify_effective_configuration", lambda *_: None)
    monkeypatch.setattr(
        "tools.cd.deploy_controller.subprocess.run",
        lambda command, **kwargs: started.append(command) or subprocess.CompletedProcess(command, 0, "", ""),
    )

    with pytest.raises(DeploymentBlocked, match="no remaining approved budget"):
        operations._verify_runtime_state(deadline=9.0, check_ingress=False)
    assert started == []


def test_runtime_readiness_rejects_effective_configuration_identity_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    operations.release = {
        "tested_commit_sha": "1" * 40,
        "expected_alembic_head": "0006_phase2b_schema",
        "deployment_config_identity": "sha256:" + "a" * 64,
        "images": [
            {"service": "frontend", "digest_reference": "frontend@sha256:" + "a" * 64},
            {"service": "backend", "digest_reference": "backend@sha256:" + "b" * 64},
            {"service": "simulator", "digest_reference": "simulator@sha256:" + "c" * 64},
        ],
    }
    operations.policy = {"deployment_config_revision": "approved-config-1"}
    operations.postgres_identity = {"configured_image": "postgres@sha256:" + "d" * 64}
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-test"}
    operations.effective_resource_limits = {}
    operations.effective_logging_policy = {}
    config = {"services": {"postgres": {"image": operations.postgres_identity["configured_image"]}}}
    monkeypatch.setattr(operations, "_effective_compose", lambda *_: config)
    monkeypatch.setattr("tools.cd.deploy_controller.validate_effective_compose", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.cd.deploy_controller._deployment_config_identity", lambda *_: "sha256:" + "e" * 64)

    with pytest.raises(DeploymentBlocked, match="configuration identity"):
        operations._verify_effective_configuration()


def _deployment_inputs(tmp_path: Path) -> DeploymentInputs:
    (tmp_path / "compose.deploy.yaml").write_text(
        "services:\n  api:\n    image: ${GPM_DEPLOY_BACKEND_IMAGE}\n", encoding="utf-8",
    )
    return DeploymentInputs(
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


def _release_for_preflight(tmp_path: Path) -> Path:
    sha = "1" * 40
    repository = "se2026-bc-04/gpu-resource-marketplace"
    workflow_url = f"https://github.com/{repository}/actions/runs/123"
    release = {
        "repository": repository, "tested_commit_sha": sha,
        "expected_alembic_head": "0006_phase2b_schema", "images": [],
    }
    for service, digest_char, image_char in (
        ("frontend", "a", "d"), ("backend", "b", "e"), ("simulator", "c", "f"),
    ):
        package = f"ghcr.io/{repository}-{service}"
        digest = "sha256:" + digest_char * 64
        image_id = "sha256:" + image_char * 64
        release["images"].append({
            "service": service, "digest_reference": f"{package}@{digest}",
            "image_id": image_id, "config_digest": image_id, "revision": sha,
            "os": "linux", "architecture": "amd64", "manifest_digest": digest,
            "source_reference": f"{package}:{sha}", "tag_reference": f"{package}:{sha}",
        })
    release.update({
        "source_commit_sha": sha, "source_tree_sha": "2" * 40,
        "tested_tree_sha": "2" * 40, "workflow_run_id": "123",
        "workflow_run_attempt": "1", "workflow_url": workflow_url,
        "quality_gate": {"name": "Required technical quality gate", "result": "success", "url": workflow_url},
    })
    path = tmp_path / "release.json"
    path.write_text(json.dumps(release), encoding="utf-8")
    return path


@pytest.mark.parametrize("mismatch", [
    "manager-host", "migration-database", "migration-role", "migration-reuses-api",
    "postgres-database", "postgres-reuses-api",
])
def test_preflight_rejects_database_target_or_identity_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mismatch: str,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    inputs.state_directory.mkdir(mode=0o700)
    target = {
        "host": "postgres", "port": 5432, "database_name": "gpu_marketplace",
        "migration_role": "gpm_db_migrator",
    }
    api_env = {
        "GPU_MARKETPLACE_DATABASE_URL": (
            "postgresql+psycopg://gpm_api_app:api-secret@postgres:5432/gpu_marketplace"
        ),
        "GPU_MARKETPLACE_JWT_SECRET": "j" * 32,
        "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": "l" * 32,
        "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": "c" * 32,
        "GPU_MARKETPLACE_CORS_ORIGINS": '["https://market.example"]',
    }
    manager_host = "other-db" if mismatch == "manager-host" else "postgres"
    manager_env = {
        "GPU_MARKETPLACE_DATABASE_URL": (
            f"postgresql+psycopg://gpm_manager_app:manager-secret@{manager_host}:5432/gpu_marketplace"
        ),
    }
    migration_db = "other_database" if mismatch == "migration-database" else "gpu_marketplace"
    migration_role = (
        "unapproved_migrator" if mismatch == "migration-role" else
        "gpm_api_app" if mismatch == "migration-reuses-api" else "gpm_db_migrator"
    )
    migration_env = {
        "GPU_MARKETPLACE_DATABASE_URL": (
            f"postgresql+psycopg://{migration_role}:migration-secret@postgres:5432/{migration_db}"
        ),
    }
    postgres_db = "other_database" if mismatch == "postgres-database" else "gpu_marketplace"
    postgres_user = "gpm_api_app" if mismatch == "postgres-reuses-api" else "gpm_owner"
    postgres_env = {
        "POSTGRES_DB": postgres_db, "POSTGRES_USER": postgres_user, "POSTGRES_PASSWORD": "owner-secret",
    }
    for path, values in (
        (inputs.api_env_file, api_env), (inputs.manager_env_file, manager_env),
        (inputs.migration_env_file, migration_env), (inputs.postgres_env_file, postgres_env),
    ):
        path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
        path.chmod(0o600)
    resource_limits = {
        f"GPM_DEPLOY_{service.upper()}_{dimension}": value
        for service in ("frontend", "api", "manager", "simulator", "postgres")
        for dimension, value in (("CPU_LIMIT", "1"), ("MEMORY_LIMIT", "1g"))
    }
    logging_policy = {"max_size": "10m", "max_files": "3"}
    policy = {
        "database_identity": "approved-marketplace-db", "database_target": target,
        "resource_limits": resource_limits, "logging_policy": logging_policy, "host_id": "test-host",
        "operation_budgets_seconds": {"source_verification": 1, "docker": 1,
            "compose_read": 1, "compose_mutation": 1, "migration": 1, "recovery": 1},
        "maintenance_authorization_ref": "decision-maintenance",
        "migration_compatibility_decision_ref": "decision-migration",
    }
    compose_env = {
        "GPM_DEPLOY_COMPOSE_PROJECT": inputs.project_name,
        "GPM_DEPLOY_POSTGRES_VOLUME": inputs.postgres_volume,
        "GPM_DEPLOY_API_ENV_FILE": str(inputs.api_env_file),
        "GPM_DEPLOY_MANAGER_ENV_FILE": str(inputs.manager_env_file),
        "GPM_DEPLOY_POSTGRES_ENV_FILE": str(inputs.postgres_env_file),
        **resource_limits,
        "GPM_DEPLOY_LOG_MAX_SIZE": logging_policy["max_size"],
        "GPM_DEPLOY_LOG_MAX_FILES": logging_policy["max_files"],
    }
    env_files = {
        inputs.api_env_file: api_env, inputs.manager_env_file: manager_env,
        inputs.migration_env_file: migration_env, inputs.postgres_env_file: postgres_env,
        inputs.deploy_env_file: compose_env,
    }
    evidence: dict = {}
    operations = DockerComposeOperations(inputs)
    monkeypatch.setattr("tools.cd.deploy_controller.validate_policy", lambda *_: None)
    monkeypatch.setattr("tools.cd.deploy_controller._verify_release_order", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.cd.deploy_controller.validate_deployment_env_file_scope", lambda *_: None)
    monkeypatch.setattr("tools.cd.deploy_controller.platform.node", lambda: "test-host")
    monkeypatch.setattr("tools.cd.deploy_controller.validate_effective_compose", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("tools.cd.deploy_controller._deployment_config_identity", lambda *_args: "sha256:" + "a" * 64)
    monkeypatch.setattr("tools.cd.deploy_controller.validate_migration_compatibility", lambda *_args: None)
    monkeypatch.setattr("tools.cd.deploy_controller._read_protected_json", lambda path: policy if path == inputs.deployment_policy_file else evidence)
    monkeypatch.setattr("tools.cd.deploy_controller._read_env_file", lambda path, **_: env_files[path])
    monkeypatch.setattr(operations, "_verify_compose_version", lambda: None)
    monkeypatch.setattr(operations, "_compose", lambda *args, **kwargs: subprocess.CompletedProcess(
        list(args), 0, json.dumps({"services": {}}), ""))
    monkeypatch.setattr(operations, "_run_command", lambda command, *args, **kwargs: subprocess.CompletedProcess(
        command, 0, "linux/amd64", ""))
    monkeypatch.setattr(operations, "_pull_release_images", lambda *_: None)
    monkeypatch.setattr(operations, "_verify_volume_identity", lambda: None)
    monkeypatch.setattr(operations, "_read_current_database_revision", lambda *_: "0006_phase2b_schema")

    release_path = _release_for_preflight(tmp_path)
    assert release_path == inputs.release_manifest
    release = json.loads(inputs.release_manifest.read_text(encoding="utf-8"))
    expected_message = {
        "manager-host": "same approved database target",
        "migration-database": "same approved database target",
        "migration-role": "identities must remain separate",
        "migration-reuses-api": "identities must remain separate",
        "postgres-database": "PostgreSQL service database differs",
        "postgres-reuses-api": "identities must remain separate",
    }[mismatch]
    with pytest.raises(DeploymentBlocked, match=expected_message):
        operations.preflight(release, None)


def test_database_session_probes_bind_api_manager_and_migration_to_one_approved_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _deployment_inputs(tmp_path)
    operations = DockerComposeOperations(inputs)
    release = {"images": [{"service": "backend", "digest_reference": "backend@sha256:" + "a" * 64}]}
    target = {"host": "postgres", "port": 5432, "database_name": "gpu_marketplace",
              "migration_role": "gpm_db_migrator"}
    env_files = {name: tmp_path / f"{name}.env" for name in ("API", "Manager", "Migration")}
    observed_commands: list[list[str]] = []

    def probe(command: list[str], *_: object, **__: object) -> subprocess.CompletedProcess[str]:
        observed_commands.append(command)
        user = {"api.env": "gpm_api_app", "manager.env": "gpm_manager_app",
                "migration.env": "gpm_db_migrator"}[
                    Path(command[command.index("--env-file") + 1]).name.lower()
                ]
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "database": "gpu_marketplace", "port": 5432, "user": user, "server": "172.20.0.2",
        }), "")

    monkeypatch.setattr(operations, "_run_command", probe)
    operations._probe_database_sessions(release, target, env_files)

    assert len(observed_commands) == 3
    assert all(command[command.index("--network") + 1] == "gpm-test_database" for command in observed_commands)
    assert all(command[-6] == release["images"][0]["digest_reference"] for command in observed_commands)
    assert all(command[-2:] == ["postgres", "5432"] for command in observed_commands)

    def different_server(command: list[str], *_: object, **__: object) -> subprocess.CompletedProcess[str]:
        user = {"api.env": "gpm_api_app", "manager.env": "gpm_manager_app",
            "migration.env": "gpm_db_migrator"}[
                Path(command[command.index("--env-file") + 1]).name.lower()
            ]
        server = "172.20.0.3" if user == "gpm_manager_app" else "172.20.0.2"
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "database": "gpu_marketplace", "port": 5432, "user": user, "server": server,
        }), "")

    monkeypatch.setattr(operations, "_run_command", different_server)
    with pytest.raises(DeploymentBlocked, match="different database servers") as error:
        operations._probe_database_sessions(release, target, env_files)
    assert "secret" not in str(error.value).lower()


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
