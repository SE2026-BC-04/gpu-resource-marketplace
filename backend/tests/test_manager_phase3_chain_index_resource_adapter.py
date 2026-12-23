from __future__ import annotations

import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock, Thread
from types import SimpleNamespace

import pytest

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import ManagerCompositionError, ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    PHASE2_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceAdmissionClosedError,
    ManagerResourceBudget,
    ManagerResourceVector,
    ManagerResourceOutcomeDeliveryError,
    ManagerResourceOwnershipError,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import (
    INDEXER_IDENTITY,
    MANAGER_IDENTITY,
    CommitUnknown,
    Committed,
    PostgresUnitOfWork,
)
from gpu_marketplace.chain_index.ports import Checkpoint, QuarantineResult


STREAM = DeploymentKey(31337, b"\x22" * 20, b"\xdd" * 32)
DB_RESOURCES = ManagerResourceVector(1, 1, 1)
CLEAN_REPORT = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)
UNRESOLVED_REPORT = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())


def _indexer_consumer_supports_awaitable_store() -> bool:
    from gpu_marketplace.chain_index.indexer import BoundedEscrowIndexer

    return callable(getattr(BoundedEscrowIndexer, "_store_call", None))


def _indexer_runner_inputs(unit: PostgresUnitOfWork) -> dict[str, object]:
    from gpu_marketplace.chain_index.indexer import IndexerConfig, event_topics_from_cabi
    from gpu_marketplace.common.a_rpc_readonly import RpcMethod, RpcPolicy

    async def wait(_stop_event: asyncio.Event) -> bool:
        return False

    return {
        "unit_of_work": unit,
        "rpc_endpoint": "http://127.0.0.1:1/",
        "rpc_policy": RpcPolicy(
            connect_timeout_seconds=1,
            read_timeout_seconds=1,
            write_timeout_seconds=1,
            pool_timeout_seconds=1,
            operation_timeout_seconds=2,
            max_attempts=1,
            max_in_flight=1,
            max_response_bytes=4096,
            max_request_bytes=4096,
            retry_delay_seconds=0,
        ),
        "indexer_config": IndexerConfig(
            stream=STREAM,
            deploy_block=0,
            finality_depth=1,
            max_block_span=2,
            max_logs_per_range=2,
            max_batches_per_cycle=1,
            event_topics=event_topics_from_cabi(),
            block_by_number_method=RpcMethod.BLOCK_BY_NUMBER,
        ),
        "resource_vector": DB_RESOURCES,
        "max_attempts_per_cycle": 1,
        "wait_before_retry": wait,
        "wait_after_cycle": wait,
    }


def _owned_resources(on_outcome, *, include_phase3: bool = True):
    lanes = ALL_MANAGER_RESOURCE_LANES if include_phase3 else PHASE2_MANAGER_RESOURCE_LANES
    reservations = {lane: DB_RESOURCES for lane in lanes}
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0)
        for lane in lanes
    }
    admission = ManagerResourceAdmission(
        ManagerResourceBudget(
            capacity=ManagerResourceVector(
                len(reservations), len(reservations), len(reservations)
            ),
            reservations=reservations,
        ),
        lane_executors=executors,
    )
    owner = ManagerOwnedResources(
        admission,
        on_outcome,
        1,
        1,
        phase2_readiness_operation=lambda _report_sink: None,
    )
    return owner, admission, executors


def _indexer_unit() -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        lambda: None,
        identity=INDEXER_IDENTITY,
        lock_timeout_ms=1000,
        statement_timeout_ms=1000,
    )


async def _shutdown(admission, executors) -> None:
    snapshot = await admission.drain()
    assert snapshot.worker_idle
    for executor in dict.fromkeys(executors.values()):
        await executor.shutdown()


async def _run_each_chain_index_call_uses_one_fresh_report_bound_db_operation() -> None:
    completions = []
    reports = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def read(_work, *, report=None):
        assert report is not None
        reports.append(report)
        report(CLEAN_REPORT)
        return None

    def write(_work, *, report=None):
        assert report is not None
        reports.append(report)
        report(CLEAN_REPORT)
        return Committed(QuarantineResult.QUARANTINED)

    unit.read = read
    unit.write = write
    try:
        store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
        )

        assert await store.read_checkpoint(STREAM) is None
        await admission.wait_for_idle()
        assert admission.snapshot().used.database_connections == 0

        assert await store.quarantine(STREAM, 1, "TEST_REORG") is QuarantineResult.QUARANTINED
        await admission.wait_for_idle()
        assert admission.snapshot().used.database_connections == 0
        assert await admission.wait_for_db_ownership_resolution()
        assert await admission.wait_for_outcome_delivery()
        assert await admission.wait_for_registry_settlement()

        assert len(reports) == 2
        assert reports[0] is not reports[1]
        assert len(completions) == 2
        assert all(item.operation.lane is Phase3ResourceLane.INDEXER for item in completions)
        assert all(item.operation.owner_identity is not None for item in completions)
    finally:
        await _shutdown(admission, executors)


def test_each_chain_index_call_uses_one_fresh_report_bound_db_operation() -> None:
    asyncio.run(_run_each_chain_index_call_uses_one_fresh_report_bound_db_operation())


async def _run_shared_indexer_db_lock_serializes_until_cancelled_work_is_observed() -> None:
    completions = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()
    submission_lock = asyncio.Lock()
    first_entered = Event()
    release_first = Event()
    second_entered = Event()
    state_lock = Lock()
    call_count = 0
    active_calls = 0
    maximum_active_calls = 0

    def read(_work, *, report=None):
        nonlocal call_count, active_calls, maximum_active_calls
        assert report is not None
        with state_lock:
            call_count += 1
            call_number = call_count
            active_calls += 1
            maximum_active_calls = max(maximum_active_calls, active_calls)
        if call_number == 1:
            first_entered.set()
            assert release_first.wait(3)
        else:
            second_entered.set()
        report(CLEAN_REPORT)
        with state_lock:
            active_calls -= 1

    unit.read = read
    first_task = None
    second_task = None
    try:
        first_store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
            _submission_lock=submission_lock,
        )
        second_store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
            _submission_lock=submission_lock,
        )

        first_task = asyncio.create_task(first_store.read_checkpoint(STREAM))
        assert await asyncio.wait_for(asyncio.to_thread(first_entered.wait, 2), timeout=3)
        second_task = asyncio.create_task(second_store.read_checkpoint(STREAM))
        await asyncio.sleep(0.02)
        assert call_count == 1

        first_task.cancel()
        await asyncio.sleep(0.02)
        assert not first_task.done()
        assert not second_entered.is_set()

        release_first.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first_task, timeout=2)
        assert await asyncio.wait_for(asyncio.to_thread(second_entered.wait, 2), timeout=3)
        assert await asyncio.wait_for(second_task, timeout=2) is None
        await admission.wait_for_idle()
        assert maximum_active_calls == 1
        assert admission.snapshot().used.database_connections == 0
        assert admission.snapshot().db_ownership_complete
        assert admission.snapshot().outcome_delivery_complete
        assert len(completions) == 2
    finally:
        release_first.set()
        pending = [task for task in (first_task, second_task) if task and not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await _shutdown(admission, executors)


def test_shared_indexer_db_lock_serializes_until_cancelled_work_is_observed() -> None:
    asyncio.run(_run_shared_indexer_db_lock_serializes_until_cancelled_work_is_observed())


async def _run_unknown_commit_is_preserved_for_a_separate_readback() -> None:
    completions = []
    reports = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def unknown_write(_work, *, report=None):
        assert report is not None
        reports.append(report)
        report(CLEAN_REPORT)
        return CommitUnknown(sqlstate="08006", intended=QuarantineResult.QUARANTINED)

    def read(_work, *, report=None):
        assert report is not None
        reports.append(report)
        report(CLEAN_REPORT)
        return None

    unit.write = unknown_write
    unit.read = read
    try:
        store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
        )

        with pytest.raises(CommitOutcomeUnknown):
            await store.quarantine(STREAM, 1, "TEST_REORG")
        await admission.wait_for_idle()
        first_operation = completions[-1].operation.operation_id
        assert isinstance(completions[-1].outcome.error, CommitOutcomeUnknown)
        assert admission.snapshot().used.database_connections == 0

        assert await store.read_checkpoint(STREAM) is None
        await admission.wait_for_idle()
        assert completions[-1].operation.operation_id != first_operation
        assert reports[0] is not reports[1]
        assert await admission.wait_for_db_ownership_resolution()
        assert await admission.wait_for_outcome_delivery()
        assert await admission.wait_for_registry_settlement()
    finally:
        await _shutdown(admission, executors)


def test_unknown_commit_readback_is_a_separate_managed_operation() -> None:
    asyncio.run(_run_unknown_commit_is_preserved_for_a_separate_readback())


async def _run_unresolved_cleanup_retains_indexer_ownership_and_closes_db_admission() -> None:
    completions = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def unresolved_read(_work, *, report=None):
        assert report is not None
        report(UNRESOLVED_REPORT)
        return None

    unit.read = unresolved_read
    try:
        store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
        )

        with pytest.raises(ManagerResourceOwnershipError):
            await store.read_checkpoint(STREAM)
        snapshot = await admission.wait_for_workers_idle()
        assert snapshot.db_admissions_closed
        assert not snapshot.db_ownership_complete
        assert snapshot.used.database_connections == 1
        assert len(snapshot.unresolved_db_ownership) == 1
        with pytest.raises(ManagerResourceAdmissionClosedError):
            await store.read_checkpoint(STREAM)
    finally:
        await _shutdown(admission, executors)


def test_unresolved_cleanup_retains_indexer_ownership_and_closes_db_admission() -> None:
    asyncio.run(_run_unresolved_cleanup_retains_indexer_ownership_and_closes_db_admission())


async def _run_cancelled_indexer_waiter_retains_accepted_worker_and_cleanup_ownership() -> None:
    completions = []
    entered, release = Event(), Event()
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def slow_read(_work, *, report=None):
        assert report is not None
        entered.set()
        if not release.wait(timeout=3):
            raise AssertionError("test did not release the accepted indexer UoW")
        report(CLEAN_REPORT)
        return None

    unit.read = slow_read
    try:
        store = owner.create_postgres_chain_index_store(
            unit_of_work=unit,
            stream=STREAM,
            resource_vector=DB_RESOURCES,
        )
        waiter = asyncio.create_task(store.read_checkpoint(STREAM))
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        accepted_count = admission.snapshot().accepted_operations
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        pending = admission.snapshot()
        assert not pending.worker_idle
        assert pending.used.database_connections == 1
        assert pending.accepted_operations == accepted_count == 1
        assert completions == []

        release.set()
        settled = await admission.wait_for_workers_idle()
        assert settled.worker_idle
        assert settled.used.database_connections == 0
        assert await admission.wait_for_db_ownership_resolution()
        assert await admission.wait_for_outcome_delivery()
        assert await admission.wait_for_registry_settlement()
        assert len(completions) == 1
        assert completions[0].outcome.succeeded
        assert completions[0].operation.lane is Phase3ResourceLane.INDEXER
    finally:
        release.set()
        await _shutdown(admission, executors)


def test_cancelled_indexer_waiter_retains_worker_and_cleanup_ownership() -> None:
    asyncio.run(_run_cancelled_indexer_waiter_retains_accepted_worker_and_cleanup_ownership())


async def _run_cancelled_indexer_cycle_drains_accepted_db_operation_before_shutdown() -> None:
    completions = []
    entered, release = Event(), Event()
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def slow_read(_work, *, report=None):
        assert report is not None
        entered.set()
        if not release.wait(timeout=3):
            raise AssertionError("test did not release the accepted indexer UoW")
        report(CLEAN_REPORT)
        return Checkpoint(STREAM, 0, b"\x11" * 32, 1, None)

    unit.read = slow_read
    _ReadOnlyRpcHandler.requests = []
    _ReadOnlyRpcHandler.database_operation_active = Event()
    _ReadOnlyRpcHandler.database_operation_overlap = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadOnlyRpcHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def wait(_stop_event: asyncio.Event) -> bool:
        return False

    try:
        runner_inputs = _indexer_runner_inputs(unit)
        runner_inputs["rpc_endpoint"] = f"http://127.0.0.1:{server.server_port}/"
        runner_inputs["wait_before_retry"] = wait
        runner_inputs["wait_after_cycle"] = wait
        runner = owner.create_postgres_escrow_indexer_runner(**runner_inputs)
        context = SimpleNamespace(
            group=Phase3ManagerGroup.INDEXER,
            stop_event=asyncio.Event(),
            claims_allowed=True,
            heartbeat=lambda: None,
            report_transient=lambda _error: pytest.fail("cancellation is not a dependency failure"),
            report_recovered=lambda: None,
        )

        cycle = asyncio.create_task(runner(context))
        assert await asyncio.wait_for(asyncio.to_thread(entered.wait, 2), 3)
        assert [item["method"] for item in _ReadOnlyRpcHandler.requests] == [
            "eth_chainId",
            "eth_getBlockByNumber",
        ]

        cycle.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cycle
        pending = admission.snapshot()
        assert not pending.worker_idle
        assert not pending.db_ownership_complete
        assert pending.used.database_connections == 1
        assert pending.accepted_operations == 1
        assert completions == []

        admission.close_admission()
        with pytest.raises(ManagerResourceAdmissionClosedError):
            await owner.create_postgres_chain_index_store(
                unit_of_work=unit,
                stream=STREAM,
                resource_vector=DB_RESOURCES,
            ).read_checkpoint(STREAM)

        release.set()
        settled = await admission.drain()
        assert settled.worker_idle
        assert settled.db_ownership_complete
        assert settled.outcome_delivery_complete
        assert settled.registry_complete
        assert settled.used.database_connections == 0
        assert len(completions) == 1
        assert completions[0].outcome.succeeded
        assert [item["method"] for item in _ReadOnlyRpcHandler.requests] == [
            "eth_chainId",
            "eth_getBlockByNumber",
        ]
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await _shutdown(admission, executors)
        _ReadOnlyRpcHandler.database_operation_active = None


@pytest.mark.skipif(
    not _indexer_consumer_supports_awaitable_store(),
    reason="Manager indexer runner requires the awaitable consumer from #268",
)
def test_cancelled_indexer_cycle_drains_accepted_db_operation_before_shutdown() -> None:
    asyncio.run(_run_cancelled_indexer_cycle_drains_accepted_db_operation_before_shutdown())


async def _run_chain_index_factory_rejects_non_indexer_identity() -> None:
    owner, admission, executors = _owned_resources(lambda _completion: None)
    unit = PostgresUnitOfWork(
        lambda: None,
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=1000,
        statement_timeout_ms=1000,
    )
    try:
        with pytest.raises(ValueError, match="gpm_indexer_app"):
            owner.create_postgres_chain_index_store(
                unit_of_work=unit,
                stream=STREAM,
                resource_vector=DB_RESOURCES,
            )
        assert admission.snapshot().used.database_connections == 0
    finally:
        await _shutdown(admission, executors)


def test_chain_index_factory_rejects_non_indexer_identity() -> None:
    asyncio.run(_run_chain_index_factory_rejects_non_indexer_identity())


async def _run_chain_index_store_rejects_unbound_stream_without_admission() -> None:
    completions = []
    owner, admission, executors = _owned_resources(completions.append)
    try:
        store = owner.create_postgres_chain_index_store(
            unit_of_work=_indexer_unit(),
            stream=STREAM,
            resource_vector=DB_RESOURCES,
        )
        other_stream = DeploymentKey(31337, b"\x23" * 20, b"\xde" * 32)
        with pytest.raises(ValueError, match="bound to one deployment stream"):
            await store.read_checkpoint(other_stream)
        assert completions == []
        assert admission.snapshot().used.database_connections == 0
    finally:
        await _shutdown(admission, executors)


def test_chain_index_store_rejects_unbound_stream_without_admission() -> None:
    asyncio.run(_run_chain_index_store_rejects_unbound_stream_without_admission())


async def _run_chain_index_factory_requires_phase3_indexer_lane() -> None:
    owner, admission, executors = _owned_resources(
        lambda _completion: None, include_phase3=False
    )
    try:
        with pytest.raises(ManagerCompositionError, match="phase3_indexer resource lane"):
            owner.create_postgres_chain_index_store(
                unit_of_work=_indexer_unit(),
                stream=STREAM,
                resource_vector=DB_RESOURCES,
            )
        assert admission.snapshot().used.database_connections == 0
    finally:
        await _shutdown(admission, executors)


def test_chain_index_factory_requires_phase3_indexer_lane() -> None:
    asyncio.run(_run_chain_index_factory_requires_phase3_indexer_lane())


class _ReadOnlyRpcHandler(BaseHTTPRequestHandler):
    requests: list[dict[str, object]] = []
    database_operation_active: Event | None = None
    database_operation_overlap: list[bool] = []

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        size = int(self.headers["content-length"])
        request = json.loads(self.rfile.read(size))
        type(self).requests.append(request)
        assert type(self).database_operation_active is not None
        type(self).database_operation_overlap.append(
            type(self).database_operation_active.is_set()
        )
        if request["method"] == "eth_chainId":
            result: object = "0x7a69"
        elif request["method"] == "eth_getBlockByNumber":
            requested = request["params"][0]
            block_number = 1 if requested == "latest" else int(requested, 16)
            result = {
                "number": hex(block_number),
                "hash": "0x" + "11" * 32,
                "parentHash": "0x" + "00" * 32,
                "timestamp": "0x1",
            }
        elif request["method"] == "eth_getLogs":
            result = []
        else:
            self.send_error(400)
            return
        body = json.dumps(
            {"jsonrpc": "2.0", "id": request["id"], "result": result}
        ).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.send_header("connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return


async def _run_owned_indexer_runner_submits_each_store_call_to_canonical_admission() -> None:
    completions = []
    reports = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()
    database_operation_active = Event()

    def read(_work, *, report=None):
        assert report is not None
        reports.append(report)
        database_operation_active.set()
        try:
            report(CLEAN_REPORT)
            return Checkpoint(STREAM, 0, b"\x11" * 32, 1, None)
        finally:
            database_operation_active.clear()

    unit.read = read
    _ReadOnlyRpcHandler.requests = []
    _ReadOnlyRpcHandler.database_operation_active = database_operation_active
    _ReadOnlyRpcHandler.database_operation_overlap = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadOnlyRpcHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def wait_before_retry(_stop_event: asyncio.Event) -> bool:
        return False

    async def wait_after_cycle(_stop_event: asyncio.Event) -> bool:
        return True

    try:
        runner_inputs = _indexer_runner_inputs(unit)
        runner_inputs["rpc_endpoint"] = f"http://127.0.0.1:{server.server_port}/"
        runner_inputs["wait_before_retry"] = wait_before_retry
        runner_inputs["wait_after_cycle"] = wait_after_cycle
        runner = owner.create_postgres_escrow_indexer_runner(**runner_inputs)
        context = SimpleNamespace(
            group=Phase3ManagerGroup.INDEXER,
            stop_event=asyncio.Event(),
            claims_allowed=True,
            heartbeat=lambda: None,
            report_transient=lambda _error: pytest.fail("unexpected transient dependency error"),
            report_recovered=lambda: None,
        )

        await runner(context)
        snapshot = await admission.wait_for_idle()
        assert snapshot.worker_idle
        assert snapshot.used.database_connections == 0
        assert await admission.wait_for_db_ownership_resolution()
        assert await admission.wait_for_outcome_delivery()
        assert await admission.wait_for_registry_settlement()
        assert len(reports) == 1
        assert len(completions) == 1
        assert completions[0].operation.lane is Phase3ResourceLane.INDEXER
        assert completions[0].operation.owner_identity is not None
        assert [request["method"] for request in _ReadOnlyRpcHandler.requests] == [
            "eth_chainId",
            "eth_getBlockByNumber",
            "eth_getBlockByNumber",
        ]
        assert _ReadOnlyRpcHandler.database_operation_overlap == [False, False, False]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await _shutdown(admission, executors)
        _ReadOnlyRpcHandler.database_operation_active = None


@pytest.mark.skipif(
    not _indexer_consumer_supports_awaitable_store(),
    reason="end-to-end Manager indexer runner requires the awaitable consumer from #268",
)
def test_owned_indexer_runner_uses_real_bounded_rpc_and_canonical_db_admission() -> None:
    asyncio.run(_run_owned_indexer_runner_submits_each_store_call_to_canonical_admission())


async def _run_indexer_stops_before_rpc_after_unresolved_cleanup() -> None:
    completions = []
    owner, admission, executors = _owned_resources(completions.append)
    unit = _indexer_unit()

    def unresolved_read(_work, *, report=None):
        assert report is not None
        report(UNRESOLVED_REPORT)
        return None

    unit.read = unresolved_read
    _ReadOnlyRpcHandler.requests = []
    _ReadOnlyRpcHandler.database_operation_active = Event()
    _ReadOnlyRpcHandler.database_operation_overlap = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadOnlyRpcHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def wait(_stop_event: asyncio.Event) -> bool:
        return False

    try:
        runner_inputs = _indexer_runner_inputs(unit)
        runner_inputs["rpc_endpoint"] = f"http://127.0.0.1:{server.server_port}/"
        runner_inputs["wait_before_retry"] = wait
        runner_inputs["wait_after_cycle"] = wait
        runner = owner.create_postgres_escrow_indexer_runner(**runner_inputs)
        context = SimpleNamespace(
            group=Phase3ManagerGroup.INDEXER,
            stop_event=asyncio.Event(),
            claims_allowed=True,
            heartbeat=lambda: None,
            report_transient=lambda _error: pytest.fail("unresolved cleanup is not a transient dependency"),
            report_recovered=lambda: None,
        )

        with pytest.raises(ManagerResourceOwnershipError):
            await runner(context)

        assert admission.snapshot().db_admissions_closed
        assert admission.snapshot().db_ownership_complete is False
        assert len(admission.snapshot().unresolved_db_ownership) == 1
        # Only chain ID and head discovery may precede the first DB read. Once
        # that UoW reports unresolved ownership, no further RPC may run.
        assert [item["method"] for item in _ReadOnlyRpcHandler.requests] == [
            "eth_chainId",
            "eth_getBlockByNumber",
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await _shutdown(admission, executors)
        _ReadOnlyRpcHandler.database_operation_active = None


@pytest.mark.skipif(
    not _indexer_consumer_supports_awaitable_store(),
    reason="Manager indexer runner requires the awaitable consumer from #268",
)
def test_indexer_stops_before_rpc_when_cleanup_report_is_unresolved() -> None:
    asyncio.run(_run_indexer_stops_before_rpc_after_unresolved_cleanup())


async def _run_indexer_stops_before_rpc_after_outcome_delivery_failure() -> None:
    def fail_delivery(_completion) -> None:
        raise RuntimeError("delivery failed")

    owner, admission, executors = _owned_resources(fail_delivery)
    unit = _indexer_unit()

    def clean_read(_work, *, report=None):
        assert report is not None
        report(CLEAN_REPORT)
        return None

    unit.read = clean_read
    _ReadOnlyRpcHandler.requests = []
    _ReadOnlyRpcHandler.database_operation_active = Event()
    _ReadOnlyRpcHandler.database_operation_overlap = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReadOnlyRpcHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    async def wait(_stop_event: asyncio.Event) -> bool:
        return False

    try:
        runner_inputs = _indexer_runner_inputs(unit)
        runner_inputs["rpc_endpoint"] = f"http://127.0.0.1:{server.server_port}/"
        runner_inputs["wait_before_retry"] = wait
        runner_inputs["wait_after_cycle"] = wait
        runner = owner.create_postgres_escrow_indexer_runner(**runner_inputs)
        context = SimpleNamespace(
            group=Phase3ManagerGroup.INDEXER,
            stop_event=asyncio.Event(),
            claims_allowed=True,
            heartbeat=lambda: None,
            report_transient=lambda _error: pytest.fail("outcome delivery failure is not transient"),
            report_recovered=lambda: None,
        )

        with pytest.raises(ManagerResourceOutcomeDeliveryError):
            await runner(context)

        snapshot = admission.snapshot()
        assert snapshot.db_admissions_closed
        assert snapshot.db_ownership_complete
        assert snapshot.outcome_delivery_complete is False
        assert len(snapshot.unresolved_outcome_deliveries) == 1
        assert [item["method"] for item in _ReadOnlyRpcHandler.requests] == [
            "eth_chainId",
            "eth_getBlockByNumber",
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        await _shutdown(admission, executors)
        _ReadOnlyRpcHandler.database_operation_active = None


@pytest.mark.skipif(
    not _indexer_consumer_supports_awaitable_store(),
    reason="Manager indexer runner requires the awaitable consumer from #268",
)
def test_indexer_stops_before_rpc_when_outcome_delivery_fails() -> None:
    asyncio.run(_run_indexer_stops_before_rpc_after_outcome_delivery_failure())


async def _run_indexer_runner_requires_awaitable_consumer_or_fails_closed() -> None:
    owner, admission, executors = _owned_resources(lambda _completion: None)
    try:
        if _indexer_consumer_supports_awaitable_store():
            runner = owner.create_postgres_escrow_indexer_runner(
                **_indexer_runner_inputs(_indexer_unit())
            )
            assert callable(runner)
        else:
            with pytest.raises(
                ManagerCompositionError,
                match=r"awaitable A-IDX store consumer \(#268\)",
            ):
                owner.create_postgres_escrow_indexer_runner(
                    **_indexer_runner_inputs(_indexer_unit())
                )
        assert admission.snapshot().accepted_operations == 0
    finally:
        await _shutdown(admission, executors)


def test_indexer_runner_is_blocked_until_consumer_awaits_managed_store_calls() -> None:
    asyncio.run(_run_indexer_runner_requires_awaitable_consumer_or_fails_closed())


async def _run_non_retryable_json_rpc_fault_propagates_without_cycle_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gpu_marketplace.chain_index import indexer as indexer_module
    from gpu_marketplace.common.a_rpc_readonly import RpcErrorKind, RpcFailure

    fault = RpcFailure(RpcErrorKind.RPC, attempts=1, rpc_code=-32601)
    indexer_calls = []

    class FailingIndexer:
        @staticmethod
        def _store_call(*_args, **_kwargs):
            raise AssertionError("the fatal RPC case must fail before database access")

        def __init__(self, *_args) -> None:
            return None

        async def run_once(self) -> None:
            indexer_calls.append("called")
            raise fault

    monkeypatch.setattr(indexer_module, "BoundedEscrowIndexer", FailingIndexer)
    owner, admission, executors = _owned_resources(lambda _completion: None)
    transient_reports = []
    retry_waits = []

    async def wait_before_retry(_stop_event: asyncio.Event) -> bool:
        retry_waits.append("wait")
        return False

    async def wait_after_cycle(_stop_event: asyncio.Event) -> bool:
        return True

    async def scenario() -> None:
        runner_inputs = _indexer_runner_inputs(_indexer_unit())
        runner_inputs.update(
            max_attempts_per_cycle=3,
            wait_before_retry=wait_before_retry,
            wait_after_cycle=wait_after_cycle,
        )
        runner = owner.create_postgres_escrow_indexer_runner(**runner_inputs)
        context = SimpleNamespace(
            group=Phase3ManagerGroup.INDEXER,
            stop_event=asyncio.Event(),
            claims_allowed=True,
            heartbeat=lambda: None,
            report_transient=transient_reports.append,
            report_recovered=lambda: None,
        )

        with pytest.raises(RpcFailure) as raised:
            await runner(context)
        assert raised.value is fault
        assert indexer_calls == ["called"]
        assert transient_reports == []
        assert retry_waits == []

    try:
        await scenario()
    finally:
        await _shutdown(admission, executors)


def test_non_retryable_json_rpc_fault_is_fatal_not_a_cycle_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_run_non_retryable_json_rpc_fault_propagates_without_cycle_retry(monkeypatch))

def test_provider_recovery_uses_two_independent_indexer_operations() -> None:
    async def exercise() -> None:
        completions = []
        reports = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _indexer_unit()

        def write(_work, *, report=None):
            assert report is not None
            reports.append(report)
            report(CLEAN_REPORT)
            return Committed(None if len(reports) == 1 else 3)

        unit.write = write
        try:
            store = owner.create_postgres_chain_index_store(
                unit_of_work=unit, stream=STREAM, resource_vector=DB_RESOURCES,
            )
            other = DeploymentKey(31337, b"\x23" * 20, b"\xde" * 32)
            checkpoint = dict(block_number=2, block_hash=b"x" * 32, generation=1)
            with pytest.raises(ValueError):
                await store.observe(other, **checkpoint)
            with pytest.raises(ValueError):
                await store.reconcile_pending(other)
            assert not reports
            await store.observe(STREAM, **checkpoint)
            assert admission.snapshot().used.database_connections == 0
            assert await store.reconcile_pending(STREAM) == 3
            assert await admission.wait_for_registry_settlement()
            assert len(reports) == 2 and reports[0] is not reports[1]
            assert len({c.operation.operation_id for c in completions}) == 2
            assert all(c.operation.lane is Phase3ResourceLane.INDEXER for c in completions)
        finally:
            await _shutdown(admission, executors)

    asyncio.run(exercise())
