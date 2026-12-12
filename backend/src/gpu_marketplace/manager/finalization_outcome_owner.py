"""Canonical completion routing for Manager Finalization UoWs.

The admission callback is the only business-outcome source for managed
Finalization operations. A runner may observe the already-delivered completion
through its ticket, but it never awaits the provider handle as a second outcome
path. Detached T1/T2 completions are handed to a tracked finalization owner while
the shared admission owner is still open.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from gpu_marketplace.manager.resource_admission import (
    ManagerResourceCompletion,
    ManagerResourceOutcomeDeliveryError,
)
from gpu_marketplace.repositories.finalization_contract import CommitOutcomeUnknown

LateFinalizationReconciler = Callable[
    [ManagerResourceCompletion], Awaitable[bool]
]
DetachedCompletionReconciler = Callable[
    [ManagerResourceCompletion], Awaitable[bool]
]


@dataclass(slots=True)
class _CompletionTicket:
    owner_identity: tuple[str, str]
    kind: str
    completion: asyncio.Future[ManagerResourceCompletion]
    detached_reconciler: DetachedCompletionReconciler | None = None
    attached: bool = True


class ManagerFinalizationOutcomeOwner:
    """Route completion callbacks and own detached finalization reconciliation.

    Ticket capacity is bounded by the canonical admission registry capacity.
    The owner retains exact completion objects only while a runner or late
    reconciliation needs them; lifecycle errors expose operation identity and
    typed completion records through the existing admission error contract.
    """

    def __init__(self, *, max_pending: int) -> None:
        if type(max_pending) is not int or max_pending < 1:
            raise ValueError("max_pending must be a positive integer")
        self._max_pending = max_pending
        self._tickets: dict[tuple[str, str], _CompletionTicket] = {}
        self._late_tasks: set[asyncio.Task[None]] = set()
        self._unresolved: dict[int, ManagerResourceCompletion] = {}
        self._reconciler: LateFinalizationReconciler | None = None
        self._fatal_event = asyncio.Event()

    @property
    def fatal_event(self) -> asyncio.Event:
        return self._fatal_event

    @property
    def has_fatal_outcome(self) -> bool:
        return self._fatal_event.is_set()

    def set_late_reconciler(self, reconciler: LateFinalizationReconciler) -> None:
        if not callable(reconciler):
            raise TypeError("late finalization reconciler must be callable")
        if self._reconciler is not None:
            raise RuntimeError("late finalization reconciler is already configured")
        self._reconciler = reconciler

    def register(
        self,
        kind: str,
        *,
        detached_reconciler: DetachedCompletionReconciler | None = None,
    ) -> _CompletionTicket:
        if not isinstance(kind, str) or not kind:
            raise ValueError("operation kind must be a non-empty string")
        if detached_reconciler is not None and not callable(detached_reconciler):
            raise TypeError("detached completion reconciler must be callable")
        if len(self._tickets) + len(self._late_tasks) >= self._max_pending:
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_owner_identities=tuple(
                    ticket.owner_identity for ticket in self._tickets.values()
                )
            )
        identity = (kind, uuid4().hex)
        ticket = _CompletionTicket(
            identity,
            kind,
            asyncio.get_running_loop().create_future(),
            detached_reconciler,
        )
        self._tickets[identity] = ticket
        return ticket

    def receive(self, completion: ManagerResourceCompletion) -> None:
        """Accept one exact provider callback; called synchronously on its loop."""
        identity = completion.operation.owner_identity
        if type(identity) is not tuple or len(identity) != 2:
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=(completion,)
            )
        ticket = self._tickets.get(identity)
        if ticket is None or ticket.completion.done():
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=(completion,),
                unresolved_owner_identities=(identity,),
            )
        ticket.completion.set_result(completion)
        if not ticket.attached:
            self._finish_detached(ticket, completion)

    async def take(self, ticket: _CompletionTicket) -> ManagerResourceCompletion:
        """Consume the callback result without using OperationHandle.wait()."""
        completion = await asyncio.shield(ticket.completion)
        if self._tickets.get(ticket.owner_identity) is ticket:
            self._tickets.pop(ticket.owner_identity, None)
        return completion

    def detach(self, ticket: _CompletionTicket) -> None:
        """Retain an unobserved operation for its finalization owner."""
        if self._tickets.get(ticket.owner_identity) is not ticket:
            return
        ticket.attached = False
        if ticket.completion.done():
            self._finish_detached(ticket, ticket.completion.result())

    def discard_unsubmitted(self, ticket: _CompletionTicket) -> None:
        """Forget a ticket only when admission rejected before accepting work."""
        if ticket.completion.done():
            raise RuntimeError("cannot discard a completed Finalization ticket")
        self._tickets.pop(ticket.owner_identity, None)
        ticket.attached = False

    def _finish_detached(
        self,
        ticket: _CompletionTicket,
        completion: ManagerResourceCompletion,
    ) -> None:
        self._tickets.pop(ticket.owner_identity, None)
        if ticket.kind == "finalization_intent":
            # If the caller was cancelled while T1 ran, T2 was never sent.
            # The composition reconciler closes a positively observed OPEN
            # intent as ROLLED_BACK before this owner releases the identity.
            self._start_reconciliation(completion)
            return
        if ticket.detached_reconciler is not None:
            self._start_reconciliation(completion, ticket.detached_reconciler)
            return
        if ticket.kind == "finalize":
            reconciler = ticket.detached_reconciler or self._reconciler
            if reconciler is None:
                self._retain_unresolved(completion)
                return
            # Every detached T2 outcome must be interpreted by the trusted
            # finalization owner. Known no-effect/rollback results can still
            # require an exact fence close or acknowledgement.
            self._start_reconciliation(completion, reconciler)
            return
        # A detached read or a known finalization result needs no second
        # business action. The callback itself has accepted its exact outcome.

    def _start_reconciliation(
        self,
        completion: ManagerResourceCompletion,
        reconciler: DetachedCompletionReconciler | None = None,
    ) -> asyncio.Task[bool]:
        task = asyncio.create_task(
            self._reconcile(completion, reconciler),
            name="manager:late-finalization-reconciliation",
        )
        self._late_tasks.add(task)
        task.add_done_callback(self._late_tasks.discard)
        return task

    async def reconcile_observed(
        self, completion: ManagerResourceCompletion
    ) -> bool:
        """Track reconciliation before awaiting so caller cancellation cannot lose it."""
        if self._reconciler is None:
            self._retain_unresolved(completion)
            return False
        task = self._start_reconciliation(completion)
        return await asyncio.shield(task)

    async def _reconcile(
        self,
        completion: ManagerResourceCompletion,
        reconciler: DetachedCompletionReconciler | None = None,
    ) -> bool:
        try:
            handler = reconciler or self._reconciler
            if handler is None:
                self._retain_unresolved(completion)
                return False
            reconciled = await handler(completion)
        except BaseException:
            self._retain_unresolved(completion)
            return False
        if reconciled is not True:
            self._retain_unresolved(completion)
            return False
        return True

    def _retain_unresolved(self, completion: ManagerResourceCompletion) -> None:
        self._unresolved[completion.operation.operation_id] = completion
        self._fatal_event.set()

    def mark_unresolved(self, completion: ManagerResourceCompletion) -> None:
        """Fail closed when an observed COMMIT cannot be proven settled."""
        self._retain_unresolved(completion)

    async def drain(self) -> None:
        """Join late reconciliation children and report unresolved outcomes."""
        while self._late_tasks:
            tasks = tuple(self._late_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)
            # gather() may return immediately when these tasks are already
            # complete, starving their queued done callbacks. Remove only the
            # exact snapshot joined above; tasks added meanwhile remain owned.
            self._late_tasks.difference_update(tasks)

        if self._unresolved:
            completions = tuple(
                self._unresolved[key] for key in sorted(self._unresolved)
            )
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=completions
            )

        pending = tuple(ticket for ticket in self._tickets.values())
        if pending:
            completed = tuple(
                ticket.completion.result()
                for ticket in pending
                if ticket.completion.done()
            )
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=completed,
                unresolved_owner_identities=tuple(
                    ticket.owner_identity for ticket in pending
                ),
            )
