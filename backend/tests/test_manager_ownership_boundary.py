import asyncio
import logging
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager import __main__ as manager_main
from gpu_marketplace.manager.bounded_executor import BoundedExecutor, ExecutorLifecycle
from gpu_marketplace.manager import composition as manager_composition
from gpu_marketplace.manager.allocation_ports import Allocated, Blocked, CommitOutcomeUnknown
from gpu_marketplace.manager.composition import AdmissionManagerComposition
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.composition import ManagerCompositionError, ManagerRuntimeComposition
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.outbox_claim_runtime import ManagerOutboxClaimOwner
from gpu_marketplace.manager.resource_admission import ManagerResourceLane
from gpu_marketplace.manager.service import _cleanup_before_start
from gpu_marketplace.manager.service import run_manager
from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerSupervisor
from gpu_marketplace.manager.listing_discovery_ports import ListingLocator
from gpu_marketplace.repositories.allocation_reconciliation import AllocationCommitted
from gpu_marketplace.repositories.outbox_delivery import FencedClaim, OutboxDelivery
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.manager.signer_readiness import ActiveWorkerKeySnapshotV1
from gpu_marketplace.manager.composition import ManagerSignerReadinessResourceAdapter
from test_manager_resource_admission import _admission, _budget
from test_manager_signer_readiness import DB_NOW, World
from test_finalization_repository_contract_postgres import world as native_world  # noqa: F401
from test_finalization_repository_support import manager_engine  # noqa: F401

def _report_clean(report_sink) -> None:
    report_sink(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )
    )


def _with_clean_report(operation):
    def invoke(report_sink, *args, **kwargs):
        try:
            return operation(*args, **kwargs)
        finally:
            _report_clean(report_sink)
    return invoke


def _readiness_operation(report_sink) -> None:
    _report_clean(report_sink)


def _signer_readiness(resources, ready_workers):
    """Use the real verifier and operation-bound sink with synthetic test keys."""
    world = World()

    def read_active_worker_keys(worker_id, *, report=None):
        if report is not None:
            _report_clean(report)
        rows = (world.row(worker_id=worker_id),) if worker_id in ready_workers else ()
        return ActiveWorkerKeySnapshotV1(db_now=DB_NOW, keys=rows)

    world.keys.read_active_worker_keys = read_active_worker_keys
    return ManagerSignerReadinessResourceAdapter(
        resources._admission,
        world.verifier(),
        resources._deliver_outcome,
    )



@pytest.mark.parametrize("evidence", [False, True, None])
def test_arbitrary_lifecycle_cannot_attest_engine_disposal(
    monkeypatch: pytest.MonkeyPatch, evidence
) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class Lifecycle:
        def engine_disposal_is_safe(self):
            # A test double only; worker idle alone never establishes this.
            return evidence

    async def scenario() -> None:
        engine = Engine()
        monkeypatch.setattr(manager_main, "Settings", lambda: SimpleNamespace(log_level="INFO", database_url="unused"))
        monkeypatch.setattr(manager_main, "configure_logging", lambda _: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _: engine)
        monkeypatch.setattr(manager_main, "signal", SimpleNamespace(SIGINT=None, SIGTERM=None))

        async def manager(**_kwargs) -> None:
            return None

        monkeypatch.setattr(manager_main, "run_manager", manager)
        await manager_main.run(composition=SimpleNamespace(resource_lifecycle=Lifecycle()))
        assert engine.disposed is False

    asyncio.run(scenario())


def test_engine_disposal_failure_does_not_replace_primary_manager_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Engine:
        def dispose(self) -> None:
            raise ValueError("disposal failure")

    async def manager(**_kwargs) -> None:
        raise RuntimeError("primary manager failure")

    monkeypatch.setattr(manager_main, "Settings", lambda: SimpleNamespace(log_level="INFO", database_url="unused"))
    monkeypatch.setattr(manager_main, "configure_logging", lambda _: None)
    monkeypatch.setattr(manager_main, "create_engine", lambda _: Engine())
    monkeypatch.setattr(manager_main, "signal", SimpleNamespace(SIGINT=None, SIGTERM=None))
    monkeypatch.setattr(manager_main, "run_manager", manager)

    with pytest.raises(RuntimeError, match="primary manager failure") as raised:
        asyncio.run(manager_main.run())
    assert any("Engine disposal also failed" in note for note in raised.value.__notes__)


def test_injected_admission_composition_disposes_after_clean_readiness_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class SignalStub:
        SIGINT = 2
        SIGTERM = 15

        @staticmethod
        def add_signal_handler(_signum, callback) -> None:
            callback()

        @staticmethod
        def signal(_signum, handler) -> None:
            handler()

    async def scenario() -> None:
        engine = Engine()
        owner = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        def factory(_resources):
            async def runner(context):
                await context.stop_event.wait()
            return runner

        async def ready() -> None:
            return None

        async def outcome_owner_drain() -> None:
            return None

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: factory for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation,
            outcome_owner_drain=outcome_owner_drain,
            on_outcome=lambda _: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        monkeypatch.setattr(manager_main, "Settings", lambda: SimpleNamespace(log_level="INFO", database_url="unused"))
        monkeypatch.setattr(manager_main, "configure_logging", lambda _: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _: engine)
        def reject_unowned_probe(_engine):
            raise RuntimeError("managed startup used an unowned DB probe")
        monkeypatch.setattr(manager_main, "database_is_ready", reject_unowned_probe)
        monkeypatch.setattr(manager_main, "signal", SignalStub())
        # Production registers callbacks on the loop on Unix. Mock that API,
        # rather than relying on Windows' signal.signal fallback to stop us.
        monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", SignalStub.add_signal_handler)

        try:
            await manager_main.run(composition=composition)
            assert engine.disposed is True
            assert composition.resource_lifecycle.shutdown_status() == {
                "workers_idle": True,
                "db_ownership_complete": True,
                "outcome_delivery_complete": True,
                "outcome_owner_terminated": True,
                "registry_settled": True,
                "admission_closed": True,
                "executors_closed": True,
            }
        finally:
            if any(executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED for executor in owner.executors):
                owner.close_admission()
                await owner.drain()
                for executor in owner.executors:
                    await executor.shutdown()

    asyncio.run(scenario())


def test_factories_and_lifecycle_share_one_admission_owner(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="gpu_marketplace.manager.service")
    async def scenario() -> None:
        general = BoundedExecutor(max_workers=2, max_pending=1)
        deadline = BoundedExecutor(max_workers=1, max_pending=0)
        owner = _admission(_budget(), general, deadline)
        seen = []
        drained = []

        def factory(received):
            seen.append(received)

            async def runner(context) -> None:
                await context.stop_event.wait()

            return runner

        async def readiness() -> None:
            return None

        async def drain() -> None:
            drained.append(owner)

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: factory for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation,
            outcome_owner_drain=drain,
            on_outcome=lambda _: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        with pytest.raises(RuntimeError, match="owning resource admission"):
            general.submit(lambda: None)
        stop = asyncio.Event()
        stop.set()
        await run_manager(database_probe=lambda: True, stop_event=stop, composition=composition)
        assert seen == [composition.resources] * 3
        assert drained == [owner]
        assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)
        assert composition.resource_lifecycle.engine_disposal_is_safe() is True
        assert composition.resource_lifecycle.shutdown_status() == {
            "workers_idle": True,
            "db_ownership_complete": True,
            "outcome_delivery_complete": True,
            "outcome_owner_terminated": True,
            "registry_settled": True,
            "admission_closed": True,
            "executors_closed": True,
        }
        assert "manager_runners_stopped" in caplog.text
        assert "manager_stopped" in caplog.text
        assert "manager_shutdown_incomplete" not in caplog.text

    asyncio.run(scenario())


def test_factory_failure_drains_injected_owner_before_return() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        events = []

        def broken(_owner):
            raise RuntimeError("factory failure")

        async def readiness() -> None:
            return None

        async def drain() -> None:
            events.append("drained")

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: broken for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation,
            outcome_owner_drain=drain,
            on_outcome=lambda _: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        with pytest.raises(RuntimeError, match="factory failure"):
            await run_manager(database_probe=lambda: True, composition=composition)
        assert events == ["drained"]
        assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)

    asyncio.run(scenario())


def test_repeated_cancellation_does_not_abandon_startup_cleanup() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()

        class Lifecycle:
            async def cleanup_before_start(self) -> None:
                started.set()
                await release.wait()
                finished.set()

        primary = RuntimeError("preflight failed")
        task = asyncio.create_task(_cleanup_before_start(Lifecycle(), primary))
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        await task
        assert finished.is_set()

    asyncio.run(scenario())


def test_legacy_prebuilt_runners_require_explicit_isolated_test_mode() -> None:
    async def runner(context):
        await context.stop_event.wait()

    async def readiness():
        return None

    class Lifecycle:
        async def run(self, supervisor):
            await supervisor.run()

        async def cleanup_before_start(self):
            pass

    composition = ManagerRuntimeComposition(
        group_runners={group: runner for group in ManagerGroup},
        phase2_readiness_probe=readiness, resource_lifecycle=Lifecycle(),
    )
    with pytest.raises(ManagerCompositionError, match="prebuilt_runners_test_only"):
        composition.build_supervisor(stop_event=asyncio.Event())


def test_concrete_adapters_submit_and_deadline_runs_during_candidate_block() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions = []
        candidate_started = threading.Event()
        release_candidate = threading.Event()

        def candidate():
            candidate_started.set()
            assert release_candidate.wait(3)
            return "candidate"

        async def drain():
            return None

        async def ready():
            return None

        def factory(_resources):
            async def runner(context):
                await context.stop_event.wait()
            return runner

        composition = AdmissionManagerComposition(
            admission=owner, runner_factories={group: factory for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation, outcome_owner_drain=drain,
            on_outcome=completions.append, candidate_observation_seconds=2,
            deadline_observation_seconds=2,
        )
        resources = composition.resources
        try:
            scheduler = resources.scheduler.submit(_with_clean_report(lambda: "scheduler"))
            assert await scheduler.wait() == "scheduler"
            delivery = OutboxDelivery(
                object(), owner="manager-test", lease=timedelta(seconds=30), scan_limit=1
            )
            due_candidate = SimpleNamespace(event_id=uuid4(), attempt_id=uuid4(), cursor=11)
            now = datetime.now(timezone.utc)
            fenced_claim = FencedClaim(
                event_id=due_candidate.event_id,
                attempt_id=due_candidate.attempt_id,
                owner="manager-test",
                lease_version=1,
                delivery_attempts=1,
                lease_until=now + timedelta(seconds=30),
                claimed_at=now,
                hard_deadline_at=now + timedelta(minutes=2),
                payload_json='{"workload_profile":"demo-v1"}',
            )
            due_batch = SimpleNamespace(
                starting_cursor=None,
                candidates=(due_candidate,),
                last_inspected_cursor=due_candidate.cursor,
                exhausted_prefix=True,
                cursor_after=lambda inspected: due_candidate.cursor if inspected else None,
            )

            def locate_due(report, *, after, bound):
                assert after is None and bound == 1
                _report_clean(report)
                return due_batch

            def claim_candidate(candidate, report):
                assert candidate is due_candidate
                _report_clean(report)
                return fenced_claim

            delivery.locate_due = locate_due
            delivery.claim_candidate = claim_candidate
            fenced_operations = resources.outbox.wrap_fenced_delivery(delivery)
            claim_owner = ManagerOutboxClaimOwner(
                operations=fenced_operations,
                max_candidates_per_cycle=1,
                scan_budget_seconds=1.0,
                monotonic_clock=lambda: 10.0,
            )
            claim_context = SimpleNamespace(
                group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
                claims_allowed=True,
                stop_event=asyncio.Event(),
            )
            assert await claim_owner.claim_one(claim_context) == fenced_claim
            candidate_ticket = resources.finalization_outcome_owner.register(
                "candidate_isolation_test"
            )
            pending = asyncio.create_task(
                resources.finalization.candidate_uow(
                    candidate_ticket.owner_identity,
                    _with_clean_report(candidate),
                )
            )
            assert await asyncio.to_thread(candidate_started.wait, 2)
            deadline_ticket = resources.finalization_outcome_owner.register(
                "deadline_isolation_test"
            )
            result = await resources.finalization.deadline_uow(
                deadline_ticket.owner_identity,
                _with_clean_report(lambda: "deadline"),
            )
            assert result.state.value == "observed"
            deadline_completion = await resources.finalization_outcome_owner.take(
                deadline_ticket
            )
            assert deadline_completion.outcome.value == "deadline"
            assert not pending.done()
            release_candidate.set()
            assert (await pending).state.value == "observed"
            candidate_completion = await resources.finalization_outcome_owner.take(
                candidate_ticket
            )
            assert candidate_completion.outcome.value == "candidate"
            assert {item.operation.lane for item in completions} == set(ManagerResourceLane)
        finally:
            release_candidate.set()
            await composition.resource_lifecycle.cleanup_before_start()

    asyncio.run(scenario())


def test_lifecycle_rejects_executor_owned_by_another_admission() -> None:
    async def scenario() -> None:
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1),
                           BoundedExecutor(max_workers=1, max_pending=0))
        other = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1),
                           BoundedExecutor(max_workers=1, max_pending=0))
        try:
            with pytest.raises(ValueError, match="owned by"):
                SupervisorExecutorLifecycle(
                    ManagerSupervisor(), other.executors[0], resource_admission=owner,
                )
            with pytest.raises(RuntimeError, match="owning resource admission"):
                owner.executors[0].submit(lambda: None)
        finally:
            for admission in (owner, other):
                admission.close_admission()
                await admission.drain()
                for executor in admission.executors:
                    await executor.shutdown()

    asyncio.run(scenario())


def test_repeated_cancellation_joins_runner_and_outcome_owner() -> None:
    async def scenario() -> None:
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1),
                           BoundedExecutor(max_workers=1, max_pending=0))
        started = asyncio.Event()
        drain_started = asyncio.Event()
        release_drain = asyncio.Event()
        child_finished = asyncio.Event()
        task_holder = []

        def factory(resources):
            async def runner(context):
                started.set()
                await context.stop_event.wait()
            return runner

        async def ready():
            return None

        async def drain():
            async def child():
                drain_started.set()
                await release_drain.wait()
                child_finished.set()
            child_task = asyncio.create_task(child())
            task_holder.append(child_task)
            await child_task

        composition = AdmissionManagerComposition(
            admission=owner, runner_factories={group: factory for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation, outcome_owner_drain=drain,
            on_outcome=lambda _: None, candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        task = asyncio.create_task(run_manager(database_probe=lambda: True, composition=composition))
        try:
            await started.wait()
            task.cancel()
            await drain_started.wait()
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            release_drain.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert child_finished.is_set() and all(item.done() for item in task_holder)
            assert all(executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED for executor in owner.executors)
            assert composition.resource_lifecycle.engine_disposal_is_safe() is True
        finally:
            release_drain.set()

    asyncio.run(scenario())


@pytest.mark.parametrize("unknown_commit", [False, True])
def test_postgres_scheduler_runner_uses_operation_bound_cleanup_and_reconciles_unknown(
    monkeypatch: pytest.MonkeyPatch,
    unknown_commit: bool,
) -> None:
    listing_id, worker_id = uuid4(), uuid4()
    job_id, attempt_id, event_id = uuid4(), uuid4(), uuid4()
    listing = ListingLocator(listing_id, worker_id)
    allocation_outcome = (
        CommitOutcomeUnknown(listing_id, job_id, attempt_id, event_id)
        if unknown_commit
        else Allocated(job_id, attempt_id, event_id)
    )

    class FakeResult:
        def __init__(self, *, rows=(), row=None):
            self._rows = rows
            self._row = row

        def all(self):
            return list(self._rows)

        def one_or_none(self):
            return self._row

    class FakeTransaction:
        def execute(self, statement, _parameters=None):
            sql = str(statement)
            if "FROM gpu_listings AS listing" in sql and "ORDER BY id ASC" in sql:
                return FakeResult(rows=[
                    SimpleNamespace(listing_id=listing_id, worker_id=worker_id)
                ])
            if "LEFT JOIN execution_outbox" in sql:
                return FakeResult(row=SimpleNamespace(
                    job_id=job_id,
                    job_listing_id=listing_id,
                    job_status="RUNNING",
                    attempt_id=attempt_id,
                    attempt_job_id=job_id,
                    allocation_job_id=job_id,
                    allocation_listing_id=listing_id,
                    allocation_state="ACTIVE",
                    event_id=event_id,
                    event_attempt_id=attempt_id,
                ))
            raise AssertionError("unexpected test statement")

    class FakeUnitOfWork:
        def read(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

        def write(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

    class FakeAllocationTransaction:
        def __init__(self, unit):
            self._unit = unit

        def allocate_one_listing(self, _listing_id, _signer):
            return self._unit.write(lambda _transaction: allocation_outcome)

    monkeypatch.setattr(
        manager_composition,
        "PostgresAllocationTransaction",
        FakeAllocationTransaction,
    )

    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions = []
        resources = ManagerOwnedResources(
            owner,
            completions.append,
            1,
            1,
            lambda _report: None,
        )
        unit = FakeUnitOfWork()
        runner = resources.create_postgres_scheduler_runner(
            unit_of_work=unit,
            signer_readiness=_signer_readiness(resources, {worker_id}),
            max_listings=4,
            initial_scan_immediately=True,
            scan_interval_seconds=2,
            is_transient_failure=lambda _error: False,
        )
        stop = asyncio.Event()
        heartbeats = []

        def heartbeat() -> None:
            heartbeats.append(True)
            stop.set()

        context = SimpleNamespace(
            group=ManagerGroup.SCHEDULING_ALLOCATION,
            stop_event=stop,
            claims_allowed=True,
            heartbeat=heartbeat,
            report_transient=lambda _error: None,
            report_recovered=lambda: None,
        )
        try:
            await runner(context)
            await asyncio.sleep(0)
            assert heartbeats == [True]
            assert len(completions) == (4 if unknown_commit else 3)
            assert all(
                completion.operation.lane is ManagerResourceLane.SCHEDULER
                for completion in completions
            )
            assert all(
                completion.outcome.succeeded for completion in completions
            )
            if unknown_commit:
                assert type(completions[-1].outcome.value) is AllocationCommitted
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()

    asyncio.run(scenario())


def test_scheduler_skips_unready_signers_and_advances_cursor_for_other_listings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listings = [ListingLocator(uuid4(), uuid4()) for _ in range(3)]
    unavailable, ready, later_unavailable = listings
    query_cursors = []
    allocation_listing_ids = []

    class FakeResult:
        def __init__(self, *, rows=()):
            self._rows = rows

        def all(self):
            return list(self._rows)

    class FakeTransaction:
        def execute(self, statement, parameters=None):
            sql = str(statement)
            parameters = parameters or {}
            if "AND id > :cursor" in sql:
                query_cursors.append(parameters["cursor"])
                return FakeResult()
            if "AND id <= :cursor" in sql:
                query_cursors.append(parameters["cursor"])
                return FakeResult(rows=[SimpleNamespace(
                    listing_id=unavailable.listing_id,
                    worker_id=unavailable.worker_id,
                )])
            if "FROM gpu_listings AS listing" in sql and "ORDER BY id ASC" in sql:
                query_cursors.append(None)
                return FakeResult(rows=[
                    SimpleNamespace(listing_id=item.listing_id, worker_id=item.worker_id)
                    for item in listings
                ])
            raise AssertionError("unexpected test statement")

    class FakeUnitOfWork:
        def read(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

        def write(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

    class FakeAllocationTransaction:
        def __init__(self, unit):
            self._unit = unit

        def allocate_one_listing(self, listing_id, _signer):
            allocation_listing_ids.append(listing_id)
            return self._unit.write(
                lambda _transaction: Allocated(uuid4(), uuid4(), uuid4())
            )

    monkeypatch.setattr(
        manager_composition,
        "PostgresAllocationTransaction",
        FakeAllocationTransaction,
    )

    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions = []
        resources = ManagerOwnedResources(
            owner, completions.append, 1, 1, lambda _report: None
        )
        runner = resources.create_postgres_scheduler_runner(
            unit_of_work=FakeUnitOfWork(),
            signer_readiness=_signer_readiness(resources, {ready.worker_id}),
            max_listings=3,
            initial_scan_immediately=True,
            scan_interval_seconds=2,
            is_transient_failure=lambda _error: False,
        )
        stop = asyncio.Event()
        heartbeat_count = 0

        def heartbeat() -> None:
            nonlocal heartbeat_count
            heartbeat_count += 1
            if heartbeat_count == 2:
                stop.set()

        async def wait_for_interval(_stop, _seconds):
            return False

        context = SimpleNamespace(
            group=ManagerGroup.SCHEDULING_ALLOCATION,
            stop_event=stop,
            claims_allowed=True,
            heartbeat=heartbeat,
            report_transient=lambda _error: None,
            report_recovered=lambda: None,
        )
        try:
            await runner(context)
            await asyncio.sleep(0)
            assert heartbeat_count == 2
            assert query_cursors == [None, later_unavailable.listing_id, later_unavailable.listing_id]
            assert allocation_listing_ids == [ready.listing_id]
            assert len(completions) == 7  # Two scans, four proof reads, one allocate/write.
            assert all(completion.outcome.succeeded for completion in completions)
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()

    asyncio.run(scenario())


def test_scheduler_security_hold_alerts_and_continues_unrelated_listing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    listings = [ListingLocator(uuid4(), uuid4()) for _ in range(2)]
    blocked_listing, independent_listing = listings
    allocation_results = [
        Blocked("WORKER_SECURITY_HOLD"),
        Allocated(uuid4(), uuid4(), uuid4()),
    ]
    allocated_listings = []

    class FakeResult:
        def all(self):
            return [
                SimpleNamespace(listing_id=item.listing_id, worker_id=item.worker_id)
                for item in listings
            ]

    class FakeTransaction:
        def execute(self, statement, _parameters=None):
            if "FROM gpu_listings AS listing" in str(statement):
                return FakeResult()
            raise AssertionError("unexpected test statement")

    class FakeUnitOfWork:
        def read(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

        def write(self, operation, *, report):
            try:
                return operation(FakeTransaction())
            finally:
                _report_clean(report)

    class FakeAllocationTransaction:
        def __init__(self, unit):
            self._unit = unit

        def allocate_one_listing(self, listing_id, _signer):
            allocated_listings.append(listing_id)
            result = allocation_results.pop(0)
            return self._unit.write(lambda _transaction: result)

    monkeypatch.setattr(
        manager_composition, "PostgresAllocationTransaction", FakeAllocationTransaction
    )

    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        resources = ManagerOwnedResources(
            owner, lambda _completion: None, 1, 1, lambda _report: None
        )
        runner = resources.create_postgres_scheduler_runner(
            unit_of_work=FakeUnitOfWork(),
            signer_readiness=_signer_readiness(
                resources, {blocked_listing.worker_id, independent_listing.worker_id}
            ),
            max_listings=2,
            initial_scan_immediately=True,
            scan_interval_seconds=2,
            is_transient_failure=lambda _error: False,
        )
        stop = asyncio.Event()
        heartbeat_count = 0

        def heartbeat() -> None:
            nonlocal heartbeat_count
            heartbeat_count += 1
            stop.set()

        context = SimpleNamespace(
            group=ManagerGroup.SCHEDULING_ALLOCATION,
            stop_event=stop,
            claims_allowed=True,
            heartbeat=heartbeat,
            report_transient=lambda _error: None,
            report_recovered=lambda: None,
        )
        try:
            with caplog.at_level(logging.WARNING):
                await runner(context)
                await asyncio.sleep(0)
            assert allocated_listings == [
                blocked_listing.listing_id,
                independent_listing.listing_id,
            ]
            assert heartbeat_count == 1
            assert caplog.messages.count("manager_scheduler_worker_security_hold") == 1
            assert str(blocked_listing.worker_id) not in caplog.text
            assert str(blocked_listing.listing_id) not in caplog.text
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()

    asyncio.run(scenario())


def test_simulator_outbox_factory_builds_real_provider_and_transport_on_shared_owner() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        resources = ManagerOwnedResources(
            owner,
            lambda _completion: None,
            1,
            1,
            lambda _report: None,
        )
        unit = PostgresUnitOfWork(
            lambda: pytest.fail("the stopped test runner must not open a Session"),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=100,
            statement_timeout_ms=100,
        )
        config = ManagerPhase2Config(
            dispatch_token="A" * 43,
            database_url=(
                "postgresql+psycopg://gpm_manager_app:test@localhost/marketplace"
            ),
        )
        runner = resources.create_simulator_outbox_runner(
            unit_of_work=unit,
            owner="manager-test-owner",
            lease=timedelta(seconds=30),
            scan_limit=1,
            scan_budget_seconds=1,
            base_url="http://simulator:8080",
            config=config,
            max_request_bytes=4096,
            max_response_bytes=256,
            consume=lambda _result: None,
        )
        stop = asyncio.Event()
        stop.set()
        context = SimpleNamespace(
            group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
            stop_event=stop,
            claims_allowed=False,
            heartbeat=lambda: None,
        )
        try:
            await runner(context)
            assert resources._admission is owner
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()

    asyncio.run(scenario())


def test_scheduler_observation_rejects_missing_cleanup_before_business_progress():
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    from gpu_marketplace.manager.resource_admission import ManagerResourceOwnershipError
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        adapter = SchedulerResourceAdapter(owner, lambda _: None)
        with pytest.raises(ManagerResourceOwnershipError):
            await adapter.observe(adapter.submit(lambda _report: 'allocation'))
        owner.close_admission()
        await owner.wait_for_workers_idle()
        for executor in owner.executors:
            await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_observation_retains_failed_outcome_delivery():
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        def fail(_completion):
            raise RuntimeError('observer failure')
        adapter = SchedulerResourceAdapter(owner, fail)
        with pytest.raises(ManagerResourceOutcomeDeliveryError):
            await adapter.observe(adapter.submit(_with_clean_report(lambda: 'allocation')))
        assert not owner.snapshot().outcome_delivery_complete
        owner.close_admission()
        await owner.wait_for_workers_idle()
        for executor in owner.executors:
            await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_observation_does_not_confuse_other_active_worker_with_cleanup_failure():
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    from gpu_marketplace.manager.resource_admission import ManagerResourceVector
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        entered, release = threading.Event(), threading.Event()
        def other(_report):
            entered.set()
            assert release.wait(3)
            _report_clean(_report)
            return None
        other_handle = owner.submit_db(ManagerResourceLane.OUTBOX, ManagerResourceVector(1, 1, 1), other, on_outcome=lambda _: None)
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
            adapter = SchedulerResourceAdapter(owner, lambda _: None)
            assert await adapter.observe(adapter.submit(_with_clean_report(lambda: 'ready'))) == 'ready'
            assert not owner.snapshot().worker_idle
        finally:
            release.set()
            await other_handle.wait()
            owner.close_admission()
            await owner.wait_for_workers_idle()
            for executor in owner.executors:
                await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_cancelled_wait_keeps_late_unknown_commit_owned():
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        entered, release = threading.Event(), threading.Event()
        delivered = []
        unknown = CommitOutcomeUnknown(uuid4(), uuid4(), uuid4(), uuid4())
        def allocate(report):
            entered.set()
            assert release.wait(3)
            _report_clean(report)
            return unknown
        adapter = SchedulerResourceAdapter(owner, delivered.append)
        task = asyncio.create_task(adapter.observe(adapter.submit(allocate)))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not owner.snapshot().worker_idle
            release.set()
            await asyncio.wait_for(owner.wait_for_workers_idle(), 2)
            assert len(delivered) == 1
            assert delivered[0].outcome.value is unknown
        finally:
            release.set()
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors:
                await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_owned_allocation_reconciles_after_caller_cancellation(monkeypatch):
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        adapter = SchedulerResourceAdapter(owner, lambda _: None)
        unknown = CommitOutcomeUnknown(uuid4(), uuid4(), uuid4(), uuid4())
        entered, release = threading.Event(), threading.Event()
        def allocate(report):
            entered.set()
            assert release.wait(3)
            _report_clean(report)
            return unknown
        reconciled = []
        def reconcile(unit, *, expected):
            reconciled.append(expected)
            return adapter.submit(_with_clean_report(lambda: AllocationCommitted(expected[1], expected[2], expected[3], 'RUNNING', 'ACTIVE')))
        monkeypatch.setattr(adapter, 'submit_allocation_reconciliation', reconcile)
        task = asyncio.create_task(
            adapter.resolve_allocation(lambda: adapter.submit(allocate), object())
        )
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError): await task
            release.set()
            await adapter.drain()
            assert reconciled == [(unknown.listing_id, unknown.job_id, unknown.attempt_id, unknown.event_id)]
        finally:
            release.set()
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors: await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_unresolved_allocation_prevents_owner_drain(monkeypatch):
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
    from gpu_marketplace.repositories.allocation_reconciliation import AllocationUnknown
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        adapter = SchedulerResourceAdapter(owner, lambda _: None)
        unknown = CommitOutcomeUnknown(uuid4(), uuid4(), uuid4(), uuid4())
        monkeypatch.setattr(adapter, 'submit_allocation_reconciliation', lambda unit, *, expected: adapter.submit(_with_clean_report(lambda: AllocationUnknown())))
        try:
            with pytest.raises(RuntimeError, match='unresolved'):
                await adapter.resolve_allocation(
                    lambda: adapter.submit(_with_clean_report(lambda: unknown)), object()
                )
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as error:
                await adapter.drain()
            assert (str(unknown.job_id), str(unknown.attempt_id)) in error.value.unresolved_owner_identities
            assert (str(unknown.listing_id), str(unknown.event_id)) in error.value.unresolved_owner_identities
        finally:
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors: await executor.shutdown()
    asyncio.run(scenario())


def test_scheduler_owner_drain_survives_repeated_cancellation(monkeypatch):
    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    async def scenario():
        owner = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        adapter = SchedulerResourceAdapter(owner, lambda _: None)
        entered, release = threading.Event(), threading.Event()
        unknown = CommitOutcomeUnknown(uuid4(), uuid4(), uuid4(), uuid4())
        reconciled = []
        def reconcile(unit, *, expected):
            reconciled.append(expected)
            return adapter.submit(_with_clean_report(lambda: AllocationCommitted(expected[1], expected[2], expected[3], 'RUNNING', 'ACTIVE')))
        monkeypatch.setattr(adapter, 'submit_allocation_reconciliation', reconcile)
        def allocate(report):
            entered.set()
            assert release.wait(3)
            _report_clean(report)
            return unknown
        waiter = asyncio.create_task(
            adapter.resolve_allocation(lambda: adapter.submit(allocate), object())
        )
        drain = None
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError): await waiter
            drain = asyncio.create_task(adapter.drain())
            await asyncio.sleep(0)
            drain.cancel()
            await asyncio.sleep(0)
            drain.cancel()
            await asyncio.sleep(0)
            assert not drain.done()
            release.set()
            with pytest.raises(asyncio.CancelledError): await drain
            await adapter.drain()
            assert reconciled == [(unknown.listing_id, unknown.job_id, unknown.attempt_id, unknown.event_id)]
        finally:
            release.set()
            if drain is not None:
                await asyncio.gather(drain, return_exceptions=True)
            owner.close_admission()
            await owner.drain()
            for executor in owner.executors: await executor.shutdown()
    asyncio.run(scenario())


@pytest.mark.parametrize('reconcile_available', [True, False])
def test_native_late_allocation_keeps_ownership_until_reconciliation(native_world, reconcile_available):
    """Native ownership slice, not default startup or full runtime acceptance."""
    from pathlib import Path
    from uuid import UUID
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import event, text
    from sqlalchemy.orm import Session, sessionmaker
    from gpu_marketplace.common.rollout_readiness import ProbeBudgets
    from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
    from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation
    from test_schema_constraints import add_user, add_worker, add_listing, add_job
    world = World()
    with native_world.owner.begin() as connection:
        client = add_user(connection, 'CLIENT')
        _, worker_id = add_worker(connection)
        listing_id = add_listing(connection, worker_id)
        job_id = add_job(connection, client, listing_id, worker_id)
        connection.execute(text('INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:key, :worker, :raw)'), {'key': world.key_id, 'worker': worker_id, 'raw': world.public})
    committed, release = threading.Event(), threading.Event()
    allocation_writes = []
    class LostAllocationReply(Session):
        def commit(self):
            super().commit()
            if self.info.pop('allocation', False):
                committed.set()
                if not release.wait(10):
                    raise RuntimeError('native test did not release allocation worker')
                raise RuntimeError('COMMIT acknowledgement lost')
    @event.listens_for(LostAllocationReply, 'do_orm_execute')
    def observe(state):
        sql = str(state.statement)
        if 'INSERT INTO allocations' in sql:
            allocation_writes.append(True)
            state.session.info['allocation'] = True
        if not reconcile_available and 'LEFT JOIN execution_outbox' in sql:
            raise RuntimeError('reconciliation read unavailable')
    async def scenario():
        admission = _admission(_budget(), BoundedExecutor(max_workers=2, max_pending=1), BoundedExecutor(max_workers=1, max_pending=0))
        completions = []
        async def empty_external_owner():
            return None
        probe = PostgresPhase2ReadinessOperation(native_world.manager,
            ScriptDirectory.from_config(Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))),
            ProbeBudgets(connect_timeout_seconds=1, pool_timeout_seconds=1, statement_timeout_ms=5000, lock_timeout_ms=500))
        # No runner is mounted: exercise the canonical accepted-work owner and
        # its startup-failure cleanup seam without pretending startup is ready.
        composition = AdmissionManagerComposition(admission=admission, runner_factories={},
            phase2_readiness_operation=probe, outcome_owner_drain=empty_external_owner,
            on_outcome=completions.append, candidate_observation_seconds=5, deadline_observation_seconds=5)
        sessions = sessionmaker(bind=native_world.manager, class_=LostAllocationReply)
        unit = PostgresUnitOfWork(sessions, identity=MANAGER_IDENTITY, lock_timeout_ms=500, statement_timeout_ms=5000)
        signer = composition.resources.create_postgres_signer_readiness_provider(sessions=sessions,
            transport=world.signer, lock_timeout_ms=500, statement_timeout_ms=5000,
            proof_ttl_seconds=7, nonce_lifetime_seconds=3, http_timeout_seconds=2,
            max_response_bytes=1024, retry_spacing_seconds=1)
        adapter = composition.resources.scheduler
        waiter = cleanup = None
        try:
            proof = await signer.for_worker(UUID(worker_id))
            waiter = asyncio.create_task(
                adapter.resolve_allocation(
                    lambda: adapter.submit_allocation_transaction(
                        unit, listing_id=UUID(listing_id), signer=proof
                    ),
                    unit,
                )
            )
            assert await asyncio.wait_for(asyncio.to_thread(committed.wait, 5), 6)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            snapshot = admission.snapshot()
            assert not snapshot.worker_idle and not snapshot.db_ownership_complete
            cleanup = asyncio.create_task(composition.resource_lifecycle.cleanup_before_start())
            await asyncio.sleep(0)
            assert not cleanup.done()
            assert not composition.resource_lifecycle.engine_disposal_is_safe()
            release.set()
            if reconcile_available:
                await asyncio.wait_for(cleanup, 5)
                assert composition.resource_lifecycle.engine_disposal_is_safe()
            else:
                with pytest.raises(ManagerResourceOutcomeDeliveryError) as caught:
                    await asyncio.wait_for(cleanup, 5)
                assert not composition.resource_lifecycle.engine_disposal_is_safe()
                assert composition.resource_lifecycle.shutdown_status()['outcome_delivery_complete'] is False
            unknowns = [item.outcome.value for item in completions if type(item.outcome.value) is CommitOutcomeUnknown]
            assert len(unknowns) == 1
            unknown = unknowns[0]
            assert (unknown.listing_id, unknown.job_id) == (UUID(listing_id), UUID(job_id))
            if reconcile_available:
                assert any(type(item.outcome.value) is AllocationCommitted for item in completions)
            else:
                assert (str(unknown.job_id), str(unknown.attempt_id)) in caught.value.unresolved_owner_identities
                assert (str(unknown.listing_id), str(unknown.event_id)) in caught.value.unresolved_owner_identities
            assert admission.snapshot().worker_idle and admission.snapshot().db_ownership_complete
            assert native_world.manager.pool.checkedout() == 0
        finally:
            release.set()
            for task in (waiter, cleanup):
                if task is not None:
                    await asyncio.gather(task, return_exceptions=True)
            admission.close_admission()
            await admission.wait_for_workers_idle()
            for executor in admission.executors:
                await executor.shutdown()
    asyncio.run(scenario())
    assert len(allocation_writes) == 1
    with native_world.owner.connect() as connection:
        assert connection.execute(text('SELECT status FROM jobs WHERE id=:job'), {'job': job_id}).scalar_one() == 'RUNNING'
        assert connection.execute(text('SELECT state FROM allocations WHERE job_id=:job'), {'job': job_id}).scalar_one() == 'ACTIVE'
        for table in ('allocations', 'execution_attempts', 'execution_outbox'):
            assert connection.execute(text(f'SELECT count(*) FROM {table}')).scalar_one() == 1
