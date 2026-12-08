"""Adapt complete synchronous Outbox UoW ports to async Outbox ports.

The claim and settlement callables each run as one bounded-executor
operation. The asynchronous transport port remains outside this adapter and
must never run in a database worker. Normal persistence, retry policy and
executor sizing stay in their existing owners. The separate D-19 wrapper binds
TV2's actual claim, read-only claim reconciliation and finish operations through
managed DB admission; it does not add a repair scanner or retry policy.

Claim and transport-outcome values crossing the thread boundary must be
immutable and detached data, never a live Session or attached ORM object. If a
claim caller is cancelled and its worker commits later, the abandoned wait is
not resumed and that late claim is deliberately not dispatched; recovery stays
with the existing lease expiry and fenced re-claim path.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar
from uuid import UUID, uuid4

from gpu_marketplace.manager.bounded_executor import (
    BoundedExecutor,
    OperationHandle,
)
from gpu_marketplace.manager.outbox import ClaimOneCommitted, Settle
from gpu_marketplace.manager.repair_discovery_ports import RepairDiscoveryBatch
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.outbox_delivery import (
    FencedClaim,
    OutboxDelivery,
    SettlementDecision,
    SettlementResult,
    reported_settlement_operation,
)

from gpu_marketplace.repositories.outbox_repair import (
    PostgresOutboxRepair,
    RepairClaimCommitUnknown,
    RepairClaimed,
    RepairClaimResult,
    RepairFinishResult,
    RepairFinishExpectation,
    RepairFinishReconciled,
    RepairReconciled,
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
    rollback, or a known transaction outcome. The normal Outbox adapter never
    retries or reconciles an operation; the D-19 surface exposes only TV2's
    explicit read-only claim reconciliation operation.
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

    def _submit_managed_db(self, operation, *, owner_identity):
        return self._submit_managed(operation, owner_identity=owner_identity, database=True)

    def _submit_managed(
        self,
        operation: Callable[..., Any],
        *,
        owner_identity: tuple[str, str],
        database: bool,
    ) -> tuple[
        OperationHandle[Any],
        asyncio.Future[tuple[ManagerResourceCompletion, BaseException | None]],
    ]:
        if self._resource_admission is None:
            raise ValueError("D-19 repair operations require managed DB admission")
        assert self._on_outcome is not None
        loop = asyncio.get_running_loop()
        delivered: asyncio.Future[
            tuple[ManagerResourceCompletion, BaseException | None]
        ] = loop.create_future()

        def observe(completion: ManagerResourceCompletion) -> None:
            try:
                if completion.operation.owner_identity != owner_identity:
                    raise ManagerResourceOutcomeDeliveryError(
                        unresolved_completions=(completion,),
                        unresolved_owner_identities=(owner_identity,),
                    )
                current = self._resource_admission.snapshot()
                unresolved_ids = {
                    item.operation.operation_id
                    for item in current.unresolved_db_ownership
                }
                if completion.operation.operation_id in unresolved_ids:
                    raise ManagerResourceOutcomeDeliveryError(
                        unresolved_operations=(completion.operation,),
                        unresolved_completions=(completion,),
                    )
                result = self._on_outcome(completion)
                if inspect.isawaitable(result):
                    if isinstance(result, asyncio.Future):
                        result.cancel()
                    close = getattr(result, "close", None)
                    if callable(close):
                        close()
                    raise TypeError(
                        "Manager operation outcome observers must be synchronous"
                    )
            except BaseException as error:
                delivered.set_result((completion, error))
                raise
            delivered.set_result((completion, None))

        submit = (self._resource_admission.submit_db if database
                  else self._resource_admission.submit_non_db)
        handle = submit(
            ManagerResourceLane.OUTBOX,
            _OUTBOX_RESOURCES if database else ManagerResourceVector(1, 0, 1),
            operation,
            on_outcome=observe,
            owner_identity=owner_identity,
        )
        return handle, delivered

    @staticmethod
    async def _wait_managed_db(
        handle: OperationHandle[Any],
        delivered: asyncio.Future[
            tuple[ManagerResourceCompletion, BaseException | None]
        ],
    ) -> Any:
        try:
            result = await handle.wait()
        except asyncio.CancelledError:
            # Accepted UoWs and their completion owner remain with admission;
            # cancellation never waits here or turns into dispatch permission.
            raise
        except BaseException as primary_error:
            _completion, delivery_error = await asyncio.shield(delivered)
            if delivery_error is not None:
                primary_error.add_note(
                    "D-19 outcome delivery also failed "
                    f"({type(delivery_error).__name__}); primary operation error preserved."
                )
            raise

        _completion, delivery_error = await asyncio.shield(delivered)
        if delivery_error is not None:
            raise delivery_error
        return result

    def wrap_dispatch(self, dispatch):
        """Run the trusted HTTP adapter in this owner's bounded, DB-free worker.

        Its worker-local resolver is killable/reaped on timeout. Cancellation
        cannot release an accepted HTTP worker, or authorize another DB UoW.
        """
        from gpu_marketplace.manager.outbox_http import (
            SimulatorDispatchHttpAdapter, DispatchObservation, DispatchObservationKind,
        )
        from gpu_marketplace.manager.outbox_runtime import DispatchDeadlineElapsed
        from gpu_marketplace.manager.signer_http import _owned_getaddrinfo
        if self._resource_admission is None or type(dispatch) is not SimulatorDispatchHttpAdapter:
            raise TypeError("managed dispatch requires the trusted Simulator HTTP adapter")

        async def send(claim):
            if type(claim) not in {FencedClaim, RepairClaimed}:
                raise TypeError("dispatch requires a known committed claim")
            manager_loop = asyncio.get_running_loop()

            async def check_authority():
                # Admission state belongs to the Manager loop. An operation
                # accepted before a pool-wide cleanup/delivery failure cannot
                # bypass that closed gate merely by waiting in the executor.
                snapshot = self._resource_admission.snapshot()
                if snapshot.db_admissions_closed or snapshot.unresolved_outcome_deliveries:
                    raise ManagerResourceAdmissionClosedError("Outbox HTTP authority closed before execution")

            def operation():
                async def exchange():
                    permission = asyncio.run_coroutine_threadsafe(check_authority(), manager_loop)
                    await asyncio.wrap_future(permission)
                    # Recheck after executor queueing, immediately before HTTP.
                    now = datetime.now(timezone.utc)
                    if now >= claim.hard_deadline_at:
                        return DispatchDeadlineElapsed()
                    if now >= claim.lease_until:
                        # A lease timeout is not the persisted Job deadline.
                        # Let the existing fenced retry/lease recovery decide;
                        # never exhaust a live Job or send using expired authority.
                        return DispatchObservation(DispatchObservationKind.RETRYABLE)
                    return await dispatch(claim)
                with asyncio.Runner() as runner:
                    runner.get_loop().getaddrinfo = _owned_getaddrinfo
                    return runner.run(exchange())
            handle, delivered = self._submit_managed(
                operation, owner_identity=("outbox_http", str(claim.event_id)), database=False,
            )
            return await self._wait_managed_db(handle, delivered)
        return send

    def wrap_repair(self, repair: PostgresOutboxRepair) -> ManagedOutboxRepairOperations:
        """Bind the actual D-19 provider's UoWs to this canonical admission owner.

        The returned operations do not create a due-work scanner, dispatch
        policy, repair backoff or polling loop. Callers can dispatch only a
        ``RepairClaimed`` returned by the claim operation; unknown COMMIT is
        exposed as its identity-only typed result for read-only reconciliation.
        """

        if self._resource_admission is None:
            raise ValueError("D-19 repair operations require managed DB admission")
        if type(repair) is not PostgresOutboxRepair:
            raise TypeError("repair must be the trusted PostgresOutboxRepair provider")
        return ManagedOutboxRepairOperations(self, repair)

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
            if self._resource_admission is not None:
                identity = ("outbox_claim", str(uuid4()))
                handle, delivered = self._submit_managed_db(
                    operation, owner_identity=identity
                )
                return await self._wait_managed_db(handle, delivered)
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

    def wrap_fenced_delivery(self, delivery: OutboxDelivery) -> ManagedOutboxFenceOperations:
        """Bind TV2's split due-hint and fenced-candidate UoWs to this owner.

        This seam deliberately refuses the transition-era provider until both
        operations are present. It never falls back to ``claim_one``. Each
        method invocation gets its own admission operation and one-shot
        cleanup sink; HTTP remains outside these DB operations.
        """
        if self._resource_admission is None:
            raise ValueError(
                "fenced Outbox delivery requires managed DB resource admission"
            )
        if type(delivery) is not OutboxDelivery:
            raise TypeError("delivery must be the trusted OutboxDelivery provider")
        return ManagedOutboxFenceOperations(self, delivery)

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
            if self._resource_admission is not None:
                identity = ("outbox_settlement", str(uuid4()))
                handle, delivered = self._submit_managed_db(
                    lambda report: operation(report, claim, outcome),
                    owner_identity=identity,
                )
                await self._wait_managed_db(handle, delivered)
                return
            handle = self._submit(operation, claim, outcome)
            await handle.wait()

        return settle


class ManagedOutboxRepairOperations:
    """Operation-bound ``submit_db`` wrapper around TV2's D-19 provider."""

    def __init__(
        self,
        adapter: OutboxExecutorAdapter[Any, Any],
        repair: PostgresOutboxRepair,
    ) -> None:
        self._adapter = adapter
        self._repair = repair

    async def discover_due_repairs(
        self, *, cursor: UUID | None, max_jobs: int
    ) -> RepairDiscoveryBatch:
        """Bind D-IF-05 hints to the same owner; hints never authorize HTTP.

        The SQL provider is external (#166). Until it lands, fail before any
        admission rather than fabricate an empty batch or cleanup evidence.
        """
        if cursor is not None and type(cursor) is not UUID:
            raise ValueError("cursor must be a UUID or None")
        if type(max_jobs) is not int or max_jobs < 1:
            raise ValueError("max_jobs must be a positive integer")
        discover = getattr(self._repair, "discover_due_repairs", None)
        if not callable(discover):
            raise RuntimeError("D-19 discovery provider is not available")

        def operation(report):
            return discover(cursor=cursor, max_jobs=max_jobs, report=report)

        handle, delivered = self._adapter._submit_managed_db(
            operation, owner_identity=("d19-discovery", str(cursor) if cursor else "initial")
        )
        batch = await self._adapter._wait_managed_db(handle, delivered)
        if type(batch) is not RepairDiscoveryBatch:
            raise TypeError("D-19 discovery returned an invalid batch")
        return batch.validate_for_request(cursor=cursor, max_jobs=max_jobs)

    async def claim_repair_resend(self, job_id: UUID | str) -> RepairClaimResult:
        def operation(report: Callable[..., Any]) -> RepairClaimResult:
            return self._repair.claim_repair_resend(job_id, report=report)

        handle, delivered = self._adapter._submit_managed_db(
            operation,
            owner_identity=("d19-claim", str(job_id)),
        )
        return await self._adapter._wait_managed_db(handle, delivered)

    async def reconcile_repair_claim(
        self,
        uncertain: RepairClaimCommitUnknown,
    ) -> RepairReconciled:
        if type(uncertain) is not RepairClaimCommitUnknown:
            raise TypeError("uncertain must be an exact RepairClaimCommitUnknown")

        def operation(report: Callable[..., Any]) -> RepairReconciled:
            return self._repair.reconcile_repair_claim(uncertain, report=report)

        handle, delivered = self._adapter._submit_managed_db(
            operation,
            owner_identity=("d19-reconcile-claim", str(uncertain.event_id)),
        )
        return await self._adapter._wait_managed_db(handle, delivered)

    async def finish_repair_resend(
        self,
        event_id: UUID | str,
        observed_repair_version: int,
        owner: str,
        next_repair_at: datetime | None,
    ) -> RepairFinishResult:
        def operation(report: Callable[..., Any]) -> RepairFinishResult:
            return self._repair.finish_repair_resend(
                event_id,
                observed_repair_version,
                owner,
                next_repair_at,
                report=report,
            )

        handle, delivered = self._adapter._submit_managed_db(
            operation,
            owner_identity=("d19-finish", str(event_id)),
        )
        return await self._adapter._wait_managed_db(handle, delivered)

    async def reconcile_repair_finish(
        self, expected: RepairFinishExpectation,
    ) -> RepairFinishReconciled:
        """Observe only the retained finish expectation; never resend or retry."""
        if type(expected) is not RepairFinishExpectation:
            raise TypeError("expected must be an exact RepairFinishExpectation")

        def operation(report):
            return self._repair.reconcile_repair_finish(expected, report=report)

        handle, delivered = self._adapter._submit_managed_db(
            operation, owner_identity=("d19-reconcile-finish", str(expected.event_id))
        )
        result = await self._adapter._wait_managed_db(handle, delivered)
        if type(result) is not RepairFinishReconciled or result.expected != expected:
            raise TypeError("D-19 finish reconciliation returned an invalid identity")
        return result


class ManagedOutboxFenceOperations:
    """The two TV2 Outbox fence operations, each with independent ownership."""

    def __init__(
        self, adapter: OutboxExecutorAdapter[Any, Any], delivery: OutboxDelivery
    ) -> None:
        locate_due = getattr(delivery, "locate_due", None)
        claim_candidate = getattr(delivery, "claim_candidate", None)
        if not callable(locate_due):
            raise TypeError("OutboxDelivery.locate_due provider operation is required")
        if not callable(claim_candidate):
            raise TypeError("OutboxDelivery.claim_candidate provider operation is required")
        self._adapter = adapter
        self._locate_due = locate_due
        self._claim_candidate = claim_candidate

    async def locate_due(self, *, after, bound: int):
        """Read one bounded detached hint batch with a fresh cleanup sink."""
        if type(bound) is not int or bound < 1:
            raise ValueError("bound must be a positive integer")

        def operation(report):
            return self._locate_due(report, after=after, bound=bound)

        handle, delivered = self._adapter._submit_managed_db(
            operation, owner_identity=("outbox-locate-due", str(uuid4()))
        )
        return await self._adapter._wait_managed_db(handle, delivered)

    async def claim_candidate(self, candidate):
        """Fence and claim one detached hint using a new operation-bound sink."""
        event_id = getattr(candidate, "event_id", None)
        attempt_id = getattr(candidate, "attempt_id", None)
        if type(event_id) is not UUID or type(attempt_id) is not UUID:
            raise TypeError("due candidate requires UUID event and attempt identities")

        def operation(report):
            return self._claim_candidate(candidate, report)

        handle, delivered = self._adapter._submit_managed_db(
            operation,
            owner_identity=(
                "outbox-claim-candidate",
                f"{event_id}:{attempt_id}",
            ),
        )
        return await self._adapter._wait_managed_db(handle, delivered)
