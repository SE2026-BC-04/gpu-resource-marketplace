"""Bounded owner for complete synchronous Manager operations.

This component owns admission and thread lifetime only. Callers submit one
complete synchronous unit (for example, a complete transaction-scoped UoW),
which must create, use, commit-or-rollback, and close its own Session inside
the callable. Return detached/scalar data only; never return a live Session or
an attached ORM object. The component does not define database or business
policy and is not wired into the Manager runtime here.

``ThreadPoolExecutor`` has an internal queue without a size limit. Admission
therefore caps all submitted-but-not-accounted work at ``max_workers +
max_pending``; its internal queue is consequently finite and can never grow
beyond that same total bound. Once worker slots are occupied, ``max_pending``
limits additional admitted work. Saturation is immediate and explicit;
callers do not wait in an unbounded admission queue.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, Generic, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


_worker_thread = threading.local()


def _mark_worker_thread() -> None:
    _worker_thread.bounded = True


def on_bounded_executor_thread() -> bool:
    """Whether the calling thread is a worker of some :class:`BoundedExecutor`."""

    return getattr(_worker_thread, "bounded", False)


class BoundedExecutorError(RuntimeError):
    """Base class for controlled executor admission and lifecycle failures."""


class ExecutorCapacityError(BoundedExecutorError):
    """Raised immediately when active plus queued work has reached capacity."""


class ExecutorClosedError(BoundedExecutorError):
    """Raised when submission is attempted after admission has closed."""


class ExecutorAdmissionOwnedError(BoundedExecutorError):
    """Raised when a managed executor is submitted to outside its owner."""


class ExecutorLifecycle(str, Enum):
    ACCEPTING = "accepting"
    CLOSING = "closing"
    DRAINING = "draining"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class ExecutorSnapshot:
    lifecycle: ExecutorLifecycle
    active: int
    pending: int
    completed: int
    failed: int
    unobserved_failures: int
    cancelled_callers: int
    accepted: int
    in_flight: int
    capacity: int
    max_workers: int
    max_pending: int


@dataclass(slots=True)
class _FailureObservation:
    failure_observed: bool = False
    unobserved_failure_counted: bool = False


@dataclass(slots=True)
class _OwnedOperation:
    future: concurrent.futures.Future[Any]
    failure_observation: _FailureObservation


@dataclass(frozen=True, slots=True)
class OperationOutcome(Generic[T]):
    """The exact result or exception produced by one completed worker call."""

    value: T | None
    error: BaseException | None

    @property
    def succeeded(self) -> bool:
        return self.error is None


class OperationHandle(Generic[T]):
    """Await one accepted operation without transferring worker ownership.

    Cancelling ``wait()`` cancels only that caller's wait. The wrapped worker
    future remains shielded and owned by ``BoundedExecutor`` until completion.
    The same handle may be awaited again to observe its eventual outcome. A
    failed outcome is acknowledged once when ``wait()`` raises it to a caller;
    internal Future exception retrieval and caller cancellation do not count.
    """

    __slots__ = (
        "_future",
        "_on_caller_cancelled",
        "_on_failure_observed",
        "_failure_observed",
    )

    def __init__(
        self,
        future: asyncio.Future[T],
        on_caller_cancelled: Callable[[], None],
        on_failure_observed: Callable[[], None],
    ) -> None:
        self._future = future
        self._on_caller_cancelled = on_caller_cancelled
        self._on_failure_observed = on_failure_observed
        self._failure_observed = False

    async def wait(self) -> T:
        if asyncio.get_running_loop() is not self._future.get_loop():
            raise RuntimeError("operation handle must be awaited on its owning event loop")
        try:
            return await asyncio.shield(self._future)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                self._on_caller_cancelled()
            else:
                self._acknowledge_failure()
            raise
        except BaseException:
            self._acknowledge_failure()
            raise

    def _acknowledge_failure(self) -> None:
        if not self._failure_observed:
            self._failure_observed = True
            self._on_failure_observed()

    def outcome(self) -> OperationOutcome[T]:
        """Read the exact completed outcome without waiting or cancelling it.

        A retained owner can observe this after every caller has cancelled its
        wait. Failure observation is acknowledged once, just as it is by
        ``wait()``, while the same exception object is returned to the owner.
        """

        if not self._future.done():
            raise asyncio.InvalidStateError("operation has not completed")
        try:
            value = self._future.result()
        except BaseException as error:
            self._acknowledge_failure()
            return OperationOutcome(value=None, error=error)
        return OperationOutcome(value=value, error=None)

    def add_done_callback(
        self,
        callback: Callable[[OperationHandle[T]], None],
    ) -> None:
        """Call ``callback`` on the owning loop after the worker has finished.

        The callback observes completion of the shielded worker future, not a
        caller's wait. Cancelling or abandoning a waiter therefore cannot run
        a resource-release callback early. Callbacks should be short and
        synchronous; they must not perform database or blocking work.
        """

        if not callable(callback):
            raise TypeError("callback must be callable")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError(
                "operation callback registration requires a running event loop"
            ) from None
        if loop is not self._future.get_loop():
            raise RuntimeError("operation handle belongs to a different event loop")

        self._future.add_done_callback(lambda _future: callback(self))

    def __await__(self):
        return self.wait().__await__()


class BoundedExecutor:
    """Run admitted synchronous callables on a finite, bounded thread pool.

    ``max_workers`` and ``max_pending`` are required because approved
    production sizing remains pending. Values are explicit at construction
    time, including in tests; this class provides no production preset.

    This shared pool does not provide per-group fairness. The eventual
    Scheduling, Outbox, and Inbox/Finalization integration still needs an
    approved allocation/fairness policy and measured worker/pool sizing.

    All public lifecycle and inspection methods are event-loop-affine. A
    component instance belongs to one asyncio event loop. Call ``shutdown``
    before closing that loop so actual worker completion and thread cleanup are
    observable.
    """

    def __init__(
        self,
        *,
        max_workers: int,
        max_pending: int,
        thread_name_prefix: str = "manager-blocking-io",
    ) -> None:
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if isinstance(max_pending, bool) or not isinstance(max_pending, int) or max_pending < 0:
            raise ValueError("max_pending must be a non-negative integer")
        if not thread_name_prefix:
            raise ValueError("thread_name_prefix must not be empty")

        self._max_workers = max_workers
        self._max_pending = max_pending
        self._capacity = max_workers + max_pending
        self._admission_owner: object | None = None
        self._ownership_lock = threading.Lock()
        self._thread_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
            initializer=_mark_worker_thread,
        )
        self._lifecycle = ExecutorLifecycle.ACCEPTING
        self._loop: asyncio.AbstractEventLoop | None = None
        self._records: dict[int, _OwnedOperation] = {}
        self._next_operation_id = 0
        self._accepted = 0
        self._completed = 0
        self._failed = 0
        self._unobserved_failures = 0
        self._cancelled_callers = 0
        self._drained = asyncio.Event()
        self._drained.set()
        self._shutdown_task: asyncio.Task[None] | None = None

    def submit(
        self,
        operation: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> OperationHandle[T]:
        """Admit one complete synchronous operation or raise immediately.

        Submission must occur on the executor's owning event loop. Admission
        creates no waiting caller task: a saturated executor raises
        ``ExecutorCapacityError`` before submitting anything to the pool.
        Async functions and callables that return awaitables are rejected.
        """

        return self._submit(None, operation, args, kwargs)

    @property
    def capacity(self) -> int:
        """Total bounded submissions, including the finite pending queue."""

        return self._capacity

    @property
    def max_workers(self) -> int:
        """Number of actual worker threads in the underlying pool."""

        return self._max_workers

    @property
    def max_pending(self) -> int:
        """Maximum additional submissions admitted behind active workers."""

        return self._max_pending

    def _submit_for_admission(
        self,
        owner: object,
        operation: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> OperationHandle[T]:
        return self._submit(owner, operation, args, kwargs)

    def _submit(
        self,
        owner: object | None,
        operation: Callable[..., T],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> OperationHandle[T]:
        loop = self._bind_loop()
        with self._ownership_lock:
            admission_owner = self._admission_owner
            if admission_owner is not None and owner is not admission_owner:
                raise ExecutorAdmissionOwnedError(
                    "bounded executor submissions must use the owning resource admission"
                )
            if owner is not None and owner is not admission_owner:
                raise ExecutorAdmissionOwnedError(
                    "resource admission does not own this bounded executor"
                )
            # Keep binding and acceptance mutually exclusive. A raw submit
            # racing provider construction either becomes accepted first
            # (which makes binding fail) or sees the managed owner and rejects.
            return self._submit_while_owned(
                operation, args, kwargs, loop
            )

    def _submit_while_owned(
        self,
        operation: Callable[..., T],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        loop: asyncio.AbstractEventLoop,
    ) -> OperationHandle[T]:
        """Accept an operation while the caller holds ownership_lock."""

        if self._lifecycle is not ExecutorLifecycle.ACCEPTING:
            raise ExecutorClosedError("bounded executor is not accepting work")
        if len(self._records) >= self._capacity:
            raise ExecutorCapacityError("bounded executor capacity is exhausted")
        if not callable(operation):
            raise TypeError("operation must be callable")
        if inspect.iscoroutinefunction(operation):
            raise TypeError("bounded executor accepts synchronous callables only")

        self._next_operation_id += 1
        operation_id = self._next_operation_id
        def invoke() -> T:
            result = operation(*args, **kwargs)
            if inspect.isawaitable(result):
                close = getattr(result, "close", None)
                if callable(close):
                    close()
                raise TypeError("bounded executor callable returned an awaitable")
            return result

        try:
            worker_future = self._thread_pool.submit(invoke)
        except BaseException:
            if not self._records:
                self._drained.set()
            raise

        failure_observation = _FailureObservation()
        record = _OwnedOperation(
            future=worker_future,
            failure_observation=failure_observation,
        )
        self._records[operation_id] = record
        self._accepted += 1
        self._drained.clear()
        worker_future.add_done_callback(
            lambda future, current_id=operation_id: self._schedule_completion(
                current_id, future
            )
        )

        wrapped_future: asyncio.Future[T] = asyncio.wrap_future(worker_future, loop=loop)
        wrapped_future.add_done_callback(self._consume_wrapped_outcome)
        return OperationHandle(
            future=wrapped_future,
            on_caller_cancelled=self._record_caller_cancellation,
            on_failure_observed=lambda current=failure_observation: self._record_failure_observed(
                current
            ),
        )

    def _bind_resource_admission(self, owner: object) -> None:
        """Bind this pool to one admission owner before any work is accepted."""

        if owner is None:
            raise TypeError("resource admission owner must not be None")
        with self._ownership_lock:
            if self._admission_owner is not None and self._admission_owner is not owner:
                raise ExecutorAdmissionOwnedError(
                    "bounded executor is already bound to another resource admission"
                )
            if self._lifecycle is not ExecutorLifecycle.ACCEPTING:
                raise ExecutorClosedError(
                    "only an accepting bounded executor can be managed"
                )
            if self._records or self._accepted:
                raise ExecutorAdmissionOwnedError(
                    "bounded executor must be bound before its first submission"
                )
            self._admission_owner = owner

    def _unbind_resource_admission(self, owner: object) -> None:
        """Roll back a partial multi-executor bind during owner construction."""

        with self._ownership_lock:
            if self._admission_owner is owner and not self._records and not self._accepted:
                self._admission_owner = None

    def close_admission(self) -> None:
        """Reject future submissions while leaving accepted work owned."""

        self._bind_loop()
        if self._lifecycle is ExecutorLifecycle.ACCEPTING:
            self._lifecycle = ExecutorLifecycle.CLOSING

    async def shutdown(self) -> None:
        """Close admission, drain actual worker calls, then close the pool.

        There is deliberately no timeout here: no approved numeric shutdown
        budget exists yet. Cancellation of a caller waiting for shutdown is
        shielded; the tracked shutdown task continues and can be awaited again.
        """

        loop = self._bind_loop()
        if self._lifecycle is ExecutorLifecycle.CLOSED:
            return
        if self._shutdown_task is None:
            self.close_admission()
            self._lifecycle = ExecutorLifecycle.DRAINING
            self._shutdown_task = loop.create_task(
                self._finish_shutdown(),
                name="manager:bounded-executor-shutdown",
            )
        await asyncio.shield(self._shutdown_task)

    def snapshot(self) -> ExecutorSnapshot:
        """Return event-loop-consistent counts without exposing futures."""

        self._bind_loop()
        active = 0
        pending = 0
        completed_owned = 0
        failed_owned = 0
        for record in self._records.values():
            future = record.future
            if future.done():
                completed_owned += 1
                if _future_failed(future):
                    failed_owned += 1
            elif future.running():
                active += 1
            else:
                pending += 1

        return ExecutorSnapshot(
            lifecycle=self._lifecycle,
            active=active,
            pending=pending,
            completed=self._completed + completed_owned,
            failed=self._failed + failed_owned,
            unobserved_failures=self._unobserved_failures + sum(
                1
                for record in self._records.values()
                if (
                    not record.failure_observation.failure_observed
                    and _future_failed(record.future)
                    and not record.failure_observation.unobserved_failure_counted
                )
            ),
            cancelled_callers=self._cancelled_callers,
            accepted=self._accepted,
            in_flight=len(self._records),
            capacity=self._capacity,
            max_workers=self._max_workers,
            max_pending=self._max_pending,
        )

    def _bind_loop(self) -> asyncio.AbstractEventLoop:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError("bounded executor operation requires a running event loop") from None
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError("bounded executor is bound to a different event loop")
        return loop

    def _schedule_completion(
        self,
        operation_id: int,
        future: concurrent.futures.Future[Any],
    ) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._complete_on_loop, operation_id, future)
        except RuntimeError:
            # A correctly shut down instance waits for this callback before
            # the owning loop closes. Log only a fixed message if misused.
            logger.critical("bounded executor worker completed after its event loop closed")

    def _complete_on_loop(
        self,
        operation_id: int,
        future: concurrent.futures.Future[Any],
    ) -> None:
        record = self._records.pop(operation_id, None)
        if record is None:
            return
        self._completed += 1
        error = _future_exception(future)
        if error is not None:
            self._failed += 1
            if not record.failure_observation.failure_observed:
                record.failure_observation.unobserved_failure_counted = True
                self._unobserved_failures += 1
            # Emit a fixed, redacted event for every worker failure. Keeping
            # reporting here avoids the race between completion and whether a
            # caller has observed its wrapped future. This is an at-least-once
            # diagnostic contract; wrapped-future observation never logs.
            logger.error(
                "bounded_executor_operation_failed",
                extra={
                    "event_id": "manager.blocking_io.operation_failed",
                    "operation_id": operation_id,
                    "exception_type": type(error).__name__,
                },
            )
        if not self._records:
            self._drained.set()

    def _record_failure_observed(self, observation: _FailureObservation) -> None:
        observation.failure_observed = True
        if observation.unobserved_failure_counted:
            observation.unobserved_failure_counted = False
            self._unobserved_failures -= 1

    def _record_caller_cancellation(self) -> None:
        self._cancelled_callers += 1

    @staticmethod
    def _consume_wrapped_outcome(future: asyncio.Future[Any]) -> None:
        """Retrieve an abandoned wrapper exception without duplicate logging."""

        if future.cancelled():
            return
        try:
            future.exception()
        except asyncio.CancelledError:
            pass

    async def _finish_shutdown(self) -> None:
        await self._drained.wait()
        await asyncio.to_thread(
            self._thread_pool.shutdown,
            wait=True,
            cancel_futures=False,
        )
        self._lifecycle = ExecutorLifecycle.CLOSED


def _future_failed(future: concurrent.futures.Future[Any]) -> bool:
    return future.done() and _future_exception(future) is not None


def _future_exception(future: concurrent.futures.Future[Any]) -> BaseException | None:
    if not future.done():
        return None
    try:
        return future.exception()
    except concurrent.futures.CancelledError:
        return concurrent.futures.CancelledError()
