"""Deterministic R11-F08 reproduction at the Manager supervision boundary.

Barriers force a scheduler UoW to overlap a typed PostgreSQL outage. The
callback is delivered only after database recovery, so this does not depend on
a probabilistic Compose restart window.
"""

import asyncio

import pytest

from gpu_marketplace.manager.scheduler_runtime import create_scheduler_group_runner
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerSupervisor,
    ManagerSupervisorError,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable


def test_r11_f08_transient_scheduler_uow_does_not_strand_original_attempt() -> None:
    async def scenario() -> None:
        stop_event = asyncio.Event()
        scheduler_uow_entered = asyncio.Event()
        release_database_fault = asyncio.Event()
        typed_failure_emitted = asyncio.Event()
        database_recovered = asyncio.Event()
        callback_persisted = asyncio.Event()
        inbox_started = asyncio.Event()
        outbox_started = asyncio.Event()
        finalized = asyncio.Event()
        retry_release = asyncio.Event()
        interval_waits = 0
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

        async def scheduler_cycle() -> None:
            nonlocal scheduler_calls
            scheduler_calls += 1
            if scheduler_calls == 1:
                scheduler_uow_entered.set()
                await release_database_fault.wait()
                # DependencyUnavailable guarantees this UoW did not COMMIT.
                typed_failure_emitted.set()
                raise DependencyUnavailable(sqlstate="08006")

            assert database_recovered.is_set()
            return None

        async def wait_for_interval(
            runner_stop_event: asyncio.Event, _interval_seconds: float
        ) -> bool:
            nonlocal interval_waits
            interval_waits += 1
            signal = retry_release if interval_waits == 1 else runner_stop_event
            signal_waiter = asyncio.create_task(signal.wait())
            stop_waiter = asyncio.create_task(runner_stop_event.wait())
            done, pending = await asyncio.wait(
                {signal_waiter, stop_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            return stop_waiter in done or runner_stop_event.is_set()

        scheduler_runner = create_scheduler_group_runner(
            cycle=scheduler_cycle,
            initial_scan_immediately=True,
            is_transient_failure=lambda error: type(error) is DependencyUnavailable,
            wait_for_interval=wait_for_interval,
        )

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

        async def simulator_callback() -> None:
            await database_recovered.wait()
            # The external callback is durably accepted after PostgreSQL returns.
            state["inbox"] = "PENDING"
            callback_persisted.set()

        callback_task = asyncio.create_task(simulator_callback())
        manager = ManagerSupervisor(
            runners={
                ManagerGroup.SCHEDULING_ALLOCATION: scheduler_runner,
                ManagerGroup.OUTBOX_DISPATCH_RETRY: outbox_runner,
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: inbox_runner,
            },
            stop_event=stop_event,
        )
        manager_task = asyncio.create_task(manager.run())
        finalization_waiter = None

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    scheduler_uow_entered.wait(),
                    inbox_started.wait(),
                    outbox_started.wait(),
                ),
                timeout=2,
            )
            release_database_fault.set()
            await asyncio.wait_for(typed_failure_emitted.wait(), timeout=2)

            # Recover PostgreSQL and deliver the callback after the UoW failure.
            database_recovered.set()
            await asyncio.wait_for(callback_persisted.wait(), timeout=2)
            retry_release.set()

            finalization_waiter = asyncio.create_task(finalized.wait())
            done, _ = await asyncio.wait(
                {manager_task, finalization_waiter},
                timeout=2,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if manager_task in done and not finalized.is_set():
                error = manager_task.exception()
                if isinstance(error, ManagerSupervisorError):
                    assert error.group is ManagerGroup.SCHEDULING_ALLOCATION
                    assert error.cause_type == "DependencyUnavailable"
                    pytest.fail(
                        "R11-F08 reproduced: the typed transient scheduler failure "
                        "stopped peer groups before the recovered callback could be "
                        f"finalized; durable state={state}",
                        pytrace=False,
                    )
                pytest.fail(
                    f"Manager exited before the original Attempt was finalized: {error!r}",
                    pytrace=False,
                )

            assert finalization_waiter in done, (
                "Manager neither failed closed nor finalized the recovered callback"
            )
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
        finally:
            database_recovered.set()
            if not callback_task.done():
                await asyncio.wait_for(callback_task, timeout=2)
            if not manager_task.done():
                stop_event.set()
                try:
                    await asyncio.wait_for(manager_task, timeout=2)
                except ManagerSupervisorError:
                    pass
            if finalization_waiter is not None and not finalization_waiter.done():
                finalization_waiter.cancel()
                await asyncio.gather(finalization_waiter, return_exceptions=True)

        assert manager.cleanup_complete

    asyncio.run(scenario())
