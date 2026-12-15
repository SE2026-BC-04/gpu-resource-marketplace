"""Deterministic R11-F08 regression through the owned Manager UoW boundary."""

import asyncio
import threading

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import SchedulerResourceAdapter
from gpu_marketplace.manager.resource_admission import ManagerResourceVector
from gpu_marketplace.manager.scheduler import SchedulerUowRetryExhausted
from gpu_marketplace.manager.scheduler_runtime import create_scheduler_group_runner
from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerSupervisor
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_manager_resource_admission import _admission, _budget


def _report_clean(report_sink) -> None:
    report_sink(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )


def test_r11_f08_recovers_original_attempt_after_transient_scheduler_uow() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        scheduler_uow_entered = threading.Event()
        release_database_fault = threading.Event()
        typed_failure_emitted = threading.Event()
        database_recovered = asyncio.Event()
        scheduler_recovered = asyncio.Event()
        callback_persisted = asyncio.Event()
        inbox_started = asyncio.Event()
        outbox_started = asyncio.Event()
        finalized = asyncio.Event()
        retry_release = asyncio.Event()
        retry_waiting = asyncio.Event()
        interval_waits: list[float] = []
        scheduler_calls = 0

        state = {
            "job_id": "job-original",
            "attempt_id": "attempt-original",
            "job": "RUNNING",
            "attempt_count": 1,
            "allocation": "ACTIVE",
            "outbox": "ACKED",
            "inbox": "ABSENT",
            "signed_results": 0,
            "reputation_contributions": 0,
            "allocation_releases": 0,
        }

        general_executor = BoundedExecutor(max_workers=2, max_pending=2)
        deadline_executor = BoundedExecutor(max_workers=1, max_pending=1)
        admission = _admission(
            _budget(capacity=ManagerResourceVector(5, 5, 5)),
            general_executor,
            deadline_executor,
        )
        adapter = SchedulerResourceAdapter(admission, lambda _completion: None)

        def scheduler_uow(report_sink) -> str:
            nonlocal scheduler_calls
            scheduler_calls += 1
            try:
                if scheduler_calls == 1:
                    scheduler_uow_entered.set()
                    assert release_database_fault.wait(3)
                    typed_failure_emitted.set()
                    raise DependencyUnavailable(sqlstate="08006")
                assert database_recovered.is_set()
                return "authoritative-discovery-complete"
            finally:
                _report_clean(report_sink)

        async def scheduler_cycle() -> bool:
            try:
                result = await adapter.observe_uow(
                    lambda: adapter.submit(scheduler_uow),
                    repeatable=True,
                    operation_kind="listing-discovery",
                )
            except SchedulerUowRetryExhausted:
                return False
            assert result == "authoritative-discovery-complete"
            scheduler_recovered.set()
            return True

        async def wait_for_interval(
            runner_stop_event: asyncio.Event, interval_seconds: float
        ) -> bool:
            interval_waits.append(interval_seconds)
            if len(interval_waits) == 1:
                retry_waiting.set()
                retry_waiter = asyncio.create_task(retry_release.wait())
                stop_waiter = asyncio.create_task(runner_stop_event.wait())
                done, pending = await asyncio.wait(
                    {retry_waiter, stop_waiter},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                return stop_waiter in done or runner_stop_event.is_set()
            await runner_stop_event.wait()
            return True

        base_scheduler_runner = create_scheduler_group_runner(
            cycle=scheduler_cycle,
            initial_scan_immediately=True,
            is_transient_failure=lambda _error: False,
            scan_interval_seconds=7.5,
            wait_for_interval=wait_for_interval,
        )

        async def scheduler_runner(context) -> None:
            adapter.configure_recovery(
                stop_event=context.stop_event,
                claims_allowed=lambda: context.claims_allowed,
                wait_for_interval=wait_for_interval,
                scan_interval_seconds=7.5,
            )
            try:
                await base_scheduler_runner(context)
            finally:
                adapter.clear_recovery()

        async def outbox_runner(context) -> None:
            outbox_started.set()
            await context.stop_event.wait()

        async def inbox_runner(context) -> None:
            inbox_started.set()
            callback_waiter = asyncio.create_task(callback_persisted.wait())
            stop_waiter = asyncio.create_task(context.stop_event.wait())
            done, pending = await asyncio.wait(
                {callback_waiter, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            if callback_waiter in done and context.claims_allowed:
                assert state["inbox"] == "PENDING"
                assert state["job_id"] == "job-original"
                assert state["attempt_id"] == "attempt-original"
                state["inbox"] = "ACCEPTED"
                state["job"] = "COMPLETED"
                state["allocation"] = "RELEASED"
                state["allocation_releases"] += 1
                state["signed_results"] += 1
                state["reputation_contributions"] += 1
                finalized.set()

            await context.stop_event.wait()

        manager = ManagerSupervisor(
            runners={
                ManagerGroup.SCHEDULING_ALLOCATION: scheduler_runner,
                ManagerGroup.OUTBOX_DISPATCH_RETRY: outbox_runner,
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: inbox_runner,
            },
            stop_event=stop_event,
        )
        manager_task = asyncio.create_task(manager.run())

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    asyncio.to_thread(scheduler_uow_entered.wait, 2),
                    inbox_started.wait(),
                    outbox_started.wait(),
                ),
                timeout=3,
            )
            release_database_fault.set()
            assert await asyncio.wait_for(
                asyncio.to_thread(typed_failure_emitted.wait, 2), timeout=3
            )

            # The simulator callback becomes durable after PostgreSQL returns.
            database_recovered.set()
            state["inbox"] = "PENDING"
            callback_persisted.set()
            await asyncio.wait_for(retry_waiting.wait(), timeout=2)
            retry_release.set()

            await asyncio.wait_for(finalized.wait(), timeout=3)
            await asyncio.wait_for(scheduler_recovered.wait(), timeout=3)
            assert state == {
                "job_id": "job-original",
                "attempt_id": "attempt-original",
                "job": "COMPLETED",
                "attempt_count": 1,
                "allocation": "RELEASED",
                "outbox": "ACKED",
                "inbox": "ACCEPTED",
                "signed_results": 1,
                "reputation_contributions": 1,
                "allocation_releases": 1,
            }
            assert scheduler_calls == 2
            assert interval_waits == [7.5, 7.5]
            assert manager.snapshot()[ManagerGroup.SCHEDULING_ALLOCATION].progress_count == 1
            stop_event.set()
            await asyncio.wait_for(manager_task, timeout=3)
            assert manager.cleanup_complete
        finally:
            release_database_fault.set()
            retry_release.set()
            if not manager_task.done():
                stop_event.set()
                await asyncio.gather(manager_task, return_exceptions=True)
            adapter.clear_recovery()
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                await executor.shutdown()

    asyncio.run(scenario())
