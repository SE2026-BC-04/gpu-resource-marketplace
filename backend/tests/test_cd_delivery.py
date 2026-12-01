from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from tools.cd.compose_contract import validate_effective_compose, validate_public_api_origin
from tools.cd.deploy_controller import (
    DeploymentBlocked,
    DeploymentController,
    DeploymentInputs,
    DockerComposeOperations,
    _lock_is_held,
    _release_compose_environment,
    _services_healthy,
    validate_policy,
)
from tools.cd.publisher import VerifiedImagePublisher, verify_archive
from tools.cd.workflow_policy import validate_workflows


def _compose_config() -> dict:
    backend = "ghcr.io/org/backend@sha256:" + "b" * 64
    refs = {
        "frontend": "ghcr.io/org/frontend@sha256:" + "a" * 64,
        "api": backend,
        "manager": backend,
        "simulator": "ghcr.io/org/simulator@sha256:" + "c" * 64,
        "postgres": "postgres:16.15-bookworm@sha256:" + "d" * 64,
    }
    services = {
        name: {
            "image": ref,
            "networks": {"database": None},
            "deploy": {"resources": {"limits": {"cpus": "0.5", "memory": "512M"}}},
            "logging": {"driver": "local", "options": {"max-size": "10m", "max-file": "3"}},
        }
        for name, ref in refs.items()
    }
    for name in ("frontend", "api", "manager", "simulator"):
        services[name]["build"] = None
    services["frontend"]["environment"] = {"GPU_MARKETPLACE_PUBLIC_API_URL": "https://market.example"}
    services["postgres"]["ports"] = []
    services["simulator"]["networks"] = {"app": None}
    return {
        "services": services,
        "volumes": {"postgres-data": {"name": "stable-data"}},
        "networks": {"database": {"internal": True}},
    }


@pytest.mark.parametrize("url", [
    "http://market.example", "https://market.example/api/v1", "https://user:pass@market.example",
    "https://market.example?token=x", "https://market.example/#frag", "https://market.example/x",
    "https://market.example:99999", "https://market.example:", "https://market.example\\evil",
])
def test_deployment_public_api_url_rejects_non_origin(url: str) -> None:
    with pytest.raises(ValueError):
        validate_public_api_origin(url)


def test_deployment_public_api_url_accepts_https_origin() -> None:
    assert validate_public_api_origin("https://market.example") == "https://market.example"
    assert validate_public_api_origin("https://MARKET.example:443/") == "https://market.example"


def test_effective_compose_enforces_five_digest_services_and_network_boundaries() -> None:
    validate_effective_compose(
        _compose_config(), backend_ref="ghcr.io/org/backend@sha256:" + "b" * 64,
        frontend_ref="ghcr.io/org/frontend@sha256:" + "a" * 64,
        simulator_ref="ghcr.io/org/simulator@sha256:" + "c" * 64,
        volume_name="stable-data", public_api_origin="https://market.example",
    )


@pytest.mark.parametrize("mutation", ["extra", "build", "port", "network", "volume", "api-url", "backend"])
def test_effective_compose_rejects_boundary_drift(mutation: str) -> None:
    config = _compose_config()
    if mutation == "extra":
        config["services"]["worker"] = {}
    elif mutation == "build":
        config["services"]["api"]["build"] = {"context": "backend"}
    elif mutation == "port":
        config["services"]["postgres"]["ports"] = [{"target": 5432}]
    elif mutation == "network":
        config["services"]["simulator"]["networks"]["database"] = None
    elif mutation == "volume":
        config["volumes"]["postgres-data"]["name"] = "new-data-volume"
    elif mutation == "api-url":
        config["services"]["frontend"]["environment"]["GPU_MARKETPLACE_PUBLIC_API_URL"] = "https://market.example/api/v1"
    elif mutation == "backend":
        config["services"]["manager"]["image"] = "ghcr.io/org/other@sha256:" + "e" * 64
    with pytest.raises(ValueError):
        validate_effective_compose(
            config, backend_ref="ghcr.io/org/backend@sha256:" + "b" * 64,
            frontend_ref="ghcr.io/org/frontend@sha256:" + "a" * 64,
            simulator_ref="ghcr.io/org/simulator@sha256:" + "c" * 64,
            volume_name="stable-data", public_api_origin="https://market.example",
        )


def _archive_fixture(tmp_path: Path, *, event: str = "push") -> tuple[Path, Path, Path, dict]:
    sha = "1" * 40
    tree = "2" * 40
    repo = "se2026-bc-04/gpu-resource-marketplace"
    refs = [f"ghcr.io/{repo}/{service}:{sha}" for service in ("frontend", "backend", "simulator")]
    archive = tmp_path / "images.tar"
    with tarfile.open(archive, "w") as tar:
        payload = json.dumps([{"RepoTags": [ref]} for ref in refs]).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(payload)
        import io
        tar.addfile(info, io.BytesIO(payload))
    checksum = tmp_path / "images.tar.sha256"
    archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum.write_text(f"{archive_sha}  images.tar\n", encoding="utf-8")
    provenance = {
        "event": event,
        "source_commit_sha": sha,
        "base_commit_sha": None,
        "tested_merge_commit_sha": None,
        "tested_commit_sha": sha,
        "tested_tree_sha": tree,
        "tested_merge_tree_sha": None,
        "source_tree_sha": tree,
        "base_tree_sha": None,
        "repository": repo,
        "workflow_run_id": "1234",
        "workflow_run_attempt": "1",
        "provenance_schema_version": 2,
        "images": [
            {"service": service, "reference": ref, "image_id": "sha256:" + str(index) * 64,
             "revision": sha, "os": "linux", "architecture": "amd64"}
            for index, (service, ref) in enumerate(zip(("frontend", "backend", "simulator"), refs, strict=True), start=1)
        ],
    }
    provenance_path = tmp_path / "provenance.json"
    provenance_path.write_text(json.dumps(provenance), encoding="utf-8")
    return archive, checksum, provenance_path, provenance


def test_archive_verification_binds_checksum_source_tree_and_exact_images(tmp_path: Path) -> None:
    archive, checksum, provenance_file, _ = _archive_fixture(tmp_path)
    record, digest = verify_archive(
        archive, checksum, provenance_file,
        repository="se2026-bc-04/gpu-resource-marketplace", tested_sha="1" * 40,
        tested_tree="2" * 40, run_id="1234", run_attempt="1",
    )
    assert record["tested_tree_sha"] == "2" * 40
    assert digest == hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum.write_text("0" * 64 + "  images.tar\n", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        verify_archive(archive, checksum, provenance_file,
                       repository="se2026-bc-04/gpu-resource-marketplace",
                       tested_sha="1" * 40, tested_tree="2" * 40, run_id="1234", run_attempt="1")


class _FakeDocker:
    def __init__(self, *, fail_first_push_after_commit: bool = False,
                 pull_error: str = "manifest unknown") -> None:
        self.images: dict[str, dict] = {}
        self.registry: dict[str, dict] = {}
        self.fail_first_push_after_commit = fail_first_push_after_commit
        self.pull_error = pull_error
        self.pushes = 0

    @staticmethod
    def _digest(ref: str) -> str:
        return "sha256:" + hashlib.sha256(ref.encode()).hexdigest()

    def run(self, args: list[str], *, input_text: str | None = None,
            check: bool = True) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["image", "load"]:
            return subprocess.CompletedProcess(args, 0, "loaded", "")
        if args[:2] == ["image", "inspect"]:
            ref = args[2]
            item = self.images[ref]
            return subprocess.CompletedProcess(args, 0, json.dumps([item]), "")
        if args[0] == "pull":
            ref = args[1]
            if "@" in ref:
                tag = ref.rsplit("@", 1)[0] + ":" + next(
                    (tag.rsplit(":", 1)[1] for tag, value in self.registry.items()
                     if "@" in ref and value["digest"] == ref.rsplit("@", 1)[1]), ""
                )
            else:
                tag = ref
            if tag not in self.registry:
                return subprocess.CompletedProcess(args, 1, "", self.pull_error)
            value = self.registry[tag]
            self.images[ref] = dict(value["image"], RepoDigests=[f"{tag.rsplit(':', 1)[0]}@{value['digest']}"])
            return subprocess.CompletedProcess(args, 0, "pulled", "")
        if args[0] == "image" and args[1] == "tag":
            self.images[args[3]] = dict(self.images[args[2]], RepoDigests=[])
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "push":
            self.pushes += 1
            ref = args[1]
            image = dict(self.images[ref], RepoDigests=[])
            digest = self._digest(ref)
            self.registry[ref] = {"image": image, "digest": digest}
            if self.fail_first_push_after_commit and self.pushes == 1:
                return subprocess.CompletedProcess(args, 1, "", "connection dropped after upload")
            return subprocess.CompletedProcess(args, 0, f"digest: {digest} size: 100", "")
        return subprocess.CompletedProcess(args, 0, "", "")


def _install_fake_sources(fake: _FakeDocker, provenance: dict) -> None:
    for item in provenance["images"]:
        fake.images[item["reference"]] = {
            "Id": item["image_id"], "Os": item["os"], "Architecture": item["architecture"],
            "Config": {"Labels": {"org.opencontainers.image.revision": item["revision"]}},
            "RepoDigests": [],
        }


def test_publisher_reconciles_unknown_push_outcome_and_writes_complete_manifest(tmp_path: Path) -> None:
    archive, _, _, provenance = _archive_fixture(tmp_path)
    fake = _FakeDocker(fail_first_push_after_commit=True)
    _install_fake_sources(fake, provenance)
    target = VerifiedImagePublisher(fake, target_prefix="localhost:5000/gpm-release", push_attempts=2)
    result = target.publish(archive, provenance, hashlib.sha256(archive.read_bytes()).hexdigest(),
                            output_manifest=tmp_path / "release.json",
                            source_context={"source_commit_sha": "1" * 40, "source_tree_sha": "2" * 40},
                            quality_gate_url="https://github.com/org/repo/actions/runs/1234",
                            expected_alembic_head="0006_head")
    assert [item["service"] for item in result["images"]] == ["frontend", "backend", "simulator"]
    assert all("@sha256:" in item["digest_reference"] for item in result["images"])
    assert (tmp_path / "release.json").is_file()
    assert fake.pushes == 1


def test_publisher_fails_closed_on_conflicting_existing_tag_without_manifest(tmp_path: Path) -> None:
    archive, _, _, provenance = _archive_fixture(tmp_path)
    fake = _FakeDocker()
    _install_fake_sources(fake, provenance)
    target_tag = "localhost:5000/gpm-release-frontend:" + provenance["tested_commit_sha"]
    fake.registry[target_tag] = {
        "image": {"Id": "sha256:" + "0" * 64, "Os": "linux", "Architecture": "amd64",
                  "Config": {"Labels": {"org.opencontainers.image.revision": "0" * 40}}, "RepoDigests": []},
        "digest": "sha256:" + "0" * 64,
    }
    output = tmp_path / "should-not-exist.json"
    with pytest.raises(ValueError, match="identity mismatch"):
        VerifiedImagePublisher(fake, target_prefix="localhost:5000/gpm-release", push_attempts=1).publish(
            archive, provenance, hashlib.sha256(archive.read_bytes()).hexdigest(),
            output_manifest=output,
            source_context={"source_commit_sha": "1" * 40, "source_tree_sha": "2" * 40},
            quality_gate_url="url", expected_alembic_head=None,
        )
    assert not output.exists()
    assert fake.pushes == 0


def test_publisher_does_not_overwrite_when_existing_tag_lookup_is_ambiguous(tmp_path: Path) -> None:
    archive, _, _, provenance = _archive_fixture(tmp_path)
    fake = _FakeDocker(pull_error="unauthorized: denied")
    _install_fake_sources(fake, provenance)
    output = tmp_path / "must-not-exist.json"
    with pytest.raises(RuntimeError, match="tag state is unknown"):
        VerifiedImagePublisher(
            fake, target_prefix="localhost:5000/gpm-release", push_attempts=2,
        ).publish(
            archive, provenance, hashlib.sha256(archive.read_bytes()).hexdigest(),
            output_manifest=output,
            source_context={"source_commit_sha": "1" * 40, "source_tree_sha": "2" * 40},
            quality_gate_url="url", expected_alembic_head=None,
        )
    assert fake.pushes == 0
    assert not output.exists()


def _release(tmp_path: Path) -> Path:
    sha = "1" * 40
    record = {
        "schema_version": 1, "repository": "se2026-bc-04/gpu-resource-marketplace",
        "tested_commit_sha": sha, "expected_alembic_head": "0006_phase2b_schema",
        "images": [
            {"service": service,
             "digest_reference": f"ghcr.io/se2026-bc-04/gpu-resource-marketplace-{service}@sha256:{index * 64:064x}",
             "manifest_digest": f"sha256:{index * 64:064x}"}
            for index, service in enumerate(("frontend", "backend", "simulator"), start=1)
        ],
    }
    path = tmp_path / "release.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def test_compose_image_digests_are_taken_from_the_verified_release_manifest(tmp_path: Path) -> None:
    release = json.loads(_release(tmp_path).read_text(encoding="utf-8"))
    configured = {
        "GPM_DEPLOY_BACKEND_IMAGE": "stale-tag",
        "GPU_MARKETPLACE_PUBLIC_API_URL": "http://localhost:8000/api/v1",
        "GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production",
    }
    result = _release_compose_environment(configured, release, "https://market.example")
    refs = {item["service"]: item["digest_reference"] for item in release["images"]}
    assert result["GPM_DEPLOY_FRONTEND_IMAGE"] == refs["frontend"]
    assert result["GPM_DEPLOY_BACKEND_IMAGE"] == refs["backend"]
    assert result["GPM_DEPLOY_SIMULATOR_IMAGE"] == refs["simulator"]
    assert result["GPU_MARKETPLACE_PUBLIC_API_URL"] == "https://market.example"
    assert configured["GPM_DEPLOY_BACKEND_IMAGE"] == "stale-tag"


@pytest.fixture
def deploy_inputs(tmp_path: Path) -> DeploymentInputs:
    release = _release(tmp_path)
    return DeploymentInputs(
        enabled="true", phase2_enabled="false", repository="se2026-bc-04/gpu-resource-marketplace",
        public_api_origin="https://market.example", release_manifest=release,
        deploy_env_file=tmp_path / "deploy.env", api_env_file=tmp_path / "api.env",
        manager_env_file=tmp_path / "manager.env", postgres_env_file=tmp_path / "postgres.env",
        migration_env_file=tmp_path / "migration.env", backup_evidence_file=tmp_path / "backup.json",
        deployment_policy_file=tmp_path / "policy.json", compose_root=tmp_path,
        state_directory=tmp_path / "state", lock_file=tmp_path / "lock",
        project_name="gpm-production", postgres_volume="stable-volume", expected_host_id="host-1",
    )


class _FakeOperations:
    def __init__(self, *, fail: str | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.fail == name:
            raise RuntimeError("secret connection string must never be recorded")

    def preflight(self, release: dict) -> None:
        self._call("preflight")

    def verify_backup(self) -> None:
        self._call("backup")

    def migrate(self, release: dict) -> None:
        self._call("migrate")

    def update(self, release: dict) -> None:
        self._call("update")

    def readiness(self) -> None:
        self._call("readiness")

    def recover(self, previous: dict) -> None:
        self._call("recover")


class _LockCheckingOperations(_FakeOperations):
    def __init__(self, lock_path: Path) -> None:
        super().__init__()
        self.lock_path = lock_path

    def _call(self, name: str) -> None:
        assert _lock_is_held(self.lock_path), f"controller released its host lock before {name}"
        super()._call(name)


def test_deployment_requires_independent_exact_activation_and_phase2_off(deploy_inputs: DeploymentInputs) -> None:
    ops = _FakeOperations()
    with pytest.raises(DeploymentBlocked, match="exact lowercase"):
        DeploymentController(DeploymentInputs(**{**deploy_inputs.__dict__, "enabled": "TRUE"}), ops).run()
    with pytest.raises(DeploymentBlocked, match="Phase 2"):
        DeploymentController(DeploymentInputs(**{**deploy_inputs.__dict__, "phase2_enabled": "true"}), ops).run()
    assert ops.calls == []


def test_deployment_controller_records_one_continuous_success_path(deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    ops = _FakeOperations()
    outcome = DeploymentController(deploy_inputs, ops).run()
    assert ops.calls == ["preflight", "backup", "migrate", "update", "readiness"]
    assert outcome["status"] == "SUCCEEDED"
    stored = json.loads((deploy_inputs.state_directory / "deployment-state.json").read_text())
    assert stored["last_successful_release"]["tested_commit_sha"] == "1" * 40
    assert "secret connection string" not in json.dumps(stored)


def test_host_lock_covers_preflight_backup_migration_update_and_readiness(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    ops = _LockCheckingOperations(deploy_inputs.lock_file)
    outcome = DeploymentController(deploy_inputs, ops).run()
    assert outcome["status"] == "SUCCEEDED"
    assert ops.calls == ["preflight", "backup", "migrate", "update", "readiness"]


def test_migration_failure_is_recorded_without_database_downgrade_or_app_rollback(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    ops = _FakeOperations(fail="migrate")
    with pytest.raises(DeploymentBlocked, match="outcome recorded"):
        DeploymentController(deploy_inputs, ops).run()
    stored = json.loads((deploy_inputs.state_directory / "deployment-state.json").read_text())
    assert stored["status"] == "FAILED"
    assert stored["recovery"] == "DATABASE_STATE_REQUIRES_OPERATOR_RECONCILIATION"
    assert "recover" not in ops.calls
    assert "RuntimeError" == stored["failure_type"]
    assert "secret connection string" not in json.dumps(stored)


def test_readiness_failure_restores_only_previous_application_digests(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    deploy_inputs.state_directory.mkdir()
    previous = json.loads(_release(deploy_inputs.state_directory).read_text())
    (deploy_inputs.state_directory / "deployment-state.json").write_text(json.dumps({
        "status": "SUCCEEDED", "last_successful_release": previous,
    }))
    ops = _FakeOperations(fail="readiness")
    with pytest.raises(DeploymentBlocked):
        DeploymentController(deploy_inputs, ops).run()
    assert ops.calls[-1] == "recover"
    assert "migrate" in ops.calls and "recover" in ops.calls
    state = json.loads((deploy_inputs.state_directory / "deployment-state.json").read_text())
    assert state["recovery"] == "PREVIOUS_APPLICATION_RELEASE_RESTORED"
    assert state["last_successful_release"] == previous


def test_backup_gate_requires_owner_policy_and_recent_restore_evidence() -> None:
    policy = {
        "policy_id": "PENDING", "host_id": "host-1", "maintenance_authorization_ref": "PENDING",
        "migration_compatibility_decision_ref": "PENDING", "backup_retention_days": 1,
        "backup_cadence_hours": 24, "backup_rpo_seconds": 1, "backup_rto_seconds": 1,
        "backup_key_custody_ref": "PENDING", "restore_test_interval_days": 1,
        "host_sizing_evidence_ref": "PENDING", "resource_limits_evidence_ref": "PENDING",
        "log_retention_policy_ref": "PENDING", "readiness_timeout_seconds": 60,
    }
    evidence = {"verified": True, "encrypted": True, "off_host": True,
                "backup_id": "backup-1", "storage_location": "external-target",
                "sha256": "a" * 64,
                "restore_test": {"status": "passed"},
                "created_at": "2026-12-01T00:00:00+00:00",
                "policy": {key: value for key, value in policy.items() if key in (
                    "backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
                    "backup_rto_seconds", "backup_key_custody_ref", "restore_test_interval_days",
                    "host_sizing_evidence_ref", "resource_limits_evidence_ref")}}
    with pytest.raises(DeploymentBlocked):
        validate_policy(policy, evidence)


def test_backup_policy_accepts_matching_current_evidence_and_rejects_stale_restore() -> None:
    now = datetime.now(timezone.utc)
    policy = {
        "policy_id": "owner-policy-1", "host_id": "host-1",
        "maintenance_authorization_ref": "decision-1",
        "migration_compatibility_decision_ref": "decision-2",
        "backup_retention_days": 30, "backup_cadence_hours": 24,
        "backup_rpo_seconds": 3600, "backup_rto_seconds": 7200,
        "backup_key_custody_ref": "key-owner-1", "restore_test_interval_days": 30,
        "host_sizing_evidence_ref": "measurement-1",
        "resource_limits_evidence_ref": "measurement-2",
        "log_retention_policy_ref": "decision-3", "readiness_timeout_seconds": 600,
        "resource_limits": {"api": "measured"}, "logging_policy": {"max_size": "measured"},
    }
    backup_policy = {key: policy[key] for key in (
        "backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
        "backup_rto_seconds", "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
    )}
    evidence = {
        "verified": True, "encrypted": True, "off_host": True,
        "backup_id": "backup-1", "storage_location": "external-target",
        "sha256": "a" * 64, "policy": backup_policy,
        "created_at": now.isoformat(),
        "restore_test": {"status": "passed", "completed_at": now.isoformat()},
    }
    validate_policy(policy, evidence)
    evidence["restore_test"]["completed_at"] = (now - timedelta(days=31)).isoformat()
    with pytest.raises(DeploymentBlocked, match="restore-test evidence is older"):
        validate_policy(policy, evidence)


def test_deployment_readiness_requires_all_five_running_and_healthy_services() -> None:
    names = ("frontend", "api", "manager", "simulator", "postgres")
    ready = [{"Service": name, "State": "running", "Health": "healthy"} for name in names]
    assert _services_healthy(ready)
    assert not _services_healthy(ready[:-1])
    assert not _services_healthy([{**ready[0], "Health": ""}, *ready[1:]])
    assert not _services_healthy([{**ready[0], "Health": "unhealthy"}, *ready[1:]])
    assert not _services_healthy([*ready, ready[0]])


def test_compose_failure_is_redacted_and_temporary_interpolation_is_removed(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    deploy_inputs.state_directory.mkdir()
    operations = DockerComposeOperations(deploy_inputs)
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production"}
    seen: dict[str, str] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env_path = Path(command[command.index("--env-file") + 1])
        seen["contents"] = env_path.read_text(encoding="utf-8")
        seen["path"] = str(env_path)
        return subprocess.CompletedProcess(command, 1, "", "sensitive diagnostic")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", fake_run)
    with pytest.raises(DeploymentBlocked) as error:
        operations._compose("config")
    assert "gpm-production" in seen["contents"]
    assert "sensitive diagnostic" not in str(error.value)
    assert not Path(seen["path"]).exists()


def test_ci_contains_only_two_workflows_and_fail_closed_cd_jobs() -> None:
    validate_workflows()


def test_workflow_policy_rejects_a_third_permanent_workflow(tmp_path: Path) -> None:
    target = tmp_path / ".github" / "workflows"
    target.mkdir(parents=True)
    original = Path(".github/workflows")
    for name in ("ci-cd.yml", "test-concurrency.yml"):
        (target / name).write_text((original / name).read_text(encoding="utf-8"), encoding="utf-8")
    (target / "deployment.yml").write_text("name: unexpected\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly the primary and concurrency workflows"):
        validate_workflows(tmp_path)


def test_workflow_policy_rejects_write_permission_outside_publisher(tmp_path: Path) -> None:
    target = tmp_path / ".github" / "workflows"
    target.mkdir(parents=True)
    original = Path(".github/workflows")
    workflow = (original / "ci-cd.yml").read_text(encoding="utf-8")
    workflow = workflow.replace(
        "  validate:\n    name: Validate source, locks, and Compose\n",
        "  validate:\n    name: Validate source, locks, and Compose\n    permissions:\n      contents: write\n",
        1,
    )
    (target / "ci-cd.yml").write_text(workflow, encoding="utf-8")
    (target / "test-concurrency.yml").write_text(
        (original / "test-concurrency.yml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="unauthorized write permission"):
        validate_workflows(tmp_path)
