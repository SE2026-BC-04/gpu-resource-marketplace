"""Opt-in, test-process diagnostics for long-running backend CI tests.

Load with ``-p tools.ci.pytest_ci_diagnostics`` only for an explicitly opted-in
CI run. Records contain no frame locals, SQL text, connection URLs or exception
messages. The plugin observes tests; it does not change collection or ordering.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import json
import os
import re
import resource
import subprocess
import sys
import threading
import time
import weakref
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

_SAFE_PARAMETER_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+){0,15}\Z")
_SAFE_THREAD_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")


def safe_nodeid(nodeid: str) -> str:
    """Keep code-authored parameter labels; redact arbitrary generated values."""
    path, separator, case = nodeid.partition("::")
    if not separator or "[" not in case:
        return nodeid
    name, _, parameter = case.partition("[")
    parameter = parameter.removesuffix("]")
    if _SAFE_PARAMETER_ID.fullmatch(parameter):
        return f"{path}::{name}[{parameter}]"
    return f"{path}::{name}[parameter-redacted]"


def thread_stack_metadata(
    frames: dict[int, Any] | None = None,
    threads: list[threading.Thread] | None = None,
) -> dict[str, Any]:
    """Return bounded stack identities without source lines, locals or arguments."""
    frame_map = sys._current_frames() if frames is None else frames
    thread_list = threading.enumerate() if threads is None else threads
    entries: list[dict[str, Any]] = []
    for thread in thread_list[:64]:
        frame = frame_map.get(thread.ident)
        stack: list[dict[str, Any]] = []
        while frame is not None and len(stack) < 24:
            code = frame.f_code
            stack.append(
                {
                    "file": Path(code.co_filename).name,
                    "function": code.co_name,
                    "line": frame.f_lineno,
                }
            )
            frame = frame.f_back
        name = thread.name if _SAFE_THREAD_NAME.fullmatch(thread.name) else "redacted"
        entries.append(
            {
                "ident": thread.ident,
                "name": name,
                "daemon": thread.daemon,
                "stack": stack,
            }
        )
    return {
        "threads": entries,
        "omitted_thread_count": max(0, len(thread_list) - len(entries)),
    }


def asyncio_task_snapshot(loop: asyncio.AbstractEventLoop, *, timeout: float = 1.5) -> dict[str, Any]:
    """Ask a registered loop for a count; report explicitly if it cannot respond."""
    result: concurrent.futures.Future[int] = concurrent.futures.Future()

    def collect() -> None:
        try:
            result.set_result(sum(not task.done() for task in asyncio.all_tasks(loop)))
        except BaseException as error:
            result.set_exception(error)

    try:
        loop.call_soon_threadsafe(collect)
    except RuntimeError:
        return {"status": "unavailable_loop_closed"}
    try:
        return {"status": "available", "pending_task_count": result.result(timeout=timeout)}
    except TimeoutError:
        return {"status": "unavailable_loop_unresponsive"}
    except BaseException as error:
        return {"status": "unavailable_probe_error", "error_type": type(error).__name__}


def public_postgres_snapshot(
    activity_rows: list[dict[str, Any]], lock_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Whitelist PG wait metadata; intentionally discard query and identity fields."""
    activity = []
    for row in activity_rows[:128]:
        activity.append(
            {
                "pid": int(row["pid"]),
                "state": row.get("state"),
                "wait_event_type": row.get("wait_event_type"),
                "wait_event": row.get("wait_event"),
                "transaction_age_ms": row.get("transaction_age_ms"),
                "blocking_pids": [int(pid) for pid in (row.get("blocking_pids") or [])],
            }
        )
    locks = []
    for row in lock_rows[:256]:
        locks.append(
            {
                "lock_type": row.get("lock_type"),
                "mode": row.get("mode"),
                "granted": bool(row.get("granted")),
                "relation_oid": row.get("relation_oid"),
                "count": int(row["count"]),
            }
        )
    return {"status": "available", "activity": activity, "locks": locks}


def postgres_wait_snapshot(engine: Engine) -> dict[str, Any]:
    """Use a short-lived, bounded diagnostic connection to the verified test DB."""
    if engine.dialect.name != "postgresql":
        return {"status": "unavailable_not_postgresql"}
    diagnostic_engine: Engine | None = None
    try:
        diagnostic_engine = create_engine(
            engine.url,
            poolclass=NullPool,
            connect_args={
                "connect_timeout": 2,
                "application_name": "gpm-ci-diagnostics",
                "options": "-c statement_timeout=1000 -c lock_timeout=500",
            },
        )
        with diagnostic_engine.connect() as connection:
            activity_rows = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT pid, state, wait_event_type, wait_event, "
                        "CASE WHEN xact_start IS NULL THEN NULL ELSE "
                        "floor(extract(epoch FROM (clock_timestamp() - xact_start)) * 1000)::bigint "
                        "END AS transaction_age_ms, pg_blocking_pids(pid) AS blocking_pids "
                        "FROM pg_stat_activity "
                        "WHERE datid = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                        "AND pid <> pg_backend_pid() ORDER BY pid LIMIT 128"
                    )
                ).mappings()
            ]
            lock_rows = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT locktype AS lock_type, mode, granted, relation::oid AS relation_oid, "
                        "count(*) AS count FROM pg_locks WHERE pid <> pg_backend_pid() "
                        "GROUP BY locktype, mode, granted, relation ORDER BY locktype, mode LIMIT 256"
                    )
                ).mappings()
            ]
        return public_postgres_snapshot(activity_rows, lock_rows)
    except BaseException as error:
        return {"status": "unavailable", "error_type": type(error).__name__}
    finally:
        if diagnostic_engine is not None:
            diagnostic_engine.dispose()


def resource_snapshot() -> dict[str, Any]:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    memory: dict[str, int] = {}
    try:
        for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, value, _unit = line.split()
                memory[key.removesuffix(":").lower() + "_kib"] = int(value)
    except (OSError, ValueError):
        pass
    try:
        load_average = list(os.getloadavg())
    except OSError:
        load_average = None
    return {
        "process_cpu_seconds": round(usage.ru_utime + usage.ru_stime, 3),
        "max_rss_platform_units": usage.ru_maxrss,
        "memory": memory,
        "load_average": load_average,
    }


def disposable_docker_snapshot(
    *, environ: dict[str, str] | None = None, runner: Any = subprocess.run
) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    project = env.get("GPM_CI_PROJECT")
    if not project:
        return {"status": "unavailable_project_not_configured"}
    try:
        completed = runner(
            [
                "docker",
                "ps",
                "--filter",
                f"label=com.docker.compose.project={project}",
                "--format",
                "{{.State}}|{{.Label \"com.docker.compose.service\"}}|{{.Status}}",
            ],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"status": "unavailable", "error_type": type(error).__name__}
    if completed.returncode != 0:
        return {"status": "unavailable_command_failed"}
    services = []
    for line in completed.stdout.splitlines()[:32]:
        state, separator, remainder = line.partition("|")
        service, separator2, health = remainder.partition("|")
        services.append(
            {
                "state": state[:32],
                "service": service[:64] if separator and separator2 else "unknown",
                "health": health[:96] if separator and separator2 else "unknown",
            }
        )
    return {"status": "available", "service_count": len(services), "services": services}


class CiDiagnostics:
    def __init__(self, *, path: Path, idle_seconds: int, stdout: bool = True) -> None:
        self.path = path
        self.idle_seconds = idle_seconds
        self.stdout = stdout
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._watchdog: threading.Thread | None = None
        self._event_count = 0
        self._nodeid: str | None = None
        self._phase: str | None = None
        self._phase_started = 0.0
        self._last_activity = 0.0
        self._last_snapshot = float("-inf")
        self._engines: weakref.WeakKeyDictionary[Engine, int] = weakref.WeakKeyDictionary()
        self._loops: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()
        self._original_asyncio_run: Any = None

    def emit(self, event: str, **fields: Any) -> None:
        record = {
            "event": event,
            "utc": datetime.now(UTC).isoformat(),
            "monotonic_ns": time.monotonic_ns(),
        }
        if "nodeid" in fields and isinstance(fields["nodeid"], str):
            fields["nodeid"] = safe_nodeid(fields["nodeid"])
        record.update(fields)
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":"))
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(encoded + "\n")
                stream.flush()
                self._event_count += 1
                if event == "watchdog_snapshot" or self._event_count % 128 == 0:
                    os.fsync(stream.fileno())
            if self.stdout:
                sys.stdout.write(f"GPM_CI_DIAGNOSTIC {encoded}\n")
                sys.stdout.flush()

    def node_begin(self, nodeid: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._nodeid = safe_nodeid(nodeid)
            self._phase = "starting"
            self._phase_started = now
            self._last_activity = now
            self._last_snapshot = float("-inf")
        self._wake.set()
        self.emit("node_begin", nodeid=nodeid)

    def node_end(self, nodeid: str) -> None:
        now = time.monotonic()
        with self._lock:
            elapsed = max(0.0, now - self._phase_started)
            self._nodeid = safe_nodeid(nodeid)
            self._phase = "complete"
            self._last_activity = now
        self.emit("node_end", nodeid=nodeid, elapsed_seconds=round(elapsed, 6))
        with self._lock:
            self._nodeid = None
            self._phase = None
        self._wake.set()

    def phase_begin(self, nodeid: str, phase: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._nodeid = safe_nodeid(nodeid)
            self._phase = phase
            self._phase_started = now
            self._last_activity = now
        self._wake.set()
        self.emit("phase_begin", nodeid=nodeid, phase=phase)

    def phase_end(self, nodeid: str, phase: str) -> None:
        now = time.monotonic()
        with self._lock:
            elapsed = max(0.0, now - self._phase_started)
            self._nodeid = safe_nodeid(nodeid)
            self._phase = f"after_{phase}"
            self._last_activity = now
        self.emit("phase_end", nodeid=nodeid, phase=phase, elapsed_seconds=round(elapsed, 6))
        self._wake.set()

    def register_engine(self, engine: Engine, *, fixture_name: str) -> None:
        priority = {
            "db_engine": 100,
            "baseline_database": 90,
            "clean_database": 80,
            "migrated_database": 80,
            "migrated_database_with_teardown": 80,
            "manager_engine": 20,
        }.get(fixture_name, 0)
        with self._lock:
            self._engines[engine] = max(priority, self._engines.get(engine, 0))

    def _register_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loops.add(loop)

    def _unregister_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loops.discard(loop)

    def _install_asyncio_observer(self) -> None:
        self._original_asyncio_run = asyncio.run
        original_run = self._original_asyncio_run

        def tracked_run(main: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                return original_run(main, *args, **kwargs)
            if not inspect.iscoroutine(main):
                return original_run(main, *args, **kwargs)

            async def observed() -> Any:
                loop = asyncio.get_running_loop()
                self._register_loop(loop)
                try:
                    return await main
                finally:
                    self._unregister_loop(loop)

            return original_run(observed(), *args, **kwargs)

        asyncio.run = tracked_run

    def restore_asyncio_observer(self) -> None:
        if self._original_asyncio_run is not None:
            asyncio.run = self._original_asyncio_run
            self._original_asyncio_run = None

    def _asyncio_state(self) -> dict[str, Any]:
        with self._lock:
            loops = tuple(self._loops)
        if not loops:
            return {"status": "unavailable_no_registered_loop"}
        return asyncio_task_snapshot(loops[0])

    def _pool_states(self) -> list[dict[str, str]]:
        with self._lock:
            engines = tuple(self._engines.keys())
        result = []
        for engine in engines[:16]:
            try:
                status = engine.pool.status()
                result.append({"status": "available", "pool": status[:240]})
            except BaseException as error:
                result.append({"status": "unavailable", "error_type": type(error).__name__})
        return result

    def _postgres_state(self) -> dict[str, Any]:
        with self._lock:
            engines = tuple(
                engine
                for engine, _priority in sorted(
                    self._engines.items(), key=lambda entry: entry[1], reverse=True
                )
                if engine.dialect.name == "postgresql"
            )
        if not engines:
            return {"status": "unavailable_no_postgresql_engine"}
        return postgres_wait_snapshot(engines[0])

    def _snapshot_if_idle(self, now: float | None = None) -> dict[str, Any] | None:
        instant = time.monotonic() if now is None else now
        with self._lock:
            nodeid = self._nodeid
            phase = self._phase
            idle = instant - self._last_activity
            since_snapshot = instant - self._last_snapshot
            if nodeid is None or idle < self.idle_seconds or since_snapshot < self.idle_seconds:
                return None
            self._last_snapshot = instant
            phase_elapsed = max(0.0, instant - self._phase_started)
        snapshot = {
            "nodeid": nodeid,
            "phase": phase,
            "idle_seconds": round(idle, 3),
            "phase_elapsed_seconds": round(phase_elapsed, 3),
            "thread_stacks": thread_stack_metadata(),
            "asyncio": self._asyncio_state(),
            "sqlalchemy_pools": self._pool_states(),
            "postgres": self._postgres_state(),
            "process": resource_snapshot(),
            "disposable_docker": disposable_docker_snapshot(),
        }
        self.emit("watchdog_snapshot", **snapshot)
        return snapshot

    def _watch(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=min(5, self.idle_seconds))
            self._wake.clear()
            if self._stop.is_set():
                return
            self._snapshot_if_idle()

    def start(self) -> None:
        self._install_asyncio_observer()
        self._watchdog = threading.Thread(
            target=self._watch,
            name="gpm-ci-diagnostic-watchdog",
            daemon=True,
        )
        self._watchdog.start()
        self.emit("diagnostics_started", idle_seconds=self.idle_seconds)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._watchdog is not None:
            self._watchdog.join(timeout=6)
        self.restore_asyncio_observer()
        self.emit("diagnostics_stopped")

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item: pytest.Item):
        self.phase_begin(item.nodeid, "setup")
        try:
            yield
        finally:
            self.phase_end(item.nodeid, "setup")

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item: pytest.Item):
        self.phase_begin(item.nodeid, "call")
        try:
            yield
        finally:
            self.phase_end(item.nodeid, "call")

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item: pytest.Item, nextitem: pytest.Item | None):
        self.phase_begin(item.nodeid, "teardown")
        try:
            yield
        finally:
            self.phase_end(item.nodeid, "teardown")

    def pytest_runtest_logstart(self, nodeid: str, location: Any) -> None:
        self.node_begin(nodeid)

    def pytest_runtest_logfinish(self, nodeid: str, location: Any) -> None:
        self.node_end(nodeid)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef: Any, request: pytest.FixtureRequest):
        outcome = yield
        if outcome.excinfo is None:
            try:
                value = outcome.get_result()
            except BaseException:
                return
            if isinstance(value, Engine):
                self.register_engine(value, fixture_name=fixturedef.argname)


def pytest_configure(config: pytest.Config) -> None:
    if os.environ.get("GPM_CI_DIAGNOSTICS") != "1":
        return
    try:
        idle_seconds = int(os.environ.get("GPM_CI_DIAGNOSTIC_IDLE_SECONDS", "60"))
    except ValueError as error:
        raise pytest.UsageError("GPM_CI_DIAGNOSTIC_IDLE_SECONDS must be an integer") from error
    if not 10 <= idle_seconds <= 600:
        raise pytest.UsageError("GPM_CI_DIAGNOSTIC_IDLE_SECONDS must be between 10 and 600")
    path = Path(os.environ.get("GPM_CI_DIAGNOSTIC_PATH", "artifacts/ci-diagnostics.ndjson"))
    plugin = CiDiagnostics(path=path, idle_seconds=idle_seconds)
    config.pluginmanager.register(plugin, "gpm-ci-diagnostics")
    config._gpm_ci_diagnostics = plugin  # type: ignore[attr-defined]


def pytest_sessionstart(session: pytest.Session) -> None:
    plugin = session.config.pluginmanager.get_plugin("gpm-ci-diagnostics")
    if plugin is not None:
        plugin.start()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    plugin = session.config.pluginmanager.get_plugin("gpm-ci-diagnostics")
    if plugin is not None:
        plugin.emit("session_finished", exit_status=int(exitstatus))


def pytest_unconfigure(config: pytest.Config) -> None:
    plugin = config.pluginmanager.get_plugin("gpm-ci-diagnostics")
    if plugin is not None:
        plugin.stop()
