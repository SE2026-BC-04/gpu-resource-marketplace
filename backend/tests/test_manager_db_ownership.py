"""Deterministic provider regressions for independently owned DB work."""

from __future__ import annotations

import asyncio
import threading

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.executor_lifecycle import (
    SupervisorExecutorLifecycle,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceBudget,
    ManagerResourceLane,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerGroupContext,
    ManagerSupervisor,
)


VECTOR = ManagerResourceVector(1, 1, 1)
CLEAN = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)
INVALIDATED = UowCleanupReport(
    CleanupDisposition.INVALIDATED,
    frozenset(
        {
            CleanupEvidence.SESSION_CLOSED,
            CleanupEvidence.CHECKOUT_ENDED,
            CleanupEvidence.PHYSICAL_DISCARD,
        }
    ),
)
UNRESOLVED = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())
NO_OWNERSHIP = UowCleanupReport(
    CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
    frozenset({CleanupEvidence.NO_ACQUISITION}),
)


def _admission():
    budget = ManagerResourceBudget(
        ManagerResourceVector(4, 4, 4),
        {lane: VECTOR for lane in ManagerResourceLane},
    )
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in ManagerResourceLane
    }
    return ManagerResourceAdmission(budget, lane_executors=executors), executors


async def _shutdown(admission, executors):
    admission.close_admission()
    await admission.drain()
    for executor in executors.values():
        await executor.shutdown()


def test_missing_cleanup_report_retains_db_after_worker_completion():
    async def run():
        admission, executors = _admission()
        try:
            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER,
                VECTOR,
                lambda report: "done",
                on_outcome=lambda completion: None,
            )
            assert await handle.wait() == "done"
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.worker_idle
            assert snapshot.used.executor_slots == 0
            assert snapshot.used.database_connections == 1
            assert snapshot.used.outstanding_operations == 1
            assert not snapshot.db_ownership_complete
            assert snapshot.db_admissions_closed
            assert await admission.wait_for_db_ownership_resolution() is False
            with pytest.raises(ManagerResourceAdmissionClosedError):
                admission.submit_db(
                    ManagerResourceLane.OUTBOX,
                    VECTOR,
                    lambda report: None,
                    on_outcome=lambda completion: None,
                )
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


@pytest.mark.parametrize("report", [CLEAN, INVALIDATED, NO_OWNERSHIP])
def test_authoritative_clean_or_invalidated_report_releases_db_ownership(report):
    async def run():
        admission, executors = _admission()
        try:
            def operation(report_cleanup):
                report_cleanup(report)
                report_cleanup(report)  # identical duplicate before consumption
                return "detached"

            handle = admission.submit_db(
                ManagerResourceLane.OUTBOX,
                VECTOR,
                operation,
                on_outcome=lambda completion: None,
            )
            assert await handle.wait() == "detached"
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.db_ownership_complete
            assert snapshot.registry_complete
            assert snapshot.outcome_delivery_complete
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert not snapshot.db_admissions_closed
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_unresolved_report_closes_db_admission_across_every_lane():
    async def run():
        admission, executors = _admission()
        try:
            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER,
                VECTOR,
                lambda report_cleanup: (report_cleanup(UNRESOLVED), "done")[1],
                on_outcome=lambda completion: None,
            )
            assert await handle.wait() == "done"
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.used == ManagerResourceVector(0, 1, 1)
            assert snapshot.db_admissions_closed
            assert not snapshot.db_ownership_complete
            for lane in ManagerResourceLane:
                with pytest.raises(ManagerResourceAdmissionClosedError):
                    admission.submit_db(
                        lane,
                        VECTOR,
                        lambda report_cleanup: report_cleanup(CLEAN),
                        on_outcome=lambda completion: None,
                    )
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_late_translated_exception_preserves_outcome_and_clean_report():
    async def run():
        admission, executors = _admission()
        started = threading.Event()
        release = threading.Event()
        outcomes = []
        translated = LookupError("translated port failure")

        def operation(report_cleanup):
            started.set()
            assert release.wait(timeout=5)
            report_cleanup(CLEAN)
            raise translated

        try:
            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER,
                VECTOR,
                operation,
                on_outcome=outcomes.append,
            )
            await asyncio.wait_for(asyncio.to_thread(started.wait, 5), timeout=5)
            waiter = asyncio.create_task(handle.wait())
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert admission.snapshot().used == VECTOR
            release.set()
            with pytest.raises(LookupError) as raised:
                await handle.wait()
            assert raised.value is translated
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.db_ownership_complete
            assert snapshot.worker_idle
            assert snapshot.registry_complete
            assert len(outcomes) == 1
            assert outcomes[0].outcome.error is translated
        finally:
            release.set()
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_conflicting_duplicate_report_fails_closed_without_changing_outcome():
    async def run():
        admission, executors = _admission()
        try:
            handle = admission.submit_db(
                ManagerResourceLane.OUTBOX,
                VECTOR,
                lambda report_cleanup: (
                    report_cleanup(CLEAN),
                    report_cleanup(UNRESOLVED),
                    "preserved result",
                )[2],
                on_outcome=lambda completion: None,
            )
            assert await handle.wait() == "preserved result"
            snapshot = await admission.wait_for_workers_idle()
            assert not snapshot.db_ownership_complete
            assert snapshot.db_admissions_closed
            assert snapshot.used == ManagerResourceVector(0, 1, 1)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_foreign_operation_id_cannot_publish_through_another_report_slot():
    async def run():
        admission, executors = _admission()
        captured = []
        both_started = threading.Event()
        start_lock = threading.Lock()
        started_count = 0
        release = threading.Event()

        def mark_started():
            nonlocal started_count
            with start_lock:
                started_count += 1
                if started_count == 2:
                    both_started.set()

        def operation_one(report_cleanup):
            captured.append(report_cleanup)
            mark_started()
            assert both_started.wait(timeout=5)
            assert release.wait(timeout=5)
            return "one"

        def operation_two(report_cleanup):
            captured.append(report_cleanup)
            mark_started()
            assert both_started.wait(timeout=5)
            assert release.wait(timeout=5)
            return "two"

        try:
            handles = [
                admission.submit_db(
                    lane,
                    VECTOR,
                    operation,
                    on_outcome=lambda completion: None,
                )
                for lane, operation in (
                    (ManagerResourceLane.SCHEDULER, operation_one),
                    (ManagerResourceLane.OUTBOX, operation_two),
                )
            ]
            assert await asyncio.wait_for(asyncio.to_thread(both_started.wait, 5), timeout=5)
            ids = [item.operation_id for item in admission.snapshot().unresolved_operations]
            assert len(ids) == 2
            assert not admission._publish_cleanup_report_for_operation(
                ids[1], captured[0], CLEAN
            )
            release.set()
            assert await asyncio.gather(*(handle.wait() for handle in handles)) == [
                "one",
                "two",
            ]
            snapshot = await admission.wait_for_workers_idle()
            assert not snapshot.db_ownership_complete
            assert snapshot.db_admissions_closed
            assert snapshot.used.database_connections == 2
        finally:
            release.set()
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_cleanup_fault_and_missing_evidence_fail_closed_and_preserve_exception():
    async def run():
        admission, executors = _admission()
        cleanup_fault = OSError("session close failed")
        try:
            with pytest.raises(ValueError):
                UowCleanupReport(
                    CleanupDisposition.CLEAN,
                    frozenset({CleanupEvidence.SESSION_CLOSED}),
                )

            def operation(report_cleanup):
                report_cleanup(UNRESOLVED)
                raise cleanup_fault

            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER,
                VECTOR,
                operation,
                on_outcome=lambda completion: None,
            )
            with pytest.raises(OSError) as raised:
                await handle.wait()
            assert raised.value is cleanup_fault
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.db_admissions_closed
            assert snapshot.used == ManagerResourceVector(0, 1, 1)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_failed_outcome_callback_retains_completion_without_falsely_retaining_clean_db():
    async def run():
        admission, executors = _admission()
        failure = RuntimeError("handoff failed")

        def reject(completion):
            raise failure

        try:
            handle = admission.submit_db(
                ManagerResourceLane.SCHEDULER,
                VECTOR,
                lambda report_cleanup: (report_cleanup(CLEAN), "value")[1],
                on_outcome=reject,
            )
            assert await handle.wait() == "value"
            snapshot = await admission.wait_for_workers_idle()
            assert snapshot.db_ownership_complete
            assert snapshot.worker_idle
            assert not snapshot.registry_complete
            assert not snapshot.outcome_delivery_complete
            assert snapshot.used == ManagerResourceVector(0, 0, 1)
            completions = admission.unresolved_outcome_completions()
            assert len(completions) == 1
            assert completions[0].outcome.value == "value"
            assert snapshot.unresolved_outcome_deliveries[0].operation_id == completions[0].operation.operation_id
        finally:
            await _shutdown(admission, executors)

    asyncio.run(run())


def test_owner_reconciliation_refusal_fails_closed_after_worker_and_executor_cleanup():
    async def run():
        admission, executors = _admission()

        async def passive(context: ManagerGroupContext):
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(runners={group: passive for group in ManagerGroup})

        async def drain_owner():
            admission.submit_db(
                ManagerResourceLane.OUTBOX,
                VECTOR,
                lambda report_cleanup: (report_cleanup(CLEAN), None)[1],
                on_outcome=lambda completion: None,
            )

        lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=admission,
            outcome_owner_drain=drain_owner,
        )
        handle = admission.submit_db(
            ManagerResourceLane.SCHEDULER,
            VECTOR,
            lambda report_cleanup: (report_cleanup(UNRESOLVED), "done")[1],
            on_outcome=lambda completion: None,
        )
        assert await handle.wait() == "done"
        manager_task = asyncio.create_task(lifecycle.run())
        lifecycle.request_stop()
        try:
            with pytest.raises(ManagerResourceOwnershipError) as raised:
                await manager_task
            assert raised.value.unresolved_operation_ids
            snapshot = admission.snapshot()
            assert snapshot.worker_idle
            assert not snapshot.db_ownership_complete
            assert snapshot.used.database_connections == 1
            assert all(executor.snapshot().lifecycle.value == "closed" for executor in executors.values())
            assert not lifecycle.cleanup_complete
        finally:
            if not manager_task.done():
                lifecycle.request_stop()
                await manager_task

    asyncio.run(run())
