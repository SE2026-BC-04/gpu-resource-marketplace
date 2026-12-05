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
from gpu_marketplace.manager.composition import (
    AdmissionManagerComposition,
    ManagerFinalizationCommitUnresolved,
)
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
    ClosedAs,
    ClosedFence,
    ClosureExpectation,
    CommitOutcomeUnknown,
    FenceAcknowledged,
    FenceAcknowledgementDeferred,
    FenceAction,
    FenceIntent,
    FenceMarked,
    FenceSnapshot,
    FenceState,
    FencedReconciliation,
    FinalizeExpectation,
    IntentExpectation,
    IntentOpened,
    Finalized,
    GraphClass,
    NoEffectClosed,
    NotSettled,
    Settled,
    SettlementKind,
    UnresolvedReason,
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
        job_id, attempt_id, inbox_id, result_id, operation_id = (uuid4() for _ in range(5))
        error = CommitOutcomeUnknown(
            FinalizeExpectation(job_id, attempt_id, inbox_id, result_id, operation_id, 1), "08007"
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
        job_id, attempt_id, inbox_id, result_id, operation_id = (uuid4() for _ in range(5))
        error = CommitOutcomeUnknown(
            FinalizeExpectation(job_id, attempt_id, inbox_id, result_id, operation_id, 1), "08007"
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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            return IntentOpened(
                FenceIntent(
                    job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 1
                )
            )

        def finalize_one(self, job_id, _verified, intent, *, report):
            _clean(report)
            if unknown_commit:
                raise CommitOutcomeUnknown(
                    FinalizeExpectation(
                        job_id, intent.attempt_id, intent.inbox_id, intent.result_id,
                        intent.operation_id, intent.version,
                    ),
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
            return FencedReconciliation(
                Settled(GraphClass.FINALIZED), FenceAction.FINISHED
            )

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
                [ManagerResourceLane.FINALIZATION_CANDIDATE] * 4
                + [ManagerResourceLane.FINALIZATION_DEADLINE]
                * (2 if unknown_commit else 1)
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


@pytest.mark.parametrize(
    ("ack_result", "expected_attempts", "resolves"),
    [("unknown_then_ack", 2, True), ("deferred", 1, False)],
)
def test_gate_b_acknowledgement_retries_unknown_commit_with_a_bound_and_fails_closed_on_deferred(
    monkeypatch: pytest.MonkeyPatch,
    ack_result: str,
    expected_attempts: int,
    resolves: bool,
) -> None:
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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance
            self.acknowledgements = 0

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 7
            )
            return IntentOpened(self.intent)

        def finalize_one(self, job_id, _verified, intent, *, report):
            _clean(report)
            closure = ClosedFence(intent, ClosedAs.NO_EFFECT, intent.version + 1)
            return NoEffectClosed(job_id, object(), closure)

        def acknowledge(self, closure, *, report):
            _clean(report)
            self.acknowledgements += 1
            if ack_result == "deferred":
                return FenceAcknowledgementDeferred(closure.intent.job_id)
            if self.acknowledgements == 1:
                raise CommitOutcomeUnknown(ClosureExpectation(closure), "08007")
            return FenceAcknowledged(closure.intent.job_id)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, *_args, **_kwargs):
            pytest.fail("known no-effect closure must use acknowledge directly")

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
            if resolves:
                await runner(context)
                await composition.resources.finalization_outcome_owner.drain()
            else:
                with pytest.raises(ManagerFinalizationCommitUnresolved):
                    await runner(context)
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await composition.resources.finalization_outcome_owner.drain()

            ack_completions = [
                completion
                for completion in completions
                if completion.operation.owner_identity[0] == "fence_acknowledgement"
            ]
            assert len(ack_completions) == expected_attempts
            assert all(
                completion.operation.lane is ManagerResourceLane.FINALIZATION_DEADLINE
                for completion in ack_completions
            )
            assert admission.snapshot().db_ownership_complete is True
            if not resolves:
                assert composition.resources.finalization_outcome_owner.has_fatal_outcome
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
                    await executor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize("matches_open_intent", [True, False])
def test_unknown_gate_b_t1_is_read_back_before_any_finalize_t2(
    monkeypatch: pytest.MonkeyPatch,
    matches_open_intent: bool,
) -> None:
    finalizer_instances = []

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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance
            self.reads = 0
            self.finalizations = 0
            finalizer_instances.append(self)

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 11
            )
            raise CommitOutcomeUnknown(IntentExpectation(self.intent), "08007")

        def read_fence(self, _job_id, *, report):
            _clean(report)
            self.reads += 1
            operation_id = (
                self.intent.operation_id
                if matches_open_intent
                else uuid4()
            )
            return FenceSnapshot(
                FenceState.OPEN,
                self.intent.version,
                operation_id,
                SettlementKind.FINALIZE,
                None,
                None,
                self.owner_instance,
            )

        def finalize_one(self, job_id, _verified, intent, *, report):
            _clean(report)
            self.finalizations += 1
            assert intent == self.intent
            return Finalized(job_id)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, *_args, **_kwargs):
            pytest.fail("T1 readback does not use the T2 settlement classifier")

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

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: _idle_runner for group in ManagerGroup},
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=lambda _completion: None,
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
        try:
            if matches_open_intent:
                await runner(_FinalizationContext())
                assert finalizer_instances[-1].finalizations == 1
                await composition.resources.finalization_outcome_owner.drain()
            else:
                with pytest.raises(ManagerFinalizationCommitUnresolved):
                    await runner(_FinalizationContext())
                assert finalizer_instances[-1].finalizations == 0
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await composition.resources.finalization_outcome_owner.drain()
            assert finalizer_instances[-1].reads == 1
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
                    await executor.shutdown()

    asyncio.run(scenario())


def test_cancelled_gate_b_t1_is_closed_and_acknowledged_before_owner_drain_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()
    finalizer_instances = []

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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance
            self.closed = 0
            self.acknowledged = 0
            finalizer_instances.append(self)

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            started.set()
            assert release.wait(3)
            _clean(report)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 13
            )
            return IntentOpened(self.intent)

        def finalize_one(self, *_args, **_kwargs):
            pytest.fail("T2 must not be sent after its caller was cancelled during T1")

        def close_rolled_back(self, intent, *, report):
            _clean(report)
            self.closed += 1
            return ClosedFence(intent, ClosedAs.ROLLED_BACK, intent.version + 1)

        def acknowledge(self, closure, *, report):
            _clean(report)
            self.acknowledged += 1
            return FenceAcknowledged(closure.intent.job_id)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, *_args, **_kwargs):
            pytest.fail("cancelled T1 uses close_rolled_back, not T2 reconciliation")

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
        intent_delivered = asyncio.Event()

        def on_outcome(completion):
            if completion.operation.owner_identity[0] == "finalization_intent":
                intent_delivered.set()

        async def no_owner_work() -> None:
            return None

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: _idle_runner for group in ManagerGroup},
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=on_outcome,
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
        task = asyncio.create_task(runner(_FinalizationContext()))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            await asyncio.wait_for(intent_delivered.wait(), timeout=2)
            await asyncio.wait_for(
                composition.resources.finalization_outcome_owner.drain(), timeout=3
            )

            finalizer = finalizer_instances[-1]
            assert finalizer.closed == 1
            assert finalizer.acknowledged == 1
            assert admission.snapshot().db_ownership_complete is True
        finally:
            release.set()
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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            return IntentOpened(
                FenceIntent(
                    job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 1
                )
            )

        def finalize_one(self, job_id, _verified, intent, *, report):
            started.set()
            assert release.wait(3)
            _clean(report)
            raise CommitOutcomeUnknown(
                FinalizeExpectation(
                    job_id, intent.attempt_id, intent.inbox_id, intent.result_id,
                    intent.operation_id, intent.version,
                ),
                "08007",
            )

        def mark_unresolved(self, _intent, _reason, *, report):
            _clean(report)
            return FenceMarked(JOB_ID)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, _expected, *, report):
            _clean(report)
            reconciliation_calls.append("read-only-reconcile")
            if settled:
                return FencedReconciliation(
                    Settled(GraphClass.FINALIZED), FenceAction.FINISHED
                )
            return FencedReconciliation(
                NotSettled(GraphClass.RUNNING),
                FenceAction.TIGHTEN,
                reason=UnresolvedReason.COMMIT_UNKNOWN,
            )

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
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            return IntentOpened(
                FenceIntent(
                    job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 1
                )
            )

        def finalize_one(self, job_id, _verified, intent, *, report):
            _clean(report)
            raise CommitOutcomeUnknown(
                FinalizeExpectation(
                    job_id, intent.attempt_id, intent.inbox_id, intent.result_id,
                    intent.operation_id, intent.version,
                ),
                "08007",
            )

        def mark_unresolved(self, _intent, _reason, *, report):
            _clean(report)
            return FenceMarked(JOB_ID)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, _expected, *, report):
            reconciliation_started.set()
            assert release_reconciliation.wait(3)
            _clean(report)
            return FencedReconciliation(
                NotSettled(GraphClass.RUNNING),
                FenceAction.TIGHTEN,
                reason=UnresolvedReason.COMMIT_UNKNOWN,
            )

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
