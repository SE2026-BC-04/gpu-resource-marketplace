"""One Manager DB admission per unit of work, for synchronous multi-UoW callers.

Some synchronous operations run several units of work with external I/O between them: the Dispute resolver (read,
protected verdict, write) and the Faucet finish sweep (discovery, claim read, finish, readback). Wrapping such an
operation in one ``submit_phase3_db`` would put several UoWs behind one one-shot cleanup report and hold a database
reservation across IPC or chain I/O.

``ManagerThreadedUnitOfWork`` offers the ``read``/``write`` shape of ``PostgresUnitOfWork``. Each call hops to the
Manager event loop, is admitted on the configured Phase 3 lane with its own report sink, runs on that lane's executor
and blocks the calling thread until the owner has settled it. Nothing is reserved between two calls.
Admission does not change the database login: the unit of work keeps its own identity, ``gpm_manager_app``, or
``gpm_relay_app`` on the ``RELAYER`` lane.

The logical operation around those calls is owned by ``ManagerOwnedResources.run_threaded_operation(key, body)``:

* A unit of work runs only on the thread of such an operation. It is refused on the event loop thread, on any
  ``BoundedExecutor`` worker (a nested admission, on the same or another lane) and on a thread of no operation.
* One operation per ``key`` at a time; drain waits for every running one, including the time between two units of
  work.
* Cancelling the awaiting task refuses every later unit of work, keeps the key and the caller until the thread ends and
  then raises the cancellation. A unit of work already accepted runs to its end. Before an external send the body calls
  ``operation.raise_if_cancelled()``.
* A cancelled caller gets ``CancelledError`` only, never what an accepted write returned or raised: that write may have
  committed or ended unknown, so the caller reads back authoritatively before any new write.
* An operation ends when its thread returns. A context copied from it starts nothing afterwards (``closed``).

What a caller may conclude:

* ``ManagerUnitOfWorkNotRun`` (a ``DependencyUnavailable`` without SQLSTATE): the step did not run. ``reason`` is
  ``busy``, ``closed``, ``cancelled`` or ``overlap``. Leave it to the next eligible scan; do not loop on it.
* ``ManagerUnitOfWorkUnresolved``: the unit of work ran, or may have run, and its ownership or outcome delivery is not
  settled. It is neither a refusal nor a rollback. Read back authoritatively before any new write. ``outcome`` and
  ``error`` carry what the unit of work returned or raised.
* Anything else is what the unit of work itself returned or raised. That includes ``CommitUnknown``, also after an
  ``INVALIDATED`` cleanup, which the owner accepts as ended: the COMMIT stays unknown and is reconciled by a new read.

A ``report`` given by the caller observes the cleanup report after the owner's sink, which it cannot replace. No
timeout and no retry is set here: every value is ``PENDING_PARAMS`` and belongs to the composition.
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Callable, Hashable
from concurrent.futures import Future

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutorError,
    ExecutorCapacityError,
    on_bounded_executor_thread,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmissionError,
    ManagerResourceCapacityError,
    ManagerResourceCompletion,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable, PostgresUnitOfWork


class ManagerUnitOfWorkNotRun(DependencyUnavailable):
    """The step was refused before anything was accepted."""

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason


class ManagerUnitOfWorkUnresolved(Exception):
    """An accepted unit of work whose ownership or outcome delivery is not settled.

    Deliberately neither a ``DependencyUnavailable`` nor a ``ManagerResourceAdmissionError``: both mean "refused".
    The Manager error is the ``__cause__``.
    """

    def __init__(self, *, outcome: object, error: BaseException | None) -> None:
        super().__init__("the unit of work outcome is unresolved; read back before any new write")
        self.outcome = outcome
        self.error = error


class ManagerThreadedOperation:
    """One logical operation: what its thread may still do."""

    __slots__ = ("_cancelled", "_ended")

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._ended = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        self._cancelled.set()

    def end(self) -> None:
        """Called by the owner when the operation's thread returns."""
        self._ended.set()

    def raise_if_cancelled(self) -> None:
        """Refuse the next step of a cancelled operation, or of one whose thread has already returned."""
        if self.cancelled:
            raise ManagerUnitOfWorkNotRun("cancelled")
        if self._ended.is_set():
            raise ManagerUnitOfWorkNotRun("closed")


_CURRENT: contextvars.ContextVar[ManagerThreadedOperation | None] = contextvars.ContextVar(
    "gpm_manager_threaded_operation", default=None
)


class ManagerThreadedOperations:
    """The running logical operations of one owner. Event-loop-affine."""

    def __init__(self) -> None:
        self._running: dict[Hashable, asyncio.Future] = {}
        self._draining = False

    async def run(self, key: Hashable, body: Callable[[ManagerThreadedOperation], object]):
        if self._draining:
            raise ManagerUnitOfWorkNotRun("closed")
        if key in self._running:
            raise ManagerUnitOfWorkNotRun("overlap")
        operation = ManagerThreadedOperation()

        def enter():
            _CURRENT.set(operation)
            try:
                operation.raise_if_cancelled()
                return body(operation)
            finally:
                operation.end()

        # A plain executor future, not a task: cancelling every task of the loop must not forget a running thread.
        work = asyncio.get_running_loop().run_in_executor(None, contextvars.copy_context().run, enter)
        self._running[key] = work
        work.add_done_callback(lambda _done: self._running.pop(key, None))
        cancellation = None
        while True:
            try:
                result = await asyncio.shield(work)
            except asyncio.CancelledError as error:
                if work.cancelled():
                    raise
                operation.cancel()
                cancellation = cancellation or error
            except BaseException as error:
                if cancellation is None:
                    raise
                raise cancellation from error
            else:
                if cancellation is not None:
                    raise cancellation
                return result

    async def drain(self) -> None:
        self._draining = True
        cancellation = None
        while self._running:
            try:
                await asyncio.wait(tuple(self._running.values()))
            except asyncio.CancelledError as error:
                cancellation = cancellation or error
        if cancellation is not None:
            raise cancellation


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
        if report is not None and not callable(report):
            raise TypeError("report must be callable")
        if on_bounded_executor_thread():
            raise RuntimeError("a threaded unit of work cannot be nested inside a lane executor thread")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError("a threaded unit of work cannot block an event loop thread")
        current = _CURRENT.get()
        if current is None:
            raise RuntimeError("a threaded unit of work runs only inside run_threaded_operation")
        current.raise_if_cancelled()
        options = {} if budget_ms is None else {"budget_ms": budget_ms}

        def operation(report_sink):
            sink = report_sink
            if report is not None:

                def sink(cleanup):
                    report_sink(cleanup)
                    report(cleanup)

            return call(work, report=sink, **options)

        done: Future = Future()
        self._loop.call_soon_threadsafe(self._submit, current, operation, done)
        return done.result()

    def _submit(self, current: ManagerThreadedOperation, operation: Callable, done: Future) -> None:
        def settle(completion: ManagerResourceCompletion) -> None:
            try:
                done.set_result(self._conclude(completion))
            except BaseException as error:  # noqa: BLE001 - handed to the blocked thread
                done.set_exception(error)

        def observed(completion: ManagerResourceCompletion) -> None:
            # The owner records a failed delivery and releases the operation after this callback returns.
            self._loop.call_soon(settle, completion)

        try:
            current.raise_if_cancelled()  # cancellation is set on this loop, so it cannot race the acceptance
            self._owner.submit_phase3_db(
                self._group,
                self._resource_vector,
                operation,
                owner_identity=self._owner_identity,
                on_observed=observed,
            )
        except (ManagerResourceCapacityError, ExecutorCapacityError):
            done.set_exception(ManagerUnitOfWorkNotRun("busy"))
        except (ManagerResourceAdmissionError, BoundedExecutorError):
            done.set_exception(ManagerUnitOfWorkNotRun("closed"))
        except BaseException as error:  # noqa: BLE001 - never leave the thread blocked
            done.set_exception(error)

    def _conclude(self, completion: ManagerResourceCompletion):
        operation_id = completion.operation.operation_id
        admission = self._owner._admission
        outcome = completion.outcome
        unresolved = None
        unresolved_ownership = tuple(
            item
            for item in admission.snapshot().unresolved_db_ownership
            if item.operation.operation_id == operation_id
        )
        if unresolved_ownership:
            unresolved = ManagerResourceOwnershipError(unresolved_ownership)
        else:
            unresolved_delivery = tuple(
                item
                for item in admission.unresolved_outcome_completions()
                if item.operation.operation_id == operation_id
            )
            if unresolved_delivery:
                unresolved = ManagerResourceOutcomeDeliveryError(unresolved_completions=unresolved_delivery)
        if unresolved is not None:
            raise ManagerUnitOfWorkUnresolved(
                outcome=None if outcome.error is not None else outcome.value, error=outcome.error
            ) from unresolved
        if outcome.error is not None:
            raise outcome.error
        return outcome.value
