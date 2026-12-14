"""Run bounded real API processes for disposable PERF-736 identity login only.

This helper never sets credentials or production configuration. API settings are
inherited from explicitly supplied TEST_PROFILE environment variables; only the
loopback port varies between processes. It is not the integrated five-service SUT.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
import time
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class DisposableApiReplicaError(RuntimeError):
    """Safe failure without settings, credentials or response bodies."""


def validate_replica_settings(host: str, first_port: int, replica_count: int, startup_timeout_seconds: int) -> tuple[str, ...]:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise DisposableApiReplicaError("disposable API replicas must bind only to loopback")
    if not 1 <= replica_count <= 8 or not 1 <= first_port <= 65535 or first_port + replica_count - 1 > 65535:
        raise DisposableApiReplicaError("API replica count or port range is invalid")
    if not 1 <= startup_timeout_seconds <= 180:
        raise DisposableApiReplicaError("API startup timeout is outside the bounded range")
    return tuple(f"http://{host}:{first_port + index}" for index in range(replica_count))


def _serve(host: str, port: int) -> None:
    from gpu_marketplace.api.__main__ import _application
    from gpu_marketplace.common.config import Settings
    import uvicorn

    settings = Settings(api_host=host, api_port=port)
    uvicorn.run(_application(settings), host=host, port=port, log_config=None, access_log=False)


def _probe(base_url: str) -> bool:
    try:
        request = Request(f"{base_url}/api/v1/auth/me", method="GET")
        with urlopen(request, timeout=1) as response:
            return response.status == 200
    except HTTPError as error:
        # The API must challenge a missing bearer token (401). urllib raises on that
        # status; only the exact expected status is accepted as a ready auth route.
        return error.code == 401
    except (URLError, TimeoutError, OSError):
        return False


def wait_until_ready(
    urls: tuple[str, ...],
    processes: list[multiprocessing.Process],
    *,
    timeout_seconds: int,
    probe: Callable[[str], bool] = _probe,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    ready: set[str] = set()
    while len(ready) < len(urls):
        for process in processes:
            if not process.is_alive():
                raise DisposableApiReplicaError("a disposable API replica exited during startup")
        for url in urls:
            if url not in ready and probe(url):
                ready.add(url)
        if len(ready) == len(urls):
            return
        if time.monotonic() >= deadline:
            raise DisposableApiReplicaError("disposable API replicas did not become ready before timeout")
        sleep(0.2)


def run_replicas(host: str, first_port: int, replica_count: int, startup_timeout_seconds: int) -> int:
    urls = validate_replica_settings(host, first_port, replica_count, startup_timeout_seconds)
    context = multiprocessing.get_context("spawn")
    processes = [
        context.Process(target=_serve, args=(host, first_port + index), name=f"perf736-api-{index + 1}")
        for index in range(replica_count)
    ]
    try:
        for process in processes:
            process.start()
        wait_until_ready(urls, processes, timeout_seconds=startup_timeout_seconds)
        print(json.dumps({"status": "DISPOSABLE_API_REPLICAS_READY", "replica_count": len(urls), "base_urls": urls}))
        while all(process.is_alive() for process in processes):
            time.sleep(0.5)
        raise DisposableApiReplicaError("a disposable API replica exited during inventory run")
    except KeyboardInterrupt:
        print(json.dumps({"status": "DISPOSABLE_API_REPLICAS_STOPPING", "replica_count": len(processes)}))
        return 0
    except DisposableApiReplicaError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
        for process in processes:
            if process.pid is not None:
                process.join(timeout=10)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--first-port", type=int, required=True)
    parser.add_argument("--replica-count", type=int, required=True)
    parser.add_argument("--startup-timeout-seconds", type=int, required=True)
    args = parser.parse_args()
    try:
        return run_replicas(args.host, args.first_port, args.replica_count, args.startup_timeout_seconds)
    except DisposableApiReplicaError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
