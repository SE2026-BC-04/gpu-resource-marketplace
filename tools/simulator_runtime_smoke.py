"""Run one real disposable Manager -> Simulator -> API -> Finalization flow."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from uuid import UUID, uuid4
from urllib.parse import quote

import psycopg
from psycopg import sql
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from compose_smoke import (
    available_port,
    compose,
    docker_resource_ids,
    expect_http_status,
    http_response,
    make_smoke_env_file,
    parse_compose_ps_json_lines,
    provision_disposable_purge_login,
    read_env_values,
    require_compose_success,
    sanitize_diagnostics,
)
from gpu_marketplace.identity.passwords import ScryptPasswordHasher
from gpu_marketplace.jobs.models import JobStatus
from gpu_marketplace.jobs.reputation_policy import classify_verified_values
from gpu_marketplace.result_verification.verifier_v1 import key_registration_message_v1


ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ("compose.simulator-e2e-test.yaml",)
SERVICES = {"api", "manager", "simulator", "postgres"}
FRONTEND = ROOT / "frontend"
_T16_JOB_STATUS_CODES = frozenset(status.value for status in JobStatus)
_T16_ACCEPTED_TERMINAL_JOB_STATUS_CODES = frozenset(
    {JobStatus.COMPLETED.value, JobStatus.FAILED.value}
)


def _connect_owner(values: dict[str, str], port: int):
    return psycopg.connect(
        host="127.0.0.1",
        port=port,
        dbname=values["POSTGRES_DB"],
        user=values["POSTGRES_USER"],
        password=values["POSTGRES_PASSWORD"],
        connect_timeout=5,
    )


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _seed_accounts(
    values: dict[str, str], port: int
) -> tuple[str, str, str, str, str, str]:
    worker_user_id, worker_id, client_user_id = (str(uuid4()) for _ in range(3))
    suffix = uuid4().hex
    worker_login = f"smoke-worker-{suffix}"
    client_login = f"smoke-client-{suffix}"
    password = secrets.token_urlsafe(30)
    password_hash = ScryptPasswordHasher().hash_password(password)
    with _connect_owner(values, port) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (id, login_name, password_hash, status) "
                "VALUES (%s, %s, %s, 'ACTIVE')",
                (worker_user_id, worker_login, password_hash),
            )
            cursor.execute(
                "INSERT INTO user_roles (user_id, role_code) VALUES (%s, 'WORKER')",
                (worker_user_id,),
            )
            cursor.execute(
                "INSERT INTO workers (id, user_id, display_name) VALUES (%s, %s, %s)",
                (worker_id, worker_user_id, "Disposable E2E Worker"),
            )
            cursor.execute(
                "INSERT INTO users (id, login_name, password_hash, status) "
                "VALUES (%s, %s, %s, 'ACTIVE')",
                (client_user_id, client_login, password_hash),
            )
            cursor.execute(
                "INSERT INTO user_roles (user_id, role_code) VALUES (%s, 'CLIENT')",
                (client_user_id,),
            )
    return worker_id, worker_user_id, client_user_id, worker_login, client_login, password


def _make_registration_material(
    directory: Path, worker_id: str
) -> tuple[Path, bytes, bytes, str]:
    private_key = Ed25519PrivateKey.generate()
    seed = private_key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    key_id = str(uuid4())
    registration = {
        "worker_id": worker_id,
        "key_id": key_id,
        "public_key": _base64url(public_key),
        "self_check_signature": _base64url(
            private_key.sign(key_registration_message_v1(UUID(worker_id), UUID(key_id)))
        ),
    }
    source = directory / "registration-public-material.json"
    source.write_text(json.dumps(registration, separators=(",", ":")), encoding="utf-8")
    return source, seed, public_key, key_id


def _write_signer_bundle(
    path: Path, *, worker_id: str, key_id: str, public_key: bytes, seed: bytes, outcome: str
) -> None:
    value = {
        "worker_id": worker_id,
        "key_id": key_id,
        "public_key_raw": _base64url(public_key),
        "private_key_seed": _base64url(seed),
        "registration_outcome": outcome,
    }
    path.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)


def _request_json(
    base_url: str,
    path: str,
    *,
    expected: tuple[int, ...],
    method: str = "GET",
    token: str | None = None,
    body: object | None = None,
    idempotency_key: str | None = None,
) -> dict[str, object]:
    headers: dict[str, str] = {"Accept": "application/json"}
    payload = None
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    status, _, raw = http_response(
        base_url + path,
        method=method,
        body=payload,
        headers=headers,
    )
    if status not in expected:
        raise RuntimeError(f"API {method} {path} returned HTTP {status}")
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        raise RuntimeError(f"API {method} {path} returned invalid JSON") from None
    if type(value) is not dict:
        raise RuntimeError(f"API {method} {path} returned a non-object response")
    return value


def _login(base_url: str, login: str, password: str) -> str:
    value = _request_json(
        base_url,
        "/api/v1/auth/login",
        expected=(200,),
        method="POST",
        body={"login_name": login, "password": password},
    )
    token = value.get("access_token")
    if type(token) is not str or not token:
        raise RuntimeError("API login did not return an access token")
    return token


def _create_business_request(base_url: str, worker_login: str, client_login: str, password: str) -> str:
    worker_token = _login(base_url, worker_login, password)
    client_token = _login(base_url, client_login, password)
    listing = _request_json(
        base_url,
        "/api/v1/gpu-listings",
        expected=(201,),
        method="POST",
        token=worker_token,
        body={"gpu_model": "Disposable E2E GPU", "vram_gb": 16, "total_gpu_count": 1},
    )
    listing_id = listing.get("id")
    if type(listing_id) is not str:
        raise RuntimeError("Listing API did not return an identity")
    if listing.get("status") != "ACTIVE":
        listing = _request_json(
            base_url,
            f"/api/v1/gpu-listings/{listing_id}/resume",
            expected=(200,),
            method="POST",
            token=worker_token,
        )
        if listing.get("status") != "ACTIVE":
            raise RuntimeError("Listing could not be activated through its public API")
    job = _request_json(
        base_url,
        "/api/v1/jobs",
        expected=(201, 200),
        method="POST",
        token=client_token,
        idempotency_key=f"simulator-e2e-{uuid4()}",
        body={"listing_id": listing_id, "gpu_count": 1, "duration_seconds": 60},
    )
    job_id = job.get("id")
    if type(job_id) is not str:
        raise RuntimeError("Jobs API did not return an identity")
    return job_id


def _create_business_request_in_browser(
    *,
    frontend_url: str,
    worker_login: str,
    client_login: str,
    password: str,
    result_path: Path,
    env_values: dict[str, str],
) -> tuple[str, str, str, str, str]:
    node = shutil.which("node")
    playwright_cli = FRONTEND / "node_modules" / "@playwright" / "test" / "cli.js"
    if node is None or not playwright_cli.is_file():
        raise RuntimeError("The T16 Chromium runtime is unavailable")
    browser_env = os.environ.copy()
    browser_env.update(
        {
            "PHASE2_MANAGER_E2E_BASE_URL": frontend_url,
            "PHASE2_MANAGER_E2E_WORKER_LOGIN": worker_login,
            "PHASE2_MANAGER_E2E_CLIENT_LOGIN": client_login,
            "PHASE2_MANAGER_E2E_PASSWORD": password,
            "PHASE2_MANAGER_E2E_RESULT_PATH": str(result_path),
        }
    )
    completed = subprocess.run(
        [
            node,
            str(playwright_cli),
            "test",
            "--config=playwright.phase2-manager.config.ts",
            "e2e/phase2-manager-runtime.spec.ts",
        ],
        cwd=FRONTEND,
        env=browser_env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if completed.returncode:
        safe_output = sanitize_diagnostics(
            completed.stdout + "\n" + completed.stderr,
            {
                **env_values,
                "PHASE2_MANAGER_E2E_PASSWORD": password,
            },
        )
        safe_output = safe_output.replace(worker_login, "[REDACTED]").replace(
            client_login, "[REDACTED]"
        )
        raise RuntimeError(
            "T16 Chromium journey failed "
            f"(exit={completed.returncode}):\n{safe_output[-6000:]}"
        )
    if not result_path.is_file():
        raise RuntimeError("T16 Chromium journey did not return its verified Job identity")
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        raise RuntimeError("T16 Chromium journey returned invalid result evidence") from None
    if (
        type(result) is not dict
        or set(result)
        != {"listingId", "jobId", "listingRequestId", "jobRequestId", "readStatus"}
        or type(result["listingId"]) is not str
        or type(result["jobId"]) is not str
        or type(result["listingRequestId"]) is not str
        or type(result["jobRequestId"]) is not str
        or type(result["readStatus"]) is not str
        or result["readStatus"] not in _T16_ACCEPTED_TERMINAL_JOB_STATUS_CODES
    ):
        raise RuntimeError("T16 Chromium journey did not read a supported terminal Job")
    try:
        listing_id, job_id, listing_request_id, job_request_id = (
            UUID(result["listingId"]),
            UUID(result["jobId"]),
            UUID(result["listingRequestId"]),
            UUID(result["jobRequestId"]),
        )
    except (TypeError, ValueError, AttributeError):
        raise RuntimeError("T16 Chromium journey returned invalid resource identities") from None
    if any(
        str(value) != raw
        for value, raw in (
            (listing_id, result["listingId"]),
            (job_id, result["jobId"]),
            (listing_request_id, result["listingRequestId"]),
            (job_request_id, result["jobRequestId"]),
        )
    ):
        raise RuntimeError("T16 Chromium journey returned non-canonical resource identities")
    return (
        str(listing_id),
        str(job_id),
        str(listing_request_id),
        str(job_request_id),
        result["readStatus"],
    )


def _business_state(values: dict[str, str], port: int, job_id: str):
    query = """
        SELECT j.status, j.failure_reason,
               a.settlement_state, a.settlement_closed_as,
               o.state, r.state, sr.result_id,
               al.state, sr.outcome, sr.failure_reason,
               ref.expected_outcome, ref.expected_failure_reason
          FROM jobs AS j
          LEFT JOIN execution_attempts AS a ON a.job_id = j.id
          LEFT JOIN execution_outbox AS o ON o.attempt_id = a.attempt_id
          LEFT JOIN result_inbox AS r ON r.bound_job_id = j.id
          LEFT JOIN signed_results AS sr ON sr.job_id = j.id
          LEFT JOIN simulation_references AS ref ON ref.job_id = j.id
          LEFT JOIN allocations AS al ON al.job_id = j.id
         WHERE j.id = %s
    """
    with _connect_owner(values, port) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, (job_id,))
            return cursor.fetchone()


def _assert_t16_postgres_invariants(
    values: dict[str, str], port: int, job_id: str
) -> None:
    with _connect_owner(values, port) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT j.terminal_at IS NOT NULL, "
                "(SELECT count(*) FROM execution_attempts a WHERE a.job_id = j.id), "
                "(SELECT count(*) FROM allocations al WHERE al.job_id = j.id), "
                "(SELECT count(*) FROM execution_outbox o "
                "  JOIN execution_attempts a ON a.attempt_id = o.attempt_id WHERE a.job_id = j.id), "
                "(SELECT count(*) FROM result_inbox i WHERE i.bound_job_id = j.id), "
                "(SELECT count(*) FROM signed_results sr WHERE sr.job_id = j.id), "
                "(SELECT count(*) FROM job_reputation_contributions c WHERE c.job_id = j.id) "
                "FROM jobs j WHERE j.id = %s",
                (job_id,),
            )
            invariants = cursor.fetchone()
    if invariants != (True, 1, 1, 1, 1, 1, 1):
        raise RuntimeError("T16 PostgreSQL terminal and exactly-once invariants failed")


def _assert_t16_audit_events(
    values: dict[str, str],
    port: int,
    *,
    worker_user_id: str,
    client_id: str,
    listing_id: str,
    job_id: str,
    listing_request_id: str,
    job_request_id: str,
) -> None:
    with _connect_owner(values, port) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT actor_kind, actor_ref, correlation_id, subject_id, event_type, outcome, "
                "metadata_redacted FROM audit_events "
                "WHERE subject_id = ANY(%s::uuid[]) ORDER BY created_at, id",
                ([UUID(listing_id), UUID(job_id)],),
            )
            rows = cursor.fetchall()

    listing_rows = [row for row in rows if row[4] == "LISTING_CREATE"]
    job_rows = [row for row in rows if row[4] == "JOB_SUBMIT"]
    if (
        len(listing_rows) != 1
        or len(job_rows) != 1
        or listing_rows[0][0] != "USER"
        or str(listing_rows[0][1]) != worker_user_id
        or str(listing_rows[0][2]) != listing_request_id
        or str(listing_rows[0][3]) != listing_id
        or listing_rows[0][5] != "SUCCESS"
        or listing_rows[0][6] != {"status": "ACTIVE"}
        or job_rows[0][0] != "USER"
        or str(job_rows[0][1]) != client_id
        or str(job_rows[0][2]) != job_request_id
        or str(job_rows[0][3]) != job_id
        or job_rows[0][5] != "SUCCESS"
        or job_rows[0][6] != {"requested_gpu_count": 1, "duration_seconds": 60}
    ):
        raise RuntimeError("T16 Listing/Job audit events did not match their public mutations")
    protected_keys = {
        "password", "token", "authorization", "dsn", "secret", "seed_value",
        "expected_digest", "simulation_reference", "idempotency_key", "raw_body",
    }
    for row in (*listing_rows, *job_rows):
        metadata = row[6]
        if type(metadata) is not dict or protected_keys & set(metadata):
            raise RuntimeError("T16 audit metadata contains unredacted fields")


def _safe_business_state_evidence(state) -> dict[str, object]:
    """Expose bounded state enums and presence bits without IDs or protected reference bytes."""
    if state is None:
        return {"row": "absent"}

    def state_code(value: object) -> str:
        if (
            type(value) is str
            and 0 < len(value) <= 32
            and all(
                "A" <= character <= "Z"
                or "0" <= character <= "9"
                or character == "_"
                for character in value
            )
        ):
            return value
        return "OTHER"

    evidence: dict[str, object] = {
        "job": state_code(state[0]),
        "failure_reason_present": state[1] is not None,
        "settlement": state_code(state[2]),
        "settlement_closed_as": state_code(state[3]),
        "outbox": state_code(state[4]),
        "inbox": state_code(state[5]),
        "signed_result": "present" if state[6] is not None else "absent",
        "allocation": state_code(state[7]),
    }
    if len(state) >= 12:
        def optional_state_code(value: object) -> str:
            return "NONE" if value is None else state_code(value)

        evidence.update(
            {
                "signed_outcome": state_code(state[8]),
                "signed_failure_reason": optional_state_code(state[9]),
                "signed_matches_reference": (state[8], state[9]) == (state[10], state[11]),
                "canonical_mapping_matches": _business_state_matches_reference(state),
            }
        )
    return evidence


def _read_browser_progress(path: Path) -> dict[str, str] | None:
    """Read private, bounded browser progress for failure diagnosis only."""
    try:
        if path.stat().st_size > 4096:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    expected = {"listingId", "jobId", "listingRequestId", "jobRequestId", "readStatus"}
    if type(value) is not dict or set(value) != expected:
        return None
    for field in expected - {"readStatus"}:
        raw = value.get(field)
        if type(raw) is not str:
            return None
        try:
            parsed = UUID(raw)
        except (TypeError, ValueError, AttributeError):
            return None
        if str(parsed) != raw:
            return None
    status = value.get("readStatus")
    if type(status) is not str or status not in _T16_JOB_STATUS_CODES:
        return None
    return value


def _safe_browser_progress_evidence(progress: object) -> dict[str, object]:
    """Return only allowlisted status and identity-presence evidence."""
    if type(progress) is not dict:
        return {}
    status = progress.get("readStatus")
    raw_job_id = progress.get("jobId")
    if type(status) is not str or status not in _T16_JOB_STATUS_CODES:
        return {}
    if type(raw_job_id) is not str:
        return {}
    try:
        job_id = UUID(raw_job_id)
    except (TypeError, ValueError, AttributeError):
        return {}
    if str(job_id) != raw_job_id:
        return {}
    return {
        "browser_read_status": status,
        "browser_job_identity_present": True,
    }


def _business_state_matches_reference(state) -> bool:
    """Check that a committed signed outcome matches the protected reference and canonical mapping."""
    if state is None or len(state) < 12 or state[6] is None:
        return False
    signed = (state[8], state[9])
    reference = (state[10], state[11])
    if signed != reference:
        return False
    try:
        decision = classify_verified_values(*signed)
    except (TypeError, ValueError):
        return False
    return (state[0], state[1]) == (decision.job_status, decision.job_failure_reason)


def _browser_terminal_status_matches_reference(state, browser_status: object) -> bool:
    """Accept only the browser's status when the signed claim and protected reference map to it."""
    return (
        type(browser_status) is str
        and browser_status in _T16_ACCEPTED_TERMINAL_JOB_STATUS_CODES
        and state is not None
        and state[0] == browser_status
        and _business_state_matches_reference(state)
    )


class _BusinessStateFailure(RuntimeError):
    def __init__(self, code: str, state, *, browser_progress: object = None) -> None:
        super().__init__()
        self.code = code
        self.evidence = {
            **_safe_business_state_evidence(state),
            **_safe_browser_progress_evidence(browser_progress),
        }


def _write_evidence(lines: list[str]) -> None:
    text = "\n".join(lines) + "\n"
    print(text, end="", flush=True)
    artifact_dir = os.environ.get("GPM_CI_ARTIFACT_DIR")
    if artifact_dir:
        target = Path(artifact_dir)
        target.mkdir(parents=True, exist_ok=True)
        (target / "simulator-runtime-e2e.log").write_text(text, encoding="utf-8")


def _wait_for_business_completion(values: dict[str, str], port: int, job_id: str):
    deadline = time.monotonic() + 110
    last = None
    while time.monotonic() < deadline:
        last = _business_state(values, port, job_id)
        if last and last[0] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return last
        time.sleep(0.5)
    raise _BusinessStateFailure("BUSINESS_SETTLEMENT_TIMEOUT", last)


def run(*, browser: bool = False) -> int:
    if type(browser) is not bool:
        raise TypeError("browser must be an explicit boolean")
    env_file: Path | None = None
    project = f"gpu-marketplace-e2e-{uuid4().hex}"
    created = False
    with tempfile.TemporaryDirectory(prefix="gpm-simulator-e2e-") as temp:
        directory = Path(temp)
        bundle_path = directory / "signer-bundle.json"
        bundle_path.write_text("{}", encoding="utf-8")
        bundle_path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        used_ports: set[int] = set()
        api_port, postgres_port = available_port(used_ports), available_port(used_ports)
        frontend_port = available_port(used_ports) if browser else None
        frontend_origin = (
            f"http://127.0.0.1:{frontend_port}"
            if frontend_port is not None
            else "http://localhost:5173"
        )
        owner_password = secrets.token_hex(32)
        api_password, manager_password = secrets.token_hex(32), secrets.token_hex(32)
        purge_password = secrets.token_hex(32)
        manager_token, callback_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        database = "gpu_marketplace_e2e"
        owner_url = f"postgresql+psycopg://gpu_marketplace:{owner_password}@postgres:5432/{database}"
        api_url = f"postgresql+psycopg://gpm_api_app:{api_password}@postgres:5432/{database}"
        manager_url = f"postgresql+psycopg://gpm_manager_app:{manager_password}@postgres:5432/{database}"
        purge_url = f"postgresql+psycopg://gpm_purge_app:{purge_password}@postgres:5432/{database}"
        smoke_values = {
            "API_HOST_PORT": api_port,
            "POSTGRES_HOST_PORT": postgres_port,
            "POSTGRES_DB": database,
            "POSTGRES_USER": "gpu_marketplace",
            "POSTGRES_PASSWORD": owner_password,
            "GPU_MARKETPLACE_API_DATABASE_URL": api_url,
            "GPU_MARKETPLACE_MANAGER_DATABASE_URL": manager_url,
            "GPU_MARKETPLACE_PURGE_DATABASE_URL": purge_url,
            "GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN": manager_token,
            "SIMULATOR_CALLBACK_TOKEN": callback_token,
            "SIMULATOR_SIGNER_BUNDLE_HOST_PATH": str(bundle_path.resolve()),
            "GPU_MARKETPLACE_JWT_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_CORS_ORIGINS": json.dumps([frontend_origin]),
        }
        if frontend_port is not None:
            smoke_values["FRONTEND_HOST_PORT"] = frontend_port
            smoke_values["GPU_MARKETPLACE_PUBLIC_API_URL"] = f"http://127.0.0.1:{api_port}"
        env_file = make_smoke_env_file(smoke_values)
        env_values = read_env_values(env_file)
        image_env = {"GPM_IMAGE_NAMESPACE": f"gpu-marketplace-e2e/{project}", "GPM_IMAGE_TAG": "local", "GPM_PULL_POLICY": "build"}
        try:
            if any(docker_resource_ids(project)):
                raise RuntimeError("Refusing to reuse a non-empty disposable Compose project")
            rendered = compose(
                env_file,
                project,
                "config",
                "--quiet",
                extra_overlays=OVERLAY,
                process_env=image_env,
            )
            require_compose_success(rendered, "isolated profile configuration")
            created = True
            require_compose_success(
                compose(
                    env_file,
                    project,
                    "up",
                    "--detach",
                    "--wait",
                    "--wait-timeout",
                    "120",
                    "postgres",
                    extra_overlays=OVERLAY,
                    process_env=image_env,
                ),
                "isolated PostgreSQL startup",
            )
            provisioning_login_password = secrets.token_urlsafe(32)
            bootstrap_env = {
                "GPU_MARKETPLACE_MIGRATION_DATABASE_URL": owner_url,
                "GPU_MARKETPLACE_API_DB_PASSWORD": api_password,
                "GPU_MARKETPLACE_MANAGER_DB_PASSWORD": manager_password,
            }
            require_compose_success(
                compose(
                    env_file,
                    project,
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
                    extra_overlays=OVERLAY,
                    process_env={**image_env, **bootstrap_env},
                ),
                "native API and Manager role bootstrap",
            )
            require_compose_success(
                compose(
                    env_file,
                    project,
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
                    extra_overlays=OVERLAY,
                    process_env={**image_env, "GPU_MARKETPLACE_DATABASE_URL": owner_url},
                ),
                "native Phase 2 migrations",
            )
            provision_disposable_purge_login(env_values, postgres_port, purge_password)
            build_services = ("api", "simulator", "frontend") if browser else ("api", "simulator")
            require_compose_success(
                compose(
                    env_file,
                    project,
                    "build",
                    *build_services,
                    extra_overlays=OVERLAY,
                    process_env=image_env,
                ),
                "API, Manager and Simulator container build",
            )
            (
                worker_id,
                worker_user_id,
                client_id,
                worker_login,
                client_login,
                account_password,
            ) = _seed_accounts(env_values, postgres_port)
            # The bootstrap creates only the NOLOGIN group. A throwaway login is
            # created in this isolated DB and used by the real least-privilege CLI.
            with _connect_owner(env_values, postgres_port) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL(
                            "CREATE ROLE {} WITH LOGIN INHERIT PASSWORD {} "
                            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                        ).format(sql.Identifier("gpm_provision_app"), sql.Literal(provisioning_login_password))
                    )
                    cursor.execute(
                        sql.SQL("GRANT {} TO {}").format(
                            sql.Identifier("gpm_provision_rw"), sql.Identifier("gpm_provision_app")
                        )
                    )
            material_path, private_seed, public_key, key_id = _make_registration_material(
                directory, worker_id
            )
            provision_database_url = (
                f"postgresql+psycopg://gpm_provision_app:{quote(provisioning_login_password)}"
                f"@postgres:5432/{database}"
            )
            registration_env = {
                "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": provision_database_url,
                "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE": "gpm_provision_app",
            }
            register = compose(
                env_file,
                project,
                "run",
                "--rm",
                "--no-deps",
                "--volume",
                f"{material_path.resolve()}:/run/key/registration.json:ro",
                "--env",
                "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL",
                "--env",
                "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE",
                "api",
                "python",
                "-m",
                "gpu_marketplace.key_provisioning",
                "register",
                "--lock-timeout-ms",
                "1000",
                "--statement-timeout-ms",
                "5000",
                "--bundle",
                "/run/key/registration.json",
                extra_overlays=OVERLAY,
                process_env={**image_env, **registration_env},
            )
            if register.returncode:
                raise RuntimeError(f"actual gpm_provision_app key registration failed (exit {register.returncode})")
            registration = json.loads(register.stdout.strip().splitlines()[-1])
            outcome = registration.get("outcome")
            if outcome not in {"REGISTERED", "ALREADY_REGISTERED"}:
                raise RuntimeError("provisioning CLI did not report a committed registration")
            _write_signer_bundle(
                bundle_path,
                worker_id=worker_id,
                key_id=key_id,
                public_key=public_key,
                seed=private_seed,
                outcome=outcome,
            )

            runtime_services = ("api", "manager", "simulator", "frontend") if browser else (
                "api", "manager", "simulator"
            )
            require_compose_success(
                compose(
                    env_file,
                    project,
                    "up",
                    "--no-build",
                    "--detach",
                    "--wait",
                    "--wait-timeout",
                    "240",
                    *runtime_services,
                    extra_overlays=OVERLAY,
                    process_env=image_env,
                ),
                "authenticated API, composed Manager and provisioned Simulator startup",
            )
            state = compose(
                env_file,
                project,
                "ps",
                "--format",
                "json",
                extra_overlays=OVERLAY,
                process_env=image_env,
            )
            if state.returncode:
                raise RuntimeError("Could not inspect the disposable E2E stack")
            services = parse_compose_ps_json_lines(state.stdout)
            names = {
                str(item.get("Service") or str(item.get("Name", "")).removeprefix(f"{project}-"))
                for item in services
            }
            expected_services = SERVICES | ({"frontend"} if browser else set())
            if names != expected_services or any(
                item.get("State") != "running" or item.get("Health") != "healthy"
                for item in services
            ):
                raise RuntimeError(
                    "Disposable E2E did not start exactly the expected healthy runtime services"
                )

            api_base = f"http://127.0.0.1:{api_port}"
            _, readiness_body = expect_http_status(api_base + "/health/ready", 200)
            ready = json.loads(readiness_body)
            if ready != {
                "status": "ready",
                "components": {"database": "ok", "callback_cleanup": "ok"},
            }:
                raise RuntimeError("API callback composition was not mounted and ready")
            expect_http_status(
                api_base + "/internal/v1/results/callback",
                401,
                method="POST",
                body=b"",
                headers={"Content-Type": "application/json"},
            )
            browser_listing_id: str | None = None
            browser_listing_request_id: str | None = None
            browser_job_request_id: str | None = None
            browser_read_status: str | None = None
            if browser:
                assert frontend_port is not None
                browser_result_path = directory / "phase2-browser-result.json"
                try:
                    (
                        browser_listing_id,
                        job_id,
                        browser_listing_request_id,
                        browser_job_request_id,
                        browser_read_status,
                    ) = _create_business_request_in_browser(
                        frontend_url=frontend_origin,
                        worker_login=worker_login,
                        client_login=client_login,
                        password=account_password,
                        result_path=browser_result_path,
                        env_values=env_values,
                    )
                except RuntimeError:
                    browser_progress = _read_browser_progress(browser_result_path)
                    if browser_progress is None:
                        raise
                    browser_state = _business_state(
                        env_values, postgres_port, browser_progress["jobId"]
                    )
                    raise _BusinessStateFailure(
                        "T16_BROWSER_JOURNEY_FAILED",
                        browser_state,
                        browser_progress=browser_progress,
                    ) from None
            else:
                job_id = _create_business_request(
                    api_base, worker_login, client_login, account_password
                )
            if browser_listing_id is not None:
                with _connect_owner(env_values, postgres_port) as connection:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "SELECT status FROM gpu_listings WHERE id = %s",
                            (browser_listing_id,),
                        )
                        listing_state = cursor.fetchone()
                if listing_state != ("ACTIVE",):
                    raise RuntimeError("T16 Worker Listing did not persist as active")
            final = _wait_for_business_completion(env_values, postgres_port, job_id)
            if not (
                _business_state_matches_reference(final)
                and (
                    not browser
                    or _browser_terminal_status_matches_reference(final, browser_read_status)
                )
                and final[2] == "CLOSED"
                and final[3] == "COMMITTED"
                and final[4] == "ACKED"
                and final[5] == "ACCEPTED"
                and final[6] is not None
                and final[7] == "RELEASED"
            ):
                raise _BusinessStateFailure(
                    "BUSINESS_SETTLEMENT_MISMATCH",
                    final,
                    browser_progress=(
                        {"jobId": job_id, "readStatus": browser_read_status}
                        if browser
                        else None
                    ),
                )
            if browser:
                if (
                    browser_listing_id is None
                    or browser_listing_request_id is None
                    or browser_job_request_id is None
                ):
                    raise RuntimeError("T16 browser mutation evidence is incomplete")
                _assert_t16_postgres_invariants(env_values, postgres_port, job_id)
                _assert_t16_audit_events(
                    env_values,
                    postgres_port,
                    worker_user_id=worker_user_id,
                    client_id=client_id,
                    listing_id=browser_listing_id,
                    job_id=job_id,
                    listing_request_id=browser_listing_request_id,
                    job_request_id=browser_job_request_id,
                )

            logs = compose(
                env_file,
                project,
                "logs",
                "--no-color",
                "--tail",
                "300",
                "api",
                extra_overlays=OVERLAY,
                process_env=image_env,
            )
            if logs.returncode:
                raise RuntimeError("Could not inspect API callback cleanup evidence")
            safe_logs = sanitize_diagnostics(
                logs.stdout + logs.stderr,
                read_env_values(env_file),
            )
            if "callback_ingress outcome=STORED" not in safe_logs:
                raise RuntimeError("API did not record a durable callback STORED outcome")
            if not any(
                f"callback_cleanup_verified dispositions={disposition}" in safe_logs
                for disposition in ("clean", "invalidated")
            ):
                raise RuntimeError("API did not record actual safe PostgreSQL callback cleanup")

            probe = compose(
                env_file,
                project,
                "exec",
                "--no-TTY",
                "simulator",
                "python",
                "-c",
                "import socket\ntry:\n s=socket.create_connection(('postgres',5432),timeout=2)\nexcept OSError:\n print('simulator_db_isolated')\nelse:\n s.close(); raise SystemExit('Simulator reached PostgreSQL')",
                extra_overlays=OVERLAY,
                process_env=image_env,
            )
            if probe.returncode or "simulator_db_isolated" not in probe.stdout:
                raise RuntimeError("Simulator DB isolation was not preserved in the E2E composition")

            evidence = [
                    "PASS: actual key registered through gpm_provision_app and loaded by the Simulator runtime",
                    "PASS: Manager proof admitted the registered Worker key before allocation",
                    "PASS: public Worker Listing and Client Job APIs drove Manager dispatch",
                    "PASS: Simulator signed the result and delivered it to the authenticated Backend callback",
                    "PASS: API returned STORED only after operation-bound PostgreSQL cleanup evidence",
                    "PASS: Manager Finalization accepted the signed result and closed settlement",
                    "PASS: outbox ACKED, inbox ACCEPTED, result persisted, allocation released, canonical terminal Job outcome",
                    "PASS: signed outcome="
                    f"{_safe_business_state_evidence(final)['signed_outcome']} "
                    f"failure_reason={_safe_business_state_evidence(final)['signed_failure_reason']} "
                    "protected_reference_match=true canonical_mapping_match=true",
                    "PASS: Simulator remained unable to access PostgreSQL",
            ]
            if browser:
                evidence.append(
                    "PASS: Chromium created the Worker Listing, submitted the Client Job, and read the reference-mapped terminal status"
                )
                evidence.append(
                    "PASS: PostgreSQL confirmed one terminal attempt, allocation, Outbox, Inbox, signed result, and reputation contribution"
                )
                evidence.append(
                    "PASS: Listing and Job audit rows match the browser request identities and contain only allowlisted metadata"
                )
            _write_evidence(evidence)
            return 0
        except (OSError, psycopg.Error, subprocess.SubprocessError, RuntimeError, ValueError) as error:
            if created:
                try:
                    diagnostic = compose(
                        env_file,
                        project,
                        "logs",
                        "--no-color",
                        "--tail",
                        "150",
                        extra_overlays=OVERLAY,
                        process_env=image_env,
                    )
                    detail = sanitize_diagnostics(
                        diagnostic.stdout + diagnostic.stderr,
                        read_env_values(env_file),
                    )
                    if isinstance(error, _BusinessStateFailure):
                        safe_state = json.dumps(error.evidence, sort_keys=True, separators=(",", ":"))
                        failure = f"FAIL: {error.code} state={safe_state}\n{detail}"
                    else:
                        failure = f"FAIL: {type(error).__name__}\n{detail}"
                    print(failure, file=sys.stderr)
                    _write_evidence([failure])
                except Exception:
                    print(f"FAIL: {type(error).__name__}", file=sys.stderr)
            else:
                print(f"FAIL: {type(error).__name__}", file=sys.stderr)
            return 1
        finally:
            if created and env_file is not None:
                cleanup = compose(
                    env_file,
                    project,
                    "down",
                    "--volumes",
                    "--remove-orphans",
                    extra_overlays=OVERLAY,
                    process_env=image_env,
                )
                if cleanup.returncode:
                    print("FAIL: isolated E2E resource cleanup failed", file=sys.stderr)
                    return 1
            if env_file is not None:
                env_file.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(run())
