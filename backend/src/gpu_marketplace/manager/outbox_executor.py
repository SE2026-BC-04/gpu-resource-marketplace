"""Adapt complete synchronous Outbox UoW ports to async Outbox ports.

The claim and settlement callables each run as one bounded-executor
operation. The asynchronous transport port remains outside this adapter and
must never run in a database worker. This adapter does not provide persistence,
retry, outcome reconciliation, or production executor sizing.

Claim and transport-outcome values crossing the thread boundary must be
immutable and detached data, never a live Session or attached ORM object. If a
claim caller is cancelled and its worker commits later, the abandoned wait is
not resumed and that late claim is deliberately not dispatched; recovery stays
with the existing lease expiry and fenced re-claim path.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Generic, TypeVar

from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.outbox import ClaimOneCommitted, Settle

ClaimT = TypeVar("ClaimT")
TransportOutcomeT = TypeVar("TransportOutcomeT")


class OutboxExecutorAdapter(Generic[ClaimT, TransportOutcomeT]):
    """Wrap synchronous claim/settlement UoWs for existing async Outbox ports.

    Each port invocation submits its complete synchronous callable exactly
    once. Executor capacity/admission errors and worker failures propagate
    unchanged. Cancellation propagates to the async caller while the injected
    ``BoundedExecutor`` retains the accepted worker and its capacity slot until
    actual completion. Cancellation does not imply worker termination, a
    rollback, or a known transaction outcome; this adapter never retries or
    reconciles an operation.
    """

    def __init__(self, executor: BoundedExecutor) -> None:
        self._executor = executor

    def wrap_claim(
        self,
        operation: Callable[[], ClaimT | None],
    ) -> ClaimOneCommitted[ClaimT]:
        """Return one committed claim as detached immutable data."""

        async def claim_one_committed() -> ClaimT | None:
            handle = self._executor.submit(operation)
            return await handle.wait()

        return claim_one_committed

    def wrap_settlement(
        self,
        operation: Callable[[ClaimT, TransportOutcomeT], None],
    ) -> Settle[ClaimT, TransportOutcomeT]:
        """Adapt one complete settlement using detached immutable values."""

        async def settle(claim: ClaimT, outcome: TransportOutcomeT) -> None:
            handle = self._executor.submit(operation, claim, outcome)
            await handle.wait()

        return settle
