"""Native regression for known pre-COMMIT Finalization failures (TV3 P1)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.common.rollout_readiness import ProbeBudgets
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager import composition as composition_module
from gpu_marketplace.manager.composition import (
    AdmissionManagerComposition,
    ManagerFinalizationCommitUnresolved,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceOutcomeDeliveryError,
)
from gpu_marketplace.manager.supervisor import ManagerGroup
from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories.finalization_contract import (
    ClosedAs,
    ClosedFence,
    FinalizeExpectation,
    FinalizeRolledBack,
    FenceAcknowledgementDeferred,
    FenceAcknowledged,
    IntentOpened,
)
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable
from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
from test_finalization_repository_contract_postgres import world as native_world  # noqa: F401
from test_manager_resource_admission import _admission, _budget
from test_finalization_repository_support import manager_engine  # noqa: F401
from test_trusted_snapshot_v1 import LIMITS


@pytest.mark.parametrize(
    (
        "detached",
        "cleanup_fault_phase",
        "cancel_during_close",
        "cancel_after_close_before_ack",
        "defer_ack_after_cancel",
        "hold_listing_through_close_timeout",
    ),
    [
        (False, None, False, False, False, False),
        (True, None, False, False, False, False),
        (False, "t2", False, False, False, False),
        (True, "t2", False, False, False, False),
        (False, "close", False, False, False, False),
        (True, "close", False, False, False, False),
        (False, None, True, False, False, False),
        (False, None, False, True, False, False),
        (False, None, True, False, True, False),
        (True, None, False, False, True, False),
        (False, None, False, False, False, True),
    ],
    ids=[
        "attached-cleanup-resolved",
        "detached-after-cancel-cleanup-resolved",
        "attached-t2-cleanup-unresolved",
        "detached-after-cancel-t2-cleanup-unresolved",
        "attached-close-cleanup-unresolved",
        "detached-after-cancel-close-cleanup-unresolved",
        "attached-cancel-during-close-operation",
        "attached-cancel-after-close-before-ack-lock",
        "attached-cancel-close-ack-deferred",
        "detached-cancel-close-ack-deferred",
        "persistent-listing-contention-fails-closed-after-close-timeout",
    ],
)
def test_t2_precommit_lock_timeout_respects_exact_intent_ownership(
    native_world,
    monkeypatch: pytest.MonkeyPatch,
    detached: bool,
    cleanup_fault_phase: str | None,
    cancel_during_close: bool,
    cancel_after_close_before_ack: bool,
    defer_ack_after_cancel: bool,
    hold_listing_through_close_timeout: bool,
) -> None:
    """T1 commits, T2 times out before COMMIT, then exact close and ACK are durable."""
    job, _ = native_world.seed()
    before = native_world.state(job)

    t1_committed = threading.Event()
    release_t1 = threading.Event()
    t2_lock_attempted = threading.Event()
    t2_failed = threading.Event()
    close_operation_active = threading.Event()
    closure_committed = threading.Event()
    close_attempt_started = threading.Event()
    close_completion_delivered = threading.Event()
    release_ack = threading.Event()
    acknowledgement_deferred = threading.Event()
    intents = []
    closures = []
    close_attempts = []
    acknowledgement_inputs = []
    t2_completions = []
    finalizers = []

    class ControlledFinalizer(FinalizationRepository):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            finalizers.append(self)

        def open_intent(self, *args, **kwargs):
            opened = super().open_intent(*args, **kwargs)
            if type(opened) is IntentOpened:
                intents.append(opened.intent)
                t1_committed.set()
                if not release_t1.wait(10):
                    raise TimeoutError("test did not release committed T1")
            return opened

        def close_rolled_back(self, intent, *, report=None):
            close_attempts.append(intent)
            close_attempt_started.set()
            close_operation_active.set()
            try:
                closure = super().close_rolled_back(intent, report=report)
            finally:
                close_operation_active.clear()
            if type(closure) is ClosedFence:
                closures.append(closure)
                closure_committed.set()
                if not release_ack.wait(10):
                    raise TimeoutError("test did not release the ACK gate")
            return closure

        def acknowledge(self, closure, *, report=None):
            acknowledgement_inputs.append(closure)
            if defer_ack_after_cancel:
                acknowledgement_deferred.set()
                return FenceAcknowledgementDeferred(closure.intent.job_id)
            return super().acknowledge(closure, report=report)

    class ObservedSession(Session):
        def close(self):
            inject_failure = self.info.pop("fail_close_after_t2", False)
            super().close()
            if inject_failure:
                raise RuntimeError("controlled post-close attestation failure")

    @event.listens_for(ObservedSession, "do_orm_execute")
    def observe_t2_listing_lock(state):
        sql = str(state.statement).lower()
        if release_t1.is_set() and "gpu_listings" in sql and "for update" in sql:
            if cleanup_fault_phase == "t2":
                state.session.info["fail_close_after_t2"] = True
            t2_lock_attempted.set()
        if cleanup_fault_phase == "close" and close_operation_active.is_set():
            state.session.info["fail_close_after_t2"] = True

    monkeypatch.setattr(composition_module, "FinalizationRepository", ControlledFinalizer)

    async def scenario() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        delivered = []
        context = SimpleNamespace(
            group=ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE,
            claims_allowed=True,
            stop_event=asyncio.Event(),
            heartbeat=lambda: None,
        )

        def on_outcome(completion):
            delivered.append(completion)
            if completion.operation.owner_identity[0] in {
                "finalization_precommit_close",
                "detached_finalize_precommit_close",
            }:
                close_completion_delivered.set()
            if (
                completion.operation.owner_identity[0] == "finalize"
                and type(completion.outcome.error) is DependencyUnavailable
            ):
                t2_completions.append(completion)
                t2_failed.set()

        async def stop_after_cycle(stop_event, _seconds):
            stop_event.set()
            return True

        def passive(_resources):
            async def run(_context):
                return None

            return run

        readiness = PostgresPhase2ReadinessOperation(
            native_world.manager,
            ScriptDirectory.from_config(
                Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            ),
            ProbeBudgets(
                connect_timeout_seconds=1,
                pool_timeout_seconds=1,
                statement_timeout_ms=5000,
                lock_timeout_ms=1000,
            ),
        )
        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: passive for group in ManagerGroup},
            phase2_readiness_operation=readiness,
            outcome_owner_drain=_empty_owner,
            on_outcome=on_outcome,
            candidate_observation_seconds=5,
            deadline_observation_seconds=5,
        )
        created_acknowledgement_locks = []
        if cancel_after_close_before_ack:
            original_asyncio = composition_module.asyncio

            class AsyncioLockObserver:
                def __getattr__(self, name):
                    return getattr(original_asyncio, name)

                def Lock(self):
                    lock = original_asyncio.Lock()
                    created_acknowledgement_locks.append(lock)
                    return lock

            monkeypatch.setattr(composition_module, "asyncio", AsyncioLockObserver())
        runner = composition.resources.create_postgres_finalization_runner(
            sessions=sessionmaker(bind=native_world.manager, class_=ObservedSession),
            lock_timeout_ms=400,
            statement_timeout_ms=5000,
            max_bytes=LIMITS["max_bytes"],
            max_depth=LIMITS["max_depth"],
            candidate_scan_bound=1,
            due_scan_bound=1,
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=2,
            wait_for_interval=stop_after_cycle,
        )
        acknowledgement_lock = None
        if cancel_after_close_before_ack:
            assert len(created_acknowledgement_locks) == 1
            acknowledgement_lock = created_acknowledgement_locks[0]
            await acknowledgement_lock.acquire()
        runner_task = asyncio.create_task(runner(context))
        holder = None
        transaction = None
        detached_drain_task: asyncio.Task | None = None
        try:
            assert await asyncio.wait_for(asyncio.to_thread(t1_committed.wait, 5), timeout=6)
            assert len(intents) == 1
            intent = intents[0]

            holder = native_world.owner.connect()
            transaction = holder.begin()
            holder.execute(
                text("SELECT id FROM gpu_listings WHERE id = :listing FOR UPDATE"),
                {"listing": job.listing_id},
            )
            release_t1.set()
            assert await asyncio.wait_for(asyncio.to_thread(t2_lock_attempted.wait, 5), timeout=6)

            if detached:
                runner_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner_task

            assert await asyncio.wait_for(asyncio.to_thread(t2_failed.wait, 5), timeout=6)
            assert len(t2_completions) == 1
            t2_completion = t2_completions[0]
            assert type(t2_completion.outcome.error) is DependencyUnavailable
            assert t2_completion.outcome.error.sqlstate == "55P03"
            unresolved_reports = [
                owner
                for owner in admission.snapshot().unresolved_db_ownership
                if owner.operation.operation_id == t2_completion.operation.operation_id
            ]
            if cleanup_fault_phase == "t2":
                assert len(unresolved_reports) == 1
                assert unresolved_reports[0].disposition is CleanupDisposition.UNRESOLVED
                assert t2_completion.outcome.error.uow_cleanup.value == "UNRESOLVED"
            else:
                assert not unresolved_reports, (
                    "the exact T2 cleanup report must be resolved before its failure can close the fence"
                )

            # T2 did not change the durable intent or any business row.
            locked_state = holder.execute(
                text(
                    "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                    "FROM execution_attempts WHERE job_id = :job"
                ),
                {"job": job.job_id},
            ).one()
            assert tuple(locked_state) == ("OPEN", intent.operation_id, None)
            assert native_world.state(job) == before

            if hold_listing_through_close_timeout:
                assert not detached and cleanup_fault_phase is None
                assert not cancel_during_close and not cancel_after_close_before_ack
                assert not defer_ack_after_cancel
                # Keep the Listing lock held through both the original T2
                # timeout and the exact-intent close timeout. This scope accepts
                # availability loss but requires the owned intent to remain
                # visible and all work to fail closed without ACK or retry.
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_attempt_started.wait, 5), timeout=6
                )
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0] == "finalization_precommit_close"
                )
                assert type(close_completion.outcome.error) is DependencyUnavailable
                assert close_completion.outcome.error.sqlstate == "55P03"
                with pytest.raises(ManagerFinalizationCommitUnresolved):
                    await runner_task
                assert len(t2_completions) == 1, "the original T2 must not be submitted again"
                assert len(
                    [item for item in delivered if item.operation.owner_identity[0] == "finalize"]
                ) == 1
                assert close_attempts == [intent], "do not retry the exact close in this PR"
                assert acknowledgement_inputs == [], "an OPEN intent cannot be ACKed"
                assert native_world.state(job) == before
                open_fence = holder.execute(
                    text(
                        "SELECT settlement_state, settlement_operation_id, settlement_closed_as, "
                        "settlement_owner_instance "
                        "FROM execution_attempts WHERE job_id = :job"
                    ),
                    {"job": job.job_id},
                ).one()
                assert tuple(open_fence) == (
                    "OPEN",
                    intent.operation_id,
                    None,
                    finalizers[0]._owner_instance,
                )
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                    await composition.resources.finalization_outcome_owner.drain()
                assert t2_completion in failed_drain.value.unresolved_completions
                assert composition.resources.finalization_outcome_owner.has_fatal_outcome
                return

            transaction.commit()
            transaction = None
            holder.close()
            holder = None

            if cleanup_fault_phase == "t2":
                if detached:
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await composition.resources.finalization_outcome_owner.drain()
                    assert failed_drain.value.unresolved_completions[0] is t2_completion
                else:
                    with pytest.raises(ManagerFinalizationCommitUnresolved):
                        await runner_task
                assert close_attempts == []
                assert acknowledgement_inputs == []
                assert admission.snapshot().db_admissions_closed
                assert not admission.snapshot().db_ownership_complete
                with native_world.owner.connect() as connection:
                    open_fence = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(open_fence) == ("OPEN", intent.operation_id, None)
                assert native_world.state(job) == before
                return

            assert await asyncio.wait_for(asyncio.to_thread(closure_committed.wait, 5), timeout=6), (
                "known pre-COMMIT T2 failure left its exact OPEN intent without a durable ROLLED_BACK closure"
            )
            assert len(closures) == 1
            closure = closures[0]
            assert closure.intent == intent
            assert closure.closed_as is ClosedAs.ROLLED_BACK
            with native_world.owner.connect() as connection:
                fence = connection.execute(
                    text(
                        "SELECT settlement_state, settlement_version, settlement_operation_id, "
                        "settlement_kind, settlement_inbox_id, settlement_result_id, "
                        "settlement_owner_instance, settlement_closed_as "
                        "FROM execution_attempts WHERE job_id = :job"
                    ),
                    {"job": job.job_id},
                ).one()
            assert tuple(fence) == (
                "CLOSED",
                closure.version,
                intent.operation_id,
                intent.kind.value,
                intent.inbox_id,
                intent.result_id,
                finalizers[0]._owner_instance,
                "ROLLED_BACK",
            )
            assert native_world.state(job) == before

            if detached and cleanup_fault_phase is None:
                detached_drain_task = asyncio.create_task(
                    composition.resources.finalization_outcome_owner.drain()
                )
                await asyncio.sleep(0)
                assert not detached_drain_task.done(), (
                    "outcome-owner drain must remain pending while detached close/ACK is gated"
                )

            if cancel_during_close:
                assert not detached and cleanup_fault_phase is None
                runner_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner_task
                # The accepted close ticket must keep its exact owner identity
                # visible until the worker reports and the late reconciler ACKs.
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as pending_close:
                    await composition.resources.finalization_outcome_owner.drain()
                assert any(
                    identity[0] == "finalization_precommit_close"
                    for identity in pending_close.value.unresolved_owner_identities
                )

            if cancel_after_close_before_ack:
                assert not detached and cleanup_fault_phase is None and not cancel_during_close
                release_ack.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
                # The held lock must have an actual waiter before cancellation,
                # proving the close ticket was consumed and ACK is not submitted.
                for _ in range(100):
                    await asyncio.sleep(0)
                    waiters = getattr(acknowledgement_lock, "_waiters", None) or ()
                    if any(not waiter.done() for waiter in waiters):
                        break
                else:
                    raise AssertionError("close-to-ACK path never waited for the held lock")
                runner_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner_task
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0] == "finalization_precommit_close"
                )
                assert acknowledgement_inputs == []
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as pending_ack:
                    await composition.resources.finalization_outcome_owner.drain()
                assert pending_ack.value.unresolved_completions == (close_completion,)
                with native_world.owner.connect() as connection:
                    closed_fence = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(closed_fence) == (
                    "CLOSED",
                    intent.operation_id,
                    "ROLLED_BACK",
                )
                assert native_world.state(job) == before
                return

            if defer_ack_after_cancel:
                assert detached or cancel_during_close
                release_ack.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
                assert await asyncio.wait_for(
                    asyncio.to_thread(acknowledgement_deferred.wait, 5), timeout=6
                )
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0]
                    in {
                        "finalization_precommit_close",
                        "detached_finalize_precommit_close",
                    }
                )
                if detached_drain_task is not None:
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await asyncio.wait_for(detached_drain_task, timeout=10)
                else:
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await composition.resources.finalization_outcome_owner.drain()
                ack_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0] == "fence_acknowledgement"
                )
                assert ack_completion in failed_drain.value.unresolved_completions
                assert (
                    type(ack_completion.outcome.value)
                    is FenceAcknowledgementDeferred
                )
                assert acknowledgement_inputs == [closure], "deferred ACK must not be retried blindly"
                unresolved_ack_cleanup = [
                    report
                    for report in admission.snapshot().unresolved_db_ownership
                    if report.operation.operation_id == ack_completion.operation.operation_id
                ]
                assert len(unresolved_ack_cleanup) == 1
                assert unresolved_ack_cleanup[0].disposition is None
                assert not unresolved_ack_cleanup[0].conflicting_reports
                assert admission.snapshot().db_admissions_closed
                assert not admission.snapshot().db_ownership_complete
                with native_world.owner.connect() as connection:
                    deferred_fence = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(deferred_fence) == (
                    "CLOSED",
                    intent.operation_id,
                    "ROLLED_BACK",
                )
                assert native_world.state(job) == before
                return

            if cleanup_fault_phase == "close":
                release_ack.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
                if detached:
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await composition.resources.finalization_outcome_owner.drain()
                    assert failed_drain.value.unresolved_completions[0] is t2_completion
                else:
                    with pytest.raises(ManagerFinalizationCommitUnresolved):
                        await runner_task
                assert len(close_attempts) == 1 and close_attempts[0] == intent
                assert acknowledgement_inputs == []
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0]
                    in {
                        "finalization_precommit_close",
                        "detached_finalize_precommit_close",
                    }
                )
                unresolved_close = [
                    owner
                    for owner in admission.snapshot().unresolved_db_ownership
                    if owner.operation.operation_id
                    == close_completion.operation.operation_id
                ]
                assert len(unresolved_close) == 1
                assert unresolved_close[0].disposition is CleanupDisposition.UNRESOLVED
                assert admission.snapshot().db_admissions_closed
                assert not admission.snapshot().db_ownership_complete
                with native_world.owner.connect() as connection:
                    closed_fence = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(closed_fence) == (
                    "CLOSED",
                    intent.operation_id,
                    "ROLLED_BACK",
                )
                assert native_world.state(job) == before
                return

            release_ack.set()
            if cancel_during_close or detached_drain_task is not None:
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
            if detached_drain_task is not None:
                await asyncio.wait_for(detached_drain_task, timeout=10)
            if not detached and not cancel_during_close:
                await asyncio.wait_for(runner_task, timeout=10)
            await asyncio.wait_for(
                composition.resources.finalization_outcome_owner.drain(), timeout=10
            )
            assert acknowledgement_inputs == [closure]
            assert any(
                type(item.outcome.value) is FenceAcknowledged
                and item.operation.owner_identity[0] == "fence_acknowledgement"
                for item in delivered
            )
            assert admission.snapshot().db_ownership_complete
            assert native_world.state(job) == before
            with native_world.owner.connect() as connection:
                acknowledged = connection.execute(
                    text(
                        "SELECT settlement_state, settlement_version, settlement_operation_id, "
                        "settlement_closed_as FROM execution_attempts WHERE job_id = :job"
                    ),
                    {"job": job.job_id},
                ).one()
            assert tuple(acknowledged) == (
                "IDLE",
                closure.version + 1,
                intent.operation_id,
                "ROLLED_BACK",
            )
            assert len([item for item in delivered if item.operation.owner_identity[0] == "finalize"]) == 1
        finally:
            release_t1.set()
            release_ack.set()
            if acknowledgement_lock is not None and acknowledgement_lock.locked():
                acknowledgement_lock.release()
            if transaction is not None:
                transaction.rollback()
            if holder is not None:
                holder.close()
            if detached_drain_task is not None and not detached_drain_task.done():
                await asyncio.gather(detached_drain_task, return_exceptions=True)
            if not runner_task.done():
                runner_task.cancel()
                await asyncio.gather(runner_task, return_exceptions=True)
            try:
                await composition.resources.finalization_outcome_owner.drain()
            except BaseException:
                pass
            admission.close_admission()
            try:
                await admission.drain()
            except BaseException:
                pass
            for executor in admission.executors:
                await executor.shutdown()

    async def _empty_owner() -> None:
        return None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("cancel_window", "ack_result"),
    [
        ("during_close", "acknowledged"),
        ("after_close_before_ack", "acknowledged"),
        ("during_close", "deferred"),
        ("during_ack", "acknowledged"),
        ("during_ack", "deferred"),
        ("during_ack", "failed"),
        ("during_ack", "unknown"),
        ("during_ack", "unresolved_cleanup"),
    ],
    ids=[
        "attached-cancel-during-rolled-back-close",
        "attached-cancel-waiting-for-rolled-back-close-ack-lock",
        "late-rolled-back-close-deferred-ack",
        "ack-cancel-accepted-late-success-cleanup-resolved",
        "ack-cancel-accepted-late-deferred",
        "ack-cancel-accepted-late-failure",
        "ack-cancel-accepted-late-unknown-commit",
        "ack-cancel-accepted-late-success-cleanup-unresolved",
    ],
)
def test_rolled_back_result_close_cancellation_retains_exact_fence_owner(
    native_world,
    monkeypatch: pytest.MonkeyPatch,
    cancel_window: str,
    ack_result: str,
) -> None:
    """A known T2 rollback must retain its CLOSE through cancellation and exact ACK."""
    job, _candidate = native_world.seed()
    before = native_world.state(job)

    intent_opened = threading.Event()
    rolled_back_finalize_called = threading.Event()
    close_started = threading.Event()
    close_committed = threading.Event()
    release_close_completion = threading.Event()
    close_returned = threading.Event()
    close_completion_delivered = threading.Event()
    acknowledgement_started = threading.Event()
    release_acknowledgement = threading.Event()
    acknowledgement_deferred = threading.Event()
    acknowledgement_returned = threading.Event()
    acknowledgement_finished = threading.Event()
    ack_completion_delivered = threading.Event()
    intents = []
    closures = []
    acknowledgement_inputs = []
    delivered = []

    class ControlledFinalizer(FinalizationRepository):
        def open_intent(self, *args, **kwargs):
            opened = super().open_intent(*args, **kwargs)
            if type(opened) is IntentOpened:
                intents.append(opened.intent)
                intent_opened.set()
            return opened

        def finalize_one(self, job_id, verified, intent, *, report=None):
            # Exercise the existing known-rollback result path with the exact
            # T1 intent. This deterministic stub acquires no session; PostgreSQL
            # still owns and verifies OPEN -> CLOSED -> ACK.
            assert report is not None
            report(
                UowCleanupReport(
                    CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
                    frozenset({CleanupEvidence.NO_ACQUISITION}),
                )
            )
            rolled_back_finalize_called.set()
            return FinalizeRolledBack(
                FinalizeExpectation(
                    job_id=job_id,
                    attempt_id=intent.attempt_id,
                    inbox_id=verified.inbox_id,
                    result_id=verified.result_id,
                    operation_id=intent.operation_id,
                    version=intent.version,
                ),
                "55P03",
                Cleanup.CLEAN,
            )

        def close_rolled_back(self, intent, *, report=None):
            close_started.set()
            closure = super().close_rolled_back(intent, report=report)
            if type(closure) is ClosedFence:
                closures.append(closure)
                close_committed.set()
                if cancel_window == "during_close":
                    if not release_close_completion.wait(10):
                        raise TimeoutError("test did not release the exact close completion")
            close_returned.set()
            return closure

        def acknowledge(self, closure, *, report=None):
            acknowledgement_inputs.append(closure)
            acknowledgement_started.set()
            if cancel_window == "during_ack":
                if not release_acknowledgement.wait(10):
                    raise TimeoutError("test did not release the accepted ACK operation")
            if ack_result == "deferred":
                assert report is not None
                report(
                    UowCleanupReport(
                        CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
                        frozenset({CleanupEvidence.NO_ACQUISITION}),
                    )
                )
                acknowledgement_deferred.set()
                acknowledgement_finished.set()
                return FenceAcknowledgementDeferred(closure.intent.job_id)
            if cancel_window in {"during_close", "during_ack"}:
                if not release_acknowledgement.wait(10):
                    raise TimeoutError("test did not release the ACK operation")
            if cancel_window == "during_ack" and ack_result in {"failed", "unknown"}:
                assert report is not None
                report(
                    UowCleanupReport(
                        CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
                        frozenset({CleanupEvidence.NO_ACQUISITION}),
                    )
                )
                acknowledgement_finished.set()
                if ack_result == "unknown":
                    raise composition_module.FinalizationCommitOutcomeUnknown(
                        composition_module.ClosureExpectation(closure), "08007"
                    )
                raise RuntimeError("controlled ACK operation failure")
            result = super().acknowledge(closure, report=report)
            if cancel_window == "during_ack" and ack_result == "unresolved_cleanup":
                # The ACK is durable, but conflicting cleanup evidence means
                # the canonical resource owner must keep settlement unresolved.
                assert report is not None
                report(
                    UowCleanupReport(
                        CleanupDisposition.UNRESOLVED,
                        frozenset(),
                    )
                )
            acknowledgement_returned.set()
            acknowledgement_finished.set()
            return result

    monkeypatch.setattr(composition_module, "FinalizationRepository", ControlledFinalizer)

    async def scenario() -> None:
        admission = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        context = SimpleNamespace(
            group=ManagerGroup.INBOX_VERIFICATION_FINALIZATION_DEADLINE,
            claims_allowed=True,
            stop_event=asyncio.Event(),
            heartbeat=lambda: None,
        )

        async def stop_after_cycle(stop_event, _seconds):
            stop_event.set()
            return True

        def passive(_resources):
            async def run(_context):
                return None

            return run

        readiness = PostgresPhase2ReadinessOperation(
            native_world.manager,
            ScriptDirectory.from_config(
                Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            ),
            ProbeBudgets(
                connect_timeout_seconds=1,
                pool_timeout_seconds=1,
                statement_timeout_ms=5000,
                lock_timeout_ms=1000,
            ),
        )
        composition = AdmissionManagerComposition(
            admission=admission,
            runner_factories={group: passive for group in ManagerGroup},
            phase2_readiness_operation=readiness,
            outcome_owner_drain=_empty_owner,
            on_outcome=lambda completion: (
                delivered.append(completion),
                close_completion_delivered.set()
                if completion.operation.owner_identity[0] == "finalization_rolled_back_close"
                else None,
                ack_completion_delivered.set()
                if completion.operation.owner_identity[0] == "fence_acknowledgement"
                else None,
            ),
            candidate_observation_seconds=5,
            deadline_observation_seconds=5,
        )

        acknowledgement_locks = []
        if cancel_window == "after_close_before_ack":
            original_asyncio = composition_module.asyncio

            class AsyncioLockObserver:
                def __getattr__(self, name):
                    return getattr(original_asyncio, name)

                def Lock(self):
                    lock = original_asyncio.Lock()
                    acknowledgement_locks.append(lock)
                    return lock

            monkeypatch.setattr(composition_module, "asyncio", AsyncioLockObserver())

        runner = composition.resources.create_postgres_finalization_runner(
            sessions=sessionmaker(bind=native_world.manager),
            lock_timeout_ms=400,
            statement_timeout_ms=5000,
            max_bytes=LIMITS["max_bytes"],
            max_depth=LIMITS["max_depth"],
            candidate_scan_bound=1,
            due_scan_bound=1,
            acknowledgement_capacity=3,
            acknowledgement_max_attempts=1 if cancel_window == "during_ack" else 2,
            wait_for_interval=stop_after_cycle,
        )
        acknowledgement_lock = None
        if cancel_window == "after_close_before_ack":
            assert len(acknowledgement_locks) == 1
            acknowledgement_lock = acknowledgement_locks[0]
            await acknowledgement_lock.acquire()

        runner_task = asyncio.create_task(runner(context))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(intent_opened.wait, 5), timeout=6)
            assert len(intents) == 1
            intent = intents[0]
            assert await asyncio.wait_for(asyncio.to_thread(rolled_back_finalize_called.wait, 5), timeout=6)
            close_was_submitted = await asyncio.wait_for(
                asyncio.to_thread(close_started.wait, 5), timeout=6
            )
            assert close_was_submitted, "the exact rolled-back fence close was not submitted"
            assert await asyncio.wait_for(asyncio.to_thread(close_committed.wait, 5), timeout=6)
            assert len(closures) == 1
            closure = closures[0]
            assert closure.intent == intent
            assert closure.closed_as is ClosedAs.ROLLED_BACK
            with native_world.owner.connect() as connection:
                closed = connection.execute(
                    text(
                        "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                        "FROM execution_attempts WHERE job_id = :job"
                    ),
                    {"job": job.job_id},
                ).one()
            assert tuple(closed) == ("CLOSED", intent.operation_id, "ROLLED_BACK")
            assert native_world.state(job) == before

            if cancel_window == "during_close":
                assert not close_returned.is_set(), "runner must be cancelled while exact close is executing"
                runner_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner_task
                release_close_completion.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
                )
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0] == "finalization_rolled_back_close"
                )
                if ack_result == "deferred":
                    try:
                        assert await asyncio.wait_for(
                            asyncio.to_thread(acknowledgement_deferred.wait, 2), timeout=3
                        )
                    except TimeoutError:
                        # The broken attached path discards this late close.
                        # A successful drain while the durable fence is CLOSED
                        # and no ACK ran is the suspected defect.
                        await asyncio.wait_for(
                            composition.resources.finalization_outcome_owner.drain(), timeout=3
                        )
                        assert False, "outcome-owner drain succeeded after abandoning the unacknowledged CLOSED intent"
                    assert acknowledgement_inputs == [closure], "deferred ACK must not be blindly retried"
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await composition.resources.finalization_outcome_owner.drain()
                    assert close_completion in failed_drain.value.unresolved_completions
                    return

                try:
                    assert await asyncio.wait_for(
                        asyncio.to_thread(acknowledgement_started.wait, 2), timeout=3
                    )
                except TimeoutError:
                    await asyncio.wait_for(
                        composition.resources.finalization_outcome_owner.drain(), timeout=3
                    )
                    assert False, "outcome-owner drain succeeded while the exact CLOSED intent was never ACKed"
                assert acknowledgement_inputs == [closure]
                drain_task = asyncio.create_task(
                    composition.resources.finalization_outcome_owner.drain()
                )
                await asyncio.sleep(0)
                assert not drain_task.done(), "drain must wait while late ACK owns the CLOSED intent"
                release_acknowledgement.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(acknowledgement_returned.wait, 5), timeout=6
                )
                await asyncio.wait_for(drain_task, timeout=10)
                with native_world.owner.connect() as connection:
                    acknowledged = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(acknowledged) == ("IDLE", intent.operation_id, "ROLLED_BACK")
                return

            if cancel_window == "during_ack":
                assert await asyncio.wait_for(
                    asyncio.to_thread(acknowledgement_started.wait, 5), timeout=6
                ), "ACK worker must start only after its bounded ticket was accepted"
                assert acknowledgement_inputs == [closure]
                close_completion = next(
                    item
                    for item in delivered
                    if item.operation.owner_identity[0] == "finalization_rolled_back_close"
                )
                with native_world.owner.connect() as connection:
                    before_ack = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                assert tuple(before_ack) == ("CLOSED", intent.operation_id, "ROLLED_BACK")
                runner_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await runner_task
                # Accepted ACK work still owns the exact closure; drain cannot
                # report success while that worker outcome is outstanding.
                with pytest.raises(ManagerResourceOutcomeDeliveryError):
                    await composition.resources.finalization_outcome_owner.drain()
                release_acknowledgement.set()
                assert await asyncio.wait_for(
                    asyncio.to_thread(acknowledgement_finished.wait, 5), timeout=6
                )
                assert await asyncio.wait_for(
                    asyncio.to_thread(ack_completion_delivered.wait, 5), timeout=6
                )
                assert acknowledgement_inputs == [closure], "never resend an accepted ACK blindly"
                assert len([item for item in delivered if item.operation.owner_identity[0] == "finalize"]) == 1
                assert native_world.state(job) == before
                with native_world.owner.connect() as connection:
                    final_fence = connection.execute(
                        text(
                            "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                            "FROM execution_attempts WHERE job_id = :job"
                        ),
                        {"job": job.job_id},
                    ).one()
                if ack_result == "acknowledged":
                    await asyncio.wait_for(
                        composition.resources.finalization_outcome_owner.drain(), timeout=10
                    )
                    assert tuple(final_fence) == ("IDLE", intent.operation_id, "ROLLED_BACK")
                    assert admission.snapshot().db_ownership_complete
                    assert not composition.resources.finalization_outcome_owner.has_fatal_outcome
                else:
                    with pytest.raises(ManagerResourceOutcomeDeliveryError) as failed_drain:
                        await composition.resources.finalization_outcome_owner.drain()
                    expected_state = "IDLE" if ack_result == "unresolved_cleanup" else "CLOSED"
                    assert tuple(final_fence) == (
                        expected_state,
                        intent.operation_id,
                        "ROLLED_BACK",
                    )
                    assert composition.resources.finalization_outcome_owner.has_fatal_outcome
                    assert len(failed_drain.value.unresolved_completions) == 1
                    if ack_result == "unknown" or ack_result == "unresolved_cleanup":
                        assert (
                            failed_drain.value.unresolved_completions[0].operation.owner_identity[0]
                            == "fence_acknowledgement"
                        )
                        if ack_result == "unresolved_cleanup":
                            ack_operation_id = (
                                failed_drain.value.unresolved_completions[0].operation.operation_id
                            )
                            unresolved_ack = [
                                item
                                for item in admission.snapshot().unresolved_db_ownership
                                if item.operation.operation_id == ack_operation_id
                            ]
                            assert len(unresolved_ack) == 1
                            assert unresolved_ack[0].conflicting_reports
                            assert admission.snapshot().db_admissions_closed
                            assert not admission.snapshot().db_ownership_complete
                    else:
                        assert failed_drain.value.unresolved_completions == (close_completion,)
                return

            assert await asyncio.wait_for(
                asyncio.to_thread(close_completion_delivered.wait, 5), timeout=6
            )
            close_completion = next(
                item
                for item in delivered
                if item.operation.owner_identity[0] == "finalization_rolled_back_close"
            )
            for _ in range(100):
                await asyncio.sleep(0)
                waiters = getattr(acknowledgement_lock, "_waiters", None) or ()
                if any(not waiter.done() for waiter in waiters):
                    break
            else:
                raise AssertionError("known rolled-back close did not wait for the held ACK lock")
            runner_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner_task
            assert acknowledgement_inputs == []
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as unresolved:
                await composition.resources.finalization_outcome_owner.drain()
            assert close_completion in unresolved.value.unresolved_completions
            assert native_world.state(job) == before
            with native_world.owner.connect() as connection:
                still_closed = connection.execute(
                    text(
                        "SELECT settlement_state, settlement_operation_id, settlement_closed_as "
                        "FROM execution_attempts WHERE job_id = :job"
                    ),
                    {"job": job.job_id},
                ).one()
            assert tuple(still_closed) == ("CLOSED", intent.operation_id, "ROLLED_BACK")
        finally:
            release_close_completion.set()
            release_acknowledgement.set()
            if acknowledgement_lock is not None and acknowledgement_lock.locked():
                acknowledgement_lock.release()
            if not runner_task.done():
                runner_task.cancel()
                await asyncio.gather(runner_task, return_exceptions=True)
            if not close_returned.is_set():
                await asyncio.wait_for(asyncio.to_thread(close_returned.wait, 5), timeout=6)
            try:
                await composition.resources.finalization_outcome_owner.drain()
            except BaseException:
                pass
            admission.close_admission()
            try:
                await admission.drain()
            except BaseException:
                pass
            for executor in admission.executors:
                await executor.shutdown()

    async def _empty_owner() -> None:
        return None

    asyncio.run(scenario())
