"""Real, test-owned Phase 3 R11 process-recovery E2E.

This module is intentionally executable only on a disposable GitHub-hosted
Linux runner. It starts its own Compose project and PostgreSQL volume, kills
only containers carrying that project's Compose label, and removes only that
project in fixture teardown. No Manager/Simulator/API behavior is mocked.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import platform
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = str(ROOT / "tools")
if TOOLS_DIR not in sys.path:
    # Existing tools are script-oriented and import siblings by module name.
    sys.path.insert(0, TOOLS_DIR)

import pytest
from compose_smoke import (
    available_port,
    compose,
    docker_resource_ids,
    expect_http_status,
    make_smoke_env_file,
    parse_compose_ps_json_lines,
    provision_disposable_purge_login,
    read_env_values,
    sanitize_diagnostics,
)
from gpu_marketplace.identity.passwords import ScryptPasswordHasher
from gpu_marketplace.jobs.reputation_policy import classify_verified_values
from gpu_marketplace.result_verification.verifier_v1 import (
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    read_signed_key_id_v1,
    verify_signed_result_v1,
)
from psycopg import OperationalError, sql
from simulator_runtime_smoke import (
    _assert_t16_postgres_invariants,
    _business_state_matches_reference,
    _connect_owner,
    _login,
    _make_registration_material,
    _request_json,
    _seed_accounts,
    _write_signer_bundle,
)

OVERLAYS = (
    "compose.simulator-e2e-test.yaml",
    "compose.r11-process-recovery-test.yaml",
    "compose.r11-manager-trace-test.yaml",
)
SERVICES = {"api", "manager", "simulator", "postgres"}
R11_SERVICES = SERVICES | {"simulator-secondary"}
_MAX_PROXY_BODY = 32 * 1024
_F08_ARM = """
from pathlib import Path
import sys
import time
Path("/tmp/r11-target").write_text(sys.argv[1])
Path("/tmp/r11-target").replace("/tmp/r11-arm")
for _ in range(200):
    if Path("/tmp/r11-ready").exists():
        break
    time.sleep(0.05)
else:
    raise TimeoutError("checkout target not reached")
"""
_F08_RELEASE = "from pathlib import Path; Path('/tmp/r11-release').touch()"
_RECOVERY_LIMIT_SECONDS = 120.0
_R11_TEST_WATCHDOG_SECONDS = 120.0
_EXECUTION_PATH = "/internal/v1/executions"
_R04_DIAGNOSTIC_PREFIX = "R04 authoritative on-time receipt predicate diagnostic: "
_SAFE_CALLBACK_OBSERVATION_FIELDS = (
    "body_bytes", "body_sha256", "phase", "upstream_status", "upstream_content_type",
    "upstream_response_bytes", "upstream_response_sha256", "response_receipt_status",
    "response_result_id", "client_response_status", "scenario", "request_path",
    "client_response_write_completed", "api_generation", "outbox_event_id", "job_id",
    "attempt_id",
)


def _safe_callback_observations(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep failure evidence to non-secret callback metadata and digests."""
    return [
        {key: item[key] for key in _SAFE_CALLBACK_OBSERVATION_FIELDS if key in item}
        for item in observations
    ]


def _remove_r11_test_material(directory: Path, env_file: Path | None) -> None:
    """Remove only this runner's generated environment and signer-material tree."""
    if env_file is not None:
        env_file.unlink(missing_ok=True)
    shutil.rmtree(directory)


def _callback_observations_for_scenario(
    snapshot: dict[str, Any], scenario: str
) -> list[dict[str, Any]]:
    observations = snapshot.get("observations")
    if type(observations) is not list or any(type(item) is not dict for item in observations):
        raise RuntimeError("R11 callback proxy returned invalid observations")
    return [dict(item) for item in observations if item.get("scenario") == scenario]


def _execution_ack_for_scenario(
    observations: list[dict[str, Any]], scenario: str
) -> dict[str, Any] | None:
    """Find the held execution response, excluding signer-proof observations."""
    return next((
        item for item in observations
        if item.get("scenario") == scenario
        and item.get("request_path") == _EXECUTION_PATH
        and item.get("phase") == "upstream-response"
    ), None)


def _arm_execution_success_barrier(state: _RemoteProxyState, *, scenario: str) -> None:
    """Hold only the execution ACK, leaving signer-proof requests unblocked."""
    state.arm(
        "hold-dispatch-success",
        scenario=scenario,
        expected_path=_EXECUTION_PATH,
    )


def _api_process_generation(container_id: str, process: str, started_at: str) -> str:
    parts = process.split()
    if (not container_id or len(parts) != 2 or not parts[0].isdecimal()
            or int(parts[0]) <= 0 or parts[1] != "running"
            or type(started_at) is not str or not started_at.endswith("Z")):
        raise AssertionError("R11 API generation must identify a running test-owned process")
    started_digest = hashlib.sha256(started_at.encode("ascii")).hexdigest()[:16]
    return f"{container_id}:{parts[0]}:{started_digest}"


def _r04_finalization_diagnostic(
    final: dict[str, Any],
    running: dict[str, Any],
    receipt: dict[str, Any],
    deadline: datetime,
) -> dict[str, Any]:
    """Return only allowlisted identity, outcome and timestamp evidence for R04."""
    received_at = final.get("inbox_received_at")
    aware_receipt_before_deadline = (
        isinstance(received_at, datetime)
        and isinstance(deadline, datetime)
        and received_at.utcoffset() is not None
        and deadline.utcoffset() is not None
        and received_at < deadline
    )
    signed = final.get("signed_result_verification")
    effects = final.get("once_only_business_effects")
    decision = None
    if (
        type(signed) is dict
        and signed.get("signature_verified_by_production_v1_verifier") is True
        and signed.get("protected_reference_outcome_match") is True
    ):
        try:
            decision = classify_verified_values(signed.get("outcome"), signed.get("failure_reason"))
        except (TypeError, ValueError):
            decision = None
    expected_delta = {
        "SUCCESS": {"successful_jobs": 1, "worker_fault_jobs": 0},
        "WORKER_FAULT": {"successful_jobs": 0, "worker_fault_jobs": 1},
        "NONE": {"successful_jobs": 0, "worker_fault_jobs": 0},
    }.get(decision.contribution_category) if decision is not None else None
    actual_delta = effects.get("reputation_aggregate_delta") if type(effects) is dict else None
    predicates = {
        "accepted_signed_result_matches_original_result": (
            decision is not None
            and signed.get("result_id") is not None
            and receipt.get("result_id") is not None
            and final.get("result_id") is not None
            and str(signed.get("result_id"))
            == str(receipt.get("result_id"))
            == str(final.get("result_id"))
        ),
        "terminal_mapping_matches_protected_outcome": (
            decision is not None
            and final.get("job_status") == decision.job_status
            and final.get("job_failure_reason") == decision.job_failure_reason
        ),
        "reputation_delta_matches_protected_outcome": (
            decision is not None
            and type(effects) is dict
            and effects.get("reputation_category") == decision.contribution_category
            and actual_delta == expected_delta
        ),
        "attempt_identity_preserved": str(final.get("attempt_id")) == str(running.get("attempt_id")),
        "event_identity_preserved": str(final.get("event_id")) == str(running.get("event_id")),
        "result_identity_preserved": str(final.get("result_id")) == str(receipt.get("result_id")),
        "authoritative_inbox_time_before_deadline": aware_receipt_before_deadline,
    }

    def safe_text(value: Any) -> str | None:
        return str(value) if value is not None else None

    def safe_timestamp(value: Any) -> str | None:
        return value.isoformat() if isinstance(value, datetime) else None

    return {
        "failed_predicates": [name for name, passed in predicates.items() if not passed],
        "observed": {
            "job_status": safe_text(final.get("job_status")),
            "job_failure_reason": safe_text(final.get("job_failure_reason")),
            "attempt_id": safe_text(final.get("attempt_id")),
            "event_id": safe_text(final.get("event_id")),
            "result_id": safe_text(final.get("result_id")),
            "signed_outcome": safe_text(signed.get("outcome")) if type(signed) is dict else None,
            "signed_failure_reason": safe_text(signed.get("failure_reason")) if type(signed) is dict else None,
            "reputation_category": safe_text(effects.get("reputation_category")) if type(effects) is dict else None,
            "reputation_aggregate_delta": actual_delta,
            "inbox_received_at": safe_timestamp(received_at),
            "hard_deadline_at": safe_timestamp(final.get("hard_deadline_at")),
        },
        "expected": {
            "outcome": safe_text(signed.get("outcome")) if type(signed) is dict else None,
            "failure_reason": safe_text(signed.get("failure_reason")) if type(signed) is dict else None,
            "job_status": decision.job_status if decision is not None else None,
            "job_failure_reason": decision.job_failure_reason if decision is not None else None,
            "reputation_category": decision.contribution_category if decision is not None else None,
            "reputation_aggregate_delta": expected_delta,
            "attempt_id": safe_text(running.get("attempt_id")),
            "event_id": safe_text(running.get("event_id")),
            "result_id": safe_text(receipt.get("result_id")),
            "hard_deadline_at": safe_timestamp(deadline),
        },
    }


def _f06_backpressure_observation(
    states: tuple[dict[str, Any] | None, ...], *, outbox_limit: int
) -> dict[str, int] | None:
    """Recognize bounded Outbox pressure with durable work queued at either layer."""
    if outbox_limit < 1 or not states or any(state is None for state in states):
        return None
    rows = [state for state in states if state is not None]
    claimed = [row for row in rows if row["outbox_state"] == "CLAIMED"]
    pending_outbox = [row for row in rows if row["outbox_state"] == "PENDING"]
    queued_admission = [
        row for row in rows
        if row["job_status"] == "QUEUED"
        and row["attempt_count"] == 0
        and row["allocation_count"] == 0
        and row["outbox_count"] == 0
        and row["terminal_at"] is None
    ]
    classified = len(claimed) + len(pending_outbox) + len(queued_admission)
    if len(claimed) != outbox_limit or classified != len(rows):
        return None
    for row in (*claimed, *pending_outbox):
        if (row["attempt_count"] != 1 or row["allocation_count"] != 1
                or row["outbox_count"] != 1 or row["terminal_at"] is not None):
            return None
    durable_backlog = len(pending_outbox) + len(queued_admission)
    if durable_backlog == 0:
        return None
    return {
        "claimed_outbox_operations": len(claimed),
        "pending_outbox_operations": len(pending_outbox),
        "queued_before_allocation": len(queued_admission),
        "durable_backlog_operations": durable_backlog,
    }


def _require_f04_duplicate_response(
    observations: list[dict[str, Any]],
    *,
    api_generation: str,
    result_id: str,
    payload_sha256: str,
) -> dict[str, Any]:
    for item in observations:
        content_type = item.get("upstream_content_type")
        if (
            item.get("scenario") == "R11-F04"
            and item.get("phase") == "upstream-response"
            and item.get("api_generation") == api_generation
            and item.get("body_sha256") == payload_sha256
            and item.get("upstream_status") == 202
            and type(content_type) is str
            and content_type.split(";", 1)[0].strip().lower() == "application/json"
            and item.get("response_receipt_status") == "DUPLICATE"
            and item.get("response_result_id") == result_id
        ):
            return dict(item)
    raise AssertionError(
        "F04 duplicate receipt was not returned by the restarted API generation "
        "for the identical callback payload"
    )


_PROXY_CONTROL_PROBE = """\
import json, os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

url = os.environ['R11_PROXY_CONTROL_URL']
method = os.environ['R11_PROXY_CONTROL_METHOD']
payload = json.loads(os.environ['R11_PROXY_CONTROL_PAYLOAD'])
body = None if method == 'GET' else json.dumps(payload, separators=(',', ':')).encode('utf-8')
request = Request(url, data=body, method=method, headers={
    'Authorization': 'Bearer ' + os.environ['R11_PROXY_CONTROL_TOKEN'],
    'Accept': 'application/json',
    'Content-Type': 'application/json',
})
try:
    # A wait-callback-duplicate control request may hold for at most 60 seconds.
    with urlopen(request, timeout=65) as response:
        status, raw = response.status, response.read(16385)
except HTTPError as error:
    status, raw = error.code, error.read(16385)
except Exception:
    status, raw = 599, b'{}'
if len(raw) > 16384:
    status, value = 502, {'error': 'control response exceeded bound'}
else:
    try:
        value = json.loads(raw or b'{}')
    except (ValueError, UnicodeError):
        status, value = 502, {'error': 'control response was not JSON'}
print(json.dumps({'status': status, 'body': value}, separators=(',', ':')))
"""
_CONTAINER_READABLE_PROFILE_MODE = (
    stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
)
_MANAGER_SIGNER_PROBE = """\
import os, socket, sys
from uuid import UUID
from urllib.parse import urlsplit
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from gpu_marketplace.common.config import Settings
from gpu_marketplace.manager.config import validate_manager_phase2_config
from gpu_marketplace.manager.runtime_profile import load_runtime_profile
from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
from gpu_marketplace.manager.signer_readiness import (
    SignerNotReady, SignerReadinessVerifier,
)
from gpu_marketplace.repositories.active_worker_keys import PostgresActiveWorkerKeyReadV1

class DiagnosticTransport:
    def __init__(self, wrapped):
        self.wrapped = wrapped

    def post_signer_proof(self, **kwargs):
        try:
            return self.wrapped.post_signer_proof(**kwargs)
        except Exception as error:
            chain = []
            seen = set()
            current = error
            while current is not None and id(current) not in seen and len(chain) < 5:
                seen.add(id(current))
                error_number = getattr(current, 'errno', None)
                suffix = f':errno={error_number}' if type(error_number) is int else ''
                chain.append(type(current).__name__ + suffix)
                current = current.__cause__ or current.__context__
            print('R11 signer HTTP transport exception types: ' + '>'.join(chain))
            raise

worker_id = UUID(os.environ['R11_PROBE_WORKER_ID'])
expected_key_id = UUID(os.environ['R11_PROBE_KEY_ID'])
settings = Settings()
profile = load_runtime_profile(os.environ['GPU_MARKETPLACE_MANAGER_RUNTIME_PROFILE'])
config = validate_manager_phase2_config({
    'database_url': settings.database_url,
    'dispatch_token': os.environ['GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN'],
})
engine = create_engine(
    config.database_url.get_secret_value(),
    pool_size=profile.database['pool_size'],
    max_overflow=profile.database['max_overflow'],
    pool_timeout=profile.database['pool_timeout_seconds'],
    pool_pre_ping=True,
    connect_args={'connect_timeout': profile.database['connect_timeout_seconds']},
)
try:
    keys = PostgresActiveWorkerKeyReadV1(
        sessionmaker(engine),
        lock_timeout_ms=profile.database['lock_timeout_ms'],
        statement_timeout_ms=profile.database['statement_timeout_ms'],
    )
    transport = SignerProofHttpTransport(
        base_url=profile.outbox['base_url'], config=config,
    )
    target = urlsplit(profile.outbox['base_url'])
    try:
        with socket.create_connection((target.hostname, target.port), timeout=5):
            print(f'R11 signer proxy TCP preflight: connected host={target.hostname} port={target.port}')
    except OSError as error:
        error_number = error.errno if type(error.errno) is int else 'unknown'
        print(
            'R11 signer proxy TCP preflight: '
            f'{type(error).__name__} errno={error_number} host={target.hostname} port={target.port}'
        )
        sys.exit(13)
    verifier = SignerReadinessVerifier(
        keys=keys,
        transport=DiagnosticTransport(transport),
        proof_ttl_seconds=profile.signer['proof_ttl_seconds'],
        nonce_lifetime_seconds=profile.signer['nonce_lifetime_seconds'],
        http_timeout_seconds=profile.signer['http_timeout_seconds'],
        max_response_bytes=profile.signer['max_response_bytes'],
        retry_spacing_seconds=profile.signer['retry_spacing_seconds'],
    )
    read = verifier.read_key_snapshot(None, worker_id)
    if isinstance(read, SignerNotReady):
        print('R11 signer readiness key snapshot: ' + read.reason.value)
        sys.exit(10)
    if read.key.key_id != expected_key_id:
        print('R11 signer readiness key snapshot: expected key identity mismatch')
        sys.exit(11)
    outcome = verifier.prove(read)
    if isinstance(outcome, SignerNotReady):
        print('R11 signer readiness proof: ' + outcome.reason.value)
        sys.exit(12)
    print('R11 signer readiness preflight: active key snapshot and HTTP proof verified')
except Exception as error:
    print('R11 signer readiness preflight: unexpected ' + type(error).__name__)
    sys.exit(20)
finally:
    try:
        engine.dispose()
    except Exception as error:
        print('R11 signer readiness preflight cleanup: ' + type(error).__name__)
        sys.exit(21)
"""


def _make_container_readable_profile(path: Path) -> None:
    """Allow the fixed non-root image UID to read a non-secret test profile."""
    path.chmod(_CONTAINER_READABLE_PROFILE_MODE)
    if path.stat().st_mode & 0o777 != 0o644:
        raise RuntimeError("R11 runtime profile is not readable by the container UID")


class _ProxyState:
    """One-shot deterministic fault barrier with hash-only request evidence."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mode: str | None = None
        self.used = False
        self.reached = threading.Event()
        self.release = threading.Event()
        self.observations: list[dict[str, Any]] = []

    def arm(self, mode: str) -> None:
        with self.lock:
            self.mode = mode
            self.used = False
            self.reached.clear()
            self.release.clear()
            self.observations.clear()

    def claim_mode(self) -> str | None:
        with self.lock:
            if self.mode is None or self.used:
                return None
            self.used = True
            return self.mode

    def observe(self, **value: Any) -> None:
        with self.lock:
            self.observations.append(value)

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(item) for item in self.observations]

    def amend_last(self, **value: Any) -> None:
        with self.lock:
            if self.observations:
                self.observations[-1].update(value)

    def wait_reached(self, timeout: float = 30.0) -> None:
        if not self.reached.wait(timeout):
            raise AssertionError("R11 fault barrier was not reached within 30 seconds")


class _FaultProxy:
    """Loopback-controlled forwarding proxy used only by the isolated runner."""

    def __init__(self, *, port: int, upstream_port: int, state: _ProxyState, bind_host: str) -> None:
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.state = state
        upstream = upstream_port

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                # Request targets, credentials and bodies do not enter logs.
                return

            def do_POST(self) -> None:
                raw_length = self.headers.get("Content-Length")
                if raw_length is None or not raw_length.isdecimal():
                    self._respond(400, b"")
                    return
                length = int(raw_length)
                if length > _MAX_PROXY_BODY:
                    self._respond(413, b"")
                    return
                body = self.rfile.read(length)
                digest = hashlib.sha256(body).hexdigest()
                mode = state.claim_mode()

                if mode == "drop-before-forward":
                    state.observe(body_sha256=digest, body_bytes=len(body), phase="held-before-upstream")
                    state.reached.set()
                    if not state.release.wait(45):
                        self._respond(503, b"")
                    else:
                        self._respond(502, b"")
                    return

                try:
                    status, headers, response_body = self._forward(upstream, self.path, body)
                except (OSError, http.client.HTTPException, TimeoutError):
                    state.observe(body_sha256=digest, body_bytes=len(body), phase="upstream-error")
                    self._respond(502, b"")
                    return

                state.observe(
                    body_sha256=digest,
                    body_bytes=len(body),
                    phase="upstream-response",
                    upstream_status=status,
                )
                if mode == "hold-submit-ack" and status in {200, 201}:
                    try:
                        decoded = json.loads(response_body)
                    except (ValueError, UnicodeError):
                        decoded = None
                    if type(decoded) is dict and type(decoded.get("id")) is str:
                        state.amend_last(committed_job_id=decoded["id"])
                if mode in {"hold-dispatch-ack", "hold-callback-ack", "hold-submit-ack"}:
                    state.reached.set()
                    if not state.release.wait(45):
                        self._respond(503, b"")
                        return
                    if mode in {"hold-callback-ack", "hold-dispatch-ack"}:
                        self._respond(502, b"")
                        return
                    # The API committed and responded. Closing this client socket
                    # models the response lost between commit and client ACK.
                    self.close_connection = True
                    return
                self._respond(status, response_body, headers)

            def _forward(self, target_port: int, path: str, body: bytes):
                connection = http.client.HTTPConnection("127.0.0.1", target_port, timeout=10)
                headers = {
                    name: self.headers[name]
                    for name in ("Authorization", "Content-Type", "Accept", "Idempotency-Key")
                    if self.headers.get(name) is not None
                }
                headers["Content-Length"] = str(len(body))
                connection.request("POST", path, body=body, headers=headers)
                response = connection.getresponse()
                response_body = response.read(_MAX_PROXY_BODY + 1)
                if len(response_body) > _MAX_PROXY_BODY:
                    connection.close()
                    raise OSError("upstream response exceeded proxy bound")
                result = response.status, dict(response.getheaders()), response_body
                connection.close()
                return result

            def _respond(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
                try:
                    self.send_response(status)
                    content_type = None
                    if headers:
                        content_type = next(
                            (v for k, v in headers.items() if k.lower() == "content-type"), None
                        )
                    if content_type:
                        self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    self.close_connection = True

        self._server = ThreadingHTTPServer((bind_host, port), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class _RemoteRelease:
    def __init__(self, state: _RemoteProxyState) -> None:
        self._state = state

    def set(self) -> None:
        self._state._request("POST", "release", {})


class _RemoteProxyState:
    """Test control routed through docker exec, never through a host port."""

    def __init__(
        self,
        channel: str,
        control_request: Callable[[str, str, str, str, dict[str, Any]], dict[str, Any]],
    ) -> None:
        if channel not in {"dispatch", "callback", "execution"}:
            raise ValueError("unsupported R11 proxy channel")
        self.channel = channel
        self.token = ""
        self.control_request = control_request
        self.release = _RemoteRelease(self)

    def configure(self, token: str) -> None:
        self.token = token

    def _request(self, method: str, action: str, payload: dict[str, Any] | None = None):
        if not self.token:
            raise RuntimeError("R11 proxy control is not configured")
        return self.control_request(self.channel, method, action, self.token, payload or {})

    def arm(
        self,
        mode: str,
        *,
        scenario: str | None = None,
        expected_path: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {"mode": mode}
        if scenario is not None:
            payload["scenario"] = scenario
        if expected_path is not None:
            payload["expected_path"] = expected_path
        self._request("POST", "arm", payload)

    def set_api_generation(self, generation: str | None) -> None:
        self._request("POST", "set-api-generation", {"generation": generation})

    def wait_reached(self, timeout: float = 30.0) -> None:
        result = self._request("POST", "wait-reached", {"timeout": timeout})
        if result.get("reached") is not True:
            raise AssertionError("R11 fault barrier was not reached within 30 seconds")

    def wait_for_duplicate_response(
        self,
        result_id: str,
        timeout: float,
        *,
        api_generation: str | None = None,
        body_sha256: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {"result_id": result_id, "timeout": timeout}
        if api_generation is not None:
            payload["api_generation"] = api_generation
        if body_sha256 is not None:
            payload["body_sha256"] = body_sha256
        result = self._request(
            "POST", "wait-callback-duplicate", payload
        )
        if result.get("matched") is not True:
            safe = _safe_callback_observations(self.snapshot()["observations"])
            raise AssertionError(
                "R11 exact callback duplicate was not observed before the bounded deadline; "
                f"safe_observations={safe!r}"
            )

    def snapshot(self) -> dict[str, Any]:
        result = self._request("GET", "state")
        observations = result.get("observations")
        if type(observations) is not list or any(type(item) is not dict for item in observations):
            raise RuntimeError("R11 proxy control returned invalid observations")
        observation_count = result.get("observation_count")
        truncated = result.get("observations_truncated")
        first_hash = result.get("body_sha256_first")
        hashes_consistent = result.get("body_sha256_consistent")
        if (type(observation_count) is not int or observation_count < len(observations)
                or type(truncated) is not bool or type(hashes_consistent) is not bool
                or truncated != (observation_count > len(observations))
                or (first_hash is not None and type(first_hash) is not str)):
            raise RuntimeError("R11 proxy control returned invalid observation summary")
        return {
            "observations": [dict(item) for item in observations],
            "observation_count": observation_count,
            "observations_truncated": truncated,
            "body_sha256_first": first_hash,
            "body_sha256_consistent": hashes_consistent,
        }


def _post_json(url: str, *, token: str, key: str, body: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    request = Request(
        url,
        data=raw,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Idempotency-Key": key,
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        value = json.loads(response.read(_MAX_PROXY_BODY + 1))
        if type(value) is not dict:
            raise AssertionError("Jobs API response was not an object")
        value["_http_status"] = response.status
        return value


class _R11Runtime:
    def __init__(self) -> None:
        if os.environ.get("GITHUB_ACTIONS") != "true":
            raise RuntimeError("R11 process-kill tests are restricted to GitHub-hosted CI")
        if platform.system() != "Linux":
            raise RuntimeError("R11 process-kill tests require the approved Linux runner")
        self.tested_sha = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        self.tested_tree = subprocess.check_output(
            ["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, text=True
        ).strip()
        expected_checkout = os.environ.get("R11_EXPECTED_CHECKOUT_SHA")
        if expected_checkout != self.tested_sha:
            raise RuntimeError("R11 runner checkout does not match the exact tested commit SHA")
        self.source_sha = os.environ.get("R11_EXPECTED_SOURCE_SHA", "")
        if not self.source_sha:
            raise RuntimeError("R11 source commit SHA was not supplied by the CI event")
        self.source_tree = subprocess.check_output(
            ["git", "rev-parse", f"{self.source_sha}^{{tree}}"], cwd=ROOT, text=True
        ).strip()
        if self.source_sha != self.tested_sha:
            commit_object = subprocess.check_output(
                ["git", "cat-file", "-p", self.tested_sha], cwd=ROOT, text=True
            )
            parents = [line[7:] for line in commit_object.splitlines() if line.startswith("parent ")]
            if len(parents) != 2 or parents[1] != self.source_sha:
                raise RuntimeError(
                    "R11 source provenance mismatch: "
                    f"source={self.source_sha}; tested={self.tested_sha}; parents={','.join(parents)}"
                )
        if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
            raise RuntimeError("R11 runner checkout must be clean")

        self.project = f"gpm-r11-{uuid4().hex}"
        self.directory = Path(tempfile.mkdtemp(prefix="gpm-r11-")).resolve()
        self.evidence_dir = Path(os.environ["R11_EVIDENCE_DIR"]).resolve()
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.env_file: Path | None = None
        self.created = False
        self.env_values: dict[str, str] = {}
        self.image_env = {
            "GPM_IMAGE_NAMESPACE": f"gpu-marketplace-r11/{self.project}",
            "GPM_IMAGE_TAG": "local",
            "GPM_PULL_POLICY": "build",
            "GPM_SOURCE_SHA": self.source_sha,
        }
        self.safe_values: dict[str, str] = {}
        self.worker_id = self.worker_user_id = self.client_id = ""
        self.worker_login = self.client_login = self.password = ""
        self.worker_token = self.client_token = ""
        self.secondary_worker_id = ""
        self.secondary_worker_login = ""
        self.secondary_worker_password = ""
        self.secondary_worker_token = ""
        self.api_port = self.postgres_port = 0
        self.submit_proxy_port = 0
        self.dispatch_state = _RemoteProxyState("dispatch", self._proxy_control_request)
        self.callback_state = _RemoteProxyState("callback", self._proxy_control_request)
        self.execution_state = _RemoteProxyState("execution", self._proxy_control_request)
        self.submit_state = _ProxyState()
        self.proxies: list[_FaultProxy] = []
        self.private_seed_b64 = ""
        self.results: list[dict[str, Any]] = []
        self.profile_limits: dict[str, Any] = {}

    def start(self) -> None:
        used: set[int] = set()
        self.api_port = available_port(used)
        self.postgres_port = available_port(used)
        self.submit_proxy_port = available_port(used)
        proxy_control_token = secrets.token_urlsafe(32)
        self.secondary_worker_id = str(uuid4())
        self.secondary_worker_login = f"r11-secondary-{uuid4().hex}"
        self.secondary_worker_password = secrets.token_urlsafe(30)

        bundle = self.directory / "signer-bundle.json"
        bundle.write_text("{}", encoding="utf-8")
        bundle.chmod(stat.S_IRUSR | stat.S_IWUSR)
        secondary_bundle = self.directory / "secondary-signer-bundle.json"
        secondary_bundle.write_text("{}", encoding="utf-8")
        secondary_bundle.chmod(stat.S_IRUSR | stat.S_IWUSR)
        manager_profile = json.loads(
            (ROOT / "docs/development/handoffs/phase2/manifests/manager.test-profile.json")
            .read_text(encoding="utf-8")
        )
        manager_profile["outbox"]["base_url"] = "http://r11-proxy:8080"
        self.profile_limits = {
            "resource_capacity": dict(manager_profile["resource_budget"]["capacity"]),
            "outbox_reservation": dict(manager_profile["resource_budget"]["reservations"]["outbox"]),
            "general_executor": dict(manager_profile["executors"]["general"]),
            "outbox_scan_limit": manager_profile["outbox"]["scan_limit"],
        }
        simulator_profile = json.loads(
            (ROOT / "docs/development/handoffs/phase2/manifests/simulator-runtime.test-profile.json")
            .read_text(encoding="utf-8")
        )
        simulator_profile["callback_url"] = "http://r11-proxy:8080/internal/v1/results/callback"
        manager_path = self.directory / "manager.test-profile.json"
        simulator_path = self.directory / "simulator.test-profile.json"
        manager_path.write_text(json.dumps(manager_profile), encoding="utf-8")
        simulator_path.write_text(json.dumps(simulator_profile), encoding="utf-8")
        _make_container_readable_profile(manager_path)
        _make_container_readable_profile(simulator_path)

        owner_password = secrets.token_hex(32)
        api_password = secrets.token_hex(32)
        manager_password = secrets.token_hex(32)
        purge_password = secrets.token_hex(32)
        provision_password = secrets.token_urlsafe(32)
        manager_token = secrets.token_urlsafe(32)
        callback_token = secrets.token_urlsafe(32)
        database = "gpu_marketplace_r11"
        owner_url = f"postgresql+psycopg://gpu_marketplace:{owner_password}@postgres:5432/{database}"
        api_url = f"postgresql+psycopg://gpm_api_app:{api_password}@postgres:5432/{database}"
        manager_url = f"postgresql+psycopg://gpm_manager_app:{manager_password}@postgres:5432/{database}"
        purge_url = f"postgresql+psycopg://gpm_purge_app:{purge_password}@postgres:5432/{database}"
        self.env_file = make_smoke_env_file({
            "API_HOST_PORT": self.api_port,
            "POSTGRES_HOST_PORT": self.postgres_port,
            "POSTGRES_DB": database,
            "POSTGRES_USER": "gpu_marketplace",
            "POSTGRES_PASSWORD": owner_password,
            "GPU_MARKETPLACE_API_DATABASE_URL": api_url,
            "GPU_MARKETPLACE_MANAGER_DATABASE_URL": manager_url,
            "GPU_MARKETPLACE_PURGE_DATABASE_URL": purge_url,
            "GPU_MARKETPLACE_JWT_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_LISTING_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_JOBS_CURSOR_SECRET": secrets.token_hex(32),
            "GPU_MARKETPLACE_MANAGER_DISPATCH_TOKEN": manager_token,
            "SIMULATOR_CALLBACK_TOKEN": callback_token,
            "R11_PROXY_CONTROL_TOKEN": proxy_control_token,
            "R11_SECONDARY_WORKER_ID": self.secondary_worker_id,
            "R11_SECONDARY_SIGNER_BUNDLE_HOST_PATH": str(secondary_bundle),
            "SIMULATOR_SIGNER_BUNDLE_HOST_PATH": str(bundle),
            "GPU_MARKETPLACE_CORS_ORIGINS": '["http://localhost:5173"]',
            "R11_MANAGER_PROFILE": str(manager_path),
            "R11_SIMULATOR_PROFILE": str(simulator_path),
        })
        self.env_values = read_env_values(self.env_file)
        self.safe_values = dict(self.env_values)
        self.safe_values.update({
            "GPU_MARKETPLACE_MIGRATION_DATABASE_URL": owner_url,
            "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL":
                f"postgresql+psycopg://gpm_provision_app:{provision_password}@postgres:5432/{database}",
            "R11_OWNER_PASSWORD": owner_password,
            "R11_API_PASSWORD": api_password,
            "R11_MANAGER_PASSWORD": manager_password,
            "R11_PURGE_PASSWORD": purge_password,
            "R11_PROVISION_PASSWORD": provision_password,
            "R11_MANAGER_TOKEN": manager_token,
            "R11_CALLBACK_TOKEN": callback_token,
            "R11_PROXY_CONTROL_TOKEN": proxy_control_token,
        })

        self.dispatch_state.configure(proxy_control_token)
        self.callback_state.configure(proxy_control_token)
        self.execution_state.configure(proxy_control_token)
        self.proxies = [
            _FaultProxy(port=self.submit_proxy_port, upstream_port=self.api_port,
                        state=self.submit_state, bind_host="127.0.0.1"),
        ]
        if any(docker_resource_ids(self.project)):
            raise RuntimeError("Refusing to use an existing Docker resource with the unique R11 project label")
        rendered = self._compose("config", "--format", "json")
        self._require(rendered, "isolated R11 Compose configuration")
        config = json.loads(rendered.stdout)
        if set(config.get("services", {})) != R11_SERVICES | {"r11-proxy", "frontend"}:
            raise RuntimeError("R11 Compose project has an unexpected service set")
        simulator_envs = (
            config["services"]["simulator"].get("environment", {}),
            config["services"]["simulator-secondary"].get("environment", {}),
        )
        if any("DATABASE_URL" in str(name) for env in simulator_envs for name in env):
            raise RuntimeError("Simulator Compose service must not receive database credentials")
        self.created = True

        self._require(self._compose("up", "--detach", "--wait", "--wait-timeout", "120", "postgres"),
                      "unique disposable PostgreSQL startup")
        self._require(self._compose(
            "run", "--rm", "--no-deps", "--env", "GPU_MARKETPLACE_MIGRATION_DATABASE_URL",
            "--env", "GPU_MARKETPLACE_API_DB_PASSWORD", "--env", "GPU_MARKETPLACE_MANAGER_DB_PASSWORD",
            "api", "python", "-m", "gpu_marketplace.common.db_roles",
            process_env={
                "GPU_MARKETPLACE_MIGRATION_DATABASE_URL": owner_url,
                "GPU_MARKETPLACE_API_DB_PASSWORD": api_password,
                "GPU_MARKETPLACE_MANAGER_DB_PASSWORD": manager_password,
            },
        ), "disposable PostgreSQL runtime-role bootstrap")
        self._require(self._compose(
            "run", "--rm", "--no-deps", "--env", "GPU_MARKETPLACE_DATABASE_URL",
            "api", "python", "-m", "alembic", "upgrade", "head",
            process_env={"GPU_MARKETPLACE_DATABASE_URL": owner_url},
        ), "disposable PostgreSQL migrations")
        provision_disposable_purge_login(self.env_values, self.postgres_port, purge_password)
        self._require(self._compose("build", "api", "simulator"), "R11 API and Simulator image build")

        (self.worker_id, self.worker_user_id, self.client_id, self.worker_login,
         self.client_login, self.password) = _seed_accounts(self.env_values, self.postgres_port)
        secondary_user_id = str(uuid4())
        secondary_password_hash = ScryptPasswordHasher().hash_password(self.secondary_worker_password)
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO users (id, login_name, password_hash, status) "
                "VALUES (%s, %s, %s, 'ACTIVE')",
                (secondary_user_id, self.secondary_worker_login, secondary_password_hash),
            )
            cursor.execute(
                "INSERT INTO user_roles (user_id, role_code) VALUES (%s, 'WORKER')",
                (secondary_user_id,),
            )
            cursor.execute(
                "INSERT INTO workers (id, user_id, display_name) VALUES (%s, %s, %s)",
                (self.secondary_worker_id, secondary_user_id, "Disposable R11 Secondary Worker"),
            )
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
                cursor.execute(sql.SQL(
                    "CREATE ROLE {} WITH LOGIN INHERIT PASSWORD {} "
                    "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier("gpm_provision_app"), sql.Literal(provision_password)))
                cursor.execute("GRANT gpm_provision_rw TO gpm_provision_app")
        registration_url = (
            f"postgresql+psycopg://gpm_provision_app:{provision_password}@postgres:5432/{database}"
        )
        primary_key_id, primary_seed = self._register_test_signer(
            worker_id=self.worker_id,
            bundle_path=bundle,
            material_directory=self.directory / "primary-worker",
            registration_url=registration_url,
        )
        self.private_seed_b64 = base64.urlsafe_b64encode(primary_seed).rstrip(b"=").decode("ascii")
        secondary_key_id, secondary_seed = self._register_test_signer(
            worker_id=self.secondary_worker_id,
            bundle_path=secondary_bundle,
            material_directory=self.directory / "secondary-worker",
            registration_url=registration_url,
        )
        self._require(self._compose(
            "up", "--no-build", "--detach", "--wait", "--wait-timeout", "240",
            "api", "manager", "simulator", "simulator-secondary",
        ), "isolated API, Manager, Simulator and PostgreSQL startup")
        services = parse_compose_ps_json_lines(
            self._require(self._compose("ps", "--format", "json"), "R11 service inventory").stdout
        )
        names = {
            str(item.get("Service") or str(item.get("Name", "")).removeprefix(f"{self.project}-"))
            for item in services
        }
        if names != R11_SERVICES | {"r11-proxy"} or any(item.get("State") != "running" for item in services):
            raise RuntimeError("R11 project does not contain its exact running service inventory")
        self._assert_isolated_resource_labels()
        self._require(self._compose(
            "exec", "--no-TTY", "--env", "R11_PROBE_WORKER_ID",
            "--env", "R11_PROBE_KEY_ID",
            "manager", "python", "-c", _MANAGER_SIGNER_PROBE,
            process_env={
                "R11_PROBE_WORKER_ID": self.worker_id,
                "R11_PROBE_KEY_ID": primary_key_id,
            },
        ), "Manager-to-Simulator signer proof preflight")
        self._require(self._compose(
            "exec", "--no-TTY", "--env", "R11_PROBE_WORKER_ID",
            "--env", "R11_PROBE_KEY_ID",
            "manager", "python", "-c", _MANAGER_SIGNER_PROBE,
            process_env={
                "R11_PROBE_WORKER_ID": self.secondary_worker_id,
                "R11_PROBE_KEY_ID": secondary_key_id,
            },
        ), "Manager-to-secondary-Simulator signer proof preflight")
        api_base = self.api_base
        expect_http_status(api_base + "/health/ready", 200)
        self.worker_token = _login(api_base, self.worker_login, self.password)
        self.client_token = _login(api_base, self.client_login, self.password)
        self.secondary_worker_token = _login(
            api_base, self.secondary_worker_login, self.secondary_worker_password
        )
        self.safe_values.update({
            "R11_WORKER_TOKEN": self.worker_token,
            "R11_CLIENT_TOKEN": self.client_token,
            "R11_PRIVATE_SEED_HEX": primary_seed.hex(),
            "R11_SECONDARY_WORKER_TOKEN": self.secondary_worker_token,
            "R11_SECONDARY_WORKER_PASSWORD": self.secondary_worker_password,
            "R11_SECONDARY_PRIVATE_SEED_HEX": secondary_seed.hex(),
        })

    def _register_test_signer(
        self, *, worker_id: str, bundle_path: Path, material_directory: Path,
        registration_url: str,
    ) -> tuple[str, bytes]:
        material_directory.mkdir(parents=True, exist_ok=True)
        material, private_seed, public_key, key_id = _make_registration_material(
            material_directory, worker_id
        )
        register = self._compose(
            "run", "--rm", "--no-deps", "--volume", f"{material}:/run/key/registration.json:ro",
            "--env", "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL",
            "--env", "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE",
            "api", "python", "-m", "gpu_marketplace.key_provisioning", "register",
            "--lock-timeout-ms", "1000", "--statement-timeout-ms", "5000",
            "--bundle", "/run/key/registration.json",
            process_env={
                "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL": registration_url,
                "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE": "gpm_provision_app",
            },
        )
        self._require(register, "test-only signer registration")
        outcome = json.loads(register.stdout.strip().splitlines()[-1]).get("outcome")
        if outcome not in {"REGISTERED", "ALREADY_REGISTERED"}:
            raise RuntimeError("Disposable signer registration did not commit")
        _write_signer_bundle(
            bundle_path, worker_id=worker_id, key_id=key_id, public_key=public_key,
            seed=private_seed, outcome=outcome,
        )
        return key_id, private_seed

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    def _compose(self, *args: str, process_env: dict[str, str] | None = None):
        assert self.env_file is not None
        merged = {**self.image_env, **(process_env or {})}
        return compose(self.env_file, self.project, *args, extra_overlays=OVERLAYS, process_env=merged)

    def _proxy_control_request(
        self, channel: str, method: str, action: str, token: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if channel not in {"dispatch", "callback", "execution"} or action not in {
            "arm", "release", "wait-reached", "wait-callback-duplicate", "state",
            "set-api-generation",
        }:
            raise RuntimeError("unsupported R11 proxy control operation")
        url = f"http://127.0.0.1:8081/__r11/control/v1/{channel}/{action}"
        result = self._compose(
            "exec", "--no-TTY",
            "--env", "R11_PROXY_CONTROL_URL",
            "--env", "R11_PROXY_CONTROL_TOKEN",
            "--env", "R11_PROXY_CONTROL_METHOD",
            "--env", "R11_PROXY_CONTROL_PAYLOAD",
            "r11-proxy", "python", "-c", _PROXY_CONTROL_PROBE,
            process_env={
                "R11_PROXY_CONTROL_URL": url,
                "R11_PROXY_CONTROL_TOKEN": token,
                "R11_PROXY_CONTROL_METHOD": method,
                "R11_PROXY_CONTROL_PAYLOAD": json.dumps(payload, separators=(",", ":")),
            },
        )
        self._require(result, "isolated R11 proxy control command")
        try:
            value = json.loads(result.stdout.splitlines()[-1])
            status = value["status"]
            body = value["body"]
        except (IndexError, KeyError, TypeError, ValueError):
            raise RuntimeError("R11 proxy control command returned invalid output") from None
        if type(status) is not int or status < 200 or status >= 300:
            raise RuntimeError("R11 proxy control command failed")
        if type(body) is not dict:
            raise RuntimeError("R11 proxy control returned an invalid response")
        return body

    def _require(self, result: subprocess.CompletedProcess[str], label: str):
        if result.returncode:
            output = sanitize_diagnostics(result.stdout + result.stderr, self.safe_values)
            raise RuntimeError(f"{label} failed with exit {result.returncode}: {output[-4000:]}")
        return result

    def _assert_isolated_resource_labels(self) -> None:
        containers, networks, volumes = docker_resource_ids(self.project)
        if not containers or not networks or not volumes:
            raise AssertionError("R11 disposable project resources lack expected Compose labels")
        inspected = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={self.project}"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        if inspected.returncode or set(inspected.stdout.split()) != set(containers):
            raise AssertionError("R11 container inventory escaped its unique Compose project label")

    def _listing_and_job(self, *, duration: int = 5) -> tuple[str, str, dict[str, Any]]:
        listing_id = self.create_listing()
        reputation_before = self._worker_reputation(self.worker_id)
        key = f"r11-{uuid4()}"
        payload = {"listing_id": listing_id, "gpu_count": 1, "duration_seconds": duration}
        response = _post_json(
            self.api_base + "/api/v1/jobs", token=self.client_token, key=key, body=payload
        )
        job_id = response.get("id")
        if type(job_id) is not str or response.get("_http_status") != 201:
            raise AssertionError("R11 Job admission did not create one Job")
        return listing_id, job_id, {
            "key": key,
            "payload": payload,
            "reputation_before": reputation_before,
        }

    def _job_state(self, job_id: str) -> dict[str, Any] | None:
        query = """
            SELECT j.status, j.failure_reason, j.started_at, a.attempt_id, a.finish_due_at,
                   a.hard_deadline_at, o.event_id, o.state, o.repair_count,
                   (SELECT count(*) FROM execution_attempts x WHERE x.job_id=j.id),
                   (SELECT count(*) FROM allocations x WHERE x.job_id=j.id),
                   (SELECT count(*) FROM execution_outbox x JOIN execution_attempts y
                     ON y.attempt_id=x.attempt_id WHERE y.job_id=j.id),
                   (SELECT count(*) FROM result_inbox x WHERE x.bound_job_id=j.id),
                   (SELECT count(*) FROM signed_results x WHERE x.job_id=j.id),
                   (SELECT count(*) FROM job_reputation_contributions x WHERE x.job_id=j.id),
                   (SELECT count(*) FROM simulation_references x WHERE x.job_id=j.id),
                   (SELECT max(x.state) FROM allocations x WHERE x.job_id=j.id),
                   (SELECT max(x.state) FROM result_inbox x WHERE x.bound_job_id=j.id),
                   j.id, j.listing_id, j.worker_id, j.terminal_at,
                   al.listing_id, al.gpu_count, al.released_at,
                   l.total_gpu_count, l.allocated_gpu_count,
                   COALESCE((SELECT sum(x.gpu_count) FROM allocations x
                             WHERE x.listing_id=l.id AND x.state='ACTIVE'), 0),
                   (SELECT count(*) FROM allocations x
                    WHERE x.listing_id=l.id AND x.state='ACTIVE'),
                   o.delivery_attempts, o.acked_at,
                   (SELECT max(c.effective_category) FROM job_reputation_contributions c WHERE c.job_id=j.id),
                   COALESCE((SELECT a.successful_jobs FROM worker_reputation_aggregates a
                             WHERE a.worker_id=j.worker_id), 0),
                   COALESCE((SELECT a.worker_fault_jobs FROM worker_reputation_aggregates a
                             WHERE a.worker_id=j.worker_id), 0),
                   (SELECT x.result_id FROM result_inbox x WHERE x.bound_job_id=j.id LIMIT 1),
                   (SELECT max(x.received_at) FROM result_inbox x WHERE x.bound_job_id=j.id)
              FROM jobs j
              JOIN gpu_listings l ON l.id=j.listing_id
              LEFT JOIN execution_attempts a ON a.job_id=j.id
              LEFT JOIN execution_outbox o ON o.attempt_id=a.attempt_id
              LEFT JOIN allocations al ON al.job_id=j.id
             WHERE j.id=%s
        """
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(query, (job_id,))
            row = cursor.fetchone()
        if row is None:
            return None
        keys = (
            "job_status", "job_failure_reason", "started_at", "attempt_id", "finish_due_at", "hard_deadline_at",
            "event_id", "outbox_state", "repair_count", "attempt_count", "allocation_count",
            "outbox_count", "inbox_count", "signed_result_count", "reputation_count", "reference_count",
            "allocation_state", "inbox_state", "job_id", "job_listing_id", "worker_id", "terminal_at",
            "allocation_listing_id", "allocation_gpu_count", "allocation_released_at", "listing_total_gpu_count",
            "listing_allocated_gpu_count", "listing_active_gpu_sum", "listing_active_allocation_count",
            "outbox_delivery_attempts", "outbox_acked_at", "reputation_category",
            "reputation_successful_jobs", "reputation_worker_fault_jobs", "result_id",
            "inbox_received_at",
        )
        return dict(zip(keys, row, strict=True))

    def _database_clock(self) -> datetime:
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            value = cursor.fetchone()[0]
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise AssertionError("R11 PostgreSQL clock did not return an aware timestamp")
        return value

    def _project_volumes(self) -> tuple[str, ...]:
        return docker_resource_ids(self.project)[2]

    def _wait_job_states(
        self,
        job_ids: tuple[str, ...],
        predicate: Callable[[tuple[dict[str, Any] | None, ...]], bool],
        *,
        timeout: float,
        description: str,
    ) -> tuple[dict[str, Any] | None, ...]:
        deadline = time.monotonic() + timeout
        last: tuple[dict[str, Any] | None, ...] = ()
        while time.monotonic() < deadline:
            last = tuple(self._job_state(job_id) for job_id in job_ids)
            if predicate(last):
                return last
            threading.Event().wait(0.1)
        self._write_case({
            "case": description,
            "status": "FAIL",
            "last_states": [self._json_state(state) for state in last],
        })
        raise AssertionError(f"Timed out waiting for authoritative PostgreSQL state: {description}")

    def _worker_reputation(self, worker_id: str) -> dict[str, int]:
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT COALESCE(successful_jobs, 0), COALESCE(worker_fault_jobs, 0) "
                "FROM worker_reputation_aggregates WHERE worker_id=%s",
                (worker_id,),
            )
            row = cursor.fetchone()
        return {"successful_jobs": row[0], "worker_fault_jobs": row[1]} if row else {
            "successful_jobs": 0, "worker_fault_jobs": 0,
        }

    def _submission_count(self, idempotency_key: str) -> int:
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM jobs WHERE client_id=%s AND idempotency_key=%s",
                (self.client_id, idempotency_key),
            )
            row = cursor.fetchone()
        if row is None:
            raise AssertionError("R11 idempotency count query returned no result")
        return row[0]

    def _verify_signed_result_and_reference(self, job_id: str, state: dict[str, Any]) -> dict[str, Any]:
        query = """
            -- The accepted envelope is parsed by the canonical V1 parser below; do not derive
            -- trusted key identity from a separate JSON representation.
            SELECT i.id, i.result_id, i.envelope_sha256, i.original_envelope_raw,
                   i.bound_job_id, i.bound_attempt_id, j.worker_id, j.listing_id,
                   a.attempt_id, sr.result_id, sr.attempt_id, sr.worker_id, sr.listing_id,
                   sr.original_envelope_raw
              FROM result_inbox i
              JOIN jobs j ON j.id=i.bound_job_id
              JOIN execution_attempts a ON a.job_id=i.bound_job_id AND a.attempt_id=i.bound_attempt_id
              JOIN signed_results sr ON sr.job_id=j.id
             WHERE i.bound_job_id=%s AND i.state='ACCEPTED'
        """
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(query, (job_id,))
            rows = cursor.fetchall()
        if len(rows) != 1:
            raise AssertionError("R210 signed-result verification requires one accepted Inbox row")
        (
            inbox_id, result_id, envelope_sha256, envelope_raw, bound_job_id, bound_attempt_id,
            worker_id, listing_id, attempt_id, stored_result_id, stored_attempt_id, stored_worker_id,
            stored_listing_id, stored_envelope_raw,
        ) = rows[0]
        profile = json.loads(
            (ROOT / "docs/development/handoffs/phase2/manifests/manager.test-profile.json")
            .read_text(encoding="utf-8")
        )
        limits = profile["finalization"]
        if (
            stored_envelope_raw != envelope_raw
            or stored_result_id != result_id
            or stored_attempt_id != attempt_id
            or stored_worker_id != worker_id
            or stored_listing_id != listing_id
            or str(bound_job_id) != job_id
            or str(bound_attempt_id) != str(attempt_id)
            or str(attempt_id) != str(state["attempt_id"])
            or str(listing_id) != str(state["job_listing_id"])
            or str(worker_id) != str(state["worker_id"])
        ):
            raise AssertionError("R210 retained signed evidence does not bind to the original Job/Attempt")
        key_id = read_signed_key_id_v1(
            bytes(envelope_raw),
            envelope_sha256=bytes(envelope_sha256),
            max_bytes=limits["max_bytes"],
            max_depth=limits["max_depth"],
        )
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT key_id, worker_id, public_key_raw, retired_at "
                "FROM worker_public_keys WHERE key_id=%s",
                (key_id,),
            )
            key_row = cursor.fetchone()
        if key_row is None:
            raise AssertionError("R210 verifier could not resolve the retained trusted signing key")
        trusted_key = TrustedWorkerKeyV1(
            key_id=key_row[0], worker_id=key_row[1],
            public_key_raw=bytes(key_row[2]), retired_at=key_row[3],
        )
        binding = TrustedInboxBindingV1(
            inbox_id=inbox_id,
            result_id=result_id,
            envelope_sha256=bytes(envelope_sha256),
            job_id=bound_job_id,
            attempt_id=bound_attempt_id,
            worker_id=worker_id,
            listing_id=listing_id,
        )
        receipt = verify_signed_result_v1(
            bytes(envelope_raw), binding=binding, key=trusted_key,
            max_bytes=limits["max_bytes"], max_depth=limits["max_depth"],
        )
        if type(receipt) is not VerifiedV1Receipt:
            raise AssertionError("R210 accepted result did not pass the production Signed Result V1 verifier")
        business = __import__("simulator_runtime_smoke")._business_state(
            self.env_values, self.postgres_port, job_id
        )
        if business is None or (receipt.outcome, receipt.failure_reason) != (business[10], business[11]):
            raise AssertionError("R210 authentic signed outcome differs from the protected deterministic reference")
        if not _business_state_matches_reference(business):
            raise AssertionError("R210 terminal Job mapping differs from the protected deterministic reference")
        return {
            "signature_verified_by_production_v1_verifier": True,
            "trusted_key_binding_verified": True,
            "original_job_attempt_binding_verified": True,
            "protected_reference_outcome_match": True,
            "job_id": str(receipt.job_id),
            "attempt_id": str(receipt.attempt_id),
            "event_id": str(state["event_id"]),
            "worker_id": str(receipt.worker_id),
            "listing_id": str(receipt.listing_id),
            "result_id": str(receipt.result_id),
            "outcome": receipt.outcome,
            "failure_reason": receipt.failure_reason,
            "envelope_sha256": receipt.envelope_sha256.hex(),
            "signed_payload_sha256": hashlib.sha256(receipt.payload_jcs_raw).hexdigest(),
            "signature_sha256": hashlib.sha256(receipt.signature_raw).hexdigest(),
        }

    def _assert_once_only_business_effects(
        self, state: dict[str, Any], *, reputation_before: dict[str, int],
        signed_result_verification: dict[str, Any],
    ) -> dict[str, Any]:
        checks = {
            "terminal_job_status": state["job_status"] in {"COMPLETED", "FAILED"},
            "terminal_at": state["terminal_at"] is not None,
            "attempt_count": state["attempt_count"] == 1,
            "allocation_count": state["allocation_count"] == 1,
            "outbox_count": state["outbox_count"] == 1,
            "inbox_count": state["inbox_count"] == 1,
            "signed_result_count": state["signed_result_count"] == 1,
            "reputation_count": state["reputation_count"] == 1,
            "reference_count": state["reference_count"] == 1,
            "outbox_state_settled": state["outbox_state"] in {"ACKED", "EXHAUSTED"},
            "inbox_state": state["inbox_state"] == "ACCEPTED",
            "allocation_state": state["allocation_state"] == "RELEASED",
            "allocation_released_at": state["allocation_released_at"] is not None,
            "listing_capacity_matches_active_allocations": (
                state["listing_allocated_gpu_count"] == state["listing_active_gpu_sum"]
            ),
            "listing_allocated_gpu_count_zero": state["listing_allocated_gpu_count"] == 0,
            "listing_active_gpu_sum_zero": state["listing_active_gpu_sum"] == 0,
            "listing_active_allocation_count_zero": state["listing_active_allocation_count"] == 0,
            "listing_capacity_not_exceeded": (
                state["listing_allocated_gpu_count"] <= state["listing_total_gpu_count"]
            ),
        }
        failed = [name for name, passed in checks.items() if not passed]
        if failed:
            raise AssertionError(
                "R210 once-only terminal, release, capacity, Inbox or Outbox invariant failed: "
                + ", ".join(failed)
            )
        if (
            type(signed_result_verification) is not dict
            or signed_result_verification.get("signature_verified_by_production_v1_verifier") is not True
            or signed_result_verification.get("protected_reference_outcome_match") is not True
        ):
            raise AssertionError("R210 reputation expectation requires the accepted signed protected outcome")
        try:
            decision = classify_verified_values(
                signed_result_verification.get("outcome"),
                signed_result_verification.get("failure_reason"),
            )
        except (TypeError, ValueError):
            raise AssertionError("R210 accepted signed protected outcome is invalid") from None
        if (
            state["job_status"] != decision.job_status
            or state["job_failure_reason"] != decision.job_failure_reason
            or state["reputation_category"] != decision.contribution_category
        ):
            raise AssertionError("R210 terminal or reputation category differs from the accepted signed outcome")
        delta = {
            "successful_jobs": state["reputation_successful_jobs"] - reputation_before["successful_jobs"],
            "worker_fault_jobs": state["reputation_worker_fault_jobs"] - reputation_before["worker_fault_jobs"],
        }
        expected_delta = {
            "SUCCESS": {"successful_jobs": 1, "worker_fault_jobs": 0},
            "WORKER_FAULT": {"successful_jobs": 0, "worker_fault_jobs": 1},
            "NONE": {"successful_jobs": 0, "worker_fault_jobs": 0},
        }.get(decision.contribution_category)
        if expected_delta is None or delta != expected_delta:
            raise AssertionError("R210 reputation aggregate delta did not match the one durable contribution")
        return {
            "allocation_rows": state["allocation_count"],
            "released_once": True,
            "capacity_matches_active_allocations": True,
            "final_allocated_gpu_count": state["listing_allocated_gpu_count"],
            "terminal_effect_count": 1,
            "outbox_effect_count": state["outbox_count"],
            "outbox_state": state["outbox_state"],
            "accepted_receipt_count": state["inbox_count"],
            "reputation_contribution_count": state["reputation_count"],
            "reputation_category": state["reputation_category"],
            "reputation_aggregate_delta": delta,
            "protected_outcome": signed_result_verification["outcome"],
            "protected_failure_reason": signed_result_verification["failure_reason"],
        }

    def _assert_durable_runnable(
        self, state: dict[str, Any] | None, *, job_id: str, listing_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if state is None:
            raise AssertionError("R11 recovery predicate has no durable Job row")
        predicates = {
            "job_identity": str(state["job_id"]) == job_id,
            "listing_mapping": str(state["job_listing_id"]) == listing_id,
            "running_status": state["job_status"] == "RUNNING",
            "nonterminal": state["terminal_at"] is None,
            "started": state["started_at"] is not None,
            "one_attempt": state["attempt_count"] == 1,
            "one_allocation": state["allocation_count"] == 1,
            "one_outbox": state["outbox_count"] == 1,
            "no_inbox": state["inbox_count"] == 0,
            "no_signed_result": state["signed_result_count"] == 0,
            "no_reputation": state["reputation_count"] == 0,
            "one_reference": state["reference_count"] == 1,
            "active_allocation": state["allocation_state"] == "ACTIVE",
            "allocation_listing_mapping": str(state["allocation_listing_id"]) == listing_id,
            "allocation_gpu_count": state["allocation_gpu_count"] == 1,
            "outbox_state": state["outbox_state"] in {"PENDING", "CLAIMED", "ACKED"},
            "listing_allocated_count": state["listing_allocated_gpu_count"] == 1,
            "listing_active_gpu_sum": state["listing_active_gpu_sum"] == 1,
            "listing_active_allocation_count": state["listing_active_allocation_count"] == 1,
            "capacity_accounting": state["listing_allocated_gpu_count"] == state["listing_active_gpu_sum"],
            "capacity_bound": state["listing_allocated_gpu_count"] <= state["listing_total_gpu_count"],
            "attempt_identity": state["attempt_id"] is not None,
            "event_identity": state["event_id"] is not None,
            "finish_deadline_present": state["finish_due_at"] is not None,
            "hard_deadline_pair": (
                state["finish_due_at"] is not None
                and state["hard_deadline_at"] == state["finish_due_at"] + timedelta(seconds=120)
            ),
        }
        failed = [name for name, passed in predicates.items() if not passed]
        if failed:
            self._write_case({
                "case": "R11 durable runnable predicate diagnostic",
                "status": "FAIL",
                "job_id": job_id,
                "listing_id": listing_id,
                "failed_predicates": failed,
                "state": self._json_state(state),
            })
            raise AssertionError(
                "R11 durable recovery predicate did not establish one runnable original Attempt; "
                f"failed predicates: {', '.join(failed)}"
            )
        if self._submission_count(idempotency_key) != 1:
            self._write_case({
                "case": "R11 durable runnable predicate diagnostic",
                "status": "FAIL",
                "job_id": job_id,
                "listing_id": listing_id,
                "failed_predicates": ["idempotent_admission_count"],
                "state": self._json_state(state),
            })
            raise AssertionError(
                "R11 recovery predicate did not establish one runnable original Attempt; "
                "failed predicates: idempotent_admission_count"
            )
        return {
            "job_identity_match": True,
            "listing_mapping_match": True,
            "attempt_identity_present": True,
            "attempt_count": state["attempt_count"],
            "event_identity_present": True,
            "outbox_count": state["outbox_count"],
            "outbox_state": state["outbox_state"],
            "dispatch_attempts": state["outbox_delivery_attempts"],
            "allocation_mapping_match": True,
            "active_allocation_count": state["listing_active_allocation_count"],
            "capacity_accounting_match": True,
            "terminal_effect_absent": state["terminal_at"] is None,
            "receipt_effect_absent": state["inbox_count"] == 0 and state["signed_result_count"] == 0,
            "reputation_effect_absent": state["reputation_count"] == 0,
            "reference_present": state["reference_count"] == 1,
            "idempotent_admission_count": 1,
            "deadline_pair_valid": True,
        }

    def _wait_for(self, job_id: str, predicate, *, timeout: float, description: str) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self._job_state(job_id)
            if last is not None and predicate(last):
                return last
            threading.Event().wait(0.2)
        self._write_case({"case": description, "status": "FAIL", "last_state": self._json_state(last)})
        raise AssertionError(f"Timed out waiting for authoritative PostgreSQL state: {description}")

    @staticmethod
    def _json_state(state: dict[str, Any] | None) -> dict[str, Any] | None:
        if state is None:
            return None
        return {
            key: value.isoformat() if isinstance(value, datetime) else str(value) if hasattr(value, "hex") else value
            for key, value in state.items()
        }

    def _wait_terminal(
        self, job_id: str, *, reputation_before: dict[str, int], timeout: float = 150
    ) -> dict[str, Any]:
        state = self._wait_terminal_outbox_settled(job_id, timeout=timeout)
        if state["job_status"] == "CANCELLED":
            raise AssertionError("R11 demo execution was unexpectedly cancelled")
        if state["attempt_count"] != 1 or state["allocation_count"] != 1 or state["outbox_count"] != 1:
            raise AssertionError("R11 duplicated durable attempt, allocation, or Outbox effect")
        if (state["inbox_count"] != 1 or state["signed_result_count"] != 1
                or state["reputation_count"] != 1 or state["reference_count"] != 1):
            raise AssertionError("R11 duplicated or omitted receipt, terminal result, or reputation effect")
        _assert_t16_postgres_invariants(self.env_values, self.postgres_port, job_id)
        business = __import__("simulator_runtime_smoke")._business_state(
            self.env_values, self.postgres_port, job_id
        )
        if not _business_state_matches_reference(business):
            raise AssertionError("R11 final signed result did not match its protected deterministic reference")
        state["signed_result_verification"] = self._verify_signed_result_and_reference(job_id, state)
        state["once_only_business_effects"] = self._assert_once_only_business_effects(
            state,
            reputation_before=reputation_before,
            signed_result_verification=state["signed_result_verification"],
        )
        return state

    def _wait_terminal_outbox_settled(self, job_id: str, *, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        terminal_statuses = {"COMPLETED", "FAILED", "CANCELLED"}
        settled_outbox_states = {"ACKED", "EXHAUSTED"}
        state = self._wait_for(
            job_id,
            lambda row: row["job_status"] in terminal_statuses,
            timeout=timeout,
            description=f"terminal:{job_id}",
        )
        if (state["job_status"] == "CANCELLED"
                or state["outbox_state"] in settled_outbox_states):
            return state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError("R210 terminal Job did not settle its dispatch Outbox in time")
        return self._wait_for(
            job_id,
            lambda row: row["job_status"] in terminal_statuses
            and row["outbox_state"] in settled_outbox_states,
            timeout=remaining,
            description="terminal result with settled Outbox",
        )

    @contextmanager
    def _paused_simulator_for_callback_restart(self) -> Iterator[Callable[[], None]]:
        self._pause("simulator")
        paused = True

        def resume_sender() -> None:
            nonlocal paused
            if not paused:
                return
            self.callback_state.release.set()
            self._unpause("simulator")
            paused = False

        try:
            yield resume_sender
        finally:
            resume_sender()

    def _service_pid(self, service: str) -> tuple[str, str]:
        if service not in {"api", "manager", "simulator", "postgres"}:
            raise ValueError("R11 may inspect only its API, Manager, Simulator, or PostgreSQL service")
        result = self._require(self._compose("ps", "--format", "json", service), f"inspect {service}")
        rows = parse_compose_ps_json_lines(result.stdout)
        if len(rows) != 1 or rows[0].get("Service") != service:
            raise AssertionError(f"R11 could not identify exactly one owned {service} container")
        container_id = rows[0].get("ID") or rows[0].get("ContainerID")
        if type(container_id) is not str:
            # Docker Compose v2 JSON uses ID; verify through a project-labelled query otherwise.
            ids = docker_resource_ids(self.project)[0]
            matching = [cid for cid in ids if cid.startswith(str(rows[0].get("ID", "")))]
            if len(matching) != 1:
                raise AssertionError("R11 container identity was not attributable to the unique project")
            container_id = matching[0]
        inspect = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Pid}} {{.State.Status}}", container_id],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        if inspect.returncode or not inspect.stdout.strip():
            raise AssertionError(f"R11 could not inspect owned {service} process")
        return container_id, inspect.stdout.strip()

    def _service_started_at(self, container_id: str) -> str:
        inspect = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.StartedAt}}", container_id],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        started_at = inspect.stdout.strip()
        if inspect.returncode or not started_at or started_at == "0001-01-01T00:00:00Z":
            raise AssertionError("R11 could not verify the test-owned service start generation")
        return started_at

    def _kill(self, service: str) -> dict[str, Any]:
        before_id, before_process = self._service_pid(service)
        kill_started = time.monotonic()
        wall = datetime.now(UTC).isoformat()
        result = self._require(
            self._compose("kill", "--signal", "SIGKILL", service),
            f"SIGKILL only the R11-owned {service} container",
        )
        if result.returncode:
            raise AssertionError("R11 scoped process termination failed")
        stopped = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Pid}} {{.State.Status}}", before_id],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        if stopped.returncode or not stopped.stdout.strip() or stopped.stdout.strip().endswith(" running"):
            raise AssertionError(f"R11 {service} process was not confirmed stopped after SIGKILL")
        kill_completed = time.monotonic()
        return {
            "service": service,
            "container_id": before_id,
            "process_before": before_process,
            "process_after_kill": stopped.stdout.strip(),
            "kill_wall_utc": wall,
            "kill_started_monotonic": kill_started,
            "kill_monotonic": kill_completed,
        }

    def _restart(self, service: str, *, wait_timeout: int = 120) -> tuple[str, str]:
        if type(wait_timeout) is not int or not 1 <= wait_timeout <= 120:
            raise ValueError("R11 restart wait must fit within the original 120-second bound")
        self._require(
            self._compose(
                "up", "--no-build", "--detach", "--wait", "--wait-timeout",
                str(wait_timeout), service,
            ),
            f"restart R11-owned {service} against the same disposable database",
        )
        if service == "api":
            self._wait_api_ready()
        elif service == "postgres":
            self._wait_for_postgres()
        return self._service_pid(service)

    def _wait_for_postgres(self, *, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        last_error: str | None = None
        while time.monotonic() < deadline:
            try:
                self._database_clock()
                return
            except OperationalError as error:
                last_error = type(error).__name__
            threading.Event().wait(0.2)
        raise AssertionError(
            "R11 disposable PostgreSQL did not accept owner reads after restart "
            f"within 30 seconds (last_error_type={last_error})"
        )

    def _signal_manager_and_wait(
        self, *, release_active_operation: Callable[[], None]
    ) -> dict[str, Any]:
        container_id, process_before = self._service_pid("manager")
        signal_started = time.monotonic()
        result = self._require(
            self._compose("kill", "--signal", "SIGTERM", "manager"),
            "send SIGTERM only to the R11-owned Manager container",
        )
        if result.returncode:
            raise AssertionError("R11 Manager SIGTERM request failed")
        release_active_operation()
        deadline = time.monotonic() + _R11_TEST_WATCHDOG_SECONDS
        last_status = "unknown"
        while time.monotonic() < deadline:
            inspected = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Pid}} {{.State.Status}}", container_id],
                cwd=ROOT, text=True, capture_output=True, check=False,
            )
            if inspected.returncode == 0 and inspected.stdout.strip():
                last_status = inspected.stdout.strip()
                if not last_status.endswith(" running"):
                    return {
                        "signal": "SIGTERM",
                        "container_id": container_id,
                        "process_before": process_before,
                        "process_after": last_status,
                        "shutdown_observed_monotonic_seconds": time.monotonic() - signal_started,
                        "watchdog_seconds": _R11_TEST_WATCHDOG_SECONDS,
                        "watchdog_is_acceptance_budget": False,
                    }
            threading.Event().wait(0.1)
        raise AssertionError(
            "R11 Manager remained running after SIGTERM beyond the test watchdog "
            f"(last_process_state={last_status})"
        )

    @staticmethod
    def _http_status(
        url: str,
        *,
        method: str = "GET",
        token: str | None = None,
        idempotency_key: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        request = Request(url, data=payload, headers=headers, method=method)
        try:
            with urlopen(request, timeout=10) as response:
                status = response.status
                content_type = response.headers.get("Content-Type")
                raw = response.read(16_385)
        except HTTPError as error:
            status = error.code
            content_type = error.headers.get("Content-Type")
            raw = error.read(16_385)
        if len(raw) > 16_384:
            raise AssertionError("R11 bounded HTTP observation exceeded its body limit")
        return {
            "status": status,
            "content_type": content_type,
            "body_bytes": len(raw),
            "body_sha256": hashlib.sha256(raw).hexdigest(),
        }

    def _wait_api_ready(self, *, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urlopen(self.api_base + "/health/ready", timeout=2) as response:
                    if response.status == 200:
                        return
            except (OSError, http.client.HTTPException, TimeoutError):
                pass
            threading.Event().wait(0.2)
        raise AssertionError("R11 API did not become ready after restart within 30 seconds")

    def _pause(self, service: str) -> None:
        self._require(self._compose("pause", service), f"pause R11-owned {service}")

    def _unpause(self, service: str) -> None:
        self._require(self._compose("unpause", service), f"unpause R11-owned {service}")

    def _write_case(self, record: dict[str, Any]) -> None:
        self.results.append(record)
        case_name = str(record.get("case", "r11-case")).lower()
        portable_name = "".join(
            character if character.isascii() and (character.isalnum() or character in "-_.") else "_"
            for character in case_name
        ).strip("._") or "r11-case"
        path = self.evidence_dir / f"{portable_name}.json"
        path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")

    def _case_start(self, name: str, job_id: str, listing_id: str) -> dict[str, Any]:
        state = self._job_state(job_id)
        return {
            "case": name,
            "source_sha": self.source_sha,
            "source_tree": self.source_tree,
            "tested_commit_sha": self.tested_sha,
            "tested_tree": self.tested_tree,
            "compose_project": self.project,
            "job_id": job_id,
            "listing_id": listing_id,
            "attempt_id_before": self._json_state(state).get("attempt_id") if state else None,
            "event_id_before": self._json_state(state).get("event_id") if state else None,
            "state_before": self._json_state(state),
        }

    def case_f01(self) -> None:
        self._pause("manager")
        listing_id, job_id, details = self._listing_and_job()
        # The persisted QUEUED row is established while the test-owned Manager
        # is paused; SIGKILL occurs only after that state is observed in PG.
        state = self._wait_for(job_id, lambda row: row["job_status"] == "QUEUED" and row["attempt_count"] == 0,
                               timeout=10, description="F01 queued before kill")
        record = self._case_start("R11-F01", job_id, listing_id)
        record["state_before"] = self._json_state(state)
        killed = self._kill("manager")
        self.execution_state.arm("hold-simulation", scenario="R11-F01")
        restarted_id, restarted_process = self._restart("manager")
        self.execution_state.wait_reached()
        execution = self.execution_state.snapshot()
        if (not execution["observations"]
                or execution["observations"][-1].get("phase") != "production-simulate-entered"
                or execution["observations"][-1].get("job_id") != job_id):
            raise AssertionError("F01 deterministic simulate frame did not identify the original Job")
        runnable = self._job_state(job_id)
        durable_predicate = self._assert_durable_runnable(
            runnable, job_id=job_id, listing_id=listing_id, idempotency_key=details["key"]
        )
        elapsed = time.monotonic() - killed["kill_monotonic"]
        record.update(kill=killed, restarted_container_id=restarted_id,
                      restarted_process=restarted_process, recovery_monotonic_seconds=elapsed,
                      state_runnable=self._json_state(runnable),
                      durable_recovery_predicate=durable_predicate,
                      active_simulation_boundary=execution["observations"][-1])
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R11-F01 recovery exceeded 120 seconds")
        self.execution_state.release.set()
        final = self._wait_terminal(job_id, reputation_before=details["reputation_before"])
        if (str(final["attempt_id"]) != str(runnable["attempt_id"])
                or str(final["event_id"]) != str(runnable["event_id"])):
            raise AssertionError("F01 execution changed the recovered Attempt or Event identity")
        record.update(status="PASS", attempt_id_after=str(final["attempt_id"]),
                      event_id_after=str(final["event_id"]), state_final=self._json_state(final))
        self._write_case(record)

    def case_f02(self) -> None:
        self.dispatch_state.arm("hold-dispatch-ack", scenario="R11-F02")
        self.callback_state.arm("drop-before-forward", scenario="R11-F02")
        listing_id, job_id, details = self._listing_and_job()
        self._wait_for(job_id, lambda row: row["started_at"] is not None and row["allocation_count"] == 1,
                       timeout=20, description="F02 committed allocation and RUNNING state")
        self.dispatch_state.wait_reached()
        self.callback_state.wait_reached()
        before = self._job_state(job_id)
        if (before is None or before["job_status"] != "RUNNING"
                or before["allocation_state"] != "ACTIVE"
                or before["listing_active_allocation_count"] != 1
                or before["attempt_count"] != 1 or before["outbox_count"] != 1):
            raise AssertionError("F02 did not establish one committed RUNNING Attempt and ACTIVE allocation")
        if before["outbox_state"] == "ACKED" or before["outbox_acked_at"] is not None:
            raise AssertionError("F02 dispatch Outbox was already ACKED at the kill boundary")
        if before["inbox_count"] != 0:
            raise AssertionError("F02 callback was committed before Manager termination")

        dispatch_snapshot = self.dispatch_state.snapshot()
        dispatch_matches = [
            item for item in dispatch_snapshot["observations"]
            if item.get("scenario") == "R11-F02"
            and item.get("request_path") == "/internal/v1/executions"
            and item.get("phase") == "upstream-response"
            and item.get("job_id") == str(before["job_id"])
            and item.get("attempt_id") == str(before["attempt_id"])
            and item.get("outbox_event_id") == str(before["event_id"])
        ]
        if len(dispatch_matches) != 1 or dispatch_matches[0].get("upstream_status") != 202:
            raise AssertionError("F02 did not pin the original execution route, Attempt and Event")
        dispatch_boundary = dispatch_matches[0]
        if "client_response_status" in dispatch_boundary:
            raise AssertionError("F02 dispatch ACK was not held at the Manager kill boundary")

        callback_snapshot = self.callback_state.snapshot()
        callback_boundary = next((
            item for item in callback_snapshot["observations"]
            if item.get("scenario") == "R11-F02"
            and item.get("phase") == "held-before-upstream"
            and item.get("client_response_status") is None
        ), None)
        if callback_boundary is None:
            raise AssertionError("F02 callback must remain unforwarded while no durable receipt exists")

        record = self._case_start("R11-F02", job_id, listing_id)
        record["state_before"] = self._json_state(before)
        record["dispatch_boundary_observation"] = _safe_callback_observations([dispatch_boundary])[0]
        record["callback_boundary_observation"] = _safe_callback_observations([callback_boundary])[0]
        killed = self._kill("manager")
        self.dispatch_state.release.set()
        self.callback_state.release.set()
        restarted_id, restarted_process = self._restart("manager")
        final = self._wait_terminal(
            job_id, reputation_before=details["reputation_before"], timeout=_RECOVERY_LIMIT_SECONDS
        )
        elapsed = time.monotonic() - killed["kill_monotonic"]
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R11-F02 durable dispatch recovery exceeded 120 seconds")
        dispatch_after = self.dispatch_state.snapshot()
        withheld = next((
            item for item in dispatch_after["observations"]
            if item.get("scenario") == "R11-F02"
            and item.get("request_path") == "/internal/v1/executions"
            and item.get("attempt_id") == str(before["attempt_id"])
            and item.get("outbox_event_id") == str(before["event_id"])
            and item.get("client_response_status") == 502
            and item.get("client_response_write_completed") is True
        ), None)
        if withheld is None:
            raise AssertionError("F02 held execution ACK was not returned as a failed response after Manager kill")
        record.update(kill=killed, recovery_monotonic_seconds=elapsed,
                      manager_after_restart={"container_id": restarted_id, "process": restarted_process},
                      dispatch_ack_withheld_after_kill=True,
                      attempt_id_after=str(final["attempt_id"]), event_id_after=str(final["event_id"]),
                      state_final=self._json_state(final), status="PASS")
        if str(final["attempt_id"]) != str(before["attempt_id"]) or str(final["event_id"]) != str(before["event_id"]):
            raise AssertionError("F02 recovery changed the durable Attempt or Event identity")
        self._write_case(record)

    def case_f03(self) -> None:
        self.callback_state.arm("observe", scenario="R11-F03")
        api_container_id, api_process = self._service_pid("api")
        api_started_at = self._service_started_at(api_container_id)
        api_generation = _api_process_generation(api_container_id, api_process, api_started_at)
        self.callback_state.set_api_generation(api_generation)
        callback_observations_before = self.callback_state.snapshot()["observation_count"]
        self.execution_state.arm("hold-simulation", scenario="R11-F03")
        listing_id, job_id, details = self._listing_and_job(duration=1)
        self.execution_state.wait_reached()
        execution = self.execution_state.snapshot()
        if (not execution["observations"]
                or execution["observations"][-1].get("phase") != "production-simulate-entered"
                or execution["observations"][-1].get("job_id") != job_id):
            raise AssertionError("F03 deterministic simulate frame did not identify the original Job")
        before = self._job_state(job_id)
        durable_predicate = self._assert_durable_runnable(
            before, job_id=job_id, listing_id=listing_id, idempotency_key=details["key"]
        )
        callback_before_kill = self.callback_state.snapshot()
        if callback_before_kill["observation_count"] != callback_observations_before:
            raise AssertionError("F03 reached the callback boundary before active execution was killed")
        record = self._case_start("R11-F03", job_id, listing_id)
        record["state_before"] = self._json_state(before)
        record["active_execution_boundary"] = execution["observations"][-1]
        record["durable_recovery_predicate"] = durable_predicate
        record["callback_observation_count_before"] = callback_observations_before
        killed = self._kill("simulator")
        self.execution_state.release.set()
        restarted_id, restarted_process = self._restart("simulator")
        receipt = self._wait_for(job_id, lambda row: row["inbox_count"] == 1 and row["inbox_state"] == "ACCEPTED",
                                 timeout=_RECOVERY_LIMIT_SECONDS,
                                 description="F03 same Attempt recovers to accepted durable receipt")
        elapsed = time.monotonic() - killed["kill_monotonic"]
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R11-F03 recovery exceeded 120 seconds")
        final = self._wait_terminal(job_id, reputation_before=details["reputation_before"])
        if str(final["attempt_id"]) != str(before["attempt_id"]) or str(final["event_id"]) != str(before["event_id"]):
            raise AssertionError("F03 redispatch changed the durable Attempt or Event identity")
        api_container_after, api_process_after = self._service_pid("api")
        api_started_at_after = self._service_started_at(api_container_after)
        observed_api_generation = _api_process_generation(
            api_container_after, api_process_after, api_started_at_after
        )
        if observed_api_generation != api_generation:
            raise AssertionError("F03 callback observations crossed API process generations")
        callback_snapshot = self.callback_state.snapshot()
        callback_observations = _callback_observations_for_scenario(callback_snapshot, "R11-F03")
        if (not callback_observations
                or any(item.get("api_generation") != api_generation for item in callback_observations)
                or len(callback_observations) != callback_snapshot["observation_count"]):
            raise AssertionError("F03 did not observe a callback belonging to the current scenario")
        hashes = [item.get("body_sha256") for item in callback_observations]
        if (any(type(value) is not str for value in hashes) or len(set(hashes)) != 1
                or not callback_snapshot["body_sha256_consistent"]):
            raise AssertionError("F03 callback payload hashes are missing or inconsistent within F03")
        record.update(kill=killed, restarted_container_id=restarted_id,
                      restarted_process=restarted_process, recovery_monotonic_seconds=elapsed,
                      callback_api_generation=api_generation,
                      callback_api_process_started_at=api_started_at,
                      callback_api_process_started_at_after=api_started_at_after,
                      state_receipt=self._json_state(receipt), state_final=self._json_state(final),
                      callback_request_hashes=hashes,
                      callback_observation_count=len(callback_observations),
                      callback_hashes_consistent=callback_snapshot["body_sha256_consistent"],
                      callback_scenario="R11-F03",
                      callback_observations_truncated=callback_snapshot["observations_truncated"],
                      status="PASS")
        self._write_case(record)

    def case_f04(self) -> None:
        api_container_before, api_process_before = self._service_pid("api")
        api_started_at_before = self._service_started_at(api_container_before)
        api_generation_before = _api_process_generation(
            api_container_before, api_process_before, api_started_at_before
        )
        self.callback_state.arm("hold-callback-ack", scenario="R11-F04")
        self.callback_state.set_api_generation(api_generation_before)
        listing_id, job_id, details = self._listing_and_job()
        self.callback_state.wait_reached()
        with self._paused_simulator_for_callback_restart() as resume_sender:
            self._case_f04_after_initial_ack(
                api_container_before=api_container_before,
                api_process_before=api_process_before,
                api_started_at_before=api_started_at_before,
                api_generation_before=api_generation_before,
                listing_id=listing_id,
                job_id=job_id,
                details=details,
                resume_sender=resume_sender,
            )

    def _case_f04_after_initial_ack(
        self,
        *,
        api_container_before: str,
        api_process_before: str,
        api_started_at_before: str,
        api_generation_before: str,
        listing_id: str,
        job_id: str,
        details: dict[str, Any],
        resume_sender: Callable[[], None],
    ) -> None:
        committed = self._job_state(job_id)
        if (committed is None or committed["inbox_count"] != 1
                or committed["attempt_count"] != 1 or committed["outbox_count"] != 1
                or committed["result_id"] is None):
            raise AssertionError("F04 proxy did not observe a callback after durable receiver state")
        callback_snapshot = self.callback_state.snapshot()
        observations = _callback_observations_for_scenario(callback_snapshot, "R11-F04")
        if (not observations or observations[0].get("upstream_status") != 202
                or type(observations[0].get("upstream_content_type")) is not str
                or observations[0]["upstream_content_type"].split(";", 1)[0].strip().lower()
                != "application/json"
                or observations[0].get("phase") != "upstream-response"
                or observations[0].get("scenario") != "R11-F04"
                or observations[0].get("api_generation") != api_generation_before
                or observations[0].get("response_receipt_status") != "STORED"
                or observations[0].get("response_result_id") != str(committed["result_id"])
                or "client_response_status" in observations[0]):
            raise AssertionError("F04 did not observe a successful receiver ACK before dropping it")
        payload_sha256 = observations[0].get("body_sha256")
        if type(payload_sha256) is not str or len(payload_sha256) != 64:
            raise AssertionError("F04 first durable callback has no payload digest")
        record = self._case_start("R11-F04", job_id, listing_id)
        record["state_before"] = self._json_state(committed)
        killed = self._kill("api")
        if (killed["container_id"] != api_container_before
                or killed["process_before"] != api_process_before):
            raise AssertionError("F04 API generation changed before its process was terminated")
        self.callback_state.set_api_generation(None)
        restarted_id, restarted_process = self._restart("api")
        api_started_at_after = self._service_started_at(restarted_id)
        api_generation_after = _api_process_generation(
            restarted_id, restarted_process, api_started_at_after
        )
        if api_generation_after == api_generation_before:
            raise AssertionError("F04 API restart did not establish a distinct process generation")
        self.callback_state.set_api_generation(api_generation_after)
        # The Simulator is resumed only after the proxy is bound to the new API
        # generation, so downtime cannot consume the bounded callback retry budget.
        resume_sender()
        elapsed_before_retry_observation = time.monotonic() - killed["kill_monotonic"]
        remaining = _RECOVERY_LIMIT_SECONDS - elapsed_before_retry_observation
        if remaining <= 0:
            raise AssertionError("R11-F04 exceeded 120 seconds before callback retry observation")
        self.callback_state.wait_for_duplicate_response(
            str(committed["result_id"]), min(60.0, remaining),
            api_generation=api_generation_after, body_sha256=payload_sha256,
        )
        remaining = _RECOVERY_LIMIT_SECONDS - (time.monotonic() - killed["kill_monotonic"])
        if remaining <= 0:
            raise AssertionError("R11-F04 callback retry exhausted the 120-second recovery window")
        final = self._wait_terminal(
            job_id, reputation_before=details["reputation_before"], timeout=remaining
        )
        if (str(final["attempt_id"]) != str(committed["attempt_id"])
                or str(final["event_id"]) != str(committed["event_id"])
                or str(final["result_id"]) != str(committed["result_id"])):
            raise AssertionError("F04 callback retry changed the durable Attempt or Event identity")
        elapsed = time.monotonic() - killed["kill_monotonic"]
        callback_snapshot = self.callback_state.snapshot()
        observations_after_retry = _callback_observations_for_scenario(
            callback_snapshot, "R11-F04"
        )
        hashes = [x["body_sha256"] for x in observations_after_retry]
        if (callback_snapshot["observation_count"] < 2
                or len(hashes) < 2 or len(set(hashes)) != 1
                or not callback_snapshot["body_sha256_consistent"]):
            raise AssertionError("F04 callback retry did not preserve the exact original request bytes")
        first_ack = observations_after_retry[0]
        if (first_ack.get("api_generation") != api_generation_before
                or first_ack.get("response_receipt_status") != "STORED"
                or first_ack.get("body_sha256") != payload_sha256
                or first_ack.get("client_response_status") != 502
                or first_ack.get("client_response_write_completed") is not True):
            raise AssertionError("F04 old API STORED response was not withheld from the callback client")
        duplicate_response = _require_f04_duplicate_response(
            observations_after_retry,
            api_generation=api_generation_after,
            result_id=str(committed["result_id"]),
            payload_sha256=payload_sha256,
        )
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R11-F04 callback recovery exceeded 120 seconds")
        record.update(kill=killed, restarted_container_id=restarted_id,
                      restarted_process=restarted_process, recovery_monotonic_seconds=elapsed,
                      api_generation_before=api_generation_before,
                      api_generation_after=api_generation_after,
                      api_process_started_at_before=api_started_at_before,
                      api_process_started_at_after=api_started_at_after,
                      durable_receipt_before_restart={
                          "result_id": str(committed["result_id"]),
                          "inbox_count": committed["inbox_count"],
                          "signed_result_count": committed["signed_result_count"],
                          "payload_sha256": payload_sha256,
                      },
                      callback_request_hashes=hashes,
                      callback_observation_count=callback_snapshot["observation_count"],
                      callback_hashes_consistent=callback_snapshot["body_sha256_consistent"],
                      first_ack_dropped_status=first_ack.get("client_response_status"),
                      restarted_api_response=duplicate_response,
                      callback_observations_truncated=callback_snapshot["observations_truncated"],
                      state_final=self._json_state(final), status="PASS")
        self._write_case(record)

    def case_f05(self) -> None:
        self._pause("manager")
        listing_id = self.create_listing()
        reputation_before = self._worker_reputation(self.worker_id)
        key = f"r11-{uuid4()}"
        payload = {"listing_id": listing_id, "gpu_count": 1, "duration_seconds": 5}
        proxy_url = f"http://127.0.0.1:{self.submit_proxy_port}/api/v1/jobs"
        self.submit_state.arm("hold-submit-ack")
        response_box: list[object] = []

        def submit_before_lost_ack() -> None:
            try:
                response_box.append(_post_json(proxy_url, token=self.client_token, key=key, body=payload))
            except (OSError, http.client.HTTPException, TimeoutError, ValueError) as error:
                response_box.append(error)

        client_thread = threading.Thread(target=submit_before_lost_ack, daemon=True)
        client_thread.start()
        self.submit_state.wait_reached()
        observations = self.submit_state.snapshot()
        job_id = observations[-1].get("committed_job_id") if observations else None
        if type(job_id) is not str:
            self.submit_state.release.set()
            raise AssertionError("F05 proxy did not observe the committed API response")
        before = self._wait_for(
            job_id,
            lambda row: row["job_status"] == "QUEUED" and row["attempt_count"] == 0
            and row["reference_count"] == 1,
            timeout=10,
            description="F05 committed Job and reference before client ACK",
        )
        if self._submission_count(key) != 1:
            raise AssertionError("F05 admission commit did not retain exactly one idempotency row")
        record = self._case_start("R11-F05", job_id, listing_id)
        record["state_before"] = self._json_state(before)
        killed = self._kill("api")
        self.submit_state.release.set()
        client_thread.join(timeout=10)
        if client_thread.is_alive():
            raise AssertionError("F05 client request remained pending after its lost response")
        if not response_box or not isinstance(response_box[0], Exception):
            raise AssertionError("F05 client unexpectedly received a response for committed admission")
        restarted_id, restarted_process = self._restart("api")
        replay = _post_json(self.api_base + "/api/v1/jobs", token=self.client_token, key=key, body=payload)
        if replay.get("_http_status") != 200 or replay.get("id") != job_id:
            raise AssertionError("F05 retry did not return the original durable Job identity")
        after_replay = self._job_state(job_id)
        if (after_replay is None or after_replay["reference_count"] != 1
                or after_replay["attempt_count"] != 0 or self._submission_count(key) != 1):
            raise AssertionError("F05 idempotent replay duplicated durable admission state")
        self.execution_state.arm("hold-simulation", scenario="R11-F05")
        self._unpause("manager")
        self.execution_state.wait_reached()
        execution = self.execution_state.snapshot()
        if (not execution["observations"]
                or execution["observations"][-1].get("phase") != "production-simulate-entered"
                or execution["observations"][-1].get("job_id") != job_id):
            raise AssertionError("F05 deterministic simulate frame did not identify the durably replayed Job")
        runnable = self._job_state(job_id)
        durable_predicate = self._assert_durable_runnable(
            runnable, job_id=job_id, listing_id=listing_id, idempotency_key=key
        )
        elapsed = time.monotonic() - killed["kill_monotonic"]
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R11-F05 recovery exceeded 120 seconds")
        self.execution_state.release.set()
        final = self._wait_terminal(job_id, reputation_before=reputation_before)
        if (str(final["attempt_id"]) != str(runnable["attempt_id"])
                or str(final["event_id"]) != str(runnable["event_id"])):
            raise AssertionError("F05 replay changed the recovered Attempt or Event identity")
        if self._submission_count(key) != 1:
            raise AssertionError("F05 execution after replay duplicated the idempotent Job admission")
        record.update(kill=killed, restarted_container_id=restarted_id,
                      restarted_process=restarted_process, idempotent_replay_status=replay["_http_status"],
                      same_job_id=True, recovery_monotonic_seconds=elapsed,
                      state_runnable=self._json_state(runnable), state_final=self._json_state(final),
                      durable_recovery_predicate=durable_predicate,
                      active_simulation_boundary=execution["observations"][-1],
                      lost_response_observed=True, status="PASS")
        self._write_case(record)

    def case_r04_restart_after_deadline(self) -> None:
        self.execution_state.arm("hold-simulation", scenario="R04-RESTART-AFTER-DEADLINE")
        listing_id, job_id, details = self._listing_and_job(duration=1)
        self.execution_state.wait_reached()
        running = self._wait_for(
            job_id,
            lambda row: row["job_status"] == "RUNNING" and row["attempt_count"] == 1,
            timeout=20,
            description="R04 original Attempt allocated before deadline restart",
        )
        self._pause("manager")
        if (running["hard_deadline_at"] != running["finish_due_at"] + timedelta(seconds=120)
                or running["terminal_at"] is not None or running["inbox_count"] != 0):
            raise AssertionError("R04 did not preserve the exact persisted deadline pair and active work")

        record = self._case_start("R04-RESTART-AFTER-DEADLINE", job_id, listing_id)
        record["deadline_pair_before"] = {
            "finish_due_at": running["finish_due_at"].isoformat(),
            "hard_deadline_at": running["hard_deadline_at"].isoformat(),
            "grace_seconds": 120,
        }
        self.execution_state.release.set()
        receipt = self._wait_for(
            job_id,
            lambda row: row["inbox_count"] == 1 and row["signed_result_count"] == 0
            and row["terminal_at"] is None,
            timeout=30,
            description="R04 on-time signed receipt durably pending while Manager is paused",
        )
        deadline = receipt["hard_deadline_at"]
        received_at = receipt["inbox_received_at"]
        if (not isinstance(deadline, datetime) or not isinstance(received_at, datetime)
                or received_at.utcoffset() is None or deadline.utcoffset() is None
                or received_at >= deadline or receipt["inbox_state"] != "PENDING"):
            raise AssertionError("R04 receipt was not authoritatively received before the persisted hard deadline")

        wait_started = time.monotonic()
        db_now = self._database_clock()
        while db_now < deadline and time.monotonic() - wait_started < 130.0:
            threading.Event().wait(0.25)
            db_now = self._database_clock()
        if db_now < deadline:
            raise AssertionError("R04 database clock did not pass the persisted hard deadline")
        if self._job_state(job_id)["terminal_at"] is not None:
            raise AssertionError("R04 fallback finalized while Manager was paused")

        killed = self._kill("manager")
        restarted_id, restarted_process = self._restart("manager")
        remaining = _RECOVERY_LIMIT_SECONDS
        final = self._wait_terminal(
            job_id, reputation_before=details["reputation_before"], timeout=remaining
        )
        elapsed = time.monotonic() - killed["kill_monotonic"]
        finalization_diagnostic = _r04_finalization_diagnostic(final, running, receipt, deadline)
        if finalization_diagnostic["failed_predicates"]:
            raise AssertionError(
                _R04_DIAGNOSTIC_PREFIX
                + json.dumps(finalization_diagnostic, sort_keys=True, separators=(",", ":"))
            )
        if elapsed > _RECOVERY_LIMIT_SECONDS:
            raise AssertionError("R04 post-deadline receipt recovery exceeded 120 seconds")
        record.update(
            receipt_pending_before_restart=self._json_state(receipt),
            database_clock_after_deadline=db_now.isoformat(),
            manager_kill=killed,
            restarted_manager={"container_id": restarted_id, "process": restarted_process},
            recovered_after_deadline_monotonic_seconds=elapsed,
            fallback_not_selected=True,
            state_final=self._json_state(final),
            status="PASS",
        )
        self._write_case(record)

    def case_f06_saturation_backpressure(self) -> None:
        worker_ids = (self.worker_id, self.secondary_worker_id)
        worker_tokens = (self.worker_token, self.secondary_worker_token)
        listing_ids = (
            self.create_listing(worker_token=worker_tokens[0]),
            self.create_listing(worker_token=worker_tokens[1]),
        )
        reputation_before = {
            worker_id: self._worker_reputation(worker_id) for worker_id in worker_ids
        }
        _arm_execution_success_barrier(self.dispatch_state, scenario="R11-F06")
        self.execution_state.arm("hold-simulation", scenario="R11-F06")
        identities: list[dict[str, str]] = []
        for listing_id, worker_id in zip(listing_ids, worker_ids, strict=True):
            key = f"r11-f06-{uuid4()}"
            response = _post_json(
                self.api_base + "/api/v1/jobs",
                token=self.client_token,
                key=key,
                body={"listing_id": listing_id, "gpu_count": 1, "duration_seconds": 2},
            )
            if response.get("_http_status") != 201 or type(response.get("id")) is not str:
                raise AssertionError("F06 did not admit the expected independent durable Job")
            identities.append({
                "job_id": response["id"],
                "listing_id": listing_id,
                "worker_id": worker_id,
                "key": key,
            })

        self.dispatch_state.wait_reached()
        # Observe the held dispatch ACK and durable backlog before waiting on the
        # independent execution barrier, which may otherwise outlive the ACK hold.
        dispatch_snapshot = self.dispatch_state.snapshot()
        held = _execution_ack_for_scenario(dispatch_snapshot["observations"], "R11-F06")
        if held is None or held.get("upstream_status") != 202:
            safe_observations = _safe_callback_observations(dispatch_snapshot["observations"])
            raise AssertionError(
                "F06 dispatch barrier did not hold a successful Simulator admission ACK; "
                f"safe_observations={safe_observations!r}"
            )
        held_job_id = held.get("job_id")
        expected_job_ids = tuple(item["job_id"] for item in identities)
        if held_job_id not in expected_job_ids:
            raise AssertionError("F06 held dispatch changed the submitted Job identity")

        from gpu_marketplace.manager.outbox_http import _TOTAL_TIMEOUT_SECONDS

        outbox_limit = self.profile_limits["outbox_reservation"]["outstanding_operations"]
        states = self._wait_job_states(
            expected_job_ids,
            lambda rows: _f06_backpressure_observation(
                rows, outbox_limit=outbox_limit
            ) is not None,
            timeout=max(0.1, _TOTAL_TIMEOUT_SECONDS - 0.5),
            description="F06 configured Outbox bound with durable admission/outbox backlog",
        )
        backpressure = _f06_backpressure_observation(states, outbox_limit=outbox_limit)
        if backpressure is None:
            raise AssertionError("F06 did not demonstrate the configured Outbox bound and durable backpressure")
        claimed = backpressure["claimed_outbox_operations"]
        pending = backpressure["pending_outbox_operations"]
        if any(
            row is None
            or str(row["worker_id"]) != identity["worker_id"]
            or (row["allocation_count"] not in (0, 1))
            for row, identity in zip(states, identities, strict=True)
        ):
            raise AssertionError("F06 saturation duplicated or lost a durable allocation identity")
        if sum(row["allocation_count"] for row in states if row is not None) != claimed + pending:
            raise AssertionError("F06 saturation exceeded its configured active/pending allocation bound")

        self.execution_state.wait_reached()
        record = {
            "case": "R11-F06",
            "source_sha": self.source_sha,
            "source_tree": self.source_tree,
            "tested_commit_sha": self.tested_sha,
            "tested_tree": self.tested_tree,
            "compose_project": self.project,
            "job_identities": identities,
            "test_profile_limits": self.profile_limits,
            "state_at_backpressure": [self._json_state(row) for row in states],
            "held_dispatch_observation": _safe_callback_observations([held])[0],
            "claimed_outbox_operations": claimed,
            "pending_durable_outbox_operations": pending,
            "queued_before_allocation": backpressure["queued_before_allocation"],
            "durable_backlog_operations": backpressure["durable_backlog_operations"],
        }
        self.dispatch_state.release.set()
        self.execution_state.release.set()
        finals: list[dict[str, Any]] = []
        for identity in identities:
            final = self._wait_terminal(
                identity["job_id"],
                reputation_before=reputation_before[identity["worker_id"]],
                timeout=150,
            )
            if (final["job_status"] not in {"COMPLETED", "FAILED"} or final["attempt_count"] != 1
                    or final["allocation_count"] != 1 or final["outbox_count"] != 1
                    or final["inbox_count"] != 1 or final["signed_result_count"] != 1
                    or final["reputation_count"] != 1 or final["reference_count"] != 1
                    or final["allocation_released_at"] is None
                    or final["listing_allocated_gpu_count"] != 0
                    or self._submission_count(identity["key"]) != 1):
                raise AssertionError("F06 resumed job did not settle with one correct durable effect")
            finals.append(final)
        aggregate_after = {
            worker_id: self._worker_reputation(worker_id) for worker_id in worker_ids
        }
        expected_aggregate_after = {}
        for identity, final in zip(identities, finals, strict=True):
            delta = final["once_only_business_effects"]["reputation_aggregate_delta"]
            worker_id = identity["worker_id"]
            expected_aggregate_after[worker_id] = {
                name: reputation_before[worker_id][name] + delta[name]
                for name in ("successful_jobs", "worker_fault_jobs")
            }
        if aggregate_after != expected_aggregate_after:
            raise AssertionError("F06 saturation produced a duplicate or missing Worker reputation effect")
        dispatch_after = self.dispatch_state.snapshot()
        observed_by_job: dict[str, list[dict[str, Any]]] = {job_id: [] for job_id in expected_job_ids}
        for item in dispatch_after["observations"]:
            job_id = item.get("job_id")
            if job_id in observed_by_job:
                observed_by_job[job_id].append(item)
        for identity, final in zip(identities, finals, strict=True):
            observed = observed_by_job[identity["job_id"]]
            if (not observed or any(
                item.get("attempt_id") != str(final["attempt_id"])
                or item.get("outbox_event_id") != str(final["event_id"])
                for item in observed
            )):
                raise AssertionError("F06 dispatch retry changed the persisted Job/Attempt/Event identity")
        record.update(
            dispatch_observations_by_job={job_id: len(items) for job_id, items in observed_by_job.items()},
            finals=[self._json_state(final) for final in finals],
            worker_reputation_before=reputation_before,
            worker_reputation_after=aggregate_after,
            bounded_outbox_saturation_observed=True,
            durable_backlog_resumed=True,
            status="PASS",
        )
        self._write_case(record)

    def case_f07_active_shutdown_recovery(self) -> None:
        _arm_execution_success_barrier(self.dispatch_state, scenario="R11-F07")
        self.execution_state.arm("hold-simulation", scenario="R11-F07")
        listing_id, job_id, details = self._listing_and_job(duration=2)
        self.dispatch_state.wait_reached()
        self.execution_state.wait_reached()
        before = self._job_state(job_id)
        runnable = self._assert_durable_runnable(
            before,
            job_id=job_id,
            listing_id=listing_id,
            idempotency_key=details["key"],
        )
        record = self._case_start("R11-F07", job_id, listing_id)
        record["state_before_shutdown"] = self._json_state(before)
        record["durable_recovery_predicate"] = runnable
        shutdown = self._signal_manager_and_wait(release_active_operation=self.dispatch_state.release.set)
        state_stopped = self._job_state(job_id)
        if (state_stopped is None or state_stopped["job_status"] != "RUNNING"
                or state_stopped["terminal_at"] is not None
                or state_stopped["allocation_state"] != "ACTIVE"
                or state_stopped["reputation_count"] != 0):
            raise AssertionError("F07 shutdown changed or lost unresolved durable Job ownership")

        self.execution_state.release.set()
        pending_receipt = self._wait_for(
            job_id,
            lambda row: row["inbox_count"] == 1 and row["job_status"] == "RUNNING"
            and row["terminal_at"] is None,
            timeout=30,
            description="F07 receipt durably retained while Manager is stopped",
        )
        restarted_id, restarted_process = self._restart("manager")
        final = self._wait_terminal(job_id, reputation_before=details["reputation_before"], timeout=120)
        if (str(final["attempt_id"]) != str(before["attempt_id"])
                or str(final["event_id"]) != str(before["event_id"])
                or str(final["result_id"]) != str(pending_receipt["result_id"])):
            raise AssertionError("F07 restart changed the durable Attempt/Event/receipt identity")
        execution_observations = self.execution_state.snapshot()["observations"]
        producer_count = sum(
            item.get("job_id") == job_id and item.get("phase") == "production-simulate-entered"
            for item in execution_observations
        )
        if producer_count != 1:
            raise AssertionError("F07 Manager shutdown/restart duplicated Simulator producer execution")
        record.update(
            active_shutdown=shutdown,
            shutdown_duration_measured=True,
            accepted_manager_drain_budget_configured=False,
            state_after_shutdown=self._json_state(state_stopped),
            receipt_durable_while_manager_stopped=self._json_state(pending_receipt),
            restarted_manager={"container_id": restarted_id, "process": restarted_process},
            state_final=self._json_state(final),
            producer_execution_observations=producer_count,
            status="PASS_SCENARIO_BUDGET_PENDING",
        )
        self._write_case(record)

    def _recover_f08_manager(
        self, container_id, process, started_at, outage_started_at, deadline, record
    ):
        """Replace one failed disposable generation only after PostgreSQL recovery."""
        if record:
            raise AssertionError("F08 external recovery is single-use")
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{json .State}}", container_id],
            cwd=ROOT, text=True, capture_output=True, check=True,
        )
        state = json.loads(result.stdout)
        if state["StartedAt"] != started_at:
            raise AssertionError("F08 Manager changed generation without authorization")
        try:
            prior_pid, prior_status = process.split()
            prior_pid = int(prior_pid)
        except (AttributeError, TypeError, ValueError):
            raise AssertionError("F08 original Manager process identity was malformed") from None
        if prior_pid <= 0 or prior_status != "running":
            raise AssertionError("F08 original Manager process was not observed running")
        if state["Status"] == "running" and state['Pid'] > 0 and process == f"{state['Pid']} running":
            return
        if (type(state["Pid"]) is not int or type(state["ExitCode"]) is not int
                or state["Status"] != "exited" or state["Pid"] != 0
                or state["ExitCode"] != 1 or state["OOMKilled"] is not False):
            raise AssertionError("F08 could not establish a failed Manager exit")

        outage_time = datetime.fromisoformat(outage_started_at.replace("Z", "+00:00"))
        exit_time = datetime.fromisoformat(state["FinishedAt"].replace("Z", "+00:00"))
        if outage_time.tzinfo is None or exit_time.tzinfo is None:
            raise AssertionError("F08 outage or Manager exit time lacked a timezone")
        logs = subprocess.run(
            ["docker", "logs", "--since", outage_started_at, container_id],
            cwd=ROOT, text=True, capture_output=True, check=True,
        )
        events = []
        for line in (logs.stdout + "\n" + logs.stderr).splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            try:
                timestamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
            except (AttributeError, KeyError, TypeError, ValueError):
                raise AssertionError("Malformed Manager event timestamp") from None
            if timestamp.tzinfo is None:
                raise AssertionError("Missing Manager event timezone")
            events.append((timestamp, event))

        manager_failures = [
            (when, event) for when, event in events
            if event.get("event") == "r11_manager_operation_failed"
        ]
        worker_failures = [
            (when, event) for when, event in events
            if event.get("event") == "bounded_executor_operation_failed"
        ]
        group_fatal = [
            (when, event) for when, event in events
            if event.get("event") == "manager_group_fatal"
        ]
        supervisor_failed = [
            (when, event) for when, event in events
            if event.get("event") == "manager_supervisor_failed"
        ]
        # Once the Supervisor records the first fatal group, other admitted
        # workers can still fail during drain (#321). Never use those failures
        # as authorization. Reject programming errors even during drain.
        if len(group_fatal) == 1:
            cutoff = group_fatal[0][0]
            if any(event.get("exception_type") != "DependencyUnavailable"
                   for when, event in manager_failures + worker_failures if when > cutoff):
                raise AssertionError("Unexpected Manager drain failure")
            manager_failures = [item for item in manager_failures if item[0] <= cutoff]
            worker_failures = [item for item in worker_failures if item[0] <= cutoff]
        if (
            len(manager_failures) != 1
            or len(worker_failures) != 1
            or len(group_fatal) != 1
            or len(supervisor_failed) != 1
        ):
            raise AssertionError("F08 Manager failure did not match an observed outage path with correlated post-outage evidence")
        manager_at, manager_operation = manager_failures[0]
        worker_at, worker = worker_failures[0]
        fatal_at, fatal = group_fatal[0]
        supervisor_at, supervisor = supervisor_failed[0]
        manager_operation_id = manager_operation.get("manager_operation_id")
        manager_lane = manager_operation.get("manager_lane")
        operation_id = worker.get("operation_id")
        group = fatal.get("manager_group")
        error_type = fatal.get("error_type")
        supervisor_identity = (supervisor.get("manager_group"), supervisor.get("error_type"))
        expected_failure = {
            "scheduler": ("scheduling_allocation", "ManagerResourceOwnershipError"),
            "finalization_candidate": (
                "inbox_verification_finalization_deadline", "DependencyUnavailable"
            ),
            "finalization_deadline": (
                "inbox_verification_finalization_deadline", "DependencyUnavailable"
            ),
        }.get(manager_lane) if type(manager_lane) is str else None
        if (
            type(manager_operation_id) is not int
            or manager_operation_id <= 0
            or manager_operation.get("instrumentation") != "r11_manager_trace_v2"
            or manager_operation.get("exception_type") != "DependencyUnavailable"
            or manager_operation.get("checkout_error") != "OperationalError"
            or type(group) is not str or type(error_type) is not str
            or expected_failure != (group, error_type)
            or type(worker.get("future_id")) is not int
            or worker["future_id"] != operation_id
            or any(type(item.get("manager_operation_id")) is not int
                   or item["manager_operation_id"] != manager_operation_id
                   for item in (worker, fatal))
            or (manager_lane == "scheduler" and (
                fatal.get("ownership_lane") != manager_lane
                or fatal.get("disposition") != "unresolved"
                or fatal.get("empty_evidence") is not True
                or fatal.get("conflict") is not False
            ))
            or worker.get("exception_type") != "DependencyUnavailable"
            or type(operation_id) is not int
            or operation_id <= 0
            or manager_at < outage_time
            or manager_at > worker_at
            or worker_at < outage_time
            or worker_at > fatal_at
            or fatal_at > supervisor_at
            or supervisor_identity != (group, error_type)
            or (group, error_type) not in {
                ("scheduling_allocation", "ManagerResourceOwnershipError"),
                ("inbox_verification_finalization_deadline", "DependencyUnavailable"),
            }
            or supervisor_at > exit_time
        ):
            raise AssertionError("F08 Manager failure was not one correlated post-outage operation")

        record.update(old_container=container_id, old_process=process, old_started_at=started_at,
                      old_exit_code=state["ExitCode"], group=group, error_type=error_type,
                      old_status=state["Status"], old_pid=state["Pid"], old_oom=state["OOMKilled"],
                      old_finished_at=state["FinishedAt"], checkout_error=manager_operation["checkout_error"],
                      worker_error=worker["exception_type"], disposition=fatal.get("disposition"),
                      empty_evidence=fatal.get("empty_evidence"), conflict=fatal.get("conflict"),
                      manager_operation_id=manager_operation_id,
                      manager_operation_lane=manager_lane,
                      executor_operation_id=operation_id,
                      failure_observed_at=worker_at.isoformat(),
                      outage_started_at=outage_time.isoformat())
        remaining = deadline - time.monotonic()
        if remaining < 1:
            raise AssertionError("F08 recovery deadline expired before Manager replacement")
        record["replacement_count"] = 1
        new_id, new_process = self._restart(
            "manager", wait_timeout=min(120, int(remaining))
        )
        new_started_at = self._service_started_at(new_id)
        try:
            new_pid, new_status = new_process.split()
            new_pid = int(new_pid)
        except (AttributeError, TypeError, ValueError):
            raise AssertionError("F08 replacement Manager process identity was malformed") from None
        if new_pid <= 0 or new_status != "running":
            raise AssertionError("F08 replacement Manager process was not observed running")
        if new_started_at == started_at or new_process == process:
            raise AssertionError("F08 replacement generation was not distinct")
        record.update(new_container=new_id, new_process=new_process, new_started_at=new_started_at)

    def _f08_ids(self, job_id: str) -> tuple[str, str | None]:
        with _connect_owner(self.env_values, self.postgres_port) as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT a.id, i.id FROM allocations a LEFT JOIN result_inbox i "
                "ON i.bound_job_id=a.job_id WHERE a.job_id=%s", (job_id,)
            )
            (allocation_id, inbox_id), = cursor.fetchall()
            return str(allocation_id), str(inbox_id) if inbox_id is not None else None

    def case_f08_postgres_outage_reconciliation(self) -> None:
        self.execution_state.arm("hold-simulation", scenario="R11-F08")
        listing_id, job_id, details = self._listing_and_job(duration=2)
        self.execution_state.wait_reached()
        before = self._job_state(job_id)
        durable_predicate = self._assert_durable_runnable(
            before,
            job_id=job_id,
            listing_id=listing_id,
            idempotency_key=details["key"],
        )
        volumes_before = self._project_volumes()
        if len(volumes_before) != 1:
            raise AssertionError("F08 must start with exactly one PostgreSQL volume owned by this project")
        allocation_id, _ = self._f08_ids(job_id)
        old_id, old_process = self._service_pid("manager")
        old_started = self._service_started_at(old_id)
        forced = os.environ.get("R11_FORCE_CHECKOUT", "")
        if forced:
            if forced not in {"scheduler", "inbox"}:
                raise AssertionError("Unknown F08 checkout target")
            self._require(self._compose(
                "exec", "-T", "manager", "python", "-c", _F08_ARM, forced,
            ), "F08 checkout barrier")
        outage_started = time.monotonic()
        kill = self._kill("postgres")
        if forced:
            self._require(self._compose(
                "exec", "-T", "manager", "python", "-c", _F08_RELEASE,
            ), "release checkout against stopped PostgreSQL")
        ready_down = self._http_status(self.api_base + "/health/ready")
        if (ready_down["status"] != 503
                or (ready_down["content_type"] or "").split(";", 1)[0].strip().lower() != "application/json"):
            raise AssertionError("F08 API readiness did not fail closed during the PostgreSQL outage")

        failed_key = f"r11-f08-outage-{uuid4()}"
        rejected = self._http_status(
            self.api_base + "/api/v1/jobs",
            method="POST",
            token=self.client_token,
            idempotency_key=failed_key,
            body={"listing_id": listing_id, "gpu_count": 1, "duration_seconds": 2},
        )
        if (rejected["status"] != 503
                or (rejected["content_type"] or "").split(";", 1)[0].strip().lower() != "application/json"):
            raise AssertionError("F08 new admission did not fail closed with a bounded JSON 503")

        if forced:
            exited = subprocess.run(
                ["docker", "wait", old_id], cwd=ROOT, text=True, capture_output=True,
                timeout=20, check=True,
            )
            if exited.stdout.strip() != "1":
                raise AssertionError("Forced F08 did not observe a fatal Manager exit")
        pg_id, pg_process = self._restart("postgres")
        volumes_after = self._project_volumes()
        if volumes_after != volumes_before:
            raise AssertionError("F08 PostgreSQL restart did not reuse the same project-owned durable volume")
        self._wait_api_ready()
        ready_up = self._http_status(self.api_base + "/health/ready")
        if ready_up["status"] != 200:
            raise AssertionError("F08 API readiness did not recover after PostgreSQL restoration")
        if self._submission_count(failed_key) != 0:
            raise AssertionError("F08 rejected outage admission left a durable idempotency record")
        recovered_before_execution = self._job_state(job_id)
        if (recovered_before_execution is None
                or str(recovered_before_execution["attempt_id"]) != str(before["attempt_id"])
                or str(recovered_before_execution["event_id"]) != str(before["event_id"])
                or recovered_before_execution["job_status"] != "RUNNING"
                or recovered_before_execution["allocation_state"] != "ACTIVE"
                or recovered_before_execution["terminal_at"] is not None
                or recovered_before_execution["reputation_count"] != 0):
            raise AssertionError("F08 PostgreSQL restore altered the original durable running Attempt")

        record = self._case_start("R11-F08", job_id, listing_id)
        record.update(
            durable_recovery_predicate=durable_predicate,
            postgres_kill=kill,
            postgres_restart={"container_id": pg_id, "process": pg_process},
            project_volume_identities_before=volumes_before,
            project_volume_identities_after=volumes_after,
            readiness_during_outage=ready_down,
            rejected_admission_response=rejected,
            readiness_after_restore=ready_up,
            rejected_idempotency_record_count_after_restore=0,
            state_after_restore_before_execution=self._json_state(recovered_before_execution),
        )
        recovery: dict[str, Any] = {}
        released = time.monotonic()
        deadline = released + 120
        self.execution_state.release.set()

        def terminal_or_recover(row):
            if row["job_status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                return True
            if row["inbox_state"] == "PENDING" and not recovery:
                pending_ids = self._f08_ids(job_id)
                self._recover_f08_manager(
                    old_id, old_process, old_started, kill["kill_wall_utc"], deadline, recovery
                )
                if recovery:
                    recovery["pending_ids"] = pending_ids
                    recovery["pending_result"] = str(row["result_id"])
                    recovery["pending_inbox_state"] = row["inbox_state"]
            return False

        self._wait_for(
            job_id, terminal_or_recover, timeout=max(0.0, deadline - time.monotonic()),
            description=f"terminal:{job_id}",
        )
        final = self._wait_terminal(
            job_id, reputation_before=details["reputation_before"],
            timeout=max(0.0, deadline - time.monotonic()),
        )
        final_ids = self._f08_ids(job_id)
        expected_lanes = {"scheduler": {"scheduler"},
                          "inbox": {"finalization_candidate", "finalization_deadline"}}
        if forced and recovery.get("manager_operation_lane") not in expected_lanes[forced]:
            raise AssertionError("Forced F08 did not replace the failed target Manager")
        if recovery and (
            recovery["replacement_count"] != 1 or final_ids[1] is None
            or final["inbox_state"] != "ACCEPTED"
            or str(final["result_id"]) != recovery["pending_result"]
            or self._service_pid("manager") != (recovery["new_container"], recovery["new_process"])
            or self._service_started_at(recovery["new_container"]) != recovery["new_started_at"]
        ):
            raise AssertionError("F08 replacement did not reconcile the original Inbox")
        record.update(forced_checkout=forced, original_allocation_id=allocation_id, final_ids=final_ids)
        if final_ids[0] != allocation_id or (recovery and final_ids != recovery["pending_ids"]):
            raise AssertionError("F08 changed allocation or Inbox identity")
        elapsed = time.monotonic() - released
        if elapsed > 120:
            raise AssertionError("F08 exceeded the original recovery deadline")
        executions = sum(
            item.get("job_id") == job_id and item.get("phase") == "production-simulate-entered"
            for item in self.execution_state.snapshot()["observations"]
        )
        if executions != 1:
            raise AssertionError("F08 requires exactly one Simulator execution")
        record.update(manager_recovery=recovery, release_to_verified_seconds=elapsed,
                      producer_execution_observations=executions)
        if (str(final["attempt_id"]) != str(before["attempt_id"])
                or str(final["event_id"]) != str(before["event_id"])
                or final["attempt_count"] != 1 or final["allocation_count"] != 1
                or final["inbox_count"] != 1 or final["signed_result_count"] != 1
                or final["reputation_count"] != 1 or final["allocation_released_at"] is None):
            raise AssertionError("F08 durable reconciliation duplicated or lost a business effect")
        record.update(
            outage_duration_monotonic_seconds=time.monotonic() - outage_started,
            state_final=self._json_state(final),
            status="PASS",
        )
        self._write_case(record)

    def create_listing(self, *, worker_token: str | None = None) -> str:
        owner_token = worker_token or self.worker_token
        listing = _request_json(
            self.api_base, "/api/v1/gpu-listings", expected=(201,), method="POST",
            token=owner_token,
            body={"gpu_model": "R11 disposable test GPU", "vram_gb": 16, "total_gpu_count": 1},
        )
        listing_id = listing.get("id")
        if type(listing_id) is not str:
            raise AssertionError("R11 Listing API returned no identity")
        if listing.get("status") != "ACTIVE":
            listing = _request_json(self.api_base, f"/api/v1/gpu-listings/{listing_id}/resume",
                                    expected=(200,), method="POST", token=owner_token)
            if listing.get("status") != "ACTIVE":
                raise AssertionError("R11 Listing did not become active")
        return listing_id

    def close(self) -> None:
        cleanup_errors: list[str] = []
        fault_observations: dict[str, Any] = {}
        for name, state in (
            ("dispatch", self.dispatch_state),
            ("callback", self.callback_state),
            ("execution", self.execution_state),
            ("submit", self.submit_state),
        ):
            try:
                fault_observations[name] = state.snapshot()
            except (OSError, RuntimeError, ValueError, URLError) as exc:
                cleanup_errors.append(f"{name}_proxy_snapshot_unavailable")
                detail = sanitize_diagnostics(str(exc), self.safe_values)
                fault_observations[name] = {
                    "status": "UNAVAILABLE",
                    "error_type": type(exc).__name__,
                    "detail": detail[:240],
                }
        for proxy in self.proxies:
            try:
                proxy.close()
            except (OSError, RuntimeError) as exc:
                cleanup_errors.append(type(exc).__name__)
        logs = ""
        if self.created:
            try:
                result = self._compose("logs", "--no-color", "--tail", "250")
                logs = sanitize_diagnostics(
                    result.stdout + result.stderr,
                    {**self.safe_values, "R11_PRIVATE_SEED": self.private_seed_b64},
                )
            except (OSError, RuntimeError, ValueError) as exc:
                cleanup_errors.append(type(exc).__name__)
        if logs:
            (self.evidence_dir / "compose-sanitized.log").write_text(logs[-100_000:], encoding="utf-8")
        if self.created:
            try:
                resources_before = docker_resource_ids(self.project)
                result = self._compose("down", "--volumes", "--remove-orphans")
                self._require(result, "scoped R11 disposable project cleanup")
                if any(docker_resource_ids(self.project)):
                    raise AssertionError("R11 cleanup left project-owned containers, networks, or volumes")
                if not any(resources_before):
                    raise AssertionError("R11 teardown did not observe the disposable resources it owned")
                for service in ("backend", "simulator"):
                    image = f"{self.image_env['GPM_IMAGE_NAMESPACE']}/{service}:local"
                    inspected = subprocess.run(
                        ["docker", "image", "inspect", image], cwd=ROOT,
                        text=True, capture_output=True, check=False,
                    )
                    if inspected.returncode == 0:
                        removed = subprocess.run(
                            ["docker", "image", "rm", image], cwd=ROOT,
                            text=True, capture_output=True, check=False,
                        )
                        if removed.returncode:
                            raise AssertionError("R11 cleanup could not remove its uniquely tagged image")
            except (OSError, RuntimeError, AssertionError, ValueError) as exc:
                cleanup_errors.append(type(exc).__name__)
        manifest = {
            "source_sha": self.source_sha,
            "source_tree": self.source_tree,
            "tested_commit_sha": self.tested_sha,
            "tested_tree": self.tested_tree,
            "python": platform.python_version(),
            "runner": "GitHub-hosted Linux; GITHUB_ACTIONS=true",
            "compose_project": self.project,
            "database": "unique PostgreSQL service and volume in this project",
            "manager_test_profile_limits": self.profile_limits,
            "fault_proxy_observations": fault_observations,
            "scoped_cleanup": "PASS" if not cleanup_errors and self.created else "FAIL",
            "cleanup_error_types": cleanup_errors,
            "cases": self.results,
        }
        (self.evidence_dir / "r11-manifest.json").write_text(
            json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8"
        )
        try:
            _remove_r11_test_material(self.directory, self.env_file)
        except OSError as exc:
            cleanup_errors.append(type(exc).__name__)
        if cleanup_errors:
            raise AssertionError(f"R11 scoped cleanup failed ({', '.join(cleanup_errors)})")


@pytest.fixture(scope="module")
def r11_runtime():
    try:
        runtime = _R11Runtime()
    except Exception as error:
        evidence_dir = Path(os.environ.get("R11_EVIDENCE_DIR", ".")).resolve()
        evidence_dir.mkdir(parents=True, exist_ok=True)
        (evidence_dir / "r11-preflight-failure.json").write_text(
            json.dumps({"status": "FAIL", "error_type": type(error).__name__}, indent=2) + "\n",
            encoding="utf-8",
        )
        raise
    try:
        runtime.start()
        yield runtime
    finally:
        runtime.close()


def test_r11_f01_manager_restart_recovers_queued_job(r11_runtime: _R11Runtime) -> None:
    _execute_case(r11_runtime, "R11-F01", r11_runtime.case_f01)


def test_r11_f02_manager_restart_preserves_post_allocation_identity(r11_runtime: _R11Runtime) -> None:
    _execute_case(r11_runtime, "R11-F02", r11_runtime.case_f02)


def test_r11_f03_simulator_restart_recovers_running_attempt(r11_runtime: _R11Runtime) -> None:
    _execute_case(r11_runtime, "R11-F03", r11_runtime.case_f03)


def test_r11_f04_callback_ack_loss_retries_identical_bytes_after_api_restart(r11_runtime: _R11Runtime) -> None:
    _execute_case(r11_runtime, "R11-F04", r11_runtime.case_f04)


def test_r11_f05_api_restart_replays_committed_idempotent_admission(r11_runtime: _R11Runtime) -> None:
    _execute_case(r11_runtime, "R11-F05", r11_runtime.case_f05)


def test_r04_restart_after_deadline_prefers_authoritative_on_time_receipt(
    r11_runtime: _R11Runtime,
) -> None:
    _execute_case(r11_runtime, "R04-RESTART-AFTER-DEADLINE", r11_runtime.case_r04_restart_after_deadline)


def test_r11_f06_saturation_backpressure_preserves_and_resumes_durable_work(
    r11_runtime: _R11Runtime,
) -> None:
    _execute_case(r11_runtime, "R11-F06", r11_runtime.case_f06_saturation_backpressure)


def test_r11_f07_sigterm_during_active_dispatch_retains_durable_work(
    r11_runtime: _R11Runtime,
) -> None:
    _execute_case(r11_runtime, "R11-F07", r11_runtime.case_f07_active_shutdown_recovery)


def test_r11_f08_postgres_outage_fails_closed_and_reconciles_original_attempt(
    r11_runtime: _R11Runtime,
) -> None:
    _execute_case(r11_runtime, "R11-F08", r11_runtime.case_f08_postgres_outage_reconciliation)


def _execute_case(runtime: _R11Runtime, case: str, operation) -> None:
    try:
        operation()
    except Exception as error:
        for state_name in ("dispatch_state", "callback_state", "execution_state"):
            state = getattr(runtime, state_name, None)
            release = getattr(state, "release", None)
            if release is not None:
                try:
                    release.set()
                except (OSError, RuntimeError, ValueError):
                    pass
        failed_case = {"case": case, "status": "FAIL", "error_type": type(error).__name__}
        invariant_prefix = (
            "R210 once-only terminal, release, capacity, Inbox or Outbox invariant failed: "
        )
        if type(error) is AssertionError and str(error).startswith(invariant_prefix):
            failed_case["failed_invariants"] = str(error)[len(invariant_prefix):]
        runnable_prefix = "R11 durable recovery predicate did not establish one runnable original Attempt; failed predicates: "
        if type(error) is AssertionError and str(error).startswith(runnable_prefix):
            failed_case["failed_predicates"] = str(error)[len(runnable_prefix):]
        if type(error) is AssertionError and str(error).startswith(_R04_DIAGNOSTIC_PREFIX):
            try:
                diagnostic = json.loads(str(error)[len(_R04_DIAGNOSTIC_PREFIX):])
            except (TypeError, ValueError):
                diagnostic = None
            if (type(diagnostic) is dict
                    and set(diagnostic) == {"failed_predicates", "observed", "expected"}
                    and type(diagnostic["failed_predicates"]) is list
                    and all(type(item) is str for item in diagnostic["failed_predicates"])):
                failed_case["finalization_diagnostic"] = diagnostic
        runtime._write_case(failed_case)
        raise
