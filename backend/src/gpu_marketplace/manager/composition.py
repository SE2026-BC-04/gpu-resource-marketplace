"""Fail-closed dependency composition for the Manager Phase 2 runtime.

This module defines the fail-closed composition boundary and concrete Scheduler,
Outbox, and PostgreSQL Finalization runner wiring. Runtime sizes, signer proof,
readiness operations, and process activation remain injected. The composition
constructs one Finalization outcome owner beside the shared admission provider;
the merged UoW reporter supplies operation-bound cleanup evidence. Test probes
are not Phase 2 readiness.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Protocol, TypeVar
from uuid import UUID, uuid4

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
    UowCleanupReportSink,
)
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
from gpu_marketplace.manager.finalization_resource_adapter import (
    FinalizationResourceAdapter,
    FinalizationResourceState,
)
from gpu_marketplace.manager.finalization_outcome_owner import (
    ManagerFinalizationOutcomeOwner,
)
from gpu_marketplace.manager.finalization import (
    InboxFinalizationCoordinator,
    InboxFinalizationPoller,
)
from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)
from gpu_marketplace.manager.outbox import Dispatch
from gpu_marketplace.manager.outbox_claim_runtime import ManagerOutboxClaimOwner
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.outbox_http import (
    SimulatorDispatchHttpAdapter,
    decide_dispatch_observation,
)
from gpu_marketplace.manager.scheduler import (
    SchedulerRecoveryStopped,
    SchedulerUowRetryExhausted,
    WaitForInterval,
    _wait_for_stop_or_interval,
)
from gpu_marketplace.manager.scheduler_runtime import create_scheduler_group_runner
from gpu_marketplace.manager.outbox_runtime import (
    DispatchDeadlineElapsed,
    create_outbox_group_runner,
    guard_outbox_dispatch_deadline,
)
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    PHASE2_MANAGER_RESOURCE_LANES,
    PHASE3_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceAdmissionState,
    ManagerResourceCompletion,
    ManagerResourceLane,
    Phase3ResourceLane,
    ManagerResourceVector,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
)
from gpu_marketplace.manager.signer_readiness import (
    SignerKeyReadV1,
    SignerNotReady,
    SignerProofTransport,
    SignerReadinessVerifier,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Exhausted,
    FencedClaim,
    OutboxDelivery,
    SettlementDecision,
    SettlementResult,
    reported_settlement_operation,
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
from gpu_marketplace.repositories.unit_of_work import (
    Cleanup,
    CommitRolledBack,
    CommitUnknown,
    MANAGER_IDENTITY,
    PostgresUnitOfWork,
)
from gpu_marketplace.repositories.candidate_discovery import (
    CandidateBatch,
    CandidateLocator,
    DueBatch,
    PostgresCandidateDiscovery,
)
from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories import finalization_contract as finalization_contract_types
from gpu_marketplace.repositories.finalization_contract import (
    ClosedAs,
    ClosedFence,
    ClosureExpectation,
    CommitOutcomeUnknown as FinalizationCommitOutcomeUnknown,
    FenceAcknowledged,
    FenceAcknowledgementDeferred,
    FenceAction,
    FenceIntent,
    FenceMarked,
    FenceLost,
    FenceState,
    FenceWriteRolledBack,
    FencedReconciliation,
    Finalized,
    FinalizeRolledBack,
    FinalizeExpectation,
    IntentAlreadyOpen,
    IntentExpectation,
    IntentOpened,
    GraphClass,
    NoEffectClosed,
    NotSettled,
    PendingCursor,
    PrecedingPending,
    RejectedCandidate,
    Settled,
    SettlementKind,
    UnresolvedReason,
)


def _is_exact_clean_uow_report(report: object) -> bool:
    return (
        type(report) is UowCleanupReport
        and report.disposition is CleanupDisposition.CLEAN
        and report.evidence
        == frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED})
    )
from gpu_marketplace.repositories.deadline_fallback import PostgresDeadlineSettlement
from gpu_marketplace.repositories.active_worker_keys import PostgresActiveWorkerKeyReadV1
from gpu_marketplace.repositories.trusted_verification_read import (
    PostgresTrustedVerificationReadV1,
)
from gpu_marketplace.repositories.unit_of_work import (
    DependencyUnavailable,
)
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
    verify_snapshot_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    RejectedV1Receipt,
    VerifiedV1Receipt,
)
from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroup,
    ManagerSupervisor,
    PHASE2_REQUIRED_MANAGER_GROUPS,
    PHASE3_MANAGER_GROUPS,
    Phase3ManagerGroup,
)

TransportOutcomeT = TypeVar("TransportOutcomeT")
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from gpu_marketplace.manager.threaded_unit_of_work import ManagerThreadedUnitOfWork

SCHEDULER_UOW_MAX_ATTEMPTS = 3
_SAFE_PRECOMMIT_RETRY_SQLSTATES = frozenset(
    {
        "08001",  # client unable to establish connection
        "08003",  # connection no longer exists
        "08006",  # connection failure
        "40001",  # serialization failure
        "40P01",  # deadlock
        "55P03",  # lock not available
        "57P01",  # administrative shutdown
        "57P02",  # crash shutdown
        "57P03",  # server cannot accept a connection now
    }
)


@dataclass(frozen=True, slots=True)
class _SchedulerRecoveryRuntime:
    stop_event: asyncio.Event
    claims_allowed: Callable[[], bool]
    wait_for_interval: WaitForInterval
    scan_interval_seconds: float


@dataclass(frozen=True, slots=True)
class _PendingAllocationReconciliation:
    expected: tuple[UUID, UUID, UUID, UUID]
    unit_of_work: PostgresUnitOfWork


class AllocationReconciliationDeferred(RuntimeError):
    """Unknown allocation COMMIT remains read-only and gated for later scans."""

    def __init__(self, expected: tuple[UUID, UUID, UUID, UUID]) -> None:
        self.expected = expected
        super().__init__("allocation outcome remains unresolved")


class AllocationCapacityDeferred(RuntimeError):
    """Allocation admission waits while unresolved identities occupy the bound."""


class SchedulerAllocationCommitAttempted(RuntimeError):
    """A provider translated a post-COMMIT result into a generic dependency error."""


class FaucetSweepReportDeliveryError(RuntimeError):
    """Report delivery failed; preserve the sanitized report for the owner."""

    def __init__(self, report):
        self.report = report
        super().__init__("faucet sweep report delivery failed")


def _deliver_faucet_sweep_report(sweeper, on_report):
    """Deliver the completed report on the sweep thread before it returns."""
    report = sweeper.run_cycle()
    try:
        on_report(report)
    except Exception as error:
        raise FaucetSweepReportDeliveryError(report) from error
    return report


class _ManagerObservedFaucetUnitOfWork:
    """Capture only typed completion/cleanup metadata around each admitted UoW."""

    def __init__(self, unit_of_work) -> None:
        self._unit_of_work = unit_of_work
        self._local = threading.local()

    def read(self, work, *, report=None):
        return self._run("read", work, report)

    def write(self, work, *, report=None):
        return self._run("write", work, report)

    def last_call(self):
        return getattr(self._local, "last_call", None)

    def clear_last_call(self):
        self._local.last_call = None

    def _run(self, kind, work, report):
        # Never let a failed or invalid call expose the preceding call's evidence.
        self._local.last_call = None
        from gpu_marketplace.faucet.finish import (
            FinishCallDisposition,
            FinishDbCallEvidence,
        )
        from gpu_marketplace.manager.threaded_unit_of_work import (
            ManagerUnitOfWorkNotRun,
            ManagerUnitOfWorkUnresolved,
        )

        if report is not None and not callable(report):
            raise TypeError("report must be callable")
        operation_id = uuid4()
        cleanup: dict[str, object] = {}

        def capture(value) -> None:
            cleanup["report"] = value
            if report is not None:
                try:
                    report(value)
                except BaseException:
                    cleanup["delivery_failed"] = True
                    raise

        try:
            result = getattr(self._unit_of_work, kind)(work, report=capture)
        except Exception as error:
            if cleanup.get("delivery_failed"):
                disposition = FinishCallDisposition.UNRESOLVED
                outcome_type = type(error).__name__
            elif isinstance(error, ManagerUnitOfWorkNotRun):
                disposition = FinishCallDisposition.REFUSED
                outcome_type = type(error).__name__
            elif isinstance(error, ManagerUnitOfWorkUnresolved):
                disposition = FinishCallDisposition.UNRESOLVED
                unresolved = error.outcome if error.outcome is not None else error.error
                outcome_type = (
                    type(unresolved).__name__ if unresolved is not None else type(error).__name__
                )
            elif cleanup.get("report") is not None:
                disposition = FinishCallDisposition.SETTLED
                outcome_type = type(error).__name__
            else:
                disposition = FinishCallDisposition.UNRESOLVED
                outcome_type = type(error).__name__
            self._local.last_call = FinishDbCallEvidence(
                operation_id,
                kind,
                disposition,
                cleanup.get("report"),
                outcome_type,
                ({"busy": "capacity", "closed": "closed"}.get(error.reason, "unavailable")
                 if isinstance(error, ManagerUnitOfWorkNotRun) else None),
            )
            raise
        else:
            self._local.last_call = FinishDbCallEvidence(
                operation_id,
                kind,
                FinishCallDisposition.SETTLED,
                cleanup.get("report"),
                type(result).__name__,
            )
            return result


class _ManagerObservedFaucetStore:
    """Preserve call metadata while delegating the existing read/finish port."""

    def __init__(self, store, unit_of_work: _ManagerObservedFaucetUnitOfWork) -> None:
        self._store = store
        self._unit_of_work = unit_of_work
        self._local = threading.local()

    def last_uow_call(self):
        return getattr(self._local, "last_call", None)

    def read_claim_by_id(self, claim_id):
        self._unit_of_work.clear_last_call()
        try:
            return self._store.read_claim_by_id(claim_id)
        finally:
            self._local.last_call = self._unit_of_work.last_call()

    def finish_claim(self, claim_id, expected_version):
        self._unit_of_work.clear_last_call()
        try:
            return self._store.finish_claim(claim_id, expected_version)
        finally:
            self._local.last_call = self._unit_of_work.last_call()


_PHASE3_GROUP_LANES = {
    Phase3ManagerGroup.RELAYER: Phase3ResourceLane.RELAYER,
    Phase3ManagerGroup.INDEXER: Phase3ResourceLane.INDEXER,
    Phase3ManagerGroup.STORAGE_MAINTENANCE: Phase3ResourceLane.STORAGE_MAINTENANCE,
}


def _phase3_lane(group: Phase3ManagerGroup) -> Phase3ResourceLane:
    try:
        return _PHASE3_GROUP_LANES[group]
    except (KeyError, TypeError):
        raise ValueError("Phase 3 resource submission requires a Phase 3 group") from None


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


class FinalizationObservationPending(RuntimeError):
    """The bounded caller observation ended while the owner retained the UoW."""


class ManagerFinalizationCommitUnresolved(RuntimeError):
    """The finalize COMMIT could not be proven from the authoritative graph."""


@dataclass(frozen=True, slots=True)
class _FinalizationCommitReconciled:
    job_id: UUID


@dataclass(frozen=True, slots=True)
class ManagerRuntimeComposition:
    """Legacy prebuilt-runner path reserved for isolated tests.

    Production-capable runners are constructed by ``AdmissionManagerComposition``
    through trusted factories bound to its canonical resource owner. Callable
    validation does not attest that injected ports implement the accepted native
    database contract; production activation remains gated.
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
                if (
                    not isinstance(key, ManagerGroup)
                    or key not in PHASE2_REQUIRED_MANAGER_GROUPS
                ):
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
        phase3_runner_factories: Mapping[
            Phase3ManagerGroup, Callable[[ManagerOwnedResources], GroupRunner]
        ] | None = None,
        phase3_drain_budget_seconds: float | None = None,
        phase3_drain_deadline_waiter: Callable[[float], Awaitable[None]] | None = None,
        phase2_readiness_operation: ManagerPhase2ReadinessOperation,
        outcome_owner_drain: Callable[[], Awaitable[None]],
        on_outcome: Callable,
        candidate_observation_seconds: float,
        deadline_observation_seconds: float,
    ) -> None:
        self._admission = admission
        self._runner_factories = runner_factories
        self._phase3_runner_factories = phase3_runner_factories
        self._phase3_drain_budget_seconds = phase3_drain_budget_seconds
        self._phase3_drain_deadline_waiter = phase3_drain_deadline_waiter
        self.resources = ManagerOwnedResources(
            admission, on_outcome, candidate_observation_seconds,
            deadline_observation_seconds, phase2_readiness_operation,
        )
        self.indexer_engine = None
        async def drain_outcome_owners() -> None:
            failures: list[BaseException] = []
            for drain in (
                # First: a running operation may still admit units of work and hand outcomes to the owners below.
                self.resources.drain_threaded_operations,
                self.resources.finalization_outcome_owner.drain,
                self.resources.scheduler.drain,
                self.resources.drain_outbox_repairs,
                self.resources.drain_job_purge,
                outcome_owner_drain,
            ):
                try:
                    await drain()
                except BaseException as error:
                    failures.append(error)
            if failures:
                completions = {
                    completion.operation.operation_id: completion
                    for error in failures
                    for completion in getattr(error, "unresolved_completions", ())
                }
                operations = {
                    operation.operation_id: operation
                    for error in failures
                    for operation in getattr(error, "unresolved_operations", ())
                }
                owner_identities = tuple(
                    identity
                    for error in failures
                    for identity in getattr(error, "unresolved_owner_identities", ())
                )
                raise ManagerResourceOutcomeDeliveryError(
                    tuple(operations[key] for key in sorted(operations)),
                    unresolved_completions=tuple(
                        completions[key] for key in sorted(completions)
                    ),
                    unresolved_owner_identities=owner_identities,
                    owner_drain_error=failures[0],
                ) from None

        self.resource_lifecycle = AdmissionManagerLifecycle(
            admission, drain_outcome_owners
        )
        self.phase2_readiness_probe = self.resources.readiness_probe

    def build_supervisor(self, *, stop_event: asyncio.Event) -> ManagerSupervisor:
        if not isinstance(self._runner_factories, Mapping):
            raise ManagerCompositionError(
                missing_dependencies=tuple(
                    group.value for group in ManagerGroup
                )
            )
        missing = tuple(
            group.value for group in ManagerGroup
            if not callable(self._runner_factories.get(group))
        )
        if missing:
            raise ManagerCompositionError(missing_dependencies=missing)
        if set(self._runner_factories) != PHASE2_REQUIRED_MANAGER_GROUPS:
            raise ManagerCompositionError(invalid_dependencies=("runner_factories",))
        required_groups = PHASE2_REQUIRED_MANAGER_GROUPS
        phase3_factories = None
        if self._phase3_runner_factories is not None:
            if self._phase3_drain_budget_seconds is None:
                raise ManagerCompositionError(
                    missing_dependencies=("phase3_drain_budget_seconds",)
                )
            if not isinstance(self._phase3_runner_factories, Mapping):
                raise ManagerCompositionError(
                    missing_dependencies=tuple(
                        group.value for group in PHASE3_MANAGER_GROUPS
                    )
                )
            phase3_missing = tuple(
                group.value
                for group in PHASE3_MANAGER_GROUPS
                if not callable(self._phase3_runner_factories.get(group))
            )
            if phase3_missing:
                raise ManagerCompositionError(
                    missing_dependencies=phase3_missing
                )
            if set(self._phase3_runner_factories) != PHASE3_MANAGER_GROUPS:
                raise ManagerCompositionError(
                    invalid_dependencies=("phase3_runner_factories",)
                )
            if not PHASE3_MANAGER_RESOURCE_LANES.issubset(
                self._admission.lanes
            ):
                raise ManagerCompositionError(
                    missing_dependencies=("phase3_resource_lanes",)
                )
            phase3_factories = self._phase3_runner_factories
            required_groups = PHASE2_REQUIRED_MANAGER_GROUPS | PHASE3_MANAGER_GROUPS
        elif (
            self._phase3_drain_budget_seconds is not None
            or self._phase3_drain_deadline_waiter is not None
        ):
            raise ManagerCompositionError(
                invalid_dependencies=("phase3_drain_budget",)
            )
        expected_resource_lanes = (
            ALL_MANAGER_RESOURCE_LANES
            if phase3_factories is not None
            else PHASE2_MANAGER_RESOURCE_LANES
        )
        if self._admission.lanes != expected_resource_lanes:
            if phase3_factories is None:
                raise ManagerCompositionError(
                    invalid_dependencies=("phase3_resource_lanes",)
                )
            raise ManagerCompositionError(
                missing_dependencies=("phase3_resource_lanes",)
            )
        # Validate the full dependency set before invoking any factory. If a
        # constructor then fails, run_manager owns cleanup_before_start for the
        # already-created canonical admission resources.
        runners = {
            group: self._runner_factories[group](self.resources)
            for group in ManagerGroup
        }
        if phase3_factories is not None:
            runners.update(
                {
                    group: phase3_factories[group](self.resources)
                    for group in PHASE3_MANAGER_GROUPS
                }
            )
        invalid_runners = tuple(
            group.value for group, runner in runners.items() if not callable(runner)
        )
        if invalid_runners:
            raise ManagerCompositionError(invalid_dependencies=invalid_runners)
        # This is the trusted-factory production seam. Do not route it through
        # ManagerRuntimeComposition's explicitly test-only prebuilt-runner path.
        return ManagerSupervisor(
            runners=runners,
            stop_event=stop_event,
            required_groups=required_groups,
            drain_budget_seconds=self._phase3_drain_budget_seconds,
            drain_deadline_waiter=self._phase3_drain_deadline_waiter,
        )


class ManagerOwnedResources:
    """Adapters constructed together against one owner for trusted factories.

    Factory code can ignore its inputs; Python cannot prove otherwise. This
    object binds the provided ports but does not attest that a factory uses them.
    """

    def __init__(
        self, admission, on_outcome, candidate_seconds, deadline_seconds,
        phase2_readiness_operation: ManagerPhase2ReadinessOperation,
    ):
        from gpu_marketplace.manager.threaded_unit_of_work import ManagerThreadedOperations

        self._admission = admission
        self._on_outcome = on_outcome
        self._threaded_operations = ManagerThreadedOperations()
        self.outbox_repair_owner = None
        self.job_purge_owner = None
        self.finalization_outcome_owner = ManagerFinalizationOutcomeOwner(
            max_pending=admission.snapshot().capacity.outstanding_operations
        )

        def deliver_outcome(completion) -> None:
            on_outcome(completion)
            if completion.operation.lane in {
                ManagerResourceLane.FINALIZATION_CANDIDATE,
                ManagerResourceLane.FINALIZATION_DEADLINE,
            }:
                self.finalization_outcome_owner.receive(completion)

        self.readiness_probe = ManagerReadinessResourceAdapter(
            admission, phase2_readiness_operation
        )
        self._deliver_outcome = deliver_outcome
        self.scheduler = SchedulerResourceAdapter(admission, deliver_outcome)
        self.outbox = OutboxExecutorAdapter(
            resource_admission=admission, on_outcome=deliver_outcome,
        )
        self.finalization = FinalizationResourceAdapter(
            admission=admission, on_completion=deliver_outcome,
            candidate_observation_seconds=candidate_seconds,
            deadline_observation_seconds=deadline_seconds,
        )

    async def run_threaded_operation(self, key: Hashable, body: Callable):
        """Own one synchronous multi-UoW operation from its first step to the end of its thread.

        ``body(operation)`` runs on a worker thread; its threaded units of work are admitted only there. One
        operation per ``key`` at a time. Cancellation refuses every later step and is raised after the thread ends.
        """
        return await self._threaded_operations.run(key, body)

    async def drain_threaded_operations(self):
        """Refuse new logical operations and wait for the threads of the running ones."""
        await self._threaded_operations.drain()

    async def drain_outbox_repairs(self):
        if self.outbox_repair_owner is not None:
            await self.outbox_repair_owner.drain()

    async def drain_job_purge(self):
        if self.job_purge_owner is not None:
            await self.job_purge_owner.drain()

    def submit_phase3_non_db(
        self,
        group: Phase3ManagerGroup,
        resources: ManagerResourceVector,
        operation: Callable,
        /,
        *args,
        owner_identity: str | tuple[str, str] | None = None,
    ):
        """Submit bounded external work through this composition's canonical owner."""
        lane = _phase3_lane(group)
        return self._admission.submit_non_db(
            lane,
            resources,
            operation,
            *args,
            on_outcome=self._deliver_outcome,
            owner_identity=owner_identity,
        )

    def submit_phase3_db(
        self,
        group: Phase3ManagerGroup,
        resources: ManagerResourceVector,
        operation: Callable,
        /,
        *args,
        owner_identity: str | tuple[str, str] | None = None,
        on_observed: Callable[[ManagerResourceCompletion], None] | None = None,
    ):
        """Submit one report-bound UoW through the canonical admission owner."""
        lane = _phase3_lane(group)
        if on_observed is not None and not callable(on_observed):
            raise TypeError("on_observed must be callable")

        def deliver(completion: ManagerResourceCompletion) -> None:
            try:
                self._deliver_outcome(completion)
            finally:
                if on_observed is not None:
                    on_observed(completion)

        return self._admission.submit_db(
            lane,
            resources,
            operation,
            *args,
            on_outcome=deliver,
            owner_identity=owner_identity,
        )

    def create_threaded_unit_of_work(
        self,
        unit_of_work: PostgresUnitOfWork,
        *,
        group: Phase3ManagerGroup,
        resource_vector: ManagerResourceVector,
        owner_identity: str | tuple[str, str],
    ) -> ManagerThreadedUnitOfWork:
        """Bind each ``read``/``write`` of a synchronous consumer to its own admission.

        Call on the Manager event loop; use the returned object only from a thread
        that is neither that loop nor a lane executor.
        """
        from gpu_marketplace.manager.threaded_unit_of_work import ManagerThreadedUnitOfWork
        from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, RELAY_IDENTITY

        if _phase3_lane(group) not in self._admission.lanes:
            raise ManagerCompositionError(missing_dependencies=(group.value + " resource lane",))
        if type(unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("a threaded unit of work requires the real PostgreSQL unit of work")
        relay = unit_of_work._identity is RELAY_IDENTITY and group is Phase3ManagerGroup.RELAYER
        if unit_of_work._identity is not MANAGER_IDENTITY and not relay:
            raise ValueError(
                "a threaded unit of work requires the gpm_manager_app identity, or gpm_relay_app on the RELAYER lane"
            )
        if type(resource_vector) is not ManagerResourceVector:
            raise TypeError("a threaded unit of work requires explicit Manager resource capacity")
        if resource_vector != ManagerResourceVector(1, 1, 1):
            raise ValueError("each UoW must reserve one executor, DB, and outstanding slot")
        return ManagerThreadedUnitOfWork(
            owner=self,
            unit_of_work=unit_of_work,
            group=group,
            resource_vector=resource_vector,
            owner_identity=owner_identity,
            loop=asyncio.get_running_loop(),
        )

    async def load_disposable_faucet_manifest_binding(
        self,
        *,
        manifest_file,
        evidence_file,
        ledger_file,
        rpc_url: str,
        forge_out_dir,
    ):
        """Load the current pin from deployment configuration and validate D2 inputs.

        The caller cannot supply a pin DTO, digest, observation, or validator
        result. The pin-file location is process configuration owned by the
        deployment and must be absolute; Faucet remains unmounted here.
        """
        import os
        from pathlib import Path

        from gpu_marketplace.chain_relay.manifest_authority import (
            ManifestAuthorityRefusal,
            build_disposable_relay_manifest_binding,
        )

        configured_path = os.environ.get("GPU_MARKETPLACE_FAUCET_CURRENT_MANIFEST_PIN_FILE")
        if not configured_path or not Path(configured_path).is_absolute():
            raise ManifestAuthorityRefusal("pin_configuration_missing")
        return await build_disposable_relay_manifest_binding(
            current_pin_file=configured_path,
            manifest_file=manifest_file,
            evidence_file=evidence_file,
            ledger_file=ledger_file,
            rpc_url=rpc_url,
            forge_out_dir=forge_out_dir,
        )

    def create_postgres_faucet_finish_sweeper(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        resource_vector: ManagerResourceVector,
        owner_identity: str | tuple[str, str],
        config,
        deployment,
        clock,
        alarm,
        rule,
        mint_amount: int,
        operation_key: Hashable,
        on_report: Callable,
    ):
        """Build a finish sweep whose every UoW has its own RELAYER admission.

        The returned ``run_cycle`` owns the synchronous sweep thread but no
        Manager DB operation spans discovery, finish, or readback. It is a
        pre-mount composition seam and is not installed by the production
        builder in this candidate.
        """
        from gpu_marketplace.faucet.finish import ClaimFinisher
        from gpu_marketplace.faucet.finish_sweep import FinishSweeper
        from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
        from gpu_marketplace.repositories.faucet import PostgresFaucetStore
        from gpu_marketplace.repositories.faucet_discovery import (
            PostgresReservedClaimDiscovery,
        )
        from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY

        if unit_of_work._identity is not MANAGER_IDENTITY:
            raise ValueError("a faucet finish sweep requires the gpm_manager_app database identity")
        if not callable(on_report):
            raise TypeError("a synchronous report owner is required")

        threaded = self.create_threaded_unit_of_work(
            unit_of_work,
            group=Phase3ManagerGroup.RELAYER,
            resource_vector=resource_vector,
            owner_identity=owner_identity,
        )
        observed_uow = _ManagerObservedFaucetUnitOfWork(threaded)
        store = PostgresFaucetStore(observed_uow, rule=rule, mint_amount=mint_amount)
        observed_store = _ManagerObservedFaucetStore(store, observed_uow)
        sweeper = FinishSweeper(
            config=config,
            deployment=deployment,
            discovery=PostgresReservedClaimDiscovery(store),
            finisher=ClaimFinisher(observed_store),
            clock=clock,
            alarm=alarm,
        )

        async def run_cycle():
            return await self.run_threaded_operation(
                operation_key,
                lambda _operation: _deliver_faucet_sweep_report(sweeper, on_report),
            )

        return sweeper, run_cycle

    def create_postgres_chain_index_store(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        stream,
        resource_vector: ManagerResourceVector,
    ) -> "_ManagerOwnedChainIndexStore":
        """Bind each synchronous B04B store call to one canonical DB admission.

        The returned async adapter submits one store method at a time. Its
        operation-bound report is injected into the provider's UoW, so the
        synchronous provider remains unchanged while Manager retains cleanup
        ownership for every read, write, and unknown-COMMIT readback.
        """
        from gpu_marketplace.common.chain_values import DeploymentKey
        from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY

        if Phase3ResourceLane.INDEXER not in self._admission.lanes:
            raise ManagerCompositionError(
                missing_dependencies=(Phase3ManagerGroup.INDEXER.value + " resource lane",)
            )
        if type(unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("chain index requires the real PostgreSQL unit of work")
        if unit_of_work._identity is not INDEXER_IDENTITY:
            raise ValueError("chain index requires the gpm_indexer_app database identity")
        if type(stream) is not DeploymentKey:
            raise TypeError("chain index requires an explicit DeploymentKey")
        if type(resource_vector) is not ManagerResourceVector:
            raise TypeError("chain index requires explicit Manager resource capacity")
        if resource_vector != ManagerResourceVector(1, 1, 1):
            raise ValueError("each chain-index UoW must reserve one executor, DB, and outstanding slot")
        return _ManagerOwnedChainIndexStore(
            owner=self,
            unit_of_work=unit_of_work,
            stream=stream,
            resource_vector=resource_vector,
        )

    def create_postgres_faucet_reservation_verifier(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        rule,
        mint_amount: int,
        resource_vector: ManagerResourceVector,
    ) -> _ManagerOwnedFaucetReservationVerifier:
        """Bind each reservation read to one operation-bound RELAYER UoW.

        ``rule`` and ``mint_amount`` are the already-composed Faucet policy
        inputs. They are required because ``PostgresFaucetStore`` owns both
        reservation and read ports; this adapter does not choose either value.
        The returned async port submits exactly one read for each verification.
        """
        from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY

        if Phase3ResourceLane.RELAYER not in self._admission.lanes:
            raise ManagerCompositionError(
                missing_dependencies=(Phase3ManagerGroup.RELAYER.value + " resource lane",)
            )
        if type(unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("faucet reservation verification requires the real PostgreSQL unit of work")
        if unit_of_work._identity is not MANAGER_IDENTITY:
            raise ValueError("faucet reservation verification requires the gpm_manager_app database identity")
        if not callable(rule):
            raise TypeError("the composed Faucet eligibility rule is required")
        if type(mint_amount) is not int or not 1 <= mint_amount <= 2**256 - 1:
            raise ValueError("the composed Faucet mint amount must be a positive uint256")
        if type(resource_vector) is not ManagerResourceVector:
            raise TypeError("faucet reservation verification requires explicit Manager capacity")
        if resource_vector != ManagerResourceVector(1, 1, 1):
            raise ValueError("each faucet reservation verification reserves one executor, DB, and outstanding slot")
        return _ManagerOwnedFaucetReservationVerifier(
            owner=self,
            unit_of_work=unit_of_work,
            rule=rule,
            mint_amount=mint_amount,
            resource_vector=resource_vector,
        )

    def create_postgres_faucet_finish_store(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        deployment,
        rule,
        mint_amount: int,
        resource_vector: ManagerResourceVector,
    ) -> "_ManagerOwnedFaucetFinishStore":
        """Bind each Faucet finish/discovery UoW to its own RELAYER admission."""
        from gpu_marketplace.common.chain_values import DeploymentKey
        from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY

        if Phase3ResourceLane.RELAYER not in self._admission.lanes:
            raise ManagerCompositionError(
                missing_dependencies=(Phase3ManagerGroup.RELAYER.value + " resource lane",)
            )
        if type(unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("faucet finish requires the real PostgreSQL unit of work")
        if unit_of_work._identity is not MANAGER_IDENTITY:
            raise ValueError("faucet finish requires the gpm_manager_app database identity")
        if type(deployment) is not DeploymentKey:
            raise TypeError("faucet finish requires an explicit DeploymentKey")
        if not callable(rule):
            raise TypeError("the composed Faucet eligibility rule is required")
        if type(mint_amount) is not int or not 1 <= mint_amount <= 2**256 - 1:
            raise ValueError("the composed Faucet mint amount must be a positive uint256")
        if type(resource_vector) is not ManagerResourceVector:
            raise TypeError("faucet finish requires explicit Manager resource capacity")
        if resource_vector != ManagerResourceVector(1, 1, 1):
            raise ValueError("each faucet finish UoW reserves one executor, DB, and outstanding slot")
        return _ManagerOwnedFaucetFinishStore(
            owner=self,
            unit_of_work=unit_of_work,
            deployment=deployment,
            rule=rule,
            mint_amount=mint_amount,
            resource_vector=resource_vector,
        )

    def create_postgres_faucet_relayer_runner(
        self,
        *,
        relay,
        manifest_binding,
        manager_unit_of_work: PostgresUnitOfWork,
        rule,
        mint_amount: int,
        resource_vector: ManagerResourceVector,
        selection_limit: int,
        observe: Callable,
        finish_sweep_config,
        finish_sweep_deployment,
        finish_sweep_clock,
        finish_sweep_alarm,
        on_finish_sweep_report: Callable,
        on_finish_sweep_error: Callable[[], None],
        max_attempts_per_cycle: int,
        wait_before_retry: Callable[[asyncio.Event], Awaitable[bool]],
        wait_after_cycle: Callable[[asyncio.Event], Awaitable[bool]],
    ) -> GroupRunner:
        """Compose a real RELAYER cycle with per-item and per-UoW Manager work.

        Every value that controls policy, capacity, observation, or retry is
        supplied by the production composition. Relay persistence remains on
        its own restricted identity. Every reservation read is one Manager
        operation. After the canonical Relay cycle returns, the async finish
        sweep submits one separate RELAYER Manager operation for each
        discovery page, claim read, finish write and unknown-commit readback.
        No Manager operation wraps Relay selection, signing or chain RPC.
        """
        from gpu_marketplace.chain_relay import ports as p
        from gpu_marketplace.chain_relay.runtime import (
            RelayFinishTailUnresolved,
            create_relay_finish_tail_cycle,
            create_relay_group_runner,
            run_manager_verified_relay_cycle,
        )
        from gpu_marketplace.common.chain_values import DeploymentKey
        from gpu_marketplace.faucet.finish import (
            ClaimFinisher,
            FinishOperationUnresolved,
        )
        from gpu_marketplace.faucet.finish_sweep import FinishSweeper
        from gpu_marketplace.repositories.chain_relay import PostgresRelayStore
        from gpu_marketplace.repositories.unit_of_work import RELAY_IDENTITY
        from gpu_marketplace.chain_relay.transaction_validation import RelayManifestBinding

        if type(relay.store) is not PostgresRelayStore:
            raise TypeError("Faucet relayer requires the real PostgreSQL Relay store")
        if relay.store._unit._identity is not RELAY_IDENTITY:
            raise ValueError("Relay persistence requires the gpm_relay_app database identity")
        if relay.role is not p.SignerRole.FAUCET_MINTER:
            raise ValueError("the Faucet reservation verifier only composes the FAUCET_MINTER Relay")
        if type(manifest_binding) is not RelayManifestBinding:
            raise ManagerCompositionError(missing_dependencies=("canonical Faucet manifest binding",))
        if type(relay.manifest_binding) is not RelayManifestBinding or relay.manifest_binding != manifest_binding:
            raise ValueError("Relay transaction validation must use the canonical manifest binding")
        if not callable(relay.validation_context):
            raise ManagerCompositionError(missing_dependencies=("Relay validation context",))
        if getattr(relay.validation_context, "_faucet_reservation_guard", False):
            raise ValueError("production composition must use the Manager-owned reservation verifier")
        if not callable(observe):
            raise TypeError("an explicit Relay observation port is required")
        if type(selection_limit) is not int or selection_limit < 1:
            raise ValueError("selection_limit must be explicitly positive")
        if type(finish_sweep_deployment) is not DeploymentKey:
            raise TypeError("finish sweep requires an explicit DeploymentKey")
        if (
            manifest_binding.chain_id != relay.lane.chain_id
            or manifest_binding.lanes[p.SignerRole.FAUCET_MINTER] != relay.lane
            or manifest_binding.role_holders[p.SignerRole.FAUCET_MINTER] != relay.lane.signer
            or finish_sweep_deployment.chain_id != manifest_binding.chain_id
            or finish_sweep_deployment.deployment_id != manifest_binding.deployment_id
            or finish_sweep_deployment.contract != manifest_binding.contracts["ComputeToken"]
        ):
            raise ValueError("Faucet Relay lane and finish deployment must match the canonical manifest binding")
        if not callable(on_finish_sweep_report) or not callable(on_finish_sweep_error):
            raise TypeError("finish sweep report and error callbacks are required")

        verifier = self.create_postgres_faucet_reservation_verifier(
            unit_of_work=manager_unit_of_work,
            rule=rule,
            mint_amount=mint_amount,
            resource_vector=resource_vector,
        )

        finish_store = self.create_postgres_faucet_finish_store(
            unit_of_work=manager_unit_of_work,
            deployment=finish_sweep_deployment,
            rule=rule,
            mint_amount=mint_amount,
            resource_vector=resource_vector,
        )
        sweeper = FinishSweeper(
            config=finish_sweep_config,
            deployment=finish_sweep_deployment,
            discovery=finish_store,
            finisher=ClaimFinisher(finish_store),
            clock=finish_sweep_clock,
            alarm=finish_sweep_alarm,
        )
        async def relay_cycle():
            return await run_manager_verified_relay_cycle(
                relay=relay,
                reservation_verifier=verifier,
                limit=selection_limit,
                observe=observe,
            )

        async def finish_sweep_cycle():
            try:
                return await sweeper.run_cycle_async()
            except FinishOperationUnresolved:
                raise RelayFinishTailUnresolved from None

        cycle = create_relay_finish_tail_cycle(
            resume_cycle=relay_cycle,
            finish_sweep_cycle=finish_sweep_cycle,
            on_finish_sweep_report=on_finish_sweep_report,
            on_finish_sweep_error=on_finish_sweep_error,
        )

        return create_relay_group_runner(
            resume_cycle=cycle,
            max_attempts_per_cycle=max_attempts_per_cycle,
            wait_before_retry=wait_before_retry,
            wait_after_cycle=wait_after_cycle,
        )

    def create_postgres_escrow_indexer_runner(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        rpc_endpoint: str,
        rpc_policy,
        indexer_config,
        resource_vector: ManagerResourceVector,
        max_attempts_per_cycle: int,
        wait_before_retry: Callable[[asyncio.Event], Awaitable[bool]],
        wait_after_cycle: Callable[[asyncio.Event], Awaitable[bool]],
    ) -> GroupRunner:
        """Compose A-RPC, the bounded A-IDX coordinator and B04B under this owner.

        The indexer performs read-only RPC between store calls. Each store call
        submits exactly one B04B UoW through this composition's INDEXER lane;
        no database reservation spans RPC. Timing and retry limits are injected
        from the approved runtime profile.
        """
        from httpx import URL

        from gpu_marketplace.chain_index.indexer import (
            BoundedEscrowIndexer,
            IndexerConfig,
            event_topics_from_cabi,
        )
        from gpu_marketplace.common.a_rpc_readonly import (
            JsonRpcReadClient,
            RpcErrorKind,
            RpcFailure,
            RpcMethod,
            RpcPolicy,
        )
        from gpu_marketplace.manager.phase3_cycle_runtime import (
            create_phase3_cycle_group_runner,
        )
        from gpu_marketplace.repositories.chain_index import ChainIndexUnavailable
        from gpu_marketplace.manager.supervisor import TransientManagerDependencyError

        if not callable(getattr(BoundedEscrowIndexer, "_store_call", None)):
            raise ManagerCompositionError(
                missing_dependencies=("awaitable A-IDX store consumer (#268)",)
            )
        if type(rpc_endpoint) is not str:
            raise TypeError("an explicit read-only RPC endpoint is required")
        parsed_endpoint = URL(rpc_endpoint)
        if (
            parsed_endpoint.scheme not in {"http", "https"}
            or not parsed_endpoint.host
            or parsed_endpoint.username
            or parsed_endpoint.password
        ):
            raise ValueError("RPC endpoint must be an absolute HTTP(S) URL without user information")
        if type(rpc_policy) is not RpcPolicy:
            raise TypeError("a bounded A-RPC policy is required")
        if type(indexer_config) is not IndexerConfig:
            raise TypeError("the canonical BoundedEscrowIndexer configuration is required")
        if indexer_config.block_by_number_method is not RpcMethod.BLOCK_BY_NUMBER:
            raise ValueError("indexer must use the read-only BLOCK_BY_NUMBER method")
        if dict(indexer_config.event_topics) != dict(event_topics_from_cabi()):
            raise ValueError("indexer event topics must match the frozen C-ABI")
        if type(max_attempts_per_cycle) is not int or max_attempts_per_cycle < 1:
            raise ValueError("max_attempts_per_cycle must be an explicit positive integer")
        if not callable(wait_before_retry) or not callable(wait_after_cycle):
            raise TypeError("explicit stop-aware retry and cycle waits are required")

        store = self.create_postgres_chain_index_store(
            unit_of_work=unit_of_work,
            stream=indexer_config.stream,
            resource_vector=resource_vector,
        )

        async def run(context) -> None:
            rpc = JsonRpcReadClient(rpc_endpoint, rpc_policy)
            try:
                indexer = BoundedEscrowIndexer(rpc, store, indexer_config)

                async def cycle() -> None:
                    try:
                        await indexer.run_once()
                    except ChainIndexUnavailable:
                        raise TransientManagerDependencyError(
                            "chain index database dependency unavailable"
                        ) from None
                    except RpcFailure as error:
                        if error.retryable or error.kind in {
                            RpcErrorKind.TRANSPORT,
                            RpcErrorKind.TIMEOUT,
                        }:
                            raise TransientManagerDependencyError(
                                "read-only chain RPC dependency unavailable"
                            ) from None
                        raise

                runner = create_phase3_cycle_group_runner(
                    group=Phase3ManagerGroup.INDEXER,
                    cycle=cycle,
                    max_attempts_per_cycle=max_attempts_per_cycle,
                    wait_before_retry=wait_before_retry,
                    wait_after_cycle=wait_after_cycle,
                )
                await runner(context)
            finally:
                await rpc.aclose()

        return run

    def create_postgres_job_purge_owner(
        self,
        *,
        manager_unit_of_work: PostgresUnitOfWork,
        purge_provider,
        max_scan: int,
        max_per_cycle: int,
    ):
        """Bind the merged purge provider and Manager discovery to this owner."""
        from gpu_marketplace.manager.job_purge_runtime import (
            ManagedJobPurgeOperations,
            ManagerJobPurgeOwner,
            PostgresJobPurgeDiscovery,
        )
        from gpu_marketplace.repositories.job_purge import PostgresJobPurge

        if type(manager_unit_of_work) is not PostgresUnitOfWork:
            raise TypeError("retention discovery requires the real Manager PostgreSQL UoW")
        if manager_unit_of_work._identity is not MANAGER_IDENTITY:
            raise ValueError("retention discovery requires the Manager database identity")
        if type(purge_provider) is not PostgresJobPurge:
            raise TypeError("retention purge requires the merged native provider")
        if self.job_purge_owner is not None:
            raise RuntimeError("the canonical Job purge owner is already constructed")
        operations = ManagedJobPurgeOperations(
            scheduler=self.scheduler,
            discovery=PostgresJobPurgeDiscovery(manager_unit_of_work),
            provider=purge_provider,
        )
        self.job_purge_owner = ManagerJobPurgeOwner(
            operations,
            max_scan=max_scan,
            max_per_cycle=max_per_cycle,
            owner_capacity=self._admission.snapshot().capacity.outstanding_operations,
        )
        return self.job_purge_owner

    def create_postgres_signer_readiness_provider(
        self,
        *,
        sessions: Callable,
        transport: SignerProofTransport,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        proof_ttl_seconds: float,
        nonce_lifetime_seconds: float,
        http_timeout_seconds: float,
        max_response_bytes: int,
        retry_spacing_seconds: float,
    ) -> ManagerSignerReadinessResourceAdapter:
        """Bind the real active-key PostgreSQL provider and injected G1 budgets."""

        keys = PostgresActiveWorkerKeyReadV1(
            sessions,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        verifier = SignerReadinessVerifier(
            keys=keys,
            transport=transport,
            proof_ttl_seconds=proof_ttl_seconds,
            nonce_lifetime_seconds=nonce_lifetime_seconds,
            http_timeout_seconds=http_timeout_seconds,
            max_response_bytes=max_response_bytes,
            retry_spacing_seconds=retry_spacing_seconds,
        )
        return ManagerSignerReadinessResourceAdapter(
            self._admission, verifier, self._deliver_outcome, scheduler=self.scheduler
        )

    def create_fenced_outbox_runner(
        self,
        *,
        delivery: OutboxDelivery,
        dispatch: Dispatch[FencedClaim, TransportOutcomeT],
        decide: Callable[[FencedClaim, TransportOutcomeT], SettlementDecision],
        consume: Callable[[SettlementResult], None],
        max_candidates_per_cycle: int,
        scan_budget_seconds: float,
        repair_cycle: Callable | None = None,
        wait_for_interval: WaitForInterval | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> GroupRunner:
        """Compose the split due-locator and candidate-fence Outbox contract.

        Each locate/claim/settlement UoW uses this resource owner's canonical
        ``submit_db`` path and an independent cleanup report sink. There is no
        fallback to transition-era ``claim_one``. The Manager-owned claim
        scanner requires explicit candidate and elapsed-time bounds; the
        existing poller keeps the accepted two-second cadence.
        """
        operations = self.outbox.wrap_fenced_delivery(delivery)
        claim_owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=max_candidates_per_cycle,
            scan_budget_seconds=scan_budget_seconds,
        )
        guarded_dispatch = guard_outbox_dispatch_deadline(dispatch)

        def decide_with_deadline(
            claim: FencedClaim,
            outcome: TransportOutcomeT | DispatchDeadlineElapsed,
        ) -> SettlementDecision:
            if isinstance(outcome, DispatchDeadlineElapsed):
                return Exhausted()
            return decide(claim, outcome)

        settlement = reported_settlement_operation(
            delivery,
            decide=decide_with_deadline,
            consume=consume,
        )
        settle = self.outbox.wrap_settlement(settlement)
        return create_outbox_group_runner(
            claim_for_context=claim_owner.claim_one,
            dispatch=guarded_dispatch,
            settle=settle,
            repair_cycle=repair_cycle,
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
        scan_budget_seconds: float,
        base_url: str,
        config: ManagerPhase2Config,
        max_request_bytes: int,
        max_response_bytes: int,
        consume: Callable[[SettlementResult], None],
        repair_inputs: Mapping | None = None,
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
        Discovery and candidate fencing use separate ``submit_db`` operations;
        ``scan_limit`` is the explicit detached candidate bound and the monotonic
        cycle budget is separately required. No ``claim_one`` fallback exists.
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
        managed_dispatch = self.outbox.wrap_dispatch(dispatch)
        repair_cycle = None
        if repair_inputs is not None:
            from gpu_marketplace.repositories.outbox_repair import PostgresOutboxRepair
            from gpu_marketplace.manager.outbox_repair_runtime import ManagerOutboxRepairOwner
            if self.outbox_repair_owner is not None:
                raise RuntimeError("D-19 outcome owner is already constructed")
            values = dict(repair_inputs)
            if set(values) != {"lease", "repair_budget", "max_jobs", "max_repairs_per_cycle", "max_pending", "repair_backoff"}:
                raise ValueError("D-19 requires explicit repair inputs")
            provider = PostgresOutboxRepair(
                unit_of_work, owner=owner, lease=values.pop("lease"),
                repair_budget=values.pop("repair_budget"),
            )
            self.outbox_repair_owner = ManagerOutboxRepairOwner(
                operations=self.outbox.wrap_repair(provider), dispatch=managed_dispatch,
                **values,
            )
            repair_cycle = self.outbox_repair_owner.run_once
        return self.create_fenced_outbox_runner(
            delivery=delivery,
            dispatch=managed_dispatch,
            decide=decide_dispatch_observation,
            consume=consume,
            max_candidates_per_cycle=scan_limit,
            scan_budget_seconds=scan_budget_seconds,
            repair_cycle=repair_cycle,
            wait_for_interval=wait_for_interval,
            monotonic_clock=monotonic_clock,
        )

    def create_postgres_scheduler_runner(
        self,
        *,
        unit_of_work: PostgresUnitOfWork,
        signer_readiness: ManagerSignerReadinessResourceAdapter,
        max_listings: int,
        initial_scan_immediately: bool,
        scan_interval_seconds: float,
        is_transient_failure: Callable[[Exception], bool],
        job_purge_owner=None,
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
        if (
            type(signer_readiness) is not ManagerSignerReadinessResourceAdapter
            or signer_readiness._admission is not self._admission
        ):
            raise TypeError(
                "signer readiness must use this composition's canonical admission owner"
            )
        if job_purge_owner is not None:
            from gpu_marketplace.manager.job_purge_runtime import ManagerJobPurgeOwner
            if (
                type(job_purge_owner) is not ManagerJobPurgeOwner
                or job_purge_owner.admission is not self._admission
            ):
                raise TypeError("Job purge owner must use this composition's canonical admission owner")
        cursor: UUID | None = None

        async def cycle() -> bool:
            nonlocal cursor
            degraded = bool(await self.scheduler.reconcile_pending_allocations())
            try:
                batch = await self.scheduler.observe_uow(
                    lambda: self.scheduler.submit_listing_discovery(
                        unit_of_work,
                        cursor=cursor,
                        max_listings=max_listings,
                    ),
                    repeatable=True,
                    operation_kind="listing-discovery",
                )
            except SchedulerUowRetryExhausted:
                return False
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
                if self.scheduler.has_pending_allocation_for_listing(locator.listing_id):
                    degraded = True
                    inspected += 1
                    cursor = batch.cursor_after(inspected)
                    continue
                try:
                    signer = await signer_readiness.for_worker(locator.worker_id)
                except SchedulerUowRetryExhausted:
                    return False
                if (
                    type(signer) is not SignerReadiness
                    or signer.worker_id != locator.worker_id
                ):
                    logger.info("manager_scheduler_signer_readiness_unavailable")
                    inspected += 1
                    cursor = batch.cursor_after(inspected)
                    continue
                try:
                    allocation = await self.scheduler.resolve_allocation(
                        lambda: self.scheduler.submit_allocation_transaction(
                            unit_of_work,
                            listing_id=locator.listing_id,
                            signer=signer,
                        ),
                        unit_of_work,
                    )
                except SchedulerUowRetryExhausted:
                    return False
                except (
                    AllocationReconciliationDeferred,
                    AllocationCapacityDeferred,
                ):
                    degraded = True
                    inspected += 1
                    cursor = batch.cursor_after(inspected)
                    continue
                if (
                    type(allocation) is Blocked
                    and allocation.reason == "WORKER_SECURITY_HOLD"
                ):
                    # The locked TX-ALLOCATE check can discover a hold after
                    # Listing discovery. Report a safe, identity-free alert,
                    # then continue the inspected prefix so another Worker
                    # can still make progress in this cycle.
                    logger.warning("manager_scheduler_worker_security_hold")

                inspected += 1
                cursor = batch.cursor_after(inspected)

            if job_purge_owner is not None:
                try:
                    await job_purge_owner.run_once()
                except SchedulerUowRetryExhausted:
                    return False
            return not degraded

        scheduler_runner = create_scheduler_group_runner(
            cycle=cycle,
            initial_scan_immediately=initial_scan_immediately,
            scan_interval_seconds=scan_interval_seconds,
            is_transient_failure=is_transient_failure,
            wait_for_interval=wait_for_interval,
            monotonic_clock=monotonic_clock,
        )

        async def run(context) -> None:
            self.scheduler.configure_recovery(
                stop_event=context.stop_event,
                claims_allowed=lambda: context.claims_allowed,
                wait_for_interval=wait_for_interval or _wait_for_stop_or_interval,
                scan_interval_seconds=scan_interval_seconds,
            )
            try:
                await scheduler_runner(context)
            finally:
                self.scheduler.clear_recovery()

        return run

    def create_postgres_finalization_runner(
        self,
        *,
        sessions: Callable,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        max_bytes: int,
        max_depth: int,
        candidate_scan_bound: int,
        due_scan_bound: int,
        acknowledgement_capacity: int,
        acknowledgement_max_attempts: int,
        wait_for_interval: Callable[[asyncio.Event, float], Awaitable[bool]] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> GroupRunner:
        """Create the real PostgreSQL Inbox verifier/finalizer runner.

        Every database operation is one report-bound UoW submitted through this
        composition's canonical admission owner. Finalization uses Gate B's
        T1/T2 fence; unknown T2 commits use the read-only #137 provider and
        required acknowledgements run on the reserved deadline lane. GA-6
        rejection and deadline fallback writes remain unmounted.
        Runtime limits are required inputs; no pool, timeout, parser or scan
        parameter is selected here.

        ``acknowledgement_capacity`` bounds the repository's in-memory
        issued-ACK evidence. ``acknowledgement_max_attempts`` separately
        bounds exact same-closure ACK attempts. Both remain PENDING_PARAMS
        for production and must be explicitly injected; admission capacity is
        not a substitute for the repository evidence bound.
        """
        for name, value in (
            ("lock_timeout_ms", lock_timeout_ms),
            ("statement_timeout_ms", statement_timeout_ms),
            ("max_bytes", max_bytes),
            ("max_depth", max_depth),
            ("candidate_scan_bound", candidate_scan_bound),
            ("due_scan_bound", due_scan_bound),
            ("acknowledgement_capacity", acknowledgement_capacity),
            ("acknowledgement_max_attempts", acknowledgement_max_attempts),
        ):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if not callable(sessions):
            raise TypeError("a trusted PostgreSQL Session factory is required")

        discovery = PostgresCandidateDiscovery(
            sessions,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        trusted_read = PostgresTrustedVerificationReadV1(
            sessions,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
            max_bytes=max_bytes,
            max_depth=max_depth,
        )
        unit_of_work = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )
        owner_instance = uuid4()
        finalizer = FinalizationRepository(
            unit_of_work,
            max_bytes=max_bytes,
            max_depth=max_depth,
            owner_instance=owner_instance,
            acknowledgement_capacity=acknowledgement_capacity,
        )
        settlement = PostgresDeadlineSettlement(
            sessions,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
            owner_instance=owner_instance,
        )
        owner = self.finalization_outcome_owner
        acknowledgement_lock = asyncio.Lock()

        def db_cleanup_is_resolved(
            completion: ManagerResourceCompletion,
        ) -> bool:
            """Trust only this operation's report as consumed by the canonical admission owner."""
            try:
                # The admission owner removes an operation only after a
                # non-conflicting CLEAN, INVALIDATED, or NO_OWNERSHIP report
                # and synchronous outcome delivery. Missing/UNRESOLVED reports
                # remain listed and therefore cannot authorize a fence write.
                return all(
                    item.operation.operation_id
                    != completion.operation.operation_id
                    for item in self._admission.snapshot().unresolved_db_ownership
                )
            except Exception:
                # Failure to inspect ownership is not evidence that cleanup was safe.
                return False

        def is_proven_t2_precommit_failure(
            completion: ManagerResourceCompletion,
        ) -> bool:
            """The exact T2 UoW type guarantees no COMMIT was attempted."""
            identity = completion.operation.owner_identity
            return (
                type(completion.outcome.error) is DependencyUnavailable
                and completion.operation.lane
                is ManagerResourceLane.FINALIZATION_CANDIDATE
                and type(identity) is tuple
                and len(identity) == 2
                and identity[0] == "finalize"
            )

        async def observe_uow(
            *,
            kind: str,
            lane: ManagerResourceLane,
            operation: Callable[..., object],
            wait_after_observation: bool = False,
            detached_reconciler: Callable[
                [ManagerResourceCompletion], Awaitable[bool]
            ] | None = None,
        ) -> ManagerResourceCompletion | None:
            ticket = owner.register(kind, detached_reconciler=detached_reconciler)
            try:
                if lane is ManagerResourceLane.FINALIZATION_CANDIDATE:
                    observation = await self.finalization.candidate_uow(
                        ticket.owner_identity, operation
                    )
                else:
                    observation = await self.finalization.deadline_uow(
                        ticket.owner_identity, operation
                    )
            except BaseException:
                owner.detach(ticket)
                raise

            if observation.state is FinalizationResourceState.SATURATED:
                owner.discard_unsubmitted(ticket)
                return None
            if observation.state is FinalizationResourceState.OUTSTANDING:
                if not wait_after_observation:
                    owner.detach(ticket)
                    return None
            try:
                return await owner.take(ticket)
            except BaseException:
                owner.detach(ticket)
                raise

        async def acknowledge_closure(
            closure: ClosedFence,
            source_completion: ManagerResourceCompletion,
            *,
            attempts_used: int = 0,
        ) -> bool:
            """Repeat only this closure's ACK within its explicit attempt budget."""
            last_completion: ManagerResourceCompletion | None = None
            ack_observation_started = False
            try:
                async with acknowledgement_lock:
                    while attempts_used < acknowledgement_max_attempts:
                        attempts_used += 1

                        async def reconcile_detached_ack(
                            detached: ManagerResourceCompletion,
                        ) -> bool:
                            if not db_cleanup_is_resolved(detached):
                                owner.mark_unresolved(detached)
                                return True
                            error = detached.outcome.error
                            if (
                                type(error) is FinalizationCommitOutcomeUnknown
                                and type(error.expected) is ClosureExpectation
                                and error.expected.closure == closure
                            ):
                                if attempts_used < acknowledgement_max_attempts:
                                    return await acknowledge_closure(
                                        closure,
                                        source_completion,
                                        attempts_used=attempts_used,
                                    )
                                owner.mark_unresolved(detached)
                                return True
                            if error is None:
                                result = detached.outcome.value
                                if (
                                    type(result) is FenceAcknowledged
                                    and result.job_id == closure.intent.job_id
                                ):
                                    return True
                                if (
                                    type(result) is FenceWriteRolledBack
                                    and result.job_id == closure.intent.job_id
                                    and attempts_used < acknowledgement_max_attempts
                                ):
                                    return await acknowledge_closure(
                                        closure,
                                        source_completion,
                                        attempts_used=attempts_used,
                                    )
                            # Deferred, mismatched, failed, or unrecognized outcomes
                            # retain the exact source closure and block lifecycle.
                            owner.mark_unresolved(source_completion)
                            return True

                        def acknowledge(report_sink: UowCleanupReportSink):
                            return finalizer.acknowledge(closure, report=report_sink)

                        # There is no suspension between taking the ACK lock and
                        # this call's bounded submit. Once observe_uow suspends,
                        # its exact ACK ticket is owned by the outcome owner.
                        ack_observation_started = True
                        completion = await observe_uow(
                            kind="fence_acknowledgement",
                            lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                            operation=acknowledge,
                            wait_after_observation=True,
                            detached_reconciler=reconcile_detached_ack,
                        )
                        if completion is None:
                            break
                        last_completion = completion
                        if not db_cleanup_is_resolved(completion):
                            owner.mark_unresolved(completion)
                            return False
                        if completion.outcome.error is not None:
                            error = completion.outcome.error
                            if (
                                type(error) is FinalizationCommitOutcomeUnknown
                                and type(error.expected) is ClosureExpectation
                                and error.expected.closure == closure
                            ):
                                if attempts_used < acknowledgement_max_attempts:
                                    continue
                            break
                        result = completion.outcome.value
                        if (
                            type(result) is FenceAcknowledged
                            and result.job_id == closure.intent.job_id
                        ):
                            return True
                        if (
                            type(result) is FenceWriteRolledBack
                            and result.job_id == closure.intent.job_id
                            and attempts_used < acknowledgement_max_attempts
                        ):
                            continue
                        # Deferred is a no-write capacity signal. The exact source
                        # outcome remains unresolved; never turn it into success.
                        if (
                            type(result) is FenceAcknowledgementDeferred
                            and result.job_id == closure.intent.job_id
                        ):
                            break
                        break
            except asyncio.CancelledError:
                if not ack_observation_started:
                    # Cancellation while waiting for the ACK lock precedes
                    # ownership transfer; retain the exact known close locally.
                    owner.mark_unresolved(source_completion)
                # After observation starts, observe_uow detached the accepted
                # ACK ticket. Its exact late result decides closure ownership.
                raise
            if (
                last_completion is not None
                and type(last_completion.outcome.error)
                is FinalizationCommitOutcomeUnknown
                and type(last_completion.outcome.error.expected)
                is ClosureExpectation
                and last_completion.outcome.error.expected.closure == closure
            ):
                # This completion carries the exact closure even when the
                # accepted ACK COMMIT answer remains unknown.
                owner.mark_unresolved(last_completion)
            else:
                # Deferred/no-effect ACK outcomes do not carry the closure;
                # retain the exact source completion that does.
                owner.mark_unresolved(source_completion)
            return False

        async def reconcile_unknown_commit(
            completion: ManagerResourceCompletion,
        ) -> bool:
            owner_identity = completion.operation.owner_identity
            if (
                type(owner_identity) is tuple
                and len(owner_identity) == 2
                and owner_identity[0] == "finalization_intent"
            ):
                return await reconcile_abandoned_intent(completion)
            error = completion.outcome.error
            if type(error) is not FinalizationCommitOutcomeUnknown:
                return False
            expected = error.expected
            if type(expected) is not FinalizeExpectation:
                return False

            def closure_matches_expectation(closure: ClosedFence) -> bool:
                intent = closure.intent
                return (
                    intent.job_id == expected.job_id
                    and intent.attempt_id == expected.attempt_id
                    and intent.operation_id == expected.operation_id
                    and intent.kind is SettlementKind.FINALIZE
                    and intent.inbox_id == expected.inbox_id
                    and intent.result_id == expected.result_id
                    and intent.version == expected.version
                )

            def reconcile(report_sink: UowCleanupReportSink):
                return settlement.reconcile_settlement(expected, report=report_sink)

            reconciled = await observe_uow(
                kind="reconcile",
                lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                operation=reconcile,
                wait_after_observation=True,
            )
            if reconciled is None or reconciled.outcome.error is not None:
                return False
            result = reconciled.outcome.value
            if type(result) is not FencedReconciliation:
                return False
            if (
                result.action is FenceAction.FINISHED
                and type(result.answer) is Settled
                and result.answer.graph is GraphClass.FINALIZED
            ):
                return True
            if result.action is FenceAction.DONE and type(result.answer) in {
                Settled,
                NotSettled,
            }:
                # DONE means this exact operation's ACK is already known. Only
                # the two coherent FINALIZE graphs are accepted here.
                return result.answer.graph in {
                    GraphClass.FINALIZED,
                    GraphClass.RUNNING,
                }
            if (
                result.action is FenceAction.ACKNOWLEDGE
                and type(result.closure) is ClosedFence
                and result.closure.closed_as in {ClosedAs.NO_EFFECT, ClosedAs.ROLLED_BACK}
                and closure_matches_expectation(result.closure)
            ):
                return await acknowledge_closure(result.closure, reconciled)
            if (
                result.action is FenceAction.TIGHTEN
                and type(result.reason) is UnresolvedReason
            ):
                intent = FenceIntent(
                    expected.job_id,
                    expected.attempt_id,
                    expected.operation_id,
                    SettlementKind.FINALIZE,
                    expected.inbox_id,
                    expected.result_id,
                    None,
                    expected.version,
                )

                def tighten(report_sink: UowCleanupReportSink):
                    return finalizer.mark_unresolved(
                        intent, result.reason, report=report_sink
                    )

                tightened = await observe_uow(
                    kind="fence_unresolved",
                    lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                    operation=tighten,
                    wait_after_observation=True,
                )
                if tightened is not None and type(tightened.outcome.value) is FenceMarked:
                    owner.mark_unresolved(completion)
                return False
            return False

        async def close_rolled_back_and_acknowledge(
            intent: FenceIntent,
            source_completion: ManagerResourceCompletion,
            *,
            kind: str,
        ) -> bool:
            def close_rolled_back(report_sink: UowCleanupReportSink):
                return finalizer.close_rolled_back(intent, report=report_sink)

            def exact_closed_fence(
                completion: ManagerResourceCompletion,
            ) -> ClosedFence | None:
                if not db_cleanup_is_resolved(completion):
                    return None
                if completion.outcome.error is not None:
                    expected = getattr(completion.outcome.error, "expected", None)
                    closure = (
                        expected.closure
                        if type(completion.outcome.error)
                        is FinalizationCommitOutcomeUnknown
                        and type(expected) is ClosureExpectation
                        else None
                    )
                else:
                    closure = completion.outcome.value
                if (
                    type(closure) is not ClosedFence
                    or closure.intent != intent
                    or closure.closed_as is not ClosedAs.ROLLED_BACK
                ):
                    return None
                return closure

            async def reconcile_detached_close(
                detached: ManagerResourceCompletion,
            ) -> bool:
                """Keep a cancelled close ticket owned through exact ACK."""
                closure = exact_closed_fence(detached)
                if closure is None:
                    owner.mark_unresolved(source_completion)
                    return True
                # ACK itself is a tracked owner operation. If its outcome is
                # uncertain/deferred, acknowledge_closure retains the exact
                # source completion (or exact ACK completion) as unresolved.
                await acknowledge_closure(closure, detached)
                return True

            closed = await observe_uow(
                kind=kind,
                lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                operation=close_rolled_back,
                wait_after_observation=True,
                detached_reconciler=reconcile_detached_close,
            )
            if closed is None or not db_cleanup_is_resolved(closed):
                return False
            closure = exact_closed_fence(closed)
            if closure is None:
                return False
            # Retain the close completion because it carries the exact closure
            # if the following ACK is deferred or has an unknown answer. The
            # ACK lock acquisition is part of this handoff: cancellation before
            # an ACK ticket exists must not orphan a durable CLOSED intent.
            try:
                return await acknowledge_closure(closure, closed)
            except asyncio.CancelledError:
                # acknowledge_closure distinguishes cancellation before ACK
                # ownership transfer from cancellation of a tracked ACK UoW.
                raise
            except BaseException:
                owner.mark_unresolved(closed)
                raise

        async def reconcile_detached_finalization(
            completion: ManagerResourceCompletion,
            intent: FenceIntent,
        ) -> bool:
            """Handle the exact T2 result when its runner detached."""
            if type(completion.outcome.error) is FinalizationCommitOutcomeUnknown:
                return await reconcile_unknown_commit(completion)
            if completion.outcome.error is not None:
                if (
                    is_proven_t2_precommit_failure(completion)
                    and db_cleanup_is_resolved(completion)
                ):
                    return await close_rolled_back_and_acknowledge(
                        intent,
                        completion,
                        kind="detached_finalize_precommit_close",
                    )
                return False
            result = completion.outcome.value
            if report_worker_security_hold(result):
                # The provider contract carries a T2 hold inside
                # NoEffectClosed so its exact closure can still be ACKed. A
                # direct T2 answer lacks that closure and is not proof that
                # the operation registry can settle.
                return False
            if type(result) is Finalized:
                return result.job_id == intent.job_id
            if type(result) is NoEffectClosed:
                closure = result.closure
                if (
                    type(closure) is not ClosedFence
                    or closure.intent != intent
                    or closure.closed_as is not ClosedAs.NO_EFFECT
                ):
                    return False
                report_worker_security_hold(result.outcome)
                return await acknowledge_closure(closure, completion)
            if type(result) is FinalizeRolledBack:
                expected = FinalizeExpectation(
                    intent.job_id,
                    intent.attempt_id,
                    intent.inbox_id,
                    intent.result_id,
                    intent.operation_id,
                    intent.version,
                )
                if type(result.expected) is not FinalizeExpectation or result.expected != expected:
                    return False
                return await close_rolled_back_and_acknowledge(
                    intent,
                    completion,
                    kind="detached_finalize_rollback_close",
                )
            if type(result) is FenceWriteRolledBack:
                if result.job_id != intent.job_id:
                    return False
                return await close_rolled_back_and_acknowledge(
                    intent,
                    completion,
                    kind="detached_finalize_no_effect_close",
                )
            # Unknown and contradictory result types are never positive proof.
            return False

        async def reconcile_abandoned_intent(
            completion: ManagerResourceCompletion,
        ) -> bool:
            """An unobserved T1 may be closed only because its caller never sent T2."""
            error = completion.outcome.error
            if error is None:
                opened = completion.outcome.value
                if type(opened) in {IntentOpened, IntentAlreadyOpen}:
                    intent = opened.intent
                else:
                    # T1 returned a known no-open result (for example, a held
                    # fence or proven rollback); no T2 could have been sent.
                    report_worker_security_hold(opened)
                    return True
            elif (
                type(error) is FinalizationCommitOutcomeUnknown
                and type(error.expected) is IntentExpectation
            ):
                intent = error.expected.intent
                if type(intent) is not FenceIntent:
                    return False

                def read_intent(report_sink: UowCleanupReportSink):
                    return finalizer.read_fence(intent.job_id, report=report_sink)

                readback = await observe_uow(
                    kind="late_finalization_intent_readback",
                    lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                    operation=read_intent,
                    wait_after_observation=True,
                )
                snapshot = (
                    readback.outcome.value
                    if readback is not None and readback.outcome.error is None
                    else None
                )
                if not (
                    snapshot is not None
                    and snapshot.state is FenceState.OPEN
                    and snapshot.operation_id == intent.operation_id
                    and snapshot.kind is SettlementKind.FINALIZE
                    and snapshot.version == intent.version
                    and snapshot.owner_instance == owner_instance
                ):
                    return False
            else:
                return False

            def close_rolled_back(report_sink: UowCleanupReportSink):
                return finalizer.close_rolled_back(intent, report=report_sink)

            closed = await observe_uow(
                kind="late_finalization_intent_close",
                lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                operation=close_rolled_back,
                wait_after_observation=True,
            )
            if closed is None:
                return False
            if closed.outcome.error is not None:
                error = closed.outcome.error
                expected = getattr(error, "expected", None)
                closure = (
                    expected.closure
                    if type(error) is FinalizationCommitOutcomeUnknown
                    and type(expected) is ClosureExpectation
                    else None
                )
                return (
                    type(closure) is ClosedFence
                    and closure.intent == intent
                    and closure.closed_as is ClosedAs.ROLLED_BACK
                    and await acknowledge_closure(closure, closed)
                )
            return (
                type(closed.outcome.value) is ClosedFence
                and closed.outcome.value.intent == intent
                and closed.outcome.value.closed_as is ClosedAs.ROLLED_BACK
                and await acknowledge_closure(closed.outcome.value, closed)
            )

        def report_worker_security_hold(outcome: object) -> bool:
            """Recognize only the canonical optional provider result and alert safely."""
            held_type = getattr(finalization_contract_types, "SecurityHeld", None)
            if not isinstance(held_type, type) or type(outcome) is not held_type:
                return False
            logger.warning("manager_finalization_worker_security_hold")
            return True

        owner.set_late_reconciler(reconcile_unknown_commit)

        candidate_cursor: PendingCursor | None = None
        due_cursor = None

        async def locate_candidate() -> CandidateLocator | None:
            nonlocal candidate_cursor
            requested_cursor = candidate_cursor

            def discover(report_sink: UowCleanupReportSink) -> CandidateBatch:
                return discovery.list_pending_candidates(
                    requested_cursor,
                    candidate_scan_bound,
                    report=report_sink,
                )

            try:
                completion = await observe_uow(
                    kind="candidate_discovery",
                    lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                    operation=discover,
                )
            except DependencyUnavailable:
                logger.info("manager_finalization_candidate_discovery_unavailable")
                return None
            if completion is None:
                return None
            if completion.outcome.error is not None:
                raise completion.outcome.error
            batch = completion.outcome.value
            if type(batch) is not CandidateBatch:
                raise TypeError("candidate discovery returned an invalid batch")
            if not batch.candidates:
                candidate_cursor = None
                return None
            candidate = batch.candidates[0]
            if type(candidate) is not CandidateLocator:
                raise TypeError("candidate discovery returned an invalid locator")
            candidate_cursor = PendingCursor(candidate.received_at, candidate.inbox_id)
            return candidate

        async def load_evidence(
            candidate: CandidateLocator,
        ) -> VerificationSnapshotV1:
            def read(report_sink: UowCleanupReportSink) -> VerificationSnapshotV1:
                return trusted_read.read_verification_snapshot(
                    candidate.inbox_id,
                    report=report_sink,
                )

            completion = await observe_uow(
                kind="trusted_read",
                lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                operation=read,
            )
            if completion is None:
                raise FinalizationObservationPending()
            if completion.outcome.error is not None:
                raise completion.outcome.error
            snapshot = completion.outcome.value
            if type(snapshot) is not VerificationSnapshotV1:
                raise TypeError("trusted verification read returned an invalid snapshot")
            return snapshot

        async def verify(evidence: VerificationSnapshotV1):
            return verify_snapshot_v1(
                evidence,
                max_bytes=max_bytes,
                max_depth=max_depth,
            )

        async def finalize(
            candidate: CandidateLocator,
            _evidence: VerificationSnapshotV1,
            verdict: VerifiedV1Receipt | RejectedV1Receipt,
        ) -> object:
            if type(verdict) is RejectedV1Receipt:
                # GA-6 is held. Do not call reject_candidate or mutate durable
                # state from an unapproved rejection-provenance path.
                logger.info("manager_finalization_rejection_held_ga6")
                return None
            if type(verdict) is not VerifiedV1Receipt:
                raise TypeError("verifier returned an invalid typed verdict")

            operation_id = uuid4()

            def open_intent(report_sink: UowCleanupReportSink):
                return finalizer.open_intent(
                    candidate.job_id,
                    SettlementKind.FINALIZE,
                    operation_id,
                    inbox_id=verdict.inbox_id,
                    result_id=verdict.result_id,
                    report=report_sink,
                )

            opened = await observe_uow(
                kind="finalization_intent",
                lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                operation=open_intent,
                wait_after_observation=True,
            )
            if opened is None:
                return None
            if opened.outcome.error is not None:
                error = opened.outcome.error
                if (
                    type(error) is not FinalizationCommitOutcomeUnknown
                    or type(error.expected) is not IntentExpectation
                ):
                    raise error
                intent = error.expected.intent

                def read_intent(report_sink: UowCleanupReportSink):
                    return finalizer.read_fence(candidate.job_id, report=report_sink)

                readback = await observe_uow(
                    kind="finalization_intent_reconciliation",
                    lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                    operation=read_intent,
                    wait_after_observation=True,
                )
                snapshot = (
                    readback.outcome.value
                    if readback is not None and readback.outcome.error is None
                    else None
                )
                if not (
                    type(intent) is FenceIntent
                    and snapshot is not None
                    and snapshot.state is FenceState.OPEN
                    and snapshot.operation_id == intent.operation_id
                    and snapshot.kind is SettlementKind.FINALIZE
                    and snapshot.version == intent.version
                    and snapshot.owner_instance == owner_instance
                    and intent.operation_id == operation_id
                    and intent.inbox_id == verdict.inbox_id
                    and intent.result_id == verdict.result_id
                ):
                    owner.mark_unresolved(opened)
                    raise ManagerFinalizationCommitUnresolved()
            else:
                intent_result = opened.outcome.value
                if type(intent_result) is IntentOpened:
                    intent = intent_result.intent
                elif type(intent_result) is IntentAlreadyOpen:
                    intent = intent_result.intent
                else:
                    # A held slot, stale candidate, terminal graph, or rolled
                    # back T1 is not authority to send T2.
                    report_worker_security_hold(intent_result)
                    return intent_result

            # Make the post-T1/pre-T2 cancellation point explicit. If canceled
            # here, the already-completed T1 is handed to the outcome owner,
            # which readbacks and closes only that exact unused intent.
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                await owner.reconcile_observed(opened)
                raise

            def commit(report_sink: UowCleanupReportSink):
                return finalizer.finalize_one(
                    candidate.job_id,
                    verdict,
                    intent,
                    report=report_sink,
                )

            async def reconcile_detached(
                detached: ManagerResourceCompletion,
            ) -> bool:
                return await reconcile_detached_finalization(detached, intent)

            completion = await observe_uow(
                kind="finalize",
                lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                operation=commit,
                detached_reconciler=reconcile_detached,
            )
            if completion is None:
                return None
            if type(completion.outcome.error) is FinalizationCommitOutcomeUnknown:
                if await owner.reconcile_observed(completion):
                    return _FinalizationCommitReconciled(candidate.job_id)
                raise ManagerFinalizationCommitUnresolved()
            if completion.outcome.error is not None:
                if is_proven_t2_precommit_failure(completion):
                    if (
                        db_cleanup_is_resolved(completion)
                        and await close_rolled_back_and_acknowledge(
                            intent,
                            completion,
                            kind="finalization_precommit_close",
                        )
                    ):
                        logger.info("manager_finalization_precommit_failure_closed")
                        return None
                    owner.mark_unresolved(completion)
                    raise ManagerFinalizationCommitUnresolved() from None
                raise completion.outcome.error
            result = completion.outcome.value
            if type(result) in {
                FinalizeRolledBack,
                FenceWriteRolledBack,
                RejectedCandidate,
            }:
                # This result proves T2 did not commit (or abandoned before a
                # COMMIT). Close only that exact OPEN intent as ROLLED_BACK.
                if not await close_rolled_back_and_acknowledge(
                    intent,
                    completion,
                    kind="finalization_rolled_back_close",
                ):
                    owner.mark_unresolved(completion)
                    raise ManagerFinalizationCommitUnresolved()
                return result
            if type(result) is NoEffectClosed:
                report_worker_security_hold(result.outcome)
                if not await acknowledge_closure(result.closure, completion):
                    raise ManagerFinalizationCommitUnresolved()
                result = result.outcome
            elif report_worker_security_hold(result):
                owner.mark_unresolved(completion)
                raise ManagerFinalizationCommitUnresolved()
            elif type(result) is FenceLost:
                owner.mark_unresolved(completion)
                raise ManagerFinalizationCommitUnresolved()
            if type(result) is PrecedingPending:
                # The provider's cursor is authoritative only within its scan;
                # restart the next candidate pass from the head.
                nonlocal candidate_cursor
                candidate_cursor = None
            return result

        async def evaluate_deadlines() -> DueBatch | None:
            nonlocal due_cursor
            requested_cursor = due_cursor

            def scan_due(report_sink: UowCleanupReportSink) -> DueBatch:
                return discovery.list_due_running_jobs(
                    requested_cursor,
                    due_scan_bound,
                    report=report_sink,
                )

            try:
                completion = await observe_uow(
                    kind="deadline_scan",
                    lane=ManagerResourceLane.FINALIZATION_DEADLINE,
                    operation=scan_due,
                )
            except DependencyUnavailable:
                logger.info("manager_finalization_deadline_discovery_unavailable")
                return None
            if completion is None:
                return None
            if completion.outcome.error is not None:
                raise completion.outcome.error
            batch = completion.outcome.value
            if type(batch) is not DueBatch:
                raise TypeError("deadline discovery returned an invalid batch")
            due_cursor = batch.next_after if batch.has_more else None
            if batch.jobs:
                # Gate B remains HOLD. Discovery is read-only and no fallback
                # write is issued from the composition root.
                logger.info(
                    "manager_finalization_deadline_fallback_held",
                    extra={"due_job_count": len(batch.jobs)},
                )
            return batch

        def transient(error: Exception) -> bool:
            return type(error) in {
                FinalizationObservationPending,
                DependencyUnavailable,
                TrustedReadUnavailableV1,
            }

        def report_transient(
            _candidate: CandidateLocator,
            category: str,
        ) -> None:
            logger.info(
                "manager_finalization_dependency_unavailable",
                extra={"failure_category": category},
            )

        coordinator = InboxFinalizationCoordinator(
            locate_candidate=locate_candidate,
            load_evidence=load_evidence,
            verify=verify,
            finalize=finalize,
            evaluate_deadlines=evaluate_deadlines,
            is_transient_dependency_failure=transient,
            report_transient_dependency_failure=report_transient,
        )

        async def wait_for_stop_or_owner_failure(
            stop_event: asyncio.Event,
            seconds: float,
        ) -> bool:
            wait = wait_for_interval
            if wait is None:
                async def wait(stop: asyncio.Event, delay: float) -> bool:
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=delay)
                    except TimeoutError:
                        return stop.is_set()
                    return True

            interval_task = asyncio.create_task(wait(stop_event, seconds))
            fatal_task = asyncio.create_task(owner.fatal_event.wait())
            try:
                done, pending = await asyncio.wait(
                    (interval_task, fatal_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if fatal_task in done and owner.has_fatal_outcome:
                    return True
                return interval_task.result()
            finally:
                for task in (interval_task, fatal_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(interval_task, fatal_task, return_exceptions=True)

        async def run(context) -> None:
            if context.group is not ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE:
                raise ValueError("Finalization runner requires its dedicated Manager group")

            async def cycle() -> None:
                await coordinator.run_once()
                if owner.has_fatal_outcome:
                    raise ManagerFinalizationCommitUnresolved()

            poller_options: dict[str, object] = {
                "cycle": cycle,
                "stop_event": context.stop_event,
                "claim_allowed": lambda: context.claims_allowed,
                "on_cycle_completed": context.heartbeat,
                "wait_for_interval": wait_for_stop_or_owner_failure,
            }
            if monotonic_clock is not None:
                poller_options["monotonic_clock"] = monotonic_clock
            await InboxFinalizationPoller(**poller_options).run()  # type: ignore[arg-type]
            if owner.has_fatal_outcome:
                raise ManagerFinalizationCommitUnresolved()

        return run



class ManagerSignerReadinessResourceAdapter:
    """Run G1 key read and proof through bounded ownership in two phases.

    The active-key read is a whole UoW submitted through ``submit_db`` with
    this operation's cleanup capability. The proof is attempted only after its
    exact completion callback ran and the same operation has no unresolved DB
    ownership or outcome delivery. The proof runs through this same admission
    owner's bounded executor and outcome registry with zero DB connections;
    only the DB connection and DB reservation are released before HTTP. The
    adapter submits only the canonical verifier's ``prove`` method with its
    typed read result; the admission owner does not prove arbitrary callables
    are DB-free.
    """

    def __init__(
        self,
        admission: ManagerResourceAdmission,
        verifier: SignerReadinessVerifier,
        on_outcome: Callable[[ManagerResourceCompletion], Any],
        *,
        scheduler: SchedulerResourceAdapter | None = None,
    ) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if type(verifier) is not SignerReadinessVerifier:
            raise TypeError("verifier must be the canonical SignerReadinessVerifier")
        if not callable(on_outcome):
            raise TypeError("on_outcome must be callable")
        self._admission = admission
        self._verifier = verifier
        self._on_outcome = on_outcome
        if scheduler is not None and scheduler._admission is not admission:
            raise TypeError("signer readiness must use the same Manager admission owner")
        self._scheduler = scheduler

    async def for_worker(self, worker_id: UUID) -> SignerReadiness | SignerNotReady:
        """Read one trusted key snapshot, then prove it only after DB cleanup."""

        if self._scheduler is None:
            read_completion = await self._submit_and_observe(
                lambda on_outcome: self._admission.submit_db(
                    ManagerResourceLane.SCHEDULER,
                    ManagerResourceVector(1, 1, 1),
                    self._verifier.read_key_snapshot,
                    worker_id,
                    on_outcome=on_outcome,
                )
            )
            if read_completion.outcome.error is not None:
                raise read_completion.outcome.error
            read = read_completion.outcome.value
        else:
            read = await self._scheduler.observe_uow(
                lambda: self._scheduler.submit(
                    self._verifier.read_key_snapshot,
                    worker_id,
                    owner_identity=("signer-key-read", str(worker_id)),
                ),
                repeatable=True,
                operation_kind="signer-key-read",
            )
        if type(read) is SignerNotReady:
            return read
        if type(read) is not SignerKeyReadV1:
            raise TypeError("G1 key read returned an invalid typed outcome")

        # submit_db's synchronous observer has consumed the operation-bound
        # report and released this operation's executor/DB reservations before
        # this coroutine resumes. Submit the blocking HTTP/verification step
        # through the same owner with an executor slot and registry entry but
        # zero DB connections. It cannot run via verify(), which would reacquire
        # keys outside the canonical owner.
        proof_completion = await self._submit_and_observe(
            lambda on_outcome: self._admission.submit_non_db(
                ManagerResourceLane.SCHEDULER,
                ManagerResourceVector(1, 0, 1),
                self._verifier.prove,
                read,
                on_outcome=on_outcome,
            ),
            deliver_to_manager_owner=False,
        )
        if proof_completion.outcome.error is not None:
            raise proof_completion.outcome.error
        proof = proof_completion.outcome.value
        if type(proof) not in {SignerReadiness, SignerNotReady}:
            raise TypeError("G1 proof returned an invalid typed outcome")
        return proof

    async def _submit_and_observe(
        self, submit, *, deliver_to_manager_owner: bool = True
    ) -> ManagerResourceCompletion:
        loop = asyncio.get_running_loop()
        delivered = asyncio.Event()
        completions: list[ManagerResourceCompletion] = []

        def observe(completion: ManagerResourceCompletion) -> None:
            try:
                if deliver_to_manager_owner:
                    self._on_outcome(completion)
            finally:
                completions.append(completion)
                # Wake only after ManagerResourceAdmission has finished its
                # cleanup, callback accounting, and per-operation release.
                loop.call_soon(delivered.set)

        submit(observe)
        await delivered.wait()
        if len(completions) != 1:
            raise RuntimeError("Manager G1 operation completion was not unique")
        completion = completions[0]
        operation_id = completion.operation.operation_id
        snapshot = self._admission.snapshot()

        unresolved_db = tuple(
            ownership
            for ownership in snapshot.unresolved_db_ownership
            if ownership.operation.operation_id == operation_id
        )
        if unresolved_db:
            raise ManagerResourceOwnershipError(unresolved_db)

        unresolved_operations = tuple(
            operation
            for operation in snapshot.unresolved_operations
            if operation.operation_id == operation_id
        )
        if unresolved_operations:
            unresolved_completions = tuple(
                item
                for item in self._admission.unresolved_outcome_completions()
                if item.operation.operation_id == operation_id
            )
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_operations,
                unresolved_completions=unresolved_completions,
            )
        return completion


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
        result = await handle.wait()
        # Worker return alone does not attest cleanup. Admission's callback
        # accounts the operation-bound report on this loop before startup may
        # consume a successful readiness result.
        await asyncio.sleep(0)
        snapshot = self._admission.snapshot()
        if snapshot.unresolved_outcome_deliveries:
            raise ManagerResourceOutcomeDeliveryError(
                snapshot.unresolved_outcome_deliveries,
                unresolved_completions=self._admission.unresolved_outcome_completions(),
            )
        if snapshot.db_admissions_closed:
            raise ManagerResourceOwnershipError(snapshot.unresolved_db_ownership)
        if result is not None:
            raise TypeError("readiness operation must return None on success")


class SchedulerResourceAdapter:
    """Scheduler UoW submit port bound to the composition's admission owner."""

    def __init__(self, admission: ManagerResourceAdmission, on_outcome: Callable) -> None:
        if not isinstance(admission, ManagerResourceAdmission):
            raise TypeError("admission must be a ManagerResourceAdmission")
        if not callable(on_outcome):
            raise TypeError("on_outcome must be callable")
        self._admission = admission
        self._on_outcome = on_outcome
        self._allocation_tasks = set()
        self._allocation_failures = []
        self._allocation_reservations = 0
        self._allocation_overflow = False
        self._pending_allocation_reconciliations: dict[
            tuple[UUID, UUID, UUID, UUID], _PendingAllocationReconciliation
        ] = {}
        self._recovery_runtime: _SchedulerRecoveryRuntime | None = None
        self._completion_events: dict[object, asyncio.Event] = {}

    def configure_recovery(
        self,
        *,
        stop_event: asyncio.Event,
        claims_allowed: Callable[[], bool],
        wait_for_interval: WaitForInterval,
        scan_interval_seconds: float,
    ) -> None:
        if not isinstance(stop_event, asyncio.Event):
            raise TypeError("scheduler recovery requires the Supervisor stop event")
        if not callable(claims_allowed) or not callable(wait_for_interval):
            raise TypeError("scheduler recovery lifecycle callbacks are required")
        if (
            isinstance(scan_interval_seconds, bool)
            or not isinstance(scan_interval_seconds, (int, float))
            or scan_interval_seconds <= 0
        ):
            raise ValueError("scan_interval_seconds must be positive")
        self._recovery_runtime = _SchedulerRecoveryRuntime(
            stop_event,
            claims_allowed,
            wait_for_interval,
            float(scan_interval_seconds),
        )

    def clear_recovery(self) -> None:
        self._recovery_runtime = None

    def submit(self, operation, /, *args, owner_identity=None, **kwargs):
        return self._submit_db(
            operation,
            *args,
            owner_identity=owner_identity,
            **kwargs,
        )

    def _submit_db(self, operation, /, *args, owner_identity=None, **kwargs):
        loop = asyncio.get_running_loop()
        delivered = asyncio.Event()

        def observe_completion(completion) -> None:
            try:
                self._on_outcome(completion)
            finally:
                # ManagerResourceAdmission accounts cleanup and releases its
                # operation after the synchronous callback returns.
                loop.call_soon(delivered.set)

        handle = self._admission.submit_db(
            ManagerResourceLane.SCHEDULER,
            ManagerResourceVector(1, 1, 1),
            operation,
            *args,
            on_outcome=observe_completion,
            owner_identity=owner_identity,
            **kwargs,
        )
        self._completion_events[handle] = delivered
        return handle

    def submit_owned(self, operation, /, *, owner_identity: str | tuple[str, str]):
        """Submit a report-bound DB operation with stable redacted ownership."""
        return self._submit_db(
            operation,
            owner_identity=owner_identity,
        )

    async def observe(self, handle):
        """Do not advance the Scheduler after ownership or delivery fails."""
        delivered = self._completion_events.pop(handle, None)
        try:
            result = await handle.wait()
        except asyncio.CancelledError:
            # Caller cancellation never transfers the accepted DB operation's
            # ownership to this waiter; the admission owner still drains it.
            raise
        except BaseException:
            if delivered is None:
                await asyncio.sleep(0)
            else:
                await delivered.wait()
            self._check_observation_barriers()
            raise
        if delivered is None:
            # Compatibility for a direct handle from the same admission owner.
            await asyncio.sleep(0)
        else:
            await delivered.wait()
        self._check_observation_barriers()
        return result

    def _check_observation_barriers(self) -> None:
        snapshot = self._admission.snapshot()
        if snapshot.unresolved_outcome_deliveries:
            raise ManagerResourceOutcomeDeliveryError(
                snapshot.unresolved_outcome_deliveries,
                unresolved_completions=self._admission.unresolved_outcome_completions(),
            )
        if snapshot.db_admissions_closed:
            raise ManagerResourceOwnershipError(snapshot.unresolved_db_ownership)

    async def observe_uow(
        self,
        submit,
        *,
        repeatable: bool,
        operation_kind: str,
        max_attempts: int = SCHEDULER_UOW_MAX_ATTEMPTS,
    ):
        """Observe one report-bound operation with the approved retry cap.

        ``submit`` creates one fresh canonical Manager UoW per call. Retry
        spacing reuses the Supervisor's configured scan wait. A typed exception
        alone never authorizes a replay: its SQLSTATE, cleanup report, outcome
        delivery, admission state and operation repeatability must all qualify.
        """
        if not callable(submit) or type(repeatable) is not bool:
            raise TypeError("a UoW submit factory and repeatability decision are required")
        if not isinstance(operation_kind, str) or not operation_kind:
            raise ValueError("operation_kind must be a non-empty string")
        if (
            type(max_attempts) is not int
            or not 1 <= max_attempts <= SCHEDULER_UOW_MAX_ATTEMPTS
        ):
            raise ValueError("max_attempts must be within the approved three-attempt bound")

        runtime = self._recovery_runtime
        attempt_limit = max_attempts if runtime is not None and repeatable else 1
        for attempt in range(1, attempt_limit + 1):
            if runtime is not None and (
                runtime.stop_event.is_set() or not runtime.claims_allowed()
            ):
                raise SchedulerRecoveryStopped()
            try:
                result = await self.observe(submit())
            except DependencyUnavailable as error:
                if not repeatable or not self._retry_is_authorized(error):
                    raise
                if attempt >= attempt_limit:
                    if runtime is None:
                        raise
                    logger.warning(
                        "manager_scheduler_uow_retry_exhausted",
                        extra={"manager_operation_kind": operation_kind},
                    )
                    raise SchedulerUowRetryExhausted(operation_kind) from None
                if runtime is None:
                    raise
                if self._admission.snapshot().lifecycle is not ManagerResourceAdmissionState.ACCEPTING:
                    raise
                if await runtime.wait_for_interval(
                    runtime.stop_event, runtime.scan_interval_seconds
                ):
                    raise SchedulerRecoveryStopped() from None
                continue

            return result

        raise AssertionError("bounded scheduler UoW loop exited without an outcome")

    def _retry_is_authorized(self, error: DependencyUnavailable) -> bool:
        if (
            type(error) is not DependencyUnavailable
            or error.sqlstate not in _SAFE_PRECOMMIT_RETRY_SQLSTATES
            or error.constraint is not None
            or error.uow_cleanup not in {Cleanup.CLEAN, Cleanup.INVALIDATED}
        ):
            return False
        snapshot = self._admission.snapshot()
        return (
            snapshot.lifecycle is ManagerResourceAdmissionState.ACCEPTING
            and not snapshot.db_admissions_closed
            and not snapshot.unresolved_outcome_deliveries
        )

    async def resolve_allocation(self, submit_factory, unit_of_work):
        """Reserve bounded identity capacity before TX-ALLOCATE is submitted.

        Production must pass a submission factory so the reservation exists
        before the write can be accepted. A raw, already-submitted handle cannot
        provide that ownership guarantee and is rejected.
        """
        if not callable(submit_factory):
            raise TypeError("allocation resolution requires a submission factory")
        last_handle = None

        async def resolve():
            nonlocal last_handle
            reservation_held = False
            try:
                self._reserve_allocation_identity_capacity()
                reservation_held = True

                def submit():
                    nonlocal last_handle
                    last_handle = submit_factory()
                    return last_handle

                result = await self.observe_uow(
                    submit,
                    repeatable=True,
                    operation_kind="allocation",
                )
                if type(result) is CommitOutcomeUnknown:
                    expected = (
                        result.listing_id,
                        result.job_id,
                        result.attempt_id,
                        result.event_id,
                    )
                    record = self._remember_pending_allocation(
                        expected,
                        unit_of_work,
                        reservation_held=reservation_held,
                    )
                    reservation_held = False
                    if not await self._reconcile_pending_allocation(record):
                        raise AllocationReconciliationDeferred(expected)
                    return result
                if type(result) not in {Allocated, Blocked, Noop}:
                    raise TypeError("invalid allocation outcome")
                return result
            except (
                SchedulerUowRetryExhausted,
                SchedulerRecoveryStopped,
                AllocationReconciliationDeferred,
                AllocationCapacityDeferred,
            ):
                raise
            except BaseException:
                outcome = None
                if last_handle is not None:
                    try:
                        outcome = last_handle.outcome()
                    except asyncio.InvalidStateError:
                        outcome = None
                value = None if outcome is None else outcome.value
                if type(value) is CommitOutcomeUnknown:
                    expected = (
                        value.listing_id,
                        value.job_id,
                        value.attempt_id,
                        value.event_id,
                    )
                    self._remember_pending_allocation(
                        expected,
                        unit_of_work,
                        reservation_held=reservation_held,
                    )
                    reservation_held = False
                else:
                    identity = ("allocation", "pending")
                    if type(value) is Allocated:
                        identity = (str(value.job_id), str(value.attempt_id))
                    self._allocation_failures.append(identity)
                raise
            finally:
                if reservation_held:
                    self._release_allocation_identity_reservation()

        task = self._create_owned_allocation_task(resolve(), "allocation")
        return await asyncio.shield(task)

    def _reserve_allocation_identity_capacity(self) -> None:
        bound = self._admission.snapshot().capacity.outstanding_operations
        owned = (
            len(self._pending_allocation_reconciliations)
            + len(self._allocation_failures)
            + self._allocation_reservations
        )
        if self._allocation_overflow or owned >= bound:
            raise AllocationCapacityDeferred()
        self._allocation_reservations += 1

    def _release_allocation_identity_reservation(self) -> None:
        if self._allocation_reservations < 1:
            raise AssertionError("allocation identity reservation underflow")
        self._allocation_reservations -= 1

    def _create_owned_allocation_task(self, awaitable, task_kind: str):
        bound = self._admission.snapshot().capacity.outstanding_operations
        # A task and its pending identity can represent the same unknown
        # allocation. Pending identities have their own cap below.
        owned = len(self._allocation_tasks) + len(self._allocation_failures)
        if owned >= bound:
            self._allocation_overflow = True
            raise self._allocation_owner_error()
        task = asyncio.create_task(awaitable, name=f"manager:{task_kind}-reconciliation")
        self._allocation_tasks.add(task)

        def finished(done):
            self._allocation_tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return task

    def _remember_pending_allocation(
        self,
        expected: tuple[UUID, UUID, UUID, UUID],
        unit_of_work: PostgresUnitOfWork,
        *,
        reservation_held: bool = False,
    ) -> _PendingAllocationReconciliation:
        existing = self._pending_allocation_reconciliations.get(expected)
        if existing is not None:
            if reservation_held:
                self._release_allocation_identity_reservation()
            return existing
        bound = self._admission.snapshot().capacity.outstanding_operations
        reserved_elsewhere = self._allocation_reservations - int(reservation_held)
        if reserved_elsewhere < 0:
            raise AssertionError("allocation identity reservation underflow")
        owned_elsewhere = (
            len(self._pending_allocation_reconciliations)
            + len(self._allocation_failures)
            + reserved_elsewhere
        )
        if owned_elsewhere >= bound:
            self._allocation_overflow = True
            raise self._allocation_owner_error()
        if reservation_held:
            self._release_allocation_identity_reservation()
        record = _PendingAllocationReconciliation(expected, unit_of_work)
        self._pending_allocation_reconciliations[expected] = record
        return record

    async def _reconcile_pending_allocation(
        self, record: _PendingAllocationReconciliation
    ) -> bool:
        expected = record.expected
        for attempt in range(1, SCHEDULER_UOW_MAX_ATTEMPTS + 1):
            try:
                # One UoW per readback: the three-read D3 budget is shared
                # across inconclusive answers and transient read failures.
                reconciled = await self.observe_uow(
                    lambda: self.submit_allocation_reconciliation(
                        record.unit_of_work,
                        expected=expected,
                    ),
                    repeatable=True,
                    operation_kind="allocation-reconciliation",
                    max_attempts=1,
                )
            except SchedulerUowRetryExhausted:
                reconciled = None
            if type(reconciled) is AllocationNotCommitted:
                self._pending_allocation_reconciliations.pop(expected, None)
                return True
            if type(reconciled) is AllocationCommitted and (
                reconciled.job_id,
                reconciled.attempt_id,
                reconciled.event_id,
            ) == expected[1:]:
                self._pending_allocation_reconciliations.pop(expected, None)
                return True
            if reconciled is not None and type(reconciled) is not AllocationUnknown:
                raise TypeError("allocation reconciliation returned an invalid outcome")
            if attempt == SCHEDULER_UOW_MAX_ATTEMPTS:
                break
            runtime = self._recovery_runtime
            if runtime is None:
                break
            if runtime.stop_event.is_set() or not runtime.claims_allowed():
                raise SchedulerRecoveryStopped()
            if await runtime.wait_for_interval(
                runtime.stop_event, runtime.scan_interval_seconds
            ):
                raise SchedulerRecoveryStopped() from None
        return False

    async def reconcile_pending_allocations(self) -> frozenset[UUID]:
        """Run at most three read-only checks per pending outcome on this scan."""
        pending_listings: set[UUID] = set()
        for record in tuple(self._pending_allocation_reconciliations.values()):
            task = self._create_owned_allocation_task(
                self._reconcile_pending_allocation(record),
                "allocation-reconciliation",
            )
            if not await asyncio.shield(task):
                pending_listings.add(record.expected[0])
        return frozenset(pending_listings)

    def has_pending_allocation_for_listing(self, listing_id: UUID) -> bool:
        return any(
            expected[0] == listing_id
            for expected in self._pending_allocation_reconciliations
        )

    def _allocation_owner_error(self) -> ManagerResourceOutcomeDeliveryError:
        identities: list[tuple[str, str]] = list(self._allocation_failures)
        for expected in self._pending_allocation_reconciliations:
            listing_id, job_id, attempt_id, event_id = expected
            identities.extend(
                ((str(job_id), str(attempt_id)), (str(listing_id), str(event_id)))
            )
        if self._allocation_overflow:
            identities.append(("allocation", "owner_capacity"))
        return ManagerResourceOutcomeDeliveryError(
            unresolved_owner_identities=tuple(identities)
        )

    async def drain(self):
        cancellation = None
        while self._allocation_tasks:
            joined = asyncio.gather(*tuple(self._allocation_tasks), return_exceptions=True)
            while not joined.done():
                try:
                    await asyncio.shield(joined)
                except asyncio.CancelledError as error:
                    if cancellation is None:
                        cancellation = error
            await joined
        failure = None
        if (
            self._allocation_failures
            or self._pending_allocation_reconciliations
            or self._allocation_overflow
        ):
            failure = self._allocation_owner_error()
        if cancellation is not None:
            if failure is not None:
                cancellation.outcome_delivery_error = failure
                cancellation.add_note("Allocation reconciliation remains unresolved after owner drain.")
            raise cancellation
        if failure is not None:
            raise failure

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
            try:
                return PostgresAllocationTransaction(
                    operation_uow
                ).allocate_one_listing(listing_id, signer)
            except DependencyUnavailable:
                write_result = operation_uow.last_write_result
                if isinstance(write_result, CommitUnknown):
                    intended = write_result.intended
                    if isinstance(intended, Allocated):
                        return CommitOutcomeUnknown(
                            listing_id,
                            intended.job_id,
                            intended.attempt_id,
                            intended.event_id,
                        )
                    raise SchedulerAllocationCommitAttempted() from None
                if isinstance(write_result, CommitRolledBack):
                    raise SchedulerAllocationCommitAttempted() from None
                raise

        return self.submit(
            allocate,
            owner_identity=("allocation", str(listing_id)),
        )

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
        self.last_write_result = None

    def read(self, operation, *, report=None):
        if report is not None:
            raise ValueError("the operation-bound cleanup report cannot be replaced")
        return self._unit_of_work.read(operation, report=self._report_sink)

    def write(self, operation, *, report=None):
        if report is not None:
            raise ValueError("the operation-bound cleanup report cannot be replaced")
        result = self._unit_of_work.write(operation, report=self._report_sink)
        self.last_write_result = result
        return result


class _ManagerOwnedChainIndexStore:
    """Async B04B port adapter; each call is one report-bound INDEXER operation."""

    def __init__(self, *, owner, unit_of_work, stream, resource_vector) -> None:
        self._owner = owner
        self._unit_of_work = unit_of_work
        self._stream = stream
        self._resource_vector = resource_vector
        self._owner_identity = (
            "chain-index",
            f"{stream.chain_id}:{stream.contract.hex()}:{stream.deployment_id.hex()}",
        )

    def _require_stream(self, stream) -> None:
        if stream != self._stream:
            raise ValueError("a Manager-owned chain-index adapter is bound to one deployment stream")

    async def observe(self, stream, *, block_number, block_hash, generation) -> None:
        from gpu_marketplace.repositories.provider_registrations import PostgresProviderProjection

        self._require_stream(stream)
        await self._run_one(
            lambda projection: projection.observe(
                stream, block_number=block_number, block_hash=block_hash, generation=generation,
            ),
            provider=PostgresProviderProjection,
        )

    async def reconcile_pending(self, stream) -> int:
        from gpu_marketplace.repositories.provider_registrations import PostgresProviderProjection

        self._require_stream(stream)
        return await self._run_one(
            lambda projection: projection.reconcile_pending(stream),
            provider=PostgresProviderProjection,
        )

    async def _run_one(self, operation, *, provider=None):
        from gpu_marketplace.repositories.chain_index import PostgresChainIndexStore

        store_type = PostgresChainIndexStore if provider is None else provider

        def run(report_sink):
            store = store_type(_OperationBoundReadUnitOfWork(self._unit_of_work, report_sink))
            return operation(store)

        loop = asyncio.get_running_loop()
        observed: asyncio.Future[ManagerResourceCompletion] = loop.create_future()

        def note_observed(completion: ManagerResourceCompletion) -> None:
            if not observed.done():
                observed.set_result(completion)

        handle = self._owner.submit_phase3_db(
            Phase3ManagerGroup.INDEXER,
            self._resource_vector,
            run,
            owner_identity=self._owner_identity,
            on_observed=note_observed,
        )
        result = None
        operation_error: BaseException | None = None
        try:
            result = await handle.wait()
        except asyncio.CancelledError:
            # The admission owner retains the accepted worker and will deliver
            # its exact outcome during drain. The canceled indexer performs no
            # follow-up RPC or DB operation.
            raise
        except BaseException as error:
            operation_error = error

        completion = await asyncio.shield(observed)
        operation_id = completion.operation.operation_id
        snapshot = self._owner._admission.snapshot()
        unresolved_ownership = tuple(
            item
            for item in snapshot.unresolved_db_ownership
            if item.operation.operation_id == operation_id
        )
        if unresolved_ownership:
            raise ManagerResourceOwnershipError(unresolved_ownership) from None
        unresolved_delivery = tuple(
            item
            for item in self._owner._admission.unresolved_outcome_completions()
            if item.operation.operation_id == operation_id
        )
        if unresolved_delivery:
            raise ManagerResourceOutcomeDeliveryError(
                unresolved_completions=unresolved_delivery
            ) from None
        if operation_error is not None:
            raise operation_error
        return result

    async def read_checkpoint(self, stream):
        self._require_stream(stream)
        return await self._run_one(lambda store: store.read_checkpoint(self._stream))

    async def read_initialization(self, stream, deploy_block, escrow_ids):
        self._require_stream(stream)
        return await self._run_one(
            lambda store: store.read_initialization(
                self._stream, deploy_block, escrow_ids
            )
        )

    async def start_stream(self, stream, block, events, projection_changes):
        self._require_stream(stream)
        return await self._run_one(
            lambda store: store.start_stream(
                self._stream, block, events, projection_changes
            )
        )

    async def apply_finalized(
        self, stream, expected_generation, expected_block, blocks, events, projection_changes
    ):
        self._require_stream(stream)
        return await self._run_one(
            lambda store: store.apply_finalized(
                self._stream,
                expected_generation,
                expected_block,
                blocks,
                events,
                projection_changes,
            )
        )

    async def quarantine(self, stream, expected_generation, reason):
        self._require_stream(stream)
        return await self._run_one(
            lambda store: store.quarantine(self._stream, expected_generation, reason)
        )

    async def read_batch(self, stream, first_block, last_block):
        self._require_stream(stream)
        return await self._run_one(
            lambda store: store.read_batch(self._stream, first_block, last_block)
        )


class _ManagerOwnedFaucetReservationVerifier:
    """Async Faucet read port; each exact reservation check is one RELAYER DB operation."""

    def __init__(self, *, owner, unit_of_work, rule, mint_amount, resource_vector) -> None:
        self._owner = owner
        self._unit_of_work = unit_of_work
        self._rule = rule
        self._mint_amount = mint_amount
        self._resource_vector = resource_vector

    async def verify_reservation(self, obligation_id, action_id, deployment):
        """Read one exact reservation using Manager identity and a fresh cleanup report.

        Validate the entire key before admission. The store has no write path in
        this adapter; unknown admission/cleanup outcomes propagate to the caller
        and must fail closed there.
        """
        from gpu_marketplace.chain_relay.runtime import RelayManagerUowUnresolved
        from gpu_marketplace.common.chain_values import DeploymentKey
        from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY

        if type(obligation_id) is not UUID:
            raise TypeError("obligation_id must be a UUID")
        if type(action_id) is not bytes or len(action_id) != 32:
            raise ValueError("action_id must be exactly 32 bytes")
        if type(deployment) is not DeploymentKey:
            raise TypeError("deployment must be an exact DeploymentKey")
        if self._unit_of_work._identity is not MANAGER_IDENTITY:
            raise ValueError("faucet verifier lost the Manager database identity")
        if asyncio.current_task() is not None and asyncio.current_task().cancelling():
            raise asyncio.CancelledError

        reports = []

        def verify(report_sink):
            from gpu_marketplace.repositories.faucet import PostgresFaucetStore

            def observe_report(report):
                reports.append(report)
                report_sink(report)

            store = PostgresFaucetStore(
                _OperationBoundReadUnitOfWork(self._unit_of_work, observe_report),
                self._rule,
                self._mint_amount,
            )
            return store.verify_reservation(obligation_id, action_id, deployment)

        loop = asyncio.get_running_loop()
        observed: asyncio.Future[ManagerResourceCompletion] = loop.create_future()

        def note_observed(completion: ManagerResourceCompletion) -> None:
            if not observed.done():
                observed.set_result(completion)

        handle = self._owner.submit_phase3_db(
            Phase3ManagerGroup.RELAYER,
            self._resource_vector,
            verify,
            owner_identity=("faucet-reservation", str(obligation_id)),
            on_observed=note_observed,
        )
        result = None
        operation_error: BaseException | None = None
        try:
            result = await handle.wait()
        except asyncio.CancelledError:
            # The admission owner retains an accepted DB worker through cleanup/drain.
            raise
        except Exception as error:  # noqa: BLE001 - a failed Manager read is indeterminate and never permits send
            operation_error = error

        completion = await asyncio.shield(observed)
        operation_id = completion.operation.operation_id
        snapshot = self._owner._admission.snapshot()
        unresolved_ownership = tuple(
            item
            for item in snapshot.unresolved_db_ownership
            if item.operation.operation_id == operation_id
        )
        if unresolved_ownership:
            raise RelayManagerUowUnresolved from None
        unresolved_delivery = tuple(
            item
            for item in self._owner._admission.unresolved_outcome_completions()
            if item.operation.operation_id == operation_id
        )
        if unresolved_delivery:
            raise RelayManagerUowUnresolved from None
        if len(reports) != 1 or not _is_exact_clean_uow_report(reports[0]):
            raise RelayManagerUowUnresolved from None
        if operation_error is not None:
            raise operation_error
        return result


class _ManagerOwnedFaucetFinishStore:
    """Async finish ports; each method submits exactly one Manager-owned UoW."""

    def __init__(
        self,
        *,
        owner,
        unit_of_work,
        deployment,
        rule,
        mint_amount,
        resource_vector,
    ) -> None:
        self._owner = owner
        self._unit_of_work = unit_of_work
        self._deployment = deployment
        self._rule = rule
        self._mint_amount = mint_amount
        self._resource_vector = resource_vector
        self._deployment_identity = (
            f"{deployment.chain_id}:{deployment.contract.hex()}:{deployment.deployment_id.hex()}"
        )

    async def list_reserved_async(self, deployment, after, limit):
        if deployment != self._deployment:
            raise ValueError("the FinishSweeper is bound to one Faucet deployment")
        return await self._run_one(
            "discovery",
            self._deployment_identity,
            lambda store: self._discover(store, deployment, after, limit),
        )

    async def read_claim_by_id_async(self, claim_id):
        if type(claim_id) is not bytes or len(claim_id) != 32:
            raise ValueError("claim_id must be exactly 32 bytes")
        return await self._run_one(
            "claim-read",
            claim_id.hex(),
            lambda store: store.read_claim_by_id(claim_id),
        )

    async def finish_claim_async(self, claim_id, expected_version):
        if type(claim_id) is not bytes or len(claim_id) != 32:
            raise ValueError("claim_id must be exactly 32 bytes")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version must be positive")
        return await self._run_one(
            "claim-finish",
            claim_id.hex(),
            lambda store: store.finish_claim(claim_id, expected_version),
        )

    @staticmethod
    def _discover(store, deployment, after, limit):
        from gpu_marketplace.repositories.faucet_discovery import (
            PostgresReservedClaimDiscovery,
        )

        return PostgresReservedClaimDiscovery(store).list_reserved(
            deployment, after, limit
        )

    async def _run_one(self, operation_name, identity, call):
        from gpu_marketplace.faucet.finish import FinishNotRun, FinishOperationUnresolved
        from gpu_marketplace.manager.bounded_executor import ExecutorCapacityError, ExecutorClosedError
        from gpu_marketplace.manager.resource_admission import (
            ManagerResourceAdmissionClosedError,
            ManagerResourceCapacityError,
            ManagerResourceLaneUnavailableError,
        )
        from gpu_marketplace.repositories.faucet import PostgresFaucetStore

        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError

        reports = []

        def run(report_sink):
            def observe_report(report):
                reports.append(report)
                report_sink(report)

            store = PostgresFaucetStore(
                _OperationBoundReadUnitOfWork(self._unit_of_work, observe_report),
                self._rule,
                self._mint_amount,
            )
            return call(store)

        loop = asyncio.get_running_loop()
        observed: asyncio.Future[ManagerResourceCompletion] = loop.create_future()

        def note_observed(completion: ManagerResourceCompletion) -> None:
            if not observed.done():
                observed.set_result(completion)

        try:
            handle = self._owner.submit_phase3_db(
                Phase3ManagerGroup.RELAYER,
                self._resource_vector,
                run,
                owner_identity=(
                    "faucet-finish-uow",
                    f"{operation_name}:{identity}",
                ),
                on_observed=note_observed,
            )
        except (ExecutorCapacityError, ManagerResourceCapacityError):
            raise FinishNotRun("capacity") from None
        except (ExecutorClosedError, ManagerResourceAdmissionClosedError):
            raise FinishNotRun("closed") from None
        except ManagerResourceLaneUnavailableError:
            raise FinishNotRun("unavailable") from None
        result = None
        operation_error: BaseException | None = None
        try:
            result = await handle.wait()
        except asyncio.CancelledError:
            # The Manager owns the accepted worker and report through drain.
            # Do not submit a readback or any later sweep UoW on this path.
            raise
        except BaseException as error:
            operation_error = error

        completion = await asyncio.shield(observed)
        operation_id = completion.operation.operation_id
        snapshot = self._owner._admission.snapshot()
        unresolved_ownership = tuple(
            item
            for item in snapshot.unresolved_db_ownership
            if item.operation.operation_id == operation_id
        )
        if unresolved_ownership:
            raise FinishOperationUnresolved from None
        unresolved_delivery = tuple(
            item
            for item in self._owner._admission.unresolved_outcome_completions()
            if item.operation.operation_id == operation_id
        )
        if unresolved_delivery:
            raise FinishOperationUnresolved from None
        if len(reports) != 1 or not _is_exact_clean_uow_report(reports[0]):
            raise FinishOperationUnresolved from None
        if operation_error is not None:
            raise operation_error
        return result


def build_postgres_manager_composition(
    *,
    admission,
    runner_factories,
    probe_engine,
    migration_script,
    probe_budgets,
    outcome_owner_drain,
    on_outcome,
    candidate_observation_seconds,
    deadline_observation_seconds,
    phase3_runner_factories,
    phase3_drain_budget_seconds,
    phase3_drain_deadline_waiter,
):
    """Build the managed boundary from explicit, externally owned dependencies.

    Phase 3 is opt-in through the complete trusted factory set and its
    explicit drain budget; this builder supplies no Phase 3 defaults.
    AdmissionManagerComposition validates the factories and lane topology
    before it invokes any runner factory.
    """
    from alembic.script import ScriptDirectory
    from sqlalchemy.engine import Engine
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation

    if not isinstance(runner_factories, Mapping):
        raise ManagerCompositionError(missing_dependencies=tuple(group.value for group in ManagerGroup))
    missing = tuple(group.value for group in ManagerGroup if not callable(runner_factories.get(group)))
    if missing:
        raise ManagerCompositionError(missing_dependencies=missing)
    if set(runner_factories) != PHASE2_REQUIRED_MANAGER_GROUPS:
        raise ManagerCompositionError(invalid_dependencies=("runner_factories",))
    if not isinstance(admission, ManagerResourceAdmission):
        raise TypeError("admission must be a ManagerResourceAdmission")
    if not isinstance(probe_engine, Engine) or not isinstance(migration_script, ScriptDirectory):
        raise TypeError("a PostgreSQL probe engine and migration script directory are required")
    if probe_engine.dialect.name != "postgresql" or not isinstance(probe_budgets, ProbeBudgets):
        raise TypeError("a PostgreSQL probe engine and explicit probe budgets are required")
    if not callable(outcome_owner_drain) or not callable(on_outcome):
        raise TypeError("outcome owner drain and observer must be callable")
    result = AdmissionManagerComposition(
        admission=admission,
        runner_factories=runner_factories,
        phase2_readiness_operation=PostgresPhase2ReadinessOperation(
            probe_engine, migration_script, probe_budgets
        ),
        outcome_owner_drain=outcome_owner_drain,
        on_outcome=on_outcome,
        candidate_observation_seconds=candidate_observation_seconds,
        deadline_observation_seconds=deadline_observation_seconds,
        phase3_runner_factories=phase3_runner_factories,
        phase3_drain_budget_seconds=phase3_drain_budget_seconds,
        phase3_drain_deadline_waiter=phase3_drain_deadline_waiter,
    )
    result.probe_engine = probe_engine
    return result


def postgres_runner_factories(*, signer_inputs, scheduler_inputs, outbox_inputs, finalization_inputs):
    """Bind landed runner constructors to the composition's single resource owner.

    All constructor arguments are supplied by the caller. The signer port is
    constructed from the same owner and cannot be overridden by the caller.
    """
    signer = dict(signer_inputs)
    scheduler = dict(scheduler_inputs)
    outbox = dict(outbox_inputs)
    finalization = dict(finalization_inputs)
    if 'signer_readiness' in scheduler:
        raise ValueError('signer readiness is bound by the canonical resource owner')

    def create_scheduler(resources):
        readiness = resources.create_postgres_signer_readiness_provider(**signer)
        values = dict(scheduler)
        purge_inputs = values.pop('job_purge_owner_inputs', None)
        if not isinstance(purge_inputs, Mapping):
            raise ValueError('production Scheduler requires explicit retention-purge provider inputs')
        purge_owner = resources.create_postgres_job_purge_owner(**purge_inputs)
        return resources.create_postgres_scheduler_runner(
            signer_readiness=readiness, job_purge_owner=purge_owner, **values
        )

    def create_outbox(resources):
        return resources.create_simulator_outbox_runner(**outbox)

    def create_finalization(resources):
        return resources.create_postgres_finalization_runner(**finalization)

    return {
        ManagerGroup.SCHEDULING_ALLOCATION: create_scheduler,
        ManagerGroup.OUTBOX_DISPATCH_RETRY: create_outbox,
        ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: create_finalization,
    }


def build_production_manager(
    *, admission, probe_engine, migration_script, probe_budgets,
    outcome_owner_drain, on_outcome, candidate_observation_seconds,
    deadline_observation_seconds, signer_inputs, scheduler_inputs,
    outbox_inputs, finalization_inputs,
    phase3_runner_factories, phase3_drain_budget_seconds,
    phase3_drain_deadline_waiter,
):
    """Assemble the landed runners with one admission owner and real readiness."""
    factories = postgres_runner_factories(
        signer_inputs=signer_inputs,
        scheduler_inputs=scheduler_inputs,
        outbox_inputs=outbox_inputs,
        finalization_inputs=finalization_inputs,
    )
    return build_postgres_manager_composition(
        admission=admission,
        runner_factories=factories,
        probe_engine=probe_engine,
        migration_script=migration_script,
        probe_budgets=probe_budgets,
        outcome_owner_drain=outcome_owner_drain,
        on_outcome=on_outcome,
        candidate_observation_seconds=candidate_observation_seconds,
        deadline_observation_seconds=deadline_observation_seconds,
        phase3_runner_factories=phase3_runner_factories,
        phase3_drain_budget_seconds=phase3_drain_budget_seconds,
        phase3_drain_deadline_waiter=phase3_drain_deadline_waiter,
    )


def build_engine_bound_manager(
    *, runtime_engine, probe_engine, purge_engine, admission, migration_script, probe_budgets,
    outcome_owner_drain, on_outcome, candidate_observation_seconds,
    deadline_observation_seconds, lock_timeout_ms, statement_timeout_ms,
    purge_lock_timeout_ms, purge_statement_timeout_ms, purge_scan_bound,
    purge_max_per_cycle,
    signer_inputs, scheduler_inputs, outbox_inputs, finalization_inputs,
    phase3_runner_factories, phase3_drain_budget_seconds,
    phase3_drain_deadline_waiter,
    indexer_engine=None, indexer_runner_inputs=None,
    indexer_lock_timeout_ms=None, indexer_statement_timeout_ms=None,
):
    """Bind Manager/readiness ports and explicitly injected Phase 3 DB identities.

    When A-IDX is enabled, the builder owns its restricted-role engine and
    installs its runner in the canonical INDEXER group. RELAYER and
    STORAGE_MAINTENANCE remain explicit dependencies; partial Phase 3
    composition is rejected by the normal composition validation.
    """
    from sqlalchemy.engine import Engine, make_url
    from sqlalchemy.orm import sessionmaker
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    from gpu_marketplace.repositories.job_purge import PostgresJobPurge
    from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY

    indexer_bindings = (
        indexer_engine,
        indexer_runner_inputs,
        indexer_lock_timeout_ms,
        indexer_statement_timeout_ms,
    )
    indexer_enabled = any(value is not None for value in indexer_bindings)
    if indexer_enabled and any(value is None for value in indexer_bindings):
        missing = tuple(
            name
            for name, value in zip(
                (
                    "indexer_engine",
                    "indexer_runner_inputs",
                    "indexer_lock_timeout_ms",
                    "indexer_statement_timeout_ms",
                ),
                indexer_bindings,
            )
            if value is None
        )
        raise ManagerCompositionError(missing_dependencies=missing)

    if not all(isinstance(engine, Engine) for engine in (runtime_engine, probe_engine, purge_engine)):
        raise TypeError("Manager, readiness, and purge require PostgreSQL engines")
    if runtime_engine.dialect.name != 'postgresql' or probe_engine.url != runtime_engine.url:
        raise ValueError("runtime and readiness must use the same database URL")
    manager_url = make_url(runtime_engine.url)
    purge_url = make_url(purge_engine.url)
    if (
        purge_engine is runtime_engine
        or purge_engine is probe_engine
        or purge_url.drivername != manager_url.drivername
        or purge_url.username != 'gpm_purge_app'
        or not purge_url.password
        or purge_url.query != manager_url.query
        or purge_url.username == manager_url.username
        or (purge_url.host, purge_url.port, purge_url.database)
        != (manager_url.host, manager_url.port, manager_url.database)
    ):
        raise ValueError("retention purge requires a separate gpm_purge_app engine for the same database")
    resolved_phase3_factories = phase3_runner_factories
    indexer_unit = None
    if indexer_enabled:
        from gpu_marketplace.manager.supervisor import PHASE3_MANAGER_GROUPS, Phase3ManagerGroup

        if not isinstance(indexer_engine, Engine) or indexer_engine.dialect.name != "postgresql":
            raise TypeError("A-IDX requires an explicit PostgreSQL engine")
        if any(indexer_engine is engine for engine in (runtime_engine, probe_engine, purge_engine)):
            raise ValueError("A-IDX requires its own gpm_indexer_app engine")
        indexer_url = make_url(indexer_engine.url)
        if (
            indexer_url.drivername != manager_url.drivername
            or indexer_url.username != INDEXER_IDENTITY.login
            or not indexer_url.password
            or indexer_url.query != manager_url.query
            or (indexer_url.host, indexer_url.port, indexer_url.database)
            != (manager_url.host, manager_url.port, manager_url.database)
        ):
            raise ValueError("A-IDX requires a separate gpm_indexer_app engine for the same database")
        for value in (indexer_lock_timeout_ms, indexer_statement_timeout_ms):
            if type(value) is not int or value < 1:
                raise ValueError(
                    "A-IDX lock and statement timeouts must be explicit positive milliseconds"
                )
        if not isinstance(indexer_runner_inputs, Mapping):
            raise TypeError("A-IDX runner inputs must be an explicit mapping")
        expected_indexer_inputs = {
            "rpc_endpoint",
            "rpc_policy",
            "indexer_config",
            "resource_vector",
            "max_attempts_per_cycle",
            "wait_before_retry",
            "wait_after_cycle",
        }
        if set(indexer_runner_inputs) != expected_indexer_inputs:
            raise ManagerCompositionError(
                invalid_dependencies=("indexer_runner_inputs",),
                missing_dependencies=tuple(
                    sorted(expected_indexer_inputs - set(indexer_runner_inputs))
                ),
            )
        other_phase3_groups = PHASE3_MANAGER_GROUPS - {Phase3ManagerGroup.INDEXER}
        if (
            not isinstance(phase3_runner_factories, Mapping)
            or set(phase3_runner_factories) != other_phase3_groups
        ):
            supplied_groups = (
                set(phase3_runner_factories)
                if isinstance(phase3_runner_factories, Mapping)
                else set()
            )
            raise ManagerCompositionError(
                missing_dependencies=tuple(
                    sorted(group.value for group in other_phase3_groups - supplied_groups)
                ),
                invalid_dependencies=("phase3_runner_factories",),
            )
        if any(not callable(factory) for factory in phase3_runner_factories.values()):
            raise ManagerCompositionError(invalid_dependencies=("phase3_runner_factories",))

        indexer_unit = PostgresUnitOfWork(
            sessionmaker(bind=indexer_engine),
            identity=INDEXER_IDENTITY,
            lock_timeout_ms=indexer_lock_timeout_ms,
            statement_timeout_ms=indexer_statement_timeout_ms,
        )
        indexer_values = dict(indexer_runner_inputs)
        resolved_phase3_factories = dict(phase3_runner_factories)
        resolved_phase3_factories[Phase3ManagerGroup.INDEXER] = (
            lambda resources: resources.create_postgres_escrow_indexer_runner(
                unit_of_work=indexer_unit,
                **indexer_values,
            )
        )
    if type(purge_scan_bound) is not int or purge_scan_bound < 1:
        raise ValueError('purge_scan_bound must be explicitly positive')
    if type(purge_max_per_cycle) is not int or not 1 <= purge_max_per_cycle <= purge_scan_bound:
        raise ValueError('purge_max_per_cycle must be explicitly positive and no greater than the scan bound')
    signer = dict(signer_inputs)
    scheduler = dict(scheduler_inputs)
    outbox = dict(outbox_inputs)
    finalization = dict(finalization_inputs)
    config = outbox.get('config')
    if type(config) is not ManagerPhase2Config or make_url(config.database_url.get_secret_value()) != runtime_engine.url:
        raise ValueError('Manager config and runtime must use the same database URL')
    for values, forbidden in (
        (signer, {'sessions', 'lock_timeout_ms', 'statement_timeout_ms', 'transport'}),
        (scheduler, {'unit_of_work'}),
        (outbox, {'unit_of_work'}),
        (finalization, {'sessions', 'lock_timeout_ms', 'statement_timeout_ms'}),
    ):
        if forbidden.intersection(values):
            raise ValueError("database ownership inputs are bound by the composition")
    signer['transport'] = SignerProofHttpTransport(
        base_url=outbox['base_url'], config=outbox['config']
    )
    sessions = sessionmaker(bind=runtime_engine)
    purge_sessions = sessionmaker(bind=purge_engine)
    unit = PostgresUnitOfWork(
        sessions, identity=MANAGER_IDENTITY, lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    )
    signer.update(sessions=sessions, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
    finalization.update(sessions=sessions, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
    scheduler['unit_of_work'] = unit
    scheduler['job_purge_owner_inputs'] = {
        'manager_unit_of_work': unit,
        'purge_provider': PostgresJobPurge(
            purge_sessions,
            lock_timeout_ms=purge_lock_timeout_ms,
            statement_timeout_ms=purge_statement_timeout_ms,
        ),
        'max_scan': purge_scan_bound,
        'max_per_cycle': purge_max_per_cycle,
    }
    outbox['unit_of_work'] = unit
    result = build_production_manager(
        admission=admission, probe_engine=probe_engine, migration_script=migration_script,
        probe_budgets=probe_budgets, outcome_owner_drain=outcome_owner_drain,
        on_outcome=on_outcome, candidate_observation_seconds=candidate_observation_seconds,
        deadline_observation_seconds=deadline_observation_seconds, signer_inputs=signer,
        scheduler_inputs=scheduler, outbox_inputs=outbox, finalization_inputs=finalization,
        phase3_runner_factories=resolved_phase3_factories,
        phase3_drain_budget_seconds=phase3_drain_budget_seconds,
        phase3_drain_deadline_waiter=phase3_drain_deadline_waiter,
    )
    if isinstance(result, AdmissionManagerComposition):
        result.purge_engine = purge_engine
        result.indexer_engine = indexer_engine
    return result


def create_relay_finish_tail_cycle(*, relay_resume, run_finish_cycle):
    """Run the canonical Relay cycle, then one independently owned finish cycle.

    This helper preserves the Option A boundary: the finish tail does not wrap
    ``Relay.resume`` in a DB operation, and its own synchronous sweep runs via
    ``ManagerOwnedResources.run_threaded_operation`` with one admission per
    UoW. Production wiring remains gated until the owner mounts this factory.
    """
    if not callable(relay_resume) or not callable(run_finish_cycle):
        raise TypeError("Relay resume and Manager-owned finish-cycle callables are required")

    async def cycle():
        relay_result = await relay_resume()
        finish_report = await run_finish_cycle()
        return relay_result, finish_report

    return cycle
