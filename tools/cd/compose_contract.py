"""Fail-closed validators shared by CI and the host deployment controller."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

SERVICES = ("frontend", "api", "manager", "simulator", "postgres")
IMAGE_SERVICES = ("frontend", "backend", "simulator")
_DIGEST_REF = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
_MEMORY_LIMIT = re.compile(r"^([0-9]+(?:\.[0-9]+)?)\s*([bBkKmMgGtTpPeE]?)$")
_SCOPED_ENV_FILES = {
    "api": "GPM_DEPLOY_API_ENV_FILE",
    "manager": "GPM_DEPLOY_MANAGER_ENV_FILE",
    "postgres": "GPM_DEPLOY_POSTGRES_ENV_FILE",
}


class _ComposeOverrideLoader(yaml.SafeLoader):
    """Safely read Compose override tags for source-level scope validation."""


def _construct_compose_tag(loader: _ComposeOverrideLoader, node: object) -> object:
    if isinstance(node, ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, SequenceNode):
        return loader.construct_sequence(node, deep=True)
    if isinstance(node, MappingNode):
        return loader.construct_mapping(node, deep=True)
    raise ValueError("unsupported Compose override tag node")


_ComposeOverrideLoader.add_constructor("!override", _construct_compose_tag)
_ComposeOverrideLoader.add_constructor("!reset", _construct_compose_tag)


def validate_deployment_env_file_scope(path: Path) -> None:
    """Ensure the override assigns each protected host env file only to its service."""
    try:
        config = yaml.load(path.read_text(encoding="utf-8"), Loader=_ComposeOverrideLoader)
    except (OSError, yaml.YAMLError):
        raise ValueError("deployment Compose env-file scope cannot be parsed") from None
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        raise TypeError("deployment Compose env-file scope is missing")
    for service, variable in _SCOPED_ENV_FILES.items():
        service_config = services.get(service)
        if not isinstance(service_config, dict):
            raise TypeError(f"{service} service configuration is missing")
        env_files = service_config.get("env_file")
        expected_prefix = f"${{{variable}:?"
        if (not isinstance(env_files, list) or len(env_files) != 1
                or not isinstance(env_files[0], str)
                or not env_files[0].startswith(expected_prefix)
                or not env_files[0].endswith("}")):
            raise ValueError(f"{service} must use its dedicated protected host environment file")


def _cpu_limit_cores(value: object) -> Decimal | None:
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() and parsed > 0 else None


def _memory_limit_bytes(value: object) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value) if value > 0 else None
    match = _MEMORY_LIMIT.fullmatch(str(value))
    if match is None:
        return None
    try:
        quantity = Decimal(match.group(1))
    except InvalidOperation:
        return None
    unit = match.group(2).lower()
    multiplier = Decimal(1024) ** ("bkmgtpe".index(unit) if unit else 0)
    result = quantity * multiplier
    if not result.is_finite() or result <= 0 or result != result.to_integral_value():
        return None
    return result


def validate_public_api_origin(value: str) -> str:
    """Accept an HTTPS origin only; Frontend code adds /api/v1 itself."""
    if (not isinstance(value, str) or not value or value != value.strip()
            or "\\" in value or any(character.isspace() for character in value)):
        raise ValueError("public API URL must be a non-empty HTTPS origin")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("public API URL authority is invalid") from exc
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or parsed.netloc.endswith(":")
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("public API URL must be an HTTPS origin without credentials or path")
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    authority = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{authority}"


def validate_effective_compose(config: dict, *, backend_ref: str, frontend_ref: str,
                               simulator_ref: str, volume_name: str,
                               public_api_origin: str,
                               resource_limits: dict[str, dict[str, str]] | None = None,
                               logging_policy: dict[str, str] | None = None) -> None:
    services = config.get("services")
    if not isinstance(services, dict) or set(services) != set(SERVICES):
        raise ValueError("effective deployment Compose must contain exactly the five accepted services")
    expected_refs = {
        "frontend": frontend_ref,
        "api": backend_ref,
        "manager": backend_ref,
        "simulator": simulator_ref,
    }
    for name, reference in expected_refs.items():
        if not _DIGEST_REF.fullmatch(reference):
            raise ValueError(f"{name} image must use a full registry digest")
        service = services[name]
        if service.get("image") != reference or service.get("build") is not None:
            raise ValueError(f"{name} must use only its verified digest image")
    postgres = services["postgres"]
    if not _DIGEST_REF.fullmatch(str(postgres.get("image", ""))) or postgres.get("build") is not None:
        raise ValueError("PostgreSQL must retain its pinned digest image without a build")
    for name in SERVICES:
        service = services[name]
        limits = (service.get("deploy") or {}).get("resources", {}).get("limits") or {}
        if not limits.get("cpus") or not limits.get("memory"):
            raise ValueError(f"{name} must have measured CPU and memory limits")
        if resource_limits is not None:
            expected = resource_limits[name]
            mismatched_fields = []
            if set(limits) != set(expected):
                mismatched_fields.append("shape")
            actual_cpu = _cpu_limit_cores(limits.get("cpus"))
            expected_cpu = _cpu_limit_cores(expected.get("cpus"))
            if actual_cpu is None or expected_cpu is None or actual_cpu != expected_cpu:
                mismatched_fields.append("cpus")
            actual_memory = _memory_limit_bytes(limits.get("memory"))
            expected_memory = _memory_limit_bytes(expected.get("memory"))
            if actual_memory is None or expected_memory is None or actual_memory != expected_memory:
                mismatched_fields.append("memory")
            if mismatched_fields:
                fields = ", ".join(sorted(mismatched_fields))
                raise ValueError(
                    f"{name} resource limit fields do not match the expected Compose contract: {fields}"
                )
        logging = service.get("logging") or {}
        options = logging.get("options") or {}
        if (logging.get("driver") != "local" or not options.get("max-size")
                or not options.get("max-file")):
            raise ValueError(f"{name} must use explicit bounded log rotation")
        if logging_policy is not None and options != logging_policy:
            raise ValueError(f"{name} log settings do not match the approved host policy")
    if services["api"].get("image") != services["manager"].get("image"):
        raise ValueError("API and Manager must use the same Backend digest")
    for name in ("api", "manager", "postgres"):
        environment = services[name].get("environment") or {}
        if environment not in ({}, {"GPM_DEPLOY_ENV_SCOPE": "protected-file"}):
            raise ValueError(f"{name} must use only its protected environment file")
    if services["postgres"].get("ports"):
        raise ValueError("PostgreSQL must not publish a host port in deployment Compose")
    networks = services["simulator"].get("networks") or {}
    if "database" in networks:
        raise ValueError("Simulator must remain isolated from the PostgreSQL network")
    simulator_env = services["simulator"].get("environment") or {}
    if any("DATABASE_URL" in key or "DB_PASSWORD" in key for key in simulator_env):
        raise ValueError("Simulator must not receive database credentials")
    configured_networks = config.get("networks") or {}
    if (configured_networks.get("database") or {}).get("internal") is not True:
        raise ValueError("deployment database network must remain internal")
    if "database" not in (services["api"].get("networks") or {}) or "database" not in (services["manager"].get("networks") or {}):
        raise ValueError("API and Manager must retain their approved PostgreSQL network access")
    if "database" not in (services["postgres"].get("networks") or {}):
        raise ValueError("PostgreSQL must remain on its private database network")
    volume = (config.get("volumes") or {}).get("postgres-data")
    if not isinstance(volume, dict) or volume.get("name") != volume_name:
        raise ValueError("deployment must preserve the configured PostgreSQL volume identity")
    environment = services["frontend"].get("environment") or {}
    if environment.get("GPU_MARKETPLACE_PUBLIC_API_URL") != validate_public_api_origin(public_api_origin):
        raise ValueError("Frontend runtime API origin does not match the validated HTTPS origin")
