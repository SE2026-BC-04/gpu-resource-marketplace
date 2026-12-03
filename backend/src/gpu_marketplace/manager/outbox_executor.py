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
from typing import Any, Generic, TypeVar

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    OperationHandle,
)
from gpu_marketplace.manager.outbox import ClaimOneCommitted, Settle
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.outbox_delivery import (
    FencedClaim,
    OutboxDelivery,
    SettlementDecision,
    SettlementResult,
    reported_settlement_operation,
)

ClaimT = TypeVar("ClaimT")
TransportOutcomeT = TypeVar("TransportOutcomeT")
_OUTBOX_RESOURCES = ManagerResourceVector(1, 1, 1)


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

    def __init__(
        self,
        executor: BoundedExecutor | None = None,
        *,
        resource_admission: ManagerResourceAdmission | None = None,
        on_outcome: Callable[[ManagerResourceCompletion], Any] | None = None,
        isolated_test_only: bool = False,
    ) -> None:
        """Build a legacy unit-test adapter or a managed OUTBOX lane adapter.

        Managed outcome observers see every completed result/error even when
        the adapter's caller also awaits it. Consumers should route business
        reconciliation through one path or deduplicate by operation identity.
        """

        if resource_admission is None:
            if executor is None:
                raise TypeError("executor is required without resource_admission")
            if isolated_test_only is not True:
                raise ValueError(
                    "raw Outbox executor injection is restricted to isolated tests"
                )
            if on_outcome is not None:
                raise ValueError("on_outcome is only used with resource_admission")
        else:
            if executor is not None:
                raise ValueError(
                    "provide resource_admission or executor, not both"
                )
            if isolated_test_only:
                raise ValueError(
                    "isolated_test_only cannot be combined with managed admission"
                )
            if not callable(on_outcome):
                raise TypeError(
                    "managed Outbox execution requires an on_outcome observer"
                )
        self._executor = executor
        self._resource_admission = resource_admission
        self._on_outcome = on_outcome

    def _submit(
        self,
        operation: Callable[..., Any],
        /,
        *args: Any,
    ) -> OperationHandle[Any]:
        if self._resource_admission is not None:
            assert self._on_outcome is not None
            return self._resource_admission.submit_db(
                ManagerResourceLane.OUTBOX,
                _OUTBOX_RESOURCES,
                operation,
                *args,
                on_outcome=self._on_outcome,
            )
        assert self._executor is not None
        return self._executor.submit(operation, *args)

    def wrap_claim(
        self,
        operation: Callable[..., ClaimT | None],
    ) -> ClaimOneCommitted[ClaimT]:
        """Return one committed claim as detached immutable data.

        With managed admission the operation must accept the operation-bound
        cleanup sink as its first positional argument. The zero-argument form
        is available only through the explicit isolated-test adapter.
        """

        async def claim_one_committed() -> ClaimT | None:
            handle = self._submit(operation)
            return await handle.wait()

        return claim_one_committed

    def wrap_delivery(
        self,
        delivery: OutboxDelivery,
        *,
        decide: Callable[[FencedClaim, TransportOutcomeT], SettlementDecision],
        consume: Callable[[SettlementResult], None],
    ) -> tuple[ClaimOneCommitted[FencedClaim], Settle[FencedClaim, TransportOutcomeT]]:
        """Bind TV2's actual claim and report-aware settlement operations.

        This production wiring is available only through the canonical
        ``submit_db`` owner. Claim cleanup is reported by
        ``delivery.claim_one(report)``; settlement uses TV2's
        ``reported_settlement_operation`` so the same operation-bound sink is
        passed into ``delivery.settle(..., report=report)``. The typed result
        is consumed once inside the accepted worker operation.
        """

        if self._resource_admission is None:
            raise ValueError(
                "OutboxDelivery operations require managed DB resource admission"
            )
        if not isinstance(delivery, OutboxDelivery):
            raise TypeError("delivery must be the managed OutboxDelivery adapter")
        claim = self.wrap_claim(delivery.claim_one)
        settlement = reported_settlement_operation(
            delivery,
            decide=decide,
            consume=consume,
        )
        settle = self.wrap_settlement(settlement)
        return claim, settle

    def wrap_settlement(
        self,
        operation: Callable[..., None],
    ) -> Settle[ClaimT, TransportOutcomeT]:
        """Adapt one complete settlement using detached immutable values.

        With managed admission the operation must accept the operation-bound
        cleanup sink first, followed by the detached claim and transport
        outcome. The legacy no-sink form is isolated-test-only.
        """

        async def settle(claim: ClaimT, outcome: TransportOutcomeT) -> None:
            handle = self._submit(operation, claim, outcome)
            await handle.wait()

        return settle
