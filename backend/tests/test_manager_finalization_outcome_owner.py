"""Finalization completion routing and late unknown-COMMIT ownership."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import threading
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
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
    FenceWriteRolledBack,
    FencedReconciliation,
    FinalizeExpectation,
    FinalizeRolledBack,
    IntentExpectation,
    IntentOpened,
    Finalized,
    GraphClass,
    NoEffectClosed,
    NotSettled,
    Settled,
    SettlementKind,
    SecurityHeld,
    UnresolvedReason,
    RejectedCandidate,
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
from test_finalization_repository_contract_postgres import (
    assert_finalized as assert_native_finalized,
    world as native_world,  # noqa: F401
)
from test_finalization_repository_support import manager_engine  # noqa: F401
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


def test_drain_prunes_completed_reconciliation_before_done_callback_runs() -> None:
    """A finished child must not keep drain spinning while its callback is queued."""
    child = textwrap.dedent(
        """
        import asyncio
        from gpu_marketplace.manager.bounded_executor import OperationOutcome
        from gpu_marketplace.manager.finalization_outcome_owner import ManagerFinalizationOutcomeOwner
        from gpu_marketplace.manager.resource_admission import (
            ManagerResourceCompletion,
            ManagerResourceLane,
            ManagerResourceVector,
            OutstandingManagerOperation,
        )

        async def scenario():
            owner = ManagerFinalizationOutcomeOwner(max_pending=2)
            async def reconcile(_completion):
                return True
            operation = OutstandingManagerOperation(
                operation_id=1,
                lane=ManagerResourceLane.FINALIZATION_CANDIDATE,
                resources=ManagerResourceVector(1, 1, 1),
                owner_identity=("finalization", "queued-discard-callback"),
            )
            completion = ManagerResourceCompletion(
                operation, OperationOutcome(value="committed", error=None)
            )
            task = owner._start_reconciliation(completion, reconcile)

            # The reconciliation Task finishes in this loop turn. Its done
            # callback is queued behind this scenario's continuation.
            await asyncio.sleep(0)
            assert task.done()
            assert task in owner._late_tasks

            await owner.drain()
            assert not owner._late_tasks

        asyncio.run(scenario())
        """
    )
    source_root = str(Path(__file__).resolve().parents[1] / "src")
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_root, existing_pythonpath) if part
    )

    try:
        completed = subprocess.run(
            [sys.executable, "-c", child],
            capture_output=True,
            text=True,
            timeout=5,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("outcome-owner drain spun on a completed reconciliation task")

    assert completed.returncode == 0, (
        f"child reproduction failed ({completed.returncode})\n"
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )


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

    finalizer_instances = []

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
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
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
    ("ack_result", "expected_attempts", "retry_budget", "resolves"),
    [
        ("unknown_then_ack", 2, 2, True),
        ("unknown_cancelled", 2, 2, True),
        ("deferred", 1, 2, False),
        ("unknown_exhausted", 1, 1, False),
        ("security_held_t1", 0, 1, True),
        ("security_held_t2", 1, 1, True),
    ],
)
def test_gate_b_acknowledgement_retries_unknown_commit_with_a_bound_and_fails_closed_on_deferred(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    ack_result: str,
    expected_attempts: int,
    retry_budget: int,
    resolves: bool,
) -> None:
    ack_started = threading.Event()
    release_ack = threading.Event()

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
            if ack_result == "security_held_t2" and self.reads == 2:
                self.other_job_id = uuid4()
                return CandidateBatch(
                    (
                        CandidateLocator(
                            uuid4(), self.other_job_id, uuid4(), RECEIVED_AT + timedelta(seconds=1)
                        ),
                    ),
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

    finalizer_instances = []

    class FinalizerDouble:
        def __init__(self, *_args, owner_instance, **_kwargs) -> None:
            self.owner_instance = owner_instance
            self.acknowledgements = 0
            self.acknowledgement_capacity = _kwargs["acknowledgement_capacity"]
            finalizer_instances.append(self)

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            if ack_result == "security_held_t1":
                return SecurityHeld(job_id)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 7
            )
            return IntentOpened(self.intent)

        def finalize_one(self, job_id, _verified, intent, *, report):
            _clean(report)
            self.finalized_jobs = getattr(self, "finalized_jobs", [])
            self.finalized_jobs.append(job_id)
            closure = ClosedFence(intent, ClosedAs.NO_EFFECT, intent.version + 1)
            self.expected_closure = closure
            if ack_result == "security_held_t2" and job_id == JOB_ID:
                return NoEffectClosed(job_id, SecurityHeld(job_id), closure)
            if ack_result == "security_held_t2":
                return Finalized(job_id)
            return NoEffectClosed(job_id, object(), closure)

        def acknowledge(self, closure, *, report):
            _clean(report)
            self.acknowledgements += 1
            if ack_result == "unknown_cancelled" and self.acknowledgements == 1:
                ack_started.set()
                assert release_ack.wait(3)
            if ack_result == "deferred":
                return FenceAcknowledgementDeferred(closure.intent.job_id)
            if ack_result == "security_held_t2":
                return FenceAcknowledged(closure.intent.job_id)
            if ack_result == "unknown_exhausted" or self.acknowledgements == 1:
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
        ack_delivered = asyncio.Event()

        def on_outcome(completion: ManagerResourceCompletion) -> None:
            completions.append(completion)
            if completion.operation.owner_identity[0] == "fence_acknowledgement":
                ack_delivered.set()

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
        async def wait_for_security_progress(stop_event, _seconds):
            if (
                ack_result == "security_held_t2"
                and len(getattr(finalizer_instances[-1], "finalized_jobs", ())) >= 2
            ):
                stop_event.set()
            return stop_event.is_set()

        runner = composition.resources.create_postgres_finalization_runner(
            sessions=lambda: object(),
            lock_timeout_ms=10,
            statement_timeout_ms=100,
            max_bytes=LIMITS["max_bytes"],
            max_depth=LIMITS["max_depth"],
            candidate_scan_bound=1,
            due_scan_bound=1,
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=retry_budget,
            wait_for_interval=(
                wait_for_security_progress
                if ack_result == "security_held_t2"
                else _stop_after_cycle
            ),
        )
        context = _FinalizationContext()
        try:
            if ack_result == "unknown_cancelled":
                task = asyncio.create_task(runner(context))
                assert await asyncio.to_thread(ack_started.wait, 2)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                release_ack.set()
                await asyncio.wait_for(ack_delivered.wait(), timeout=2)
                await composition.resources.finalization_outcome_owner.drain()
            elif resolves:
                with caplog.at_level("WARNING"):
                    await runner(context)
                await composition.resources.finalization_outcome_owner.drain()
            else:
                with pytest.raises(ManagerFinalizationCommitUnresolved):
                    await runner(context)
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                    await composition.resources.finalization_outcome_owner.drain()
                if ack_result == "unknown_exhausted":
                    assert len(raised.value.unresolved_completions) == 1
                    unknown_ack = raised.value.unresolved_completions[0]
                    assert type(unknown_ack.outcome.error) is CommitOutcomeUnknown
                    assert unknown_ack.outcome.error.expected.closure == (
                        finalizer_instances[-1].expected_closure
                    )
                elif ack_result == "deferred":
                    assert len(raised.value.unresolved_completions) == 1
                    retained = raised.value.unresolved_completions[0]
                    assert retained.outcome.value.closure == (
                        finalizer_instances[-1].expected_closure
                    )

            ack_completions = [
                completion
                for completion in completions
                if completion.operation.owner_identity[0] == "fence_acknowledgement"
            ]
            assert len(ack_completions) == expected_attempts
            finalizer = finalizer_instances[-1]
            assert finalizer.acknowledgements == expected_attempts
            assert finalizer.acknowledgement_capacity == 3
            assert finalizer.acknowledgement_capacity != (
                admission.snapshot().capacity.outstanding_operations
            )
            assert all(
                completion.operation.lane is ManagerResourceLane.FINALIZATION_DEADLINE
                for completion in ack_completions
            )
            assert admission.snapshot().db_ownership_complete is True
            assert expected_attempts <= retry_budget
            if ack_result.startswith("security_held"):
                assert caplog.messages == ["manager_finalization_worker_security_hold"]
                assert str(JOB_ID) not in caplog.text
            if ack_result == "security_held_t2":
                assert len(finalizer.finalized_jobs) == 2
                assert finalizer.finalized_jobs[1] != JOB_ID
            if ack_result == "security_held_t1":
                assert not getattr(finalizer, "finalized_jobs", [])
            if not resolves:
                assert composition.resources.finalization_outcome_owner.has_fatal_outcome
        finally:
            release_ack.set()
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
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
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
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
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


@pytest.mark.parametrize(
    "detached_outcome",
    ["no_effect", "rolled_back", "fence_write_rolled_back", "rejected", "unrecognized"],
)
def test_detached_gate_b_t2_known_outcome_is_reconciled_before_owner_drain(
    monkeypatch: pytest.MonkeyPatch,
    detached_outcome: str,
) -> None:
    started = threading.Event()
    release = threading.Event()
    delivered = asyncio.Event()
    completions: list[ManagerResourceCompletion] = []
    finalizers = []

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
            self.acknowledged: list[ClosedFence] = []
            finalizers.append(self)

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 17
            )
            return IntentOpened(self.intent)

        def finalize_one(self, job_id, _verified, intent, *, report):
            started.set()
            assert release.wait(3)
            _clean(report)
            if detached_outcome == "no_effect":
                closure = ClosedFence(intent, ClosedAs.NO_EFFECT, intent.version + 1)
                self.expected_closure = closure
                return NoEffectClosed(job_id, object(), closure)
            if detached_outcome == "rejected":
                return RejectedCandidate(job_id)
            if detached_outcome == "unrecognized":
                return "unrecognized-finalization-outcome"
            if detached_outcome == "fence_write_rolled_back":
                return FenceWriteRolledBack(job_id, "40001")
            expected = FinalizeExpectation(
                job_id,
                intent.attempt_id,
                intent.inbox_id,
                intent.result_id,
                intent.operation_id,
                intent.version,
            )
            return FinalizeRolledBack(expected, "40001")

        def close_rolled_back(self, intent, *, report):
            _clean(report)
            self.closed += 1
            self.expected_closure = ClosedFence(
                intent, ClosedAs.ROLLED_BACK, intent.version + 1
            )
            return self.expected_closure

        def acknowledge(self, closure, *, report):
            _clean(report)
            self.acknowledged.append(closure)
            return FenceAcknowledged(closure.intent.job_id)

        def mark_unresolved(self, *_args, **_kwargs):
            _clean(_kwargs["report"])
            return FenceMarked(JOB_ID)

    class SettlementDouble:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def reconcile_settlement(self, *_args, **_kwargs):
            pytest.fail("known T2 completion must not use unknown-COMMIT reconciliation")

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

        def on_outcome(completion: ManagerResourceCompletion) -> None:
            completions.append(completion)
            if completion.operation.owner_identity[0] == "finalize":
                delivered.set()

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
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
            wait_for_interval=_stop_after_cycle,
        )
        task = asyncio.create_task(runner(_FinalizationContext()))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            await asyncio.wait_for(delivered.wait(), timeout=2)
            if detached_outcome in {"rejected", "unrecognized"}:
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                    await asyncio.wait_for(
                        composition.resources.finalization_outcome_owner.drain(),
                        timeout=3,
                    )
                finalize_completion = next(
                    completion
                    for completion in completions
                    if completion.operation.owner_identity[0] == "finalize"
                )
                assert raised.value.unresolved_completions == (finalize_completion,)
            else:
                await asyncio.wait_for(
                    composition.resources.finalization_outcome_owner.drain(), timeout=3
                )

            finalizer = finalizers[-1]
            if detached_outcome in {"rolled_back", "fence_write_rolled_back"}:
                assert finalizer.closed == 1
            elif detached_outcome in {"rejected", "unrecognized"}:
                assert finalizer.closed == 0
                assert finalizer.acknowledged == []
            else:
                assert finalizer.closed == 0
            if detached_outcome not in {"rejected", "unrecognized"}:
                assert finalizer.acknowledged == [finalizer.expected_closure]
            assert (
                composition.resources.finalization_outcome_owner.has_fatal_outcome
                is (detached_outcome in {"rejected", "unrecognized"})
            )
            assert admission.snapshot().db_ownership_complete is True
        finally:
            release.set()
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
                    await executor.shutdown()

    asyncio.run(scenario())


def test_cancellation_after_committed_t1_before_t2_submission_closes_exact_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finalizers = []
    committed = asyncio.Event()
    runner_task: list[asyncio.Task] = []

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
            self.reads = 0
            finalizers.append(self)

        def open_intent(self, job_id, kind, operation_id, *, inbox_id, result_id, report):
            _clean(report)
            self.intent = FenceIntent(
                job_id, ATTEMPT_ID, operation_id, kind, inbox_id, result_id, None, 19
            )
            return IntentOpened(self.intent)

        def finalize_one(self, *_args, **_kwargs):
            pytest.fail("T2 must not be submitted after post-T1 cancellation")

        def read_fence(self, _job_id, *, report):
            _clean(report)
            self.reads += 1
            return FenceSnapshot(
                FenceState.OPEN,
                self.intent.version,
                self.intent.operation_id,
                SettlementKind.FINALIZE,
                None,
                None,
                self.owner_instance,
            )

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
            pytest.fail("committed T1 cancellation must not enter T2 reconciliation")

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

        def on_outcome(completion: ManagerResourceCompletion) -> None:
            if completion.operation.owner_identity[0] == "finalization_intent":
                committed.set()

        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: _idle_runner for group in ManagerGroup},
            phase2_readiness_operation=_readiness,
            outcome_owner_drain=no_owner_work,
            on_outcome=on_outcome,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        owner = composition.resources.finalization_outcome_owner
        take_completion = owner.take

        async def cancel_after_t1_is_observed(ticket):
            completion = await take_completion(ticket)
            if ticket.kind == "finalization_intent":
                asyncio.get_running_loop().call_soon(runner_task[0].cancel)
            return completion

        owner.take = cancel_after_t1_is_observed
        runner = composition.resources.create_postgres_finalization_runner(
            sessions=lambda: object(),
            lock_timeout_ms=10,
            statement_timeout_ms=100,
            max_bytes=LIMITS["max_bytes"],
            max_depth=LIMITS["max_depth"],
            candidate_scan_bound=1,
            due_scan_bound=1,
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
            wait_for_interval=_stop_after_cycle,
        )
        task = asyncio.create_task(runner(_FinalizationContext()))
        runner_task.append(task)
        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=3)
            assert committed.is_set()
            await asyncio.wait_for(
                owner.drain(), timeout=3
            )
            finalizer = finalizers[-1]
            assert finalizer.reads == 0
            assert finalizer.closed == 1
            assert finalizer.acknowledged == 1
            assert owner.has_fatal_outcome is False
            assert admission.snapshot().db_ownership_complete is True
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
                    await executor.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reconciliation_case",
    ["finished", "tighten", "unrecognized_graph", "unrecognized_action"],
)
def test_late_unknown_commit_reconciles_before_engine_disposal_barrier(
    monkeypatch: pytest.MonkeyPatch,
    reconciliation_case: str,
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
            if reconciliation_case == "finished":
                return FencedReconciliation(
                    Settled(GraphClass.FINALIZED), FenceAction.FINISHED
                )
            if reconciliation_case == "tighten":
                return FencedReconciliation(
                    NotSettled(GraphClass.RUNNING),
                    FenceAction.TIGHTEN,
                    reason=UnresolvedReason.COMMIT_UNKNOWN,
                )
            if reconciliation_case == "unrecognized_graph":
                return FencedReconciliation(
                    NotSettled(GraphClass.FALLBACK), FenceAction.DONE
                )
            return FencedReconciliation(
                NotSettled(GraphClass.RUNNING),
                "UNRECOGNIZED_ACTION",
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
                acknowledgement_capacity=3,
                acknowledgement_max_attempts=2,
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
            if reconciliation_case == "finished":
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
            if reconciliation_case == "finished":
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
                acknowledgement_capacity=3,
                acknowledgement_max_attempts=2,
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


@pytest.mark.parametrize('lose_t2_ack', [False, True])
def test_native_postgres_finalization_runner_owns_fence_and_cleanup(native_world, lose_t2_ack):
    """One real Finalization slice; passive companion groups are isolated test scaffolding.

    This does not activate the default production entrypoint, GA-6 rejection,
    deadline fallback writes or Gate B recovery/lift.
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from pathlib import Path
    from sqlalchemy import event, text
    from sqlalchemy.orm import Session, sessionmaker
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
    job, candidate = native_world.seed()
    signed_writes, lost_acknowledgements = [], []
    class ObservedSession(Session):
        def commit(self):
            super().commit()
            if self.info.pop('lose_t2_ack', False):
                lost_acknowledgements.append(True)
                raise RuntimeError('COMMIT acknowledgement lost')
    @event.listens_for(ObservedSession, 'do_orm_execute')
    def observe_t2(state):
        if 'INSERT INTO signed_results' in str(state.statement):
            signed_writes.append(True)
            state.session.info['lose_t2_ack'] = lose_t2_ack
    async def scenario():
        admission = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        delivered = []
        async def empty_external_owner():
            return None
        async def stop_after_cycle(stop_event, _seconds):
            stop_event.set()
            return True
        def passive(_resources):
            async def run(context):
                await context.stop_event.wait()
            return run
        def finalization(resources):
            return resources.create_postgres_finalization_runner(
                sessions=sessionmaker(bind=native_world.manager, class_=ObservedSession),
                lock_timeout_ms=500, statement_timeout_ms=5000,
                max_bytes=LIMITS['max_bytes'], max_depth=LIMITS['max_depth'],
                candidate_scan_bound=1, due_scan_bound=1,
                acknowledgement_capacity=3, acknowledgement_max_attempts=2,
                wait_for_interval=stop_after_cycle,
            )
        probe = PostgresPhase2ReadinessOperation(
            native_world.manager,
            ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=5000, lock_timeout_ms=500),
        )
        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={
                ManagerGroup.SCHEDULING_ALLOCATION: passive,
                ManagerGroup.OUTBOX_DISPATCH_RETRY: passive,
                ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE: finalization,
            },
            phase2_readiness_operation=probe,
            outcome_owner_drain=empty_external_owner, on_outcome=delivered.append,
            candidate_observation_seconds=5, deadline_observation_seconds=5,
        )
        supervisor = composition.build_supervisor(stop_event=asyncio.Event())
        try:
            await asyncio.wait_for(composition.resource_lifecycle.run(supervisor), 30)
            status = composition.resource_lifecycle.shutdown_status()
            assert all(status.values())
            assert composition.resource_lifecycle.engine_disposal_is_safe()
            assert sum(type(item.outcome.value) is Finalized for item in delivered) == (0 if lose_t2_ack else 1)
            # A committed terminal fence is FINISHED; its contract requires no
            # ACK. NO_EFFECT/ROLLED_BACK closures have the separate ACK path.
            assert not any(type(item.outcome.value) is FenceAcknowledged for item in delivered)
            if lose_t2_ack:
                assert sum(type(item.outcome.error) is CommitOutcomeUnknown for item in delivered) == 1
                assert any(type(item.outcome.value) is FencedReconciliation
                    and item.outcome.value.action is FenceAction.FINISHED
                    and item.operation.lane is ManagerResourceLane.FINALIZATION_DEADLINE for item in delivered)
            assert native_world.manager.pool.checkedout() == 0
        finally:
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())
    assert_native_finalized(native_world, job, candidate, job_status='COMPLETED', category='SUCCESS')
    assert len(signed_writes) == 1
    assert len(lost_acknowledgements) == (1 if lose_t2_ack else 0)
    with native_world.owner.connect() as connection:
        closure = connection.execute(text('SELECT settlement_state, settlement_closed_as FROM execution_attempts WHERE job_id = :job'), {'job': job.job_id}).one()
    assert tuple(closure) == ('CLOSED', 'COMMITTED')
