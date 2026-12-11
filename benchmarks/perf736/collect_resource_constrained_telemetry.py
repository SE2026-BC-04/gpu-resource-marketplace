"""Capture real local Docker, host and PostgreSQL observations for exploratory PERF-736 runs.

This collector is deliberately separate from the ADR-007 Prometheus collector and
normative analyzer. It records missing instrumentation as unavailable and always
labels its output RESOURCE_CONSTRAINED_BENCHMARK / NOT_EVALUATED.
"""
from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import math
import os
import platform
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .fixture_provisioner import write_private_bytes

RESOURCE_CONSTRAINED_PROFILE = "RESOURCE_CONSTRAINED_BENCHMARK"
SCHEMA = "perf736.resource-constrained-telemetry.v1"
MAX_POSTGRES_STATEMENT_TIMEOUT_MS = 10_000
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
_WINDOWS_CPU_LOCK = threading.Lock()
_WINDOWS_CPU_PREVIOUS: tuple[int, int, int] | None = None
_WINDOWS_PDH_LOCK = threading.Lock()
_WINDOWS_PDH_STATE: tuple[Any, Any, Any] | bool | None = None
_MAX_PARALLEL_CONTAINER_PROBES = 8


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
        "database_connections_active_lock_waits": postgres.get("connections", {}).get("active_lock_waits"),
        "database_connections_active_other_waits": postgres.get("connections", {}).get("active_other_waits"),
        "database_connections_idle_backend_waits": postgres.get("connections", {}).get("idle_backend_waits"),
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
    try:
        import winreg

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
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            cpu_model = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        return {
            "identity": os.environ.get("COMPUTERNAME") or platform.node(),
            "physical_cpu_model": cpu_model or "unknown",
            "physical_logical_cpu_count": os.cpu_count(),
            "physical_memory_total_bytes": int(memory.ullTotalPhys),
            "physical_memory_available_bytes": int(memory.ullAvailPhys),
            "cpu_percent": _capture_windows_cpu_percent(),
            "host_pagefile_percent_used": _capture_windows_pagefile_percent(),
            # Do not derive an absolute pagefile byte count from system commit data.
            "host_pagefile_used_bytes": None,
        }
    except (OSError, ValueError, AttributeError):
        raise TelemetryCollectionError("Windows host resource observation failed") from None


def _filetime_value(value: Any) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def _system_cpu_times() -> tuple[int, int, int]:
    class FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

    idle, kernel, user = FileTime(), FileTime(), FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    ):
        raise TelemetryCollectionError("Windows CPU observation failed")
    return _filetime_value(idle), _filetime_value(kernel), _filetime_value(user)


def _cpu_percent(previous: tuple[int, int, int], current: tuple[int, int, int]) -> float | None:
    idle_delta = current[0] - previous[0]
    total_delta = (current[1] - previous[1]) + (current[2] - previous[2])
    if total_delta <= 0 or idle_delta < 0 or idle_delta > total_delta:
        return None
    return round(max(0.0, min(100.0, (total_delta - idle_delta) * 100.0 / total_delta)), 3)


def _capture_windows_cpu_percent() -> float | None:
    global _WINDOWS_CPU_PREVIOUS
    current = _system_cpu_times()
    with _WINDOWS_CPU_LOCK:
        previous = _WINDOWS_CPU_PREVIOUS
        if previous is not None:
            _WINDOWS_CPU_PREVIOUS = current
    if previous is None:
        # Establish a real short baseline for the first observed sample.
        time.sleep(0.1)
        measured = _system_cpu_times()
        with _WINDOWS_CPU_LOCK:
            _WINDOWS_CPU_PREVIOUS = measured
        return _cpu_percent(current, measured)
    return _cpu_percent(previous, current)


def _close_windows_pdh() -> None:
    state = _WINDOWS_PDH_STATE
    if isinstance(state, tuple):
        try:
            state[0].PdhCloseQuery(state[1])
        except Exception:
            pass


def _capture_windows_pagefile_percent() -> float | None:
    global _WINDOWS_PDH_STATE
    with _WINDOWS_PDH_LOCK:
        if _WINDOWS_PDH_STATE is False:
            return None
        if _WINDOWS_PDH_STATE is None:
            try:
                pdh = ctypes.WinDLL("pdh", use_last_error=True)
                query = ctypes.c_void_p()
                if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
                    _WINDOWS_PDH_STATE = False
                    return None
                counter = ctypes.c_void_p()
                if pdh.PdhAddEnglishCounterW(
                    query, r"\Paging File(_Total)\% Usage", 0, ctypes.byref(counter)
                ) != 0:
                    pdh.PdhCloseQuery(query)
                    _WINDOWS_PDH_STATE = False
                    return None
                _WINDOWS_PDH_STATE = (pdh, query, counter)
                atexit.register(_close_windows_pdh)
            except (AttributeError, OSError):
                _WINDOWS_PDH_STATE = False
                return None
        pdh, query, counter = _WINDOWS_PDH_STATE
        if pdh.PdhCollectQueryData(query) != 0:
            return None

        class CounterValueUnion(ctypes.Union):
            _fields_ = [
                ("long_value", ctypes.c_long),
                ("double_value", ctypes.c_double),
                ("large_value", ctypes.c_longlong),
                ("ansi_string", ctypes.c_char_p),
                ("wide_string", ctypes.c_wchar_p),
            ]

        class CounterValue(ctypes.Structure):
            _fields_ = [("status", ctypes.c_ulong), ("value", CounterValueUnion)]

        counter_type = ctypes.c_ulong()
        measured = CounterValue()
        if pdh.PdhGetFormattedCounterValue(
            counter, 0x00000200, ctypes.byref(counter_type), ctypes.byref(measured)
        ) != 0 or measured.status not in {0, 1}:
            return None
        value = float(measured.value.double_value)
        return round(value, 3) if math.isfinite(value) and 0.0 <= value <= 100.0 else None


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
        max_workers = min(_MAX_PARALLEL_CONTAINER_PROBES, len(names) + 2)
        with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="perf736-docker-observer") as pool:
            stats_future = pool.submit(_run, ["docker", "stats", "--no-stream", "--format", "{{json .}}", *names])
            inspect_future = pool.submit(
                _run,
                ["docker", "inspect", "--format", "{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}|{{.State.Status}}", *names],
            )
            cgroup_futures = {
                name: pool.submit(
                    _run,
                    [
                        "docker", "exec", name, "sh", "-c",
                        "for f in memory.current memory.max memory.swap.current memory.swap.max; do "
                        "printf '%s=' \"$f\"; cat \"/sys/fs/cgroup/$f\" 2>/dev/null || true; printf '\\n'; done; "
                        "printf 'memory.events\\n'; cat /sys/fs/cgroup/memory.events 2>/dev/null || true",
                    ],
                )
                for name in names
            }
            output = stats_future.result()
            inspected = inspect_future.result()
            raw_cgroups: dict[str, str | None] = {}
            for name, future in cgroup_futures.items():
                try:
                    raw_cgroups[name] = future.result()
                except TelemetryCollectionError:
                    raw_cgroups[name] = None
        stats = [parse_docker_stats(line) for line in output.splitlines() if line.strip()]
        by_name = {item["name"]: item for item in stats}
        if set(by_name) != set(name.lstrip("/") for name in names):
            raise ValueError
        states: dict[str, dict[str, Any]] = {}
        for line in inspected.splitlines():
            name, restart_count, oom_killed, status = line.strip().lstrip("/").split("|", 3)
            states[name] = {"restart_count": int(restart_count), "oom_killed": oom_killed.lower() == "true", "state": status}
        if set(states) != set(by_name):
            raise ValueError
        for name, item in by_name.items():
            item.update(states[name])
            raw = raw_cgroups[name]
            if raw is None:
                item.update(parse_cgroup_memory({}))
                continue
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
        return [by_name[name.lstrip("/")] for name in names]
    except (ValueError, TelemetryCollectionError, KeyError):
        raise TelemetryCollectionError("Docker container observation was incomplete") from None


def _capture_postgres(
    database_url: str,
    expected_database: str,
    expected_role: str,
    statement_timeout_ms: int,
) -> dict[str, Any]:
    if not database_url or not expected_database or not expected_role:
        raise TelemetryCollectionError("explicit read-only PostgreSQL observer identity is required")
    if type(statement_timeout_ms) is not int or not 1 <= statement_timeout_ms <= MAX_POSTGRES_STATEMENT_TIMEOUT_MS:
        raise TelemetryCollectionError("PostgreSQL statement timeout must be explicitly bounded")
    try:
        import psycopg

        with psycopg.connect(database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                cursor.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (f"{statement_timeout_ms}ms",),
                )
                cursor.execute(
                    "SELECT current_database(), current_user, current_setting('transaction_read_only'), "
                    "current_setting('max_connections')::integer"
                )
                database, role, read_only, maximum = cursor.fetchone()
                if database != expected_database or role != expected_role or read_only != "on":
                    raise TelemetryCollectionError("PostgreSQL observer identity or read-only mode did not match")
                cursor.execute(
                    "SELECT count(*), "
                    "count(*) FILTER (WHERE state = 'active'), "
                    "count(*) FILTER (WHERE state = 'idle'), "
                    "count(*) FILTER (WHERE state = 'active' AND wait_event_type = 'Lock'), "
                    "count(*) FILTER (WHERE state = 'active' AND wait_event_type IS NOT NULL "
                    "AND wait_event_type <> 'Lock'), "
                    "count(*) FILTER (WHERE state = 'idle' AND wait_event_type IS NOT NULL), "
                    "count(*) FILTER (WHERE wait_event_type IS NOT NULL) "
                    "FROM pg_stat_activity WHERE datname = current_database()"
                )
                (
                    visible,
                    active,
                    idle,
                    active_lock_waits,
                    active_other_waits,
                    idle_backend_waits,
                    waiting,
                ) = cursor.fetchone()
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
                "visible": visible,
                "active": active,
                "idle": idle,
                "waiting": waiting,
                "active_lock_waits": active_lock_waits,
                "active_other_waits": active_other_waits,
                "idle_backend_waits": idle_backend_waits,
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
    postgres_statement_timeout_ms: int,
    host_provider: Callable[[], dict[str, Any]] = _capture_host,
    docker_provider: Callable[[], dict[str, Any]] = _capture_docker_host,
    container_provider: Callable[[list[str]], list[dict[str, Any]]] = _capture_containers,
    postgres_provider: Callable[..., dict[str, Any]] = _capture_postgres,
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
    if type(postgres_statement_timeout_ms) is not int or not 1 <= postgres_statement_timeout_ms <= MAX_POSTGRES_STATEMENT_TIMEOUT_MS:
        raise TelemetryCollectionError("PostgreSQL statement timeout must be explicitly bounded")
    samples: list[dict[str, Any]] = []
    last_host: dict[str, Any] = {}
    last_docker: dict[str, Any] = {}
    last_containers: list[dict[str, Any]] = []
    start = clock()
    next_at = start
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="perf736-telemetry") as pool:
        while clock() - start < duration_seconds:
            timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            collection_started = time.perf_counter()

            def timed(call):
                observed_at = time.perf_counter()
                value = call()
                return value, (time.perf_counter() - observed_at) * 1000

            futures = {
                "host": pool.submit(timed, host_provider),
                "docker": pool.submit(timed, docker_provider),
                "containers": pool.submit(timed, lambda: container_provider(containers)),
                "postgres": pool.submit(
                    timed,
                    lambda: postgres_provider(
                        database_url,
                        expected_database,
                        expected_role,
                        postgres_statement_timeout_ms,
                    ),
                ),
            }
            values = {}
            observer_durations = {}
            failure = False
            for name, future in futures.items():
                try:
                    values[name], observer_durations[name] = future.result()
                except Exception:
                    failure = True
                    observer_durations[name] = None
            if failure:
                raise TelemetryCollectionError("one or more telemetry observers did not complete")

            observers_complete = time.perf_counter()
            last_host = values["host"]
            last_docker = values["docker"]
            last_containers = values["containers"]
            record_started = time.perf_counter()
            sample = build_sample_record(
                timestamp_utc=timestamp,
                host=last_host,
                docker=last_docker,
                containers=last_containers,
                postgres=values["postgres"],
                elapsed_seconds=round(clock() - start, 6),
            )
            sample["observer_duration_ms"] = observer_durations
            sample["observer_wall_duration_ms"] = round((observers_complete - collection_started) * 1000, 3)
            sample["collector_record_build_ms"] = round((time.perf_counter() - record_started) * 1000, 3)
            sample["collector_total_duration_ms"] = round((time.perf_counter() - collection_started) * 1000, 3)
            samples.append(sample)

            next_at += interval_seconds
            now = clock()
            if next_at <= now:
                missed_slots = int((now - next_at) // interval_seconds) + 1
                next_at += missed_slots * interval_seconds
            sleep(max(0.0, next_at - now))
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
    parser.add_argument("--postgres-statement-timeout-ms", type=int, required=True)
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
            postgres_statement_timeout_ms=args.postgres_statement_timeout_ms,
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
