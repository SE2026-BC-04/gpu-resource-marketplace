"""Run an isolated five-service smoke project and verify public boundaries."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import psycopg
from psycopg import sql


ROOT = Path(__file__).resolve().parents[1]
PROJECT = f"gpu-marketplace-smoke-{uuid.uuid4().hex}"
LOCAL_PROJECT = "gpu-resource-marketplace"
EXPECTED_SERVICES = {"frontend", "api", "manager", "simulator", "postgres"}


def compose(
    env_file: Path,
    project: str,
    *args: str,
    process_env: dict[str, str] | None = None,
    extra_overlays: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    child_env = os.environ.copy()
    # Docker Compose gives the caller's process environment precedence over --env-file.
    # Clear keys defined by the isolated smoke file so ambient CI/local secrets or port
    # overrides cannot leak into the smoke project. Explicit per-command overrides are
    # applied last (for example the disposable owner DSN used only by Alembic).
    for name in read_env_values(env_file):
        child_env.pop(name, None)
    child_env.setdefault("GPM_IMAGE_NAMESPACE", f"gpu-marketplace-smoke/{project}")
    child_env.setdefault("GPM_IMAGE_TAG", "local")
    if process_env:
        child_env.update(process_env)
    overlays = (
        *(() if project == LOCAL_PROJECT else ("compose.manager-test.yaml",)),
        *extra_overlays,
    )
    return subprocess.run(
        [
            "docker", "compose", "--env-file", str(env_file),
            "-p", project, "-f", "compose.yaml",
            *(argument for overlay in overlays for argument in ("-f", overlay)),
            *args,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        env=child_env,
    )


def parse_compose_ps_json_lines(output: str) -> list[dict[str, object]]:
    """Parse Compose's documented one-object-per-line JSON output."""
    try:
        rows = [json.loads(line) for line in output.splitlines() if line.strip()]
    except (ValueError, UnicodeError):
        raise RuntimeError("Compose ps returned invalid JSON Lines") from None
    if not rows or any(type(row) is not dict for row in rows):
        raise RuntimeError("Compose ps returned no service objects")
    return rows


def docker_resource_ids(project: str) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Return container, network and volume identities carrying a Compose project label."""
    resources: list[tuple[str, ...]] = []
    for resource, format_string in (
        ("ps -a", "{{.ID}}"),
        ("network ls", "{{.ID}}"),
        ("volume ls", "{{.Name}}"),
    ):
        command = ["docker", *resource.split(), "--filter", f"label=com.docker.compose.project={project}", "--format", format_string]
        result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=False)
        if result.returncode:
            raise RuntimeError(f"Could not inspect Docker {resource} for project {project}: {result.stderr.strip()}")
        resources.append(tuple(sorted(line.strip() for line in result.stdout.splitlines() if line.strip())))
    return resources[0], resources[1], resources[2]


def docker_image_refs() -> set[str]:
    result = subprocess.run(
        ["docker", "image", "ls", "--format", "{{.ID}} {{.Repository}}:{{.Tag}}"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("Could not inspect local Docker image references")
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def verify_standalone_manager(used_ports: set[int]) -> None:
    """Build the shared Backend image once, then start only Manager and its DB."""
    project = f"gpu-manager-smoke-{uuid.uuid4().hex}"
    image_namespace = f"gpu-marketplace-manager-smoke/{uuid.uuid4().hex}"
    image_tag = "local"
    backend_image = f"{image_namespace}/backend:{image_tag}"
    database_name = "gpu_marketplace_manager_smoke"
    owner_password = secrets.token_hex(24)
    api_password = secrets.token_hex(24)
    manager_password = secrets.token_hex(24)
    purge_password = secrets.token_hex(32)
    database_url = (
        f"postgresql+psycopg://gpu_marketplace:{owner_password}@postgres:5432/{database_name}"
    )
    manager_port = available_port(used_ports)
    frontend_port = available_port(used_ports)
    manager_env = make_smoke_env_file(
        {
            "FRONTEND_HOST_PORT": frontend_port,
            "API_HOST_PORT": available_port(used_ports),
            "POSTGRES_HOST_PORT": manager_port,
            "POSTGRES_DB": database_name,
            "POSTGRES_USER": "gpu_marketplace",
            "POSTGRES_PASSWORD": owner_password,
            "GPU_MARKETPLACE_API_DATABASE_URL": (
                f"postgresql+psycopg://gpm_api_app:{api_password}@postgres:5432/{database_name}"
            ),
            "GPU_MARKETPLACE_MANAGER_DATABASE_URL": (
                f"postgresql+psycopg://gpm_manager_app:{manager_password}@postgres:5432/{database_name}"
            ),
            "GPU_MARKETPLACE_PURGE_DATABASE_URL": (
                f"postgresql+psycopg://gpm_purge_app:{purge_password}@postgres:5432/{database_name}"
            ),
            "GPU_MARKETPLACE_JWT_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_PUBLIC_API_URL": "",
            "GPU_MARKETPLACE_CORS_ORIGINS": f'["http://localhost:{frontend_port}"]',
        }
    )
    manager_values = read_env_values(manager_env)
    manager_process_env = {
        "GPM_IMAGE_NAMESPACE": image_namespace,
        "GPM_IMAGE_TAG": image_tag,
        "GPM_PULL_POLICY": "build",
    }
    existing_images = docker_image_refs()
    if any(row.endswith(f" {backend_image}") for row in existing_images):
        manager_env.unlink(missing_ok=True)
        raise RuntimeError("Standalone Manager test image tag unexpectedly exists before build")

    try:
        require_compose_success(
            compose(manager_env, project, "build", "api", process_env=manager_process_env),
            "standalone Manager prerequisite Backend image build",
        )
        # The standalone slice still ends with only Manager and PostgreSQL.
        # Real Phase 2 readiness requires the accepted schema and restricted
        # runtime login, so disposable provisioning precedes Manager startup.
        require_compose_success(
            compose(manager_env, project, "up", "--detach", "--wait",
                "--wait-timeout", "120", "postgres", process_env=manager_process_env),
            "standalone disposable PostgreSQL startup",
        )
        require_compose_success(
            compose(manager_env, project, "run", "--rm", "--no-deps",
                "--env", "GPU_MARKETPLACE_MIGRATION_DATABASE_URL",
                "--env", "GPU_MARKETPLACE_API_DB_PASSWORD",
                "--env", "GPU_MARKETPLACE_MANAGER_DB_PASSWORD",
                "api", "python", "-m", "gpu_marketplace.common.db_roles",
                process_env={**manager_process_env,
                    "GPU_MARKETPLACE_MIGRATION_DATABASE_URL": database_url,
                    "GPU_MARKETPLACE_API_DB_PASSWORD": api_password,
                    "GPU_MARKETPLACE_MANAGER_DB_PASSWORD": manager_password}),
            "standalone disposable runtime-role bootstrap",
        )
        require_compose_success(
            compose(manager_env, project, "run", "--rm", "--no-deps",
                "--env", "GPU_MARKETPLACE_DATABASE_URL", "api", "python", "-m",
                "alembic", "upgrade", "head",
                process_env={**manager_process_env, "GPU_MARKETPLACE_DATABASE_URL": database_url}),
            "standalone disposable schema migrations",
        )
        provision_disposable_purge_login(manager_values, manager_port, purge_password)
        require_compose_success(
            compose(
                manager_env,
                project,
                "up",
                "--no-build",
                "--detach",
                "--wait",
                "--wait-timeout",
                "240",
                "manager",
                process_env=manager_process_env,
            ),
            "standalone Manager startup with its PostgreSQL dependency",
        )
        state_result = compose(
            manager_env, project, "ps", "--format", "json", process_env=manager_process_env
        )
        if state_result.returncode:
            raise RuntimeError("Could not inspect standalone Manager services")
        state = parse_services(state_result.stdout)
        observed = {
            str(service.get("Service") or str(service.get("Name", "")).removeprefix(f"{project}-"))
            for service in state
        }
        if observed != {"manager", "postgres"} or any(
            service.get("State") != "running" or service.get("Health") != "healthy"
            for service in state
        ):
            raise RuntimeError("Standalone Manager startup did not produce only healthy Manager and PostgreSQL services")
        verify_runtime_role(manager_env, "manager", "gpm_manager_app",
            project=project, process_env=manager_process_env)
        require_compose_success(
            compose(
                manager_env,
                project,
                "exec",
                "--no-TTY",
                "manager",
                "python",
                "-m",
                "gpu_marketplace.manager.healthcheck",
                process_env=manager_process_env,
            ),
            "standalone Manager database healthcheck",
        )
        print(
            "PASS: clean-namespace standalone Manager startup built the shared Backend image once "
            "and started only Manager plus PostgreSQL"
        )
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        detail = sanitize_diagnostics(str(exc), manager_values)
        raise RuntimeError(f"Standalone Manager startup verification failed: {detail}") from exc
    finally:
        cleanup = compose(
            manager_env,
            project,
            "down",
            "--volumes",
            "--remove-orphans",
            process_env=manager_process_env,
        )
        if cleanup.returncode:
            raise RuntimeError("Standalone Manager Compose project cleanup failed")
        if any(docker_resource_ids(project)):
            raise RuntimeError("Standalone Manager Compose project left resources behind")
        if any(row.endswith(f" {backend_image}") for row in docker_image_refs()):
            image_remove = subprocess.run(
                ["docker", "image", "rm", backend_image],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            if image_remove.returncode:
                raise RuntimeError("Standalone Manager test image cleanup failed")
        if any(row.endswith(f" {backend_image}") for row in docker_image_refs()):
            raise RuntimeError("Standalone Manager test image reference remains after cleanup")
        if not existing_images.issubset(docker_image_refs()):
            raise RuntimeError("Standalone Manager cleanup removed a pre-existing Docker image reference")
        manager_env.unlink(missing_ok=True)


def parse_services(raw: str) -> list[dict[str, object]]:
    raw = raw.strip()
    if not raw:
        return []
    if raw.startswith("["):
        return json.loads(raw)
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def available_port(used: set[int]) -> int:
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in used:
            used.add(port)
            return port


def make_smoke_env_file(values: dict[str, str | int]) -> Path:
    # This temporary test-only file never promotes a parameter or credential
    # into compose.yaml. The token is fresh and canonical for each project.
    values = {"GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN": secrets.token_urlsafe(32), **values}
    source = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name, value in values.items():
        pattern = re.compile(rf"(?m)^{re.escape(name)}=.*$")
        replacement = f"{name}={value}"
        source, replacements = pattern.subn(replacement, source)
        if replacements == 0:
            source = f"{source.rstrip()}\n{replacement}\n"

    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", prefix="gpu-marketplace-smoke-",
        suffix=".env", delete=False,
    ) as env_file:
        env_file.write(source)
        return Path(env_file.name)


def provision_disposable_purge_login(values: Mapping[str, str], port: int, password: str) -> None:
    """Create only the reserved purge login in this disposable migrated database."""
    try:
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname=values["POSTGRES_DB"],
            user=values["POSTGRES_USER"],
            password=values["POSTGRES_PASSWORD"],
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "CREATE ROLE {} WITH LOGIN INHERIT PASSWORD {} "
                        "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Identifier("gpm_purge_app"), sql.Literal(password))
                )
                cursor.execute(
                    sql.SQL("GRANT {} TO {}").format(
                        sql.Identifier("gpm_purge_rw"), sql.Identifier("gpm_purge_app")
                    )
                )
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname=values["POSTGRES_DB"],
            user="gpm_purge_app",
            password=password,
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, session_user")
                if cursor.fetchone() != ("gpm_purge_app", "gpm_purge_app"):
                    raise RuntimeError("disposable purge login identity mismatch")
    except Exception as exc:
        raise RuntimeError(f"Could not provision disposable purge login ({type(exc).__name__})") from None


def read_env_values(env_file: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
    return values


def sanitize_diagnostics(output: str, values: dict[str, str]) -> str:
    """Redact credential and connection-string values before logging or archiving output."""
    sensitive_names = ("PASSWORD", "SECRET", "TOKEN", "DATABASE_URL", "PRIVATE_KEY")
    candidates = list(values.items())
    candidates.extend(
        (name, value)
        for name, value in os.environ.items()
        if any(marker in name.upper() for marker in sensitive_names)
    )
    hidden = sorted(
        {
            value
            for name, value in candidates
            if len(value) >= 8 and any(marker in name.upper() for marker in sensitive_names)
        },
        key=len,
        reverse=True,
    )
    for value in hidden:
        output = output.replace(value, "[REDACTED]")
    return output


def smoke_cleanup_args(environment: Mapping[str, str]) -> tuple[str, ...]:
    """Remove isolated local tags; preserve explicit CI/custom image references."""
    args = ["down", "--volumes", "--remove-orphans"]
    if not environment.get("GPM_CI_ARTIFACT_DIR") and not environment.get("GPM_IMAGE_NAMESPACE"):
        args.extend(("--rmi", "all"))
    return tuple(args)


def collect_failure_diagnostics(env_file: Path, project: str) -> str:
    """Collect bounded Compose logs and persist only their sanitized form."""
    result = compose(env_file, project, "logs", "--no-color", "--tail", "200")
    raw = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    sanitized = sanitize_diagnostics(raw, read_env_values(env_file))
    artifact_directory = os.environ.get("GPM_CI_ARTIFACT_DIR")
    if artifact_directory:
        target_directory = Path(artifact_directory)
        target_directory.mkdir(parents=True, exist_ok=True)
        (target_directory / "compose-smoke.log").write_text(sanitized, encoding="utf-8")
    return sanitized


def check_http(url: str) -> bytes:
    last_error: OSError | None = None
    for _ in range(10):
        try:
            with urlopen(url, timeout=8) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP check failed for {url}: status {response.status}")
                return response.read()
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"Host HTTP check failed for {url}: {last_error}") from last_error


def http_response(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    request = Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urlopen(request, timeout=8) as response:
            response_headers = {name.lower(): value for name, value in response.headers.items()}
            return response.status, response_headers, response.read()
    except HTTPError as response:
        response_headers = {name.lower(): value for name, value in response.headers.items()}
        return response.code, response_headers, response.read()


def expect_http_status(
    url: str,
    expected: int,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[dict[str, str], bytes]:
    last_error: OSError | None = None
    for _ in range(20):
        try:
            status, response_headers, response_body = http_response(
                url, method=method, body=body, headers=headers
            )
            if status != expected:
                raise RuntimeError(f"HTTP check failed for {url}: expected {expected}, received {status}")
            return response_headers, response_body
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"HTTP check could not reach {url}: {type(last_error).__name__}")


_EXCEPTION_LINE = re.compile(r"^(?:[A-Za-z_][\w.]*\.)?[A-Za-z_]\w*(?:Error|Exception|Exit|Refused): .+$")
_SECRET_SHAPES = (
    re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S+"),  # a DSN or any URL
    re.compile(r"(?i)\b(?:password|passwd|secret|token|bearer|key)\b\s*[=:]\s*\S+"),
    re.compile(r"\bgpm_[a-z0-9_]*(?:_app|_login)\b"),  # runtime login names
    re.compile(r"[A-Za-z0-9+/_=-]{32,}"),  # long opaque values
)


def migration_failure_detail(stderr: str) -> str:
    """The last exception line of a failed migration, sanitized: class and message only, never the environment."""
    lines = [line.strip() for line in stderr.splitlines() if _EXCEPTION_LINE.match(line.strip())]
    if not lines:
        return ""
    detail = lines[-1]
    for shape in _SECRET_SHAPES:
        detail = shape.sub("<redacted>", detail)
    return detail[:600]


def require_compose_success(result: subprocess.CompletedProcess[str], action: str) -> None:
    if result.returncode:
        # Compose stderr may echo environment values; report the operation and exit code, and for a migration only the
        # sanitized final exception line (class and message).
        suffix = ""
        if "migration" in action:
            detail = migration_failure_detail(result.stderr or "")
            if detail:
                suffix = f": {detail}"
        raise RuntimeError(f"Smoke-only {action} failed (exit {result.returncode}){suffix}")


def verify_runtime_role(
    env_file: Path, service: str, expected_role: str, *, project: str = PROJECT,
    process_env: dict[str, str] | None = None,
) -> None:
    probe = (
        "import os; from sqlalchemy import create_engine, text; "
        "engine=create_engine(os.environ['GPU_MARKETPLACE_DATABASE_URL']); "
        "connection=engine.connect(); "
        "row=connection.execute(text(\"SELECT current_user, session_user, "
        "(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()), "
        "(SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls "
        " FROM pg_roles WHERE rolname=current_user), "
        "has_database_privilege(current_user,current_database(),'CREATE'), "
        "has_schema_privilege(current_user,'public','CREATE')\")).one(); "
        "connection.close(); engine.dispose(); "
        f"assert row[0] == '{expected_role}' and row[1] == '{expected_role}' and "
        "row[2] != row[0] and not any(row[3:]), 'runtime role privilege check failed'; "
        "print('runtime_role_ok')"
    )
    result = compose(env_file, project, "exec", "--no-TTY", service, "python", "-c", probe,
        process_env=process_env)
    if result.returncode or result.stdout.strip() != "runtime_role_ok":
        raise RuntimeError(f"{service} runtime database-role verification failed")


def verify_runtime_roles_from_host(port: int, env_file: Path) -> None:
    """Run the README's native-login verifier through the isolated loopback host port."""
    values = read_env_values(env_file)
    process_env = os.environ.copy()
    process_env.update(
        {
            "POSTGRES_DB": values["POSTGRES_DB"],
            "POSTGRES_HOST_PORT": str(port),
            "GPU_MARKETPLACE_API_DATABASE_URL": values["GPU_MARKETPLACE_API_DATABASE_URL"],
            "GPU_MARKETPLACE_MANAGER_DATABASE_URL": values["GPU_MARKETPLACE_MANAGER_DATABASE_URL"],
        }
    )
    result = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "verify_runtime_roles.py")],
        cwd=ROOT,
        env=process_env,
        text=True,
        capture_output=True,
        check=False,
    )
    expected = (
        "PASS: API native session_user and restricted privileges verified\n"
        "PASS: Manager native session_user and restricted privileges verified"
    )
    if result.returncode or result.stdout.strip() != expected:
        raise RuntimeError("Host native API/Manager runtime-role verification failed")


def create_restart_persistence_marker(port: int, env_file: Path) -> str:
    """Commit a synthetic Client row to the isolated smoke DB before Compose recreation."""
    values = read_env_values(env_file)
    login_name = f"restart-smoke-{uuid.uuid4().hex}"
    try:
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname=values["POSTGRES_DB"],
            user=values["POSTGRES_USER"],
            password=values["POSTGRES_PASSWORD"],
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO users (login_name, password_hash, status) "
                    "VALUES (%s, %s, 'ACTIVE') RETURNING id",
                    (login_name, "scrypt$compose-restart-smoke-marker"),
                )
                user_id = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO user_roles (user_id, role_code) VALUES (%s, 'CLIENT')",
                    (user_id,),
                )
    except Exception as exc:
        raise RuntimeError(f"Could not commit Compose restart marker ({type(exc).__name__})") from None
    return login_name


def verify_restart_persistence(port: int, env_file: Path, login_name: str) -> None:
    """Read the committed marker after Compose down/up without deleting the named volume."""
    values = read_env_values(env_file)
    try:
        with psycopg.connect(
            host="127.0.0.1",
            port=port,
            dbname=values["POSTGRES_DB"],
            user=values["POSTGRES_USER"],
            password=values["POSTGRES_PASSWORD"],
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM users AS u "
                    "JOIN user_roles AS ur ON ur.user_id = u.id "
                    "WHERE u.login_name = %s AND ur.role_code = 'CLIENT'",
                    (login_name,),
                )
                count = cursor.fetchone()[0]
    except Exception as exc:
        raise RuntimeError(f"Could not verify Compose restart marker ({type(exc).__name__})") from None
    if count != 1:
        raise RuntimeError("Committed smoke data was not preserved after Compose recreation")


def published_host_port(
    services: list[dict[str, object]], service_name: str, container_port: int, project: str
) -> int:
    service = next(
        (
            item for item in services
            if item.get("Service") == service_name
            or item.get("Name") == f"{project}-{service_name}-1"
        ),
        None,
    )
    if service is None:
        raise RuntimeError(f"Could not inspect running Compose service {service_name}: {services}")

    publishers = service.get("Publishers")
    if isinstance(publishers, list):
        for publisher in publishers:
            if not isinstance(publisher, dict) or int(publisher.get("TargetPort", -1)) != container_port:
                continue
            if publisher.get("URL") != "127.0.0.1":
                raise RuntimeError(f"{service_name} is not bound to loopback only: {publisher}")
            return int(publisher["PublishedPort"])

    # Retain compatibility with Compose versions that expose a Ports string instead
    # of the structured Publishers array in `ps --format json`.
    ports_text = str(service.get("Ports", ""))
    match = re.search(rf"127\.0\.0\.1:(\d+)->{container_port}/tcp", ports_text)
    if match:
        return int(match.group(1))
    raise RuntimeError(
        f"No loopback host mapping found for {service_name}:{container_port}; service state: {service}"
    )


def check_postgres_from_host(port: int, env_file: Path) -> None:
    config = read_env_values(env_file)
    last_error = "no connection attempt"
    for _ in range(20):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                pass
            with psycopg.connect(
                host="127.0.0.1",
                port=port,
                dbname=config["POSTGRES_DB"],
                user=config["POSTGRES_USER"],
                password=config["POSTGRES_PASSWORD"],
                connect_timeout=3,
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    if cursor.fetchone() != (1,):
                        raise RuntimeError("Host PostgreSQL SELECT 1 returned an unexpected result")
            return
        except (OSError, psycopg.OperationalError) as exc:
            # Do not include connection exception text, which can contain DSN details.
            last_error = type(exc).__name__
            time.sleep(0.5)
    raise RuntimeError(f"Host PostgreSQL SELECT 1 failed on the allocated loopback port ({last_error})")


def main() -> int:
    smoke_env: Path | None = None
    inspect_env: Path | None = None
    smoke_project_created = False
    local_resources_before: tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]] | None = None
    local_images_before: set[str] | None = None
    exit_code = 1
    try:
        # Inspect the normal local project first. It is never started, stopped, or cleaned here.
        # Compose validates required interpolation even for `ps`; this one-use key only
        # renders the existing project config and is never passed to a started service.
        inspect_env = make_smoke_env_file(
            {
                "GPU_MARKETPLACE_JWT_SECRET": secrets.token_hex(32),
                "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": secrets.token_hex(32),
                "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": secrets.token_hex(32),
            }
        )
        local = compose(inspect_env, LOCAL_PROJECT, "ps", "--all", "--format", "json")
        if local.returncode:
            raise RuntimeError(f"Could not inspect the existing local Compose stack: {local.stderr.strip()}")
        local_services = parse_services(local.stdout)
        local_resources_before = docker_resource_ids(LOCAL_PROJECT)
        local_images_before = docker_image_refs()
        running_local = [
            str(service.get("Service") or service.get("Name"))
            for service in local_services
            if service.get("State") == "running"
        ]
        if running_local:
            print(f"Existing local stack detected ({', '.join(running_local)}); smoke uses separate host ports.")
        else:
            print("No running default local stack detected before smoke startup.")

        # Reserve distinct loopback ports dynamically so the smoke stack cannot claim
        # the developer defaults 5173, 8000, or 5432.
        used_ports: set[int] = set()
        ports = {
            "FRONTEND_HOST_PORT": available_port(used_ports),
            "API_HOST_PORT": available_port(used_ports),
            "POSTGRES_HOST_PORT": available_port(used_ports),
        }
        print(f"Smoke host ports reserved: {ports}", flush=True)
        database_name = "gpu_marketplace_smoke"
        owner_password = secrets.token_hex(24)
        api_password = secrets.token_hex(24)
        manager_password = secrets.token_hex(24)
        purge_password = secrets.token_hex(32)
        owner_database_url = (
            f"postgresql+psycopg://gpu_marketplace:{owner_password}@postgres:5432/{database_name}"
        )
        api_database_url = f"postgresql+psycopg://gpm_api_app:{api_password}@postgres:5432/{database_name}"
        manager_database_url = (
            f"postgresql+psycopg://gpm_manager_app:{manager_password}@postgres:5432/{database_name}"
        )
        purge_database_url = (
            f"postgresql+psycopg://gpm_purge_app:{purge_password}@postgres:5432/{database_name}"
        )
        runtime_api_url = f"http://127.0.0.1:{ports['API_HOST_PORT']}"
        smoke_env = make_smoke_env_file(
            {
                **ports,
                "POSTGRES_DB": database_name,
                "POSTGRES_USER": "gpu_marketplace",
                "POSTGRES_PASSWORD": owner_password,
                "GPU_MARKETPLACE_API_DATABASE_URL": api_database_url,
                "GPU_MARKETPLACE_MANAGER_DATABASE_URL": manager_database_url,
                "GPU_MARKETPLACE_PURGE_DATABASE_URL": purge_database_url,
                "GPU_MARKETPLACE_JWT_SECRET": secrets.token_hex(32),
                "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": secrets.token_hex(32),
                "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": secrets.token_hex(32),
                "GPU_MARKETPLACE_CORS_ORIGINS": f'["http://localhost:{ports["FRONTEND_HOST_PORT"]}"]',
                "GPU_MARKETPLACE_PUBLIC_API_URL": runtime_api_url,
            }
        )

        rendered = compose(smoke_env, PROJECT, "config", "--format", "json")
        if rendered.returncode:
            raise RuntimeError(f"Compose config validation failed: {rendered.stderr.strip()}")
        rendered_config = json.loads(rendered.stdout)
        expected_api_url = f"http://localhost:{ports['API_HOST_PORT']}"
        configured_api_url = rendered_config["services"]["frontend"]["build"]["args"]["VITE_API_BASE_URL"]
        if configured_api_url != expected_api_url:
            raise RuntimeError(
                f"Frontend build-time API URL {configured_api_url!r} does not match API host port {expected_api_url!r}"
            )
        configured_runtime_api_url = rendered_config["services"]["frontend"]["environment"][
            "GPU_MARKETPLACE_PUBLIC_API_URL"
        ]
        if configured_runtime_api_url != runtime_api_url or runtime_api_url == expected_api_url:
            raise RuntimeError("Frontend runtime API URL override is missing or does not differ from its build-time URL")
        expected_origins = f'["http://localhost:{ports["FRONTEND_HOST_PORT"]}"]'
        configured_origins = rendered_config["services"]["api"]["environment"]["GPU_MARKETPLACE_CORS_ORIGINS"]
        if configured_origins != expected_origins:
            raise RuntimeError(
                f"API CORS origins {configured_origins!r} do not match isolated frontend origin {expected_origins!r}"
            )
        smoke_values = read_env_values(smoke_env)
        api_environment = rendered_config["services"]["api"]["environment"]
        if (
            api_environment["GPU_MARKETPLACE_LISTING_CURSOR_SECRET"]
            != smoke_values["GPU_MARKETPLACE_LISTING_CURSOR_SECRET"]
            or smoke_values["GPU_MARKETPLACE_LISTING_CURSOR_SECRET"]
            == smoke_values["GPU_MARKETPLACE_JWT_SECRET"]
        ):
            raise RuntimeError("API did not receive a separate Listing cursor secret")
        if (
            api_environment["GPU_MARKETPLACE_JOBS_CURSOR_SECRET"]
            != smoke_values["GPU_MARKETPLACE_JOBS_CURSOR_SECRET"]
            or smoke_values["GPU_MARKETPLACE_JOBS_CURSOR_SECRET"]
            in {
                smoke_values["GPU_MARKETPLACE_JWT_SECRET"],
                smoke_values["GPU_MARKETPLACE_LISTING_CURSOR_SECRET"],
            }
        ):
            raise RuntimeError("API did not receive a separate Jobs cursor secret")
        if (
            rendered_config["services"]["api"]["environment"]["GPU_MARKETPLACE_DATABASE_URL"]
            != smoke_values["GPU_MARKETPLACE_API_DATABASE_URL"]
        ):
            raise RuntimeError("API container did not receive its API-specific database URL")
        if (
            rendered_config["services"]["manager"]["environment"]["GPU_MARKETPLACE_DATABASE_URL"]
            != smoke_values["GPU_MARKETPLACE_MANAGER_DATABASE_URL"]
        ):
            raise RuntimeError("Manager container did not receive its Manager-specific database URL")
        for service_name, target, host_port in (
            ("frontend", 5173, ports["FRONTEND_HOST_PORT"]),
            ("api", 8000, ports["API_HOST_PORT"]),
            ("postgres", 5432, ports["POSTGRES_HOST_PORT"]),
        ):
            mappings = rendered_config["services"][service_name].get("ports", [])
            mapping = next((item for item in mappings if int(item["target"]) == target), None)
            if (
                mapping is None
                or int(mapping.get("published", -1)) != host_port
                or mapping.get("host_ip") != "127.0.0.1"
            ):
                raise RuntimeError(
                    f"Compose {service_name} port mapping is not the requested isolated loopback port: {mappings}"
                )

        # A UUID project name plus an all-resource emptiness check prevents cleanup
        # from targeting any pre-existing containers, networks, or named volumes.
        if any(docker_resource_ids(PROJECT)):
            raise RuntimeError(f"Refusing to reuse non-empty smoke project {PROJECT}")

        smoke_project_created = True
        require_compose_success(
            compose(smoke_env, PROJECT, "up", "--detach", "--wait", "--wait-timeout", "120", "postgres"),
            "PostgreSQL startup",
        )
        bootstrap_environment = {
            "GPU_MARKETPLACE_MIGRATION_DATABASE_URL": owner_database_url,
            "GPU_MARKETPLACE_API_DB_PASSWORD": api_password,
            "GPU_MARKETPLACE_MANAGER_DB_PASSWORD": manager_password,
        }
        require_compose_success(
            compose(
                smoke_env,
                PROJECT,
                "run",
                "--rm",
                "--no-deps",
                "--env",
                "GPU_MARKETPLACE_MIGRATION_DATABASE_URL",
                "--env",
                "GPU_MARKETPLACE_API_DB_PASSWORD",
                "--env",
                "GPU_MARKETPLACE_MANAGER_DB_PASSWORD",
                "api",
                "python",
                "-m",
                "gpu_marketplace.common.db_roles",
                process_env=bootstrap_environment,
            ),
            "disposable D1 role bootstrap",
        )

        # Bring up only the API before migrations. It must stay unready and return a
        # sanitized dependency error until the Auth tables exist.
        require_compose_success(
            compose(smoke_env, PROJECT, "up", "--build", "--detach", "api"),
            "API startup before schema provisioning",
        )
        api_url = f"http://127.0.0.1:{ports['API_HOST_PORT']}"
        _, unready_body = expect_http_status(f"{api_url}/health/ready", 503)
        unready = json.loads(unready_body)
        if unready != {
            "status": "not_ready",
            "components": {"database": "ok", "auth_schema": "unavailable"},
        }:
            raise RuntimeError(f"API readiness did not identify the missing Auth schema: {unready}")
        _, missing_schema_login = expect_http_status(
            f"{api_url}/api/v1/auth/login",
            503,
            method="POST",
            body=json.dumps({"login_name": "smoke-no-account", "password": "smoke-only-password"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        if json.loads(missing_schema_login).get("error", {}).get("code") != "DEPENDENCY_UNAVAILABLE":
            raise RuntimeError("Auth route did not fail closed while its schema was missing")

        require_compose_success(
            compose(
                smoke_env,
                PROJECT,
                "run",
                "--rm",
                "--no-deps",
                "--env",
                "GPU_MARKETPLACE_DATABASE_URL",
                "api",
                "python",
                "-m",
                "alembic",
                "upgrade",
                "head",
                process_env={"GPU_MARKETPLACE_DATABASE_URL": owner_database_url},
            ),
            "disposable schema migrations",
        )
        provision_disposable_purge_login(smoke_values, ports["POSTGRES_HOST_PORT"], purge_password)

        require_compose_success(
            compose(
                smoke_env,
                PROJECT,
                "build",
                "frontend",
                "simulator",
            ),
            "remaining application image builds",
        )
        require_compose_success(
            compose(
                smoke_env,
                PROJECT,
                "up",
                "--no-build",
                "--detach",
                "--wait",
                "--wait-timeout",
                "240",
            ),
            "five-service Compose startup after disposable migrations",
        )

        state_result = compose(smoke_env, PROJECT, "ps", "--format", "json")
        if state_result.returncode:
            raise RuntimeError(f"Could not read smoke service health: {state_result.stderr.strip()}")
        state = parse_services(state_result.stdout)
        observed = {
            str(service.get("Service") or str(service.get("Name", "")).removeprefix(f"{PROJECT}-"))
            for service in state
        }
        if observed != EXPECTED_SERVICES or any(
            service.get("State") != "running" or service.get("Health") != "healthy"
            for service in state
        ):
            raise RuntimeError(f"Compose services did not all become healthy: {state}")

        frontend_port = published_host_port(state, "frontend", 5173, PROJECT)
        api_port = published_host_port(state, "api", 8000, PROJECT)
        postgres_port = published_host_port(state, "postgres", 5432, PROJECT)
        if (
            frontend_port != ports["FRONTEND_HOST_PORT"]
            or api_port != ports["API_HOST_PORT"]
            or postgres_port != ports["POSTGRES_HOST_PORT"]
        ):
            raise RuntimeError(
                "Compose host-port mapping differs from the isolated build configuration: "
                f"frontend={frontend_port}, API={api_port}, PostgreSQL={postgres_port}, requested={ports}"
            )
        check_postgres_from_host(postgres_port, smoke_env)
        frontend_url = f"http://127.0.0.1:{frontend_port}"
        api_url = f"http://127.0.0.1:{api_port}"
        html = check_http(f"{frontend_url}/").decode("utf-8")
        if '<div id="root"></div>' not in html:
            raise RuntimeError("Frontend root did not serve the generated production index.html")
        runtime_headers, runtime_body = expect_http_status(
            f"{frontend_url}/runtime-config.js", 200
        )
        expected_runtime_body = (
            "window.__GPU_MARKETPLACE_CONFIG__ = Object.freeze({ apiBaseUrl: "
            + json.dumps(runtime_api_url)
            + " });\n"
        ).encode("utf-8")
        if runtime_body != expected_runtime_body or runtime_headers.get("cache-control") != "no-store":
            raise RuntimeError("Frontend runtime config did not return the configured no-store API URL")

        # A client-side path must return the same built shell; fetch the referenced
        # bundle too so this cannot pass with a Vite error page or empty placeholder.
        spa_html = check_http(f"{frontend_url}/smoke/spa-route").decode("utf-8")
        if spa_html != html:
            raise RuntimeError("Frontend SPA route did not fall back to the production index.html")
        scripts = re.findall(r'<script[^>]+src="([^"]+\.js)"', html)
        bundle_path = next((path for path in scripts if path != "/runtime-config.js"), None)
        if bundle_path is None:
            raise RuntimeError("Production index.html does not reference a built JavaScript asset")
        if bundle_path.startswith("/"):
            bundle_url = f"{frontend_url}{bundle_path}"
        else:
            bundle_url = f"{frontend_url}/{bundle_path}"
        bundle = check_http(bundle_url).decode("utf-8")
        if "GPU Resource Marketplace" not in bundle:
            raise RuntimeError("Frontend JavaScript response does not contain the production UI bundle")

        api = json.loads(check_http(f"{api_url}/health/live"))
        if api != {"status": "ok"}:
            raise RuntimeError(f"Backend API returned unexpected liveness response: {api}")
        readiness = json.loads(check_http(f"{api_url}/health/ready"))
        if readiness != {"status": "ready", "components": {"database": "ok"}}:
            raise RuntimeError(f"Backend API database readiness returned an unexpected response: {readiness}")

        origin = f"http://localhost:{ports['FRONTEND_HOST_PORT']}"
        auth_headers, auth_body = expect_http_status(
            f"{api_url}/api/v1/auth/login",
            401,
            method="POST",
            body=json.dumps({"login_name": "smoke-no-account", "password": "smoke-only-password"}).encode(),
            headers={"Content-Type": "application/json", "Origin": origin},
        )
        if json.loads(auth_body).get("error", {}).get("code") != "INVALID_CREDENTIALS":
            raise RuntimeError("Mounted Auth router did not return the generic invalid-credentials response")
        if auth_headers.get("access-control-allow-origin") != origin:
            raise RuntimeError("Mounted Auth route did not return the configured CORS origin")

        verify_runtime_role(smoke_env, "api", "gpm_api_app")
        verify_runtime_role(smoke_env, "manager", "gpm_manager_app")
        verify_runtime_roles_from_host(postgres_port, smoke_env)

        manager_db = compose(
            smoke_env, PROJECT, "exec", "--no-TTY", "manager",
            "python", "-m", "gpu_marketplace.manager.healthcheck",
        )
        if manager_db.returncode:
            raise RuntimeError(f"Manager PostgreSQL readiness check failed: {manager_db.stderr.strip()}")

        run_result = compose(
            smoke_env, PROJECT, "exec", "--no-TTY", "simulator", "python", "-c",
            "import urllib.request; urllib.request.urlopen('http://api:8000/health/live', timeout=3)",
        )
        if run_result.returncode:
            raise RuntimeError(f"Simulator-to-API network check failed: {run_result.stderr.strip()}")

        probe = compose(
            smoke_env, PROJECT, "exec", "--no-TTY", "simulator", "python", "-c",
            "import socket\ntry:\n s=socket.create_connection(('postgres',5432),timeout=2)\nexcept OSError:\n print('db_network_isolated')\nelse:\n s.close()\n raise SystemExit('Simulator reached PostgreSQL')",
        )
        if probe.returncode or "db_network_isolated" not in probe.stdout:
            raise RuntimeError(f"Simulator database-isolation check failed: {probe.stderr.strip()}")

        restart_marker = create_restart_persistence_marker(postgres_port, smoke_env)
        require_compose_success(
            compose(smoke_env, PROJECT, "down", "--remove-orphans"),
            "smoke stack shutdown before persistence verification",
        )
        require_compose_success(
            compose(
                smoke_env,
                PROJECT,
                "up",
                "--no-build",
                "--detach",
                "--wait",
                "--wait-timeout",
                "240",
            ),
            "smoke stack recreation with its existing PostgreSQL volume",
        )
        restarted_state_result = compose(smoke_env, PROJECT, "ps", "--format", "json")
        if restarted_state_result.returncode:
            raise RuntimeError("Could not read service health after Compose recreation")
        restarted_state = parse_services(restarted_state_result.stdout)
        restarted_services = {
            str(service.get("Service") or str(service.get("Name", "")).removeprefix(f"{PROJECT}-"))
            for service in restarted_state
        }
        if restarted_services != EXPECTED_SERVICES or any(
            service.get("State") != "running" or service.get("Health") != "healthy"
            for service in restarted_state
        ):
            raise RuntimeError("Compose services did not become healthy after recreation")
        verify_runtime_role(smoke_env, "api", "gpm_api_app")
        verify_runtime_role(smoke_env, "manager", "gpm_manager_app")
        verify_runtime_roles_from_host(postgres_port, smoke_env)
        check_postgres_from_host(postgres_port, smoke_env)
        verify_restart_persistence(postgres_port, smoke_env, restart_marker)
        if json.loads(check_http(f"{api_url}/health/live")) != {"status": "ok"}:
            raise RuntimeError("Backend API was not available after Compose recreation")

        verify_standalone_manager(set(ports.values()))

        print("PASS: exactly five Compose services are running and healthy")
        print("PASS: host can fetch the production frontend index and built JavaScript bundle")
        print("PASS: frontend SPA route falls back to the production index")
        print(f"PASS: frontend image build received API host URL {expected_api_url}")
        print(f"PASS: frontend runtime config overrides the build URL with {runtime_api_url} and disables caching")
        print("PASS: standalone Manager builds the shared Backend image once and starts with PostgreSQL only")
        print(f"PASS: host TCP and PostgreSQL SELECT 1 via loopback port {postgres_port}")
        print("PASS: API /health/ready and Manager healthcheck can query PostgreSQL")
        print("PASS: fresh Compose API remains unready and Auth fails closed before schema provisioning")
        print("PASS: disposable migrations enable the mounted Auth route with the approved generic 401")
        print("PASS: API and Manager connect as gpm_api_app and gpm_manager_app without CREATE privileges")
        print("PASS: host verifies native API/Manager session_user values through the loopback PostgreSQL port")
        print("PASS: host can access Backend API /health/live")
        print("PASS: Simulator can reach API but cannot resolve/connect to PostgreSQL")
        print("PASS: native API/Manager session_user values remain restricted after restart")
        print("PASS: committed Client data survives Compose down/up with its PostgreSQL volume")
        exit_code = 0
    except (OSError, subprocess.SubprocessError, RuntimeError, json.JSONDecodeError) as exc:
        detail = str(exc)
        diagnostic_env = smoke_env or inspect_env
        if diagnostic_env is not None:
            try:
                detail = sanitize_diagnostics(detail, read_env_values(diagnostic_env))
            except OSError:
                detail = type(exc).__name__
        print(f"FAIL: {detail}", file=sys.stderr)
        if smoke_project_created and smoke_env is not None:
            try:
                print("Sanitized Compose diagnostics (last 200 lines per service):", file=sys.stderr)
                print(collect_failure_diagnostics(smoke_env, PROJECT), file=sys.stderr)
            except (OSError, RuntimeError, subprocess.SubprocessError) as diagnostic_error:
                print(
                    f"Could not collect Compose diagnostics ({type(diagnostic_error).__name__})",
                    file=sys.stderr,
                )
    finally:
        if smoke_project_created and smoke_env is not None:
            try:
                # Local smoke images use a unique project-scoped namespace. Remove only
                # those tags locally; CI keeps the exact tested images for its archive.
                cleanup = compose(smoke_env, PROJECT, *smoke_cleanup_args(os.environ))
                if cleanup.returncode:
                    print(f"Smoke-project cleanup failed: {cleanup.stderr.strip()}", file=sys.stderr)
                    exit_code = 1
                elif not any(docker_resource_ids(PROJECT)):
                    print("PASS: cleanup removed only smoke-project containers, networks and volumes")
                else:
                    print("FAIL: smoke-project Docker resources remain after cleanup", file=sys.stderr)
                    exit_code = 1
                if "--rmi" in smoke_cleanup_args(os.environ):
                    smoke_image_prefix = f"gpu-marketplace-smoke/{PROJECT}/"
                    if any(
                        row.split(" ", 1)[1].startswith(smoke_image_prefix)
                        for row in docker_image_refs()
                        if " " in row
                    ):
                        print("FAIL: project-scoped smoke images remain after cleanup", file=sys.stderr)
                        exit_code = 1
                    else:
                        print("PASS: cleanup removed only this smoke project's image tags")
            except OSError as exc:
                print(f"Smoke-project cleanup unavailable: {exc}", file=sys.stderr)
                exit_code = 1
            except RuntimeError as exc:
                print(f"Smoke-project cleanup verification failed: {exc}", file=sys.stderr)
                exit_code = 1
            if local_resources_before is not None:
                try:
                    local_resources_after = docker_resource_ids(LOCAL_PROJECT)
                    if local_resources_after != local_resources_before:
                        print("FAIL: smoke cleanup changed local-stack Docker resources", file=sys.stderr)
                        exit_code = 1
                    else:
                        print("PASS: local-stack containers, networks and volumes are unchanged")
                except (OSError, RuntimeError) as exc:
                    print(f"Local-stack cleanup verification failed: {exc}", file=sys.stderr)
                    exit_code = 1
            if local_images_before is not None:
                try:
                    local_images_after = docker_image_refs()
                    if not local_images_before.issubset(local_images_after):
                        print("FAIL: smoke cleanup removed a pre-existing Docker image reference", file=sys.stderr)
                        exit_code = 1
                    else:
                        print("PASS: smoke cleanup preserved every pre-existing Docker image reference")
                except (OSError, RuntimeError) as exc:
                    print(f"Docker image cleanup verification failed: {exc}", file=sys.stderr)
                    exit_code = 1
        if smoke_env is not None:
            try:
                smoke_env.unlink(missing_ok=True)
            except OSError as exc:
                print(f"Could not remove temporary smoke env file: {exc}", file=sys.stderr)
        if inspect_env is not None:
            try:
                inspect_env.unlink(missing_ok=True)
            except OSError as exc:
                print(f"Could not remove temporary Compose inspection env file: {exc}", file=sys.stderr)

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
