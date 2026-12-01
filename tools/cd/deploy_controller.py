"""Fail-closed host deployment controller with one lock for the whole release."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
from typing import Protocol
from urllib.parse import unquote, urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - deployment is Linux-only, test helpers also run on Windows.
    fcntl = None
    import msvcrt

from tools.cd.compose_contract import validate_effective_compose, validate_public_api_origin

_DIGEST = re.compile(r"^ghcr\.io/[^\s@]+@sha256:[0-9a-f]{64}$")
_DEPLOY_SERVICES = frozenset({"frontend", "api", "manager", "simulator", "postgres"})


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


class DeploymentBlocked(RuntimeError):
    """Deployment inputs did not satisfy the owner-approved fail-closed gate."""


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

    @classmethod
    def from_environment(cls, env: dict[str, str] | None = None) -> "DeploymentInputs":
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
            "GPM_DEPLOY_EXPECTED_HOST_ID",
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
        )


def load_release(path: Path, repository: str) -> dict:
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("schema_version") != 1 or record.get("repository", "").lower() != repository.lower():
        raise DeploymentBlocked("release manifest schema or repository identity is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", str(record.get("tested_commit_sha", ""))):
        raise DeploymentBlocked("release manifest does not identify an exact tested commit")
    images = record.get("images")
    expected = ("frontend", "backend", "simulator")
    if not isinstance(images, list) or tuple(item.get("service") for item in images) != expected:
        raise DeploymentBlocked("release manifest must contain exactly the three verified images")
    for image in images:
        if not _DIGEST.fullmatch(str(image.get("digest_reference", ""))):
            raise DeploymentBlocked("release image is not pinned by a full GHCR digest")
        if image.get("manifest_digest") != image["digest_reference"].rsplit("@", 1)[-1]:
            raise DeploymentBlocked("release digest fields do not match")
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


def validate_policy(policy: dict, evidence: dict) -> None:
    required = (
        "policy_id", "host_id", "maintenance_authorization_ref",
        "migration_compatibility_decision_ref", "backup_retention_days",
        "backup_cadence_hours", "backup_rpo_seconds", "backup_rto_seconds",
        "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
        "log_retention_policy_ref", "readiness_timeout_seconds",
        "resource_limits", "logging_policy",
    )
    missing = [key for key in required if policy.get(key) in (None, "")]
    if missing:
        raise DeploymentBlocked("deployment policy is incomplete: " + ", ".join(missing))
    if any(policy.get(key) == "PENDING" for key in required):
        raise DeploymentBlocked("deployment policy still contains unresolved owner inputs")
    for key in ("backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
                "backup_rto_seconds", "restore_test_interval_days", "readiness_timeout_seconds"):
        if not isinstance(policy[key], int) or policy[key] <= 0:
            raise DeploymentBlocked(f"{key} must be an explicit positive policy input")
    if evidence.get("verified") is not True or evidence.get("encrypted") is not True or evidence.get("off_host") is not True:
        raise DeploymentBlocked("verified encrypted off-host backup evidence is required")
    if not evidence.get("backup_id") or not evidence.get("storage_location"):
        raise DeploymentBlocked("backup identity and off-host location are required")
    if not re.fullmatch(r"[0-9a-f]{64}", str(evidence.get("sha256", ""))):
        raise DeploymentBlocked("backup evidence checksum is invalid")
    restore = evidence.get("restore_test") or {}
    if restore.get("status") != "passed":
        raise DeploymentBlocked("a verified restore-test result is required")
    backup_policy_keys = (
        "backup_retention_days", "backup_cadence_hours", "backup_rpo_seconds",
        "backup_rto_seconds", "backup_key_custody_ref", "restore_test_interval_days",
        "host_sizing_evidence_ref", "resource_limits_evidence_ref",
    )
    for key in backup_policy_keys:
        if evidence.get("policy", {}).get(key) != policy.get(key):
            raise DeploymentBlocked("backup evidence does not match the active deployment policy")
    created = evidence.get("created_at")
    try:
        parsed = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except ValueError as exc:
        raise DeploymentBlocked("backup evidence timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed > datetime.now(timezone.utc):
        raise DeploymentBlocked("backup evidence timestamp must be timezone-aware and not in the future")
    if datetime.now(timezone.utc) - parsed > timedelta(hours=policy["backup_cadence_hours"]):
        raise DeploymentBlocked("latest verified backup is older than the approved backup cadence")
    try:
        restore_at = datetime.fromisoformat(str(restore.get("completed_at", "")).replace("Z", "+00:00"))
    except ValueError as exc:
        raise DeploymentBlocked("backup restore-test timestamp is invalid") from exc
    if restore_at.tzinfo is None or restore_at > datetime.now(timezone.utc):
        raise DeploymentBlocked("restore-test timestamp must be timezone-aware and not in the future")
    if datetime.now(timezone.utc) - restore_at > timedelta(days=policy["restore_test_interval_days"]):
        raise DeploymentBlocked("restore-test evidence is older than the approved interval")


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
    def preflight(self, release: dict) -> None:
        ...

    def verify_backup(self) -> None:
        ...

    def migrate(self, release: dict) -> None:
        ...

    def update(self, release: dict) -> None:
        ...

    def readiness(self) -> None:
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
        release = load_release(self.inputs.release_manifest, self.inputs.repository)
        self.inputs.state_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.inputs.state_directory.is_symlink() or self.inputs.state_directory.stat().st_mode & 0o077:
            raise DeploymentBlocked("deployment state directory must be a protected host directory")
        with _exclusive_lock(self.inputs.lock_file):
            previous = None
            if self.state_path.exists():
                prior = json.loads(self.state_path.read_text(encoding="utf-8"))
                if prior.get("status") == "IN_PROGRESS":
                    raise DeploymentBlocked("a previous deployment is incomplete and requires operator reconciliation")
                previous = prior.get("last_successful_release")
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
                self.operations.preflight(release)
                self.operations.verify_backup()
                stage = "MIGRATION_IN_PROGRESS"
                record["stage"] = stage
                _durable_write(self.state_path, record)
                self.operations.migrate(release)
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
                              stage="COMPLETE", completed_at=datetime.now(timezone.utc).isoformat())
                _durable_write(self.state_path, record)
                return record
            except Exception as exc:
                recovery = "NOT_REQUIRED"
                if stage == "MIGRATION_IN_PROGRESS":
                    recovery = "DATABASE_STATE_REQUIRES_OPERATOR_RECONCILIATION"
                elif mutation_started and previous:
                    try:
                        self.operations.recover(previous)
                        recovery = "PREVIOUS_APPLICATION_RELEASE_RESTORED"
                    except Exception:
                        recovery = "RECOVERY_REQUIRED"
                elif mutation_started:
                    recovery = "NO_PREVIOUS_RELEASE_OPERATOR_ACTION_REQUIRED"
                record.update(status="FAILED", stage=stage, failure_type=type(exc).__name__,
                              recovery=recovery,
                              last_successful_release=previous,
                              failed_at=datetime.now(timezone.utc).isoformat())
                _durable_write(self.state_path, record)
                raise DeploymentBlocked(f"deployment failed ({type(exc).__name__}); outcome recorded") from None


class DockerComposeOperations:
    """Host adapter. Commands capture output and only report command names on failure."""

    def __init__(self, inputs: DeploymentInputs, *, docker: str = "docker") -> None:
        self.inputs = inputs
        self.docker = docker
        self.release: dict | None = None
        self.policy: dict | None = None
        self.compose_env: dict[str, str] = {}

    def _compose(self, *args: str, env_file: Path | None = None,
                 check: bool = True) -> subprocess.CompletedProcess[str]:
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
            except Exception:
                temporary_env.unlink(missing_ok=True)
                raise
        command = [self.docker, "compose", "--project-name", self.inputs.project_name,
                   "--env-file", str(env_file), "-f", str(self.inputs.compose_root / "compose.yaml"),
                   "-f", str(self.inputs.compose_root / "compose.deploy.yaml"), *args]
        try:
            result = subprocess.run(command, cwd=self.inputs.compose_root, text=True,
                                    capture_output=True, check=False)
        except OSError as exc:
            raise DeploymentBlocked("Docker Compose is unavailable on the deployment host") from exc
        finally:
            if temporary_env is not None:
                temporary_env.unlink(missing_ok=True)
        if check and result.returncode:
            raise DeploymentBlocked(f"Docker Compose command failed ({args[0] if args else 'config'})")
        return result

    def preflight(self, release: dict) -> None:
        self.release = release
        if not self.inputs.compose_root.is_dir():
            raise DeploymentBlocked("deployment repository root is unavailable")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,62}", self.inputs.project_name):
            raise DeploymentBlocked("Compose project identity is invalid")
        for path in (self.inputs.api_env_file, self.inputs.manager_env_file,
                     self.inputs.postgres_env_file, self.inputs.migration_env_file):
            _read_env_file(path, secret=True)
        api_env = _read_env_file(self.inputs.api_env_file, secret=True)
        manager_env = _read_env_file(self.inputs.manager_env_file, secret=True)
        postgres_env = _read_env_file(self.inputs.postgres_env_file, secret=True)
        migration = _read_env_file(self.inputs.migration_env_file, secret=True)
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
        def database_user(values: dict[str, str]) -> str:
            try:
                parsed = urlsplit(values.get("GPU_MARKETPLACE_DATABASE_URL", ""))
            except ValueError:
                return ""
            if (parsed.scheme != "postgresql+psycopg" or not parsed.hostname
                    or not parsed.username or not parsed.password or not parsed.path.strip("/")):
                return ""
            return unquote(parsed.username)
        api_user = database_user(api_env)
        manager_user = database_user(manager_env)
        migration_user = database_user(migration)
        if api_user != "gpm_api_app" or manager_user != "gpm_manager_app":
            raise DeploymentBlocked("API and Manager must use their separately provisioned runtime roles")
        if not migration_user or migration_user in {api_user, manager_user}:
            raise DeploymentBlocked("migration identity must be separate from both runtime identities")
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
        sentinels = (
            "GPU_MARKETPLACE_API_DATABASE_URL", "GPU_MARKETPLACE_MANAGER_DATABASE_URL",
            "GPU_MARKETPLACE_JWT_SECRET", "GPU_MARKETPLACE_LISTING_CURSOR_SECRET",
            "GPU_MARKETPLACE_JOBS_CURSOR_SECRET", "POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB",
        )
        if any(self.compose_env.get(name) != "removed-by-deployment-override" for name in sentinels):
            raise DeploymentBlocked("base Compose secret interpolation must use inert override sentinels")
        policy = _read_protected_json(self.inputs.deployment_policy_file)
        evidence = _read_protected_json(self.inputs.backup_evidence_file)
        validate_policy(policy, evidence)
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
        result = self._compose("config", "--format", "json", check=False)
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
        platform_result = subprocess.run(
            [self.docker, "info", "--format", "{{.OSType}}/{{.Architecture}}"],
            capture_output=True, text=True, check=False,
        )
        host_platform = platform_result.stdout.strip().replace("x86_64", "amd64").replace("aarch64", "arm64")
        if platform_result.returncode or not host_platform.startswith("linux/"):
            raise DeploymentBlocked("deployment host platform could not be verified")
        if any(f"{item['os']}/{item['architecture']}" != host_platform for item in release["images"]):
            raise DeploymentBlocked("verified release image platform does not match the deployment host")
        volume = subprocess.run([self.docker, "volume", "inspect", self.inputs.postgres_volume],
                                capture_output=True, text=True, check=False)
        if volume.returncode:
            raise DeploymentBlocked("stable PostgreSQL volume must exist before deployment")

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
        result = subprocess.run(migration_args, cwd=self.inputs.compose_root,
                                capture_output=True, text=True, check=False)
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
        verified = subprocess.run(verify_args, cwd=self.inputs.compose_root,
                                  capture_output=True, text=True, check=False)
        if verified.returncode:
            raise DeploymentBlocked("database migration head does not match the verified release manifest")

    def update(self, release: dict) -> None:
        self._compose("up", "--detach", "--pull", "always", "--no-build")

    def readiness(self) -> None:
        policy = _read_protected_json(self.inputs.deployment_policy_file)
        limit = policy["readiness_timeout_seconds"]
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            result = self._compose("ps", "--format", "json", check=False)
            if result.returncode == 0:
                try:
                    services = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
                except json.JSONDecodeError:
                    services = []
                if _services_healthy(services):
                    return
            time.sleep(1)
        raise DeploymentBlocked("five-service readiness did not complete within the explicit policy budget")

    def recover(self, previous: dict) -> None:
        # Recovery is application-image rollback only. It never downgrades PostgreSQL or removes volumes.
        previous_images = {item["service"]: item["digest_reference"] for item in previous["images"]}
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
            self._compose("up", "--detach", "--pull", "always", "--no-build",
                          env_file=Path(name))
        finally:
            Path(name).unlink(missing_ok=True)


def main() -> int:
    try:
        if os.environ.get("GPM_DEPLOY_RUNNER_KIND") != "self-hosted":
            raise DeploymentBlocked("deployment must execute on the configured self-hosted host runner")
        inputs = DeploymentInputs.from_environment()
        state = DeploymentController(inputs, DockerComposeOperations(inputs)).run()
        print(f"PASS: deployment outcome recorded as {state['status']} for the tested release")
        return 0
    except Exception as exc:
        print(f"FAIL: deployment failed closed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
