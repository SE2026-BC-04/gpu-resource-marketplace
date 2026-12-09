"""Isolated composition tests with synthetic UoW cleanup evidence only.

These doubles exercise the provider/adapters contract. They are not native
PostgreSQL evidence and do not replace TV2's reporter.
"""

from __future__ import annotations

import asyncio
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
from gpu_marketplace.manager.composition import (
    AdmissionManagerComposition,
    AdmissionManagerLifecycle,
    ManagerOwnedResources,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmissionClosedError,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    ManagerResourceVector,
)
from gpu_marketplace.manager.supervisor import (
    ManagerGroup,
    ManagerSupervisor,
    ManagerSupervisorError,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    FencedClaim,
    FencedUpdated,
    OutboxDelivery,
    SettlementRequest,
)
from gpu_marketplace.repositories.unit_of_work import CommitUnknown, Cleanup
from test_manager_resource_admission import _admission, _budget


def _clean_report(sink) -> None:
    sink(
        UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset(
                {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
            ),
        )
    )


async def _close_owner(owner) -> None:
    owner.close_admission()
    await owner.drain()
    for executor in owner.executors:
        if executor.snapshot().lifecycle is not ExecutorLifecycle.CLOSED:
            await executor.shutdown()


def _readiness_operation(report_sink) -> None:
    _clean_report(report_sink)


def _factory(_resources):
    async def runner(context) -> None:
        await context.stop_event.wait()

    return runner


def test_all_managed_adapters_submit_report_bound_uows_and_preserve_unknown_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions = []
        published = []

        def publish_result(sink, value):
            published.append(sink)
            _clean_report(sink)
            return value

        def readiness_operation(sink) -> None:
            publish_result(sink, None)

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: _factory for group in ManagerGroup},
            phase2_readiness_operation=readiness_operation,
            outcome_owner_drain=lambda: _noop(),
            on_outcome=completions.append,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )

        def reject_legacy_submit(*_args, **_kwargs):
            pytest.fail("a managed DB adapter used legacy admission.submit()")

        monkeypatch.setattr(owner, "submit", reject_legacy_submit)
        unknown = CommitUnknown(
            sqlstate="08007", intended="durable-state-unknown", cleanup=Cleanup.CLEAN
        )
        try:
            handle = composition.resources.scheduler.submit(
                lambda sink: publish_result(sink, unknown)
            )
            assert await handle.wait() is unknown

            claim = composition.resources.outbox.wrap_claim(
                lambda sink: publish_result(sink, "detached-claim")
            )
            assert await claim() == "detached-claim"

            settle = composition.resources.outbox.wrap_settlement(
                lambda sink, _claim, _outcome: publish_result(sink, None)
            )
            await settle("detached-claim", "delivered")

            ticket = composition.resources.finalization_outcome_owner.register(
                "test-finalization"
            )
            finalization = await composition.resources.finalization.candidate_uow(
                ticket.owner_identity,
                lambda sink: publish_result(sink, "finalized"),
            )
            assert finalization.state.value == "observed"
            completion = await composition.resources.finalization_outcome_owner.take(
                ticket
            )
            assert completion.outcome.value == "finalized"

            await composition.phase2_readiness_probe()

            snapshot = owner.snapshot()
            assert len(published) == 5
            assert len(completions) == 4
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
            assert snapshot.outcome_delivery_complete is True
            unknown_completion = next(
                item for item in completions
                if item.outcome.value is unknown
            )
            assert unknown_completion.operation.lane is ManagerResourceLane.SCHEDULER
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_fenced_outbox_factory_uses_split_reported_uows_and_canonical_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        completions = []
        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={group: _factory for group in ManagerGroup},
            phase2_readiness_operation=_readiness_operation,
            outcome_owner_drain=_noop,
            on_outcome=completions.append,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )
        delivery = OutboxDelivery(
            object(), owner="manager-test", lease=timedelta(seconds=30), scan_limit=2
        )
        now = datetime.now(timezone.utc)
        candidate = SimpleNamespace(event_id=uuid4(), attempt_id=uuid4(), cursor=11)
        claim = FencedClaim(
            event_id=candidate.event_id,
            attempt_id=candidate.attempt_id,
            owner="manager-test",
            lease_version=1,
            delivery_attempts=1,
            lease_until=now + timedelta(seconds=30),
            claimed_at=now,
            hard_deadline_at=now + timedelta(minutes=2),
            payload_json='{"workload_profile":"demo-v1"}',
        )
        batch = SimpleNamespace(
            starting_cursor=None,
            candidates=(candidate,),
            last_inspected_cursor=candidate.cursor,
            exhausted_prefix=True,
            cursor_after=lambda inspected: candidate.cursor if inspected else None,
        )
        event_order = []
        sinks = []
        claim_is_known = []
        settlement_results = []

        def locate_due(report, *, after, bound):
            assert after is None and bound == 2
            sinks.append(report)
            _clean_report(report)
            event_order.append("locate")
            return batch

        def claim_candidate(received, report):
            assert received is candidate
            sinks.append(report)
            _clean_report(report)
            claim_is_known.append(True)
            event_order.append("claim")
            return claim

        def settle(received, decision, *, report):
            assert received is claim and type(decision) is Acknowledged
            sinks.append(report)
            _clean_report(report)
            event_order.append("settle")
            return FencedUpdated(
                SettlementRequest(
                    claim.event_id,
                    claim.attempt_id,
                    claim.owner,
                    claim.lease_version,
                    decision,
                ),
                "ACKED",
            )

        delivery.locate_due = locate_due
        delivery.claim_candidate = claim_candidate
        delivery.settle = settle
        delivery.claim_one = lambda *_args, **_kwargs: pytest.fail(
            "fenced composition called transition-era claim_one"
        )

        def reject_legacy_submit(*_args, **_kwargs):
            pytest.fail("fenced Outbox operation bypassed canonical submit_db")

        monkeypatch.setattr(owner, "submit", reject_legacy_submit)

        async def dispatch(received):
            assert received is claim and claim_is_known == [True]
            event_order.append("dispatch")
            return "accepted"

        async def wait_for_interval(stop_event, interval):
            assert interval == 2.0
            stop_event.set()
            return True

        runner = composition.resources.create_fenced_outbox_runner(
            delivery=delivery,
            dispatch=dispatch,
            decide=lambda _claim, _outcome: Acknowledged(),
            consume=settlement_results.append,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1,
            wait_for_interval=wait_for_interval,
        )
        stop_event = asyncio.Event()
        heartbeats = []
        context = SimpleNamespace(
            group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
            claims_allowed=True,
            stop_event=stop_event,
            heartbeat=lambda: heartbeats.append(True),
        )

        try:
            await runner(context)
            assert event_order == ["locate", "claim", "dispatch", "settle"]
            assert len(sinks) == 3 and len({id(sink) for sink in sinks}) == 3
            assert len(completions) == 3
            assert all(
                completion.operation.lane is ManagerResourceLane.OUTBOX
                for completion in completions
            )
            assert len({completion.operation.operation_id for completion in completions}) == 3
            assert len(settlement_results) == 1
            assert type(settlement_results[0]) is FencedUpdated
            assert heartbeats == [True]
            snapshot = owner.snapshot()
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.outcome_delivery_complete is True
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_simulator_outbox_factory_uses_fenced_provider_without_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        from gpu_marketplace.manager.config import ManagerPhase2Config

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
        config = ManagerPhase2Config(
            dispatch_token="A" * 43,
            database_url="postgresql+psycopg://gpm_manager_app:test@localhost/marketplace",
        )
        captured = {}

        def fenced(**kwargs):
            captured.update(kwargs)
            return "fenced-runner"

        monkeypatch.setattr(resources, "create_fenced_outbox_runner", fenced)
        assert not hasattr(resources, "create_outbox_runner")
        try:
            result = resources.create_simulator_outbox_runner(
                unit_of_work=object(),
                owner="manager-test-owner",
                lease=timedelta(seconds=30),
                scan_limit=2,
                scan_budget_seconds=0.75,
                base_url="http://simulator:8080",
                config=config,
                max_request_bytes=4096,
                max_response_bytes=256,
                consume=lambda _result: None,
            )

            assert result == "fenced-runner"
            assert captured["max_candidates_per_cycle"] == 2
            assert captured["scan_budget_seconds"] == 0.75
            assert type(captured["delivery"]) is OutboxDelivery
            assert captured["dispatch"].__name__ == "send"
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_worker_idle_does_not_imply_db_ownership_or_registry_settled() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        async def owner_drain() -> None:
            return None

        lifecycle = AdmissionManagerLifecycle(owner, owner_drain)

        def operation(_sink):
            # Deliberately withhold synthetic evidence to model an unresolved
            # checkout; this must retain DB ownership after the worker exits.
            return "worker-finished"

        try:
            handle = owner.submit_db(
                ManagerResourceLane.SCHEDULER,
                ManagerResourceVector(1, 1, 1),
                operation,
                on_outcome=lambda _completion: None,
                owner_identity="job:attempt-unresolved",
            )
            assert await handle.wait() == "worker-finished"
            provider = owner.snapshot()
            status = lifecycle.shutdown_status()
            assert provider.worker_idle is True
            assert provider.db_ownership_complete is False
            assert provider.registry_complete is False
            assert status["workers_idle"] is True
            assert status["db_ownership_complete"] is False
            assert status["registry_settled"] is False
            assert lifecycle.engine_disposal_is_safe() is False
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_owner_drain_failure_keeps_operation_identity_and_delivery_incomplete() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        def failed_delivery(_completion) -> None:
            raise RuntimeError("synthetic outcome delivery failure")

        def operation(sink):
            _clean_report(sink)
            return "completed"

        handle = owner.submit_db(
            ManagerResourceLane.SCHEDULER,
            ManagerResourceVector(1, 1, 1),
            operation,
            on_outcome=failed_delivery,
            owner_identity=("job-42", "attempt-7"),
        )
        assert await handle.wait() == "completed"
        assert await owner.wait_for_outcome_delivery() is False
        unresolved = owner.unresolved_outcome_completions()
        assert len(unresolved) == 1
        operation_id = unresolved[0].operation.operation_id

        async def failed_owner_drain() -> None:
            raise ManagerResourceOutcomeDeliveryError(
                tuple(item.operation for item in unresolved),
                unresolved_completions=unresolved,
                unresolved_owner_identities=(("job-42", "attempt-7"),),
            )

        lifecycle = AdmissionManagerLifecycle(owner, failed_owner_drain)

        async def failing_runner(_context) -> None:
            raise RuntimeError("synthetic primary manager error")

        async def passive_runner(context) -> None:
            await context.stop_event.wait()

        runners = {
            group: (
                failing_runner
                if group is ManagerGroup.SCHEDULING_ALLOCATION
                else passive_runner
            )
            for group in ManagerGroup
        }
        try:
            with pytest.raises(ManagerSupervisorError) as raised:
                await lifecycle.run(
                    ManagerSupervisor(runners=runners, stop_event=asyncio.Event())
                )
            status = lifecycle.shutdown_status()
            assert raised.value.cause_type == "RuntimeError"
            delivery_error = raised.value.outcome_delivery_error
            assert delivery_error.unresolved_operation_ids == (operation_id,)
            assert delivery_error.unresolved_owner_identities == (
                ("job-42", "attempt-7"),
            )
            assert status["workers_idle"] is True
            assert status["outcome_delivery_complete"] is False
            assert status["outcome_owner_terminated"] is False
            assert status["registry_settled"] is False
            assert lifecycle.engine_disposal_is_safe() is False
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                for executor in owner.executors
            )
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_provider_delivery_does_not_mask_outcome_owner_drain_failure() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )

        async def failed_owner_drain() -> None:
            raise ManagerResourceOutcomeDeliveryError(
                (),
                unresolved_owner_identities=(("reconciliation-queue",),),
            )

        lifecycle = AdmissionManagerLifecycle(owner, failed_owner_drain)
        stop = asyncio.Event()
        stop.set()
        try:
            with pytest.raises(ManagerResourceOutcomeDeliveryError):
                await lifecycle.run(ManagerSupervisor(runners={}, stop_event=stop))
            provider = owner.snapshot()
            status = lifecycle.shutdown_status()
            assert provider.outcome_delivery_complete is True
            assert provider.worker_idle is True
            assert provider.db_ownership_complete is True
            assert provider.registry_complete is True
            assert status["outcome_delivery_complete"] is False
            assert status["outcome_owner_terminated"] is False
            assert status["workers_idle"] is True
            assert status["db_ownership_complete"] is True
            assert status["registry_settled"] is True
            assert lifecycle.engine_disposal_is_safe() is False
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                for executor in owner.executors
            )
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_engine_is_not_disposed_when_worker_finishes_without_cleanup_evidence(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    class Engine:
        disposed = False

        def dispose(self) -> None:
            self.disposed = True

    class SignalStub:
        SIGINT = 2
        SIGTERM = 15

        @staticmethod
        def add_signal_handler(_signum, _callback) -> None:
            return None

        @staticmethod
        def signal(_signum, _handler) -> None:
            return None

    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        engine = Engine()

        def no_cleanup_report(_sink):
            return "worker-finished"

        def factory(resources):
            async def runner(context) -> None:
                handle = resources.scheduler.submit(no_cleanup_report)
                await handle.wait()
                context.stop_event.set()
            return runner

        def passive_factory(_resources):
            async def runner(context) -> None:
                await context.stop_event.wait()
            return runner

        composition = AdmissionManagerComposition(
            admission=owner,
            runner_factories={
                group: (
                    factory
                    if group is ManagerGroup.SCHEDULING_ALLOCATION
                    else passive_factory
                )
                for group in ManagerGroup
            },
            phase2_readiness_operation=_readiness_operation,
            outcome_owner_drain=_noop,
            on_outcome=lambda _completion: None,
            candidate_observation_seconds=1,
            deadline_observation_seconds=1,
        )

        monkeypatch.setattr(
            manager_main,
            "Settings",
            lambda: SimpleNamespace(log_level="INFO", database_url="unused"),
        )
        monkeypatch.setattr(manager_main, "configure_logging", lambda _level: None)
        monkeypatch.setattr(manager_main, "create_engine", lambda _url: engine)
        monkeypatch.setattr(manager_main, "database_is_ready", lambda _engine: True)
        monkeypatch.setattr(manager_main, "signal", SignalStub())
        caplog.set_level("INFO")

        try:
            with pytest.raises(ManagerResourceOwnershipError):
                await manager_main.run(composition=composition)
            status = composition.resource_lifecycle.shutdown_status()
            assert status["workers_idle"] is True
            assert status["db_ownership_complete"] is False
            assert status["registry_settled"] is False
            assert composition.resource_lifecycle.engine_disposal_is_safe() is False
            assert engine.disposed is False
            assert "manager_runners_stopped" in caplog.text
            assert "manager_shutdown_incomplete" in caplog.text
            assert "manager_stopped" not in caplog.text
            incomplete = next(
                record for record in caplog.records
                if record.getMessage() == "manager_shutdown_incomplete"
            )
            assert incomplete.db_ownership_complete is False
            assert incomplete.workers_idle is True
            assert incomplete.registry_settled is False
            assert all(
                executor.snapshot().lifecycle is ExecutorLifecycle.CLOSED
                for executor in owner.executors
            )
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_cancellation_and_admission_close_do_not_abandon_accepted_worker() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        started = threading.Event()
        release = threading.Event()

        def operation(sink):
            started.set()
            assert release.wait(3)
            _clean_report(sink)
            return "accepted-result"

        try:
            handle = owner.submit_db(
                ManagerResourceLane.SCHEDULER,
                ManagerResourceVector(1, 1, 1),
                operation,
                on_outcome=lambda _completion: None,
            )
            waiter = asyncio.create_task(handle.wait())
            assert await asyncio.to_thread(started.wait, 3)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter

            owner.close_admission()
            with pytest.raises(ManagerResourceAdmissionClosedError):
                owner.submit_db(
                    ManagerResourceLane.SCHEDULER,
                    ManagerResourceVector(1, 1, 1),
                    lambda sink: _clean_report(sink),
                    on_outcome=lambda _completion: None,
                )
            assert owner.snapshot().worker_idle is False
            release.set()
            snapshot = await owner.drain()
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
            assert snapshot.outcome_delivery_complete is True
        finally:
            release.set()
            await _close_owner(owner)



def test_listing_discovery_runs_through_submit_db_and_forwards_operation_sink() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        listing_id, worker_id = uuid4(), uuid4()
        reports = []

        class Rows:
            def all(self):
                return [SimpleNamespace(listing_id=listing_id, worker_id=worker_id)]

        class Transaction:
            def execute(self, statement, _parameters):
                assert "FROM gpu_listings" in str(statement)
                return Rows()

        class UnitOfWork:
            def read(self, operation, *, report=None):
                reports.append(report)
                try:
                    return operation(Transaction())
                finally:
                    _clean_report(report)

        resources = ManagerOwnedResources(
            owner, lambda _completion: None, 1, 1, _readiness_operation
        )
        try:
            handle = resources.scheduler.submit_listing_discovery(
                UnitOfWork(), cursor=None, max_listings=4
            )
            batch = await handle.wait()
            snapshot = await owner.drain()

            assert len(batch.locators) == 1
            assert batch.locators[0].listing_id == listing_id
            assert batch.locators[0].worker_id == worker_id
            assert len(reports) == 1 and callable(reports[0])
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


def test_allocation_reconciliation_runs_through_submit_db_and_forwards_operation_sink() -> None:
    async def scenario() -> None:
        owner = _admission(
            _budget(),
            BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        listing_id, job_id, attempt_id, event_id = (uuid4() for _ in range(4))
        reports = []
        row = SimpleNamespace(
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
        )

        class Rows:
            def one_or_none(self):
                return row

        class Transaction:
            def execute(self, statement, _parameters):
                assert "execution_attempts" in str(statement)
                return Rows()

        class UnitOfWork:
            def read(self, operation, *, report=None):
                reports.append(report)
                try:
                    return operation(Transaction())
                finally:
                    _clean_report(report)

        resources = ManagerOwnedResources(
            owner, lambda _completion: None, 1, 1, _readiness_operation
        )
        try:
            handle = resources.scheduler.submit_allocation_reconciliation(
                UnitOfWork(), expected=(listing_id, job_id, attempt_id, event_id)
            )
            result = await handle.wait()
            snapshot = await owner.drain()

            assert result.job_id == job_id
            assert result.attempt_id == attempt_id
            assert result.event_id == event_id
            assert len(reports) == 1 and callable(reports[0])
            assert snapshot.worker_idle is True
            assert snapshot.db_ownership_complete is True
            assert snapshot.registry_complete is True
        finally:
            await _close_owner(owner)

    asyncio.run(scenario())


async def _noop() -> None:
    return None
