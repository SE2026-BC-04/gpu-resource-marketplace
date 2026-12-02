"""Shared, non-blocking resource admission for Manager database operations.

This model accounts for a complete synchronous UoW before it is submitted to
the existing :class:`BoundedExecutor`. A resource slot covers submitted work,
including work waiting in that executor's already-bounded queue. Database
connection and outstanding-operation capacity are tracked independently.

No production budget is selected here. Callers must inject a validated
``ManagerResourceBudget``. Finalization candidate and deadline work have
separate, non-borrowable shares; Scheduler and Outbox may use unreserved
capacity while preserving every other lane's unused reservation. Admission is
immediate and rejects when unavailable; it creates no pending-task queue.

Candidate and deadline finalization lanes each own a distinct bounded
executor, separate from Scheduler and Outbox pools. Their reservations are
validated against actual worker counts, so pending queue capacity cannot stand
in for the worker needed to begin those operations. Scheduler and Outbox may
share a pool; their aggregate admission reservations are validated against
that pool's bounded capacity.

The accounting entry is released by the operation handle's worker-completion
callback. A cancelled caller does not release the executor slot, connection
reservation, or outstanding-operation entry. The callable must own one whole
Session/UoW and close it before returning. This module does not create a
SQLAlchemy Session, configure a pool, or dispose shared resources.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any, TypeVar

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    OperationHandle,
    OperationOutcome,
)

T = TypeVar("T")
_RESOURCE_FIELDS = (
    "executor_slots",
    "database_connections",
    "outstanding_operations",
)


class ManagerResourceLane(str, Enum):
    """Admission lane for the three Manager groups and reserved deadline step."""

    SCHEDULER = "scheduler"
    OUTBOX = "outbox"
    FINALIZATION_CANDIDATE = "finalization_candidate"
    FINALIZATION_DEADLINE = "finalization_deadline"


class ManagerResourceAdmissionState(str, Enum):
    ACCEPTING = "accepting"
    CLOSING = "closing"
    DRAINED = "drained"
    DRAINED_WITH_UNRESOLVED_OUTCOMES = "drained_with_unresolved_outcomes"


class ManagerResourceRejectionReason(str, Enum):
    LANE_SHARE_EXHAUSTED = "lane_share_exhausted"
    PROTECTED_RESERVATION = "protected_reservation"
    EXECUTOR_CAPACITY_EXHAUSTED = "executor_capacity_exhausted"


@dataclass(frozen=True, slots=True)
class ManagerResourceVector:
    """Independent units reserved by one submitted synchronous UoW."""

    executor_slots: int
    database_connections: int
    outstanding_operations: int

    def __post_init__(self) -> None:
        for name in _RESOURCE_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    def __add__(self, other: ManagerResourceVector) -> ManagerResourceVector:
        return ManagerResourceVector(
            *(getattr(self, field) + getattr(other, field) for field in _RESOURCE_FIELDS)
        )

    def __sub__(self, other: ManagerResourceVector) -> ManagerResourceVector:
        return ManagerResourceVector(
            *(getattr(self, field) - getattr(other, field) for field in _RESOURCE_FIELDS)
        )


_ZERO_RESOURCES = ManagerResourceVector(0, 0, 0)


@dataclass(frozen=True, slots=True)
class ManagerResourceBudget:
    """Injected aggregate limits and dedicated reservations for each lane."""

    capacity: ManagerResourceVector
    reservations: Mapping[ManagerResourceLane, ManagerResourceVector]

    def __post_init__(self) -> None:
        if not isinstance(self.capacity, ManagerResourceVector):
            raise ValueError("capacity must be a ManagerResourceVector")
        if not isinstance(self.reservations, Mapping):
            raise ValueError("reservations must map every resource lane")
        reservations = dict(self.reservations)
        if set(reservations) != set(ManagerResourceLane):
            raise ValueError("reservations must include every resource lane exactly once")
        for lane, reservation in reservations.items():
            if not isinstance(reservation, ManagerResourceVector):
                raise ValueError(f"{lane.value} reservation must be a ManagerResourceVector")
            if any(getattr(reservation, field) < 1 for field in _RESOURCE_FIELDS):
                raise ValueError(
                    f"{lane.value} must reserve at least one unit of each Manager resource"
                )

        reserved_total = _sum_vectors(reservations.values())
        if not _fits(reserved_total, self.capacity):
            raise ValueError("resource lane reservations exceed capacity")
        object.__setattr__(self, "reservations", MappingProxyType(reservations))


class ManagerResourceAdmissionError(RuntimeError):
    """Base class for immediate shared resource admission failures."""


class ManagerResourceAdmissionClosedError(ManagerResourceAdmissionError):
    """Raised when new work is submitted after the shared gate has closed."""


class ManagerResourceCapacityError(ManagerResourceAdmissionError):
    """Raised immediately when a lane cannot reserve its requested resources."""

    def __init__(
        self,
        lane: ManagerResourceLane,
        reason: ManagerResourceRejectionReason,
        blocked_resources: tuple[str, ...],
    ) -> None:
        self.lane = lane
        self.reason = reason
        self.blocked_resources = blocked_resources
        super().__init__(
            f"{lane.value} Manager resource admission rejected: {reason.value}"
        )


@dataclass(frozen=True, slots=True)
class OutstandingManagerOperation:
    """Redacted operation identity and accounting; contains no UoW payload."""

    operation_id: int
    lane: ManagerResourceLane
    resources: ManagerResourceVector
    owner_identity: str | tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ManagerResourceCompletion:
    """One operation identity plus its exact completed result or exception.

    The caller's handle also resolves this outcome. Consumers must choose one
    canonical business-outcome path or deduplicate by operation_id.
    """

    operation: OutstandingManagerOperation
    outcome: OperationOutcome[Any]


class ManagerResourceOutcomeDeliveryError(ManagerResourceAdmissionError):
    """Raised after worker cleanup when a typed outcome remains unresolved."""

    def __init__(
        self,
        unresolved_operations: tuple[OutstandingManagerOperation, ...] = (),
        *,
        unresolved_completions: tuple[ManagerResourceCompletion, ...] = (),
        unresolved_owner_identities: tuple[str | tuple[str, str], ...] = (),
        owner_drain_error: BaseException | None = None,
    ) -> None:
        completions_by_id = {
            completion.operation.operation_id: completion
            for completion in unresolved_completions
        }
        operations_by_id = {
            operation.operation_id: operation for operation in unresolved_operations
        }
        operations_by_id.update(
            {
                completion.operation.operation_id: completion.operation
                for completion in completions_by_id.values()
            }
        )
        self.unresolved_operations = tuple(
            operations_by_id[key] for key in sorted(operations_by_id)
        )
        self.unresolved_completions = tuple(
            completions_by_id[key] for key in sorted(completions_by_id)
        )
        self.unresolved_operation_ids = tuple(sorted(operations_by_id))
        operation_identities = tuple(
            operation.owner_identity for operation in self.unresolved_operations
            if operation.owner_identity is not None
        )
        self.unresolved_owner_identities = tuple(
            dict.fromkeys(operation_identities + unresolved_owner_identities)
        )
        self.owner_drain_error_type = (
            type(owner_drain_error).__name__ if owner_drain_error is not None else None
        )
        self.failed_deliveries = max(
            len(operations_by_id), 1 if owner_drain_error is not None else 0
        )
        super().__init__(
            f"{self.failed_deliveries} Manager operation outcome delivery(s) unresolved"
        )


@dataclass(frozen=True, slots=True)
class ManagerResourceAdmissionSnapshot:
    lifecycle: ManagerResourceAdmissionState
    capacity: ManagerResourceVector
    used: ManagerResourceVector
    by_lane: Mapping[ManagerResourceLane, ManagerResourceVector]
    unresolved_operations: tuple[OutstandingManagerOperation, ...]
    unresolved_outcome_deliveries: tuple[OutstandingManagerOperation, ...]
    accepted_operations: int
    completed_operations: int
    outcome_deliveries: int
    outcome_delivery_failures: int


class ManagerResourceAdmission:
    """Atomically reserve shared Manager resources before executor submission.

    Public methods are bound to one asyncio event loop, like
    ``BoundedExecutor``. Every accepted call represents one complete database
    UoW and therefore accounts for one executor admission slot, one database
    connection, and one outstanding-operation registry entry.
    """

    def __init__(
        self,
        budget: ManagerResourceBudget,
        *,
        lane_executors: Mapping[ManagerResourceLane, BoundedExecutor],
    ) -> None:
        if not isinstance(budget, ManagerResourceBudget):
            raise TypeError("budget must be a ManagerResourceBudget")
        if not isinstance(lane_executors, Mapping):
            raise TypeError("lane_executors must map every resource lane")
        mapped_executors = dict(lane_executors)
        if set(mapped_executors) != set(ManagerResourceLane):
            raise ValueError("lane_executors must include every resource lane exactly once")
        if any(not isinstance(executor, BoundedExecutor) for executor in mapped_executors.values()):
            raise TypeError("every lane must map to a BoundedExecutor")

        deadline_executor = mapped_executors[ManagerResourceLane.FINALIZATION_DEADLINE]
        if any(
            mapped_executors[lane] is deadline_executor
            for lane in ManagerResourceLane
            if lane is not ManagerResourceLane.FINALIZATION_DEADLINE
        ):
            raise ValueError(
                "the finalization deadline lane requires a distinct bounded executor"
            )

        candidate_executor = mapped_executors[
            ManagerResourceLane.FINALIZATION_CANDIDATE
        ]
        if any(
            mapped_executors[lane] is candidate_executor
            for lane in (ManagerResourceLane.SCHEDULER, ManagerResourceLane.OUTBOX)
        ):
            raise ValueError(
                "the finalization candidate lane requires a distinct bounded executor"
            )

        unique_executors: dict[int, BoundedExecutor] = {}
        reserved_by_executor: dict[int, int] = {}
        for lane, executor in mapped_executors.items():
            reservation_slots = budget.reservations[lane].executor_slots
            if reservation_slots > executor.max_workers:
                raise ValueError(
                    f"{lane.value} reservation exceeds its executor worker capacity"
                )
            key = id(executor)
            unique_executors[key] = executor
            reserved_by_executor[key] = reserved_by_executor.get(key, 0) + reservation_slots

        for key, reserved_slots in reserved_by_executor.items():
            executor = unique_executors[key]
            if reserved_slots > executor.capacity:
                raise ValueError(
                    "resource lane executor reservations exceed mapped executor capacity"
                )

        self._executors = tuple(unique_executors.values())
        physical_executor_capacity = sum(executor.capacity for executor in self._executors)
        if budget.capacity.executor_slots > physical_executor_capacity:
            raise ValueError(
                "logical executor budget exceeds aggregate unique mapped executor capacity"
            )

        self._budget = budget
        self._lane_executors = MappingProxyType(mapped_executors)
        self._state = ManagerResourceAdmissionState.ACCEPTING
        self._loop: asyncio.AbstractEventLoop | None = None
        self._used_by_lane = {lane: _ZERO_RESOURCES for lane in ManagerResourceLane}
        self._outstanding: dict[int, OutstandingManagerOperation] = {}
        self._unresolved_outcome_deliveries: dict[int, ManagerResourceCompletion] = {}
        self._next_operation_id = 0
        self._accepted_operations = 0
        self._completed_operations = 0
        self._outcome_deliveries = 0
        self._outcome_delivery_failures = 0
        self._drained = asyncio.Event()
        self._drained.set()

        bound_executors: list[BoundedExecutor] = []
        try:
            for executor in self._executors:
                executor._bind_resource_admission(self)
                bound_executors.append(executor)
        except BaseException:
            for executor in reversed(bound_executors):
                executor._unbind_resource_admission(self)
            raise

    @property
    def executors(self) -> tuple[BoundedExecutor, ...]:
        """Unique executors owned and drained by this admission provider."""

        return self._executors

    def submit(
        self,
        lane: ManagerResourceLane,
        resources: ManagerResourceVector,
        operation: Callable[..., T],
        /,
        *args: Any,
        on_outcome: Callable[[ManagerResourceCompletion], Any],
        owner_identity: str | tuple[str, str] | None = None,
        **kwargs: Any,
    ) -> OperationHandle[T]:
        """Reserve resources and submit one UoW, rejecting without waiting.

        The mapped executor is selected by lane. Every accepted operation has
        a retained synchronous outcome observer; its exact value or exception
        is delivered after worker completion even if every caller cancels its
        wait. Resource accounting is released only after the callable and
        observer return, and drain waits for that delivery before completing.
        The handle also resolves the same result/error for its waiter; callers
        must not perform the same business reconciliation through both paths.
        """

        self._bind_loop()
        if self._state is not ManagerResourceAdmissionState.ACCEPTING:
            raise ManagerResourceAdmissionClosedError(
                "Manager resource admission is not accepting work"
            )
        if not isinstance(lane, ManagerResourceLane):
            raise TypeError("lane must be a ManagerResourceLane")
        if not isinstance(resources, ManagerResourceVector):
            raise TypeError("resources must be a ManagerResourceVector")
        if not callable(on_outcome):
            raise TypeError("on_outcome must be callable")
        _validate_owner_identity(lane, owner_identity)
        if (
            resources.executor_slots != 1
            or resources.database_connections != 1
            or resources.outstanding_operations != 1
        ):
            raise ValueError(
                "one Manager UoW must reserve exactly one executor slot, "
                "database connection, and outstanding-operation entry"
            )

        operation_id = self._reserve(lane, resources, owner_identity)
        try:
            executor = self._lane_executors[lane]
            handle = executor._submit_for_admission(
                self, operation, *args, **kwargs
            )
        except BaseException:
            self._release(operation_id, completed=False)
            raise

        self._accepted_operations += 1
        try:
            handle.add_done_callback(
                lambda completed_handle, current_id=operation_id, observer=on_outcome: self._observe_completion(
                    current_id, completed_handle, observer
                )
            )
        except BaseException:
            # An accepted worker without a completion observer must remain
            # accounted and must prevent clean shutdown.
            self.close_admission()
            raise
        return handle

    def close_admission(self) -> None:
        """Reject future work while retaining ownership of accepted UoWs."""

        self._bind_loop()
        if self._state is ManagerResourceAdmissionState.ACCEPTING:
            self._state = ManagerResourceAdmissionState.CLOSING

    async def drain(self) -> ManagerResourceAdmissionSnapshot:
        """Wait for actual worker completion and report any unresolved owners.

        There is intentionally no timeout/default: the shutdown budget remains
        ``PENDING_PARAMS``. If a worker stalls, this call stays pending and the
        snapshot continues to expose its resource ownership. Callers must not
        dispose an engine or other shared resource until this method returns.
        """

        self.close_admission()
        await self._drained.wait()
        self._state = (
            ManagerResourceAdmissionState.DRAINED_WITH_UNRESOLVED_OUTCOMES
            if self._unresolved_outcome_deliveries
            else ManagerResourceAdmissionState.DRAINED
        )
        return self.snapshot()

    async def wait_for_idle(self) -> ManagerResourceAdmissionSnapshot:
        """Wait for accepted workers and synchronous outcome callbacks to finish.

        Unlike drain(), this leaves admission open. Lifecycle owners use it
        after stopping producers and before draining a consumer outcome queue
        that may submit reconciliation UoWs through this same owner. Callers
        must ensure no unrelated producer can race this quiescence barrier.
        """

        self._bind_loop()
        await self._drained.wait()
        return self.snapshot()

    def snapshot(self) -> ManagerResourceAdmissionSnapshot:
        """Return bounded resource accounting and redacted unresolved identities."""

        self._bind_loop()
        used = _sum_vectors(self._used_by_lane.values())
        return ManagerResourceAdmissionSnapshot(
            lifecycle=self._state,
            capacity=self._budget.capacity,
            used=used,
            by_lane=MappingProxyType(dict(self._used_by_lane)),
            unresolved_operations=tuple(
                self._outstanding[operation_id]
                for operation_id in sorted(self._outstanding)
            ),
            unresolved_outcome_deliveries=tuple(
                self._unresolved_outcome_deliveries[operation_id].operation
                for operation_id in sorted(self._unresolved_outcome_deliveries)
            ),
            accepted_operations=self._accepted_operations,
            completed_operations=self._completed_operations,
            outcome_deliveries=self._outcome_deliveries,
            outcome_delivery_failures=self._outcome_delivery_failures,
        )

    def unresolved_outcome_completions(
        self,
    ) -> tuple[ManagerResourceCompletion, ...]:
        """Return exact failed deliveries for a safe lifecycle error.

        The public resource snapshot stays redacted. Exact value/error objects
        remain bounded in the owner until lifecycle cleanup reports them.
        """

        self._bind_loop()
        return tuple(
            self._unresolved_outcome_deliveries[operation_id]
            for operation_id in sorted(self._unresolved_outcome_deliveries)
        )

    def _observe_completion(
        self,
        operation_id: int,
        handle: OperationHandle[Any],
        observer: Callable[[ManagerResourceCompletion], Any],
    ) -> None:
        """Deliver one exact worker outcome and keep it owned through delivery."""

        outcome = handle.outcome()
        operation = self._outstanding[operation_id]
        completion = ManagerResourceCompletion(operation, outcome)
        try:
            delivery = observer(completion)
            if inspect.isawaitable(delivery):
                if isinstance(delivery, asyncio.Future):
                    delivery.cancel()
                close = getattr(delivery, "close", None)
                if callable(close):
                    close()
                raise TypeError("Manager operation outcome observers must be synchronous")
        except BaseException:
            self._outcome_delivery_failures += 1
            self._unresolved_outcome_deliveries[operation_id] = completion
            # Stop further UoWs immediately. The lifecycle still drains every
            # already accepted worker before it shuts down owned executors.
            self.close_admission()
        else:
            self._outcome_deliveries += 1
        self._release(operation_id, completed=True)

    def _reserve(
        self,
        lane: ManagerResourceLane,
        resources: ManagerResourceVector,
        owner_identity: str | tuple[str, str] | None,
    ) -> int:
        reason, blocked = self._rejection(lane, resources)
        if reason is not None:
            raise ManagerResourceCapacityError(lane, reason, blocked)

        self._next_operation_id += 1
        operation_id = self._next_operation_id
        record = OutstandingManagerOperation(
            operation_id, lane, resources, owner_identity
        )
        self._outstanding[operation_id] = record
        self._used_by_lane[lane] = self._used_by_lane[lane] + resources
        self._drained.clear()
        return operation_id

    def _rejection(
        self,
        lane: ManagerResourceLane,
        resources: ManagerResourceVector,
    ) -> tuple[ManagerResourceRejectionReason | None, tuple[str, ...]]:
        lane_after = self._used_by_lane[lane] + resources
        lane_share = self._budget.reservations[lane]
        if lane in {
            ManagerResourceLane.FINALIZATION_CANDIDATE,
            ManagerResourceLane.FINALIZATION_DEADLINE,
        } and not _fits(lane_after, lane_share):
            return (
                ManagerResourceRejectionReason.LANE_SHARE_EXHAUSTED,
                _exceeded_fields(lane_after, lane_share),
            )

        executor = self._lane_executors[lane]
        executor_used = sum(
            self._used_by_lane[other].executor_slots
            for other in ManagerResourceLane
            if self._lane_executors[other] is executor
        )
        if executor_used + resources.executor_slots > executor.capacity:
            return (
                ManagerResourceRejectionReason.EXECUTOR_CAPACITY_EXHAUSTED,
                ("executor_slots",),
            )

        # Logical capacity may include slots in other physical pools. Do not
        # let a lane spend those slots on this executor while another lane's
        # reservation for the same executor is still unused.
        executor_protected = sum(
            max(
                self._budget.reservations[other].executor_slots
                - self._used_by_lane[other].executor_slots,
                0,
            )
            for other in ManagerResourceLane
            if other is not lane and self._lane_executors[other] is executor
        )
        if (
            executor_used + resources.executor_slots + executor_protected
            > executor.capacity
        ):
            return (
                ManagerResourceRejectionReason.PROTECTED_RESERVATION,
                ("executor_slots",),
            )

        protected = _sum_vectors(
            _positive_difference(
                self._budget.reservations[other], self._used_by_lane[other]
            )
            for other in ManagerResourceLane
            if other is not lane
        )
        available_to_requester = self._budget.capacity - protected
        total_after = _sum_vectors(self._used_by_lane.values()) + resources
        if not _fits(total_after, available_to_requester):
            return (
                ManagerResourceRejectionReason.PROTECTED_RESERVATION,
                _exceeded_fields(total_after, available_to_requester),
            )
        return None, ()

    def _release(self, operation_id: int, *, completed: bool) -> None:
        record = self._outstanding.pop(operation_id, None)
        if record is None:
            return
        self._used_by_lane[record.lane] = (
            self._used_by_lane[record.lane] - record.resources
        )
        if completed:
            self._completed_operations += 1
        self._update_drained()

    def _update_drained(self) -> None:
        if not self._outstanding:
            self._drained.set()
        else:
            self._drained.clear()

    def _bind_loop(self) -> asyncio.AbstractEventLoop:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError(
                "Manager resource admission requires a running event loop"
            ) from None
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError("Manager resource admission belongs to a different event loop")
        return loop


def _sum_vectors(vectors: Iterable[ManagerResourceVector]) -> ManagerResourceVector:
    total = _ZERO_RESOURCES
    for vector in vectors:
        total = total + vector
    return total


def _validate_owner_identity(
    lane: ManagerResourceLane,
    owner_identity: str | tuple[str, str] | None,
) -> None:
    if owner_identity is None:
        if lane in {
            ManagerResourceLane.FINALIZATION_CANDIDATE,
            ManagerResourceLane.FINALIZATION_DEADLINE,
        }:
            raise ValueError("finalization operations require an owner_identity")
        return
    if isinstance(owner_identity, str):
        if not owner_identity:
            raise ValueError("owner_identity must not be empty")
        return
    if (
        isinstance(owner_identity, tuple)
        and len(owner_identity) == 2
        and all(isinstance(part, str) and part for part in owner_identity)
    ):
        return
    raise TypeError("owner_identity must be a non-empty string or a pair of strings")


def _fits(
    requested: ManagerResourceVector,
    capacity: ManagerResourceVector,
) -> bool:
    return all(
        getattr(requested, field) <= getattr(capacity, field)
        for field in _RESOURCE_FIELDS
    )


def _positive_difference(
    capacity: ManagerResourceVector,
    used: ManagerResourceVector,
) -> ManagerResourceVector:
    return ManagerResourceVector(
        *(
            max(0, getattr(capacity, field) - getattr(used, field))
            for field in _RESOURCE_FIELDS
        )
    )


def _exceeded_fields(
    requested: ManagerResourceVector,
    capacity: ManagerResourceVector,
) -> tuple[str, ...]:
    return tuple(
        field
        for field in _RESOURCE_FIELDS
        if getattr(requested, field) > getattr(capacity, field)
    )
