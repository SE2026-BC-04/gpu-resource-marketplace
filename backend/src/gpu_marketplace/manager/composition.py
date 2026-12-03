"""Fail-closed dependency composition for the Manager Phase 2 runtime.

This module defines injection boundaries only. It does not instantiate the
production ``PostgresUnitOfWork``, readiness query, or Scheduler/Finalization
business ports. The merged UoW reporter and admission provider supply
operation-bound cleanup evidence; trusted factories must pass actual
report-aware ports into these adapters. A test probe is not Phase 2 readiness.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol, TypeVar
from uuid import UUID

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, OperationHandle
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.finalization_resource_adapter import FinalizationResourceAdapter
from gpu_marketplace.manager.listing_discovery_ports import ListingDiscoveryBatch
from gpu_marketplace.manager.outbox import Dispatch, WaitForInterval
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.outbox_runtime import (
    DispatchDeadlineElapsed,
    create_outbox_group_runner,
    guard_outbox_dispatch_deadline,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionState,
    ManagerResourceLane,
    ManagerResourceVector,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Exhausted,
    FencedClaim,
    OutboxDelivery,
    SettlementDecision,
    SettlementResult,
)
from gpu_marketplace.repositories.allocation_discovery import PostgresListingDiscovery
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationReconciliation,
    PostgresAllocationReconciliation,
)
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork
from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroup,
    ManagerSupervisor,
)

TransportOutcomeT = TypeVar("TransportOutcomeT")


class ManagerPhase2ReadinessProbe(Protocol):
    """Legacy direct readiness callable for isolated prebuilt-runner tests.

    This callable shape is accepted only by ManagerRuntimeComposition when
    isolated_test_only is true. Production readiness is a synchronous
    ManagerPhase2ReadinessOperation passed to ManagerReadinessResourceAdapter,
    which submits it through the canonical DB-ownership admission port.
    """

    def __call__(self) -> Awaitable[None]: ...



class ManagerPhase2ReadinessOperation(Protocol):
    """Trusted synchronous readiness UoW that publishes its cleanup report."""

    def __call__(self, report_sink: UowCleanupReportSink, /) -> None: ...


class ManagerRuntimeLifecycle(Protocol):
    """Own resource cleanup before startup or around a drained Supervisor."""

    async def run(self, supervisor: ManagerSupervisor) -> None: ...

    async def cleanup_before_start(self) -> None: ...


class ManagerCompositionError(RuntimeError):
    """Safe diagnostic for incomplete or invalid Manager wiring."""

    def __init__(
        self,
        *,
        missing_dependencies: tuple[str, ...] = (),
        invalid_dependencies: tuple[str, ...] = (),
    ) -> None:
        self.missing_dependencies = missing_dependencies
        self.invalid_dependencies = invalid_dependencies
        details: list[str] = []
        if missing_dependencies:
            details.append("missing: " + ", ".join(missing_dependencies))
        if invalid_dependencies:
            details.append("invalid: " + ", ".join(invalid_dependencies))
        super().__init__(
            "Manager Phase 2 composition is incomplete ("
            + "; ".join(details)
            + ")"
        )


@dataclass(frozen=True, slots=True)
class ManagerRuntimeComposition:
    """Injected dependencies required before any Phase 2 business loop starts.

    The finalization runner is injected under
    ``INBOX_VERIFICATION_FINALIZATION_DEADLINE`` when Agent A's adapter is
    available. The composition root never substitutes a production no-op.
    Callable validation does not attest that injected ports implement the
    accepted native database contract; production activation remains gated.
    """

    group_runners: Mapping[ManagerGroup, GroupRunner] | None = None
    phase2_readiness_probe: ManagerPhase2ReadinessProbe | None = None
    resource_lifecycle: ManagerRuntimeLifecycle | None = None
    isolated_test_only: bool = False

    def build_supervisor(
        self,
        *,
        stop_event: asyncio.Event,
    ) -> ManagerSupervisor:
        missing: list[str] = []
        invalid: list[str] = []
        normalized: dict[ManagerGroup, GroupRunner] = {}

        if isinstance(self.group_runners, Mapping):
            for key in self.group_runners:
                if not isinstance(key, ManagerGroup):
                    invalid.append("group_runners")
                    break
            for group in ManagerGroup:
                runner = self.group_runners.get(group)
                if runner is None:
                    missing.append(group.value)
                elif not callable(runner):
                    invalid.append(group.value)
                else:
                    normalized[group] = runner
        else:
            missing.extend(group.value for group in ManagerGroup)

        if self.phase2_readiness_probe is None:
            missing.append("phase2_readiness_probe")
        elif not callable(self.phase2_readiness_probe):
            invalid.append("phase2_readiness_probe")

        lifecycle = self.resource_lifecycle
        if lifecycle is None:
            missing.append("resource_lifecycle")
        elif not callable(getattr(lifecycle, "run", None)) or not callable(
            getattr(lifecycle, "cleanup_before_start", None)
        ):
            invalid.append("resource_lifecycle")

        if missing or invalid:
            raise ManagerCompositionError(
                missing_dependencies=tuple(sorted(set(missing))),
                invalid_dependencies=tuple(sorted(set(invalid))),
            )

        if self.isolated_test_only is not True:
            raise ManagerCompositionError(invalid_dependencies=("prebuilt_runners_test_only",))

        return ManagerSupervisor(runners=normalized, stop_event=stop_event)


class SharedExecutorManagerLifecycle:
    """Adapt Agent B's injected bounded executor to Manager lifecycle ownership.

    The executor is constructed and sized by its owner. This adapter reuses
    the existing SupervisorExecutorLifecycle and never creates a second pool.
    It provides lifecycle ordering only: no per-group admission, deadline
    reservation, or bypass prevention. Production runners need Agent B's
    lane-aware resource provider before this adapter can be part of a
    production composition.
    """

    def __init__(self, executor: BoundedExecutor) -> None:
        self._executor = executor
        self._used = False

    def _claim(self) -> None:
        if self._used:
            raise RuntimeError("Manager resource lifecycle is one-shot")
        self._used = True

    async def run(self, supervisor: ManagerSupervisor) -> None:
        self._claim()
        await SupervisorExecutorLifecycle(supervisor, self._executor).run()

    async def cleanup_before_start(self) -> None:
        """Close an injected executor when composition or preflight fails."""
        self._claim()
        stop_event = asyncio.Event()
        stop_event.set()
        supervisor = ManagerSupervisor(runners={}, stop_event=stop_event)
        await SupervisorExecutorLifecycle(supervisor, self._executor).run()


class AdmissionManagerLifecycle:
    """Own the existing admission provider and its outcome-owner drain.

    Worker drain is not DB-cleanup evidence. Engine disposal is authorized
    only when separate provider and owner barriers prove worker idle, DB
    ownership, outcome delivery, owner termination, registry settlement,
    closed admission, and closed executors. Production operations must publish
    through the merged ``PostgresUnitOfWork`` reporter; this owner never
    manufactures cleanup evidence.
    """

    def __init__(
        self,
        admission: ManagerResourceAdmission,
        outcome_owner_drain: Callable[[], Awaitable[None]],
    ) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if not callable(outcome_owner_drain):
            raise TypeError("outcome owner drain is required")
        self.admission = admission
        self._outcome_owner_drain = outcome_owner_drain
        self._used = False
        self._lifecycle: SupervisorExecutorLifecycle | None = None
        self._outcome_owner_drain_complete = False
        self._outcome_owner_terminated = False

    def engine_disposal_is_safe(self) -> bool:
        if self._lifecycle is None or not self._lifecycle.cleanup_complete:
            return False
        status = self.shutdown_status()
        return all(
            status[key] is True
            for key in (
                "workers_idle",
                "db_ownership_complete",
                "outcome_delivery_complete",
                "outcome_owner_terminated",
                "registry_settled",
                "admission_closed",
                "executors_closed",
            )
        )

    def shutdown_status(self) -> Mapping[str, bool]:
        """Report independent barriers from existing owners, without a new ledger."""
        snapshot = self.admission.snapshot()
        return {
            "workers_idle": snapshot.worker_idle,
            "db_ownership_complete": snapshot.db_ownership_complete,
            "outcome_delivery_complete": (
                snapshot.outcome_delivery_complete
                and self._outcome_owner_drain_complete
            ),
            "outcome_owner_terminated": self._outcome_owner_terminated,
            "registry_settled": snapshot.registry_complete,
            "admission_closed": (
                snapshot.db_admissions_closed
                and snapshot.lifecycle is not ManagerResourceAdmissionState.ACCEPTING
            ),
            "executors_closed": all(
                executor.snapshot().lifecycle.value == "closed"
                for executor in self.admission.executors
            ),
        }

    async def run(self, supervisor: ManagerSupervisor) -> None:
        if self._used:
            raise RuntimeError("Manager resource lifecycle is one-shot")
        self._used = True
        async def drain_owner() -> None:
            self._outcome_owner_drain_complete = False
            self._outcome_owner_terminated = False
            await self._outcome_owner_drain()
            # The trusted owner contract requires it to join all child work.
            # Keep delivery and termination as separate lifecycle evidence.
            self._outcome_owner_drain_complete = True
            self._outcome_owner_terminated = True

        self._lifecycle = SupervisorExecutorLifecycle(
            supervisor,
            resource_admission=self.admission,
            outcome_owner_drain=drain_owner,
        )
        await self._lifecycle.run()

    async def cleanup_before_start(self) -> None:
        stop_event = asyncio.Event()
        stop_event.set()
        await self.run(ManagerSupervisor(runners={}, stop_event=stop_event))


class AdmissionManagerComposition:
    """Construct each group with the same owner used by lifecycle cleanup.

    Factories must use the supplied owner for every managed DB operation;
    arbitrary closures cannot be inspected to prove that contract. The
    production factories must construct real UoW-backed ports; isolated tests
    may supply synthetic cleanup reports only.
    """

    def __init__(
        self,
        *,
        admission: ManagerResourceAdmission,
        runner_factories: Mapping[
            ManagerGroup, Callable[[ManagerOwnedResources], GroupRunner]
        ],
        phase2_readiness_operation: ManagerPhase2ReadinessOperation,
        outcome_owner_drain: Callable[[], Awaitable[None]],
        on_outcome: Callable,
        candidate_observation_seconds: float,
        deadline_observation_seconds: float,
    ) -> None:
        self.resource_lifecycle = AdmissionManagerLifecycle(
            admission, outcome_owner_drain
        )
        self._runner_factories = runner_factories
        self.resources = ManagerOwnedResources(
            admission, on_outcome, candidate_observation_seconds,
            deadline_observation_seconds, phase2_readiness_operation,
        )
        self.phase2_readiness_probe = self.resources.readiness_probe

    def build_supervisor(self, *, stop_event: asyncio.Event) -> ManagerSupervisor:
        if not isinstance(self._runner_factories, Mapping):
            raise ManagerCompositionError(
                missing_dependencies=tuple(group.value for group in ManagerGroup)
            )
        missing = tuple(
            group.value for group in ManagerGroup
            if not callable(self._runner_factories.get(group))
        )
        if missing:
            raise ManagerCompositionError(missing_dependencies=missing)
        if set(self._runner_factories) != set(ManagerGroup):
            raise ManagerCompositionError(invalid_dependencies=("runner_factories",))
        runners = {
            group: self._runner_factories[group](self.resources)
            for group in ManagerGroup
        }
        invalid_runners = tuple(
            group.value for group, runner in runners.items() if not callable(runner)
        )
        if invalid_runners:
            raise ManagerCompositionError(invalid_dependencies=invalid_runners)
        # This is the trusted-factory production seam. Do not route it through
        # ManagerRuntimeComposition's explicitly test-only prebuilt-runner path.
        return ManagerSupervisor(runners=runners, stop_event=stop_event)


class ManagerOwnedResources:
    """Adapters constructed together against one owner for trusted factories.

    Factory code can ignore its inputs; Python cannot prove otherwise. This
    object binds the provided ports but does not attest that a factory uses them.
    """

    def __init__(
        self, admission, on_outcome, candidate_seconds, deadline_seconds,
        phase2_readiness_operation: ManagerPhase2ReadinessOperation,
    ):
        self._admission = admission
        self._on_outcome = on_outcome
        self.readiness_probe = ManagerReadinessResourceAdapter(
            admission, phase2_readiness_operation
        )
        self.scheduler = SchedulerResourceAdapter(admission, on_outcome)
        self.outbox = OutboxExecutorAdapter(
            resource_admission=admission, on_outcome=on_outcome,
        )
        self.finalization = FinalizationResourceAdapter(
            admission=admission, on_completion=on_outcome,
            candidate_observation_seconds=candidate_seconds,
            deadline_observation_seconds=deadline_seconds,
        )

    def create_outbox_runner(
        self,
        *,
        delivery: OutboxDelivery,
        dispatch: Dispatch[FencedClaim, TransportOutcomeT],
        decide: Callable[[FencedClaim, TransportOutcomeT], SettlementDecision],
        consume: Callable[[SettlementResult], None],
        wait_for_interval: WaitForInterval | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> GroupRunner:
        """Wire TV2's committed Outbox adapter through this composition owner.

        Trusted production factories supply the configured delivery and
        dispatch ports. The claim and settlement UoWs use this owner's
        ``submit_db`` adapter; the pre-send deadline guard suppresses transport
        at equality and settles it as ``Exhausted``. No lease, scan or retry
        parameters are selected here.
        """

        guarded_dispatch = guard_outbox_dispatch_deadline(dispatch)

        def decide_with_deadline(
            claim: FencedClaim,
            outcome: TransportOutcomeT | DispatchDeadlineElapsed,
        ) -> SettlementDecision:
            if isinstance(outcome, DispatchDeadlineElapsed):
                return Exhausted()
            return decide(claim, outcome)

        claim_one, settle = self.outbox.wrap_delivery(
            delivery,
            decide=decide_with_deadline,
            consume=consume,
        )
        return create_outbox_group_runner(
            claim_one_committed=claim_one,
            dispatch=guarded_dispatch,
            settle=settle,
            wait_for_interval=wait_for_interval,
            monotonic_clock=monotonic_clock,
        )



class ManagerReadinessResourceAdapter:
    """Run the readiness UoW through the same owner before starting runners."""

    def __init__(
        self,
        admission: ManagerResourceAdmission,
        operation: ManagerPhase2ReadinessOperation,
    ) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if not callable(operation):
            raise TypeError("phase 2 readiness operation must be callable")
        self._admission = admission
        self._operation = operation

    async def __call__(self) -> None:
        handle = self._admission.submit_db(
            ManagerResourceLane.SCHEDULER,
            ManagerResourceVector(1, 1, 1),
            self._operation,
            on_outcome=lambda _completion: None,
        )
        await handle.wait()


class SchedulerResourceAdapter:
    """Scheduler UoW submit port bound to the composition's admission owner."""

    def __init__(self, admission: ManagerResourceAdmission, on_outcome: Callable) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if not callable(on_outcome):
            raise TypeError("on_outcome must be callable")
        self._admission = admission
        self._on_outcome = on_outcome

    def submit(self, operation, /, *args, **kwargs):
        return self._admission.submit_db(
            ManagerResourceLane.SCHEDULER,
            ManagerResourceVector(1, 1, 1),
            operation,
            *args,
            on_outcome=self._on_outcome,
            **kwargs,
        )

    def submit_listing_discovery(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        cursor: UUID | None,
        max_listings: int,
    ) -> OperationHandle[ListingDiscoveryBatch]:
        """Run the landed Listing discovery adapter with this operation's sink."""

        def discover(report_sink: UowCleanupReportSink) -> ListingDiscoveryBatch:
            read_uow = _OperationBoundReadUnitOfWork(unit_of_work, report_sink)
            return PostgresListingDiscovery(read_uow).discover_listings(
                cursor=cursor,
                max_listings=max_listings,
            )

        return self.submit(discover)

    def submit_allocation_reconciliation(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        expected: tuple[UUID, UUID, UUID, UUID],
    ) -> OperationHandle[AllocationReconciliation]:
        """Run the landed read-only allocation graph adapter with its sink."""

        def reconcile(
            report_sink: UowCleanupReportSink,
        ) -> AllocationReconciliation:
            read_uow = _OperationBoundReadUnitOfWork(unit_of_work, report_sink)
            return PostgresAllocationReconciliation(read_uow).reconcile_allocation(
                expected=expected,
            )

        return self.submit(reconcile)


class _OperationBoundReadUnitOfWork:
    """Forward the admission owner's one-operation sink into shared UoW reads."""

    def __init__(
        self,
        unit_of_work: PostgresUnitOfWork,
        report_sink: UowCleanupReportSink,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._report_sink = report_sink

    def read(self, operation, *, report=None):
        if report is not None:
            raise ValueError("the operation-bound cleanup report cannot be replaced")
        return self._unit_of_work.read(operation, report=self._report_sink)
