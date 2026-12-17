"""Disposable Manager entrypoint for the isolated scheduler checkout experiment."""

import asyncio
import threading
import time
from pathlib import Path

from gpu_marketplace.manager.__main__ import main
from gpu_marketplace.manager.resource_admission import ManagerResourceAdmission
from gpu_marketplace.repositories import unit_of_work as uow

arm = Path("/tmp/wave04-arm")
ready = Path("/tmp/wave04-ready")
release = Path("/tmp/wave04-release")
closed = threading.Event()
current = threading.local()
submit = ManagerResourceAdmission.submit_db
observe = ManagerResourceAdmission._observe_db_completion
checkout = uow._check_out


def traced_submit(self, lane, resources, operation, /, *args, **kwargs):
    def traced(sink, *values, **options):
        current.sink = sink
        current.lane = lane.value
        current.kind = getattr(operation, "__qualname__", type(operation).__qualname__)
        try:
            return operation(sink, *values, **options)
        finally:
            current.__dict__.clear()

    return submit(self, lane, resources, traced, *args, **kwargs)


def gated_checkout(session):
    if not arm.exists() or not hasattr(current, "sink"):
        return checkout(session)
    if current.lane != "scheduler":
        if not closed.wait(30):
            raise AssertionError("scheduler did not close admission")
        return checkout(session)
    op = current.sink._operation_id
    ready.touch()
    deadline = time.monotonic() + 30
    while not release.exists():
        if time.monotonic() >= deadline:
            raise AssertionError("checkout gate timed out")
        time.sleep(0.05)
    try:
        return checkout(session)
    except Exception as error:
        print(f"W04 checkout={op} kind={current.kind} raised={type(error).__name__}", flush=True)
        raise


def traced_completion(self, operation_id, handle, observer):
    observe(self, operation_id, handle, observer)
    snapshot = self.snapshot()
    for item in snapshot.unresolved_db_ownership:
        if item.operation.operation_id == operation_id and snapshot.db_admissions_closed:
            error = handle.outcome().error
            print(f"W04 closed={operation_id} lane={item.operation.lane.value} "
                  f"disposition={getattr(item.disposition, 'value', None)} empty={not item.evidence} "
                  f"conflict={item.conflicting_reports} error={type(error).__name__}", flush=True)
            if item.operation.lane.value == "scheduler":
                arm.unlink(missing_ok=True)
                release.unlink(missing_ok=True)
                ready.unlink(missing_ok=True)
            closed.set()


ManagerResourceAdmission.submit_db = traced_submit
ManagerResourceAdmission._observe_db_completion = traced_completion
uow._check_out = gated_checkout
asyncio.run(main())
