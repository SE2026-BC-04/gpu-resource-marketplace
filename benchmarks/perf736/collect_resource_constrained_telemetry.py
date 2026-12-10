"""Capture real local Docker, host and PostgreSQL observations for exploratory PERF-736 runs.

This collector is deliberately separate from the ADR-007 Prometheus collector and
normative analyzer. It records missing instrumentation as unavailable and always
labels its output RESOURCE_CONSTRAINED_BENCHMARK / NOT_EVALUATED.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .fixture_provisioner import write_private_bytes

RESOURCE_CONSTRAINED_PROFILE = "RESOURCE_CONSTRAINED_BENCHMARK"
SCHEMA = "perf736.resource-constrained-telemetry.v1"
UNAVAILABLE_RUNTIME_SIGNALS = (
    "sqlalchemy_pool_wait_count",
    "sqlalchemy_pool_checked_out_connections",
    "manager_admission_queue_depth",
    "manager_oldest_due_age_seconds",
    "request_correlated_server_latency_ms",
    "role_cohort_active_vus",
    "sut_request_throughput_per_second",
    "sut_request_error_rate",
    "sut_request_p95_latency_ms",
)
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)\s*$")
_SIZE_FACTORS = {
    "B": 1,
    "kB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "TB": 1000**4,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "TiB": 1024**4,
}


class TelemetryCollectionError(RuntimeError):
    """A safe error that never includes a connection string or command environment."""


def parse_size_bytes(value: str) -> int:
    match = _SIZE.fullmatch(value)
    if match is None or match.group(2) not in _SIZE_FACTORS:
        raise TelemetryCollectionError("container resource sample has an unknown byte unit")
    return int(float(match.group(1)) * _SIZE_FACTORS[match.group(2)])


def parse_docker_stats(raw: str) -> dict[str, Any]:
    try:
        item = json.loads(raw)
        name = str(item["Name"]).strip().lstrip("/")
        cpu = float(str(item["CPUPerc"]).strip().removesuffix("%"))
        memory_current, memory_limit = str(item["MemUsage"]).split("/", 1)
        memory_percent = float(str(item["MemPerc"]).strip().removesuffix("%"))
        pids = int(item["PIDs"])
        current_bytes = parse_size_bytes(memory_current)
        limit_bytes = parse_size_bytes(memory_limit)
        if not name or cpu < 0 or memory_percent < 0 or pids < 0 or limit_bytes < 1:
            raise ValueError
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, TelemetryCollectionError):
        raise TelemetryCollectionError("container resource sample was absent or malformed") from None
    return {
        "name": name,
        "cpu_percent": cpu,
        "memory_current_bytes": current_bytes,
        "memory_limit_bytes": limit_bytes,
        "memory_percent": memory_percent,
        "pids": pids,
    }


def parse_cgroup_memory(files: Mapping[str, str]) -> dict[str, int | None]:
    def scalar(name: str) -> int | None:
        value = files.get(name)
        if value is None:
            return None
        value = value.strip()
        if value == "max":
            return None
        try:
            parsed = int(value)
            return parsed if parsed >= 0 else None
        except ValueError:
            return None

    events: dict[str, int] = {}
    for line in files.get("memory.events", "").splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        try:
            events[parts[0]] = int(parts[1])
        except ValueError:
            continue
    return {
        "memory_current_bytes": scalar("memory.current"),
        "memory_limit_bytes": scalar("memory.max"),
        "swap_current_bytes": scalar("memory.swap.current"),
        "swap_limit_bytes": scalar("memory.swap.max"),
        "oom_events": events.get("oom"),
        "oom_kills": events.get("oom_kill"),
    }


def parse_proc_memory_stats(raw: str) -> dict[str, int | None]:
    values: dict[str, int | None] = {"memory_total_bytes": None, "memory_available_bytes": None, "swap_total_bytes": None, "swap_used_bytes": None}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        key = parts[0].rstrip(":")
        if key not in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
            continue
        try:
            number = int(parts[1])
            unit = parts[2] if len(parts) > 2 else "B"
            multiplier = 1024 if unit == "kB" else 1
            values[{"MemTotal": "memory_total_bytes", "MemAvailable": "memory_available_bytes", "SwapTotal": "swap_total_bytes"}.get(key, "swap_free_bytes")] = number * multiplier
        except ValueError:
            continue
    total_swap = values["swap_total_bytes"]
    free_swap = values.pop("swap_free_bytes", None)
    values["swap_used_bytes"] = total_swap - free_swap if total_swap is not None and free_swap is not None else None
    return values


def build_sample_record(
    *,
    timestamp_utc: str,
    host: Mapping[str, Any],
    docker: Mapping[str, Any],
    containers: list[Mapping[str, Any]],
    postgres: Mapping[str, Any],
    elapsed_seconds: float | None = None,
) -> dict[str, Any]:
    signals: dict[str, Any] = {
        "host_cpu_percent": host.get("cpu_percent"),
        "physical_memory_total_bytes": host.get("physical_memory_total_bytes"),
        "physical_memory_available_bytes": host.get("physical_memory_available_bytes"),
        "host_pagefile_used_bytes": host.get("host_pagefile_used_bytes"),
        "host_pagefile_percent_used": host.get("host_pagefile_percent_used"),
        "docker_memory_limit_bytes": docker.get("memory_limit_bytes"),
        "docker_swap_limit_bytes": docker.get("swap_limit_bytes"),
        "docker_swap_used_bytes": docker.get("swap_used_bytes"),
        "wsl_memory_total_bytes": docker.get("wsl_memory_total_bytes"),
        "wsl_memory_available_bytes": docker.get("wsl_memory_available_bytes"),
        "container_cpu_percent_by_name": {item["name"]: item.get("cpu_percent") for item in containers},
        "container_memory_current_bytes_by_name": {item["name"]: item.get("memory_current_bytes") for item in containers},
        "container_memory_limit_bytes_by_name": {item["name"]: item.get("memory_limit_bytes") for item in containers},
        "container_swap_current_bytes_by_name": {item["name"]: item.get("swap_current_bytes") for item in containers},
        "container_swap_limit_bytes_by_name": {item["name"]: item.get("swap_limit_bytes") for item in containers},
        "container_restart_count_by_name": {item["name"]: item.get("restart_count") for item in containers},
        "container_oom_events_by_name": {item["name"]: item.get("oom_events") for item in containers},
        "container_oom_kills_by_name": {item["name"]: item.get("oom_kills") for item in containers},
        "container_oom_killed_by_name": {item["name"]: item.get("oom_killed") for item in containers},
        "database_connections_active": postgres.get("connections", {}).get("active"),
        "database_connections_idle": postgres.get("connections", {}).get("idle"),
        "database_connections_waiting": postgres.get("connections", {}).get("waiting"),
        "database_connections_visible": postgres.get("connections", {}).get("visible"),
        "database_max_connections": postgres.get("max_connections"),
        "database_xact_commits": postgres.get("xact_commits"),
        "database_xact_rollbacks": postgres.get("xact_rollbacks"),
        "database_deadlocks": postgres.get("deadlocks"),
        "jobs_by_status": postgres.get("jobs_by_status"),
        "outbox_by_status": postgres.get("outbox_by_status"),
        "overdue_running_deadlines": postgres.get("overdue_running_deadlines"),
        **{name: None for name in UNAVAILABLE_RUNTIME_SIGNALS},
    }
    unavailable = [name for name, value in signals.items() if value is None]
    if any(value is None for value in signals["container_memory_current_bytes_by_name"].values()):
        unavailable.append("container_memory_current_bytes_by_name")
    if any(value is None for value in signals["container_swap_limit_bytes_by_name"].values()):
        unavailable.append("container_swap_limit_bytes_by_name")
    if any(value is None for value in signals["container_restart_count_by_name"].values()):
        unavailable.append("container_restart_count_by_name")
    if any(value is None for value in signals["container_oom_events_by_name"].values()):
        unavailable.append("container_oom_events_by_name")
    if any(value is None for value in signals["container_oom_kills_by_name"].values()):
        unavailable.append("container_oom_kills_by_name")
    if any(value is None for value in signals["container_oom_killed_by_name"].values()):
        unavailable.append("container_oom_killed_by_name")
    return {
        "schema": SCHEMA,
        "classification": RESOURCE_CONSTRAINED_PROFILE,
        "normative_acceptance": "NOT_EVALUATED",
        "timestamp_utc": timestamp_utc,
        "elapsed_seconds": elapsed_seconds,
        "signals": signals,
        "unavailable_signals": sorted(set(unavailable)),
    }


def add_database_transaction_rates(samples: list[dict[str, Any]]) -> None:
    """Derive PostgreSQL transaction rates from actual counter deltas and elapsed time."""
    previous: dict[str, Any] | None = None
    for sample in samples:
        signals = sample["signals"]
        signals["database_xact_commit_rate_per_second"] = None
        signals["database_xact_rollback_rate_per_second"] = None
        if previous is not None:
            current_elapsed = sample.get("elapsed_seconds")
            previous_elapsed = previous.get("elapsed_seconds")
            elapsed = (
                current_elapsed - previous_elapsed
                if type(current_elapsed) in (int, float) and type(previous_elapsed) in (int, float)
                else None
            )
            for source, target in (
                ("database_xact_commits", "database_xact_commit_rate_per_second"),
                ("database_xact_rollbacks", "database_xact_rollback_rate_per_second"),
            ):
                current_count = signals.get(source)
                previous_count = previous["signals"].get(source)
                if (
                    type(current_count) is int
                    and type(previous_count) is int
                    and type(elapsed) in (int, float)
                    and elapsed > 0
                    and current_count >= previous_count
                ):
                    signals[target] = round((current_count - previous_count) / elapsed, 6)
        previous = sample


def build_host_observation(host: Mapping[str, Any], docker: Mapping[str, Any], containers: list[Mapping[str, Any]]) -> dict[str, Any]:
    current_values = [item.get("memory_current_bytes") for item in containers]
    aggregate_current = sum(current_values) if current_values and all(type(value) is int for value in current_values) else None
    identity = host.get("identity")
    return {
        "profile": RESOURCE_CONSTRAINED_PROFILE,
        "sut_host_identity": identity,
        "load_host_identity": identity,
        "physical_cpu_model": host.get("physical_cpu_model"),
        "physical_logical_cpu_count": host.get("physical_logical_cpu_count"),
        "physical_memory_bytes": host.get("physical_memory_total_bytes"),
        "physical_available_memory_bytes": host.get("physical_memory_available_bytes"),
        "host_pagefile_percent_used": host.get("host_pagefile_percent_used"),
        "docker_version": docker.get("server_version"),
        "docker_memory_limit_bytes": docker.get("memory_limit_bytes"),
        "docker_swap_limit_bytes": docker.get("swap_limit_bytes"),
        "docker_swap_used_bytes": docker.get("swap_used_bytes"),
        "wsl_memory_total_bytes": docker.get("wsl_memory_total_bytes"),
        "wsl_memory_available_bytes": docker.get("wsl_memory_available_bytes"),
        "container_memory_limit_bytes": docker.get("memory_limit_bytes"),
        "container_memory_current_bytes": aggregate_current,
    }


def _run(command: list[str], *, timeout: float = 10.0) -> str:
    try:
        completed = subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise TelemetryCollectionError("a required host or Docker observation failed") from None
    return completed.stdout.strip()


def _capture_host() -> dict[str, Any]:
    if os.name != "nt":
        try:
            meminfo = Path("/proc/meminfo").read_text(encoding="ascii")
            values = {
                name: int(value) * 1024
                for line in meminfo.splitlines()
                if (parts := line.split()) and len(parts) >= 2 and (name := parts[0].rstrip(":")) in {"MemTotal", "MemAvailable"}
                for value in [parts[1]]
            }
            return {
                "identity": platform.node(),
                "physical_cpu_model": platform.processor() or "unknown",
                "physical_logical_cpu_count": os.cpu_count(),
                "physical_memory_total_bytes": values.get("MemTotal"),
                "physical_memory_available_bytes": values.get("MemAvailable"),
                "cpu_percent": None,
                "host_pagefile_used_bytes": None,
            }
        except (OSError, ValueError):
            raise TelemetryCollectionError("host memory observation failed") from None
    script = r"""
$cpu = (Get-ItemProperty 'HKLM:\HARDWARE\DESCRIPTION\System\CentralProcessor\0').ProcessorNameString
$counter = Get-Counter '\Processor(_Total)\% Processor Time'
$page = Get-Counter '\Paging File(_Total)\% Usage'
[pscustomobject]@{
  identity = $env:COMPUTERNAME
  physical_cpu_model = $cpu.Trim()
  physical_logical_cpu_count = [int][Environment]::ProcessorCount
  cpu_percent = [double]$counter.CounterSamples[0].CookedValue
  host_pagefile_percent_used = [double]$page.CounterSamples[0].CookedValue
} | ConvertTo-Json -Compress
"""
    try:
        data = json.loads(_run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]))
        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        memory = MemoryStatus()
        memory.dwLength = ctypes.sizeof(MemoryStatus)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            raise OSError("GlobalMemoryStatusEx failed")
        data["physical_memory_total_bytes"] = int(memory.ullTotalPhys)
        data["physical_memory_available_bytes"] = int(memory.ullAvailPhys)
        # Windows exposes committed pagefile usage as a percentage counter. Do not
        # derive an absolute byte count from the system commit limit.
        data["host_pagefile_used_bytes"] = None
        return data
    except (json.JSONDecodeError, TelemetryCollectionError):
        raise TelemetryCollectionError("Windows host resource observation failed") from None


def _capture_docker_host() -> dict[str, Any]:
    try:
        fields = _run(["docker", "info", "--format", "{{.NCPU}}|{{.MemTotal}}|{{.ServerVersion}}"]).split("|", 2)
        if len(fields) != 3:
            raise ValueError
        docker = {
            "logical_cpu_count": int(fields[0]),
            "memory_limit_bytes": int(fields[1]),
            "server_version": fields[2],
            "swap_limit_bytes": None,
            "swap_used_bytes": None,
            "wsl_memory_total_bytes": None,
            "wsl_memory_available_bytes": None,
        }
        if os.name == "nt":
            try:
                proc = _run(["wsl.exe", "-d", "docker-desktop", "--", "sh", "-c", "cat /proc/meminfo; cat /proc/swaps"])
                wsl = parse_proc_memory_stats(proc)
                docker["wsl_memory_total_bytes"] = wsl.get("memory_total_bytes")
                docker["wsl_memory_available_bytes"] = wsl.get("memory_available_bytes")
                docker["swap_limit_bytes"] = wsl.get("swap_total_bytes")
                docker["swap_used_bytes"] = wsl.get("swap_used_bytes")
            except TelemetryCollectionError:
                pass
        return docker
    except (ValueError, TelemetryCollectionError):
        raise TelemetryCollectionError("Docker host resource observation failed") from None


def _capture_containers(names: list[str]) -> list[dict[str, Any]]:
    if not names or any(not name.strip() for name in names) or len(set(names)) != len(names):
        raise TelemetryCollectionError("at least one unique Docker container name is required")
    try:
        output = _run(["docker", "stats", "--no-stream", "--format", "{{json .}}", *names])
        stats = [parse_docker_stats(line) for line in output.splitlines() if line.strip()]
        by_name = {item["name"]: item for item in stats}
        if set(by_name) != set(name.lstrip("/") for name in names):
            raise ValueError
        inspected = _run(["docker", "inspect", "--format", "{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}|{{.State.Status}}", *names])
        states: dict[str, dict[str, Any]] = {}
        for line in inspected.splitlines():
            name, restart_count, oom_killed, status = line.strip().lstrip("/").split("|", 3)
            states[name] = {"restart_count": int(restart_count), "oom_killed": oom_killed.lower() == "true", "state": status}
        if set(states) != set(by_name):
            raise ValueError
        for name, item in by_name.items():
            item.update(states[name])
            try:
                raw = _run([
                    "docker", "exec", name, "sh", "-c",
                    "for f in memory.current memory.max memory.swap.current memory.swap.max; do "
                    "printf '%s=' \"$f\"; cat \"/sys/fs/cgroup/$f\" 2>/dev/null || true; printf '\\n'; done; "
                    "printf 'memory.events\\n'; cat /sys/fs/cgroup/memory.events 2>/dev/null || true",
                ])
                scalars: dict[str, str] = {}
                event_text = ""
                reading_events = False
                for line in raw.splitlines():
                    if line.strip() == "memory.events":
                        reading_events = True
                    elif reading_events:
                        event_text += line + "\n"
                    elif "=" in line:
                        key, value = line.split("=", 1)
                        scalars[key.strip()] = value.strip()
                scalars["memory.events"] = event_text
                cgroup_metrics = parse_cgroup_memory(scalars)
                for key, value in cgroup_metrics.items():
                    if value is not None or key not in item:
                        item[key] = value
            except TelemetryCollectionError:
                item.update(parse_cgroup_memory({}))
        return [by_name[name.lstrip("/")] for name in names]
    except (ValueError, TelemetryCollectionError, KeyError):
        raise TelemetryCollectionError("Docker container observation was incomplete") from None


def _capture_postgres(database_url: str, expected_database: str, expected_role: str) -> dict[str, Any]:
    if not database_url or not expected_database or not expected_role:
        raise TelemetryCollectionError("explicit read-only PostgreSQL observer identity is required")
    try:
        import psycopg

        with psycopg.connect(database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(
                    "SELECT current_database(), current_user, current_setting('transaction_read_only'), "
                    "current_setting('max_connections')::integer"
                )
                database, role, read_only, maximum = cursor.fetchone()
                if database != expected_database or role != expected_role or read_only != "on":
                    raise TelemetryCollectionError("PostgreSQL observer identity or read-only mode did not match")
                cursor.execute(
                    "SELECT coalesce(state, 'unknown'), count(*), "
                    "count(*) FILTER (WHERE wait_event_type IS NOT NULL) "
                    "FROM pg_stat_activity WHERE datname = current_database() "
                    "GROUP BY coalesce(state, 'unknown')"
                )
                connection_rows = cursor.fetchall()
                connection_states = {state: count for state, count, _waiting in connection_rows}
                waiting = sum(row[2] for row in connection_rows)
                cursor.execute(
                    "SELECT xact_commit, xact_rollback, deadlocks FROM pg_stat_database "
                    "WHERE datname = current_database()"
                )
                xact_commits, xact_rollbacks, deadlocks = cursor.fetchone()
                cursor.execute("SELECT status::text, count(*) FROM jobs GROUP BY status::text")
                jobs = {status: count for status, count in cursor.fetchall()}
                cursor.execute("SELECT state::text, count(*) FROM execution_outbox GROUP BY state::text")
                outbox = {status: count for status, count in cursor.fetchall()}
                cursor.execute(
                    "SELECT count(*) FROM execution_attempts a JOIN jobs j ON j.id = a.job_id "
                    "WHERE j.status = 'RUNNING' AND a.hard_deadline_at <= clock_timestamp()"
                )
                overdue = cursor.fetchone()[0]
        return {
            "connections": {
                "visible": sum(connection_states.values()),
                "active": connection_states.get("active", 0),
                "idle": connection_states.get("idle", 0),
                "waiting": waiting,
            },
            "max_connections": maximum,
            "xact_commits": xact_commits,
            "xact_rollbacks": xact_rollbacks,
            "deadlocks": deadlocks,
            "jobs_by_status": jobs,
            "outbox_by_status": outbox,
            "overdue_running_deadlines": overdue,
            "observer_connection_included": True,
        }
    except TelemetryCollectionError:
        raise
    except Exception:
        raise TelemetryCollectionError("read-only PostgreSQL observation failed") from None


def collect_window(
    *,
    source_revision: str,
    source_tree: str,
    fixture_sha256: str,
    stage_label: str,
    stage_target_vus: int,
    database_url: str,
    expected_database: str,
    expected_role: str,
    containers: list[str],
    interval_seconds: int,
    duration_seconds: int,
    host_provider: Callable[[], dict[str, Any]] = _capture_host,
    docker_provider: Callable[[], dict[str, Any]] = _capture_docker_host,
    container_provider: Callable[[list[str]], list[dict[str, Any]]] = _capture_containers,
    postgres_provider: Callable[[str, str, str], dict[str, Any]] = _capture_postgres,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}", source_revision) or not re.fullmatch(r"[0-9a-f]{40}", source_tree):
        raise TelemetryCollectionError("full source revision and tree are required")
    if not re.fullmatch(r"[0-9a-f]{64}", fixture_sha256):
        raise TelemetryCollectionError("normalized fixture snapshot digest is required")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", stage_label) or stage_target_vus not in {0, 50, 100, 200, 400, 736}:
        raise TelemetryCollectionError("stage identity must use an approved load target and safe label")
    if not 1 <= interval_seconds <= 60 or not 1 <= duration_seconds <= 3600:
        raise TelemetryCollectionError("telemetry interval or duration is outside the bounded range")
    samples: list[dict[str, Any]] = []
    last_host: dict[str, Any] = {}
    last_docker: dict[str, Any] = {}
    last_containers: list[dict[str, Any]] = []
    start = clock()
    next_at = start
    while clock() - start < duration_seconds:
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        last_host = host_provider()
        last_docker = docker_provider()
        containers_now = container_provider(containers)
        last_containers = containers_now
        postgres = postgres_provider(database_url, expected_database, expected_role)
        samples.append(build_sample_record(
            timestamp_utc=timestamp,
            host=last_host,
            docker=last_docker,
            containers=containers_now,
            postgres=postgres,
            elapsed_seconds=round(clock() - start, 6),
        ))
        next_at += interval_seconds
        remaining = next_at - clock()
        if remaining > 0:
            sleep(remaining)
    add_database_transaction_rates(samples)
    expected_sample_count = (duration_seconds + interval_seconds - 1) // interval_seconds
    missing = {signal for sample in samples for signal in sample["unavailable_signals"]}
    if len(samples) < expected_sample_count:
        missing.add("sampling_grid_incomplete")
    if len(samples) < 2 or any(
        sample["signals"]["database_xact_commit_rate_per_second"] is None
        or sample["signals"]["database_xact_rollback_rate_per_second"] is None
        for sample in samples[1:]
    ):
        missing.add("database_transaction_rate_per_second")
    missing = sorted(missing)
    return {
        "schema": SCHEMA,
        "classification": RESOURCE_CONSTRAINED_PROFILE,
        "normative_acceptance": "NOT_EVALUATED",
        "completeness": "PARTIAL" if missing else "OBSERVED_SIGNALS_ONLY",
        "source_revision": source_revision,
        "source_tree": source_tree,
        "fixture_sha256": fixture_sha256,
        "stage": {"label": stage_label, "target_vus": stage_target_vus},
        "host_observation": build_host_observation(last_host, last_docker, last_containers),
        "sampling": {
            "interval_seconds": interval_seconds,
            "requested_duration_seconds": duration_seconds,
            "expected_sample_count": expected_sample_count,
            "sample_count": len(samples),
        },
        "unavailable_signals": missing,
        "runtime_instrumentation": {name: "UNAVAILABLE" for name in UNAVAILABLE_RUNTIME_SIGNALS},
        "samples": samples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--fixture-sha256", required=True)
    parser.add_argument("--stage-label", required=True)
    parser.add_argument("--stage-target-vus", type=int, choices=(0, 50, 100, 200, 400, 736), required=True)
    parser.add_argument("--database-url-env", required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--expected-role", required=True)
    parser.add_argument("--docker-container", action="append", required=True)
    parser.add_argument("--interval-seconds", type=int, required=True)
    parser.add_argument("--duration-seconds", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    try:
        database_url = os.environ.get(args.database_url_env, "")
        evidence = collect_window(
            source_revision=args.source_revision,
            source_tree=args.source_tree,
            fixture_sha256=args.fixture_sha256,
            stage_label=args.stage_label,
            stage_target_vus=args.stage_target_vus,
            database_url=database_url,
            expected_database=args.expected_database,
            expected_role=args.expected_role,
            containers=args.docker_container,
            interval_seconds=args.interval_seconds,
            duration_seconds=args.duration_seconds,
        )
        write_private_bytes(
            args.output,
            (json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"),
            repository_root=root,
        )
        print(json.dumps({
            "schema": SCHEMA,
            "classification": RESOURCE_CONSTRAINED_PROFILE,
            "normative_acceptance": "NOT_EVALUATED",
            "completeness": evidence["completeness"],
            "sample_count": evidence["sampling"]["sample_count"],
            "unavailable_signal_count": len(evidence["unavailable_signals"]),
            "output": str(args.output),
        }))
        return 0
    except TelemetryCollectionError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except Exception:
        print("ERROR: telemetry collection failed; sensitive details were suppressed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
