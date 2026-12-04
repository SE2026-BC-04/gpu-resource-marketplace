"""Fail-closed dependency composition for the Manager Phase 2 runtime.

This module defines the fail-closed composition boundary and concrete Scheduler
and Outbox runner wiring. Runtime sizes, signer proof, readiness operations,
Finalization outcome ownership, and process activation remain injected. The
merged UoW reporter and admission provider supply operation-bound cleanup
evidence; test probes are not Phase 2 readiness.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol, TypeVar
from uuid import UUID

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.manager.allocation_ports import (
    Allocated,
    AllocationOutcome,
    Blocked,
    CommitOutcomeUnknown,
    Noop,
    SignerReadiness,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, OperationHandle
from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.finalization_resource_adapter import FinalizationResourceAdapter
from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)
from gpu_marketplace.manager.outbox import Dispatch
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.outbox_http import (
    SimulatorDispatchHttpAdapter,
    decide_dispatch_observation,
)
from gpu_marketplace.manager.scheduler import WaitForInterval
from gpu_marketplace.manager.scheduler_runtime import create_scheduler_group_runner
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
from gpu_marketplace.repositories.allocation import PostgresAllocationTransaction
from gpu_marketplace.repositories.allocation_discovery import PostgresListingDiscovery
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationNotCommitted,
    AllocationUnknown,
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
logger = logging.getLogger(__name__)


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

    def create_simulator_outbox_runner(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        owner: str,
        lease: timedelta,
        scan_limit: int,
        base_url: str,
        config: ManagerPhase2Config,
        max_request_bytes: int,
        max_response_bytes: int,
        consume: Callable[[SettlementResult], None],
        wait_for_interval: WaitForInterval | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> GroupRunner:
        """Compose TV2's real Outbox provider with the authenticated HTTP port.

        Byte limits are explicit runtime inputs. The operation owner must
        consume settlement results and preserve CommitOutcomeUnknown; this
        composition does not manufacture a settlement decision from a missing
        claim result. ``consume`` is the settlement business-outcome path; the
        composition-wide observer also receives the typed completion and must
        not repeat settlement work (or must deduplicate by operation_id).
        """

        delivery = OutboxDelivery(
            unit_of_work,
            owner=owner,
            lease=lease,
            scan_limit=scan_limit,
        )
        dispatch = SimulatorDispatchHttpAdapter(
            base_url=base_url,
            config=config,
            max_request_bytes=max_request_bytes,
            max_response_bytes=max_response_bytes,
        )
        return self.create_outbox_runner(
            delivery=delivery,
            dispatch=dispatch,
            decide=decide_dispatch_observation,
            consume=consume,
            wait_for_interval=wait_for_interval,
            monotonic_clock=monotonic_clock,
        )

    def create_postgres_scheduler_runner(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        signer_for_worker: Callable[[UUID], SignerReadiness | None],
        max_listings: int,
        initial_scan_immediately: bool,
        scan_interval_seconds: float,
        is_transient_failure: Callable[[Exception], bool],
        wait_for_interval: WaitForInterval | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> GroupRunner:
        """Build the production Scheduler runner from the landed PostgreSQL ports.

        Runtime bounds, startup timing, transient classification and signer proof
        are explicit dependencies. Missing, malformed, or mismatched readiness
        skips only that Listing and advances the bounded cursor; it never fabricates
        G1 readiness. TX-ALLOCATE's unknown COMMIT is reconciled with its original
        four identities before the cursor advances.
        The runner consumes its handle result; the composition-wide completion
        observer must not repeat allocation reconciliation (or must deduplicate
        by operation_id).
        """
        if type(max_listings) is not int or max_listings < 1:
            raise ValueError("max_listings must be a positive integer")
        if not callable(signer_for_worker):
            raise TypeError("a trusted signer-readiness provider is required")
        cursor: UUID | None = None

        async def cycle() -> None:
            nonlocal cursor
            batch = await self.scheduler.submit_listing_discovery(
                unit_of_work,
                cursor=cursor,
                max_listings=max_listings,
            ).wait()
            if type(batch) is not ListingDiscoveryBatch:
                raise TypeError("Listing discovery returned an invalid batch")
            if batch.starting_cursor != cursor:
                raise ValueError("Listing discovery returned a mismatched cursor")
            if len(batch.locators) > max_listings:
                raise ValueError("Listing discovery exceeded its injected bound")

            inspected = 0
            for locator in batch.locators:
                if type(locator) is not ListingLocator:
                    raise TypeError("Listing discovery returned an invalid locator")
                signer = signer_for_worker(locator.worker_id)
                if (
                    type(signer) is not SignerReadiness
                    or signer.worker_id != locator.worker_id
                ):
                    logger.info("manager_scheduler_signer_readiness_unavailable")
                    inspected += 1
                    cursor = batch.cursor_after(inspected)
                    continue
                outcome = await self.scheduler.submit_allocation_transaction(
                    unit_of_work,
                    listing_id=locator.listing_id,
                    signer=signer,
                ).wait()
                if type(outcome) is CommitOutcomeUnknown:
                    resolved = await self.scheduler.submit_allocation_reconciliation(
                        unit_of_work,
                        expected=(
                            outcome.listing_id,
                            outcome.job_id,
                            outcome.attempt_id,
                            outcome.event_id,
                        ),
                    ).wait()
                    if type(resolved) is AllocationUnknown:
                        raise RuntimeError(
                            "TX-ALLOCATE durable state remains unresolved; Scheduler stopped"
                        )
                    if type(resolved) not in {AllocationCommitted, AllocationNotCommitted}:
                        raise TypeError("allocation reconciliation returned an invalid result")
                    if type(resolved) is AllocationCommitted and (
                        resolved.job_id,
                        resolved.attempt_id,
                        resolved.event_id,
                    ) != (
                        outcome.job_id,
                        outcome.attempt_id,
                        outcome.event_id,
                    ):
                        raise RuntimeError(
                            "TX-ALLOCATE reconciliation returned a different operation"
                        )
                elif type(outcome) not in {Allocated, Blocked, Noop}:
                    raise TypeError("TX-ALLOCATE returned an invalid outcome")

                inspected += 1
                cursor = batch.cursor_after(inspected)

        return create_scheduler_group_runner(
            cycle=cycle,
            initial_scan_immediately=initial_scan_immediately,
            scan_interval_seconds=scan_interval_seconds,
            is_transient_failure=is_transient_failure,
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

    def submit_allocation_transaction(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        listing_id: UUID,
        signer: SignerReadiness,
    ) -> OperationHandle[AllocationOutcome]:
        """Run the real TX-ALLOCATE provider with this operation's report sink.

        The provider's current API does not expose a report keyword. The
        operation-bound UoW wrapper forwards the admission owner's sink to its
        write call without changing TV2's transaction contract.
        """

        def allocate(report_sink: UowCleanupReportSink) -> AllocationOutcome:
            operation_uow = _OperationBoundReadUnitOfWork(
                unit_of_work, report_sink
            )
            return PostgresAllocationTransaction(
                operation_uow
            ).allocate_one_listing(listing_id, signer)

        return self.submit(allocate)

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
    """Forward one operation-bound sink into the shared UoW read or write."""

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

    def write(self, operation, *, report=None):
        if report is not None:
            raise ValueError("the operation-bound cleanup report cannot be replaced")
        return self._unit_of_work.write(operation, report=self._report_sink)
