"""Fail-closed dependency composition for the Manager Phase 2 runtime.

This module defines injection boundaries only. It does not provide production
database ports, readiness checks, or business runners. In particular, a test
probe can exercise startup ordering but is not evidence that Phase 2 is ready.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.finalization_resource_adapter import FinalizationResourceAdapter
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceAdmissionState,
    ManagerResourceLane,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    GroupRunner,
    ManagerGroup,
    ManagerSupervisor,
)


class ManagerPhase2ReadinessProbe(Protocol):
    """Check the accepted native Phase 2 schema, ACL, and guard contract.

    Implementations must raise on any missing or incompatible dependency and
    return ``None`` only after the check completes. A native implementation
    can submit its synchronous database unit of work to the injected shared
    bounded executor. This is separate from the Phase 1 database-connectivity
    probe and supervisor progress. No concrete production implementation is
    supplied until the owner port is available.
    """

    def __call__(self) -> Awaitable[None]: ...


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

    Worker drain is not DB-cleanup evidence. This adapter intentionally does
    not authorize Engine disposal until the shared ownership contract lands.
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
        self._outcome_owner_terminated = False

    def engine_disposal_is_safe(self) -> bool:
        # The shared UoW cleanup reporter is not in #116; worker-idle is not
        # proof that DB ownership has been released.
        return False

    def shutdown_status(self) -> Mapping[str, bool]:
        """Report independent barriers from existing owners, without a new ledger."""
        snapshot = self.admission.snapshot()
        return {
            "workers_idle": bool(self._lifecycle and self._lifecycle.cleanup_complete),
            "db_ownership_complete": False,
            "outcome_delivery_complete": not snapshot.unresolved_outcome_deliveries,
            "admission_closed": snapshot.lifecycle is not ManagerResourceAdmissionState.ACCEPTING,
            "outcome_owner_terminated": self._outcome_owner_terminated,
        }

    async def run(self, supervisor: ManagerSupervisor) -> None:
        if self._used:
            raise RuntimeError("Manager resource lifecycle is one-shot")
        self._used = True
        async def drain_owner() -> None:
            await self._outcome_owner_drain()
            # The injected owner contract requires it to join all child work.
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
    arbitrary closures cannot be inspected to prove that contract. There is no
    native readiness or DB-cleanup evidence in this isolated composition.
    """

    def __init__(
        self,
        *,
        admission: ManagerResourceAdmission,
        runner_factories: Mapping[
            ManagerGroup, Callable[[ManagerOwnedResources], GroupRunner]
        ],
        phase2_readiness_probe: ManagerPhase2ReadinessProbe,
        outcome_owner_drain: Callable[[], Awaitable[None]],
        on_outcome: Callable,
        candidate_observation_seconds: float,
        deadline_observation_seconds: float,
    ) -> None:
        self.resource_lifecycle = AdmissionManagerLifecycle(
            admission, outcome_owner_drain
        )
        self._runner_factories = runner_factories
        self.phase2_readiness_probe = phase2_readiness_probe
        self.resources = ManagerOwnedResources(
            admission, on_outcome, candidate_observation_seconds,
            deadline_observation_seconds,
        )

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
        if not callable(self.phase2_readiness_probe):
            raise ManagerCompositionError(missing_dependencies=("phase2_readiness_probe",))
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
    """Adapters constructed together against one owner; factories are trusted code.

    This is an isolated legacy provider seam, not native cleanup attestation.
    Factory code can ignore its inputs; Python cannot prove otherwise.
    """

    def __init__(self, admission, on_outcome, candidate_seconds, deadline_seconds):
        self._admission = admission
        self._on_outcome = on_outcome
        self.scheduler = SchedulerResourceAdapter(admission, on_outcome)
        self.outbox = OutboxExecutorAdapter(
            resource_admission=admission, on_outcome=on_outcome,
        )
        self.finalization = FinalizationResourceAdapter(
            admission=admission, on_completion=on_outcome,
            candidate_observation_seconds=candidate_seconds,
            deadline_observation_seconds=deadline_seconds,
        )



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
        return self._admission.submit(
            ManagerResourceLane.SCHEDULER,
            ManagerResourceVector(1, 1, 1),
            operation,
            *args,
            on_outcome=self._on_outcome,
            **kwargs,
        )
