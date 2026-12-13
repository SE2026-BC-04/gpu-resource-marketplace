"""Test-only Compose-network fault proxy for the R11 recovery E2E.

This process runs only in the uniquely labelled disposable R11 Compose project.
It forwards the two approved service directions and exposes a token-protected
control listener only on that project's private Compose network.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

MAX_BODY_BYTES = 32 * 1024
MAX_OBSERVATIONS = 32
BARRIER_AUTO_RELEASE_SECONDS = 45.0
CALLBACK_PATH = "/internal/v1/results/callback"
EXECUTION_PATH = "/internal/v1/executions"
SIMULATOR_PATHS = frozenset({
    "/internal/v1/signer-proof",
    EXECUTION_PATH,
})
CHANNEL_MODES = {
    "dispatch": frozenset({"hold-dispatch-ack", "hold-dispatch-success"}),
    "callback": frozenset({"drop-before-forward", "hold-callback-ack", "observe"}),
    "execution": frozenset({"hold-simulation"}),
}
RECOVERY_SCENARIOS = frozenset(
    [f"R11-F0{i}" for i in range(1, 9)] + ["R04-RESTART-AFTER-DEADLINE"]
)


def _select_simulator_upstream(
    path: str,
    body: bytes,
    *,
    primary: tuple[str, int],
    secondary: tuple[str, int] | None,
    secondary_worker_id: str | None,
) -> tuple[str, int]:
    """Route only a canonical request for the explicitly provisioned test Worker."""
    if secondary is None or secondary_worker_id is None or path not in SIMULATOR_PATHS:
        return primary
    try:
        payload = json.loads(body)
        worker_id = payload.get("worker_id") if type(payload) is dict else None
        parsed = UUID(worker_id) if type(worker_id) is str else None
    except (ValueError, UnicodeError, TypeError):
        return primary
    if parsed is not None and parsed.version == 4 and str(parsed) == worker_id == secondary_worker_id:
        return secondary
    return primary


class _Barrier:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.observation_condition = threading.Condition(self.lock)
        self.mode: str | None = None
        self.used = False
        self.reached = threading.Event()
        self.release = threading.Event()
        self.observations: list[dict[str, Any]] = []
        self.observation_count = 0
        self.observations_truncated = False
        self.body_sha256_first: str | None = None
        self.body_sha256_consistent = True
        self.scenario: str | None = None
        self.expected_path: str | None = None
        self.api_generation: str | None = None
        self.api_generation_required = False

    def arm(
        self,
        mode: str,
        *,
        scenario: str | None = None,
        expected_path: str | None = None,
    ) -> bool:
        with self.lock:
            self.mode = mode
            self.used = False
            self.reached.clear()
            self.release.clear()
            self.observations.clear()
            self.observation_count = 0
            self.observations_truncated = False
            self.body_sha256_first = None
            self.body_sha256_consistent = True
            self.scenario = scenario
            self.expected_path = expected_path
            self.api_generation = None
            self.api_generation_required = False
        return True

    def claim_mode_context(
        self, request_path: str
    ) -> tuple[str | None, str | None, str | None, bool]:
        with self.lock:
            scenario = self.scenario
            api_generation = self.api_generation
            generation_required = self.api_generation_required
            if self.mode is None or self.used:
                return None, scenario, api_generation, generation_required
            required_path = self.expected_path
            if self.mode == "hold-dispatch-ack":
                required_path = required_path or EXECUTION_PATH
            if required_path is not None and request_path != required_path:
                return None, scenario, api_generation, generation_required
            self.used = True
            return self.mode, scenario, api_generation, generation_required

    def claim_mode(self, request_path: str) -> str | None:
        """Return just the test barrier mode for callers without observations."""
        return self.claim_mode_context(request_path)[0]

    def set_api_generation(self, generation: str | None) -> None:
        with self.lock:
            self.api_generation = generation
            self.api_generation_required = True

    def api_generation_snapshot(self) -> tuple[str | None, bool]:
        with self.lock:
            return self.api_generation, self.api_generation_required

    def observe(self, **value: Any) -> dict[str, Any]:
        with self.observation_condition:
            self.observation_count += 1
            digest = value.get("body_sha256")
            if type(digest) is str:
                if self.body_sha256_first is None:
                    self.body_sha256_first = digest
                elif digest != self.body_sha256_first:
                    self.body_sha256_consistent = False
            if len(self.observations) < MAX_OBSERVATIONS:
                self.observations.append(value)
            else:
                self.observations_truncated = True
                self.observations[-1] = value
            self.observation_condition.notify_all()
            return value

    def wait_for_callback_duplicate(
        self,
        result_id: str,
        timeout: float,
        *,
        api_generation: str | None = None,
        body_sha256: str | None = None,
    ) -> bool:
        deadline = time.monotonic() + timeout
        expected_generation = api_generation or self.api_generation
        with self.observation_condition:
            while not any(
                item.get("upstream_status") == 202
                and type(item.get("upstream_content_type")) is str
                and item["upstream_content_type"].split(";", 1)[0].lower() == "application/json"
                and item.get("response_receipt_status") == "DUPLICATE"
                and item.get("response_result_id") == result_id
                and (expected_generation is None or item.get("api_generation") == expected_generation)
                and (body_sha256 is None or item.get("body_sha256") == body_sha256)
                for item in self.observations
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.observation_condition.wait(remaining)
            return True

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "observations": [dict(item) for item in self.observations],
                "observation_count": self.observation_count,
                "observations_truncated": self.observations_truncated,
                "body_sha256_first": self.body_sha256_first,
                "body_sha256_consistent": self.body_sha256_consistent,
            }

    def update_observation(self, observation: dict[str, Any], **value: Any) -> None:
        with self.observation_condition:
            if any(item is observation for item in self.observations):
                observation.update(value)
                self.observation_condition.notify_all()

    def wait_for_client_response_write(self, body_sha256: str, timeout: float) -> bool:
        with self.observation_condition:
            return self.observation_condition.wait_for(
                lambda: any(
                    item.get("body_sha256") == body_sha256
                    and item.get("client_response_write_completed") is True
                    for item in self.observations
                ),
                timeout=timeout,
            )

    def release_barrier(self) -> None:
        self.release.set()


class R11FaultProxy:
    """Fixed-route bounded proxy and private test-control endpoint."""

    def __init__(
        self,
        *,
        control_token: str,
        simulator_origin: str,
        api_origin: str,
        secondary_simulator_origin: str | None = None,
        secondary_worker_id: str | None = None,
        data_port: int = 8080,
        control_port: int = 8081,
        listen_host: str = "0.0.0.0",
    ) -> None:
        if not control_token or not simulator_origin or not api_origin:
            raise ValueError("R11 proxy configuration is incomplete")
        simulator = urlsplit(simulator_origin)
        api = urlsplit(api_origin)
        if simulator.scheme != "http" or api.scheme != "http" or not simulator.hostname or not api.hostname:
            raise ValueError("R11 proxy upstreams must be fixed HTTP origins")
        if (simulator.path or simulator.query or simulator.fragment or simulator.username or simulator.password
                or api.path or api.query or api.fragment or api.username or api.password):
            raise ValueError("R11 proxy upstreams must not contain paths")
        if (secondary_simulator_origin is None) != (secondary_worker_id is None):
            raise ValueError("R11 secondary simulator route is incomplete")
        secondary: tuple[str, int] | None = None
        if secondary_simulator_origin is not None:
            parsed_secondary = urlsplit(secondary_simulator_origin)
            try:
                parsed_worker = UUID(secondary_worker_id)
            except (TypeError, ValueError):
                raise ValueError("R11 secondary Worker identity is invalid") from None
            if (
                parsed_secondary.scheme != "http"
                or not parsed_secondary.hostname
                or parsed_secondary.path
                or parsed_secondary.query
                or parsed_secondary.fragment
                or parsed_secondary.username
                or parsed_secondary.password
                or parsed_worker.version != 4
                or str(parsed_worker) != secondary_worker_id
            ):
                raise ValueError("R11 secondary simulator route is invalid")
            secondary = (parsed_secondary.hostname, parsed_secondary.port or 80)
        self._token = control_token.encode("utf-8")
        self._upstreams = {
            "dispatch": (simulator.hostname, simulator.port or 80),
            "callback": (api.hostname, api.port or 80),
        }
        self._secondary_upstream = secondary
        self._secondary_worker_id = secondary_worker_id
        self._states = {name: _Barrier() for name in (*self._upstreams, "execution")}
        self._data_server = self._server(listen_host, data_port, self._data_handler())
        self._control_server = self._server(listen_host, control_port, self._control_handler())
        self._threads: list[threading.Thread] = []

    @staticmethod
    def _server(host: str, port: int, handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
        server = ThreadingHTTPServer((host, port), handler)
        server.daemon_threads = True
        return server

    @staticmethod
    def _json_response(handler: BaseHTTPRequestHandler, status: int, value: Any) -> None:
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        try:
            handler.wfile.write(body)
        except OSError:
            return
        handler.close_connection = True

    @staticmethod
    def _empty_response(handler: BaseHTTPRequestHandler, status: int) -> bool:
        try:
            handler.send_response(status)
            handler.send_header("Content-Length", "0")
            handler.send_header("Connection", "close")
            handler.end_headers()
        except OSError:
            handler.close_connection = True
            return False
        handler.close_connection = True
        return True

    def _data_handler(self) -> type[BaseHTTPRequestHandler]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/health":
                    owner._empty_response(self, 200)
                else:
                    owner._empty_response(self, 404)

            def do_POST(self) -> None:
                if self.path == CALLBACK_PATH:
                    channel = "callback"
                elif self.path in SIMULATOR_PATHS:
                    channel = "dispatch"
                else:
                    owner._empty_response(self, 404)
                    return

                raw_length = self.headers.get("Content-Length")
                if raw_length is None or not raw_length.isdecimal():
                    owner._empty_response(self, 400)
                    return
                length = int(raw_length)
                if length > MAX_BODY_BYTES:
                    owner._empty_response(self, 413)
                    return
                body = self.rfile.read(length)
                if len(body) != length:
                    owner._empty_response(self, 400)
                    return
                state = owner._states[channel]
                mode, scenario, api_generation, generation_required = state.claim_mode_context(self.path)
                digest = hashlib.sha256(body).hexdigest()
                observation_context = {"request_path": self.path}
                if scenario is not None:
                    observation_context["scenario"] = scenario
                if channel == "dispatch" and self.path == EXECUTION_PATH:
                    observation_context.update(owner._dispatch_identity(body))
                if channel == "callback":
                    if api_generation is not None:
                        observation_context["api_generation"] = api_generation
                    if generation_required and api_generation is None:
                        state.observe(
                            body_sha256=digest,
                            body_bytes=len(body),
                            phase="api-generation-unbound",
                            **observation_context,
                        )
                        owner._empty_response(self, 503)
                        return

                if mode == "drop-before-forward":
                    observation = state.observe(
                        body_sha256=digest, body_bytes=len(body), phase="held-before-upstream",
                        **observation_context,
                    )
                    state.reached.set()
                    if not state.release.wait(BARRIER_AUTO_RELEASE_SECONDS):
                        owner._empty_response(self, 503)
                    else:
                        delivered = owner._empty_response(self, 502)
                        state.update_observation(
                            observation,
                            client_response_status=502 if delivered else None,
                            client_response_write_completed=delivered,
                        )
                    return

                try:
                    status, headers, response_body = owner._forward(channel, self.path, body, self.headers)
                except (OSError, http.client.HTTPException, TimeoutError):
                    state.observe(
                        body_sha256=digest,
                        body_bytes=len(body),
                        phase="upstream-error",
                        **observation_context,
                    )
                    owner._empty_response(self, 502)
                    return

                response_observation = owner._response_observation(status, headers, response_body)
                observation = state.observe(
                    body_sha256=digest,
                    body_bytes=len(body),
                    phase="upstream-response",
                    **observation_context,
                    **response_observation,
                )
                if mode == "hold-dispatch-success":
                    state.reached.set()
                    if not state.release.wait(BARRIER_AUTO_RELEASE_SECONDS):
                        owner._empty_response(self, 503)
                    else:
                        owner._respond_upstream(self, status, response_body, headers)
                    return
                if mode in {"hold-dispatch-ack", "hold-callback-ack"}:
                    state.reached.set()
                    if not state.release.wait(BARRIER_AUTO_RELEASE_SECONDS):
                        owner._empty_response(self, 503)
                    else:
                        delivered = owner._empty_response(self, 502)
                        state.update_observation(
                            observation,
                            client_response_status=502 if delivered else None,
                            client_response_write_completed=delivered,
                        )
                    return
                owner._respond_upstream(self, status, response_body, headers)

        return Handler

    @staticmethod
    def _dispatch_identity(body: bytes) -> dict[str, str]:
        """Retain only canonical public dispatch IDs, never the request payload."""
        try:
            value = json.loads(body)
        except (ValueError, UnicodeError):
            return {}
        fields = ("outbox_event_id", "job_id", "attempt_id")
        if type(value) is not dict or any(type(value.get(name)) is not str for name in fields):
            return {}
        for name in fields:
            try:
                parsed = UUID(value[name])
            except ValueError:
                return {}
            if parsed.version != 4 or str(parsed) != value[name]:
                return {}
        return {name: value[name] for name in fields}

    def _forward(self, channel: str, path: str, body: bytes, incoming_headers):
        host, port = self._upstreams[channel]
        if channel == "dispatch":
            host, port = _select_simulator_upstream(
                path,
                body,
                primary=self._upstreams[channel],
                secondary=self._secondary_upstream,
                secondary_worker_id=self._secondary_worker_id,
            )
        connection = http.client.HTTPConnection(host, port, timeout=10)
        headers = {
            name: incoming_headers[name]
            for name in ("Authorization", "Content-Type", "Accept", "Idempotency-Key")
            if incoming_headers.get(name) is not None
        }
        headers["Content-Length"] = str(len(body))
        try:
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            response_body = response.read(MAX_BODY_BYTES + 1)
            if len(response_body) > MAX_BODY_BYTES:
                raise OSError("R11 proxy upstream response exceeded bound")
            safe_headers = {
                name: value for name, value in response.getheaders()
                if name.lower() == "content-type"
            }
            return response.status, safe_headers, response_body
        finally:
            connection.close()

    @staticmethod
    def _response_observation(status: int, headers: dict[str, str], body: bytes) -> dict[str, Any]:
        content_type = next(
            (value for name, value in headers.items() if name.lower() == "content-type"), None
        )
        observation: dict[str, Any] = {
            "upstream_status": status,
            "upstream_content_type": content_type,
            "upstream_response_bytes": len(body),
            "upstream_response_sha256": hashlib.sha256(body).hexdigest(),
        }
        if status != 202 or type(content_type) is not str or not content_type.lower().startswith("application/json"):
            return observation
        try:
            value = json.loads(body)
        except (ValueError, UnicodeError):
            return observation
        if type(value) is not dict or set(value) != {"receipt_status", "result_id"}:
            return observation
        receipt_status, result_id = value["receipt_status"], value["result_id"]
        if receipt_status not in {"STORED", "DUPLICATE"} or type(result_id) is not str:
            return observation
        try:
            parsed = UUID(result_id)
        except ValueError:
            return observation
        if parsed.version != 4 or str(parsed) != result_id:
            return observation
        observation["response_receipt_status"] = receipt_status
        observation["response_result_id"] = result_id
        return observation

    def _respond_upstream(self, handler: BaseHTTPRequestHandler, status: int, body: bytes, headers) -> None:
        handler.send_response(status)
        for name, value in headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        if body:
            try:
                handler.wfile.write(body)
            except OSError:
                return
        handler.close_connection = True

    def _control_handler(self) -> type[BaseHTTPRequestHandler]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                return

            def _authorized(self) -> bool:
                supplied = self.headers.get("Authorization", "")
                expected = "Bearer " + owner._token.decode("utf-8")
                return hmac.compare_digest(supplied, expected)

            def _channel(self):
                pieces = self.path.split("/")
                if len(pieces) != 6 or pieces[:4] != ["", "__r11", "control", "v1"]:
                    return None, None
                name = pieces[4]
                if name not in owner._states:
                    return None, None
                action = pieces[5] if len(pieces) > 5 else ""
                return name, action

            def do_GET(self) -> None:
                if not self._authorized():
                    owner._empty_response(self, 401)
                    return
                name, action = self._channel()
                if name is None or action != "state":
                    owner._empty_response(self, 404)
                    return
                owner._json_response(self, 200, owner._states[name].snapshot())

            def do_POST(self) -> None:
                if not self._authorized():
                    owner._empty_response(self, 401)
                    return
                name, action = self._channel()
                if name is None or action not in {
                    "arm", "release", "wait-reached", "wait-callback-duplicate", "enter",
                    "set-api-generation",
                }:
                    owner._empty_response(self, 404)
                    return
                if action == "enter" and name != "execution":
                    owner._empty_response(self, 404)
                    return
                if action == "wait-callback-duplicate" and name != "callback":
                    owner._empty_response(self, 404)
                    return
                if action == "set-api-generation" and name != "callback":
                    owner._empty_response(self, 404)
                    return
                raw_length = self.headers.get("Content-Length", "0")
                if not raw_length.isdecimal() or int(raw_length) > 1024:
                    owner._empty_response(self, 400)
                    return
                try:
                    payload = json.loads(self.rfile.read(int(raw_length)) or b"{}")
                except (ValueError, UnicodeError):
                    owner._empty_response(self, 400)
                    return
                if type(payload) is not dict:
                    owner._empty_response(self, 400)
                    return
                state = owner._states[name]
                if action == "enter":
                    job_id = payload.get("job_id")
                    if type(job_id) is not str:
                        owner._empty_response(self, 400)
                        return
                    try:
                        parsed_job_id = UUID(job_id)
                    except ValueError:
                        owner._empty_response(self, 400)
                        return
                    if parsed_job_id.version != 4 or str(parsed_job_id) != job_id:
                        owner._empty_response(self, 400)
                        return
                    mode, scenario, _api_generation, _generation_required = state.claim_mode_context(
                        "/__r11/production-simulate"
                    )
                    if mode is None:
                        owner._json_response(self, 200, {"held": False})
                        return
                    observation = {"phase": "production-simulate-entered", "job_id": job_id}
                    if scenario is not None:
                        observation["scenario"] = scenario
                    state.observe(**observation)
                    state.reached.set()
                    if not state.release.wait(90):
                        owner._json_response(self, 503, {"held": True, "released": False})
                    else:
                        owner._json_response(self, 200, {"held": True})
                    return
                if action == "arm":
                    mode = payload.get("mode")
                    if type(mode) is not str or mode not in CHANNEL_MODES[name]:
                        owner._empty_response(self, 400)
                        return
                    scenario = payload.get("scenario")
                    expected_path = payload.get("expected_path")
                    if scenario is not None and (
                        type(scenario) is not str or scenario not in RECOVERY_SCENARIOS
                    ):
                        owner._empty_response(self, 400)
                        return
                    if expected_path is not None and (
                        type(expected_path) is not str or expected_path not in SIMULATOR_PATHS
                    ):
                        owner._empty_response(self, 400)
                        return
                    if mode in {"hold-dispatch-ack", "hold-dispatch-success"} \
                            and expected_path not in {None, EXECUTION_PATH}:
                        owner._empty_response(self, 400)
                        return
                    state.arm(mode, scenario=scenario, expected_path=expected_path)
                    owner._json_response(self, 200, {"armed": True})
                elif action == "set-api-generation":
                    generation = payload.get("generation")
                    if generation is not None and (
                            type(generation) is not str or len(generation) > 96
                            or len(generation.split(":")) != 3
                            or not generation.split(":")[0].isalnum()
                            or not generation.split(":")[1].isdecimal()
                            or int(generation.split(":")[1]) <= 0
                            or len(generation.split(":")[2]) != 16
                            or any(char not in "0123456789abcdef" for char in generation.split(":")[2])):
                        owner._empty_response(self, 400)
                        return
                    state.set_api_generation(generation)
                    owner._json_response(self, 200, {"configured": True})
                elif action == "wait-callback-duplicate":
                    result_id = payload.get("result_id")
                    timeout = payload.get("timeout")
                    api_generation = payload.get("api_generation")
                    body_sha256 = payload.get("body_sha256")
                    try:
                        parsed_result_id = UUID(result_id) if type(result_id) is str else None
                    except ValueError:
                        parsed_result_id = None
                    if (parsed_result_id is None or parsed_result_id.version != 4
                            or str(parsed_result_id) != result_id
                            or type(timeout) not in {int, float} or not 0 < timeout <= 60):
                        owner._empty_response(self, 400)
                        return
                    if (api_generation is not None and type(api_generation) is not str
                            or body_sha256 is not None
                            and (type(body_sha256) is not str or len(body_sha256) != 64
                                 or any(char not in "0123456789abcdef" for char in body_sha256))):
                        owner._empty_response(self, 400)
                        return
                    matched = state.wait_for_callback_duplicate(
                        result_id, timeout, api_generation=api_generation, body_sha256=body_sha256
                    )
                    owner._json_response(self, 200, {
                        "matched": matched,
                        "observation_count": state.snapshot()["observation_count"],
                    })
                elif action == "release":
                    state.release_barrier()
                    owner._json_response(self, 200, {"released": True})
                else:
                    timeout = payload.get("timeout")
                    if type(timeout) not in {int, float} or not 0 < timeout <= 60:
                        owner._empty_response(self, 400)
                        return
                    reached = state.reached.wait(timeout)
                    owner._json_response(self, 200 if reached else 408, {"reached": reached})

        return Handler

    def start(self) -> None:
        for server in (self._data_server, self._control_server):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        for server in (self._data_server, self._control_server):
            server.shutdown()
            server.server_close()
        for thread in self._threads:
            thread.join(timeout=5)


def main() -> None:
    proxy = R11FaultProxy(
        control_token=os.environ["R11_PROXY_CONTROL_TOKEN"],
        simulator_origin=os.environ.get("R11_PROXY_SIMULATOR_ORIGIN", "http://simulator:8080"),
        api_origin=os.environ.get("R11_PROXY_API_ORIGIN", "http://api:8000"),
        secondary_simulator_origin=os.environ.get("R11_PROXY_SECONDARY_SIMULATOR_ORIGIN"),
        secondary_worker_id=os.environ.get("R11_PROXY_SECONDARY_WORKER_ID"),
    )
    proxy.start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        proxy.close()


if __name__ == "__main__":
    main()
