"""Native probe: which unit-of-work substep fails, and what the cleanup report and the pool say at that moment.

TEST ONLY. It changes no production behavior, no cleanup classification and no ``_attest`` logic. It observes
``repositories.unit_of_work`` through wrappers that call the real functions and only record what happened.

Question (P0 R11-F08, operation 60 UNRESOLVED with empty evidence): did the failure happen at pool checkout
(``_check_out`` -> ``session.connection()``), or after a checkout existed (begin, body, rollback, close, return)?

Checkout-phase faults use a real PostgreSQL behind a small TCP relay that can be stopped (connection refused), made to
accept and never answer (connect timeout), or stopped after the pool holds a connection (stale pooled connection, then a
refused reconnect through ``pool_pre_ping``). The contrast faults happen after a checkout exists. For every case the
test pins the fail-closed invariants and records the observed facts (``record_property`` -> junit, and one log line).
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import gpu_marketplace.repositories.unit_of_work as uow
import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.manager.composition import _SAFE_PRECOMMIT_RETRY_SQLSTATES
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable, Transaction
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from test_unit_of_work_postgres import _terminate, _unit, native, probe_database
from test_unit_of_work_report_admission_postgres import (
    _assert_released,
    _assert_retained,
    _drive,
    _finish,
    _start,
)

__all__ = ["native", "probe_database"]

_POOL_SIZE = 2
_MAX_OVERFLOW = 1
_CONNECT_TIMEOUT_SECONDS = 2
_PID = text("SELECT pg_backend_pid()")


class _Relay:
    """A byte relay in front of the test cluster. ``stop`` makes the port refuse; ``blackhole`` accepts and stays mute."""

    def __init__(self, upstream: tuple[str, int]) -> None:
        self._upstream = upstream
        self._sockets: list[socket.socket] = []
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._running = threading.Event()
        self.port = 0

    def start(self, *, port: int = 0, blackhole: bool = False) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen(16)
        listener.settimeout(0.2)
        self.port = listener.getsockname()[1]
        self._listener = listener
        self._running.set()
        self._thread = threading.Thread(target=self._accept, args=(listener, blackhole), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Close the listener and every relayed or held connection; the port then refuses."""
        self._running.clear()
        if self._thread is not None:
            self._thread.join(timeout=5)  # accept() holds the descriptor; the port is free only after it returns
            self._thread = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None
        for sock in self._sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
        self._sockets.clear()

    def _accept(self, listener: socket.socket, blackhole: bool) -> None:
        while self._running.is_set():
            try:
                client, _ = listener.accept()
            except (TimeoutError, OSError):
                continue
            self._sockets.append(client)
            if blackhole:
                continue
            try:
                upstream = socket.create_connection(self._upstream, timeout=5)
            except OSError:
                client.close()
                continue
            self._sockets.append(upstream)
            threading.Thread(target=self._pump, args=(client, upstream), daemon=True).start()
            threading.Thread(target=self._pump, args=(upstream, client), daemon=True).start()

    @staticmethod
    def _pump(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        finally:
            for sock in (source, target):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


class _Observed:
    """What the real unit of work did, recorded by wrappers that delegate to the real functions."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.steps: list[str] = []
        self.at_report: dict[str, Any] = {}

    def pool(self) -> dict[str, int]:
        pool = self.engine.pool
        return {"checkedout": pool.checkedout(), "overflow": pool.overflow(), "size": pool.size()}

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:  # a monkeypatch.context() patch
        real_check_out, real_release = uow._check_out, uow._release
        real_observe_return, real_attest = uow._observe_return, uow._attest

        def check_out(session: Any) -> Any:
            try:
                held = real_check_out(session)
            except BaseException as error:
                self.steps.append(f"check_out:raised:{type(error).__name__}")
                raise
            self.steps.append("check_out:ok")
            return held

        def observe_return(held: Any) -> None:
            self.steps.append("observe_return")
            real_observe_return(held)

        def release(session: Any, held: Any, *, rollback: bool) -> Any:
            cleanup, failures = real_release(session, held, rollback=rollback)
            self.steps.append(
                f"release:held={held is not None}:rollback={rollback}:{cleanup.value}:failures={len(failures)}"
            )
            return cleanup, failures

        def attest(owned: Any) -> UowCleanupReport:
            report = real_attest(owned)
            held = owned.held
            self.at_report = {
                "factory_entered": owned.factory_entered,
                "held_is_none": held is None,
                "session_closed": None if held is None else held.session_closed,
                "checkin_observed": None if held is None else bool(held.returned),
                "invalidated_observed": None if held is None else bool(held.invalidated),
                "release": None if held is None or held.release is None else held.release.value,
                "pool": self.pool(),
            }
            return report

        monkeypatch.setattr(uow, "_check_out", check_out)
        monkeypatch.setattr(uow, "_release", release)
        monkeypatch.setattr(uow, "_observe_return", observe_return)
        monkeypatch.setattr(uow, "_attest", attest)


def _engine_through(native_factory: Any, relay: _Relay) -> Engine:
    """The Manager runtime shape (``pool_pre_ping``, bounded pool, short connect timeout) through the relay."""
    source = native_factory.kw["bind"].url
    url = make_url(source.render_as_string(hide_password=False)).set(host="127.0.0.1", port=relay.port)
    return create_engine(
        url,
        pool_size=_POOL_SIZE,
        max_overflow=_MAX_OVERFLOW,
        pool_timeout=3,
        pool_pre_ping=True,
        connect_args={"connect_timeout": _CONNECT_TIMEOUT_SECONDS},
    )


def _upstream(native_factory: Any) -> tuple[str, int]:
    url = native_factory.kw["bind"].url
    return (url.host or "127.0.0.1", url.port or 5432)


def _retry_authorized(error: BaseException, admission_closed: bool) -> bool:
    """The inputs of ``composition._retry_is_authorized`` for a typed ``DependencyUnavailable``."""
    return (
        type(error) is DependencyUnavailable
        and error.sqlstate in _SAFE_PRECOMMIT_RETRY_SQLSTATES
        and error.constraint is None
        and error.uow_cleanup in {Cleanup.CLEAN, Cleanup.INVALIDATED}
        and not admission_closed
    )


def _run_managed(
    observed: _Observed, unit: Any, work: Any, *, expect_retained: bool
) -> tuple[list[UowCleanupReport], BaseException | None, dict[str, Any]]:
    reports: list[UowCleanupReport] = []
    result: dict[str, Any] = {}

    async def scenario(admission: Any) -> None:
        started = time.monotonic()
        handle = _start(admission, lambda publish: unit.read(work, report=publish), reports)
        _, error = await _finish(admission, handle)
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)
        result["error"] = error
        snapshot = admission.snapshot()
        result["admission_closed"] = snapshot.db_admissions_closed
        result["db_connections_reserved"] = snapshot.used.database_connections
        if expect_retained:
            _assert_retained(admission)
        else:
            _assert_released(admission)

    _drive(scenario)
    return reports, result.get("error"), result


def _facts(
    case: str,
    observed: _Observed,
    reports: list[UowCleanupReport],
    error: BaseException | None,
    result: dict[str, Any],
) -> dict[str, Any]:
    [report] = reports
    return {
        "case": case,
        "steps": observed.steps,
        "report_disposition": report.disposition.value,
        "report_evidence": sorted(item.value for item in report.evidence),
        "at_report": observed.at_report,
        "error_type": None if error is None else type(error).__name__,
        "error_sqlstate": getattr(error, "sqlstate", None),
        "error_uow_cleanup": getattr(getattr(error, "uow_cleanup", None), "value", None),
        "retry_authorized": False if error is None else _retry_authorized(error, result["admission_closed"]),
        "retry_authorized_ignoring_admission": False if error is None else _retry_authorized(error, False),
        "admission_db_closed": result["admission_closed"],
        "db_connections_still_reserved": result["db_connections_reserved"],
        "elapsed_seconds": result["elapsed_seconds"],
    }


def _publish(config: Any, facts: dict[str, Any]) -> None:
    """Write the facts to the terminal report, which pytest prints even for a passing test and without ``-s``."""
    line = "UOW_SUBSTEP_PROBE " + json.dumps(facts, sort_keys=True)
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(line)
    else:  # pragma: no cover - only without the terminal plugin
        print(line)  # noqa: T201


def _assert_checkout_never_happened(facts: dict[str, Any]) -> None:
    """Fail-closed invariants of a failure that raised inside ``session.connection()``."""
    assert facts["report_disposition"] == CleanupDisposition.UNRESOLVED.value
    assert facts["report_evidence"] == []
    assert facts["error_type"] == "DependencyUnavailable"
    assert facts["error_uow_cleanup"] == Cleanup.UNRESOLVED.value
    assert facts["retry_authorized"] is False
    assert facts["admission_db_closed"] is True
    assert facts["db_connections_still_reserved"] == 1
    # The substep: the checkout itself raised, no proxy was ever held.
    assert any(step.startswith("check_out:raised:") for step in facts["steps"])
    assert "check_out:ok" not in facts["steps"]
    assert "observe_return" not in facts["steps"]
    assert facts["at_report"]["factory_entered"] is True
    assert facts["at_report"]["held_is_none"] is True


def _exhaust_and_recover(
    unit: Any, engine: Engine, relay: _Relay, rounds: int
) -> dict[str, Any]:
    """Fail more checkouts than the pool can hold, then restore the database and use the same pool at once."""
    before = {"checkedout": engine.pool.checkedout(), "overflow": engine.pool.overflow()}
    failed = 0
    for _ in range(rounds):
        with pytest.raises(DependencyUnavailable):
            unit.read(lambda tx: 1)
        failed += 1
    after_failures = {"checkedout": engine.pool.checkedout(), "overflow": engine.pool.overflow()}
    port = relay.port
    relay.stop()
    relay.start(port=port)
    assert unit.read(lambda tx: 1) == 1
    after_recovery = {"checkedout": engine.pool.checkedout(), "overflow": engine.pool.overflow()}
    return {
        "failed_checkouts": failed,
        "pool_before": before,
        "pool_after_failures": after_failures,
        "pool_after_recovery": after_recovery,
        "slot_returned": after_failures["checkedout"] == 0 and after_failures["overflow"] == before["overflow"],
    }


@pytest.mark.parametrize("fault", ["refused", "connect_timeout", "stale_pooled_then_refused"])
def test_a_checkout_that_raises_leaves_no_proxy_no_slot_and_an_unresolved_report(
    fault: str,
    native: dict[str, Any],
    pytestconfig: pytest.Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = native["gpm_manager_app"]
    relay = _Relay(_upstream(factory))
    relay.start()
    engine = _engine_through(factory, relay)
    unit = _unit(sessionmaker(engine))
    try:
        if fault == "stale_pooled_then_refused":
            assert unit.read(lambda tx: 1) == 1  # one pooled connection now exists, then the database vanishes
            relay.stop()
        elif fault == "refused":
            relay.stop()  # the port number is kept; nothing listens, so connecting is refused
        else:
            port = relay.port
            relay.stop()
            relay.start(port=port, blackhole=True)

        observed = _Observed(engine)
        with monkeypatch.context() as patch:
            observed.install(patch)
            reports, error, result = _run_managed(observed, unit, lambda tx: 1, expect_retained=True)
        facts = _facts(fault, observed, reports, error, result)
        facts["pool_probe"] = _exhaust_and_recover(unit, engine, relay, rounds=_POOL_SIZE + _MAX_OVERFLOW + 1)
        _publish(pytestconfig, facts)
        _assert_checkout_never_happened(facts)
        assert facts["pool_probe"]["slot_returned"] is True
        assert facts["pool_probe"]["pool_after_recovery"]["checkedout"] == 0
    finally:
        relay.stop()
        engine.dispose()


def test_a_fault_after_the_checkout_keeps_a_proxy_and_evidence(
    native: dict[str, Any],
    pytestconfig: pytest.Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contrast: a typed ``DependencyUnavailable`` raised in ``_begin`` is not the checkout fault."""
    factory = native["gpm_manager_app"]
    relay = _Relay(_upstream(factory))
    relay.start()
    engine = _engine_through(factory, relay)
    unit = _unit(sessionmaker(engine))

    def fault_before_begin(conn: Any, cursor: Any, statement: str, *_args: Any) -> None:
        if statement.startswith("SET TRANSACTION ISOLATION"):
            raise OperationalError(statement, None, Exception("injected pre-body fault"))

    try:
        observed = _Observed(engine)
        event.listen(engine, "before_cursor_execute", fault_before_begin)
        try:
            with monkeypatch.context() as patch:
                observed.install(patch)
                reports, error, result = _run_managed(observed, unit, lambda tx: 1, expect_retained=False)
        finally:
            event.remove(engine, "before_cursor_execute", fault_before_begin)
        facts = _facts("fault_in_begin_after_checkout", observed, reports, error, result)
        _publish(pytestconfig, facts)
        assert type(error) is DependencyUnavailable
        assert "check_out:ok" in facts["steps"] and "observe_return" in facts["steps"]
        assert facts["at_report"]["held_is_none"] is False
        assert facts["at_report"]["session_closed"] is True
        assert CleanupEvidence.SESSION_CLOSED.value in facts["report_evidence"]
        assert facts["report_disposition"] in {CleanupDisposition.CLEAN.value, CleanupDisposition.INVALIDATED.value}
        assert facts["admission_db_closed"] is False
        assert facts["retry_authorized"] is False  # no SQLSTATE: never a safe pre-commit retry
    finally:
        relay.stop()
        engine.dispose()


def test_a_backend_lost_in_the_body_is_invalidated_with_evidence(
    native: dict[str, Any],
    probe_database: Engine,
    pytestconfig: pytest.Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contrast: the connection dies after checkout; the report still carries closed-session evidence."""
    factory = native["gpm_manager_app"]
    relay = _Relay(_upstream(factory))
    relay.start()
    engine = _engine_through(factory, relay)
    unit = _unit(sessionmaker(engine))

    def lose_the_backend(tx: Transaction) -> None:
        _terminate(probe_database, tx.execute(_PID).scalar_one())
        tx.execute(text("SELECT 1"))

    try:
        observed = _Observed(engine)
        with monkeypatch.context() as patch:
            observed.install(patch)
            reports, error, result = _run_managed(observed, unit, lose_the_backend, expect_retained=False)
        facts = _facts("backend_lost_in_body_after_checkout", observed, reports, error, result)
        _publish(pytestconfig, facts)
        assert type(error) is DependencyUnavailable
        assert "check_out:ok" in facts["steps"]
        assert facts["at_report"]["held_is_none"] is False
        assert facts["report_disposition"] == CleanupDisposition.INVALIDATED.value
        assert set(facts["report_evidence"]) == {
            CleanupEvidence.SESSION_CLOSED.value,
            CleanupEvidence.CHECKOUT_ENDED.value,
            CleanupEvidence.PHYSICAL_DISCARD.value,
        }
        assert facts["admission_db_closed"] is False
    finally:
        relay.stop()
        engine.dispose()
