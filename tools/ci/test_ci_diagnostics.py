"""Self-tests for opt-in CI diagnostics; outside the normal pytest shard paths."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from tools.ci import pytest_ci_diagnostics as diagnostics


def test_safe_nodeid_keeps_static_case_label_and_redacts_arbitrary_value() -> None:
    static = "tests/test_example.py::test_lock[close-timeout-case]"
    sensitive = "tests/test_example.py::test_auth[token_SUPER_SECRET_VALUE]"

    assert diagnostics.safe_nodeid(static) == static
    assert diagnostics.safe_nodeid(sensitive) == "tests/test_example.py::test_auth[parameter-redacted]"
    assert "SUPER_SECRET_VALUE" not in diagnostics.safe_nodeid(sensitive)


def test_controlled_thread_stall_snapshot_has_stack_but_no_locals() -> None:
    entered = threading.Event()
    release = threading.Event()
    sentinel = "LOCAL_SECRET_SENTINEL_9371"

    def controlled_stall() -> None:
        private_value = sentinel
        entered.set()
        release.wait()
        assert private_value == sentinel

    worker = threading.Thread(target=controlled_stall, name="synthetic-stall")
    worker.start()
    try:
        assert entered.wait(timeout=2), "controlled worker did not enter its gate"
        snapshot = diagnostics.thread_stack_metadata()
        worker_info = next(thread for thread in snapshot["threads"] if thread["name"] == "synthetic-stall")
        assert any(frame["function"] == "controlled_stall" for frame in worker_info["stack"])
        assert sentinel not in json.dumps(snapshot)
        assert all(
            set(frame) == {"file", "function", "line"}
            for entry in snapshot["threads"]
            for frame in entry["stack"]
        )
    finally:
        release.set()
        worker.join(timeout=2)
    assert not worker.is_alive()


def test_unresponsive_asyncio_loop_is_reported_without_task_details() -> None:
    class StalledLoop:
        def call_soon_threadsafe(self, callback: Any) -> None:
            # A controlled loop stall: retain but deliberately do not execute the callback.
            self.callback = callback

    result = diagnostics.asyncio_task_snapshot(StalledLoop(), timeout=0)
    assert result == {"status": "unavailable_loop_unresponsive"}
    assert "tasks" not in result and "locals" not in result


def test_postgres_metadata_whitelists_wait_graph_and_discards_query_and_credentials() -> None:
    payload = diagnostics.public_postgres_snapshot(
        [
            {
                "pid": 17,
                "state": "active",
                "wait_event_type": "Lock",
                "wait_event": "transactionid",
                "transaction_age_ms": 4321,
                "blocking_pids": [11],
                "query": "SELECT secret_data",
                "usename": "private-role",
            }
        ],
        [
            {
                "lock_type": "tuple",
                "mode": "AccessExclusiveLock",
                "granted": False,
                "relation_oid": 42,
                "count": 1,
                "query": "must not be emitted",
            }
        ],
    )
    encoded = json.dumps(payload)
    assert payload["activity"][0]["blocking_pids"] == [11]
    assert payload["activity"][0]["transaction_age_ms"] == 4321
    assert "query" not in encoded and "secret_data" not in encoded
    assert "private-role" not in encoded


def test_diagnostic_records_are_incremental_and_include_test_phases(tmp_path: Path) -> None:
    path = tmp_path / "diagnostics.ndjson"
    plugin = diagnostics.CiDiagnostics(path=path, idle_seconds=10, stdout=False)
    nodeid = "tests/test_example.py::test_case[generated_SECRET_abc]"

    plugin.node_begin(nodeid)
    plugin.phase_begin(nodeid, "setup")
    plugin.phase_end(nodeid, "setup")
    plugin.phase_begin(nodeid, "call")
    plugin.phase_end(nodeid, "call")
    plugin.phase_begin(nodeid, "teardown")
    plugin.phase_end(nodeid, "teardown")
    plugin.node_end(nodeid)

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["event"] for record in records] == [
        "node_begin",
        "phase_begin",
        "phase_end",
        "phase_begin",
        "phase_end",
        "phase_begin",
        "phase_end",
        "node_end",
    ]
    assert [record["phase"] for record in records if record["event"] == "phase_begin"] == [
        "setup",
        "call",
        "teardown",
    ]
    assert all(record["elapsed_seconds"] >= 0 for record in records if record["event"] == "phase_end")
    assert "generated_SECRET_abc" not in path.read_text(encoding="utf-8")


def test_watchdog_snapshot_is_deterministic_for_synthetic_idle_state(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "watchdog.ndjson"
    plugin = diagnostics.CiDiagnostics(path=path, idle_seconds=10, stdout=False)
    plugin._nodeid = "tests/test_example.py::test_wait[controlled-stall]"
    plugin._phase = "teardown"
    plugin._phase_started = 0.0
    plugin._last_activity = 0.0
    monkeypatch.setattr(diagnostics, "thread_stack_metadata", lambda: {"threads": []})
    monkeypatch.setattr(diagnostics, "resource_snapshot", lambda: {"process_cpu_seconds": 1.0})
    monkeypatch.setattr(
        diagnostics,
        "disposable_docker_snapshot",
        lambda: {"status": "available", "service_count": 1},
    )

    snapshot = plugin._snapshot_if_idle(now=12.5)

    assert snapshot is not None
    assert snapshot["phase"] == "teardown"
    assert snapshot["idle_seconds"] == 12.5
    assert snapshot["asyncio"]["status"] == "unavailable_no_registered_loop"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["event"] == "watchdog_snapshot"
