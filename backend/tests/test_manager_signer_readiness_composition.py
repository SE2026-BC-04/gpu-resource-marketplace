"""G1 composition tests; native DB evidence uses a synthetic proof transport."""

from __future__ import annotations

import asyncio
import threading
from uuid import uuid4

import pytest
from sqlalchemy import text

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import (
    ManagerOwnedResources,
    ManagerSignerReadinessResourceAdapter,
)
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
    ManagerResourceOwnershipError,
)
from gpu_marketplace.manager.signer_readiness import (
    ActiveWorkerKeySnapshotV1,
    SignerKeyReadOwnershipFault,
    SignerNotReady,
    SignerNotReadyReason,
    SignerReadiness,
)
from gpu_marketplace.repositories.active_worker_keys import PostgresActiveWorkerKeyReadV1
from gpu_marketplace.repositories.unit_of_work import TransactionOwnershipLost
from test_manager_resource_admission import _budget
from test_manager_signer_readiness import DB_NOW, World
from test_active_worker_keys_postgres import manager, owner, worker  # noqa: F401

CLEAN = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)
UNRESOLVED = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())


def _owner() -> ManagerResourceAdmission:
    general = BoundedExecutor(max_workers=3, max_pending=0)
    candidate = BoundedExecutor(max_workers=1, max_pending=0)
    deadline = BoundedExecutor(max_workers=1, max_pending=0)
    return ManagerResourceAdmission(
        _budget(capacity=ManagerResourceVector(5, 5, 5)),
        lane_executors={
            ManagerResourceLane.SCHEDULER: general,
            ManagerResourceLane.OUTBOX: general,
            ManagerResourceLane.FINALIZATION_CANDIDATE: candidate,
            ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
        },
    )


async def _close(owner: ManagerResourceAdmission) -> None:
    owner.close_admission()
    await owner.wait_for_workers_idle()
    await owner.wait_for_outcome_delivery()
    await owner.wait_for_db_ownership_resolution()
    await owner.wait_for_registry_settlement()
    for executor in owner.executors:
        await executor.shutdown()


def _publish(world: World, *, disposition=CleanupDisposition.CLEAN, blocking=None) -> list:
    reports: list = []
    read = world.keys.read_active_worker_keys

    def read_with_report(worker_id, *, report=None):
        reports.append(report)
        try:
            if blocking is not None:
                entered, release = blocking
                entered.set()
                release.wait(3)
            return read(worker_id)
        finally:
            if report is not None:
                report(CLEAN if disposition is CleanupDisposition.CLEAN else UNRESOLVED)

    world.keys.read_active_worker_keys = read_with_report
    return reports


def test_g1_composition_submits_db_before_proof_and_releases_resources() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        reports = _publish(world)
        completions = []
        used_during_outcome = []
        used_during_http = []
        verifier = world.verifier()
        verifier.verify = lambda *_args: pytest.fail("managed composition must not call verify()")
        send = world.signer.post_signer_proof

        def observe_http(**kwargs):
            used_during_http.append(owner.snapshot().used)
            return send(**kwargs)

        world.signer.post_signer_proof = observe_http

        def observe(completion) -> None:
            completions.append(completion)
            used_during_outcome.append(owner.snapshot().used)

        adapter = ManagerSignerReadinessResourceAdapter(
            owner, verifier, observe
        )
        try:
            result = await adapter.for_worker(world.worker_id)

            snapshot = owner.snapshot()
            assert result.worker_id == world.worker_id
            assert world.events == ["session_open", "session_close", "http"]
            assert len(reports) == 1 and callable(reports[0])
            assert len(completions) == 1
            assert snapshot.accepted_operations == 1
            assert snapshot.worker_idle
            assert snapshot.db_ownership_complete
            assert snapshot.registry_complete
            assert snapshot.outcome_delivery_complete
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert used_during_outcome == [ManagerResourceVector(0, 0, 1)]
            assert used_during_http == [ManagerResourceVector(0, 0, 0)]
        finally:
            await _close(owner)

    asyncio.run(scenario())


@pytest.mark.parametrize("publish_report", [False, True], ids=["missing", "unresolved"])
def test_cleanup_ownership_fault_never_reaches_http(publish_report: bool) -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        reports: list = []
        original = world.keys.read_active_worker_keys

        def read_with_optional_report(worker_id, *, report=None):
            reports.append(report)
            if publish_report and report is not None:
                report(UNRESOLVED)
            return original(worker_id)

        world.keys.read_active_worker_keys = read_with_optional_report
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        try:
            with pytest.raises(ManagerResourceOwnershipError):
                await adapter.for_worker(world.worker_id)

            snapshot = owner.snapshot()
            assert snapshot.worker_idle
            assert not snapshot.db_ownership_complete
            assert not snapshot.registry_complete
            assert world.events == ["session_open", "session_close"]
            assert len(reports) == 1 and callable(reports[0])
        finally:
            await _close(owner)

    asyncio.run(scenario())


def test_verifier_ownership_exception_is_not_downgraded_to_no_proof() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        world.keys.failure = TransactionOwnershipLost(None)
        reports = _publish(world)
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        try:
            with pytest.raises(SignerKeyReadOwnershipFault):
                await adapter.for_worker(world.worker_id)
            assert world.events == ["session_open", "session_close"]
            assert len(reports) == 1
        finally:
            await _close(owner)

    asyncio.run(scenario())


def test_cancelled_wait_keeps_db_worker_owned_and_never_starts_http() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        entered, release = threading.Event(), threading.Event()
        reports = _publish(world, blocking=(entered, release))
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        task = asyncio.create_task(adapter.for_worker(world.worker_id))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), timeout=2)
            assert owner.snapshot().used == ManagerResourceVector(1, 1, 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert owner.snapshot().used == ManagerResourceVector(1, 1, 1)
            release.set()
            snapshot = await owner.wait_for_workers_idle()
            assert snapshot.db_ownership_complete
            assert snapshot.registry_complete
            assert world.events == ["session_open", "session_close"]
            assert len(reports) == 1 and callable(reports[0])
        finally:
            release.set()
            await _close(owner)

    asyncio.run(scenario())


def test_expired_readiness_proof_does_not_send_http() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        _publish(world)

        def age_proof(_completion) -> None:
            world.clock.elapsed = 7.0

        adapter = ManagerSignerReadinessResourceAdapter(owner, world.verifier(), age_proof)
        try:
            result = await adapter.for_worker(world.worker_id)
            assert type(result) is SignerNotReady
            assert result.reason is SignerNotReadyReason.PROOF_EXPIRED
            assert world.events == ["session_open", "session_close"]
        finally:
            await _close(owner)

    asyncio.run(scenario())


def test_outcome_callback_failure_prevents_signer_proof() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        _publish(world)

        def fail(_completion) -> None:
            raise RuntimeError("private observer detail")

        adapter = ManagerSignerReadinessResourceAdapter(owner, world.verifier(), fail)
        try:
            with pytest.raises(ManagerResourceOutcomeDeliveryError):
                await adapter.for_worker(world.worker_id)
            snapshot = owner.snapshot()
            assert snapshot.worker_idle
            assert snapshot.db_ownership_complete
            assert not snapshot.registry_complete
            assert not snapshot.outcome_delivery_complete
            assert world.events == ["session_open", "session_close"]
        finally:
            await _close(owner)

    asyncio.run(scenario())


def test_postgres_factory_binds_real_active_key_provider_and_injected_budgets() -> None:
    async def scenario() -> None:
        owner = _owner()
        resources = ManagerOwnedResources(
            owner,
            lambda _completion: None,
            1.0,
            1.0,
            lambda report: report(CLEAN),
        )
        world = World()
        provider = resources.create_postgres_signer_readiness_provider(
            sessions=lambda: pytest.fail("factory construction must not open a Session"),
            transport=world.signer,
            lock_timeout_ms=73,
            statement_timeout_ms=181,
            proof_ttl_seconds=7.0,
            nonce_lifetime_seconds=3.0,
            http_timeout_seconds=2.0,
            max_response_bytes=1024,
            retry_spacing_seconds=11.0,
        )
        try:
            assert type(provider) is ManagerSignerReadinessResourceAdapter
            assert provider._admission is owner
            assert type(provider._verifier._keys) is PostgresActiveWorkerKeyReadV1
            assert provider._verifier._proof_ttl_seconds == 7.0
            assert provider._verifier._http_timeout == 2.0
        finally:
            await _close(owner)

    asyncio.run(scenario())


def test_scheduler_factory_rejects_foreign_or_callable_signer_provider() -> None:
    async def scenario() -> None:
        owner = _owner()
        other_owner = _owner()
        resources = ManagerOwnedResources(
            owner,
            lambda _completion: None,
            1.0,
            1.0,
            lambda report: report(CLEAN),
        )
        foreign = ManagerSignerReadinessResourceAdapter(
            other_owner, World().verifier(), lambda _completion: None
        )
        options = {
            "unit_of_work": object(),
            "max_listings": 1,
            "initial_scan_immediately": True,
            "scan_interval_seconds": 1.0,
            "is_transient_failure": lambda _error: False,
        }
        try:
            with pytest.raises(TypeError, match="canonical admission owner"):
                resources.create_postgres_scheduler_runner(
                    signer_readiness=foreign, **options
                )
            with pytest.raises(TypeError, match="canonical admission owner"):
                resources.create_postgres_scheduler_runner(
                    signer_readiness=lambda _worker_id: None, **options
                )
        finally:
            await _close(owner)
            await _close(other_owner)

    asyncio.run(scenario())


def test_native_postgres_key_read_is_operation_owned_before_signer_http(
    owner, manager
) -> None:
    """Native DB evidence with an isolated synthetic proof transport."""
    worker_id = worker(owner)
    world = World()
    with owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO worker_public_keys "
                "(key_id, worker_id, public_key_raw) VALUES (:key_id, :worker_id, :raw)"
            ),
            {"key_id": world.key_id, "worker_id": worker_id, "raw": world.public},
        )

    async def scenario() -> None:
        admission = _owner()
        resources = ManagerOwnedResources(
            admission,
            lambda _completion: None,
            1.0,
            1.0,
            lambda report: report(CLEAN),
        )
        adapter = resources.create_postgres_signer_readiness_provider(
            sessions=manager,
            transport=world.signer,
            lock_timeout_ms=500,
            statement_timeout_ms=5_000,
            proof_ttl_seconds=7.0,
            nonce_lifetime_seconds=3.0,
            http_timeout_seconds=2.0,
            max_response_bytes=1024,
            retry_spacing_seconds=11.0,
        )
        try:
            readiness = await adapter.for_worker(worker_id)
            snapshot = admission.snapshot()
            assert type(readiness) is SignerReadiness
            assert readiness.worker_id == worker_id
            assert readiness.key_id == world.key_id
            assert world.events == ["http"]
            assert snapshot.accepted_operations == 1
            assert snapshot.db_ownership_complete
            assert snapshot.registry_complete
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert manager.kw["bind"].pool.checkedout() == 0
        finally:
            await _close(admission)

    asyncio.run(scenario())


def test_an_unrelated_worker_can_finish_while_another_key_read_is_blocked() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        slow_worker, fast_worker = uuid4(), uuid4()
        world.keys.rows = (world.row(worker_id=fast_worker),)
        entered, release = threading.Event(), threading.Event()
        reports: list = []
        read = world.keys.read_active_worker_keys

        def read_workers(worker_id, *, report=None):
            reports.append(report)
            if worker_id == slow_worker:
                entered.set()
                release.wait(3)
            try:
                if worker_id == slow_worker:
                    return ActiveWorkerKeySnapshotV1(
                        DB_NOW, (world.row(worker_id=slow_worker),)
                    )
                return read(worker_id)
            finally:
                if report is not None:
                    report(CLEAN)

        world.keys.read_active_worker_keys = read_workers
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        slow = asyncio.create_task(adapter.for_worker(slow_worker))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), timeout=2)
            fast_result = await asyncio.wait_for(adapter.for_worker(fast_worker), timeout=2)
            assert fast_result.worker_id == fast_worker
            assert "http" in world.events
            slow.cancel()
            with pytest.raises(asyncio.CancelledError):
                await slow
            release.set()
            await owner.wait_for_workers_idle()
            assert reports and all(callable(report) for report in reports)
            assert world.events.count("http") == 1
        finally:
            release.set()
            await _close(owner)

    asyncio.run(scenario())
