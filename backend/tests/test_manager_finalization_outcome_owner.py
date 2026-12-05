"""Finalization completion routing and late unknown-COMMIT ownership."""

from __future__ import annotations

import asyncio
import threading
from uuid import uuid4

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager import composition as composition_module
from gpu_marketplace.manager.composition import AdmissionManagerComposition
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.bounded_executor import OperationOutcome
from gpu_marketplace.manager.finalization_outcome_owner import (
    ManagerFinalizationOutcomeOwner,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceCompletion,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
    OutstandingManagerOperation,
)
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    FinalizeExpectation,
    Finalized,
    GraphClass,
    NotSettled,
    Settled,
)
from gpu_marketplace.manager.supervisor import ManagerGroup
from gpu_marketplace.manager.supervisor import ManagerSupervisor, ManagerSupervisorError
from gpu_marketplace.repositories.candidate_discovery import (
    CandidateBatch,
    CandidateLocator,
    DueBatch,
)
from gpu_marketplace.result_verification.trusted_snapshot_v1 import VerificationSnapshotV1
from test_manager_resource_admission import _admission, _budget
from test_trusted_snapshot_v1 import (
    ATTEMPT_ID,
    INBOX_ID,
    JOB_ID,
    LIMITS,
    RECEIVED_AT,
    snapshot,
)


def _completion(owner_identity, error: BaseException | None = None):
    operation = OutstandingManagerOperation(
        operation_id=1,
        lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
        resources=ManagerResourceVector(1, 1, 1),
        owner_identity=owner_identity,
    )
    return ManagerResourceCompletion(
        operation,
        OperationOutcome(value=None if error else "committed", error=error),
    )


def test_observed_completion_has_one_ticket_consumer() -> None:
    async def scenario() -> None:
        owner = ManagerFinalizationOutcomeOwner(max_pending=2)
        ticket = owner.register("candidate_discovery")
        completion = _completion(ticket.owner_identity)

        owner.receive(completion)
        assert await owner.take(ticket) is completion
        await owner.drain()

    asyncio.run(scenario())


def test_late_unknown_commit_is_reconciled_before_owner_drain_returns() -> None:
    async def scenario() -> None:
        owner = ManagerFinalizationOutcomeOwner(max_pending=2)
        reconciled: list[ManagerResourceCompletion] = []

        async def reconcile(completion: ManagerResourceCompletion) -> bool:
            await asyncio.sleep(0)
            reconciled.append(completion)
            return True

        owner.set_late_reconciler(reconcile)
        ticket = owner.register("finalize")
        error = CommitOutcomeUnknown(
            FinalizeExpectation(uuid4(), uuid4(), uuid4(), uuid4()), "08007"
        )
        completion = _completion(ticket.owner_identity, error)

        owner.detach(ticket)
        owner.receive(completion)
        await owner.drain()

        assert reconciled == [completion]
        assert owner.has_fatal_outcome is False

    asyncio.run(scenario())


def test_unreconciled_late_unknown_commit_keeps_exact_completion_and_fails_closed() -> None:
    async def scenario() -> None:
        owner = ManagerFinalizationOutcomeOwner(max_pending=2)

        async def reconcile(_completion: ManagerResourceCompletion) -> bool:
            return False

        owner.set_late_reconciler(reconcile)
        ticket = owner.register("finalize")
        error = CommitOutcomeUnknown(
            FinalizeExpectation(uuid4(), uuid4(), uuid4(), uuid4()), "08007"
        )
        completion = _completion(ticket.owner_identity, error)
        owner.detach(ticket)
        owner.receive(completion)

        with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
            await owner.drain()
        assert raised.value.unresolved_completions == (completion,)
        assert raised.value.unresolved_owner_identities == (
            ticket.owner_identity,
        )
        assert owner.has_fatal_outcome is True

    asyncio.run(scenario())


@pytest.mark.parametrize("unknown_commit", [False, True])
def test_real_finalization_factory_binds_reports_and_reconciles_unknown_commit(
    monkeypatch: pytest.MonkeyPatch,
    unknown_commit: bool,
) -> None:
    class DiscoveryDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            self.reads = 0

        def list_pending_candidates(self, _after, _bound, *, report):
            _clean(report)
            self.reads += 1
            if self.reads == 1:
                locator = CandidateLocator(
                    INBOX_ID, JOB_ID, ATTEMPT_ID, RECEIVED_AT
                )
                return CandidateBatch((locator,), False, None)
            return CandidateBatch((), False, None)

        def list_due_running_jobs(self, _after, _bound, *, report):
            _clean(report)
            return DueBatch((), False, None)

    class TrustedReadDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def read_verification_snapshot(self, _inbox_id, *, report):
            _clean(report)
            return snapshot()

    class FinalizerDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def finalize_one(self, job_id, _verified, *, report):
            _clean(report)
            if unknown_commit:
                raise CommitOutcomeUnknown(
                    FinalizeExpectation(job_id, ATTEMPT_ID, INBOX_ID, uuid4()),
                    "08007",
                )
            return Finalized(job_id)

    settlement_instances = []

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            self.reconciliations = 0
            settlement_instances.append(self)

        def reconcile_settlement(self, _expected, *, report):
            _clean(report)
            self.reconciliations += 1
            return Settled(GraphClass.FINALIZED)

        def deadline_fallback(self, *_args, **_kwargs):
            pytest.fail("Gate B fallback write must remain held")

    monkeypatch.setattr(composition_module, "PostgresCandidateDiscovery", DiscoveryDouble)
    monkeypatch.setattr(
        composition_module,
        "PostgresTrustedVerificationReadV1",
        TrustedReadDouble,
    )
    monkeypatch.setattr(composition_module, "FinalizationRepository", FinalizerDouble)
    monkeypatch.setattr(composition_module, "PostgresDeadlineSettlement", SettlementDouble)

    async def scenario() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions: list[ManagerResourceCompletion] = []

        async def no_owner_work() -> None:
            return None

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: _idle_runner for group in ManagerGroup},
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=completions.append,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        runner = composition.resources.create_postgres_finalization_runner(
            sessions=lambda: object(),
            lock_timeout_ms=10,
            statement_timeout_ms=100,
            max_bytes=LIMITS["max_bytes"],
            max_depth=LIMITS["max_depth"],
            candidate_scan_bound=1,
            due_scan_bound=1,
            wait_for_interval=_stop_after_cycle,
        )
        context = _FinalizationContext()
        try:
            await runner(context)
            await composition.resources.finalization_outcome_owner.drain()

            assert context.stop_event.is_set()
            assert [item.operation.lane for item in completions] == (
                [
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                ]
                if unknown_commit
                else [
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_CANDIDATE,
                    ManagerResourceLane.FINALIZATION_DEADLINE,
                ]
            )
            assert admission.snapshot().db_ownership_complete is True
            assert settlement_instances[-1].reconciliations == (
                1 if unknown_commit else 0
            )
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
                    await executor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("settled", [True, False])
def test_late_unknown_commit_reconciles_before_engine_disposal_barrier(
    monkeypatch: pytest.MonkeyPatch,
    settled: bool,
) -> None:
    started = threading.Event()
    release = threading.Event()
    reconciliation_calls = []

    class DiscoveryDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            self.reads = 0

        def list_pending_candidates(self, _after, _bound, *, report):
            _clean(report)
            self.reads += 1
            if self.reads == 1:
                return CandidateBatch(
                    (CandidateLocator(INBOX_ID, JOB_ID, ATTEMPT_ID, RECEIVED_AT),),
                    False,
                    None,
                )
            return CandidateBatch((), False, None)

        def list_due_running_jobs(self, _after, _bound, *, report):
            _clean(report)
            return DueBatch((), False, None)

    class TrustedReadDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def read_verification_snapshot(self, _inbox_id, *, report):
            _clean(report)
            return snapshot()

    class FinalizerDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def finalize_one(self, job_id, _verified, *, report):
            started.set()
            assert release.wait(3)
            _clean(report)
            raise CommitOutcomeUnknown(
                FinalizeExpectation(job_id, ATTEMPT_ID, INBOX_ID, uuid4()),
                "08007",
            )

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, _expected, *, report):
            _clean(report)
            reconciliation_calls.append("read-only-reconcile")
            if settled:
                return Settled(GraphClass.FINALIZED)
            return NotSettled(GraphClass.RUNNING)

    monkeypatch.setattr(composition_module, "PostgresCandidateDiscovery", DiscoveryDouble)
    monkeypatch.setattr(
        composition_module,
        "PostgresTrustedVerificationReadV1",
        TrustedReadDouble,
    )
    monkeypatch.setattr(composition_module, "FinalizationRepository", FinalizerDouble)
    monkeypatch.setattr(composition_module, "PostgresDeadlineSettlement", SettlementDouble)

    async def scenario() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        async def no_owner_work() -> None:
            return None

        async def stop_after_cycle(stop_event: asyncio.Event, _seconds: float) -> bool:
            stop_event.set()
            return True

        def idle_factory(_resources):
            async def idle(context):
                await context.stop_event.wait()

            return idle

        def finalization_factory(resources: ManagerOwnedResources):
            return resources.create_postgres_finalization_runner(
                sessions=lambda: object(),
                lock_timeout_ms=10,
                statement_timeout_ms=100,
                max_bytes=LIMITS["max_bytes"],
                max_depth=LIMITS["max_depth"],
                candidate_scan_bound=1,
                due_scan_bound=1,
                wait_for_interval=stop_after_cycle,
            )

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={
                ManagerGroup.SCHEDULING_ALLOCATION: idle_factory,
                ManagerGroup.OUTBOX_DISPATCH_RETRY: idle_factory,
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: finalization_factory,
            },
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=lambda _completion: None,
            candidate_observation_seconds=0.05,
            deadline_observation_seconds=0.5,
        )
        supervisor = composition.build_supervisor(stop_event=asyncio.Event())
        lifecycle_task = asyncio.create_task(composition.resource_lifecycle.run(supervisor))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            await asyncio.wait_for(supervisor.stop_event.wait(), timeout=2)
            assert not lifecycle_task.done()
            release.set()
            if settled:
                await asyncio.wait_for(lifecycle_task, timeout=3)
            else:
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                    await asyncio.wait_for(lifecycle_task, timeout=3)
                assert len(raised.value.unresolved_completions) == 1
                assert (
                    raised.value.unresolved_completions[0].operation.owner_identity[0]
                    == "finalize"
                )

            assert reconciliation_calls == ["read-only-reconcile"]
            if settled:
                assert composition.resource_lifecycle.shutdown_status() == {
                    "workers_idle": True,
                    "db_ownership_complete": True,
                    "outcome_delivery_complete": True,
                    "outcome_owner_terminated": True,
                    "registry_settled": True,
                    "admission_closed": True,
                    "executors_closed": True,
                }
                assert composition.resource_lifecycle.engine_disposal_is_safe() is True
            else:
                status = composition.resource_lifecycle.shutdown_status()
                assert status["workers_idle"] is True
                assert status["db_ownership_complete"] is True
                assert status["outcome_delivery_complete"] is False
                assert status["outcome_owner_terminated"] is False
                assert composition.resource_lifecycle.engine_disposal_is_safe() is False
        finally:
            release.set()
            if not lifecycle_task.done():
                await lifecycle_task

    asyncio.run(scenario())


def test_cancel_between_observed_unknown_commit_and_reconciliation_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reconciliation_started = threading.Event()
    release_reconciliation = threading.Event()
    completions: list[ManagerResourceCompletion] = []

    class DiscoveryDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            self.reads = 0

        def list_pending_candidates(self, _after, _bound, *, report):
            _clean(report)
            self.reads += 1
            if self.reads == 1:
                return CandidateBatch(
                    (CandidateLocator(INBOX_ID, JOB_ID, ATTEMPT_ID, RECEIVED_AT),),
                    False,
                    None,
                )
            return CandidateBatch((), False, None)

        def list_due_running_jobs(self, _after, _bound, *, report):
            _clean(report)
            return DueBatch((), False, None)

    class TrustedReadDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def read_verification_snapshot(self, _inbox_id, *, report):
            _clean(report)
            return snapshot()

    class FinalizerDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def finalize_one(self, job_id, _verified, *, report):
            _clean(report)
            raise CommitOutcomeUnknown(
                FinalizeExpectation(job_id, ATTEMPT_ID, INBOX_ID, uuid4()),
                "08007",
            )

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, _expected, *, report):
            reconciliation_started.set()
            assert release_reconciliation.wait(3)
            _clean(report)
            return NotSettled(GraphClass.RUNNING)

    monkeypatch.setattr(composition_module, "PostgresCandidateDiscovery", DiscoveryDouble)
    monkeypatch.setattr(
        composition_module,
        "PostgresTrustedVerificationReadV1",
        TrustedReadDouble,
    )
    monkeypatch.setattr(composition_module, "FinalizationRepository", FinalizerDouble)
    monkeypatch.setattr(composition_module, "PostgresDeadlineSettlement", SettlementDouble)

    async def scenario() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        async def no_owner_work() -> None:
            return None

        def idle_factory(_resources):
            async def idle(context):
                await context.stop_event.wait()

            return idle

        def finalization_factory(resources: ManagerOwnedResources):
            return resources.create_postgres_finalization_runner(
                sessions=lambda: object(),
                lock_timeout_ms=10,
                statement_timeout_ms=100,
                max_bytes=LIMITS["max_bytes"],
                max_depth=LIMITS["max_depth"],
                candidate_scan_bound=1,
                due_scan_bound=1,
            )

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={
                ManagerGroup.SCHEDULING_ALLOCATION: idle_factory,
                ManagerGroup.OUTBOX_DISPATCH_RETRY: idle_factory,
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: finalization_factory,
            },
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=completions.append,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        supervisor = composition.build_supervisor(stop_event=asyncio.Event())
        lifecycle_task = asyncio.create_task(
            composition.resource_lifecycle.run(supervisor)
        )
        try:
            assert await asyncio.to_thread(reconciliation_started.wait, 2)
            finalization_task = supervisor._tasks[
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE
            ]
            finalization_task.cancel()
            await asyncio.wait_for(supervisor.stop_event.wait(), timeout=2)
            assert not lifecycle_task.done()

            release_reconciliation.set()
            with pytest.raises(ManagerSupervisorError) as raised:
                await asyncio.wait_for(lifecycle_task, timeout=3)

            unresolved = getattr(raised.value, "outcome_delivery_error", None)
            assert isinstance(unresolved, ManagerResourceOutcomeDeliveryError)
            unknown = tuple(
                completion
                for completion in completions
                if type(completion.outcome.error) is CommitOutcomeUnknown
            )
            assert len(unknown) == 1
            assert unresolved.unresolved_completions == unknown

            status = composition.resource_lifecycle.shutdown_status()
            assert status["workers_idle"] is True
            assert status["db_ownership_complete"] is True
            assert status["outcome_delivery_complete"] is False
            assert status["outcome_owner_terminated"] is False
            assert composition.resource_lifecycle.engine_disposal_is_safe() is False
        finally:
            release_reconciliation.set()
            if not lifecycle_task.done():
                await lifecycle_task

    asyncio.run(scenario())


def _clean(report) -> None:
    report(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )


def _readiness(report) -> None:
    _clean(report)


async def _idle_runner(_context) -> None:
    return None


async def _stop_after_cycle(stop_event, _seconds) -> bool:
    stop_event.set()
    return True


class _FinalizationContext:
    group = ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE
    claims_allowed = True

    def __init__(self) -> None:
        self.stop_event = asyncio.Event()
        self.heartbeats = 0

    def heartbeat(self) -> None:
        self.heartbeats += 1
