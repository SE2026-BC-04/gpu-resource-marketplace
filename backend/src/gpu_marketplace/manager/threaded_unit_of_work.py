"""One Manager DB admission per unit of work, for synchronous multi-UoW callers.

Some synchronous operations run several units of work with external I/O between them: the Dispute resolver (read,
protected verdict, write) and the Faucet finish sweep (discovery, claim read, finish, readback). Wrapping such an
operation in one ``submit_phase3_db`` would put several UoWs behind one one-shot cleanup report and hold a database
reservation across IPC or chain I/O.

``ManagerThreadedUnitOfWork`` offers the ``read``/``write`` shape of ``PostgresUnitOfWork``. Each call hops to the
Manager event loop, is admitted on the configured Phase 3 lane with its own report sink, runs on that lane's executor
and blocks the calling thread until the owner has settled it. Nothing is reserved between two calls.

* The caller runs on a thread that is neither the event loop nor a lane executor (``asyncio.to_thread``). The loop must
  keep running while that thread is blocked.
* A refused admission (closed, lane busy, executor closed) is ``DependencyUnavailable``: the work did not run.
* Unresolved ownership or outcome delivery raises the Manager error instead of the result, so it is never retried as a
  rolled-back write.
* Cancelling the awaiting task does not stop the thread. After the owner closes admission, its next call is refused.
* No timeout is set here: every value is ``PENDING_PARAMS`` and belongs to the composition.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future

from gpu_marketplace.manager.bounded_executor import BoundedExecutorError
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmissionError,
    ManagerResourceCompletion,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable, PostgresUnitOfWork


class ManagerThreadedUnitOfWork:
    """Built by ``ManagerOwnedResources.create_threaded_unit_of_work`` on the Manager event loop."""

    def __init__(
        self,
        *,
        owner,
        unit_of_work: PostgresUnitOfWork,
        group: Phase3ManagerGroup,
        resource_vector: ManagerResourceVector,
        owner_identity: str | tuple[str, str],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._owner = owner
        self._unit_of_work = unit_of_work
        self._group = group
        self._resource_vector = resource_vector
        self._owner_identity = owner_identity
        self._loop = loop

    def read(self, work, *, report=None, budget_ms: int | None = None):
        return self._run(self._unit_of_work.read, work, report, budget_ms)

    def write(self, work, *, report=None, budget_ms: int | None = None):
        return self._run(self._unit_of_work.write, work, report, budget_ms)

    def _run(self, call: Callable, work, report, budget_ms: int | None):
        if report is not None:
            raise ValueError("the operation-bound cleanup report cannot be replaced")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError("a threaded unit of work cannot block an event loop thread")
        options = {} if budget_ms is None else {"budget_ms": budget_ms}

        def operation(report_sink):
            return call(work, report=report_sink, **options)

        done: Future = Future()
        self._loop.call_soon_threadsafe(self._submit, operation, done)
        return done.result()

    def _submit(self, operation: Callable, done: Future) -> None:
        def settle(completion: ManagerResourceCompletion) -> None:
            try:
                done.set_result(self._conclude(completion))
            except BaseException as error:  # noqa: BLE001 - handed to the blocked thread
                done.set_exception(error)

        def observed(completion: ManagerResourceCompletion) -> None:
            # The owner records a failed delivery and releases the operation after this callback returns.
            self._loop.call_soon(settle, completion)

        try:
            self._owner.submit_phase3_db(
                self._group,
                self._resource_vector,
                operation,
                owner_identity=self._owner_identity,
                on_observed=observed,
            )
        except (ManagerResourceAdmissionError, BoundedExecutorError):
            done.set_exception(DependencyUnavailable())
        except BaseException as error:  # noqa: BLE001 - never leave the thread blocked
            done.set_exception(error)

    def _conclude(self, completion: ManagerResourceCompletion):
        operation_id = completion.operation.operation_id
        admission = self._owner._admission
        unresolved_ownership = tuple(
            item
            for item in admission.snapshot().unresolved_db_ownership
            if item.operation.operation_id == operation_id
        )
        if unresolved_ownership:
            raise ManagerResourceOwnershipError(unresolved_ownership)
        unresolved_delivery = tuple(
            item
            for item in admission.unresolved_outcome_completions()
            if item.operation.operation_id == operation_id
        )
        if unresolved_delivery:
            raise ManagerResourceOutcomeDeliveryError(unresolved_completions=unresolved_delivery)
        if completion.outcome.error is not None:
            raise completion.outcome.error
        return completion.outcome.value
