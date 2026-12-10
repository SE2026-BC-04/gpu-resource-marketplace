from __future__ import annotations

import asyncio
from uuid import UUID

import pytest

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.jobs.purge_ports import (
    PurgeOutcome,
    PurgeRefusal,
    PurgeState,
    PurgeStatus,
)
from gpu_marketplace.manager.job_purge_runtime import (
    JobPurgeCandidateBatch,
    ManagedJobPurgeOperations,
    ManagerJobPurgeOwner,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceOutcomeDeliveryError,
)


def _id(value: int) -> UUID:
    return UUID(int=value)


def test_candidate_batch_preserves_inspected_cursor_across_wrap() -> None:
    batch = JobPurgeCandidateBatch(
        job_ids=(_id(8), _id(9), _id(1), _id(2)),
        starting_cursor=_id(7),
    )

    assert batch.cursor_after(0) == _id(7)
    assert batch.cursor_after(2) == _id(9)
    assert batch.cursor_after(4) == _id(2)
    with pytest.raises(ValueError):
        batch.cursor_after(5)


@pytest.mark.parametrize(
    "job_ids",
    [(_id(3), _id(2)), (_id(3), _id(3)), (_id(1), _id(8))],
)
def test_candidate_batch_rejects_non_keyset_or_duplicate_rows(job_ids) -> None:
    with pytest.raises(ValueError):
        JobPurgeCandidateBatch(job_ids=job_ids, starting_cursor=_id(5))


class _Operations:
    def __init__(self, *, batches, purge_results, reconcile_results=()) -> None:
        self.batches = list(batches)
        self.purge_results = list(purge_results)
        self.reconcile_results = list(reconcile_results)
        self.discover_calls = []
        self.purge_calls = []
        self.reconcile_calls = []

    async def discover(self, *, cursor, max_jobs):
        self.discover_calls.append((cursor, max_jobs))
        return self.batches.pop(0)

    async def purge(self, job_id):
        self.purge_calls.append(job_id)
        return self.purge_results.pop(0)

    async def reconcile(self, job_id):
        self.reconcile_calls.append(job_id)
        return self.reconcile_results.pop(0)


def test_bounded_cycle_advances_past_known_refusal_without_repeating() -> None:
    async def scenario() -> None:
        operations = _Operations(
            batches=[JobPurgeCandidateBatch((_id(1), _id(2), _id(3)), None)],
            purge_results=[
                PurgeOutcome.refused(PurgeRefusal.SECURITY_HELD),
                PurgeOutcome.busy(),
            ],
        )
        owner = ManagerJobPurgeOwner(
            operations, max_scan=3, max_per_cycle=2, owner_capacity=1
        )

        await owner.run_once()

        assert operations.discover_calls == [(None, 3)]
        assert operations.purge_calls == [_id(1), _id(2)]
        assert operations.reconcile_calls == []
        assert owner.cursor == _id(2)
        await owner.drain()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("state", "fails"),
    [(PurgeState.ABSENT, False), (PurgeState.PRESENT, False), (PurgeState.UNKNOWN, True)],
)
def test_unknown_commit_is_read_only_reconciled_and_never_blindly_retried(state, fails) -> None:
    async def scenario() -> None:
        operations = _Operations(
            batches=[JobPurgeCandidateBatch((_id(4),), None)],
            purge_results=[PurgeOutcome.outcome_unknown()],
            reconcile_results=[state],
        )
        owner = ManagerJobPurgeOwner(
            operations, max_scan=1, max_per_cycle=1, owner_capacity=1
        )

        if fails:
            with pytest.raises(ManagerResourceOutcomeDeliveryError):
                await owner.run_once()
        else:
            await owner.run_once()

        assert operations.purge_calls == [_id(4)]
        assert operations.reconcile_calls == [_id(4)]
        if fails:
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await owner.drain()
            assert raised.value.unresolved_owner_identities == (("job-purge", str(_id(4))),)
        else:
            await owner.drain()

    asyncio.run(scenario())


def test_cancelled_cycle_joins_unknown_commit_reconciliation_before_owner_drain() -> None:
    async def scenario() -> None:
        reconciliation_started = asyncio.Event()
        finish_reconciliation = asyncio.Event()

        class Operations(_Operations):
            async def reconcile(self, job_id):
                self.reconcile_calls.append(job_id)
                reconciliation_started.set()
                await finish_reconciliation.wait()
                return PurgeState.ABSENT

        operations = Operations(
            batches=[JobPurgeCandidateBatch((_id(7),), None)],
            purge_results=[PurgeOutcome.outcome_unknown()],
        )
        owner = ManagerJobPurgeOwner(
            operations, max_scan=1, max_per_cycle=1, owner_capacity=1
        )
        cycle = asyncio.create_task(owner.run_once())
        await reconciliation_started.wait()
        cycle.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cycle

        drain = asyncio.create_task(owner.drain())
        await asyncio.sleep(0)
        assert not drain.done()
        finish_reconciliation.set()
        await drain
        assert operations.reconcile_calls == [_id(7)]

    asyncio.run(scenario())


def test_unknown_reconciliation_result_type_fails_owner_drain() -> None:
    async def scenario() -> None:
        operations = _Operations(
            batches=[JobPurgeCandidateBatch((_id(9),), None)],
            purge_results=[PurgeOutcome.outcome_unknown()],
            reconcile_results=[object()],
        )
        owner = ManagerJobPurgeOwner(
            operations, max_scan=1, max_per_cycle=1, owner_capacity=1
        )

        with pytest.raises(TypeError):
            await owner.run_once()
        with pytest.raises(ManagerResourceOutcomeDeliveryError):
            await owner.drain()

    asyncio.run(scenario())


def test_operations_use_only_canonical_submit_db_with_fresh_reports(monkeypatch):
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.composition import ManagerOwnedResources
    from gpu_marketplace.manager.resource_admission import ManagerResourceLane
    from test_manager_resource_admission import _admission, _budget

    def clean(report):
        report(UowCleanupReport(
            CleanupDisposition.CLEAN,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        ))

    reports = []
    completions = []

    class Discovery:
        def discover_due_jobs(self, *, cursor, max_jobs, report):
            reports.append(report)
            clean(report)
            return JobPurgeCandidateBatch((_id(21),), cursor)

    class Provider:
        def purge(self, job_id, *, report=None):
            reports.append(report)
            clean(report)
            return PurgeOutcome.outcome_unknown()

        def reconcile(self, job_id, *, report=None):
            reports.append(report)
            clean(report)
            return PurgeState.ABSENT

    async def scenario():
        admission = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        resources = ManagerOwnedResources(
            admission, completions.append, 1, 1,
            lambda report: clean(report),
        )
        monkeypatch.setattr(
            admission, "submit",
            lambda *_args, **_kwargs: pytest.fail("purge bypassed submit_db"),
        )
        operations = ManagedJobPurgeOperations(
            scheduler=resources.scheduler, discovery=Discovery(), provider=Provider()
        )
        owner = ManagerJobPurgeOwner(
            operations, max_scan=1, max_per_cycle=1, owner_capacity=1
        )
        try:
            await owner.run_once()
            await owner.drain()
            snapshot = admission.snapshot()
            assert [item.operation.lane for item in completions] == [
                ManagerResourceLane.SCHEDULER,
                ManagerResourceLane.SCHEDULER,
                ManagerResourceLane.SCHEDULER,
            ]
            assert len(reports) == 3 and all(callable(item) for item in reports)
            assert snapshot.db_ownership_complete is True
            assert snapshot.outcome_delivery_complete is True
            assert snapshot.registry_complete is True
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                await executor.shutdown()

    asyncio.run(scenario())


def test_concrete_factory_uses_one_manager_owner_and_rejects_duplicate_owner():
    from gpu_marketplace.manager.bounded_executor import BoundedExecutor
    from gpu_marketplace.manager.composition import ManagerOwnedResources
    from gpu_marketplace.repositories.job_purge import PostgresJobPurge
    from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
    from test_manager_resource_admission import _admission, _budget

    async def scenario():
        admission = _admission(
            _budget(), BoundedExecutor(max_workers=2, max_pending=1),
            BoundedExecutor(max_workers=1, max_pending=0),
        )
        resources = ManagerOwnedResources(
            admission, lambda _completion: None, 1, 1, lambda _report: None
        )
        sessions = lambda: None
        unit = PostgresUnitOfWork(
            sessions, identity=MANAGER_IDENTITY,
            lock_timeout_ms=10, statement_timeout_ms=100,
        )
        provider = PostgresJobPurge(
            sessions, lock_timeout_ms=10, statement_timeout_ms=100,
        )
        owner = resources.create_postgres_job_purge_owner(
            manager_unit_of_work=unit, purge_provider=provider,
            max_scan=4, max_per_cycle=2,
        )
        try:
            assert owner.admission is admission
            assert resources.job_purge_owner is owner
            with pytest.raises(RuntimeError, match="already constructed"):
                resources.create_postgres_job_purge_owner(
                    manager_unit_of_work=unit, purge_provider=provider,
                    max_scan=4, max_per_cycle=2,
                )
        finally:
            admission.close_admission()
            await admission.drain()
            for executor in admission.executors:
                await executor.shutdown()

    asyncio.run(scenario())
