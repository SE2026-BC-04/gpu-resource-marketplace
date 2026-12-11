"""Opt-in pytest diagnostics for the intermittent Manager/PostgreSQL CI hang.

Load with ``-p ci_hang_diagnostics`` and set ``GPM_CI_HANG_DIAGNOSTICS=1``.
The plugin is deliberately test-only: it records test/fixture phase markers,
Python thread stacks, and a sanitized PostgreSQL activity snapshot. It never
records SQL text, connection URLs, parameters, or environment values.
"""

from __future__ import annotations

import faulthandler
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest


_ENABLED = False
_STOP = threading.Event()
_LOCK = threading.RLock()
_FILE: Any = None
_ENGINE: Any = None
_THREAD: threading.Thread | None = None
_CURRENT: dict[str, Any] = {"nodeid": None, "phase": "startup", "fixture": None, "since": time.monotonic()}
_LAST_STACK = 0.0


def _log(message: str) -> None:
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    line = f"GPM_HANG_DIAG {stamp} {message}\n"
    with _LOCK:
        if _FILE is not None:
            _FILE.write(line)
            _FILE.flush()
        print(line, file=sys.stderr, end="", flush=True)


def _set_current(*, phase: str, nodeid: str | None = None, fixture: str | None = None) -> None:
    with _LOCK:
        if nodeid is not None:
            _CURRENT["nodeid"] = nodeid
        _CURRENT["phase"] = phase
        _CURRENT["fixture"] = fixture
        _CURRENT["since"] = time.monotonic()


def _safe_activity(row: Any) -> dict[str, Any]:
    """Keep only operational metadata; never copy pg_stat_activity.query."""
    return {
        "pid": int(row["pid"]),
        "application_name": str(row["application_name"] or ""),
        "usename": str(row["usename"] or ""),
        "state": str(row["state"] or ""),
        "wait_event_type": str(row["wait_event_type"] or ""),
        "wait_event": str(row["wait_event"] or ""),
        "xact_age_s": row["xact_age_s"],
        "query_age_s": row["query_age_s"],
        "blocking_pids": [int(pid) for pid in (row["blocking_pids"] or [])],
    }


def _sample_postgres() -> dict[str, Any]:
    global _ENGINE
    url = os.environ.get("GPU_MARKETPLACE_TEST_DATABASE_URL")
    if not url:
        return {"available": False, "reason": "test database URL absent"}
    try:
        if _ENGINE is None:
            from sqlalchemy import create_engine

            _ENGINE = create_engine(
                url,
                connect_args={
                    "application_name": "gpm-ci-hang-diagnostic",
                    "connect_timeout": 2,
                    "options": "-c statement_timeout=3000",
                },
                pool_size=1,
                max_overflow=0,
                pool_pre_ping=True,
            )
        from sqlalchemy import text

        with _ENGINE.connect() as connection:
            activities = connection.execute(
                text(
                    """
                    SELECT pid, application_name, usename, state,
                           wait_event_type, wait_event,
                           CASE WHEN xact_start IS NULL THEN NULL
                                ELSE round(extract(epoch FROM clock_timestamp() - xact_start)::numeric, 1)::text END
                                AS xact_age_s,
                           CASE WHEN query_start IS NULL THEN NULL
                                ELSE round(extract(epoch FROM clock_timestamp() - query_start)::numeric, 1)::text END
                                AS query_age_s,
                           pg_blocking_pids(pid) AS blocking_pids
                    FROM pg_stat_activity
                    WHERE datname = current_database() AND pid <> pg_backend_pid()
                    ORDER BY (state = 'active') DESC, xact_start NULLS LAST, pid
                    LIMIT 100
                    """
                )
            ).mappings().all()
            locks = connection.execute(
                text(
                    """
                    SELECT locktype, mode, granted, count(*) AS count
                    FROM pg_locks
                    WHERE pid IS NOT NULL
                    GROUP BY locktype, mode, granted
                    ORDER BY locktype, mode, granted
                    """
                )
            ).mappings().all()
        return {
            "available": True,
            "activity": [_safe_activity(row) for row in activities],
            "locks": [
                {"locktype": str(row["locktype"]), "mode": str(row["mode"]),
                 "granted": bool(row["granted"]), "count": int(row["count"])}
                for row in locks
            ],
        }
    except Exception as error:  # diagnostic failure must not mask the test under observation
        return {"available": False, "error_type": type(error).__name__}


def _watch() -> None:
    global _LAST_STACK
    started = time.monotonic()
    while not _STOP.wait(15):
        now = time.monotonic()
        with _LOCK:
            current = dict(_CURRENT)
        elapsed = max(0.0, now - float(current["since"]))
        _log(
            "HEARTBEAT "
            + json.dumps(
                {
                    "shard": os.environ.get("GPM_TEST_SHARD", ""),
                    "nodeid": current["nodeid"],
                    "phase": current["phase"],
                    "fixture": current["fixture"],
                    "phase_elapsed_s": round(elapsed, 1),
                    "session_elapsed_s": round(now - started, 1),
                    "postgres": _sample_postgres(),
                },
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        if now - _LAST_STACK >= 60:
            with _LOCK:
                if _FILE is not None:
                    _FILE.write("GPM_HANG_DIAG THREAD_STACKS_BEGIN\n")
                    faulthandler.dump_traceback(file=_FILE, all_threads=True)
                    _FILE.write("GPM_HANG_DIAG THREAD_STACKS_END\n")
                    _FILE.flush()
            _LAST_STACK = now


def pytest_configure(config: pytest.Config) -> None:
    global _ENABLED, _FILE, _THREAD
    _ENABLED = (
        os.environ.get("GPM_CI_HANG_DIAGNOSTICS") == "1"
        and os.environ.get("GPM_TEST_SHARD") == "2/4"
    )
    if not _ENABLED:
        return
    path = Path(os.environ.get("GPM_CI_HANG_DIAGNOSTICS_FILE", "artifacts/manager-precommit-diagnostics.log"))
    path.parent.mkdir(parents=True, exist_ok=True)
    _FILE = path.open("a", encoding="utf-8", buffering=1)
    _log(
        "SESSION_START "
        + json.dumps(
            {
                "python": sys.version.split()[0],
                "shard": os.environ.get("GPM_TEST_SHARD"),
                "pytest": pytest.__version__,
                "pid": os.getpid(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    _THREAD = threading.Thread(target=_watch, name="gpm-ci-hang-watchdog", daemon=True)
    _THREAD.start()


def pytest_unconfigure(config: pytest.Config) -> None:
    global _ENGINE, _FILE, _THREAD
    if not _ENABLED:
        return
    _STOP.set()
    if _THREAD is not None:
        _THREAD.join(timeout=10)
        _THREAD = None
    if _ENGINE is not None:
        _ENGINE.dispose()
        _ENGINE = None
    with _LOCK:
        if _FILE is not None:
            _FILE.flush()
            _FILE.close()
            _FILE = None


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    if _ENABLED:
        _set_current(phase="fixture-setup", nodeid=item.nodeid, fixture=None)
        _log(f"ITEM_START nodeid={item.nodeid}")
    yield
    if _ENABLED:
        _log(f"ITEM_END nodeid={item.nodeid}")
        _set_current(phase="between-tests", nodeid=None, fixture=None)


def _phase_wrapper(item: pytest.Item, phase: str):
    if _ENABLED:
        _set_current(phase=phase, nodeid=item.nodeid, fixture=None)
        _log(f"PHASE_START phase={phase} nodeid={item.nodeid}")
    yield
    if _ENABLED:
        _log(f"PHASE_END phase={phase} nodeid={item.nodeid}")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_setup(item: pytest.Item):
    yield from _phase_wrapper(item, "setup")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_call(item: pytest.Item):
    yield from _phase_wrapper(item, "call")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None):
    yield from _phase_wrapper(item, "teardown")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_fixture_setup(fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest):
    if _ENABLED:
        fixture = f"{fixturedef.argname}[scope={fixturedef.scope}]"
        _set_current(phase="fixture-setup", fixture=fixture)
        _log(f"FIXTURE_SETUP_START fixture={fixture} nodeid={request.node.nodeid}")
    yield
    if _ENABLED:
        _log(f"FIXTURE_SETUP_END fixture={fixture} nodeid={request.node.nodeid}")
        _set_current(phase="test-execution", fixture=None)


def pytest_fixture_post_finalizer(fixturedef: pytest.FixtureDef[Any], request: pytest.FixtureRequest) -> None:
    if _ENABLED:
        fixture = f"{fixturedef.argname}[scope={fixturedef.scope}]"
        _log(f"FIXTURE_TEARDOWN_END fixture={fixture} nodeid={request.node.nodeid}")


def _self_test() -> None:
    row = {
        "pid": 12,
        "application_name": "pytest",
        "usename": "gpm_manager_app",
        "state": "active",
        "wait_event_type": "Lock",
        "wait_event": "transactionid",
        "xact_age_s": "60.0",
        "query_age_s": "59.9",
        "blocking_pids": [9],
        "query": "must never be emitted",
    }
    rendered = json.dumps(_safe_activity(row), sort_keys=True)
    assert "must never be emitted" not in rendered
    assert "query\"" not in rendered
    assert _safe_activity(row)["blocking_pids"] == [9]
    print("PASS: diagnostic activity whitelist excludes SQL text and preserves blocker metadata")


if __name__ == "__main__":
    _self_test()
