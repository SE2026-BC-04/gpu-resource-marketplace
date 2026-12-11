from __future__ import annotations

import json
import sys
import threading
from types import SimpleNamespace

import pytest

from benchmarks.perf736.collect_resource_constrained_telemetry import (
    RESOURCE_CONSTRAINED_PROFILE,
    TelemetryCollectionError,
    _capture_postgres,
    add_database_transaction_rates,
    build_sample_record,
    collect_window,
    parse_cgroup_memory,
    parse_docker_stats,
    parse_proc_memory_stats,
    parse_size_bytes,
)


def test_docker_stats_records_measured_cpu_and_memory() -> None:
    measured = parse_docker_stats(
        json.dumps(
            {
                "Name": "postgres",
                "CPUPerc": "12.50%",
                "MemUsage": "128.00MiB / 7.64GiB",
                "MemPerc": "1.64%",
                "PIDs": "23",
            }
        )
    )

    assert measured == {
        "name": "postgres",
        "cpu_percent": 12.5,
        "memory_current_bytes": 128 * 1024 * 1024,
        "memory_limit_bytes": int(7.64 * 1024**3),
        "memory_percent": 1.64,
        "pids": 23,
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1B", 1), ("1kB", 1000), ("1MB", 1_000_000), ("1KiB", 1024), ("1.5GiB", int(1.5 * 1024**3))],
)
def test_size_parser_handles_docker_units(value: str, expected: int) -> None:
    assert parse_size_bytes(value) == expected


def test_unknown_cgroup_swap_is_unavailable_instead_of_zero() -> None:
    memory = parse_cgroup_memory(
        {
            "memory.current": "67108864",
            "memory.max": "max",
            "memory.swap.current": "0",
            "memory.swap.max": "max",
            "memory.events": "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n",
        }
    )

    assert memory["memory_current_bytes"] == 67_108_864
    assert memory["memory_limit_bytes"] is None
    assert memory["swap_current_bytes"] == 0
    assert memory["swap_limit_bytes"] is None
    assert memory["oom_kills"] == 0


def test_proc_memory_parser_measures_wsl_ram_and_swap() -> None:
    measured = parse_proc_memory_stats(
        "MemTotal: 8014932 kB\nMemAvailable: 7083112 kB\nSwapTotal: 2097152 kB\nSwapFree: 2097152 kB\n"
    )

    assert measured == {
        "memory_total_bytes": 8_207_290_368,
        "memory_available_bytes": 7_253_106_688,
        "swap_total_bytes": 2_147_483_648,
        "swap_used_bytes": 0,
    }


def test_partial_sample_cannot_be_misclassified_as_normative_acceptance() -> None:
    record = build_sample_record(
        timestamp_utc="2026-12-10T12:00:00Z",
        host={"cpu_percent": 24.0, "physical_memory_available_bytes": 4_000_000_000},
        docker={"memory_limit_bytes": 8_000_000_000, "swap_limit_bytes": None},
        containers=[{"name": "api", "cpu_percent": 4.0, "memory_current_bytes": 100_000_000}],
        postgres={"connections": {"active": 2, "idle": 1}, "jobs_by_status": {"QUEUED": 10}},
    )

    assert record["classification"] == RESOURCE_CONSTRAINED_PROFILE
    assert record["normative_acceptance"] == "NOT_EVALUATED"
    assert record["signals"]["host_cpu_percent"] == 24.0
    assert record["signals"]["database_connections_active"] == 2
    assert record["signals"]["manager_admission_queue_depth"] is None
    assert "manager_admission_queue_depth" in record["unavailable_signals"]
    assert record["signals"]["docker_swap_limit_bytes"] is None
    assert record["signals"]["sut_request_throughput_per_second"] is None
    assert record["signals"]["sut_request_error_rate"] is None
    assert record["signals"]["sut_request_p95_latency_ms"] is None
    assert record["schema"] == "perf736.resource-constrained-telemetry.v1"


def test_host_observation_uses_sampled_container_memory_and_actual_host_identity() -> None:
    class Clock:
        now = 0.0

        def __call__(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = Clock()
    evidence = collect_window(
        source_revision="a" * 40,
        source_tree="b" * 40,
        fixture_sha256="c" * 64,
        stage_label="baseline",
        stage_target_vus=0,
        database_url="postgresql://user:secret@localhost/db",
        expected_database="disposable_db",
        expected_role="readonly_observer",
        containers=["api", "postgres"],
        interval_seconds=1,
        duration_seconds=1,
        postgres_statement_timeout_ms=750,
        host_provider=lambda: {
            "identity": "host-one",
            "physical_cpu_model": "cpu-model",
            "physical_logical_cpu_count": 12,
            "physical_memory_total_bytes": 16_000,
            "physical_memory_available_bytes": 4_000,
            "cpu_percent": 10.0,
        },
        docker_provider=lambda: {
            "memory_limit_bytes": 8_000,
            "swap_limit_bytes": 2_000,
            "swap_used_bytes": 0,
            "wsl_memory_total_bytes": 8_100,
            "wsl_memory_available_bytes": 7_000,
            "server_version": "test-docker",
        },
        container_provider=lambda _names: [
            {"name": "api", "memory_current_bytes": 100, "memory_limit_bytes": 8_000, "cpu_percent": 1.0, "swap_current_bytes": 0, "swap_limit_bytes": None, "restart_count": 0, "oom_events": 0, "oom_kills": 0, "oom_killed": False},
            {"name": "postgres", "memory_current_bytes": 200, "memory_limit_bytes": 8_000, "cpu_percent": 2.0, "swap_current_bytes": 0, "swap_limit_bytes": None, "restart_count": 0, "oom_events": 0, "oom_kills": 0, "oom_killed": False},
        ],
        postgres_provider=lambda *_args: {"connections": {"visible": 1, "active": 1, "idle": 0, "waiting": 0}},
        clock=clock,
        sleep=clock.sleep,
    )

    observation = evidence["host_observation"]
    assert observation == {
        "profile": RESOURCE_CONSTRAINED_PROFILE,
        "sut_host_identity": "host-one",
        "load_host_identity": "host-one",
        "physical_cpu_model": "cpu-model",
        "physical_logical_cpu_count": 12,
        "physical_memory_bytes": 16_000,
        "physical_available_memory_bytes": 4_000,
        "docker_version": "test-docker",
        "docker_memory_limit_bytes": 8_000,
        "docker_swap_limit_bytes": 2_000,
        "docker_swap_used_bytes": 0,
        "wsl_memory_total_bytes": 8_100,
        "wsl_memory_available_bytes": 7_000,
        "host_pagefile_percent_used": None,
        "container_memory_limit_bytes": 8_000,
        "container_memory_current_bytes": 300,
    }
    assert evidence["stage"] == {"label": "baseline", "target_vus": 0}
    assert evidence["normative_acceptance"] == "NOT_EVALUATED"


def test_database_transaction_rates_use_observed_counter_deltas_and_real_elapsed_time() -> None:
    samples = [
        {"elapsed_seconds": 1.0, "signals": {"database_xact_commits": 100, "database_xact_rollbacks": 10}},
        {"elapsed_seconds": 3.0, "signals": {"database_xact_commits": 150, "database_xact_rollbacks": 14}},
        {"elapsed_seconds": 5.0, "signals": {"database_xact_commits": 1, "database_xact_rollbacks": 15}},
    ]

    add_database_transaction_rates(samples)

    assert samples[0]["signals"]["database_xact_commit_rate_per_second"] is None
    assert samples[1]["signals"]["database_xact_commit_rate_per_second"] == 25.0
    assert samples[1]["signals"]["database_xact_rollback_rate_per_second"] == 2.0
    assert samples[2]["signals"]["database_xact_commit_rate_per_second"] is None
    assert samples[2]["signals"]["database_xact_rollback_rate_per_second"] == 0.5


def test_window_marks_sampling_undercoverage_partial() -> None:
    class Clock:
        now = 0.0

        def __call__(self) -> float:
            return self.now

    clock = Clock()

    def slow_container_sample(_names: list[str]) -> list[dict[str, object]]:
        clock.now += 3.0
        return [{"name": "api", "memory_current_bytes": 1}]

    evidence = collect_window(
        source_revision="a" * 40,
        source_tree="b" * 40,
        fixture_sha256="c" * 64,
        stage_label="baseline",
        stage_target_vus=0,
        database_url="postgresql://user:secret@localhost/db",
        expected_database="disposable_db",
        expected_role="readonly_observer",
        containers=["api"],
        interval_seconds=1,
        duration_seconds=2,
        postgres_statement_timeout_ms=750,
        host_provider=lambda: {"identity": "host"},
        docker_provider=lambda: {"memory_limit_bytes": 8_000},
        container_provider=slow_container_sample,
        postgres_provider=lambda *_args: {},
        clock=clock,
        sleep=lambda _seconds: None,
    )

    assert evidence["sampling"]["expected_sample_count"] == 2
    assert evidence["sampling"]["sample_count"] == 1
    assert evidence["completeness"] == "PARTIAL"
    assert "sampling_grid_incomplete" in evidence["unavailable_signals"]


def test_window_runs_independent_observers_concurrently() -> None:
    barrier = threading.Barrier(4)

    def meet(value):
        barrier.wait(timeout=0.5)
        return value

    evidence = collect_window(
        source_revision="a" * 40,
        source_tree="b" * 40,
        fixture_sha256="c" * 64,
        stage_label="baseline",
        stage_target_vus=0,
        database_url="unused",
        expected_database="disposable_db",
        expected_role="readonly_observer",
        containers=["api"],
        interval_seconds=1,
        duration_seconds=1,
        postgres_statement_timeout_ms=750,
        host_provider=lambda: meet({"identity": "host"}),
        docker_provider=lambda: meet({"memory_limit_bytes": 8_000}),
        container_provider=lambda _names: meet([{"name": "api", "memory_current_bytes": 1}]),
        postgres_provider=lambda *_args: meet({}),
    )

    assert evidence["sampling"]["sample_count"] == 1


def test_container_stats_inspect_and_cgroup_probes_overlap(monkeypatch) -> None:
    from benchmarks.perf736 import collect_resource_constrained_telemetry as telemetry

    barrier = threading.Barrier(3)

    def fake_run(command, *, timeout=10.0):
        barrier.wait(timeout=0.5)
        if command[1] == "stats":
            return json.dumps({"Name": "api", "CPUPerc": "1%", "MemUsage": "100B / 200B", "MemPerc": "50%", "PIDs": "1"})
        if command[1] == "inspect":
            return "/api|0|false|running"
        return "memory.current=100\nmemory.max=200\nmemory.swap.current=0\nmemory.swap.max=100\nmemory.events\nlow 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n"

    monkeypatch.setattr(telemetry, "_run", fake_run)

    result = telemetry._capture_containers(["api"])

    assert result[0]["memory_current_bytes"] == 100
    assert result[0]["restart_count"] == 0
    assert result[0]["oom_kills"] == 0


def test_docker_stats_rejects_missing_measurements() -> None:
    with pytest.raises(TelemetryCollectionError, match="container resource sample"):
        parse_docker_stats(json.dumps({"Name": "api", "CPUPerc": "--", "MemUsage": "-- / --"}))


def test_window_is_bounded_stage_pinned_and_never_serializes_connection_credentials() -> None:
    class Clock:
        now = 0.0

        def __call__(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = Clock()
    evidence = collect_window(
        source_revision="a" * 40,
        source_tree="b" * 40,
        fixture_sha256="c" * 64,
        stage_label="stage-50-vu",
        stage_target_vus=50,
        database_url="postgresql://secret-user:secret-password@localhost/db",
        expected_database="disposable_db",
        expected_role="readonly_observer",
        containers=["api"],
        interval_seconds=1,
        duration_seconds=2,
        postgres_statement_timeout_ms=750,
        host_provider=lambda: {
            "identity": "disposable-host",
            "physical_cpu_model": "test-cpu",
            "physical_logical_cpu_count": 12,
            "physical_memory_total_bytes": 16_000_000_000,
            "physical_memory_available_bytes": 4_000_000_000,
            "cpu_percent": 20.0,
        },
        docker_provider=lambda: {"memory_limit_bytes": 8_000_000_000, "swap_limit_bytes": None},
        container_provider=lambda _names: [{
            "name": "api",
            "cpu_percent": 5.0,
            "memory_current_bytes": 100_000_000,
            "memory_limit_bytes": 1_000_000_000,
            "swap_current_bytes": 0,
            "swap_limit_bytes": 500_000_000,
            "oom_kills": 0,
        }],
        postgres_provider=lambda *_args: {
            "connections": {"visible": 2, "active": 1, "idle": 1, "waiting": 0},
            "max_connections": 100,
            "xact_commits": 50,
            "xact_rollbacks": 1,
            "deadlocks": 0,
            "jobs_by_status": {"QUEUED": 5},
            "outbox_by_status": {"PENDING": 2},
            "overdue_running_deadlines": 0,
        },
        clock=clock,
        sleep=clock.sleep,
    )

    serialized = json.dumps(evidence)
    assert evidence["stage"] == {"label": "stage-50-vu", "target_vus": 50}
    assert evidence["sampling"]["sample_count"] == 2
    assert evidence["classification"] == RESOURCE_CONSTRAINED_PROFILE
    assert evidence["normative_acceptance"] == "NOT_EVALUATED"
    assert "secret-user" not in serialized
    assert "secret-password" not in serialized


def test_window_rejects_unapproved_target_and_unbounded_duration() -> None:
    common = {
        "source_revision": "a" * 40,
        "source_tree": "b" * 40,
        "fixture_sha256": "c" * 64,
        "stage_label": "stage-x",
        "stage_target_vus": 50,
        "database_url": "unused",
        "expected_database": "db",
        "expected_role": "observer",
        "containers": ["api"],
        "interval_seconds": 1,
        "duration_seconds": 3601,
        "postgres_statement_timeout_ms": 750,
    }
    with pytest.raises(TelemetryCollectionError, match="bounded range"):
        collect_window(**common)
    common["duration_seconds"] = 10
    common["stage_target_vus"] = 333
    with pytest.raises(TelemetryCollectionError, match="stage identity"):
        collect_window(**common)


def test_postgres_observer_sets_bounded_timeout_and_separates_wait_types(monkeypatch) -> None:
    executed: list[tuple[str, object]] = []

    class Cursor:
        row = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, statement, params=None):
            executed.append((statement, params))
            if "pg_stat_activity" in statement:
                self.row = (7, 2, 3, 1, 1, 2, 4)
            elif "pg_stat_database" in statement:
                self.row = (100, 4, 0)
            elif "current_database()" in statement:
                self.row = ("disposable_db", "readonly_observer", "on", 100)
            elif "FROM jobs" in statement:
                self.row = ("QUEUED", 3)
            elif "execution_outbox" in statement:
                self.row = ("PENDING", 2)
            else:
                self.row = (0,)

        def fetchone(self):
            return self.row

        def fetchall(self):
            if "FROM jobs" in executed[-1][0]:
                return [self.row]
            if "execution_outbox" in executed[-1][0]:
                return [self.row]
            return []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return Cursor()

    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *args, **kwargs: Connection()))
    observed = _capture_postgres(
        "postgresql://observer@localhost/disposable_db",
        "disposable_db",
        "readonly_observer",
        statement_timeout_ms=750,
    )

    assert executed[0][0] == "SET TRANSACTION READ ONLY"
    assert "set_config('statement_timeout'" in executed[1][0]
    assert executed[1][1] == ("750ms",)
    assert observed["connections"]["active_lock_waits"] == 1
    assert observed["connections"]["active_other_waits"] == 1
    assert observed["connections"]["idle_backend_waits"] == 2
    assert observed["connections"]["waiting"] == 4


def test_postgres_statement_timeout_is_explicit_and_bounded() -> None:
    with pytest.raises(TypeError):
        _capture_postgres("url", "db", "role")
    for invalid in (0, -1, 10_001, True):
        with pytest.raises(TelemetryCollectionError, match="statement timeout"):
            _capture_postgres("url", "db", "role", statement_timeout_ms=invalid)


def test_window_skips_missed_slots_after_slow_observation() -> None:
    class Clock:
        now = 0.0

        def __call__(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    clock = Clock()
    starts: list[float] = []

    def slow_containers(_names):
        starts.append(clock.now)
        clock.now += 3.0
        return [{"name": "api", "memory_current_bytes": 1}]

    evidence = collect_window(
        source_revision="a" * 40,
        source_tree="b" * 40,
        fixture_sha256="c" * 64,
        stage_label="baseline",
        stage_target_vus=0,
        database_url="unused",
        expected_database="db",
        expected_role="observer",
        containers=["api"],
        interval_seconds=1,
        duration_seconds=5,
        postgres_statement_timeout_ms=750,
        host_provider=lambda: {"identity": "host"},
        docker_provider=lambda: {"memory_limit_bytes": 100},
        container_provider=slow_containers,
        postgres_provider=lambda *_args: {},
        clock=clock,
        sleep=clock.sleep,
    )

    assert starts == [0.0, 4.0]
    assert evidence["sampling"]["sample_count"] == 2
    sample = evidence["samples"][0]
    assert set(sample["observer_duration_ms"]) == {"host", "docker", "containers", "postgres"}
    assert sample["observer_wall_duration_ms"] >= 0
    assert sample["collector_record_build_ms"] >= 0
