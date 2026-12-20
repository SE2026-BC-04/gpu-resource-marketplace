"""Disposable R11 Manager instrumentation. Only a forced F08 arms the checkout gate."""

import asyncio
import json
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.exc import OperationalError

from gpu_marketplace.common.logging import JsonFormatter
from gpu_marketplace.manager.__main__ import main as manager_main
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceOwnershipError,
)
from gpu_marketplace.manager.supervisor import ManagerSupervisor
from gpu_marketplace.repositories import unit_of_work as uow

_submit_db = ManagerResourceAdmission.submit_db
_checkout = uow._check_out
_complete = BoundedExecutor._complete_on_loop
_record_failure = ManagerSupervisor._record_failure
_format = JsonFormatter.format
_current = threading.local()
_arm = Path("/tmp/r11-arm")
_ready = Path("/tmp/r11-ready")
_release = Path("/tmp/r11-release")
_fatal = threading.Event()
_selected = threading.Lock()
_active_lock = threading.Lock()
_active_db = set()


def _traced_checkout(session):
    try:
        target = _arm.read_text() if getattr(_current, "lane", None) else ""
    except FileNotFoundError:
        target = ""
    if target:
        # Inbox discovery and deadline scans run sequentially. Take the
        # first checkout of the group so neither can block its successor.
        group = "inbox" if _current.lane.startswith("finalization_") else _current.lane
        if group == target and _selected.acquire(blocking=False):
            _ready.touch()
            deadline = time.monotonic() + 30
            while not _release.exists():
                if time.monotonic() >= deadline:
                    raise AssertionError("target checkout gate timed out")
                time.sleep(0.05)
        elif not _fatal.wait(30):
            raise AssertionError("target did not fail closed")
    try:
        return _checkout(session)
    except OperationalError as error:
        if getattr(_current, "lane", None):
            _current.checkout = error
        raise


def _traced_submit_db(self, lane, resources, operation, /, *args, **kwargs):
    def traced(sink, *operation_args, **operation_kwargs):
        key = (id(self), sink._operation_id)
        with _active_lock:
            _active_db.add(key)
        _current.lane = lane.value
        try:
            return operation(sink, *operation_args, **operation_kwargs)
        except Exception as error:
            # The UoW raises from None but retains the SQLAlchemy exception as context.
            raw = getattr(_current, "checkout", None)
            translated = type(error) is uow.DependencyUnavailable
            if translated:
                error._r11_manager_id = sink._operation_id
                error._r11_owner = id(self)
            sys.stdout.write(json.dumps({
                "timestamp": datetime.now(UTC).isoformat(),
                "event": "r11_manager_operation_failed",
                "instrumentation": "r11_manager_trace_v2",
                "manager_operation_id": sink._operation_id,
                "manager_lane": lane.value,
                "exception_type": type(error).__name__,
                "checkout_error": "OperationalError" if (
                    translated and type(raw) is OperationalError and error.__context__ is raw
                    and error.constraint is None and error.sqlstate in (
                        None, "08001", "08003", "08006", "57P01", "57P02", "57P03"
                    )
                ) else None,
            }) + "\n")
            sys.stdout.flush()
            raise
        finally:
            with _active_lock:
                _active_db.remove(key)
            _current.__dict__.clear()

    traced.__name__ = getattr(operation, "__name__", type(operation).__name__)
    traced.__qualname__ = getattr(operation, "__qualname__", type(operation).__qualname__)
    return _submit_db(self, lane, resources, traced, *args, **kwargs)


def _traced_completion(self, operation_id, future):
    # The executor owns its own counter. Bind the exact submitted future's
    # exception to the log emitted synchronously by _complete_on_loop.
    record = self._records.get(operation_id)
    if record is not None and record.future is future and not future.cancelled():
        _current.worker = (operation_id, getattr(future.exception(), "_r11_manager_id", None))
    try:
        return _complete(self, operation_id, future)
    finally:
        _current.__dict__.clear()


def _traced_failure(self, group, error):
    _current.failure = error
    try:
        return _record_failure(self, group, error)
    finally:
        _current.__dict__.clear()
        if _arm.exists():
            _arm.unlink(missing_ok=True)
            _ready.unlink(missing_ok=True)
            _release.unlink(missing_ok=True)
            _fatal.set()


def _unattributed(reason, error, failed_id, peers):
    # Diagnostic only: say why the failed scheduler operation was NOT attributed, with the facts the decision used. It
    # changes no decision and carries only ids, lane names and counts. A failure is formatted once per log handler, so
    # the event is written once per error object.
    if getattr(error, "_r11_unattributed_reported", False):
        return None
    try:
        error._r11_unattributed_reported = True
    except AttributeError:
        pass
    sys.stdout.write(json.dumps({
        "timestamp": datetime.now(UTC).isoformat(),
        "event": "r11_scheduler_failure_unattributed",
        "instrumentation": "r11_manager_trace_v2",
        "reason": reason,
        "failed_manager_operation_id": failed_id,
        "peers": peers,
    }) + "\n")
    sys.stdout.flush()
    return None


def _scheduler_failure_record(error):
    # SchedulerResourceAdapter.observe raises the admission-wide snapshot
    # while handling the failed handle. It also contains live DB reservations.
    cause = error.__context__
    if type(cause) is not uow.DependencyUnavailable:
        return _unattributed("cause_not_dependency_unavailable", error, None, [])
    failed_id = getattr(cause, "_r11_manager_id", None)
    owner = getattr(cause, "_r11_owner", None)
    if type(failed_id) is not int or owner is None:
        return _unattributed("cause_not_tagged", error, None, [])
    failed = None
    duplicate = False
    peers = []
    unattributable = False
    with _active_lock:
        for item in error.unresolved_ownership:
            operation_id = item.operation.operation_id
            if operation_id == failed_id:
                duplicate = duplicate or failed is not None
                failed = item
                continue
            active = (owner, operation_id) in _active_db
            peers.append({
                "manager_operation_id": operation_id,
                "lane": item.operation.lane.value,
                "active": active,
                "disposition": getattr(item.disposition, "value", None),
                "has_evidence": bool(item.evidence),
                "conflict": bool(item.conflicting_reports),
            })
            if not active or item.disposition is not None or item.evidence or item.conflicting_reports:
                # A missing report alone cannot distinguish a running peer
                # from a completed operation with unknown cleanup.
                unattributable = True
    if failed is None or duplicate:
        return _unattributed("failed_operation_not_unique", error, failed_id, peers)
    if unattributable:
        return _unattributed("peer_not_attributable", error, failed_id, peers)
    return failed


def _trace_format(self, record):
    message = _format(self, record)
    if record.msg == "bounded_executor_operation_failed":
        operation_id, manager_id = getattr(_current, "worker", (None, None))
        if operation_id == record.operation_id:
            return json.dumps(dict(json.loads(message), operation_id=record.operation_id,
                                   future_id=operation_id, manager_operation_id=manager_id))
    if record.msg == "manager_group_fatal":
        error = getattr(_current, "failure", None)
        event = json.loads(message)
        if type(error) is ManagerResourceOwnershipError:
            item = _scheduler_failure_record(error)
            if item is None:
                return message
            event.update(manager_operation_id=item.operation.operation_id,
                         ownership_lane=item.operation.lane.value,
                         disposition=getattr(item.disposition, "value", None),
                         empty_evidence=not item.evidence, conflict=item.conflicting_reports)
        elif type(error) is uow.DependencyUnavailable:
            event.update(manager_operation_id=getattr(error, "_r11_manager_id", None))
        return json.dumps(event)
    return message


if __name__ == "__main__":
    ManagerResourceAdmission.submit_db = _traced_submit_db
    BoundedExecutor._complete_on_loop = _traced_completion
    ManagerSupervisor._record_failure = _traced_failure
    JsonFormatter.format = _trace_format
    uow._check_out = _traced_checkout
    asyncio.run(manager_main())
