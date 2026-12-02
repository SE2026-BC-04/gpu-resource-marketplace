"""Finalization consumer adapter for the shared Manager resource owner.

This adapter submits only whole synchronous UoWs to an injected
``ManagerResourceAdmission``. It creates no executor, Session, pool, retry, or
business decision. The injected ``on_completion`` callback is the canonical
business-outcome path: it must be short and synchronous (normally a bounded
queue ``put_nowait``), and it receives the exact returned value or exception
after the UoW callable has returned and closed its Session.

An observation deadline or caller cancellation ends only the caller's wait.
The provider retains the worker, resource reservation, and exact late outcome
until the UoW and callback finish. ``OBSERVED`` means the callback accepted the
completion; it does not mean the business outcome is durably reconciled.
"""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any, TypeVar

from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceCapacityError,
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceRejectionReason,
    ManagerResourceVector,
)

T = TypeVar("T")
_ONE_UOW = ManagerResourceVector(1, 1, 1)


class FinalizationResourceState(str, Enum):
    OBSERVED = "observed"
    OUTSTANDING = "outstanding"
    SATURATED = "saturated"


@dataclass(frozen=True, slots=True)
class FinalizationResourceObservation:
    """Resource-level result for one candidate or deadline UoW."""

    lane: ManagerResourceLane
    owner_identity: str | tuple[str, str]
    state: FinalizationResourceState
    saturation_reason: ManagerResourceRejectionReason | None = None
    blocked_resources: tuple[str, ...] = ()


class FinalizationResourceAdapter:
    """Submit Finalization UoWs through an injected admission owner.

    Both observation deadlines are required constructor inputs. No production
    timing is selected here. The same injected ``on_completion`` callback is
    used for both lanes so waiter results and late callbacks cannot become two
    competing business-outcome paths.
    """

    def __init__(
        self,
        *,
        admission: ManagerResourceAdmission,
        on_completion: Callable[[ManagerResourceCompletion], Any],
        candidate_observation_seconds: float,
        deadline_observation_seconds: float,
    ) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if not callable(on_completion):
            raise TypeError("on_completion must be callable")
        for name, value in (
            ("candidate_observation_seconds", candidate_observation_seconds),
            ("deadline_observation_seconds", deadline_observation_seconds),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be a finite positive number")

        self._admission = admission
        self._on_completion = on_completion
        self._observation_seconds = {
            ManagerResourceLane.FINALIZATION_CANDIDATE: float(
                candidate_observation_seconds
            ),
            ManagerResourceLane.FINALIZATION_DEADLINE: float(
                deadline_observation_seconds
            ),
        }

    async def candidate_uow(
        self,
        owner_identity: str | tuple[str, str],
        operation: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> FinalizationResourceObservation:
        """Submit one candidate UoW and observe it only to its injected bound."""

        return await self._submit_and_observe(
            ManagerResourceLane.FINALIZATION_CANDIDATE,
            owner_identity,
            operation,
            args,
            kwargs,
        )

    async def deadline_uow(
        self,
        owner_identity: str | tuple[str, str],
        operation: Callable[..., T],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> FinalizationResourceObservation:
        """Submit one authoritative deadline UoW on its reserved lane."""

        return await self._submit_and_observe(
            ManagerResourceLane.FINALIZATION_DEADLINE,
            owner_identity,
            operation,
            args,
            kwargs,
        )

    async def _submit_and_observe(
        self,
        lane: ManagerResourceLane,
        owner_identity: str | tuple[str, str],
        operation: Callable[..., T],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> FinalizationResourceObservation:
        loop = asyncio.get_running_loop()
        completion_accepted = asyncio.Event()

        def enqueue_completion(completion: ManagerResourceCompletion) -> Any:
            delivery = self._on_completion(completion)
            if inspect.isawaitable(delivery):
                return delivery
            # The provider invokes this callback from the worker thread. Wake
            # the observing coroutine through the owning loop's thread-safe
            # scheduling API.
            loop.call_soon_threadsafe(completion_accepted.set)
            return None

        try:
            self._admission.submit(
                lane,
                _ONE_UOW,
                operation,
                *args,
                on_outcome=enqueue_completion,
                owner_identity=owner_identity,
                **kwargs,
            )
        except ManagerResourceCapacityError as error:
            return FinalizationResourceObservation(
                lane=lane,
                owner_identity=owner_identity,
                state=FinalizationResourceState.SATURATED,
                saturation_reason=error.reason,
                blocked_resources=error.blocked_resources,
            )

        try:
            await asyncio.wait_for(
                completion_accepted.wait(),
                timeout=self._observation_seconds[lane],
            )
        except TimeoutError:
            return FinalizationResourceObservation(
                lane=lane,
                owner_identity=owner_identity,
                state=FinalizationResourceState.OUTSTANDING,
            )
        return FinalizationResourceObservation(
            lane=lane,
            owner_identity=owner_identity,
            state=FinalizationResourceState.OBSERVED,
        )
