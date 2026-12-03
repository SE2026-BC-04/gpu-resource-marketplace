"""Compose Supervisor runner drain with bounded executor shutdown.

This composition owns lifecycle ordering only. It stops claims through the
Supervisor, lets its runners finish before closing executor admission, and
waits for accepted synchronous workers to actually complete. It makes no
claim about transaction rollback, commit outcome, or durable reconciliation.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    ExecutorLifecycle,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionState,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
)
from gpu_marketplace.manager.supervisor import ManagerSupervisor

logger = logging.getLogger(__name__)


class ExecutorWorkerFailuresError(RuntimeError):
    """Raised when executor worker failures remain unobserved at shutdown."""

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
    its runners have completed their required work. When shared resource
    admission is injected, an optional late-outcome owner drain runs while
    that admission can still accept reconciliation UoWs. Admission then closes
    and drains before every owned executor shuts down. Callers must also check
    the final typed DB-ownership and outcome-delivery barriers before disposing
    the database engine. An outcome owner must
    await or cancel and join every child task before returning or raising; it
    must not leave detached work that can touch the engine after this lifecycle
    returns. A failing owner should raise ManagerResourceOutcomeDeliveryError
    with its unresolved records; this lifecycle still waits for accepted
    workers and closes all owned pools before surfacing that error.
    """

    def __init__(
        self,
        supervisor: ManagerSupervisor,
        executor: BoundedExecutor | None = None,
        *,
        resource_admission: ManagerResourceAdmission | None = None,
        outcome_owner_drain: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        if outcome_owner_drain is not None and resource_admission is None:
            raise ValueError("outcome_owner_drain requires resource_admission")
        if resource_admission is None:
            if executor is None:
                raise TypeError("executor is required without resource_admission")
            managed_executors = (executor,)
        else:
            managed_executors = resource_admission.executors
            if executor is not None and executor not in managed_executors:
                raise ValueError(
                    "executor must be owned by the injected resource_admission"
                )
        self._supervisor = supervisor
        self._executor = executor
        self._executors = managed_executors
        self._resource_admission = resource_admission
        self._outcome_owner_drain = outcome_owner_drain
        self._run_started = False
        self._executor_cleanup_started = False
        self._cleanup_complete = False
        self._worker_failures = 0

    @property
    def cleanup_complete(self) -> bool:
        """True after accepted workers and authoritative DB ownership end.

        Outcome delivery remains a separate admission-snapshot status; this
        property alone does not authorize engine disposal.
        """
        return self._cleanup_complete

    @property
    def executor_cleanup_started(self) -> bool:
        """Whether executor admission has been closed after runner drain."""
        return self._executor_cleanup_started

    @property
    def worker_failures(self) -> int:
        """Count of failures no operation waiter acknowledged before shutdown."""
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
        owner_drain_error: BaseException | None = None

        async def await_owned(
            awaitable: Awaitable[object], phase: str
        ) -> object:
            """Finish one owned cleanup barrier despite caller cancellation."""
            nonlocal primary_error, primary_traceback
            owned = asyncio.ensure_future(awaitable)
            while True:
                try:
                    return await asyncio.shield(owned)
                except asyncio.CancelledError as cancellation:
                    # A child that cancelled itself is a cleanup outcome. A
                    # cancellation delivered to this lifecycle task is only
                    # an observation request; keep awaiting the owned child.
                    if owned.cancelled():
                        raise
                    if primary_error is None:
                        primary_error = cancellation
                        primary_traceback = cancellation.__traceback__
                    else:
                        primary_error.add_note(
                            f"Additional caller cancellation arrived during {phase}."
                        )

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

            if self._resource_admission is not None:
                # Let already accepted UoWs finish while admission remains
                # open. Their synchronous callbacks may enqueue late typed
                # outcomes, so the consumer queue cannot be considered
                # drained before this barrier.
                await await_owned(
                    self._resource_admission.wait_for_idle(),
                    "initial shared resource idle barrier",
                )
                await await_owned(
                    self._resource_admission.wait_for_db_ownership_resolution(),
                    "initial DB ownership barrier",
                )
                await await_owned(
                    self._resource_admission.wait_for_outcome_delivery(),
                    "initial outcome delivery barrier",
                )
                await await_owned(
                    self._resource_admission.wait_for_registry_settlement(),
                    "initial operation registry barrier",
                )

            if self._outcome_owner_drain is not None:
                # Reconciliation UoWs submitted by the owner may themselves
                # produce late outcomes. Repeat the owner drain after those
                # UoWs and callbacks settle until a pass submits no new work.
                # The hook must drain its queue and stop its producers before
                # returning. A failure is retained as an unresolved outcome;
                # accepted workers and owned pools still drain before return.
                while True:
                    accepted_before = (
                        self._resource_admission.snapshot().accepted_operations
                    )
                    try:
                        await await_owned(
                            self._outcome_owner_drain(), "outcome owner drain"
                        )
                    except BaseException as error:
                        owner_drain_error = error
                        break
                    await await_owned(
                        self._resource_admission.wait_for_idle(),
                        "reconciliation shared resource idle barrier",
                    )
                    await await_owned(
                        self._resource_admission.wait_for_db_ownership_resolution(),
                        "reconciliation DB ownership barrier",
                    )
                    await await_owned(
                        self._resource_admission.wait_for_outcome_delivery(),
                        "reconciliation outcome delivery barrier",
                    )
                    await await_owned(
                        self._resource_admission.wait_for_registry_settlement(),
                        "reconciliation operation registry barrier",
                    )
                    accepted_after = (
                        self._resource_admission.snapshot().accepted_operations
                    )
                    if accepted_after == accepted_before:
                        break

            if self._resource_admission is not None:
                self._resource_admission.close_admission()
            for executor in self._executors:
                executor.close_admission()
            self._executor_cleanup_started = True

            if self._resource_admission is not None:
                while True:
                    try:
                        await self._resource_admission.drain()
                        break
                    except asyncio.CancelledError as cancellation:
                        if primary_error is None:
                            primary_error = cancellation
                            primary_traceback = cancellation.__traceback__
                        else:
                            primary_error.add_note(
                                "Additional caller cancellation arrived during "
                                "shared resource admission drain."
                            )

            for executor in self._executors:
                while True:
                    try:
                        await executor.shutdown()
                        break
                    except asyncio.CancelledError as cancellation:
                        if primary_error is None:
                            primary_error = cancellation
                            primary_traceback = cancellation.__traceback__
                        else:
                            primary_error.add_note(
                                "Additional caller cancellation arrived during executor cleanup."
                            )

            snapshots = tuple(executor.snapshot() for executor in self._executors)
            self._worker_failures = sum(
                snapshot.unobserved_failures for snapshot in snapshots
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

            if any(
                snapshot.lifecycle is not ExecutorLifecycle.CLOSED
                or snapshot.in_flight != 0
                for snapshot in snapshots
            ) or self._supervisor.active_task_count != 0:
                raise RuntimeError(
                    "Lifecycle cleanup returned before runner and worker ownership ended"
                )
            if self._resource_admission is not None:
                resource_snapshot = self._resource_admission.snapshot()
                if (
                    resource_snapshot.lifecycle
                    not in {
                        ManagerResourceAdmissionState.DRAINED,
                        ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OUTCOMES,
                        ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OWNERSHIP,
                    }
                    or not resource_snapshot.worker_idle
                ):
                    raise RuntimeError(
                        "Lifecycle cleanup returned before accepted workers ended"
                    )
            else:
                resource_snapshot = None

            if resource_snapshot is not None and not resource_snapshot.db_ownership_complete:
                ownership_error = ManagerResourceOwnershipError(
                    resource_snapshot.unresolved_db_ownership
                )
                if primary_error is None:
                    primary_error = ownership_error
                    primary_traceback = ownership_error.__traceback__
                else:
                    setattr(primary_error, "resource_ownership_error", ownership_error)
                    primary_error.add_note(
                        "DB ownership remains unresolved after worker cleanup; "
                        "inspect resource_ownership_error before any engine disposal."
                    )

            if (
                owner_drain_error is not None
                or (
                    resource_snapshot is not None
                    and not resource_snapshot.outcome_delivery_complete
                )
            ):
                unresolved_completions = (
                    resource_snapshot.unresolved_outcome_deliveries
                    if resource_snapshot is not None
                    else ()
                )
                owner_error_completions = getattr(
                    owner_drain_error, "unresolved_completions", ()
                )
                owner_error_operations = getattr(
                    owner_drain_error, "unresolved_operations", ()
                )
                owner_error_operations = (
                    *owner_error_operations,
                    *(completion.operation for completion in owner_error_completions),
                )
                provider_completions = (
                    self._resource_admission.unresolved_outcome_completions()
                    if self._resource_admission is not None
                    else ()
                )
                unique_operations = {
                    operation.operation_id: operation
                    for operation in (
                        *unresolved_completions,
                        *owner_error_operations,
                    )
                }
                unique_completions = {
                    completion.operation.operation_id: completion
                    for completion in (
                        *provider_completions,
                        *owner_error_completions,
                    )
                }
                owner_identities = getattr(
                    owner_drain_error, "unresolved_owner_identities", ()
                )
                error = ManagerResourceOutcomeDeliveryError(
                    tuple(unique_operations[key] for key in sorted(unique_operations)),
                    unresolved_completions=tuple(
                        unique_completions[key] for key in sorted(unique_completions)
                    ),
                    unresolved_owner_identities=tuple(owner_identities),
                    owner_drain_error=owner_drain_error,
                )
                if primary_error is None:
                    primary_error = error
                    primary_traceback = error.__traceback__
                else:
                    # Preserve an earlier supervisor failure or caller
                    # cancellation while attaching structured delivery evidence.
                    setattr(primary_error, "outcome_delivery_error", error)
                    primary_error.add_note(
                        "Late outcome delivery also failed after worker cleanup; "
                        "inspect outcome_delivery_error for unresolved identities."
                    )
            self._cleanup_complete = (
                resource_snapshot is None
                or (
                    resource_snapshot.worker_idle
                    and resource_snapshot.db_ownership_complete
                )
            )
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
