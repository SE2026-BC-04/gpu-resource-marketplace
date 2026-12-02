"""Render and validate deployment Compose without displaying expanded secrets."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.cd.compose_contract import (
    validate_effective_compose,
    validate_public_api_origin,
)


class _ComposeContractMismatch(ValueError):
    """A safe validator diagnostic that contains no rendered env values."""


def _write(path: Path, body: str, *, secret: bool = False) -> None:
    path.write_text(body, encoding="utf-8")
    if secret and os.name == "posix":
        path.chmod(0o600)


def validate_with_compose(root: Path, docker: str = "docker") -> None:
    origin = "https://market.example"
    refs = {
        "frontend": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-frontend@sha256:" + "a" * 64,
        "backend": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-backend@sha256:" + "b" * 64,
        "simulator": "ghcr.io/se2026-bc-04/gpu-resource-marketplace-simulator@sha256:" + "c" * 64,
    }
    with tempfile.TemporaryDirectory(prefix="gpm-deploy-compose-") as temporary:
        temp = Path(temporary)
        api_file, manager_file, postgres_file, migration_file = (
            temp / name for name in ("api.env", "manager.env", "postgres.env", "migration.env")
        )
        _write(api_file, "GPU_MARKETPLACE_DATABASE_URL=postgresql+psycopg://api:fake@db/app\nGPU_MARKETPLACE_JWT_SECRET=" + "x" * 32 + "\n", secret=True)
        _write(manager_file, "GPU_MARKETPLACE_DATABASE_URL=postgresql+psycopg://manager:fake@db/app\n", secret=True)
        _write(postgres_file, "POSTGRES_DB=market\nPOSTGRES_USER=owner\nPOSTGRES_PASSWORD=fake-test-only\n", secret=True)
        _write(migration_file, "GPU_MARKETPLACE_DATABASE_URL=postgresql+psycopg://migration:fake@db/app\n", secret=True)
        env_file = temp / "compose.env"
        values = {
            # Base Compose has required interpolation markers; these inert sentinels are removed
            # by the production override and are never assigned to a container.
            "GPU_MARKETPLACE_API_DATABASE_URL": "removed-by-deployment-override",
            "GPU_MARKETPLACE_MANAGER_DATABASE_URL": "removed-by-deployment-override",
            "GPU_MARKETPLACE_JWT_SECRET": "removed-by-deployment-override",
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": "removed-by-deployment-override",
            "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": "removed-by-deployment-override",
            "POSTGRES_PASSWORD": "removed-by-deployment-override",
            "POSTGRES_DB": "removed-by-deployment-override",
            "POSTGRES_USER": "removed-by-deployment-override",
            "GPM_IMAGE_NAMESPACE": "gpu-resource-marketplace",
            "GPM_IMAGE_TAG": "local",
            "GPM_PULL_POLICY": "build",
            "GPU_MARKETPLACE_PUBLIC_API_URL": origin,
            "GPM_DEPLOY_COMPOSE_PROJECT": "gpm-production",
            "GPM_DEPLOY_POSTGRES_VOLUME": "gpm-production-postgres-data",
            "GPM_DEPLOY_FRONTEND_IMAGE": refs["frontend"],
            "GPM_DEPLOY_BACKEND_IMAGE": refs["backend"],
            "GPM_DEPLOY_SIMULATOR_IMAGE": refs["simulator"],
            "GPM_DEPLOY_API_ENV_FILE": str(api_file),
            "GPM_DEPLOY_MANAGER_ENV_FILE": str(manager_file),
            "GPM_DEPLOY_POSTGRES_ENV_FILE": str(postgres_file),
            "GPM_DEPLOY_FRONTEND_PORT": "25173",
            "GPM_DEPLOY_API_PORT": "28000",
            "GPM_DEPLOY_FRONTEND_CPU_LIMIT": "0.5",
            "GPM_DEPLOY_FRONTEND_MEMORY_LIMIT": "512M",
            "GPM_DEPLOY_API_CPU_LIMIT": "1",
            "GPM_DEPLOY_API_MEMORY_LIMIT": "1G",
            "GPM_DEPLOY_MANAGER_CPU_LIMIT": "0.5",
            "GPM_DEPLOY_MANAGER_MEMORY_LIMIT": "512M",
            "GPM_DEPLOY_SIMULATOR_CPU_LIMIT": "0.5",
            "GPM_DEPLOY_SIMULATOR_MEMORY_LIMIT": "512M",
            "GPM_DEPLOY_POSTGRES_CPU_LIMIT": "1",
            "GPM_DEPLOY_POSTGRES_MEMORY_LIMIT": "1G",
            "GPM_DEPLOY_LOG_MAX_SIZE": "10m",
            "GPM_DEPLOY_LOG_MAX_FILES": "3",
        }
        _write(env_file, "".join(f"{key}={value}\n" for key, value in values.items()))
        command = [
            docker, "compose", "--env-file", str(env_file), "-f", str(root / "compose.yaml"),
            "-f", str(root / "compose.deploy.yaml"), "config", "--no-env-resolution", "--format", "json",
        ]
        result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)
        if result.returncode:
            # Compose output may include resolved environment values; intentionally do not echo it.
            raise RuntimeError("Docker Compose could not render the deployment configuration")
        try:
            config = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise RuntimeError("Docker Compose returned invalid JSON") from None
        expected_limits = {
            "frontend": {"cpus": values["GPM_DEPLOY_FRONTEND_CPU_LIMIT"], "memory": values["GPM_DEPLOY_FRONTEND_MEMORY_LIMIT"]},
            "api": {"cpus": values["GPM_DEPLOY_API_CPU_LIMIT"], "memory": values["GPM_DEPLOY_API_MEMORY_LIMIT"]},
            "manager": {"cpus": values["GPM_DEPLOY_MANAGER_CPU_LIMIT"], "memory": values["GPM_DEPLOY_MANAGER_MEMORY_LIMIT"]},
            "simulator": {"cpus": values["GPM_DEPLOY_SIMULATOR_CPU_LIMIT"], "memory": values["GPM_DEPLOY_SIMULATOR_MEMORY_LIMIT"]},
            "postgres": {"cpus": values["GPM_DEPLOY_POSTGRES_CPU_LIMIT"], "memory": values["GPM_DEPLOY_POSTGRES_MEMORY_LIMIT"]},
        }
        try:
            validate_effective_compose(
                config, backend_ref=refs["backend"], frontend_ref=refs["frontend"],
                simulator_ref=refs["simulator"], volume_name=values["GPM_DEPLOY_POSTGRES_VOLUME"],
                public_api_origin=validate_public_api_origin(origin),
                resource_limits=expected_limits,
                logging_policy={"max-size": values["GPM_DEPLOY_LOG_MAX_SIZE"],
                                "max-file": values["GPM_DEPLOY_LOG_MAX_FILES"]},
            )
            for service in ("frontend", "api", "manager", "simulator", "postgres"):
                if not config["services"][service].get("deploy", {}).get("resources", {}).get("limits"):
                    raise ValueError(f"{service} has no explicitly configured measured resource limits")
            for service in ("api", "manager", "postgres"):
                if config["services"][service].get("env_file") is None:
                    raise ValueError(f"{service} does not use its scoped host environment file")
            api_env = config["services"]["api"].get("environment") or {}
            if any("SECRET" in key or "DATABASE_URL" in key for key in api_env):
                raise ValueError("API secrets or DSN bypass the scoped environment file")
            if config["services"]["postgres"].get("ports"):
                raise ValueError("PostgreSQL host port is present in the effective configuration")
        except ValueError as exc:
            # These messages come only from fixed contract rules; do not print Compose output.
            raise _ComposeContractMismatch(str(exc)) from None
        except (KeyError, TypeError):
            raise _ComposeContractMismatch("effective Compose output is missing required fields") from None


def main() -> int:
    try:
        validate_with_compose(Path(__file__).resolve().parents[2])
        print("PASS: effective deployment Compose preserves five services, verified digests, scoped env files, stable volume, and network boundaries")
        return 0
    except _ComposeContractMismatch as exc:
        print(f"FAIL: deployment Compose contract mismatch ({exc})", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - avoid printing expanded Compose or env-file diagnostics.
        print(f"FAIL: deployment Compose validation failed ({type(exc).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
