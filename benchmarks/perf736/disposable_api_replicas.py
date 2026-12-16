"""Run bounded real API processes for disposable PERF-736 identity login only.

This helper never sets credentials or production configuration. API settings are
inherited from explicitly supplied TEST_PROFILE environment variables; only the
loopback port varies between processes. It is not the integrated five-service SUT.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import multiprocessing
import os
import sys
import time
from pathlib import Path
from uuid import uuid4
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import text
from sqlalchemy.engine import make_url

from .fixture_database import (
    capture_fixture_snapshot,
    create_fixture_engine,
    database_identity_from_connection,
)
from .fixture_attestation import fixture_dirty_marker_path, process_start_identity
from .fixture_provisioner import (
    assert_disposable_target,
    normalized_fixture_snapshot_sha256,
    validate_fixture_plan,
    write_private_json,
)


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


def _serve(
    host: str,
    port: int,
    identity_queue,
    *,
    expected_database: str,
    expected_instance_sha256: str,
    expected_alembic_revision: str,
) -> None:  # noqa: ANN001
    from gpu_marketplace.common.config import Settings
    import uvicorn

    base_url = f"http://{host}:{port}"
    try:
        settings = Settings(api_host=host, api_port=port)
        validate_api_database_url(settings.database_url, expected_database=expected_database)
        _engine_url, engine = create_fixture_engine(settings.database_url)
        try:
            with engine.connect() as connection:
                current_database, current_role, current_schema = connection.execute(
                    text("SELECT current_database(), current_user, current_schema()")
                ).one()
                if current_database != expected_database or current_role != "gpm_api_app" or current_schema != "public":
                    raise DisposableApiReplicaError("API replica live database identity does not match the disposable target")
                identity = database_identity_from_connection(connection)
                revision = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
                if identity["server_instance_sha256"] != expected_instance_sha256 or revision != [expected_alembic_revision]:
                    raise DisposableApiReplicaError("API replica is connected to a different fixture or schema revision")
            process_generation = process_start_identity(os.getpid())
            if process_generation is None:
                raise DisposableApiReplicaError("API replica process generation could not be attested")
            identity_queue.put({
                "state": "VERIFIED",
                "base_url": base_url,
                "pid": os.getpid(),
                "process_start_identity": process_generation,
                "database_instance_sha256": identity["server_instance_sha256"],
            })
        finally:
            engine.dispose()
        from gpu_marketplace.api.__main__ import _application
        uvicorn.run(_application(settings), host=host, port=port, log_config=None, access_log=False)
    except Exception:
        identity_queue.put({"state": "REFUSED", "base_url": base_url, "pid": os.getpid()})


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


def _verify_owner_fixture(
    database_url: str,
    plan: dict[str, object],
    snapshot: dict[str, object],
    *,
    expected_database: str,
    expected_role: str,
    confirmation: str,
    expected_alembic_revision: str,
) -> dict[str, str]:
    url, engine = create_fixture_engine(database_url)
    try:
        with engine.connect() as connection:
            database, role, schema = connection.execute(
                text("SELECT current_database(), current_user, current_schema()")
            ).one()
            assert_disposable_target(
                url,
                expected_database=expected_database,
                expected_role=expected_role,
                current_database=database,
                current_role=role,
                confirmation=confirmation,
            )
            revision = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
            if schema != "public" or revision != [expected_alembic_revision]:
                raise DisposableApiReplicaError("owner preflight database schema does not match the approved fixture")
            runtime_connections = connection.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                "AND usename IN ('gpm_api_app','gpm_manager_app','gpm_provision_app') "
                "AND pid <> pg_backend_pid()"
            )).scalar_one()
            if runtime_connections:
                raise DisposableApiReplicaError("fixture must be isolated from other API, Manager, and provisioning processes")
            identity = database_identity_from_connection(connection)
        live_snapshot = capture_fixture_snapshot(engine, plan)
        if live_snapshot.get("sha256") != snapshot.get("sha256"):
            raise DisposableApiReplicaError("live fixture does not match the approved clean snapshot")
        if live_snapshot.get("summary", {}).get("plan_sha256") != plan.get("plan_sha256"):
            raise DisposableApiReplicaError("live fixture plan identity does not match the approved plan")
        if snapshot.get("summary", {}).get("database_identity") != identity:
            raise DisposableApiReplicaError("snapshot belongs to a different disposable PostgreSQL instance")
        return identity
    except DisposableApiReplicaError:
        raise
    except Exception:
        raise DisposableApiReplicaError("owner fixture identity preflight failed; database details are redacted") from None
    finally:
        engine.dispose()


def validate_replica_reports(reports: list[dict[str, object]], urls: tuple[str, ...], instance_sha256: str) -> None:
    if (
        len(reports) != len(urls)
        or [report.get("base_url") for report in reports] != list(urls)
        or any(
            report.get("state") != "VERIFIED"
            or report.get("database_instance_sha256") != instance_sha256
            or type(report.get("pid")) is not int
            or report["pid"] < 1
            or not isinstance(report.get("process_start_identity"), str)
            or process_start_identity(report["pid"]) != report["process_start_identity"]
            for report in reports
        )
    ):
        raise DisposableApiReplicaError("an API replica refused or mismatched the disposable database identity")


def validate_api_database_url(database_url: str, *, expected_database: str) -> None:
    try:
        url = make_url(database_url)
    except Exception:
        raise DisposableApiReplicaError("API replica database URL is invalid") from None
    if (
        url.drivername != "postgresql+psycopg"
        or url.database != expected_database
        or url.username != "gpm_api_app"
        or (url.host or "").lower() not in {"localhost", "127.0.0.1", "::1", "postgres"}
    ):
        raise DisposableApiReplicaError("API replica database target is not the approved disposable API role")


def run_replicas(
    host: str,
    first_port: int,
    replica_count: int,
    startup_timeout_seconds: int,
    *,
    fixture_database_url: str,
    plan: dict[str, object],
    snapshot: dict[str, object],
    expected_database: str,
    expected_role: str,
    confirmation: str,
    expected_alembic_revision: str,
    attestation_output: Path,
    repository_root: Path,
) -> int:
    urls = validate_replica_settings(host, first_port, replica_count, startup_timeout_seconds)
    identity = _verify_owner_fixture(
        fixture_database_url,
        plan,
        snapshot,
        expected_database=expected_database,
        expected_role=expected_role,
        confirmation=confirmation,
        expected_alembic_revision=expected_alembic_revision,
    )
    dirty_marker_path = fixture_dirty_marker_path(identity["database_lineage_sha256"])
    if dirty_marker_path.exists() or dirty_marker_path.is_symlink():
        raise DisposableApiReplicaError("fixture database instance has a mutation-attempt marker; restore it before API launch")
    context = multiprocessing.get_context("spawn")
    identity_queue = context.Queue()
    processes = [
        context.Process(
            target=_serve,
            args=(host, first_port + index, identity_queue),
            kwargs={
                "expected_database": expected_database,
                "expected_instance_sha256": identity["server_instance_sha256"],
                "expected_alembic_revision": expected_alembic_revision,
            },
            name=f"perf736-api-{index + 1}",
        )
        for index in range(replica_count)
    ]
    try:
        for process in processes:
            process.start()
        verified = []
        deadline = time.monotonic() + startup_timeout_seconds
        for _ in processes:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DisposableApiReplicaError("API replicas did not verify their database identity before timeout")
            try:
                report = identity_queue.get(timeout=remaining)
            except Exception:
                raise DisposableApiReplicaError("API replica database identity verification timed out") from None
            verified.append(report)
        verified.sort(key=lambda report: urls.index(report.get("base_url")) if report.get("base_url") in urls else len(urls))
        validate_replica_reports(verified, urls, identity["server_instance_sha256"])
        wait_until_ready(urls, processes, timeout_seconds=startup_timeout_seconds)
        attestation = {
            "schema": "perf736.disposable-api-attestation.v2",
            "state": "CLEAN",
            "attestation_id": str(uuid4()),
            "created_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "fixture_plan_sha256": plan["plan_sha256"],
            "fixture_snapshot_sha256": snapshot["sha256"],
            "database_identity": identity,
            "dirty_marker": str(dirty_marker_path.resolve()),
            "replicas": [
                {
                    "base_url": report["base_url"],
                    "pid": report["pid"],
                    "process_start_identity": report["process_start_identity"],
                    "database_instance_sha256": report["database_instance_sha256"],
                }
                for report in verified
            ],
        }
        write_private_json(attestation_output, attestation, repository_root=repository_root)
        print(json.dumps({"status": "DISPOSABLE_API_REPLICAS_READY", "replica_count": len(urls), "base_urls": urls, "attestation": str(attestation_output), "fixture_snapshot_sha256": snapshot["sha256"]}))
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
            if process.pid is not None and process.is_alive():
                process.terminate()
        for process in processes:
            if process.pid is not None:
                process.join(timeout=10)
                if process.is_alive():
                    process.kill()
                    process.join(timeout=5)
        identity_queue.close()
        identity_queue.join_thread()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--first-port", type=int, required=True)
    parser.add_argument("--replica-count", type=int, required=True)
    parser.add_argument("--startup-timeout-seconds", type=int, required=True)
    parser.add_argument("--profile", choices=("TEST_PROFILE",), required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--fixture-database-url-env", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--expected-role", required=True)
    parser.add_argument("--confirm-database", required=True)
    parser.add_argument("--expected-alembic-revision", required=True)
    parser.add_argument("--attestation-output", type=Path, required=True)
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[2]
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
        validate_fixture_plan(plan)
        fixture_url = os.environ.get(args.fixture_database_url_env, "")
        if not fixture_url or snapshot.get("schema") != "perf736.fixture-snapshot.v1" or snapshot.get("sha256") != normalized_fixture_snapshot_sha256(snapshot.get("summary", {})):
            raise DisposableApiReplicaError("approved owner connection and normalized snapshot are required")
        if snapshot.get("summary", {}).get("plan_sha256") != plan.get("plan_sha256"):
            raise DisposableApiReplicaError("snapshot does not match the explicit fixture plan")
        return run_replicas(
            args.host,
            args.first_port,
            args.replica_count,
            args.startup_timeout_seconds,
            fixture_database_url=fixture_url,
            plan=plan,
            snapshot=snapshot,
            expected_database=args.expected_database,
            expected_role=args.expected_role,
            confirmation=args.confirm_database,
            expected_alembic_revision=args.expected_alembic_revision,
            attestation_output=args.attestation_output,
            repository_root=root,
        )
    except DisposableApiReplicaError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except Exception:
        print("ERROR: disposable fixture/API preflight failed; database details are redacted", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
