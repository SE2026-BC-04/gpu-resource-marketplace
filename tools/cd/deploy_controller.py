"""Fail-closed host deployment controller with one lock for the whole release."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

try:
    import fcntl
except ImportError:  # pragma: no cover - deployment is Linux-only, test helpers also run on Windows.
    fcntl = None
    import msvcrt

from tools.cd.compose_contract import (
    validate_deployment_env_file_scope,
    validate_effective_compose,
    validate_public_api_origin,
)

_DIGEST = re.compile(r"^ghcr\.io/[^\s@]+@sha256:[0-9a-f]{64}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_HEX_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_CONFIG_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_DEPLOY_SERVICES = frozenset({"frontend", "api", "manager", "simulator", "postgres"})
_MIN_COMPOSE_VERSION = (2, 39, 4)
_SECRET_ENV_MARKERS = (
    "PASSWORD", "SECRET", "TOKEN", "DATABASE_URL", "DSN", "PRIVATE_KEY",
    "API_KEY", "CREDENTIAL", "ACCESS_KEY", "SIGNING_KEY",
)


def _validated_release_image_references(release: dict) -> dict[str, str]:
    sha = str(release.get("tested_commit_sha", ""))
    images = release.get("images")
    expected_services = ("frontend", "backend", "simulator")
    if (not _SHA.fullmatch(sha) or not isinstance(images, list)
            or any(not isinstance(item, dict) for item in images)
            or tuple(item.get("service") for item in images) != expected_services
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(release.get("expected_alembic_head", "")))):
        raise DeploymentBlocked("stored release image or schema identity is invalid")
    references: dict[str, str] = {}
    for image in images:
        service = image["service"]
        package = f"ghcr.io/se2026-bc-04/gpu-resource-marketplace-{service}"
        reference = str(image.get("digest_reference", ""))
        if (not _DIGEST.fullmatch(reference) or not reference.startswith(package + "@sha256:")
                or image.get("revision") != sha
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(image.get("image_id", "")))
                or image.get("config_digest") != image.get("image_id")
                or image.get("os") != "linux" or not image.get("architecture")):
            raise DeploymentBlocked("stored release image reference or identity is invalid")
        references[service] = reference
    return references


def _services_healthy(services: list[dict]) -> bool:
    observed: dict[str, bool] = {}
    for item in services:
        name = item.get("Service")
        if name not in _DEPLOY_SERVICES:
            continue
        if name in observed:
            return False
        observed[name] = item.get("State") == "running" and str(item.get("Health", "")).lower() == "healthy"
    return set(observed) == _DEPLOY_SERVICES and all(observed.values())


def _verify_release_order(repository_root: Path, previous: dict | None, release: dict,
                          timeout: float) -> None:
    tested_sha = release["tested_commit_sha"]
    checkout = _run_bounded(
        ["git", "-C", str(repository_root), "rev-parse", "HEAD"],
        timeout=timeout, operation="deployment source verification",
    )
    if checkout.returncode or checkout.stdout.strip() != tested_sha:
        raise DeploymentBlocked("deployment checkout does not match the exact tested release commit")
    tree = _run_bounded(["git", "-C", str(repository_root), "rev-parse", "HEAD^{tree}"],
                        timeout=timeout, operation="deployment source verification")
    if tree.returncode or tree.stdout.strip() != release.get("tested_tree_sha"):
        raise DeploymentBlocked("deployment checkout tree does not match the trusted release manifest")
    paths = ["compose.deploy.yaml", "tools/cd/deploy_controller.py", "tools/cd/compose_contract.py"]
    tracked = _run_bounded(["git", "-C", str(repository_root), "ls-files", "--error-unmatch", *paths],
                           timeout=timeout, operation="deployment source verification")
    modified = _run_bounded(["git", "-C", str(repository_root), "diff", "--quiet", "HEAD", "--", *paths],
                            timeout=timeout, operation="deployment source verification")
    staged = _run_bounded(["git", "-C", str(repository_root), "diff", "--cached", "--quiet", "HEAD", "--", *paths],
                          timeout=timeout, operation="deployment source verification")
    untrusted = _run_bounded(["git", "-C", str(repository_root), "status", "--porcelain",
                              "--untracked-files=all", "--ignored"],
                             timeout=timeout, operation="deployment source verification")
    if (tracked.returncode or modified.returncode or staged.returncode
            or untrusted.returncode or untrusted.stdout.strip()):
        raise DeploymentBlocked("deployment checkout contains modified, ignored, or untracked source/configuration")
    if previous is None:
        return
    previous_sha = str(previous.get("tested_commit_sha", ""))
    if not _SHA.fullmatch(previous_sha):
        raise DeploymentBlocked("previous release identity is invalid")
    if previous_sha == tested_sha:
        return
    ancestry = _run_bounded(
        ["git", "-C", str(repository_root), "merge-base", "--is-ancestor", previous_sha, tested_sha],
        timeout=timeout, operation="deployment source verification",
    )
    if ancestry.returncode:
        raise DeploymentBlocked("release is not a verified descendant of the last successful deployment")


def _validate_preflight_response(status: int, headers: dict, public_origin: str) -> None:
    methods = {value.strip().upper() for value in headers.get("Access-Control-Allow-Methods", "").split(",")}
    allowed_headers = {
        value.strip().lower()
        for value in headers.get("Access-Control-Allow-Headers", "").split(",")
    }
    required_headers = {"authorization", "content-type", "idempotency-key", "x-request-id"}
    if (status != 200 or headers.get("Access-Control-Allow-Origin") != public_origin
            or "POST" not in methods or not required_headers.issubset(allowed_headers)):
        raise DeploymentBlocked("public ingress did not forward the API preflight path unchanged")


def _validate_public_root_response(status: int, response_url: str, public_origin: str,
                                   expected_path: str = "/") -> None:
    try:
        expected = urlsplit(validate_public_api_origin(public_origin))
        actual = urlsplit(response_url)
        expected_port = expected.port or 443
        actual_port = actual.port or (443 if actual.scheme == "https" else None)
    except ValueError as exc:
        raise DeploymentBlocked("public Frontend response URL is invalid") from exc
    if (status != 200 or actual.scheme != "https" or actual.hostname != expected.hostname
            or actual_port != expected_port or actual.path != expected_path
            or actual.query or actual.fragment):
        raise DeploymentBlocked("public HTTPS ingress did not preserve the expected origin and request path")


class DeploymentBlocked(RuntimeError):
    """Deployment inputs did not satisfy the owner-approved fail-closed gate."""


class CommandOutcomeUnknown(DeploymentBlocked):
    """A timed-out local CLI was stopped/reaped, but the external mutation result is unknown."""


_OPERATION_BUDGET_KEYS = frozenset({
    "source_verification", "docker", "compose_read", "compose_mutation", "migration", "recovery",
})


def _valid_runtime_config_identity(value: object) -> bool:
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        return False
    service_hashes = value.get("service_hashes")
    return (
        isinstance(service_hashes, dict)
        and set(service_hashes) == _DEPLOY_SERVICES
        and all(_HEX_DIGEST.fullmatch(str(digest)) for digest in service_hashes.values())
    )


def validate_operation_budgets(policy: dict) -> dict[str, float]:
    budgets = policy.get("operation_budgets_seconds") if isinstance(policy, dict) else None
    if not isinstance(budgets, dict) or set(budgets) != _OPERATION_BUDGET_KEYS:
        raise DeploymentBlocked("deployment operation budgets must be explicitly supplied for every host command")
    result: dict[str, float] = {}
    for name, value in budgets.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or not math.isfinite(value):
            raise DeploymentBlocked("deployment operation budgets must be positive finite values")
        result[name] = float(value)
    return result


def _database_target_policy(policy: dict) -> dict[str, object]:
    identity = policy.get("database_identity")
    target = policy.get("database_target")
    if not isinstance(identity, str) or not identity.strip() or identity.strip().upper() == "PENDING":
        raise DeploymentBlocked("an approved database identity is required")
    if not isinstance(target, dict):
        raise DeploymentBlocked("an approved database target is required")
    host = target.get("host")
    port = target.get("port")
    database_name = target.get("database_name")
    migration_role = target.get("migration_role")
    if (not isinstance(host, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host)
            or isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535
            or not isinstance(database_name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,62}", database_name)
            or not isinstance(migration_role, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]{0,62}", migration_role)):
        raise DeploymentBlocked("approved database target host, port, database, or migration role is invalid")
    return {
        "identity": identity.strip(), "host": host.casefold(), "port": port,
        "database_name": database_name, "migration_role": migration_role,
    }


def _parse_database_url(value: str) -> dict[str, object]:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise DeploymentBlocked("database connection configuration is invalid") from exc
    host = parsed.hostname
    database_name = unquote(parsed.path.lstrip("/"))
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    if (parsed.scheme != "postgresql+psycopg" or not host or port is None
            or not database_name or not username or not password):
        raise DeploymentBlocked("database connection configuration is incomplete")
    return {
        "host": host.casefold(), "port": port, "database_name": database_name,
        "username": username,
    }


def validate_database_configuration(policy: dict, api_env: dict[str, str],
                                    manager_env: dict[str, str], migration_env: dict[str, str],
                                    postgres_env: dict[str, str]) -> None:
    target = _database_target_policy(policy)
    parsed = {
        "API": _parse_database_url(api_env.get("GPU_MARKETPLACE_DATABASE_URL", "")),
        "Manager": _parse_database_url(manager_env.get("GPU_MARKETPLACE_DATABASE_URL", "")),
        "Migration": _parse_database_url(migration_env.get("GPU_MARKETPLACE_DATABASE_URL", "")),
    }
    expected = {key: target[key] for key in ("host", "port", "database_name")}
    for identity in parsed.values():
        observed = {key: identity[key] for key in ("host", "port", "database_name")}
        if observed != expected:
            raise DeploymentBlocked("API, Manager, and Migration must use the same approved database target")
    if postgres_env.get("POSTGRES_DB") != target["database_name"]:
        raise DeploymentBlocked("PostgreSQL service database differs from the approved database target")
    users = {name: value["username"] for name, value in parsed.items()}
    if (users["API"] != "gpm_api_app" or users["Manager"] != "gpm_manager_app"
            or users["Migration"] != target["migration_role"]
            or len(set(users.values())) != 3
            or postgres_env.get("POSTGRES_USER") in set(users.values())):
        raise DeploymentBlocked("API, Manager, Migration, and PostgreSQL owner identities must remain separate")


def validate_runner_trust(env: dict[str, str]) -> str:
    refs = (
        "GPM_DEPLOY_RUNNER_IDENTITY_REF", "GPM_DEPLOY_RUNNER_ISOLATION_POLICY_REF",
        "GPM_DEPLOY_DOCKER_ACCESS_POLICY_REF",
    )
    if (env.get("GPM_DEPLOY_RUNNER_TRUST_APPROVED") != "true"
            or any(not env.get(key, "").strip() or env[key].strip().upper() == "PENDING" for key in refs)):
        raise DeploymentBlocked("approved runner identity and isolation policy are required")
    return env[refs[0]]


def _run_bounded(command: list[str], *, timeout: float, operation: str,
                 mutating: bool = False, cwd: Path | None = None,
                 env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, cwd=cwd, capture_output=True, text=True,
                              check=False, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        if mutating:
            raise CommandOutcomeUnknown(f"{operation} timed out; outcome is unknown") from exc
        raise DeploymentBlocked(f"{operation} exceeded its approved operation budget") from None


@dataclass(frozen=True)
class DeploymentInputs:
    enabled: str
    phase2_enabled: str
    repository: str
    public_api_origin: str
    release_manifest: Path
    deploy_env_file: Path
    api_env_file: Path
    manager_env_file: Path
    postgres_env_file: Path
    migration_env_file: Path
    backup_evidence_file: Path
    deployment_policy_file: Path
    compose_root: Path
    state_directory: Path
    lock_file: Path
    project_name: str
    postgres_volume: str
    expected_host_id: str
    expected_release_sha: str
    expected_workflow_run_id: str
    expected_workflow_attempt: str

    @classmethod
    def from_environment(cls, env: dict[str, str] | None = None) -> DeploymentInputs:
        values = dict(os.environ if env is None else env)
        required = (
            "GPM_DEPLOY_ENABLED", "GPM_PHASE2_ENABLED", "GPM_DEPLOY_REPOSITORY",
            "GPU_MARKETPLACE_PUBLIC_API_URL", "GPM_RELEASE_MANIFEST",
            "GPM_DEPLOY_ENV_FILE", "GPM_DEPLOY_API_ENV_FILE",
            "GPM_DEPLOY_MANAGER_ENV_FILE", "GPM_DEPLOY_POSTGRES_ENV_FILE",
            "GPM_DEPLOY_MIGRATION_ENV_FILE", "GPM_DEPLOY_BACKUP_EVIDENCE",
            "GPM_DEPLOY_POLICY_FILE", "GPM_DEPLOY_COMPOSE_ROOT",
            "GPM_DEPLOY_STATE_DIR", "GPM_DEPLOY_LOCK_FILE",
            "GPM_DEPLOY_COMPOSE_PROJECT", "GPM_DEPLOY_POSTGRES_VOLUME",
            "GPM_DEPLOY_EXPECTED_HOST_ID", "GPM_EXPECTED_RELEASE_SHA",
            "GPM_EXPECTED_WORKFLOW_RUN_ID", "GPM_EXPECTED_WORKFLOW_ATTEMPT",
        )
        missing = [name for name in required if not values.get(name)]
        if missing:
            raise DeploymentBlocked("missing required deployment inputs: " + ", ".join(missing))
        return cls(
            enabled=values["GPM_DEPLOY_ENABLED"], phase2_enabled=values["GPM_PHASE2_ENABLED"],
            repository=values["GPM_DEPLOY_REPOSITORY"],
            public_api_origin=values["GPU_MARKETPLACE_PUBLIC_API_URL"],
            release_manifest=Path(values["GPM_RELEASE_MANIFEST"]),
            deploy_env_file=Path(values["GPM_DEPLOY_ENV_FILE"]),
            api_env_file=Path(values["GPM_DEPLOY_API_ENV_FILE"]),
            manager_env_file=Path(values["GPM_DEPLOY_MANAGER_ENV_FILE"]),
            postgres_env_file=Path(values["GPM_DEPLOY_POSTGRES_ENV_FILE"]),
            migration_env_file=Path(values["GPM_DEPLOY_MIGRATION_ENV_FILE"]),
            backup_evidence_file=Path(values["GPM_DEPLOY_BACKUP_EVIDENCE"]),
            deployment_policy_file=Path(values["GPM_DEPLOY_POLICY_FILE"]),
            compose_root=Path(values["GPM_DEPLOY_COMPOSE_ROOT"]),
            state_directory=Path(values["GPM_DEPLOY_STATE_DIR"]),
            lock_file=Path(values["GPM_DEPLOY_LOCK_FILE"]),
            project_name=values["GPM_DEPLOY_COMPOSE_PROJECT"],
            postgres_volume=values["GPM_DEPLOY_POSTGRES_VOLUME"],
            expected_host_id=values["GPM_DEPLOY_EXPECTED_HOST_ID"],
            expected_release_sha=values["GPM_EXPECTED_RELEASE_SHA"],
            expected_workflow_run_id=values["GPM_EXPECTED_WORKFLOW_RUN_ID"],
            expected_workflow_attempt=values["GPM_EXPECTED_WORKFLOW_ATTEMPT"],
        )


def load_release(path: Path, repository: str, expected_sha: str,
                 expected_run_id: str, expected_attempt: str) -> dict:
    try:
        raw = path.read_bytes()
        checksum_line = path.with_suffix(path.suffix + ".sha256").read_text(encoding="utf-8").split()
        if (len(checksum_line) != 2 or checksum_line[1] != path.name
                or hashlib.sha256(raw).hexdigest() != checksum_line[0]):
            raise DeploymentBlocked("release manifest checksum is invalid")
        record = json.loads(raw)
    except (OSError, json.JSONDecodeError, IndexError) as exc:
        raise DeploymentBlocked("release manifest or checksum could not be read") from exc
    repo = repository.lower()
    if repo != "se2026-bc-04/gpu-resource-marketplace":
        raise DeploymentBlocked("deployment repository identity is not authorized")
    manifest_repo = record.get("repository") if isinstance(record, dict) else None
    if (not isinstance(record, dict) or record.get("schema_version") != 1
            or record.get("event") != "push" or not isinstance(manifest_repo, str)
            or manifest_repo.lower() != repo):
        raise DeploymentBlocked("release manifest schema, event, or repository identity is invalid")
    source_sha = str(record.get("source_commit_sha", ""))
    tested_sha = str(record.get("tested_commit_sha", ""))
    source_tree = str(record.get("source_tree_sha", ""))
    tested_tree = str(record.get("tested_tree_sha", ""))
    if (not _SHA.fullmatch(expected_sha) or tested_sha != expected_sha
            or source_sha != tested_sha or not _SHA.fullmatch(tested_sha)):
        raise DeploymentBlocked("release manifest does not match the exact main commit for this workflow run")
    if (not _SHA.fullmatch(source_tree) or tested_tree != source_tree
            or record.get("base_commit_sha") is not None or record.get("base_tree_sha") is not None
            or record.get("tested_merge_commit_sha") is not None
            or record.get("tested_merge_tree_sha") is not None):
        raise DeploymentBlocked("release manifest commit/tree provenance is inconsistent with a main push")
    run_id = str(record.get("workflow_run_id", ""))
    attempt = str(record.get("workflow_run_attempt", ""))
    if (run_id != expected_run_id or attempt != expected_attempt
            or not run_id.isdigit() or not attempt.isdigit()):
        raise DeploymentBlocked("release manifest workflow run or attempt does not match deployment event")
    expected_workflow_url = f"https://github.com/{repo}/actions/runs/{run_id}"
    gate = record.get("quality_gate")
    if not isinstance(gate, dict):
        raise DeploymentBlocked("release manifest lacks required quality-gate evidence")
    if (record.get("workflow_url") != expected_workflow_url
            or gate.get("name") != "Required technical quality gate"
            or gate.get("result") != "success" or gate.get("url") != expected_workflow_url):
        raise DeploymentBlocked("release manifest lacks matching successful required-gate provenance")
    if (not str(record.get("archive_artifact_id", "")).isdigit()
            or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("archive_sha256", "")))
            or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("provenance_sha256", "")))
            or record.get("provenance_schema_version") != 2):
        raise DeploymentBlocked("release archive identity or provenance checksum is incomplete")
    try:
        created = datetime.fromisoformat(str(record.get("created_at", "")))
    except ValueError as exc:
        raise DeploymentBlocked("release manifest timestamp is invalid") from exc
    if created.tzinfo is None or created > datetime.now(UTC):
        raise DeploymentBlocked("release manifest timestamp must be timezone-aware and not in the future")
    if not _SHA.fullmatch(expected_sha):
        raise DeploymentBlocked("workflow did not identify a valid release commit")
    images = record.get("images")
    expected = ("frontend", "backend", "simulator")
    if (not isinstance(images, list) or any(not isinstance(item, dict) for item in images)
            or tuple(item.get("service") for item in images) != expected):
        raise DeploymentBlocked("release manifest must contain exactly the three verified images")
    for image in images:
        service = image["service"]
        package = f"ghcr.io/{repo}-{service}"
        digest_reference = str(image.get("digest_reference", ""))
        digest = str(image.get("manifest_digest", ""))
        if (not _DIGEST.fullmatch(digest_reference) or not _HEX_DIGEST.fullmatch(digest)
                or digest_reference != f"{package}@{digest}"):
            raise DeploymentBlocked("release image is not pinned by its approved full GHCR digest")
        if (image.get("source_reference") != f"ghcr.io/{repo}/{service}:{tested_sha}"
                or image.get("tag_reference") != f"{package}:{tested_sha}"
                or image.get("revision") != tested_sha):
            raise DeploymentBlocked("release image source, traceability tag, or revision is inconsistent")
        if (not re.fullmatch(r"sha256:[0-9a-f]{64}", str(image.get("image_id", "")))
                or image.get("config_digest") != image.get("image_id")
                or image.get("os") != "linux" or not image.get("architecture")):
            raise DeploymentBlocked("release image ID, config digest, or platform is invalid")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(record.get("expected_alembic_head", ""))):
        raise DeploymentBlocked("release manifest does not identify one valid Alembic head")
    return record


def _release_compose_environment(base: dict[str, str], release: dict,
                                 public_api_origin: str) -> dict[str, str]:
    references = {item["service"]: item["digest_reference"] for item in release["images"]}
    if set(references) != {"frontend", "backend", "simulator"}:
        raise DeploymentBlocked("release manifest does not contain the three application image digests")
    values = dict(base)
    values.update({
        "GPM_DEPLOY_FRONTEND_IMAGE": references["frontend"],
        "GPM_DEPLOY_BACKEND_IMAGE": references["backend"],
        "GPM_DEPLOY_SIMULATOR_IMAGE": references["simulator"],
        "GPU_MARKETPLACE_PUBLIC_API_URL": validate_public_api_origin(public_api_origin),
    })
    return values


def _deployment_config_identity(root: Path, policy: dict, effective_compose: dict,
                                compose_env: dict[str, str]) -> str:
    revision = policy.get("deployment_config_revision")
    if not isinstance(revision, str) or not revision or revision == "PENDING":
        raise DeploymentBlocked("an approved nonsecret deployment configuration revision is required")
    source_files = ("compose.deploy.yaml", "tools/cd/deploy_controller.py", "tools/cd/compose_contract.py")
    source_hashes: dict[str, str] = {}
    for name in source_files:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise DeploymentBlocked("deployment configuration source is absent or unsafe")
        source_hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    config = json.loads(json.dumps(effective_compose))
    for service_name, service in config.get("services", {}).items():
        if isinstance(service, dict):
            service.pop("environment", None)
            if service_name in {"frontend", "api", "manager", "simulator"}:
                service["image"] = "<release-image-digest>"
    image_keys = {
        "GPM_DEPLOY_FRONTEND_IMAGE", "GPM_DEPLOY_BACKEND_IMAGE", "GPM_DEPLOY_SIMULATOR_IMAGE",
    }
    payload = {
        "revision": revision,
        "source_hashes": source_hashes,
        "effective_compose": config,
        "database_identity": policy.get("database_identity"),
        "database_target": policy.get("database_target"),
        "public_api_origin": compose_env.get("GPU_MARKETPLACE_PUBLIC_API_URL"),
        "host_config": {key: value for key, value in compose_env.items()
                        if key.startswith("GPM_DEPLOY_") and key not in image_keys},
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def validate_policy(policy: dict, evidence: dict) -> None:
    required = (
        "policy_id", "host_id", "database_identity", "maintenance_authorization_ref",
        "migration_compatibility_decision_ref", "backup_retention_days",
        "backup_cadence_hours", "backup_rpo_seconds", "backup_rto_seconds",
        "database_target", "backup_key_custody_ref", "backup_verification_ref",
        "restore_verification_ref", "restore_authority_ref",
        "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
        "log_retention_policy_ref", "readiness_timeout_seconds", "deployment_config_revision",
        "resource_limits", "logging_policy", "operation_budgets_seconds",
    )
    missing = [key for key in required if policy.get(key) in (None, "")]
    if missing:
        raise DeploymentBlocked("deployment policy is incomplete: " + ", ".join(missing))
    if any(policy.get(key) == "PENDING" for key in required):
        raise DeploymentBlocked("deployment policy still contains unresolved owner inputs")
    _database_target_policy(policy)
    validate_operation_budgets(policy)
    if (not isinstance(policy["deployment_config_revision"], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", policy["deployment_config_revision"])):
        raise DeploymentBlocked("deployment configuration revision must be an explicit nonsecret owner identifier")
    for key in ("backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
                "backup_rto_seconds", "restore_test_interval_days", "readiness_timeout_seconds"):
        if isinstance(policy[key], bool) or not isinstance(policy[key], int) or policy[key] <= 0:
            raise DeploymentBlocked(f"{key} must be an explicit positive policy input")
    if (evidence.get("verified") is not True or evidence.get("integrity_verified") is not True
            or evidence.get("encrypted") is not True or evidence.get("off_host") is not True):
        raise DeploymentBlocked("integrity-verified encrypted off-host backup evidence is required")
    if not evidence.get("backup_id") or not evidence.get("storage_location"):
        raise DeploymentBlocked("backup identity and off-host location are required")
    if (evidence.get("target_database_identity") != policy["database_identity"]
            or evidence.get("target_database") != policy["database_target"]
            or evidence.get("verification_ref") != policy["backup_verification_ref"]
            or evidence.get("restore_authority_ref") != policy["restore_authority_ref"]):
        raise DeploymentBlocked("backup evidence does not identify the approved database and verifier")
    if not re.fullmatch(r"[0-9a-f]{64}", str(evidence.get("sha256", ""))):
        raise DeploymentBlocked("backup evidence checksum is invalid")
    restore = evidence.get("restore_test") or {}
    if (not isinstance(restore, dict) or restore.get("status") != "passed"
            or restore.get("backup_id") != evidence.get("backup_id")
            or restore.get("target_database_identity") in (None, "", policy["database_identity"])
            or restore.get("target_is_disposable") is not True
            or restore.get("backup_sha256") != evidence.get("sha256")
            or restore.get("verification_ref") != policy["restore_verification_ref"]):
        raise DeploymentBlocked("a verified restore-test result is required")
    evidence_policy = evidence.get("policy")
    if not isinstance(evidence_policy, dict):
        raise DeploymentBlocked("backup evidence must identify the active deployment policy")
    backup_policy_keys = (
        "database_identity", "database_target", "backup_verification_ref",
        "restore_authority_ref", "restore_verification_ref",
        "backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
        "backup_rto_seconds", "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
    )
    for key in backup_policy_keys:
        if evidence_policy.get(key) != policy.get(key):
            raise DeploymentBlocked("backup evidence does not match the active deployment policy")
    created = evidence.get("created_at")
    try:
        parsed = datetime.fromisoformat(str(created))
    except ValueError as exc:
        raise DeploymentBlocked("backup evidence timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed > datetime.now(UTC):
        raise DeploymentBlocked("backup evidence timestamp must be timezone-aware and not in the future")
    if datetime.now(UTC) - parsed > timedelta(hours=policy["backup_cadence_hours"]):
        raise DeploymentBlocked("latest verified backup is older than the approved backup cadence")
    measured_rpo = evidence.get("measured_rpo_seconds")
    if (isinstance(measured_rpo, bool) or not isinstance(measured_rpo, (int, float))
            or not math.isfinite(measured_rpo) or measured_rpo < 0):
        raise DeploymentBlocked("measured RPO evidence is required and must be finite and nonnegative")
    if measured_rpo > policy["backup_rpo_seconds"]:
        raise DeploymentBlocked("measured RPO exceeds the approved recovery point objective")
    if evidence.get("measurement_ref") != policy["backup_verification_ref"]:
        raise DeploymentBlocked("RPO evidence must come from the approved verifier")
    if (evidence.get("measured_backup_id") != evidence.get("backup_id")
            or evidence.get("measurement_target_database_identity") != policy["database_identity"]):
        raise DeploymentBlocked("measured RPO evidence is not bound to this backup and approved database")
    try:
        measured_at = datetime.fromisoformat(str(evidence.get("measured_at", "")))
    except ValueError as exc:
        raise DeploymentBlocked("RPO measurement timestamp is invalid") from exc
    measured_now = datetime.now(UTC)
    if (measured_at.tzinfo is None or measured_at > measured_now or measured_at < parsed
            or measured_now - measured_at > timedelta(hours=policy["backup_cadence_hours"])):
        raise DeploymentBlocked("RPO measurement is stale or outside the verified backup interval")
    recovery_point = evidence.get("recovery_point")
    if not isinstance(recovery_point, dict):
        raise DeploymentBlocked("verifier-approved recovery-point evidence is required")
    recovery_point_id = recovery_point.get("recovery_point_id")
    recovery_point_kind = recovery_point.get("kind")
    if (recovery_point.get("verified") is not True
            or not isinstance(recovery_point_id, str) or not recovery_point_id.strip()
            or recovery_point.get("database_identity") != policy["database_identity"]
            or recovery_point.get("backup_id") != evidence.get("backup_id")
            or recovery_point.get("backup_sha256") != evidence.get("sha256")
            or recovery_point.get("verification_ref") != policy["backup_verification_ref"]):
        raise DeploymentBlocked("recovery-point evidence is not bound to the approved verifier, backup, and database")
    try:
        recovery_point_at = datetime.fromisoformat(str(recovery_point.get("recovery_point_at", "")))
        recovery_measured_at = datetime.fromisoformat(str(recovery_point.get("measured_at", "")))
    except ValueError as exc:
        raise DeploymentBlocked("recovery-point timestamp is invalid") from exc
    recovery_rpo = recovery_point.get("measured_rpo_seconds")
    if (recovery_point_at.tzinfo is None or recovery_measured_at.tzinfo is None
            or recovery_point_at > recovery_measured_at or recovery_measured_at > measured_now
            or recovery_measured_at != measured_at
            or isinstance(recovery_rpo, bool) or not isinstance(recovery_rpo, (int, float))
            or not math.isfinite(recovery_rpo) or recovery_rpo != measured_rpo):
        raise DeploymentBlocked("recovery-point measurement is invalid or differs from the approved RPO measurement")
    if recovery_point_kind == "backup":
        if recovery_point_at != parsed:
            raise DeploymentBlocked("backup recovery point does not match the verified backup timestamp")
    elif recovery_point_kind == "pitr":
        if (parsed > recovery_point_at or recovery_point.get("wal_continuity_verified") is not True
                or recovery_point.get("wal_verification_ref") != policy["backup_verification_ref"]):
            raise DeploymentBlocked("PITR WAL continuity must be verified by the approved recovery-point verifier")
    else:
        raise DeploymentBlocked("recovery-point kind must be backup or pitr")
    measured_recovery_rpo = math.ceil((recovery_measured_at - recovery_point_at).total_seconds())
    if measured_recovery_rpo != measured_rpo:
        raise DeploymentBlocked("measured RPO does not match the verifier-approved recovery-point age")
    if measured_now - recovery_point_at > timedelta(seconds=policy["backup_rpo_seconds"]):
        raise DeploymentBlocked("recovery point is stale at deployment time")
    try:
        restore_started_at = datetime.fromisoformat(str(restore.get("started_at", "")))
        restore_at = datetime.fromisoformat(str(restore.get("completed_at", "")))
    except ValueError as exc:
        raise DeploymentBlocked("backup restore-test timestamp is invalid") from exc
    if (restore_started_at.tzinfo is None or restore_at.tzinfo is None
            or restore_started_at > restore_at or restore_at > measured_now):
        raise DeploymentBlocked("restore-test timestamp must be timezone-aware and not in the future")
    if measured_now - restore_at > timedelta(days=policy["restore_test_interval_days"]):
        raise DeploymentBlocked("restore-test evidence is older than the approved interval")
    measured_rto = restore.get("measured_rto_seconds")
    if (isinstance(measured_rto, bool) or not isinstance(measured_rto, (int, float))
            or not math.isfinite(measured_rto) or measured_rto <= 0):
        raise DeploymentBlocked("measured RTO evidence is required and must be finite and positive")
    actual_restore_seconds = math.ceil((restore_at - restore_started_at).total_seconds())
    if measured_rto != actual_restore_seconds:
        raise DeploymentBlocked("recorded measured RTO does not match the verified restore duration")
    if measured_rto > policy["backup_rto_seconds"]:
        raise DeploymentBlocked("measured RTO exceeds the approved recovery time objective")


def validate_migration_compatibility(policy: dict, current_revision: str,
                                     release: dict, previous: dict | None) -> None:
    decision = policy.get("migration_compatibility")
    if not isinstance(decision, dict):
        raise DeploymentBlocked("release-specific migration compatibility evidence is required")
    expected = {
        "compatible": True,
        "decision_ref": policy.get("migration_compatibility_decision_ref"),
        "from_revision": current_revision,
        "to_revision": release["expected_alembic_head"],
        "target_release_sha": release["tested_commit_sha"],
    }
    if any(decision.get(key) != value for key, value in expected.items()):
        raise DeploymentBlocked("migration compatibility evidence does not match the actual database and release")
    if previous is None:
        return
    _validate_rollback_compatibility(policy, previous, release,
                                     release["expected_alembic_head"])


def _validate_rollback_compatibility(policy: dict, previous: dict, release: dict,
                                     current_database_revision: str) -> None:
    rollback = policy.get("rollback_compatibility")
    if not isinstance(rollback, dict):
        raise DeploymentBlocked("application rollback compatibility evidence is required before migration")
    expected_rollback = {
        "compatible": True,
        "decision_ref": policy.get("rollback_compatibility_decision_ref"),
        "previous_release_sha": previous["tested_commit_sha"],
        "target_release_sha": release["tested_commit_sha"],
        "previous_schema_head": previous["expected_alembic_head"],
        "target_schema_head": release["expected_alembic_head"],
        "previous_deployment_config_identity": previous.get("deployment_config_identity"),
        "target_deployment_config_identity": release.get("deployment_config_identity"),
        "current_database_revision": current_database_revision,
    }
    if (not expected_rollback["decision_ref"] or expected_rollback["decision_ref"] == "PENDING"
            or not _CONFIG_ID.fullmatch(str(expected_rollback["previous_deployment_config_identity"] or ""))
            or not _CONFIG_ID.fullmatch(str(expected_rollback["target_deployment_config_identity"] or ""))
            or expected_rollback["previous_deployment_config_identity"]
            != expected_rollback["target_deployment_config_identity"]
            or current_database_revision != release["expected_alembic_head"]
            or any(rollback.get(key) != value for key, value in expected_rollback.items())):
        raise DeploymentBlocked("rollback compatibility evidence does not match the previous and target releases")


def _read_env_file(path: Path, *, secret: bool) -> dict[str, str]:
    if not path.is_file() or path.is_symlink():
        raise DeploymentBlocked("a required host environment file is absent or unsafe")
    if secret and path.stat().st_mode & 0o077:
        raise DeploymentBlocked("secret environment files must not grant group or other access")
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise DeploymentBlocked("deployment environment file has invalid syntax")
        values[key] = value
    return values


def _read_protected_json(path: Path) -> dict:
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise DeploymentBlocked("deployment policy and backup evidence files must be protected regular files")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DeploymentBlocked("deployment policy or backup evidence could not be read") from exc
    if not isinstance(value, dict):
        raise DeploymentBlocked("deployment policy and backup evidence must be JSON objects")
    return value


class Operations(Protocol):
    def preflight(self, release: dict, previous: dict | None) -> None:
        ...

    def verify_backup(self) -> None:
        ...

    def migrate(self, release: dict) -> None:
        ...

    def update(self, release: dict) -> None:
        ...

    def readiness(self) -> None:
        ...

    def verify_current_state(self, release: dict) -> None:
        ...

    def recover(self, previous: dict) -> None:
        ...


@contextmanager
def _exclusive_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        else:
            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            else:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _lock_is_held(path: Path) -> bool:
    """Nonblocking test probe for the process-wide deployment lock."""
    with path.open("a+b") as handle:
        if fcntl is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            return False
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return False


def _durable_write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     delete=False) as handle:
        temp = Path(handle.name)
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class DeploymentController:
    def __init__(self, inputs: DeploymentInputs, operations: Operations) -> None:
        self.inputs = inputs
        self.operations = operations
        self.state_path = inputs.state_directory / "deployment-state.json"

    def run(self) -> dict:
        if self.inputs.enabled != "true":
            raise DeploymentBlocked("deployment activation must be the exact lowercase value true")
        if self.inputs.phase2_enabled == "true":
            raise DeploymentBlocked("Phase 2 runtime activation is outside this deployment task")
        if self.inputs.phase2_enabled != "false":
            raise DeploymentBlocked("Phase 2 activation must be explicitly disabled")
        if platform.system() != "Linux":
            raise DeploymentBlocked("deployment controller must run on the configured Linux host")
        validate_public_api_origin(self.inputs.public_api_origin)
        release = load_release(
            self.inputs.release_manifest, self.inputs.repository,
            self.inputs.expected_release_sha, self.inputs.expected_workflow_run_id,
            self.inputs.expected_workflow_attempt,
        )
        self.inputs.state_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.inputs.state_directory.is_symlink() or self.inputs.state_directory.stat().st_mode & 0o077:
            raise DeploymentBlocked("deployment state directory must be a protected host directory")
        with _exclusive_lock(self.inputs.lock_file):
            previous = None
            if self.state_path.exists():
                if self.state_path.is_symlink() or not self.state_path.is_file():
                    raise DeploymentBlocked("deployment state file is not a regular protected host file")
                try:
                    prior = json.loads(self.state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise DeploymentBlocked("deployment state is unreadable and requires operator reconciliation") from exc
                if not isinstance(prior, dict):
                    raise DeploymentBlocked("deployment state must be a JSON object")
                if prior.get("status") in {"IN_PROGRESS", "RECOVERY_REQUIRED"}:
                    raise DeploymentBlocked("a previous deployment is incomplete and requires operator reconciliation")
                if prior.get("status") not in {"SUCCEEDED", "FAILED"}:
                    raise DeploymentBlocked("deployment state status is invalid and requires operator reconciliation")
                if prior.get("host_id") != self.inputs.expected_host_id:
                    raise DeploymentBlocked("deployment state belongs to a different host identity")
                previous = prior.get("last_successful_release")
            if previous is not None:
                _validated_release_image_references(previous)
            record = {
                "schema_version": 1,
                "status": "IN_PROGRESS",
                "host_id": self.inputs.expected_host_id,
                "release_commit_sha": release["tested_commit_sha"],
                "release_images": [item["digest_reference"] for item in release["images"]],
                "previous_release": previous,
            }
            _durable_write(self.state_path, record)
            mutation_started = False
            stage = "PREFLIGHT"
            try:
                self.operations.preflight(release, previous)
                database_revision_before = getattr(self.operations, "current_database_revision", None)
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", str(database_revision_before or "")):
                    raise DeploymentBlocked("preflight did not verify the current database revision")
                record["database_revision_before"] = database_revision_before
                record["database_revision_target"] = release["expected_alembic_head"]
                record["deployment_config_identity"] = release.get("deployment_config_identity")
                _durable_write(self.state_path, record)
                if previous is not None and previous["tested_commit_sha"] == release["tested_commit_sha"]:
                    previous_refs = _validated_release_image_references(previous)
                    release_refs = [item["digest_reference"] for item in release["images"]]
                    if (list(previous_refs.values()) != release_refs
                            or previous.get("expected_alembic_head") != release["expected_alembic_head"]
                            or not release.get("deployment_config_identity")
                            or previous.get("deployment_config_identity") != release["deployment_config_identity"]):
                        raise DeploymentBlocked("duplicate release does not match the current schema and deployment configuration")
                    self.operations.verify_current_state(release)
                    prior["last_duplicate_release_request"] = {
                        "workflow_run_id": self.inputs.expected_workflow_run_id,
                        "workflow_run_attempt": self.inputs.expected_workflow_attempt,
                        "recorded_at": datetime.now(UTC).isoformat(),
                    }
                    _durable_write(self.state_path, prior)
                    return {"status": "ALREADY_CURRENT", "last_successful_release": previous}
                self.operations.verify_backup()
                stage = "MIGRATION_IN_PROGRESS"
                record["stage"] = stage
                _durable_write(self.state_path, record)
                self.operations.migrate(release)
                record["database_revision_after"] = release["expected_alembic_head"]
                mutation_started = True
                stage = "SERVICE_UPDATE_IN_PROGRESS"
                record["stage"] = stage
                _durable_write(self.state_path, record)
                self.operations.update(release)
                stage = "READINESS_IN_PROGRESS"
                record["stage"] = stage
                _durable_write(self.state_path, record)
                self.operations.readiness()
                record.update(status="SUCCEEDED", last_successful_release=release,
                              stage="COMPLETE", completed_at=datetime.now(UTC).isoformat())
                _durable_write(self.state_path, record)
                return record
            except CommandOutcomeUnknown as exc:
                record.update(status="RECOVERY_REQUIRED", stage=stage,
                              failure_type=type(exc).__name__,
                              recovery="OPERATION_OUTCOME_UNKNOWN",
                              last_successful_release=previous,
                              failed_at=datetime.now(UTC).isoformat())
                _durable_write(self.state_path, record)
                raise DeploymentBlocked("timed-out host mutation has unknown outcome; reconciliation is required") from None
            except Exception as exc:  # noqa: BLE001 - persist every failure stage and sanitize its details.
                recovery = "NOT_REQUIRED"
                status = "FAILED"
                failure_type = type(exc).__name__
                if stage == "MIGRATION_IN_PROGRESS":
                    recovery = "DATABASE_STATE_REQUIRES_OPERATOR_RECONCILIATION"
                    status = "RECOVERY_REQUIRED"
                elif stage == "SERVICE_UPDATE_IN_PROGRESS":
                    recovery = "SERVICE_UPDATE_OUTCOME_REQUIRES_OPERATOR_RECONCILIATION"
                    status = "RECOVERY_REQUIRED"
                elif mutation_started and previous:
                    try:
                        self.operations.recover(previous)
                        recovery = "PREVIOUS_APPLICATION_RELEASE_RESTORED"
                    except CommandOutcomeUnknown as recovery_exc:
                        recovery = "OPERATION_OUTCOME_UNKNOWN"
                        status = "RECOVERY_REQUIRED"
                        failure_type = type(recovery_exc).__name__
                    except Exception:  # noqa: BLE001 - a failed rollback must be recorded without leaking diagnostics.
                        recovery = "RECOVERY_REQUIRED"
                        status = "RECOVERY_REQUIRED"
                elif mutation_started:
                    recovery = "NO_PREVIOUS_RELEASE_OPERATOR_ACTION_REQUIRED"
                    status = "RECOVERY_REQUIRED"
                record.update(status=status, stage=stage, failure_type=failure_type,
                              recovery=recovery,
                              last_successful_release=previous,
                              failed_at=datetime.now(UTC).isoformat())
                _durable_write(self.state_path, record)
                raise DeploymentBlocked(f"deployment failed ({type(exc).__name__}); outcome recorded") from None


class DockerComposeOperations:
    """Host adapter. Commands capture output and only report command names on failure."""

    def __init__(self, inputs: DeploymentInputs, *, docker: str = "docker") -> None:
        self.inputs = inputs
        self.docker = docker
        self.release: dict | None = None
        self.policy: dict | None = None
        self.previous: dict | None = None
        self.current_database_revision: str | None = None
        self.expected_database_revision: str | None = None
        self.expected_runtime_config_identity: dict | None = None
        self.approved_service_environment: dict[str, dict[str, str]] = {}
        self.database_probe_release: dict | None = None
        self.compose_env: dict[str, str] = {}
        self.operation_budgets: dict[str, float] = {}
        self.runtime_image_ids: dict[str, str] = {}
        self.database_target: dict[str, object] | None = None
        self.effective_resource_limits: dict[str, dict[str, str]] = {}
        self.effective_logging_policy: dict[str, str] = {}
        self.postgres_identity: dict[str, str] | None = None

    def _run_command(self, command: list[str], budget: str, operation: str,
                     *, mutating: bool = False, cwd: Path | None = None,
                     deadline: float | None = None,
                     env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        if budget not in self.operation_budgets:
            raise DeploymentBlocked("approved host command budgets were not loaded")
        timeout = self.operation_budgets[budget]
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
        if timeout <= 0:
            raise DeploymentBlocked(f"{operation} has no remaining approved budget; command was not started")
        return _run_bounded(command, timeout=timeout, operation=operation,
                            mutating=mutating, cwd=cwd, env=env)

    def _compose_process_environment(self) -> dict[str, str]:
        env = dict(os.environ)
        source = self.inputs.compose_root / "compose.deploy.yaml"
        try:
            interpolation_names = set(re.findall(
                r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)", source.read_text(encoding="utf-8"),
            ))
        except OSError as exc:
            raise DeploymentBlocked("standalone deployment Compose source is unavailable") from exc
        protected_names = interpolation_names | set(self.compose_env)
        for name in tuple(env):
            if name.startswith("COMPOSE_") or name in protected_names:
                env.pop(name, None)
        return env

    def _verify_compose_version(self) -> None:
        result = self._run_command([self.docker, "compose", "version", "--short"],
                                   "docker", "Docker Compose version check")
        match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", result.stdout.strip())
        if result.returncode or not match or tuple(map(int, match.groups())) < _MIN_COMPOSE_VERSION:
            raise DeploymentBlocked("deployment host Compose version does not support the required deployment contract")

    def _pull_release_images(self, release: dict, host_platform: str) -> None:
        for image in release["images"]:
            reference = image["digest_reference"]
            pulled = self._run_command([self.docker, "pull", reference], "docker", "digest image pull")
            if pulled.returncode:
                raise DeploymentBlocked("verified release image could not be pulled by digest")
            inspected = self._run_command([self.docker, "image", "inspect", reference],
                                          "docker", "image identity inspection")
            try:
                identity = json.loads(inspected.stdout)[0]
                labels = identity["Config"].get("Labels") or {}
            except (json.JSONDecodeError, IndexError, KeyError, TypeError) as exc:
                raise DeploymentBlocked("pulled release image identity could not be verified") from exc
            if (inspected.returncode or identity.get("Id") != image["image_id"]
                    or identity.get("Os") != image["os"]
                    or identity.get("Architecture") != image["architecture"]
                    or f"{identity.get('Os')}/{identity.get('Architecture')}" != host_platform
                    or labels.get("org.opencontainers.image.revision") != release["tested_commit_sha"]):
                raise DeploymentBlocked("pulled release image differs from the tested identity or host platform")

    @staticmethod
    def _runtime_ids_from_release(release: dict, postgres_image_id: str) -> dict[str, str]:
        images = {item["service"]: item["image_id"] for item in release["images"]}
        return {
            "frontend": images["frontend"], "api": images["backend"],
            "manager": images["backend"], "simulator": images["simulator"],
            "postgres": postgres_image_id,
        }

    def _verify_running_image_ids(self, services: list[dict], deadline: float | None) -> None:
        if set(self.runtime_image_ids) != _DEPLOY_SERVICES:
            raise DeploymentBlocked("expected runtime image identities were not initialized")
        by_service = {item.get("Service"): item for item in services}
        if set(by_service) != _DEPLOY_SERVICES:
            raise DeploymentBlocked("running Compose services differ from the five-service deployment")
        for service in sorted(_DEPLOY_SERVICES):
            container_id = by_service[service].get("ID") or by_service[service].get("Id")
            if not isinstance(container_id, str) or not container_id:
                raise DeploymentBlocked("running container identity could not be verified")
            result = self._run_command(
                [self.docker, "inspect", "--format", "{{.Image}}", container_id],
                "docker", "running container image identity inspection", deadline=deadline,
            )
            if result.returncode or result.stdout.strip() != self.runtime_image_ids[service]:
                raise DeploymentBlocked("running container image identity differs from the verified release")

    def _verify_running_configuration(self, services: list[dict], deadline: float | None) -> None:
        release = self.release
        if release is None:
            raise DeploymentBlocked("verified release runtime identity is unavailable")
        by_service = {item.get("Service"): item for item in services}
        if set(by_service) != _DEPLOY_SERVICES:
            raise DeploymentBlocked("running Compose services differ from the five-service deployment")
        release_refs = {item["service"]: item["digest_reference"] for item in release["images"]}
        image_refs = {
            "frontend": release_refs["frontend"], "api": release_refs["backend"],
            "manager": release_refs["backend"], "simulator": release_refs["simulator"],
            "postgres": (self.postgres_identity or {}).get("configured_image"),
        }
        hashes: dict[str, str] = {}
        config_fields = (
            "Image", "Env", "Entrypoint", "Cmd", "User", "WorkingDir", "Labels",
            "ExposedPorts", "Healthcheck", "StopSignal", "Shell", "Tty", "OpenStdin",
        )
        host_fields = (
            "Binds", "PortBindings", "NetworkMode", "RestartPolicy", "ReadonlyRootfs",
            "CapAdd", "CapDrop", "SecurityOpt", "Memory", "NanoCpus", "CpuQuota",
            "CpuPeriod", "CpusetCpus", "PidsLimit", "LogConfig", "Privileged", "Init",
            "Tmpfs", "DNS", "ExtraHosts", "Devices", "DeviceRequests", "Ulimits",
            "GroupAdd", "UsernsMode",
        )
        mount_fields = ("Type", "Name", "Source", "Destination", "Driver", "Mode", "RW", "Propagation")
        for service in sorted(_DEPLOY_SERVICES):
            item = by_service[service]
            container_id = item.get("ID") or item.get("Id")
            if not isinstance(container_id, str) or not container_id:
                raise DeploymentBlocked("running container configuration identity is unavailable")
            inspected = self._run_command(
                [self.docker, "inspect", "--format", "{{json .}}", container_id],
                "docker", "running container configuration inspection", deadline=deadline,
            )
            try:
                container = json.loads(inspected.stdout)
                config = container["Config"]
                host_config = container["HostConfig"]
                mounts = container["Mounts"]
                networks = container["NetworkSettings"]["Networks"]
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise DeploymentBlocked("running container configuration identity could not be verified") from exc
            if (inspected.returncode or not isinstance(config, dict) or not isinstance(host_config, dict)
                    or not isinstance(mounts, list) or not isinstance(networks, dict)):
                raise DeploymentBlocked("running container configuration identity could not be verified")
            labels = config.get("Labels") or {}
            if (not isinstance(labels, dict)
                    or labels.get("com.docker.compose.project") != self.inputs.project_name
                    or labels.get("com.docker.compose.service") != service
                    or config.get("Image") != image_refs.get(service)):
                raise DeploymentBlocked("running container configuration differs from the approved release")
            network_projection = {
                name: {
                    "Aliases": sorted(value.get("Aliases") or []),
                    "Links": sorted(value.get("Links") or []),
                }
                for name, value in networks.items() if isinstance(name, str) and isinstance(value, dict)
            }
            environment = config.get("Env") or []
            if not isinstance(environment, list):
                raise DeploymentBlocked("running container environment could not be verified")
            actual_environment: dict[str, str] = {}
            for entry in environment:
                if not isinstance(entry, str) or "=" not in entry:
                    raise DeploymentBlocked("running container environment could not be verified")
                name, value = entry.split("=", 1)
                if name in actual_environment:
                    raise DeploymentBlocked("running container environment contains duplicate keys")
                actual_environment[name] = value
            approved_environment = self.approved_service_environment.get(service, {})
            if any(actual_environment.get(name) != value for name, value in approved_environment.items()):
                raise DeploymentBlocked("running container environment differs from the protected host configuration")
            # Compare protected values in memory, but keep them out of the durable fingerprint.
            safe_environment = [
                f"{name}={'[PROTECTED]' if any(marker in name.upper() for marker in _SECRET_ENV_MARKERS) else value}"
                for name, value in sorted(actual_environment.items())
            ]
            projection = {
                "config": {key: config.get(key) for key in config_fields if key != "Env"}
                | {"Env": safe_environment},
                "host_config": {key: host_config.get(key) for key in host_fields},
                "mounts": sorted(
                    ({key: mount.get(key) for key in mount_fields} for mount in mounts if isinstance(mount, dict)),
                    key=lambda mount: str(mount.get("Destination", "")),
                ),
                "networks": network_projection,
            }
            canonical = json.dumps(projection, sort_keys=True, separators=(",", ":")).encode("utf-8")
            hashes[service] = "sha256:" + hashlib.sha256(canonical).hexdigest()
        actual = {"schema_version": 1, "service_hashes": hashes}
        expected = self.expected_runtime_config_identity
        if expected is None:
            self.expected_runtime_config_identity = actual
            release["runtime_config_identity"] = actual
            return
        if not _valid_runtime_config_identity(expected):
            raise DeploymentBlocked("stored runtime configuration identity is unavailable or invalid")
        if actual != expected:
            raise DeploymentBlocked("running container configuration drifted from the verified deployment")

    def _verify_volume_identity(self) -> None:
        volume_result = self._run_command([self.docker, "volume", "inspect", self.inputs.postgres_volume],
                                          "docker", "persistent volume inspection")
        try:
            volumes = json.loads(volume_result.stdout)
        except json.JSONDecodeError as exc:
            raise DeploymentBlocked("stable PostgreSQL volume identity could not be inspected") from exc
        if (volume_result.returncode or len(volumes) != 1
                or volumes[0].get("Name") != self.inputs.postgres_volume):
            raise DeploymentBlocked("stable PostgreSQL volume must exist under its exact configured identity")
        containers = self._compose("ps", "--all", "--quiet", "postgres",
                                   check=False, operation="compose_read")
        if containers.returncode:
            raise DeploymentBlocked("existing PostgreSQL container identity could not be checked")
        ids = [value for value in containers.stdout.splitlines() if value.strip()]
        if len(ids) > 1:
            raise DeploymentBlocked("deployment project has more than one PostgreSQL container")
        if ids:
            inspected = self._run_command([self.docker, "inspect", ids[0]],
                                          "docker", "database volume mount inspection")
            try:
                mounts = json.loads(inspected.stdout)[0].get("Mounts", [])
            except (json.JSONDecodeError, IndexError, KeyError, TypeError) as exc:
                raise DeploymentBlocked("existing PostgreSQL volume mount could not be inspected") from exc
            mounted = any(mount.get("Type") == "volume"
                          and mount.get("Name") == self.inputs.postgres_volume
                          and mount.get("Destination") == "/var/lib/postgresql/data"
                          for mount in mounts)
            if inspected.returncode or not mounted:
                raise DeploymentBlocked("existing PostgreSQL container is not using the approved persistent volume")

    def _snapshot_postgres_identity(self) -> dict[str, str]:
        volume_result = self._run_command(
            [self.docker, "volume", "inspect", self.inputs.postgres_volume],
            "docker", "PostgreSQL volume identity inspection",
        )
        try:
            volume = json.loads(volume_result.stdout)[0]
        except (json.JSONDecodeError, IndexError, TypeError) as exc:
            raise DeploymentBlocked("PostgreSQL volume identity could not be verified for rollback") from exc
        if (volume_result.returncode or volume.get("Name") != self.inputs.postgres_volume
                or not volume.get("CreatedAt") or not volume.get("Driver")):
            raise DeploymentBlocked("PostgreSQL volume identity could not be verified for rollback")
        containers = self._compose("ps", "--all", "--quiet", "postgres",
                                   check=False, operation="compose_read")
        ids = [value.strip() for value in containers.stdout.splitlines() if value.strip()]
        if containers.returncode or len(ids) != 1:
            raise DeploymentBlocked("PostgreSQL container identity could not be verified for rollback")
        inspected = self._run_command([self.docker, "inspect", ids[0]],
                                      "docker", "PostgreSQL container identity inspection")
        try:
            container = json.loads(inspected.stdout)[0]
        except (json.JSONDecodeError, IndexError, TypeError) as exc:
            raise DeploymentBlocked("PostgreSQL container identity could not be verified for rollback") from exc
        mounts = container.get("Mounts", [])
        if not isinstance(mounts, list):
            raise DeploymentBlocked("PostgreSQL volume mount identity could not be verified for rollback")
        mounted = any(
            mount.get("Type") == "volume" and mount.get("Name") == self.inputs.postgres_volume
            and mount.get("Destination") == "/var/lib/postgresql/data"
            for mount in mounts if isinstance(mount, dict)
        )
        container_id = container.get("Id")
        image_id = container.get("Image")
        configured_image = (container.get("Config") or {}).get("Image")
        if (inspected.returncode or container_id != ids[0]
                or not _HEX_DIGEST.fullmatch(str(image_id or "")) or not mounted):
            raise DeploymentBlocked("PostgreSQL container is not attached to the approved persistent volume")
        if not isinstance(configured_image, str) or not re.fullmatch(
                r"[^\s@]+@sha256:[0-9a-f]{64}", configured_image):
            raise DeploymentBlocked("PostgreSQL container image reference is not pinned to a digest")
        return {
            "container_id": container_id,
            "image_id": image_id,
            "configured_image": configured_image,
            "volume_name": volume["Name"],
            "volume_created_at": volume["CreatedAt"],
            "volume_driver": volume["Driver"],
            "volume_scope": str(volume.get("Scope", "")),
        }

    def _read_current_database_revision(self, release: dict, *, deadline: float | None = None) -> str:
        backend = next(image["digest_reference"] for image in release["images"]
                       if image["service"] == "backend")
        code = (
            "import sys; from alembic.config import Config; "
            "from alembic.script import ScriptDirectory; from sqlalchemy import create_engine, text; "
            "from gpu_marketplace.common.config import Settings; "
            "script=ScriptDirectory.from_config(Config('alembic.ini')); "
            "heads=script.get_heads(); known={item.revision for item in script.walk_revisions()}; "
            "engine=create_engine(Settings().database_url, hide_parameters=True); "
            "connection=engine.connect(); rows=connection.execute(text('SELECT version_num FROM alembic_version')).scalars().all(); "
            "connection.close(); engine.dispose(); "
            "sys.exit(2) if len(heads)!=1 or len(rows)!=1 or rows[0] not in known else print(rows[0])"
        )
        result = self._run_command(
            [self.docker, "run", "--rm", "--network", f"{self.inputs.project_name}_database",
             "--env-file", str(self.inputs.migration_env_file), backend, "python", "-c", code],
            "docker", "current database revision probe", cwd=self.inputs.compose_root,
            deadline=deadline,
        )
        revision = result.stdout.strip()
        if result.returncode or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", revision):
            raise DeploymentBlocked("current database revision is absent, unknown, or not a single Alembic head")
        return revision

    def _probe_database_sessions(self, release: dict, target: dict[str, object],
                                 env_files: dict[str, Path],
                                 running_services: list[dict] | None = None,
                                 deadline: float | None = None) -> None:
        backend = next(item["digest_reference"] for item in release["images"]
                       if item["service"] == "backend")
        network = f"{self.inputs.project_name}_database"
        probe_code = (
            "import json, socket, sys; from sqlalchemy import create_engine, text; "
            "from gpu_marketplace.common.config import Settings; "
            "expected_host=sys.argv[1]; expected_port=int(sys.argv[2]); "
            "resolved={item[4][0] for item in socket.getaddrinfo(expected_host, expected_port, type=socket.SOCK_STREAM)}; "
            "engine=create_engine(Settings().database_url, hide_parameters=True); "
            "connection=engine.connect(); "
            "row=connection.execute(text(\"SELECT current_database(), inet_server_port(), "
            "current_user, host(inet_server_addr())\")).one(); "
            "connection.close(); engine.dispose(); "
            "sys.exit(4) if row[3] not in resolved else None; "
            "print(json.dumps({'database': row[0], 'port': row[1], 'user': row[2], 'server': row[3]}))"
        )
        expected_users = {
            "api": "gpm_api_app", "manager": "gpm_manager_app",
            "migration": str(target["migration_role"]),
        }
        running_ids = {
            item.get("Service"): item.get("ID") or item.get("Id")
            for item in running_services or []
        }
        server_addresses: set[str] = set()
        for service, env_file in env_files.items():
            runtime_service = service.casefold()
            if running_services is not None and runtime_service in {"api", "manager"}:
                container_id = running_ids.get(runtime_service)
                if not isinstance(container_id, str) or not container_id:
                    raise DeploymentBlocked("running API or Manager container identity is unavailable")
                command = [self.docker, "exec", container_id, "python", "-c", probe_code,
                           str(target["host"]), str(target["port"])]
            else:
                command = [self.docker, "run", "--rm", "--network", network,
                           "--env-file", str(env_file), backend, "python", "-c", probe_code,
                           str(target["host"]), str(target["port"])]
            result = self._run_command(command, "docker", f"{service} database identity probe",
                                       cwd=self.inputs.compose_root, deadline=deadline)
            if result.returncode:
                raise DeploymentBlocked("API, Manager, and Migration could not verify database connectivity")
            try:
                observed = json.loads(result.stdout)
            except json.JSONDecodeError as exc:
                raise DeploymentBlocked("service database identity could not be verified") from exc
            if (not isinstance(observed, dict) or observed.get("database") != target["database_name"]
                    or observed.get("port") != target["port"]
                    or observed.get("user") != expected_users[runtime_service]
                    or not isinstance(observed.get("server"), str) or not observed["server"]):
                raise DeploymentBlocked("API, Manager, and Migration did not connect to the approved database target")
            server_addresses.add(observed["server"])
        if len(server_addresses) != 1:
            raise DeploymentBlocked("API, Manager, and Migration reached different database servers")

    def _compose(self, *args: str, env_file: Path | None = None,
                 check: bool = True, deadline: float | None = None,
                 operation: str | None = None) -> subprocess.CompletedProcess[str]:
        is_up = bool(args and args[0] == "up")
        if operation is None:
            if is_up:
                raise DeploymentBlocked("Compose update and recovery commands require an explicit operation kind")
            operation = "compose_read"
        if operation not in {"compose_read", "compose_mutation", "recovery"}:
            raise DeploymentBlocked("Compose operation kind is invalid")
        if is_up != (operation in {"compose_mutation", "recovery"}):
            raise DeploymentBlocked("Compose operation kind does not match the requested command")
        temporary_env: Path | None = None
        if env_file is None:
            if not self.compose_env:
                raise DeploymentBlocked("deployment Compose interpolation values are not initialized")
            fd, name = tempfile.mkstemp(prefix="compose-", suffix=".env", dir=self.inputs.state_directory)
            temporary_env = Path(name)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    for key, value in self.compose_env.items():
                        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key) or not re.fullmatch(r"[A-Za-z0-9_./:@+-]*", value):
                            raise DeploymentBlocked("deployment Compose interpolation values contain unsupported characters")
                        handle.write(f"{key}={value}\n")
                env_file = temporary_env
            except Exception:  # Remove the temporary file for every write failure, then re-raise.
                temporary_env.unlink(missing_ok=True)
                raise
        command = [self.docker, "compose", "--project-name", self.inputs.project_name,
                   "--env-file", str(env_file), "-f",
                   str(self.inputs.compose_root / "compose.deploy.yaml"), *args]
        try:
            mutating = operation != "compose_read"
            result = self._run_command(
                command, operation,
                "Compose recovery" if operation == "recovery" else (
                    "Compose mutation" if mutating else "Compose read operation"
                ),
                mutating=mutating, cwd=self.inputs.compose_root, deadline=deadline,
                env=self._compose_process_environment(),
            )
        except OSError as exc:
            raise DeploymentBlocked("Docker Compose is unavailable on the deployment host") from exc
        finally:
            if temporary_env is not None:
                temporary_env.unlink(missing_ok=True)
        if check and result.returncode:
            raise DeploymentBlocked(f"Docker Compose command failed ({args[0] if args else 'config'})")
        return result

    def preflight(self, release: dict, previous: dict | None) -> None:
        self.release = release
        self.database_probe_release = release
        self.previous = previous
        self.expected_database_revision = release.get("expected_alembic_head")
        self.expected_runtime_config_identity = None
        self.approved_service_environment = {}
        if not self.inputs.compose_root.is_dir():
            raise DeploymentBlocked("deployment repository root is unavailable")
        policy = _read_protected_json(self.inputs.deployment_policy_file)
        evidence = _read_protected_json(self.inputs.backup_evidence_file)
        validate_policy(policy, evidence)
        self.policy = policy
        self.operation_budgets = validate_operation_budgets(policy)
        _verify_release_order(self.inputs.compose_root, previous, release,
                              self.operation_budgets["source_verification"])
        try:
            validate_deployment_env_file_scope(self.inputs.compose_root / "compose.deploy.yaml")
        except (TypeError, ValueError) as exc:
            raise DeploymentBlocked(str(exc)) from None
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,62}", self.inputs.project_name):
            raise DeploymentBlocked("Compose project identity is invalid")
        for path in (self.inputs.api_env_file, self.inputs.manager_env_file,
                     self.inputs.postgres_env_file, self.inputs.migration_env_file):
            _read_env_file(path, secret=True)
        api_env = _read_env_file(self.inputs.api_env_file, secret=True)
        manager_env = _read_env_file(self.inputs.manager_env_file, secret=True)
        postgres_env = _read_env_file(self.inputs.postgres_env_file, secret=True)
        migration = _read_env_file(self.inputs.migration_env_file, secret=True)
        self.approved_service_environment = {
            "api": api_env, "manager": manager_env, "postgres": postgres_env,
        }
        postgres_required = {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"}
        if not postgres_required.issubset(postgres_env) or any(not postgres_env[key] for key in postgres_required):
            raise DeploymentBlocked("PostgreSQL owner environment is incomplete")
        if any("DATABASE_URL" in key or "GPU_MARKETPLACE" in key for key in postgres_env):
            raise DeploymentBlocked("PostgreSQL owner credentials must not be copied into application DSNs")
        if any("JWT" in key or "CURSOR" in key for key in manager_env):
            raise DeploymentBlocked("Manager must not receive API signing or cursor secrets")
        api_required = {
            "GPU_MARKETPLACE_DATABASE_URL", "GPU_MARKETPLACE_JWT_SECRET",
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET", "GPU_MARKETPLACE_JOBS_CURSOR_SECRET",
            "GPU_MARKETPLACE_CORS_ORIGINS",
        }
        if not api_required.issubset(api_env):
            raise DeploymentBlocked("API environment is missing a required DB, token, or CORS setting")
        for key in ("GPU_MARKETPLACE_JWT_SECRET", "GPU_MARKETPLACE_LISTING_CURSOR_SECRET",
                    "GPU_MARKETPLACE_JOBS_CURSOR_SECRET"):
            if len(api_env[key].encode("utf-8")) < 32:
                raise DeploymentBlocked("API signing and cursor secrets must contain at least 256 bits")
        if set(migration) != {"GPU_MARKETPLACE_DATABASE_URL"}:
            raise DeploymentBlocked("migration environment must contain only the migration database identity")
        self.database_target = _database_target_policy(policy)
        validate_database_configuration(policy, api_env, manager_env, migration, postgres_env)
        cors = api_env.get("GPU_MARKETPLACE_CORS_ORIGINS", "")
        try:
            configured_origins = json.loads(cors)
        except json.JSONDecodeError as exc:
            raise DeploymentBlocked("API CORS origin configuration is invalid") from exc
        if configured_origins != [self.inputs.public_api_origin]:
            raise DeploymentBlocked("API CORS must match the single public Frontend origin")
        self.compose_env = _read_env_file(self.inputs.deploy_env_file, secret=False)
        if self.compose_env.get("GPM_DEPLOY_POSTGRES_VOLUME") != self.inputs.postgres_volume:
            raise DeploymentBlocked("deployment Compose volume does not match the stable configured volume")
        if self.compose_env.get("GPM_DEPLOY_COMPOSE_PROJECT") != self.inputs.project_name:
            raise DeploymentBlocked("deployment Compose project does not match the stable project identity")
        scoped_paths = {
            "GPM_DEPLOY_API_ENV_FILE": self.inputs.api_env_file,
            "GPM_DEPLOY_MANAGER_ENV_FILE": self.inputs.manager_env_file,
            "GPM_DEPLOY_POSTGRES_ENV_FILE": self.inputs.postgres_env_file,
        }
        for name, path in scoped_paths.items():
            if Path(self.compose_env.get(name, "")) != path:
                raise DeploymentBlocked("effective deployment Compose env-file scope does not match host policy")
        resource_env = {
            "frontend": ("GPM_DEPLOY_FRONTEND_CPU_LIMIT", "GPM_DEPLOY_FRONTEND_MEMORY_LIMIT"),
            "api": ("GPM_DEPLOY_API_CPU_LIMIT", "GPM_DEPLOY_API_MEMORY_LIMIT"),
            "manager": ("GPM_DEPLOY_MANAGER_CPU_LIMIT", "GPM_DEPLOY_MANAGER_MEMORY_LIMIT"),
            "simulator": ("GPM_DEPLOY_SIMULATOR_CPU_LIMIT", "GPM_DEPLOY_SIMULATOR_MEMORY_LIMIT"),
            "postgres": ("GPM_DEPLOY_POSTGRES_CPU_LIMIT", "GPM_DEPLOY_POSTGRES_MEMORY_LIMIT"),
        }
        effective_limits = {}
        for service, (cpu_key, memory_key) in resource_env.items():
            if (self.compose_env.get(cpu_key) != policy["resource_limits"].get(cpu_key)
                    or self.compose_env.get(memory_key) != policy["resource_limits"].get(memory_key)):
                raise DeploymentBlocked("deployment resource limits differ from the measured host policy")
            effective_limits[service] = {
                "cpus": self.compose_env[cpu_key],
                "memory": self.compose_env[memory_key],
            }
        if (self.compose_env.get("GPM_DEPLOY_LOG_MAX_SIZE") != policy["logging_policy"].get("max_size")
                or self.compose_env.get("GPM_DEPLOY_LOG_MAX_FILES") != policy["logging_policy"].get("max_files")):
            raise DeploymentBlocked("deployment log policy differs from the approved measured host policy")
        effective_logging = {
            "max-size": self.compose_env["GPM_DEPLOY_LOG_MAX_SIZE"],
            "max-file": self.compose_env["GPM_DEPLOY_LOG_MAX_FILES"],
        }
        self.effective_resource_limits = effective_limits
        self.effective_logging_policy = effective_logging
        if policy.get("host_id") != self.inputs.expected_host_id:
            raise DeploymentBlocked("deployment host does not match the approved host policy")
        if platform.node() != self.inputs.expected_host_id:
            raise DeploymentBlocked("current machine identity does not match the approved deployment host")
        if policy.get("maintenance_authorization_ref") == "PENDING" or policy.get("migration_compatibility_decision_ref") == "PENDING":
            raise DeploymentBlocked("maintenance and migration compatibility approvals are pending")
        self.compose_env = _release_compose_environment(
            self.compose_env, release, self.inputs.public_api_origin,
        )
        refs = {item["service"]: item["digest_reference"] for item in release["images"]}
        self._verify_compose_version()
        result = self._compose("config", "--no-env-resolution", "--format", "json", check=False)
        if result.returncode:
            raise DeploymentBlocked("effective deployment Compose configuration is invalid")
        try:
            config = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise DeploymentBlocked("effective deployment Compose configuration is not valid JSON") from exc
        validate_effective_compose(
            config,
            backend_ref=refs["backend"], frontend_ref=refs["frontend"],
            simulator_ref=refs["simulator"], volume_name=self.inputs.postgres_volume,
            public_api_origin=self.inputs.public_api_origin,
            resource_limits=effective_limits, logging_policy=effective_logging,
        )
        platform_result = self._run_command(
            [self.docker, "info", "--format", "{{.OSType}}/{{.Architecture}}"],
            "docker", "deployment host platform probe",
        )
        host_platform = platform_result.stdout.strip().replace("x86_64", "amd64").replace("aarch64", "arm64")
        if platform_result.returncode or not host_platform.startswith("linux/"):
            raise DeploymentBlocked("deployment host platform could not be verified")
        if any(f"{item['os']}/{item['architecture']}" != host_platform for item in release["images"]):
            raise DeploymentBlocked("verified release image platform does not match the deployment host")
        self._pull_release_images(release, host_platform)
        configured_postgres_image = config["services"]["postgres"].get("image")
        if not isinstance(configured_postgres_image, str) or not re.fullmatch(
                r"[^\s@]+@sha256:[0-9a-f]{64}", configured_postgres_image):
            raise DeploymentBlocked("PostgreSQL image must be pinned to its approved digest")
        self.postgres_identity = self._snapshot_postgres_identity()
        if self.postgres_identity["configured_image"] != configured_postgres_image:
            raise DeploymentBlocked("running PostgreSQL image differs from the approved Compose image")
        self.runtime_image_ids = self._runtime_ids_from_release(release, self.postgres_identity["image_id"])
        self._probe_database_sessions(
            release, self.database_target,
            {"API": self.inputs.api_env_file, "Manager": self.inputs.manager_env_file,
             "Migration": self.inputs.migration_env_file},
        )
        self._verify_volume_identity()
        release["deployment_config_identity"] = _deployment_config_identity(
            self.inputs.compose_root, policy, config, self.compose_env,
        )
        if (previous is not None
                and previous.get("tested_commit_sha") == release.get("tested_commit_sha")
                and previous.get("deployment_config_identity") == release.get("deployment_config_identity")):
            self.expected_runtime_config_identity = previous.get("runtime_config_identity")
        self.current_database_revision = self._read_current_database_revision(release)
        validate_migration_compatibility(policy, self.current_database_revision, release, previous)

    def verify_backup(self) -> None:
        # Backup evidence was checked against the complete explicit policy in preflight.
        if self.policy is None:
            self.policy = _read_protected_json(self.inputs.deployment_policy_file)
        evidence = _read_protected_json(self.inputs.backup_evidence_file)
        validate_policy(self.policy, evidence)

    def migrate(self, release: dict) -> None:
        backend = next(item["digest_reference"] for item in release["images"]
                       if item["service"] == "backend")
        network = f"{self.inputs.project_name}_database"
        migration_args = [self.docker, "run", "--rm", "--network", network,
                          "--env-file", str(self.inputs.migration_env_file), backend,
                          "python", "-m", "alembic", "upgrade", "head"]
        result = self._run_command(migration_args, "migration", "Alembic migration",
                                   mutating=True, cwd=self.inputs.compose_root)
        if result.returncode:
            raise DeploymentBlocked("compatible Alembic migration failed; database was not downgraded")
        verify_code = (
            "import os, sys; from alembic.config import Config; "
            "from alembic.script import ScriptDirectory; from sqlalchemy import create_engine, text; "
            "from gpu_marketplace.common.config import Settings; "
            "expected=os.environ['GPM_EXPECTED_ALEMBIC_HEAD']; "
            "heads=ScriptDirectory.from_config(Config('alembic.ini')).get_heads(); "
            "assert heads == [expected], 'repository Alembic head mismatch'; "
            "engine=create_engine(Settings().database_url, hide_parameters=True); "
            "connection=engine.connect(); current=connection.execute(text('SELECT version_num FROM alembic_version')).scalar_one(); "
            "connection.close(); engine.dispose(); "
            "sys.exit(0 if current == expected else 1)"
        )
        verify_args = [self.docker, "run", "--rm", "--network", network,
                       "--env-file", str(self.inputs.migration_env_file),
                       "--env", f"GPM_EXPECTED_ALEMBIC_HEAD={release['expected_alembic_head']}",
                       backend, "python", "-c", verify_code]
        verified = self._run_command(verify_args, "docker", "migration head verification",
                                     cwd=self.inputs.compose_root)
        if verified.returncode:
            raise DeploymentBlocked("database migration head does not match the verified release manifest")
        self.current_database_revision = release["expected_alembic_head"]

    def _effective_compose(self, deadline: float | None = None) -> dict:
        result = self._compose("config", "--no-env-resolution", "--format", "json",
                               check=False, deadline=deadline, operation="compose_read")
        if result.returncode:
            raise DeploymentBlocked("effective deployment Compose configuration could not be verified")
        try:
            config = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise DeploymentBlocked("effective deployment Compose configuration is not valid JSON") from exc
        if not isinstance(config, dict):
            raise DeploymentBlocked("effective deployment Compose configuration is not an object")
        return config

    def _verify_effective_configuration(self, deadline: float | None = None) -> None:
        release = self.release
        policy = self.policy
        if release is None or policy is None or self.postgres_identity is None:
            raise DeploymentBlocked("approved release and database configuration are not loaded")
        config = self._effective_compose(deadline)
        refs = {item["service"]: item["digest_reference"] for item in release["images"]}
        try:
            postgres_image = config["services"]["postgres"]["image"]
        except (KeyError, TypeError) as exc:
            raise DeploymentBlocked("effective Compose PostgreSQL image is unavailable") from exc
        if postgres_image != self.postgres_identity["configured_image"]:
            raise DeploymentBlocked("effective Compose PostgreSQL image differs from the approved database identity")
        validate_effective_compose(
            config, backend_ref=refs["backend"], frontend_ref=refs["frontend"],
            simulator_ref=refs["simulator"], volume_name=self.inputs.postgres_volume,
            public_api_origin=self.inputs.public_api_origin,
            resource_limits=self.effective_resource_limits,
            logging_policy=self.effective_logging_policy,
        )
        identity = _deployment_config_identity(
            self.inputs.compose_root, policy, config, self.compose_env,
        )
        if identity != release.get("deployment_config_identity"):
            raise DeploymentBlocked("effective deployment configuration identity differs from the verified release")

    def _verify_runtime_state(self, *, deadline: float, check_ingress: bool) -> bool:
        release = self.release
        if release is None or self.postgres_identity is None:
            raise DeploymentBlocked("verified release runtime identity is unavailable")
        result = self._compose("ps", "--format", "json", check=False,
                               deadline=deadline, operation="compose_read")
        if result.returncode:
            return False
        try:
            services = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        except json.JSONDecodeError:
            return False
        if not _services_healthy(services):
            return False
        self._verify_running_image_ids(services, deadline)
        probe_release = self.database_probe_release or release
        if self.database_target is None:
            raise DeploymentBlocked("approved database target is unavailable")
        self._probe_database_sessions(
            probe_release, self.database_target,
            {"API": self.inputs.api_env_file, "Manager": self.inputs.manager_env_file,
             "Migration": self.inputs.migration_env_file},
            running_services=services,
            deadline=deadline,
        )
        self._verify_running_configuration(services, deadline)
        database_revision = self._read_current_database_revision(probe_release, deadline=deadline)
        expected_database_revision = self.expected_database_revision or release["expected_alembic_head"]
        if database_revision != expected_database_revision:
            raise DeploymentBlocked("running database revision differs from the verified deployment state")
        self.current_database_revision = database_revision
        self._verify_effective_configuration(deadline)
        if check_ingress:
            self._verify_public_ingress(deadline)
        return True

    def _wait_for_runtime_state(self, *, check_ingress: bool) -> None:
        policy = _read_protected_json(self.inputs.deployment_policy_file)
        deadline = time.monotonic() + policy["readiness_timeout_seconds"]
        while time.monotonic() < deadline:
            if self._verify_runtime_state(deadline=deadline, check_ingress=check_ingress):
                return
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        raise DeploymentBlocked("five-service readiness did not complete within the explicit policy budget")

    def update(self, release: dict) -> None:
        self._compose("up", "--detach", "--pull", "always", "--no-build",
                      operation="compose_mutation")

    def readiness(self) -> None:
        self._wait_for_runtime_state(check_ingress=True)

    def verify_current_state(self, release: dict) -> None:
        if (self.release is None or release.get("tested_commit_sha") != self.release.get("tested_commit_sha")
                or release.get("deployment_config_identity") != self.release.get("deployment_config_identity")):
            raise DeploymentBlocked("stored release does not match the verified deployment configuration")
        if not _valid_runtime_config_identity(self.expected_runtime_config_identity):
            raise DeploymentBlocked("stored release has no verified runtime configuration identity")
        self._wait_for_runtime_state(check_ingress=False)

    def _verify_public_ingress(self, deadline: float) -> None:
        origin = validate_public_api_origin(self.inputs.public_api_origin)
        probes = (
            Request(origin + "/", headers={"Accept": "text/html"}),
            Request(
                origin + "/api/v1/auth/login",
                method="OPTIONS",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": (
                        "authorization,content-type,idempotency-key,x-request-id"
                    ),
                },
            ),
        )
        responses: list[tuple[int, str, dict]] = []
        for request in probes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeploymentBlocked("public ingress smoke exceeded the explicit readiness budget")
            try:
                with urlopen(request, timeout=remaining) as response:
                    responses.append((response.status, response.geturl(), dict(response.headers.items())))
            except Exception as exc:  # Redact transport exceptions that may contain request details.
                raise DeploymentBlocked("public HTTPS ingress smoke did not complete") from exc
        root_status, root_url, _ = responses[0]
        _validate_public_root_response(root_status, root_url, origin)
        api_status, api_url, api_headers = responses[1]
        _validate_public_root_response(api_status, api_url, origin, "/api/v1/auth/login")
        _validate_preflight_response(api_status, api_headers, origin)

    def recover(self, previous: dict) -> None:
        # Recovery is application-image rollback only. It never downgrades PostgreSQL or removes volumes.
        if self.release is None or self.policy is None:
            raise DeploymentBlocked("rollback requires an approved target release and policy")
        if self.current_database_revision != self.release["expected_alembic_head"]:
            raise DeploymentBlocked("rollback database schema has not been verified against its compatibility decision")
        target_database_revision = self.release["expected_alembic_head"]
        if self.expected_database_revision not in (None, target_database_revision):
            raise DeploymentBlocked("rollback target schema differs from the verified migration target")
        self.expected_database_revision = target_database_revision
        _validate_rollback_compatibility(self.policy, previous, self.release,
                                         self.current_database_revision)
        self.expected_runtime_config_identity = previous.get("runtime_config_identity")
        if not _valid_runtime_config_identity(self.expected_runtime_config_identity):
            raise DeploymentBlocked("previous release has no verified runtime configuration identity")
        previous_images = _validated_release_image_references(previous)
        before_postgres = self._snapshot_postgres_identity()
        if self.postgres_identity is None or before_postgres != self.postgres_identity:
            raise DeploymentBlocked("PostgreSQL identity drifted before application rollback")
        values = dict(self.compose_env)
        values.update({
            "GPM_DEPLOY_FRONTEND_IMAGE": previous_images["frontend"],
            "GPM_DEPLOY_BACKEND_IMAGE": previous_images["backend"],
            "GPM_DEPLOY_SIMULATOR_IMAGE": previous_images["simulator"],
        })
        self.inputs.state_directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix="rollback-", suffix=".env", dir=self.inputs.state_directory)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for key, value in values.items():
                    if "\n" in value or "\r" in value:
                        raise DeploymentBlocked("deployment environment contains invalid line breaks")
                    handle.write(f"{key}={value}\n")
            self._compose("up", "--detach", "--pull", "always", "--no-build", "--no-deps",
                          "frontend", "api", "manager", "simulator",
                          env_file=Path(name), operation="recovery")
            self.compose_env = values
        finally:
            Path(name).unlink(missing_ok=True)
        after_postgres = self._snapshot_postgres_identity()
        if after_postgres != before_postgres:
            raise DeploymentBlocked("application rollback changed the PostgreSQL container or volume identity")
        self.release = previous
        self.runtime_image_ids = self._runtime_ids_from_release(previous, before_postgres["image_id"])
        self.readiness()


def main() -> int:
    try:
        validate_runner_trust(dict(os.environ))
        inputs = DeploymentInputs.from_environment()
        state = DeploymentController(inputs, DockerComposeOperations(inputs)).run()
        print(f"PASS: deployment outcome recorded as {state['status']} for the tested release")
        return 0
    except Exception as exc:  # noqa: BLE001 - keep host errors out of the Actions log.
        print(f"FAIL: deployment failed closed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
