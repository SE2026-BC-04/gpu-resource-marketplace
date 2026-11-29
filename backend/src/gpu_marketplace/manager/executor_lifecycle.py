"""Compose Supervisor runner drain with bounded executor shutdown.

This composition owns lifecycle ordering only. It stops claims through the
Supervisor, lets its runners finish before closing executor admission, and
waits for accepted synchronous workers to actually complete. It makes no
claim about transaction rollback, commit outcome, or durable reconciliation.
"""

from __future__ import annotations

import asyncio
import logging

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.supervisor import ManagerSupervisor

logger = logging.getLogger(__name__)


class ExecutorWorkerFailuresError(RuntimeError):
    """Raised when late executor worker failures would otherwise look clean."""

    def __init__(self, failed_operations: int) -> None:
        self.failed_operations = failed_operations
        super().__init__(
            f"{failed_operations} executor operation(s) failed during lifecycle drain"
        )


class SupervisorExecutorLifecycle:
    """One-shot ownership composition for an injected Supervisor and executor.

    The Supervisor remains responsible for cooperative runner shutdown and
    its observation outcome. The executor remains responsible for ownership
    of accepted synchronous workers. This class closes executor admission
    only after ``ManagerSupervisor.run()`` has returned or raised, which means
    its runners have completed their required work.
    """

    def __init__(
        self,
        supervisor: ManagerSupervisor,
        executor: BoundedExecutor,
    ) -> None:
        self._supervisor = supervisor
        self._executor = executor
        self._run_started = False
        self._executor_cleanup_started = False
        self._cleanup_complete = False
        self._worker_failures = 0

    @property
    def cleanup_complete(self) -> bool:
        """True only after no runner or accepted executor worker remains."""
        return self._cleanup_complete

    @property
    def executor_cleanup_started(self) -> bool:
        """Whether executor admission has been closed after runner drain."""
        return self._executor_cleanup_started

    @property
    def worker_failures(self) -> int:
        """Count of executor failures that occurred after runner drain."""
        return self._worker_failures

    def request_stop(self) -> None:
        """Close the Supervisor claim gate immediately; runners drain in place."""
        self._supervisor.stop_event.set()

    async def run(self) -> None:
        """Run the Supervisor, then drain executor workers without losing errors.

        Cancellation is preserved as the caller-visible result, but it cannot
        cancel the Supervisor-owned runner drain or the executor's tracked
        shutdown. Repeated cancellation during executor cleanup is deferred
        until every accepted worker is complete.
        """
        if self._run_started:
            raise RuntimeError("SupervisorExecutorLifecycle.run() is one-shot")
        self._run_started = True

        primary_error: BaseException | None = None
        primary_traceback = None

        try:
            await self._supervisor.run()
        except BaseException as error:
            primary_error = error
            primary_traceback = error.__traceback__

        try:
            # ManagerSupervisor.run() owns runner drain on normal stop,
            # fatal failure, observation timeout, and caller cancellation.
            # If its public completion contract ever changes, do not close
            # admission while a runner may still need to settle work.
            if self._supervisor.active_task_count:
                raise RuntimeError(
                    "Supervisor returned while runner tasks are still active; "
                    "executor admission remains open"
                )

            # Failures already visible when all runners have stopped belong to
            # their normal awaited/recovery path. Only a worker that fails
            # after runner drain is a late outcome that no runner can report.
            failed_at_runner_drain = self._executor.snapshot().failed
            self._executor.close_admission()
            self._executor_cleanup_started = True

            while True:
                try:
                    await self._executor.shutdown()
                    break
                except asyncio.CancelledError as cancellation:
                    if primary_error is None:
                        primary_error = cancellation
                        primary_traceback = cancellation.__traceback__
                    else:
                        primary_error.add_note(
                            "Additional caller cancellation arrived during executor cleanup."
                        )

            snapshot = self._executor.snapshot()
            self._worker_failures = max(
                0, snapshot.failed - failed_at_runner_drain
            )
            if self._worker_failures:
                logger.error(
                    "manager_executor_lifecycle_worker_failures",
                    extra={"failed_operation_count": self._worker_failures},
                )
                if primary_error is None:
                    primary_error = ExecutorWorkerFailuresError(self._worker_failures)
                    primary_traceback = primary_error.__traceback__
                else:
                    primary_error.add_note(
                        f"Executor drain observed {self._worker_failures} worker failure(s)."
                    )

            if (
                snapshot.lifecycle is not ExecutorLifecycle.CLOSED
                or snapshot.in_flight != 0
                or self._supervisor.active_task_count != 0
            ):
                raise RuntimeError(
                    "Lifecycle cleanup returned before runner and worker ownership ended"
                )
            self._cleanup_complete = True
        except BaseException as cleanup_error:
            if primary_error is None:
                primary_error = cleanup_error
                primary_traceback = cleanup_error.__traceback__
            else:
                primary_error.add_note(
                    "Executor lifecycle cleanup also raised "
                    f"{type(cleanup_error).__name__}."
                )

        if primary_error is not None:
            raise primary_error.with_traceback(primary_traceback)
