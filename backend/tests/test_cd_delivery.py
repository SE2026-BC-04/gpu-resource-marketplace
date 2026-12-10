from __future__ import annotations

import hashlib
import json
import subprocess
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Self

import pytest

from tools.cd import local_registry_test, publish_cli
from tools.cd.compose_contract import (
    validate_deployment_env_file_scope,
    validate_effective_compose,
    validate_public_api_origin,
)
from tools.cd.deploy_controller import (
    DeploymentBlocked,
    DeploymentController,
    DeploymentInputs,
    DockerComposeOperations,
    _lock_is_held,
    _release_compose_environment,
    _services_healthy,
    _validate_preflight_response,
    _validate_public_root_response,
    load_release,
    validate_migration_compatibility,
    validate_policy,
)
from tools.cd.publisher import VerifiedImagePublisher, verify_archive
from tools.cd.validate_compose import validate_with_compose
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


def test_effective_compose_accepts_json_normalized_cpu_and_memory_limits() -> None:
    config = _compose_config()
    for service in config["services"].values():
        service["deploy"]["resources"]["limits"] = {
            "cpus": 0.5,
            "memory": 512 * 1024 * 1024,
        }
    expected = {
        name: {"cpus": "0.50", "memory": "512M"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    }

    validate_effective_compose(
        config, backend_ref="ghcr.io/org/backend@sha256:" + "b" * 64,
        frontend_ref="ghcr.io/org/frontend@sha256:" + "a" * 64,
        simulator_ref="ghcr.io/org/simulator@sha256:" + "c" * 64,
        volume_name="stable-data", public_api_origin="https://market.example",
        resource_limits=expected,
    )


def test_effective_compose_rejects_semantically_different_resource_limits() -> None:
    config = _compose_config()
    expected = {
        name: {"cpus": "0.5", "memory": "512M"}
        for name in ("frontend", "api", "manager", "simulator", "postgres")
    }
    config["services"]["frontend"]["deploy"]["resources"]["limits"]["cpus"] = 0.75

    with pytest.raises(ValueError, match="frontend resource limit fields.*cpus"):
        validate_effective_compose(
            config, backend_ref="ghcr.io/org/backend@sha256:" + "b" * 64,
            frontend_ref="ghcr.io/org/frontend@sha256:" + "a" * 64,
            simulator_ref="ghcr.io/org/simulator@sha256:" + "c" * 64,
            volume_name="stable-data", public_api_origin="https://market.example",
            resource_limits=expected,
        )


def test_deployment_compose_validation_preserves_scoped_env_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _compose_config()
    refs = {
        "frontend": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-frontend@sha256:" + "a" * 64,
        "api": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend@sha256:" + "b" * 64,
        "manager": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend@sha256:" + "b" * 64,
        "simulator": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-simulator@sha256:" + "c" * 64,
    }
    for name, reference in refs.items():
        config["services"][name]["image"] = reference
    config["volumes"]["postgres-data"]["name"] = "gpm-production-postgres-data"
    for name, cpus, memory in (
        ("frontend", "0.5", "512M"), ("api", "1", "1G"),
        ("manager", "0.5", "512M"), ("simulator", "0.5", "512M"),
        ("postgres", "1", "1G"),
    ):
        config["services"][name]["deploy"]["resources"]["limits"] = {
            "cpus": cpus, "memory": memory,
        }
    observed_command: list[str] = []

    def fake_compose(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        observed_command.extend(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(config), "")

    (tmp_path / "compose.deploy.yaml").write_text(
        """services:
  api:
    env_file:
      - ${GPM_DEPLOY_API_ENV_FILE:?Protected API environment file is required}
  manager:
    env_file:
      - ${GPM_DEPLOY_MANAGER_ENV_FILE:?Protected Manager environment file is required}
  postgres:
    env_file:
      - ${GPM_DEPLOY_POSTGRES_ENV_FILE:?Protected PostgreSQL environment file is required}
""",
        encoding="utf-8",
    )
    monkeypatch.setattr("tools.cd.validate_compose.subprocess.run", fake_compose)
    validate_with_compose(tmp_path, docker="docker-test")

    assert "--no-env-resolution" in observed_command
    assert observed_command.count("-f") == 1
    assert observed_command[observed_command.index("-f") + 1] == str(tmp_path / "compose.deploy.yaml")


def test_deployment_env_file_scope_rejects_cross_service_reference(tmp_path: Path) -> None:
    override = tmp_path / "compose.deploy.yaml"
    override.write_text(
        """services:
  api:
    env_file:
      - ${GPM_DEPLOY_MANAGER_ENV_FILE:?Protected Manager environment file is required}
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="api must use its dedicated protected host environment file"):
        validate_deployment_env_file_scope(override)


@pytest.mark.parametrize(
    ("service", "variable"),
    [
        ("api", "GPU_MARKETPLACE_JWT_SECRET"),
        ("manager", "GPU_MARKETPLACE_DATABASE_URL"),
        ("postgres", "POSTGRES_PASSWORD"),
    ],
)
def test_deployment_env_file_scope_rejects_inline_environment(
    tmp_path: Path, service: str, variable: str,
) -> None:
    override = tmp_path / "compose.deploy.yaml"
    env_files = {
        "api": "GPM_DEPLOY_API_ENV_FILE",
        "manager": "GPM_DEPLOY_MANAGER_ENV_FILE",
        "postgres": "GPM_DEPLOY_POSTGRES_ENV_FILE",
    }
    lines = ["services:"]
    for name, env_variable in env_files.items():
        lines.extend([
            f"  {name}:",
            "    env_file:",
            f"      - ${{{env_variable}:?Protected environment file is required}}",
        ])
        if name == service:
            lines.extend(["    environment:", f"      {variable}: inline-secret"])
    override.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match=f"{service} must not define protected variables inline"):
        validate_deployment_env_file_scope(override)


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


def test_manual_archive_verification_requires_provenance_for_the_exact_requested_sha(tmp_path: Path) -> None:
    archive, checksum, provenance_file, provenance = _archive_fixture(tmp_path, event="workflow_dispatch")
    provenance["requested_commit_sha"] = "1" * 40
    provenance_file.write_text(json.dumps(provenance), encoding="utf-8")
    verified, _ = verify_archive(
        archive, checksum, provenance_file,
        repository="se2026-bc-04/gpu-resource-marketplace", tested_sha="1" * 40,
        tested_tree="2" * 40, run_id="1234", run_attempt="1", event="workflow_dispatch",
        requested_sha="1" * 40,
    )
    assert verified["requested_commit_sha"] == "1" * 40


@pytest.mark.parametrize("requested_sha", [None, "3" * 40, "not-a-sha"])
def test_manual_archive_verification_rejects_missing_or_mismatched_requested_sha(
    tmp_path: Path, requested_sha: str | None
) -> None:
    archive, checksum, provenance_file, provenance = _archive_fixture(tmp_path, event="workflow_dispatch")
    provenance["requested_commit_sha"] = "1" * 40
    provenance_file.write_text(json.dumps(provenance), encoding="utf-8")
    with pytest.raises(ValueError, match="requested"):
        verify_archive(
            archive, checksum, provenance_file,
            repository="se2026-bc-04/gpu-resource-marketplace", tested_sha="1" * 40,
            tested_tree="2" * 40, run_id="1234", run_attempt="1", event="workflow_dispatch",
            requested_sha=requested_sha,
        )


def test_local_registry_verification_uses_requested_tested_sha_not_workflow_default_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tested_sha = "1" * 40
    monkeypatch.setenv("GPM_LOCAL_REGISTRY_PREFIX", "127.0.0.1:5000/gpm-ci/gpu-resource-marketplace")
    monkeypatch.setenv("GITHUB_SHA", "2" * 40)
    monkeypatch.setenv("TESTED_COMMIT_SHA", tested_sha)
    monkeypatch.setenv("GPM_REQUESTED_COMMIT_SHA", tested_sha)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setattr(local_registry_test.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "", ""))

    def fake_publish(argv: list[str]) -> int:
        output_index = argv.index("--output") + 1
        Path(argv[output_index]).write_text(
            json.dumps({
                "images": [{}, {}, {}],
                "tested_commit_sha": tested_sha,
                "requested_commit_sha": tested_sha,
            }),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(local_registry_test, "publish_main", fake_publish)
    assert local_registry_test.main() == 0


def test_manual_workflow_dispatch_cannot_enter_registry_publication_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GPM_REGISTRY_PUBLISH_ENABLED", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setenv("GITHUB_REPOSITORY", "SE2026-BC-04/gpu-resource-marketplace")
    result = publish_cli.main([
        "--archive", str(tmp_path / "archive.tar"),
        "--checksum", str(tmp_path / "archive.sha256"),
        "--provenance", str(tmp_path / "provenance.json"),
        "--target-prefix", "ghcr.io/se2026-bc-04/gpu-resource-marketplace",
        "--output", str(tmp_path / "release.json"),
    ])
    assert result == 1


class _FakeDocker:
    def __init__(self, *, fail_first_push_after_commit: bool = False,
                 pull_error: str = "manifest unknown") -> None:
        self.images: dict[str, dict] = {}
        self.registry: dict[str, dict] = {}
        self.fail_first_push_after_commit = fail_first_push_after_commit
        self.pull_error = pull_error
        self.pushes = 0
        self.push_refs: list[str] = []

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
            self.push_refs.append(ref)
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
    assert fake.pushes == len(provenance["images"])
    assert len(set(fake.push_refs)) == len(provenance["images"])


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
    tree = "2" * 40
    repository = "se2026-bc-04/gpu-resource-marketplace"
    run_id = "12345"
    workflow_url = f"https://github.com/{repository}/actions/runs/{run_id}"
    record = {
        "schema_version": 1, "event": "push", "repository": repository,
        "source_commit_sha": sha, "source_tree_sha": tree,
        "base_commit_sha": None, "base_tree_sha": None,
        "tested_commit_sha": sha, "tested_tree_sha": tree,
        "tested_merge_commit_sha": None, "tested_merge_tree_sha": None,
        "workflow_run_id": run_id, "workflow_run_attempt": "1",
        "workflow_url": workflow_url,
        "quality_gate": {"name": "Required technical quality gate", "result": "success", "url": workflow_url},
        "archive_sha256": "a" * 64, "archive_artifact_id": "98765",
        "provenance_sha256": "b" * 64, "provenance_schema_version": 2,
        "created_at": datetime.now(UTC).isoformat(),
        "expected_alembic_head": "0006_phase2b_schema",
        "images": [],
    }
    for index, service in enumerate(("frontend", "backend", "simulator"), start=1):
        package = f"ghcr.io/{repository}-{service}"
        digest = f"sha256:{index:064x}"
        record["images"].append({
            "service": service,
            "source_reference": f"ghcr.io/{repository}/{service}:{sha}",
            "tag_reference": f"{package}:{sha}",
            "digest_reference": f"{package}@{digest}",
            "manifest_digest": digest,
            "image_id": f"sha256:{index + 10:064x}",
            "config_digest": f"sha256:{index + 10:064x}",
            "revision": sha, "os": "linux", "architecture": "amd64",
        })
    path = tmp_path / "release.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(record)
    path.write_text(raw, encoding="utf-8")
    path.with_suffix(path.suffix + ".sha256").write_text(
        f"{hashlib.sha256(raw.encode()).hexdigest()}  {path.name}\n", encoding="utf-8"
    )
    return path


def test_release_manifest_is_bound_to_checksum_commit_and_workflow_attempt(tmp_path: Path) -> None:
    path = _release(tmp_path)
    record = load_release(
        path, "SE2026-BC-04/gpu-resource-marketplace", "1" * 40, "12345", "1",
    )
    assert record["tested_commit_sha"] == "1" * 40

    with pytest.raises(DeploymentBlocked, match="exact main commit"):
        load_release(path, "SE2026-BC-04/gpu-resource-marketplace", "3" * 40, "12345", "1")
    with pytest.raises(DeploymentBlocked, match="workflow run or attempt"):
        load_release(path, "SE2026-BC-04/gpu-resource-marketplace", "1" * 40, "12345", "2")

    path.write_text(path.read_text(encoding="utf-8").replace('"event": "push"', '"event": "pull_request"'), encoding="utf-8")
    with pytest.raises(DeploymentBlocked, match="checksum is invalid"):
        load_release(path, "SE2026-BC-04/gpu-resource-marketplace", "1" * 40, "12345", "1")


def test_migration_and_app_rollback_compatibility_are_bound_to_exact_revisions() -> None:
    release = {
        "tested_commit_sha": "1" * 40,
        "expected_alembic_head": "0006_phase2b_schema",
    }
    previous = {
        "tested_commit_sha": "0" * 40,
        "expected_alembic_head": "0005_phase2a_schema",
    }
    policy = {
        "migration_compatibility_decision_ref": "owner-decision-1",
        "migration_compatibility": {
            "compatible": True,
            "decision_ref": "owner-decision-1",
            "from_revision": "0005_phase2a_schema",
            "to_revision": "0006_phase2b_schema",
            "target_release_sha": "1" * 40,
        },
        "rollback_compatibility_decision_ref": "owner-decision-2",
        "rollback_compatibility": {
            "compatible": True,
            "decision_ref": "owner-decision-2",
            "previous_release_sha": "0" * 40,
            "target_release_sha": "1" * 40,
            "previous_schema_head": "0005_phase2a_schema",
            "target_schema_head": "0006_phase2b_schema",
            "previous_deployment_config_identity": "sha256:" + "a" * 64,
            "target_deployment_config_identity": "sha256:" + "a" * 64,
            "current_database_revision": "0006_phase2b_schema",
        },
    }
    previous["deployment_config_identity"] = "sha256:" + "a" * 64
    release["deployment_config_identity"] = "sha256:" + "a" * 64
    validate_migration_compatibility(policy, "0005_phase2a_schema", release, previous)

    with pytest.raises(DeploymentBlocked, match="actual database and release"):
        validate_migration_compatibility(policy, "0004_old_schema", release, previous)
    policy["rollback_compatibility"]["target_release_sha"] = "2" * 40
    with pytest.raises(DeploymentBlocked, match="rollback compatibility evidence"):
        validate_migration_compatibility(policy, "0005_phase2a_schema", release, previous)


def test_public_ingress_probes_require_same_https_origin_and_api_cors_contract() -> None:
    origin = "https://market.example"
    _validate_public_root_response(200, "https://market.example/", origin)
    _validate_public_root_response(200, "https://market.example/api/v1/auth/login", origin,
                                   "/api/v1/auth/login")
    with pytest.raises(DeploymentBlocked, match="public HTTPS ingress"):
        _validate_public_root_response(200, "https://other.example/", origin)
    with pytest.raises(DeploymentBlocked, match="public HTTPS ingress"):
        _validate_public_root_response(200, "http://market.example/", origin)
    with pytest.raises(DeploymentBlocked, match="public HTTPS ingress"):
        _validate_public_root_response(200, "https://market.example/", origin,
                                       "/api/v1/auth/login")

    _validate_preflight_response(200, {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key, X-Request-ID",
    }, origin)
    with pytest.raises(DeploymentBlocked, match="API preflight"):
        _validate_preflight_response(200, {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type",
        }, origin)


def test_public_ingress_smoke_uses_frontend_and_unmodified_api_preflight_paths(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    operations = DockerComposeOperations(deploy_inputs)
    observed: list[tuple[str, str, float]] = []

    class _Response:
        def __init__(self, url: str, *, preflight: bool) -> None:
            self.status = 200
            self.url = url
            self.headers = {
                "Access-Control-Allow-Origin": "https://market.example",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key, X-Request-ID",
            } if preflight else {"Content-Type": "text/html"}

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def geturl(self) -> str:
            return self.url

    def fake_urlopen(request: object, *, timeout: float) -> _Response:
        url = request.full_url  # type: ignore[attr-defined]
        method = request.get_method()  # type: ignore[attr-defined]
        observed.append((url, method, timeout))
        return _Response(url, preflight=method == "OPTIONS")

    monkeypatch.setattr("tools.cd.deploy_controller.urlopen", fake_urlopen)
    operations._verify_public_ingress(time.monotonic() + 30)

    assert [(url, method) for url, method, _ in observed] == [
        ("https://market.example/", "GET"),
        ("https://market.example/api/v1/auth/login", "OPTIONS"),
    ]
    assert all(timeout > 0 for _, _, timeout in observed)


def test_application_recovery_is_reported_only_after_readiness_checks(
    deploy_inputs: DeploymentInputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "target").mkdir()
    (tmp_path / "previous").mkdir()
    current = json.loads(_release(tmp_path / "target").read_text(encoding="utf-8"))
    previous = json.loads(_release(tmp_path / "previous").read_text(encoding="utf-8"))
    current["deployment_config_identity"] = "sha256:" + "a" * 64
    previous["tested_commit_sha"] = "0" * 40
    previous["expected_alembic_head"] = "0005_phase2a_schema"
    previous["deployment_config_identity"] = current["deployment_config_identity"]
    previous["runtime_config_identity"] = {
        "schema_version": 1,
        "service_hashes": {service: "sha256:" + "f" * 64
                           for service in ("frontend", "api", "manager", "simulator", "postgres")},
    }
    for image in previous["images"]:
        image["revision"] = "0" * 40
    policy = {
        "rollback_compatibility_decision_ref": "rollback-owner-decision",
        "rollback_compatibility": {
            "compatible": True,
            "decision_ref": "rollback-owner-decision",
            "previous_release_sha": "0" * 40,
            "target_release_sha": "1" * 40,
            "previous_schema_head": "0005_phase2a_schema",
            "target_schema_head": "0006_phase2b_schema",
            "previous_deployment_config_identity": current["deployment_config_identity"],
            "target_deployment_config_identity": current["deployment_config_identity"],
            "current_database_revision": current["expected_alembic_head"],
        },
        "readiness_timeout_seconds": 5,
    }
    operations = DockerComposeOperations(deploy_inputs)
    operations.release = current
    operations.policy = policy
    operations.current_database_revision = current["expected_alembic_head"]
    operations.database_probe_release = current
    operations.database_target = {
        "host": "postgres", "port": 5432,
        "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator",
    }
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production"}
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    observed_commands: list[tuple[tuple[str, ...], str]] = []
    database_identity = {
        "container_id": "container-before",
        "image_id": "sha256:" + "d" * 64,
        "volume_name": deploy_inputs.postgres_volume,
        "volume_created_at": "2026-12-01T00:00:00Z",
        "volume_driver": "local",
        "volume_scope": "local",
        "configured_image": "postgres@sha256:" + "e" * 64,
    }
    operations.postgres_identity = database_identity.copy()
    operations.runtime_image_ids = operations._runtime_ids_from_release(
        current, database_identity["image_id"],
    )
    snapshot_calls: list[dict] = []

    def fake_compose(*args: str, env_file: Path | None = None, check: bool = True,
                     deadline: float | None = None,
                     operation: str = "compose_mutation") -> subprocess.CompletedProcess[str]:
        observed_commands.append((args, operation))
        if args[0] == "up":
            assert env_file is not None
            env_contents = env_file.read_text(encoding="utf-8")
            assert previous["images"][1]["digest_reference"] in env_contents
            return subprocess.CompletedProcess(list(args), 0, "", "")
        services = [
            {"Service": name, "State": "running", "Health": "healthy", "ID": f"container-{name}"}
            for name in ("frontend", "api", "manager", "simulator", "postgres")
        ]
        return subprocess.CompletedProcess(list(args), 0,
                                           "\n".join(json.dumps(item) for item in services), "")

    class _Response:
        status = 200

        def __init__(self, url: str) -> None:
            self.url = url
            self.headers = {
                "Access-Control-Allow-Origin": "https://market.example",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Authorization, Content-Type, Idempotency-Key, X-Request-ID",
            }

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def geturl(self) -> str:
            return self.url

    monkeypatch.setattr(operations, "_compose", fake_compose)
    monkeypatch.setattr(
        operations,
        "_snapshot_postgres_identity",
        lambda: snapshot_calls.append(database_identity.copy()) or database_identity.copy(),
        raising=False,
    )
    monkeypatch.setattr(operations, "_verify_running_image_ids", lambda *_: None)
    monkeypatch.setattr(operations, "_probe_database_sessions", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(operations, "_verify_running_configuration", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(operations, "_read_current_database_revision",
                        lambda *_args, **_kwargs: current["expected_alembic_head"])
    monkeypatch.setattr(operations, "_verify_effective_configuration", lambda *_: None)
    monkeypatch.setattr("tools.cd.deploy_controller._read_protected_json", lambda _: policy)
    monkeypatch.setattr(
        "tools.cd.deploy_controller.urlopen",
        lambda request, *, timeout: _Response(request.full_url),
    )

    operations.recover(previous)

    rollback_calls = [(args, operation) for args, operation in observed_commands if args[0] == "up"]
    assert len(rollback_calls) == 1
    rollback_args, operation = rollback_calls[0]
    assert operation == "recovery"
    assert rollback_args == (
        "up", "--detach", "--pull", "always", "--no-build", "--no-deps",
        "frontend", "api", "manager", "simulator",
    )
    assert len(snapshot_calls) == 2
    assert operations.compose_env["GPM_DEPLOY_BACKEND_IMAGE"] == previous["images"][1]["digest_reference"]
    assert operations.expected_database_revision == current["expected_alembic_head"]
    assert operations.current_database_revision == current["expected_alembic_head"]


def test_rollback_fails_closed_if_postgres_container_or_volume_identity_changes(
    deploy_inputs: DeploymentInputs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = json.loads(_release(tmp_path / "target").read_text())
    previous = json.loads(_release(tmp_path / "previous").read_text())
    current["deployment_config_identity"] = "sha256:" + "a" * 64
    previous["tested_commit_sha"] = "0" * 40
    previous["expected_alembic_head"] = "0005_phase2a_schema"
    previous["deployment_config_identity"] = current["deployment_config_identity"]
    previous["runtime_config_identity"] = {
        "schema_version": 1,
        "service_hashes": {service: "sha256:" + "f" * 64
                           for service in ("frontend", "api", "manager", "simulator", "postgres")},
    }
    for image in previous["images"]:
        image["revision"] = "0" * 40
    operations = DockerComposeOperations(deploy_inputs)
    operations.release = current
    operations.policy = {
        "rollback_compatibility_decision_ref": "rollback-owner-decision",
        "rollback_compatibility": {
            "compatible": True, "decision_ref": "rollback-owner-decision",
            "previous_release_sha": "0" * 40, "target_release_sha": "1" * 40,
            "previous_schema_head": "0005_phase2a_schema",
            "target_schema_head": "0006_phase2b_schema",
            "previous_deployment_config_identity": current["deployment_config_identity"],
            "target_deployment_config_identity": current["deployment_config_identity"],
            "current_database_revision": current["expected_alembic_head"],
        },
    }
    operations.current_database_revision = current["expected_alembic_head"]
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production"}
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    operations.postgres_identity = {
        "container_id": "before", "image_id": "sha256:" + "d" * 64,
        "volume_name": deploy_inputs.postgres_volume, "volume_created_at": "before",
        "volume_driver": "local",
    }
    identities = iter((
        {"container_id": "before", "image_id": "sha256:" + "d" * 64,
         "volume_name": deploy_inputs.postgres_volume, "volume_created_at": "before", "volume_driver": "local"},
        {"container_id": "replaced", "image_id": "sha256:" + "d" * 64,
         "volume_name": deploy_inputs.postgres_volume, "volume_created_at": "before", "volume_driver": "local"},
    ))
    monkeypatch.setattr(operations, "_snapshot_postgres_identity", lambda: next(identities), raising=False)
    commands: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        operations, "_compose",
        lambda *args, **kwargs: commands.append(args) or subprocess.CompletedProcess(list(args), 0, "", ""),
    )
    monkeypatch.setattr(operations, "readiness", lambda: pytest.fail("readiness must not report success"))

    with pytest.raises(DeploymentBlocked, match="application rollback changed the PostgreSQL"):
        operations.recover(previous)

    up_commands = [command for command in commands if command[0] == "up"]
    assert len(up_commands) == 1
    assert "--no-deps" in up_commands[0]
    assert up_commands[0][-4:] == ("frontend", "api", "manager", "simulator")
    assert "postgres" not in up_commands[0]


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
    (tmp_path / "compose.deploy.yaml").write_text(
        "services:\n  api:\n    image: ${GPM_DEPLOY_BACKEND_IMAGE}\n", encoding="utf-8",
    )
    return DeploymentInputs(
        enabled="true", phase2_enabled="false", repository="se2026-bc-04/gpu-resource-marketplace",
        public_api_origin="https://market.example", release_manifest=release,
        deploy_env_file=tmp_path / "deploy.env", api_env_file=tmp_path / "api.env",
        manager_env_file=tmp_path / "manager.env", postgres_env_file=tmp_path / "postgres.env",
        migration_env_file=tmp_path / "migration.env", backup_evidence_file=tmp_path / "backup.json",
        deployment_policy_file=tmp_path / "policy.json", compose_root=tmp_path,
        state_directory=tmp_path / "state", lock_file=tmp_path / "lock",
        project_name="gpm-production", postgres_volume="stable-volume", expected_host_id="host-1",
        expected_release_sha="1" * 40,
        expected_workflow_run_id="12345", expected_workflow_attempt="1",
    )


def _prepare_protected_state_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


class _FakeOperations:
    def __init__(self, *, fail: str | None = None) -> None:
        self.calls: list[str] = []
        self.fail = fail
        self.current_database_revision = "0005_phase2a_schema"

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.fail == name:
            raise RuntimeError("secret connection string must never be recorded")

    def preflight(self, release: dict, previous: dict | None) -> None:
        self._call("preflight")
        release["deployment_config_identity"] = "sha256:" + "a" * 64

    def verify_backup(self) -> None:
        self._call("backup")

    def migrate(self, release: dict) -> None:
        self._call("migrate")

    def update(self, release: dict) -> None:
        self._call("update")

    def readiness(self) -> None:
        self._call("readiness")

    def verify_current_state(self, release: dict) -> None:
        self._call("verify_current_state")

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


def test_duplicate_release_is_durably_recorded_without_redeploying(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    release_record = json.loads(_release(deploy_inputs.state_directory).read_text(encoding="utf-8"))
    state = {
        "status": "SUCCEEDED",
        "host_id": deploy_inputs.expected_host_id,
        "last_successful_release": release_record,
    }
    release_record["deployment_config_identity"] = "sha256:" + "a" * 64
    state["last_successful_release"] = release_record
    state_path = deploy_inputs.state_directory / "deployment-state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    operations = _FakeOperations()

    result = DeploymentController(deploy_inputs, operations).run()

    assert result["status"] == "ALREADY_CURRENT"
    assert operations.calls == ["preflight", "verify_current_state"]
    stored = json.loads(state_path.read_text(encoding="utf-8"))
    assert stored["last_duplicate_release_request"]["workflow_run_id"] == "12345"


def test_duplicate_release_does_not_report_current_when_runtime_state_has_drifted(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    release_record = json.loads(_release(deploy_inputs.state_directory).read_text(encoding="utf-8"))
    release_record["deployment_config_identity"] = "sha256:" + "a" * 64
    state_path = deploy_inputs.state_directory / "deployment-state.json"
    state_path.write_text(json.dumps({
        "status": "SUCCEEDED", "host_id": deploy_inputs.expected_host_id,
        "last_successful_release": release_record,
    }), encoding="utf-8")
    operations = _FakeOperations()
    verification_calls: list[str] = []

    def reject_runtime_drift(release: dict) -> None:
        verification_calls.append(release["tested_commit_sha"])
        raise DeploymentBlocked("running release state does not match the stored release")

    operations.verify_current_state = reject_runtime_drift  # type: ignore[attr-defined]

    with pytest.raises(DeploymentBlocked, match="outcome recorded"):
        DeploymentController(deploy_inputs, operations).run()

    assert verification_calls == [deploy_inputs.expected_release_sha]
    stored = json.loads(state_path.read_text(encoding="utf-8"))
    assert stored["status"] == "FAILED"
    assert stored["last_successful_release"] == release_record


def test_duplicate_release_rejects_malformed_previous_image_list(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    release_record = json.loads(_release(deploy_inputs.state_directory).read_text(encoding="utf-8"))
    release_record["images"] = ["malformed"]
    (deploy_inputs.state_directory / "deployment-state.json").write_text(json.dumps({
        "status": "SUCCEEDED", "host_id": deploy_inputs.expected_host_id,
        "last_successful_release": release_record,
    }), encoding="utf-8")
    with pytest.raises(DeploymentBlocked, match="stored release image"):
        DeploymentController(deploy_inputs, _FakeOperations()).run()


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
    assert stored["status"] == "RECOVERY_REQUIRED"
    assert stored["recovery"] == "DATABASE_STATE_REQUIRES_OPERATOR_RECONCILIATION"
    assert "recover" not in ops.calls
    assert "RuntimeError" == stored["failure_type"]
    assert "secret connection string" not in json.dumps(stored)


def test_failed_compose_update_requires_reconciliation_before_another_attempt(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")

    class _PartiallyFailedUpdate(_FakeOperations):
        def update(self, release: dict) -> None:
            self.calls.append("update")
            raise DeploymentBlocked("Compose returned failure after a partial service update")

    operations = _PartiallyFailedUpdate()
    with pytest.raises(DeploymentBlocked, match="outcome recorded"):
        DeploymentController(deploy_inputs, operations).run()

    state_path = deploy_inputs.state_directory / "deployment-state.json"
    record = json.loads(state_path.read_text(encoding="utf-8"))
    assert record["status"] == "RECOVERY_REQUIRED"
    assert record["stage"] == "SERVICE_UPDATE_IN_PROGRESS"
    assert record["recovery"] == "SERVICE_UPDATE_OUTCOME_REQUIRES_OPERATOR_RECONCILIATION"
    assert "recover" not in operations.calls

    next_operations = _FakeOperations()
    with pytest.raises(DeploymentBlocked, match="operator reconciliation"):
        DeploymentController(deploy_inputs, next_operations).run()
    assert next_operations.calls == []


def test_timed_out_mutating_command_is_recorded_unknown_and_blocks_next_attempt(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.cd.deploy_controller import CommandOutcomeUnknown

    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")

    class _UnknownUpdate(_FakeOperations):
        def update(self, release: dict) -> None:
            self.calls.append("update")
            raise CommandOutcomeUnknown("private daemon output")

    operations = _UnknownUpdate()
    with pytest.raises(DeploymentBlocked, match="unknown outcome"):
        DeploymentController(deploy_inputs, operations).run()

    state_path = deploy_inputs.state_directory / "deployment-state.json"
    record = json.loads(state_path.read_text(encoding="utf-8"))
    assert record["status"] == "RECOVERY_REQUIRED"
    assert record["recovery"] == "OPERATION_OUTCOME_UNKNOWN"
    assert record["failure_type"] == "CommandOutcomeUnknown"
    assert "private daemon output" not in json.dumps(record)

    next_operations = _FakeOperations()
    with pytest.raises(DeploymentBlocked, match="operator reconciliation"):
        DeploymentController(deploy_inputs, next_operations).run()
    assert next_operations.calls == []


def test_failed_application_rollback_keeps_recovery_gate_closed(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    previous = json.loads(_release(deploy_inputs.state_directory).read_text())
    previous["tested_commit_sha"] = "0" * 40
    previous["deployment_config_identity"] = "sha256:" + "a" * 64
    for image in previous["images"]:
        image["revision"] = "0" * 40
    state_path = deploy_inputs.state_directory / "deployment-state.json"
    state_path.write_text(json.dumps({
        "status": "SUCCEEDED", "host_id": deploy_inputs.expected_host_id,
        "last_successful_release": previous,
    }))
    operations = _FakeOperations(fail="readiness")

    def recovery_fails(previous_release: dict) -> None:
        operations.calls.append("recover")
        raise RuntimeError("private rollback outcome")

    operations.recover = recovery_fails  # type: ignore[method-assign]
    with pytest.raises(DeploymentBlocked, match="outcome recorded"):
        DeploymentController(deploy_inputs, operations).run()
    record = json.loads(state_path.read_text(encoding="utf-8"))
    assert record["status"] == "RECOVERY_REQUIRED"
    assert record["recovery"] == "RECOVERY_REQUIRED"
    assert "private rollback outcome" not in json.dumps(record)

    next_operations = _FakeOperations()
    with pytest.raises(DeploymentBlocked, match="operator reconciliation"):
        DeploymentController(deploy_inputs, next_operations).run()
    assert next_operations.calls == []


def test_readiness_failure_restores_only_previous_application_digests(
    deploy_inputs: DeploymentInputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tools.cd.deploy_controller.platform.system", lambda: "Linux")
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    previous = json.loads(_release(deploy_inputs.state_directory).read_text())
    previous["tested_commit_sha"] = "0" * 40
    previous["expected_alembic_head"] = "0005_phase2a_schema"
    for image in previous["images"]:
        image["revision"] = "0" * 40
    (deploy_inputs.state_directory / "deployment-state.json").write_text(json.dumps({
        "status": "SUCCEEDED", "host_id": deploy_inputs.expected_host_id,
        "last_successful_release": previous,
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
    now = datetime.now(UTC)
    policy = {
        "policy_id": "owner-policy-1", "host_id": "host-1",
        "database_identity": "marketplace-primary",
        "database_target": {"host": "postgres", "port": 5432,
                             "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator"},
        "maintenance_authorization_ref": "decision-1",
        "migration_compatibility_decision_ref": "decision-2",
        "backup_verification_ref": "backup-verifier-1",
        "restore_verification_ref": "restore-verifier-1",
        "restore_authority_ref": "restore-authority-1",
        "backup_retention_days": 30, "backup_cadence_hours": 24,
        "backup_rpo_seconds": 3600, "backup_rto_seconds": 7200,
        "backup_key_custody_ref": "key-owner-1", "restore_test_interval_days": 30,
        "host_sizing_evidence_ref": "measurement-1",
        "resource_limits_evidence_ref": "measurement-2",
        "log_retention_policy_ref": "decision-3", "readiness_timeout_seconds": 600,
        "deployment_config_revision": "host-config-v1",
        "operation_budgets_seconds": {"source_verification": 10, "docker": 20,
                                       "compose_read": 30, "compose_mutation": 60,
                                       "migration": 90, "recovery": 60},
        "resource_limits": {"api": "measured"}, "logging_policy": {"max_size": "measured"},
    }
    backup_policy = {key: policy[key] for key in (
        "database_identity", "database_target", "backup_verification_ref",
        "restore_authority_ref", "restore_verification_ref",
        "backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
        "backup_rto_seconds", "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
    )}
    evidence = {
        "verified": True, "integrity_verified": True, "encrypted": True, "off_host": True,
        "backup_id": "backup-1", "storage_location": "external-target",
        "target_database_identity": policy["database_identity"],
        "target_database": policy["database_target"],
        "verification_ref": policy["backup_verification_ref"],
        "restore_authority_ref": policy["restore_authority_ref"],
        "sha256": "a" * 64, "policy": backup_policy,
        "measured_rpo_seconds": 1800,
        "measured_at": now.isoformat(),
        "measurement_ref": policy["backup_verification_ref"],
        "measured_backup_id": "backup-1",
        "measurement_target_database_identity": policy["database_identity"],
        "created_at": (now - timedelta(seconds=1800)).isoformat(),
        "recovery_point": {
            "kind": "backup", "verified": True, "recovery_point_id": "backup-1-point",
            "database_identity": policy["database_identity"], "backup_id": "backup-1",
            "backup_sha256": "a" * 64, "verification_ref": policy["backup_verification_ref"],
            "recovery_point_at": (now - timedelta(seconds=1800)).isoformat(),
            "measured_at": now.isoformat(), "measured_rpo_seconds": 1800,
        },
        "restore_test": {
            "status": "passed", "backup_id": "backup-1",
            "target_database_identity": "disposable-restore-target",
            "target_is_disposable": True, "backup_sha256": "a" * 64,
            "verification_ref": policy["restore_verification_ref"],
            "started_at": (now - timedelta(seconds=5400)).isoformat(),
            "completed_at": now.isoformat(),
            "measured_rto_seconds": 5400,
        },
    }
    validate_policy(policy, evidence)
    evidence["restore_test"]["started_at"] = (now - timedelta(days=31, seconds=5400)).isoformat()
    evidence["restore_test"]["completed_at"] = (now - timedelta(days=31)).isoformat()
    with pytest.raises(DeploymentBlocked, match="restore-test evidence is older"):
        validate_policy(policy, evidence)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("measured_rpo_seconds", None, "measured RPO"),
        ("measured_rpo_seconds", 3601, "measured RPO exceeds"),
        ("measured_at", (datetime.now(UTC) - timedelta(days=2)).isoformat(), "RPO measurement is stale"),
        ("measurement_ref", "unapproved-verifier", "approved verifier"),
        ("measured_backup_id", "different-backup", "not bound to this backup"),
        ("measurement_target_database_identity", "different-database", "not bound to this backup"),
    ],
)
def test_backup_gate_requires_fresh_measured_rpo_within_approved_policy(
    field: str, value: object, message: str,
) -> None:
    now = datetime.now(UTC)
    policy, evidence = _measured_backup_test_material(now)
    if value is None:
        evidence.pop(field)
    else:
        evidence[field] = value
        if field == "measured_at":
            evidence["recovery_point"]["measured_at"] = value

    with pytest.raises(DeploymentBlocked, match=message):
        validate_policy(policy, evidence)


@pytest.mark.parametrize(
    ("duration", "recorded", "message"),
    [
        (7201, 7201, "measured RTO exceeds"),
        (5400, 5399, "recorded measured RTO does not match"),
        (5400, None, "measured RTO"),
    ],
)
def test_backup_gate_binds_measured_rto_to_recent_restore_duration(
    duration: int, recorded: int | None, message: str,
) -> None:
    now = datetime.now(UTC)
    policy, evidence = _measured_backup_test_material(now)
    evidence["restore_test"]["started_at"] = (now - timedelta(seconds=duration)).isoformat()
    if recorded is None:
        evidence["restore_test"].pop("measured_rto_seconds")
    else:
        evidence["restore_test"]["measured_rto_seconds"] = recorded

    with pytest.raises(DeploymentBlocked, match=message):
        validate_policy(policy, evidence)


@pytest.mark.parametrize(
    ("field", "value"),
    [("target_is_disposable", False), ("backup_sha256", "b" * 64),
     ("verification_ref", "unapproved-restore-verifier")],
)
def test_backup_restore_evidence_is_bound_to_the_approved_backup_and_verifier(
    field: str, value: object,
) -> None:
    policy, evidence = _measured_backup_test_material(datetime.now(UTC))
    evidence["restore_test"][field] = value

    with pytest.raises(DeploymentBlocked, match="verified restore-test result"):
        validate_policy(policy, evidence)


def _measured_backup_test_material(now: datetime) -> tuple[dict, dict]:
    policy = {
        "policy_id": "owner-policy-1", "host_id": "host-1",
        "database_identity": "marketplace-primary",
        "database_target": {"host": "postgres", "port": 5432,
                             "database_name": "gpu_marketplace", "migration_role": "gpm_db_migrator"},
        "maintenance_authorization_ref": "decision-1",
        "migration_compatibility_decision_ref": "decision-2",
        "backup_verification_ref": "backup-verifier-1",
        "restore_verification_ref": "restore-verifier-1",
        "restore_authority_ref": "restore-authority-1",
        "backup_retention_days": 30, "backup_cadence_hours": 24,
        "backup_rpo_seconds": 3600, "backup_rto_seconds": 7200,
        "backup_key_custody_ref": "key-owner-1", "restore_test_interval_days": 30,
        "host_sizing_evidence_ref": "measurement-1",
        "resource_limits_evidence_ref": "measurement-2",
        "log_retention_policy_ref": "decision-3", "readiness_timeout_seconds": 600,
        "deployment_config_revision": "host-config-v1",
        "operation_budgets_seconds": {"source_verification": 10, "docker": 20,
                                       "compose_read": 30, "compose_mutation": 60,
                                       "migration": 90, "recovery": 60},
        "resource_limits": {"api": "measured"}, "logging_policy": {"max_size": "measured"},
    }
    backup_policy = {key: policy[key] for key in (
        "database_identity", "database_target", "backup_verification_ref",
        "restore_authority_ref", "restore_verification_ref",
        "backup_retention_days",
        "backup_cadence_hours", "backup_rpo_seconds", "backup_rto_seconds",
        "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
    )}
    evidence = {
        "verified": True, "integrity_verified": True, "encrypted": True, "off_host": True,
        "backup_id": "backup-1", "storage_location": "external-target",
        "target_database_identity": policy["database_identity"],
        "target_database": policy["database_target"],
        "verification_ref": policy["backup_verification_ref"],
        "restore_authority_ref": policy["restore_authority_ref"],
        "sha256": "a" * 64, "policy": backup_policy,
        "created_at": (now - timedelta(seconds=1800)).isoformat(),
        "measured_rpo_seconds": 1800, "measured_at": now.isoformat(),
        "measurement_ref": policy["backup_verification_ref"],
        "measured_backup_id": "backup-1",
        "measurement_target_database_identity": policy["database_identity"],
        "recovery_point": {
            "kind": "backup", "verified": True, "recovery_point_id": "backup-1-point",
            "database_identity": policy["database_identity"], "backup_id": "backup-1",
            "backup_sha256": "a" * 64, "verification_ref": policy["backup_verification_ref"],
            "recovery_point_at": (now - timedelta(seconds=1800)).isoformat(),
            "measured_at": now.isoformat(), "measured_rpo_seconds": 1800,
        },
        "restore_test": {
            "status": "passed", "backup_id": "backup-1",
            "target_database_identity": "disposable-restore-target",
            "target_is_disposable": True, "backup_sha256": "a" * 64,
            "verification_ref": policy["restore_verification_ref"],
            "started_at": (now - timedelta(seconds=5400)).isoformat(),
            "completed_at": now.isoformat(), "measured_rto_seconds": 5400,
        },
    }
    return policy, evidence


def test_backup_rpo_is_fresh_at_deployment_time_not_only_at_measurement() -> None:
    now = datetime.now(UTC)
    policy, evidence = _measured_backup_test_material(now)
    recovery_point_at = now - timedelta(hours=3)
    measured_at = now - timedelta(hours=2)
    evidence["created_at"] = recovery_point_at.isoformat()
    evidence["measured_at"] = measured_at.isoformat()
    evidence["measured_rpo_seconds"] = 3600
    evidence["recovery_point"].update(
        recovery_point_at=recovery_point_at.isoformat(),
        measured_at=measured_at.isoformat(),
        measured_rpo_seconds=3600,
    )

    with pytest.raises(DeploymentBlocked, match="recovery point is stale at deployment time"):
        validate_policy(policy, evidence)


def test_backup_gate_accepts_verifier_approved_pitr_recovery_point() -> None:
    now = datetime.now(UTC)
    policy, evidence = _measured_backup_test_material(now)
    backup_at = now - timedelta(hours=12)
    recovery_point_at = now - timedelta(minutes=10)
    measured_at = now - timedelta(minutes=5)
    evidence["created_at"] = backup_at.isoformat()
    evidence["measured_at"] = measured_at.isoformat()
    evidence["measured_rpo_seconds"] = 300
    evidence["recovery_point"] = {
        "kind": "pitr", "verified": True, "recovery_point_id": "pitr-2026-01",
        "database_identity": policy["database_identity"], "backup_id": "backup-1",
        "backup_sha256": "a" * 64, "verification_ref": policy["backup_verification_ref"],
        "recovery_point_at": recovery_point_at.isoformat(),
        "measured_at": measured_at.isoformat(), "measured_rpo_seconds": 300,
        "wal_continuity_verified": True,
        "wal_verification_ref": policy["backup_verification_ref"],
    }

    validate_policy(policy, evidence)


def test_backup_gate_rejects_pitr_without_verified_wal_continuity() -> None:
    policy, evidence = _measured_backup_test_material(datetime.now(UTC))
    evidence["recovery_point"].update(
        kind="pitr", wal_continuity_verified=False,
        wal_verification_ref=policy["backup_verification_ref"],
    )

    with pytest.raises(DeploymentBlocked, match="PITR WAL continuity"):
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
    _prepare_protected_state_directory(deploy_inputs.state_directory)
    operations = DockerComposeOperations(deploy_inputs)
    operations.compose_env = {"GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production"}
    operations.operation_budgets = {"compose_read": 30}
    seen: dict[str, str] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env_path = Path(command[command.index("--env-file") + 1])
        seen["contents"] = env_path.read_text(encoding="utf-8")
        seen["path"] = str(env_path)
        compose_files = [Path(command[index + 1]) for index, value in enumerate(command[:-1])
                         if value == "-f"]
        seen["compose_files"] = ",".join(str(path) for path in compose_files)
        return subprocess.CompletedProcess(command, 1, "", "sensitive diagnostic")

    monkeypatch.setattr("tools.cd.deploy_controller.subprocess.run", fake_run)
    with pytest.raises(DeploymentBlocked) as error:
        operations._compose("config")
    assert "gpm-production" in seen["contents"]
    assert seen["compose_files"] == str(deploy_inputs.compose_root / "compose.deploy.yaml")
    assert "sensitive diagnostic" not in str(error.value)
    assert not Path(seen["path"]).exists()


def test_ci_contains_only_two_workflows_and_fail_closed_cd_jobs() -> None:
    validate_workflows()


def _copy_workflow_policy_inputs(tmp_path: Path) -> Path:
    source = Path(__file__).resolve().parents[2]
    target = tmp_path / ".github" / "workflows"
    target.mkdir(parents=True)
    for name in ("ci-cd.yml", "test-concurrency.yml"):
        (target / name).write_text(
            (source / ".github" / "workflows" / name).read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    route_checks = tmp_path / "tools" / "ci" / "route_checks.py"
    route_checks.parent.mkdir(parents=True)
    route_checks.write_text(
        (source / "tools" / "ci" / "route_checks.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return target


def test_workflow_policy_rejects_runner_gate_without_identity_and_isolation_decisions(tmp_path: Path) -> None:
    target = _copy_workflow_policy_inputs(tmp_path)
    ci_path = target / "ci-cd.yml"
    content = ci_path.read_text(encoding="utf-8").replace(
        "      vars.GPM_DEPLOY_RUNNER_TRUST_APPROVED == 'true' &&\n", "", 1,
    )
    ci_path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="explicit runner trust decisions"):
        validate_workflows(tmp_path)


def test_workflow_policy_rejects_replacing_the_publisher_fifo_queue(tmp_path: Path) -> None:
    target = _copy_workflow_policy_inputs(tmp_path)
    ci_path = target / "ci-cd.yml"
    content = ci_path.read_text(encoding="utf-8").replace(
        "      queue: max\n", "      queue: single\n", 1,
    )
    ci_path.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="publisher must use queue: max"):
        validate_workflows(tmp_path)


def test_workflow_policy_rejects_a_third_permanent_workflow(tmp_path: Path) -> None:
    target = _copy_workflow_policy_inputs(tmp_path)
    (target / "deployment.yml").write_text("name: unexpected\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly the primary and concurrency workflows"):
        validate_workflows(tmp_path)


def test_workflow_policy_rejects_write_permission_outside_publisher(tmp_path: Path) -> None:
    target = _copy_workflow_policy_inputs(tmp_path)
    workflow_path = target / "ci-cd.yml"
    workflow = workflow_path.read_text(encoding="utf-8")
    workflow = workflow.replace(
        "  validate:\n    name: Validate source, locks, and Compose\n",
        "  validate:\n    name: Validate source, locks, and Compose\n    permissions:\n      contents: write\n",
        1,
    )
    workflow_path.write_text(workflow, encoding="utf-8")
    with pytest.raises(ValueError, match="unauthorized write permission"):
        validate_workflows(tmp_path)
