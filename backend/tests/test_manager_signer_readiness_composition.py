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
    ManagerResourceCapacityError,
    ManagerResourceLane,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceVector,
    ManagerResourceOwnershipError,
)
from gpu_marketplace.manager.executor_lifecycle import SupervisorExecutorLifecycle
from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerSupervisor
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
from test_active_worker_keys_postgres import manager, native, owner, worker  # noqa: F401

CLEAN = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)
UNRESOLVED = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())


def _owner(
    *, general_workers: int = 3, general_pending: int = 0
) -> ManagerResourceAdmission:
    general = BoundedExecutor(
        max_workers=general_workers, max_pending=general_pending
    )
    candidate = BoundedExecutor(max_workers=1, max_pending=0)
    deadline = BoundedExecutor(max_workers=1, max_pending=0)
    return ManagerResourceAdmission(
        _budget(
            capacity=ManagerResourceVector(
                general_workers + general_pending + 2, 5, 5
            )
        ),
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
        loop = asyncio.get_running_loop()

        def observe_http(**kwargs):
            snapshot_captured = threading.Event()

            def capture_snapshot() -> None:
                used_during_http.append(owner.snapshot().used)
                snapshot_captured.set()

            loop.call_soon_threadsafe(capture_snapshot)
            assert snapshot_captured.wait(2)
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
            assert type(result) is SignerReadiness, result
            assert result.worker_id == world.worker_id
            assert world.events == ["session_open", "session_close", "http"]
            assert len(reports) == 1 and callable(reports[0])
            assert len(completions) == 1
            assert snapshot.accepted_operations == 2
            assert snapshot.worker_idle
            assert snapshot.db_ownership_complete
            assert snapshot.registry_complete
            assert snapshot.outcome_delivery_complete
            assert snapshot.used == ManagerResourceVector(0, 0, 0)
            assert used_during_outcome == [ManagerResourceVector(0, 0, 1)]
            assert used_during_http == [ManagerResourceVector(1, 0, 1)]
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
        completions = []
        resources = ManagerOwnedResources(
            admission,
            completions.append,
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
            # One report-bound DB read, then one DB-free proof operation.
            assert snapshot.accepted_operations == 2
            assert snapshot.completed_operations == 2
            # Proof completion is observed locally, not delivered a second
            # time to the Manager business-outcome owner.
            assert len(completions) == 1
            assert completions[0].operation.resources.database_connections == 1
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


def test_slow_signer_http_runs_off_loop_and_outbox_cycle_progresses() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        _publish(world)
        entered_http, release_http = threading.Event(), threading.Event()
        original_send = world.signer.post_signer_proof

        def slow_send(**kwargs):
            entered_http.set()
            release_http.wait(3)
            return original_send(**kwargs)

        world.signer.post_signer_proof = slow_send
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        loop_progress = asyncio.Event()
        loop = asyncio.get_running_loop()
        pulse_task = asyncio.create_task(
            asyncio.wait_for(loop_progress.wait(), timeout=0.2)
        )

        def watchdog() -> None:
            if entered_http.wait(3):
                release_http.wait(1)
                release_http.set()

        def pulse_after_http_starts() -> None:
            if entered_http.wait(3):
                loop.call_soon_threadsafe(
                    loop.call_later, 0.02, loop_progress.set
                )

        watchdog_thread = threading.Thread(target=watchdog, daemon=True)
        pulse_thread = threading.Thread(target=pulse_after_http_starts, daemon=True)
        watchdog_thread.start()
        pulse_thread.start()
        proof_task = None
        try:
            await asyncio.sleep(0)
            # Arm the loop deadline before the proof operation can start. The
            # worker thread schedules its pulse only after entering HTTP.
            proof_task = asyncio.create_task(adapter.for_worker(world.worker_id))
            await pulse_task
            assert entered_http.is_set()
            during_http = owner.snapshot()
            assert during_http.used == ManagerResourceVector(1, 0, 1)
            assert during_http.db_ownership_complete

            outbox = owner.submit_non_db(
                ManagerResourceLane.OUTBOX,
                ManagerResourceVector(1, 0, 1),
                lambda: "outbox-progress",
                on_outcome=lambda _completion: None,
            )
            assert await asyncio.wait_for(outbox.wait(), timeout=0.2) == (
                "outbox-progress"
            )

            release_http.set()
            result = await proof_task
            assert type(result) is SignerReadiness
            assert world.events == ["session_open", "session_close", "http"]
        finally:
            release_http.set()
            if proof_task is not None and not proof_task.done():
                await proof_task
            await asyncio.to_thread(watchdog_thread.join, 3)
            await asyncio.to_thread(pulse_thread.join, 3)
            await _close(owner)

    asyncio.run(scenario())


def test_signer_proof_executor_saturation_is_bounded_and_keeps_db_idle() -> None:
    async def scenario() -> None:
        owner = _owner(general_workers=2)
        world = World()
        _publish(world)
        entered_http, release_http = threading.Event(), threading.Event()
        send = world.signer.post_signer_proof

        def slow_send(**kwargs):
            entered_http.set()
            release_http.wait(3)
            return send(**kwargs)

        world.signer.post_signer_proof = slow_send
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        first = asyncio.create_task(adapter.for_worker(world.worker_id))
        try:
            assert await asyncio.wait_for(
                asyncio.to_thread(entered_http.wait, 2), 2
            )
            snapshot = owner.snapshot()
            assert snapshot.used == ManagerResourceVector(1, 0, 1)
            assert snapshot.db_ownership_complete

            accepted_before_rejection = snapshot.accepted_operations
            with pytest.raises(ManagerResourceCapacityError) as saturated:
                owner.submit_non_db(
                    ManagerResourceLane.SCHEDULER,
                    ManagerResourceVector(1, 0, 1),
                    lambda: pytest.fail("saturated HTTP work must not be accepted"),
                    on_outcome=lambda _completion: None,
                )
            assert saturated.value.lane is ManagerResourceLane.SCHEDULER
            assert owner.snapshot().accepted_operations == accepted_before_rejection

            with pytest.raises(ManagerResourceCapacityError):
                await adapter.for_worker(uuid4())

            assert owner.snapshot().accepted_operations == accepted_before_rejection
            assert world.events == ["session_open", "session_close"]
            release_http.set()
            assert type(await first) is SignerReadiness
            assert world.events == ["session_open", "session_close", "http"]
        finally:
            release_http.set()
            if not first.done():
                await first
            await _close(owner)

    asyncio.run(scenario())


def test_proof_expiring_while_queued_sends_no_http() -> None:
    async def scenario() -> None:
        owner = _owner(general_workers=2, general_pending=1)
        world = World()
        _publish(world)
        scheduler_entered, outbox_entered = threading.Event(), threading.Event()
        release_blockers = threading.Event()
        blocker_handles = []

        def block(entered: threading.Event) -> str:
            entered.set()
            release_blockers.wait(3)
            return "released"

        def fill_shared_workers(completion) -> None:
            if completion.operation.resources.database_connections != 1:
                return
            blocker_handles.extend(
                (
                    owner.submit_non_db(
                        ManagerResourceLane.SCHEDULER,
                        ManagerResourceVector(1, 0, 1),
                        block,
                        scheduler_entered,
                        on_outcome=lambda _item: None,
                    ),
                    owner.submit_non_db(
                        ManagerResourceLane.OUTBOX,
                        ManagerResourceVector(1, 0, 1),
                        block,
                        outbox_entered,
                        on_outcome=lambda _item: None,
                    ),
                )
            )

        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), fill_shared_workers
        )
        task = asyncio.create_task(adapter.for_worker(world.worker_id))
        try:
            assert await asyncio.wait_for(
                asyncio.to_thread(scheduler_entered.wait, 2), 2
            )
            assert await asyncio.wait_for(
                asyncio.to_thread(outbox_entered.wait, 2), 2
            )
            deadline = asyncio.get_running_loop().time() + 2
            while not blocker_handles or owner.executors[0].snapshot().pending != 1:
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError("signer proof did not enter bounded pending queue")
                await asyncio.sleep(0.005)

            assert owner.snapshot().used == ManagerResourceVector(3, 0, 3)
            world.clock.elapsed = 7.001
            release_blockers.set()
            result = await asyncio.wait_for(task, timeout=2)
            assert type(result) is SignerNotReady
            assert result.reason is SignerNotReadyReason.PROOF_EXPIRED
            assert world.events == ["session_open", "session_close"]
            for handle in blocker_handles:
                assert await handle.wait() == "released"
        finally:
            release_blockers.set()
            if not task.done():
                await task
            await _close(owner)


def test_supervisor_drain_waits_for_cancelled_signer_http_worker() -> None:
    async def scenario() -> None:
        owner = _owner()
        world = World()
        _publish(world)
        entered_http, release_http = threading.Event(), threading.Event()
        original_send = world.signer.post_signer_proof

        def slow_send(**kwargs):
            entered_http.set()
            release_http.wait(3)
            return original_send(**kwargs)

        world.signer.post_signer_proof = slow_send
        adapter = ManagerSignerReadinessResourceAdapter(
            owner, world.verifier(), lambda _completion: None
        )
        caller_cancelled = asyncio.Event()

        async def scheduler(context) -> None:
            proof_task = asyncio.create_task(adapter.for_worker(world.worker_id))
            assert await asyncio.wait_for(asyncio.to_thread(entered_http.wait, 2), 2)
            await context.stop_event.wait()
            proof_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await proof_task
            caller_cancelled.set()

        async def passive(context) -> None:
            await context.stop_event.wait()

        supervisor = ManagerSupervisor(
            runners={
                group: scheduler
                if group is ManagerGroup.SCHEDULING_ALLOCATION
                else passive
                for group in ManagerGroup
            }
        )
        lifecycle = SupervisorExecutorLifecycle(
            supervisor, resource_admission=owner
        )
        lifecycle_task = asyncio.create_task(lifecycle.run())

        def release_stalled_test_transport() -> None:
            if entered_http.wait(3):
                release_http.wait(0.75)
                release_http.set()

        watchdog = threading.Thread(
            target=release_stalled_test_transport, daemon=True
        )
        watchdog.start()
        try:
            deadline = asyncio.get_running_loop().time() + 2
            while not entered_http.is_set():
                if asyncio.get_running_loop().time() >= deadline:
                    raise AssertionError("HTTP proof was not accepted")
                await asyncio.sleep(0.005)

            lifecycle.request_stop()
            await asyncio.wait_for(caller_cancelled.wait(), timeout=2)
            await asyncio.sleep(0)
            assert not lifecycle_task.done()
            snapshot = owner.snapshot()
            assert snapshot.worker_idle is False
            assert snapshot.db_ownership_complete
            assert snapshot.outcome_delivery_complete is False
            assert snapshot.used == ManagerResourceVector(1, 0, 1)

            release_http.set()
            await asyncio.wait_for(lifecycle_task, timeout=2)
            closed = owner.snapshot()
            assert closed.worker_idle
            assert closed.db_ownership_complete
            assert closed.outcome_delivery_complete
            assert closed.registry_complete
            assert all(executor.snapshot().in_flight == 0 for executor in owner.executors)
        finally:
            release_http.set()
            if not lifecycle_task.done():
                lifecycle.request_stop()
                await lifecycle_task
            await asyncio.to_thread(watchdog.join, 3)

    asyncio.run(scenario())


def test_real_signer_http_transport_cancellation_retains_worker_without_db_slot():
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    async def scenario():
        owner = _owner()
        world = World()
        _publish(world)
        entered, release = threading.Event(), threading.Event()
        async def response(_request):
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.005)
            return httpx.Response(503)
        config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
        world.signer = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
            transport=httpx.MockTransport(response), isolated_test_only=True)
        adapter = ManagerSignerReadinessResourceAdapter(owner, world.verifier(), lambda _: None)
        task = asyncio.create_task(adapter.for_worker(world.worker_id))
        try:
            assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            snapshot = owner.snapshot()
            assert not snapshot.worker_idle
            assert snapshot.db_ownership_complete
            assert snapshot.used == ManagerResourceVector(1, 0, 1)
            release.set()
            await asyncio.wait_for(owner.wait_for_workers_idle(), 2)
        finally:
            release.set()
            await _close(owner)
    asyncio.run(scenario())


def test_real_signer_http_never_runs_after_unresolved_key_cleanup():
    import httpx
    from gpu_marketplace.manager.config import ManagerPhase2Config
    from gpu_marketplace.manager.signer_http import SignerProofHttpTransport
    async def scenario():
        owner = _owner()
        world = World()
        _publish(world, disposition=CleanupDisposition.UNRESOLVED)
        calls = []
        config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
        world.signer = SignerProofHttpTransport(base_url='http://simulator:8080', config=config,
            transport=httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(200)), isolated_test_only=True)
        adapter = ManagerSignerReadinessResourceAdapter(owner, world.verifier(), lambda _: None)
        with pytest.raises(ManagerResourceOwnershipError):
            await adapter.for_worker(world.worker_id)
        assert calls == []
        assert not owner.snapshot().db_ownership_complete
        owner.close_admission()
        await owner.wait_for_workers_idle()
        for executor in owner.executors:
            await executor.shutdown()
    asyncio.run(scenario())


def test_real_dns_cancellation_saturation_and_drain_keep_canonical_ownership(monkeypatch):
    from gpu_marketplace.manager import signer_http
    from gpu_marketplace.manager.config import ManagerPhase2Config
    processes = []
    entered = threading.Event()
    spawn = asyncio.create_subprocess_exec
    async def record(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append(process)
        entered.set()
        return process
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', record)
    monkeypatch.setattr(signer_http, '_DNS_LOOKUP', "import time; time.sleep(10)")
    async def scenario():
        owner = _owner(general_workers=2)
        world = World()
        _publish(world)
        config = ManagerPhase2Config(dispatch_token='A' * 43, database_url='postgresql+psycopg://gpm_manager_app:password@localhost/test')
        world.signer = signer_http.SignerProofHttpTransport(base_url='http://signer.invalid:8080', config=config)
        adapter = ManagerSignerReadinessResourceAdapter(owner, world.verifier(http_timeout_seconds=0.4), lambda _: None)
        task = asyncio.create_task(adapter.for_worker(world.worker_id))
        try:
            async with asyncio.timeout(2):
                while not entered.is_set():
                    await asyncio.sleep(0.001)
            assert owner.snapshot().used == ManagerResourceVector(1, 0, 1)
            with pytest.raises(ManagerResourceCapacityError):
                await adapter.for_worker(uuid4())
            def unrelated(report):
                report(CLEAN)
                return 'outbox-progress'
            handle = owner.submit_db(ManagerResourceLane.OUTBOX, ManagerResourceVector(1, 1, 1), unrelated, on_outcome=lambda _: None)
            assert await handle.wait() == 'outbox-progress'
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not owner.snapshot().worker_idle
            assert owner.snapshot().db_ownership_complete
            await asyncio.wait_for(_close(owner), 2)
            snapshot = owner.snapshot()
            assert snapshot.worker_idle and snapshot.outcome_delivery_complete and snapshot.registry_complete
            assert len(processes) == 1 and processes[0].returncode is not None
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await _close(owner)
    asyncio.run(scenario())
