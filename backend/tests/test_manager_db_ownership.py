"""Deterministic managed DB ownership regressions."""

import asyncio

import pytest

from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission, ManagerResourceAdmissionClosedError,
    ManagerResourceBudget, ManagerResourceLane, ManagerResourceVector,
)


def test_missing_cleanup_report_retains_db_after_worker_completion():
    async def run():
        vector = ManagerResourceVector(1, 1, 1)
        budget = ManagerResourceBudget(ManagerResourceVector(4, 4, 4), {lane: vector for lane in ManagerResourceLane})
        executors = {lane: BoundedExecutor(max_workers=1, max_pending=0) for lane in ManagerResourceLane}
        admission = ManagerResourceAdmission(budget, lane_executors=executors)
        try:
            handle = admission.submit_db(ManagerResourceLane.SCHEDULER, vector, lambda report: "done", on_outcome=lambda completion: None)
            assert await handle.wait() == "done"
            await admission.wait_workers_idle()
            snapshot = admission.snapshot()
            assert snapshot.used.executor_slots == 0
            assert snapshot.used.database_connections == 1
            assert not snapshot.db_ownership_complete
            with pytest.raises(ManagerResourceAdmissionClosedError):
                admission.submit_db(ManagerResourceLane.OUTBOX, vector, lambda report: None, on_outcome=lambda completion: None)
        finally:
            for executor in executors.values():
                await executor.shutdown()
    asyncio.run(run())
