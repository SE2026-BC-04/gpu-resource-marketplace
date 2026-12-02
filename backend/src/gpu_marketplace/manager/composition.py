"""Fail-closed dependency composition for the Manager Phase 2 runtime.

This module defines injection boundaries only. It does not provide production
database ports, readiness checks, or business runners. In particular, a test
probe can exercise startup ordering but is not evidence that Phase 2 is ready.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import Protocol

from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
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
