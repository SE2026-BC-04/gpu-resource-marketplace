"""F08 external recovery must never conceal a second or unrelated failure."""

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from tools import r11_manager_trace
from tools.r11_process_recovery import _R11Runtime

OUTAGE_STARTED_AT = "2026-12-17T00:00:01+00:00"


@pytest.fixture
def recovery(monkeypatch):
    runtime = object.__new__(_R11Runtime)
    state = dict(Status="exited", Pid=0, ExitCode=1, StartedAt="original",
                 FinishedAt="2026-12-17T00:00:05+00:00", OOMKilled=False)
    events = [
        dict(timestamp="2026-12-17T00:00:01.500000+00:00",
             event="r11_manager_operation_failed", manager_operation_id=9,
             instrumentation="r11_manager_trace_v2",
             manager_lane="scheduler", checkout_error="OperationalError",
             exception_type="DependencyUnavailable"),
        dict(timestamp="2026-12-17T00:00:02+00:00",
             event="bounded_executor_operation_failed", operation_id=17, future_id=17, manager_operation_id=9,
             exception_type="DependencyUnavailable"),
        dict(timestamp="2026-12-17T00:00:03+00:00",
             event="manager_group_fatal", manager_operation_id=9,
             disposition="unresolved", conflict=False, empty_evidence=True,
             ownership_lane="scheduler", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
        dict(timestamp="2026-12-17T00:00:04+00:00",
             event="manager_supervisor_failed", manager_group="scheduling_allocation",
             error_type="ManagerResourceOwnershipError"),
    ]
    starts = []

    def docker(args, **kwargs):
        assert "old" in args
        if args[1] == "inspect":
            return subprocess.CompletedProcess(args, 0, json.dumps(state), "")
        assert args[1] == "logs" and OUTAGE_STARTED_AT in args
        return subprocess.CompletedProcess(args, 0, "\n".join(map(json.dumps, events)), "")

    monkeypatch.setattr(subprocess, "run", docker)
    runtime._restart = lambda service, *, wait_timeout=120: (
        starts.append((service, wait_timeout)) or "old", "22 running"
    )
    runtime._service_started_at = lambda cid: "replacement"
    return runtime, state, events, starts


def recover(
    runtime, record, *, outage=OUTAGE_STARTED_AT, deadline=None, process="11 running"
):
    return runtime._recover_f08_manager(
        "old", process, "original", outage,
        deadline if deadline is not None else time.monotonic() + 120,
        record,
    )


def test_external_recovery_requires_fatal_exit_and_preserves_generation_evidence(recovery):
    runtime, state, events, starts = recovery
    record = {}
    recover(runtime, record)
    assert starts and starts[0][0] == "manager"
    assert record["old_exit_code"] == 1
    assert record["new_started_at"] == "replacement"
    assert record["manager_operation_id"] == 9
    assert record["manager_operation_lane"] == "scheduler"
    assert record["executor_operation_id"] == 17
    with pytest.raises(AssertionError):
        recover(runtime, record)
    assert len(starts) == 1


@pytest.mark.parametrize("change", [
    {"ExitCode": 0}, {"Pid": 11}, {"OOMKilled": True}, {"StartedAt": "other"},
    {"Status": "dead"}, {"ExitCode": 137},
])
def test_external_recovery_refuses_uncertain_exit(recovery, change):
    runtime, state, events, starts = recovery
    state.update(change)
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_leaves_running_manager_alone(recovery):
    runtime, state, events, starts = recovery
    state.update(Status="running", Pid=11, ExitCode=0)
    recover(runtime, {})
    assert not starts


def test_external_recovery_requires_observed_original_process(recovery):
    runtime, state, events, starts = recovery
    with pytest.raises(AssertionError, match="original Manager process"):
        recover(runtime, {}, process="0 exited")
    assert not starts


def test_external_recovery_refuses_unrelated_fatal(recovery):
    runtime, state, events, starts = recovery
    events[2]["error_type"] = "ValueError"
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_rejects_same_generation(recovery):
    runtime, state, events, starts = recovery
    runtime._service_started_at = lambda cid: "original"
    with pytest.raises(AssertionError, match="distinct"):
        recover(runtime, {})
    assert starts and starts[0][0] == "manager"


def test_external_recovery_requires_both_fatal_records(recovery):
    runtime, state, events, starts = recovery
    events.pop()
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_external_recovery_accepts_observed_inbox_outage(recovery):
    runtime, state, events, starts = recovery
    events[0].update(manager_lane="finalization_deadline",
                     exception_type="DependencyUnavailable")
    events[2] = {key: events[2][key] for key in ("manager_operation_id", "timestamp", "event")}
    for item in events[1:]:
        item.update(manager_group="inbox_verification_finalization_deadline",
                    error_type="DependencyUnavailable")
    recover(runtime, {})
    assert starts and starts[0][0] == "manager"


def test_external_recovery_rejects_dependency_failure_before_outage(recovery):
    runtime, state, events, starts = recovery
    events[0]["timestamp"] = "2026-12-17T00:00:00+00:00"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_failure_before_fatal_sequence(recovery):
    runtime, state, events, starts = recovery
    events[0]["timestamp"] = "2026-12-17T00:00:04+00:00"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_one_identified_dependency_operation(recovery):
    runtime, state, events, starts = recovery
    events[0]["manager_operation_id"] = None
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_requires_failure_lane_to_match_fatal_group(recovery):
    runtime, state, events, starts = recovery
    events[0]["manager_lane"] = "outbox"
    with pytest.raises(AssertionError, match="correlated post-outage"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_refuses_ambiguous_worker_failures(recovery):
    runtime, state, events, starts = recovery
    events.insert(1, dict(
        timestamp="2026-12-17T00:00:02.500000+00:00",
        event="bounded_executor_operation_failed", operation_id=18,
        exception_type="DependencyUnavailable",
    ))
    with pytest.raises(AssertionError, match="observed outage path"):
        recover(runtime, {})
    assert not starts


def test_external_recovery_does_not_restart_after_replacement_start_failure(recovery):
    runtime, state, events, starts = recovery

    def failed_restart(service, *, wait_timeout=120):
        starts.append((service, wait_timeout))
        raise subprocess.CalledProcessError(1, ["docker", "compose", "up", service])

    runtime._restart = failed_restart
    record = {}
    with pytest.raises(subprocess.CalledProcessError):
        recover(runtime, record)
    assert record["manager_operation_id"] == 9
    assert record["executor_operation_id"] == 17
    assert len(starts) == 1
    with pytest.raises(AssertionError, match="single-use"):
        recover(runtime, record)
    assert len(starts) == 1


def test_external_recovery_respects_remaining_original_deadline(recovery):
    runtime, state, events, starts = recovery
    with pytest.raises(AssertionError, match="deadline expired"):
        recover(runtime, {}, deadline=time.monotonic() - 1)
    assert not starts


def test_external_recovery_bounds_replacement_to_remaining_deadline(recovery):
    runtime, state, events, starts = recovery
    recover(runtime, {}, deadline=time.monotonic() + 10)
    assert starts[0][0] == "manager"
    assert 1 <= starts[0][1] <= 10


def test_r11_manager_trace_preserves_operation_failure_and_identity(monkeypatch, capsys):
    sink = SimpleNamespace(_operation_id=42)

    def submit_db(self, lane, resources, operation, /, *args, **kwargs):
        return operation(sink, *args, **kwargs)

    monkeypatch.setattr(r11_manager_trace, "_submit_db", submit_db)

    def fail_operation(received_sink):
        assert received_sink is sink
        raise RuntimeError("sentinel")

    with pytest.raises(RuntimeError, match="sentinel"):
        r11_manager_trace._traced_submit_db(
            object(), SimpleNamespace(value="scheduler"), object(), fail_operation
        )
    event = json.loads(capsys.readouterr().out)
    assert event["event"] == "r11_manager_operation_failed"
    assert event["instrumentation"] == "r11_manager_trace_v2"
    assert event["manager_operation_id"] == 42
    assert event["manager_lane"] == "scheduler"
    assert event["exception_type"] == "RuntimeError"
    assert event["timestamp"]


def _ownership_failure(owner_id, *, cause_operation_id: int = 2):
    from gpu_marketplace.common.uow_cleanup import CleanupDisposition
    from gpu_marketplace.manager.resource_admission import (
        ManagerResourceDbOwnershipSnapshot,
        ManagerResourceLane,
        ManagerResourceOwnershipError,
        ManagerResourceVector,
        OutstandingManagerOperation,
    )
    from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

    def item(operation_id, lane, disposition):
        operation = OutstandingManagerOperation(operation_id, lane, ManagerResourceVector(1, 1, 1))
        return ManagerResourceDbOwnershipSnapshot(operation, disposition, frozenset(), False)

    peer = item(1, ManagerResourceLane.OUTBOX, CleanupDisposition.UNRESOLVED)
    failed = item(2, ManagerResourceLane.SCHEDULER, CleanupDisposition.UNRESOLVED)
    unresolved = (peer, failed)
    try:
        raise DependencyUnavailable(sqlstate="08006")
    except DependencyUnavailable as cause:
        cause._r11_manager_id = cause_operation_id
        cause._r11_owner = owner_id
        try:
            raise ManagerResourceOwnershipError(unresolved)
        except ManagerResourceOwnershipError as error:
            return error, failed, peer


def test_trace_links_failed_operation_after_peer_finishes_post_snapshot(monkeypatch):
    owner = object()
    owner_id = id(owner)
    error, failed, peer = _ownership_failure(owner_id)
    active = {(owner_id, peer.operation.operation_id)}
    from types import SimpleNamespace

    snapshot = SimpleNamespace(
        db_admissions_closed=True,
        unresolved_db_ownership=error.unresolved_ownership,
    )
    monkeypatch.setattr(r11_manager_trace, "_active_db", active)
    monkeypatch.setattr(r11_manager_trace, "_snapshot_active_db", {})
    monkeypatch.setattr(r11_manager_trace, "_snapshot", lambda _owner: snapshot)
    assert r11_manager_trace._traced_snapshot(owner) is snapshot
    # The immutable ownership snapshot was taken while peer 1 was still running.
    # Its clean completion happens before the log formatter executes.
    active.remove((owner_id, peer.operation.operation_id))

    assert r11_manager_trace._scheduler_failure_record_detail(error) == (
        failed,
        "correlated",
    )


def test_trace_refuses_peer_missing_at_ownership_snapshot(monkeypatch):
    owner = object()
    owner_id = id(owner)
    error, _failed, _peer = _ownership_failure(owner_id)
    from types import SimpleNamespace

    snapshot = SimpleNamespace(
        db_admissions_closed=True,
        unresolved_db_ownership=error.unresolved_ownership,
    )
    monkeypatch.setattr(r11_manager_trace, "_active_db", set())
    monkeypatch.setattr(r11_manager_trace, "_snapshot_active_db", {})
    monkeypatch.setattr(r11_manager_trace, "_snapshot", lambda _owner: snapshot)
    r11_manager_trace._traced_snapshot(owner)

    assert r11_manager_trace._scheduler_failure_record_detail(error) == (
        None,
        "peer_not_active_without_cleanup_evidence",
    )


def test_trace_refuses_failure_without_matching_snapshot_operation(monkeypatch):
    owner = object()
    owner_id = id(owner)
    error, _failed, peer = _ownership_failure(owner_id, cause_operation_id=9)
    from types import SimpleNamespace

    snapshot = SimpleNamespace(
        db_admissions_closed=True,
        unresolved_db_ownership=error.unresolved_ownership,
    )
    monkeypatch.setattr(r11_manager_trace, "_active_db", {(owner_id, peer.operation.operation_id)})
    monkeypatch.setattr(r11_manager_trace, "_snapshot_active_db", {})
    monkeypatch.setattr(r11_manager_trace, "_snapshot", lambda _owner: snapshot)
    r11_manager_trace._traced_snapshot(owner)

    assert r11_manager_trace._scheduler_failure_record_detail(error) == (
        None,
        "peer_not_active_without_cleanup_evidence",
    )


@pytest.mark.parametrize("index,change", [
    (0, {"exception_type": "AssertionError"}),
    (0, {"exception_type": "ValueError"}),
    (0, {"manager_operation_id": 10}),
    (1, {"operation_id": 18}),
    (1, {"manager_operation_id": True}),
    (1, {"exception_type": "ValueError"}),
    (0, {"checkout_error": "ProgrammingError"}),
    (0, {"checkout_error": None}),
])
def test_refuse_unbound_or_unrelated_failure(recovery, index, change):
    runtime, _, events, starts = recovery
    events[index].update(change)
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


def test_exact_checkout_commands_compile():
    from tools.r11_process_recovery import _F08_ARM, _F08_RELEASE

    for payload in (_F08_ARM, _F08_RELEASE):
        compile(payload, "<r11-manager-checkout>", "exec")


@pytest.mark.parametrize("change", [
    {"disposition": None}, {"conflict": True}, {"empty_evidence": False},
    {"manager_operation_id": 17}, {"ownership_lane": "outbox"},
])
def test_scheduler_requires_one_attested_unresolved_operation(recovery, change):
    runtime, _, events, starts = recovery
    events[2].update(change)
    with pytest.raises(AssertionError):
        recover(runtime, {})
    assert not starts


@pytest.mark.parametrize("stale_root_handler", [False, True])
@pytest.mark.parametrize("peer", ["idle", "running", "missing_report", "second_failure"])
def test_trace_links_real_checkout_translation_and_independent_counters(
    monkeypatch, capsys, peer, tmp_path, recovery, stale_root_handler
):
    import asyncio
    import io
    import logging
    import threading

    from gpu_marketplace.manager.composition import SchedulerResourceAdapter
    from gpu_marketplace.manager.resource_admission import ManagerResourceOwnershipError
    from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerSupervisor

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from gpu_marketplace.manager.resource_admission import (
        ManagerResourceAdmission, ManagerResourceBudget, ManagerResourceLane as Lane,
        ManagerResourceVector,
    )
    from tools.r11_manager_trace import BoundedExecutor, JsonFormatter, uow

    trace = r11_manager_trace
    monkeypatch.setattr(trace, "_active_db", set())
    monkeypatch.setattr(trace, "_snapshot_active_db", {})
    monkeypatch.setattr(ManagerResourceAdmission, "submit_db", trace._traced_submit_db)
    monkeypatch.setattr(ManagerResourceAdmission, "snapshot", trace._traced_snapshot)
    monkeypatch.setattr(BoundedExecutor, "_complete_on_loop", trace._traced_completion)
    monkeypatch.setattr(JsonFormatter, "format", trace._trace_format)
    monkeypatch.setattr(uow, "_check_out", trace._traced_checkout)
    logger = logging.getLogger(BoundedExecutor.__module__)
    trace_stream = io.StringIO()
    handler = logging.StreamHandler(trace_stream)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    supervisor_logger = logging.getLogger(ManagerSupervisor.__module__)
    supervisor_logger.addHandler(handler)
    root_logger = logging.getLogger()
    stale_handler = None
    if stale_root_handler:
        closed_stream = io.StringIO()
        closed_stream.close()
        stale_handler = logging.StreamHandler(closed_stream)
        root_logger.addHandler(stale_handler)
    monkeypatch.setattr(ManagerSupervisor, "_record_failure", trace._traced_failure)
    monkeypatch.setattr(trace, "_arm", tmp_path / "not-armed")

    def unavailable():
        import psycopg
        raise psycopg.OperationalError("controlled checkout failure")

    engine = create_engine("postgresql+psycopg://", creator=unavailable)
    db = uow.PostgresUnitOfWork(sessionmaker(engine), identity=uow.MANAGER_IDENTITY,
                                lock_timeout_ms=100, statement_timeout_ms=100)

    async def run():
        executors = {lane: BoundedExecutor(max_workers=1, max_pending=0) for lane in Lane}
        one = ManagerResourceVector(1, 1, 1)
        owner = ManagerResourceAdmission(
            ManagerResourceBudget(ManagerResourceVector(4, 4, 4), {lane: one for lane in Lane}),
            lane_executors=executors,
        )
        entered = threading.Event()
        release = threading.Event()

        def outbox(sink):
            entered.set()
            assert release.wait(10)
            if peer == "second_failure":
                db.read(lambda _: None, report=sink)

        try:
            if peer == "idle":
                await owner.submit(Lane.OUTBOX, one, lambda: None, on_outcome=lambda _: None)
            else:
                other = owner.submit_db(Lane.OUTBOX, one, outbox, on_outcome=lambda _: None)
                assert await asyncio.to_thread(entered.wait, 5)
            scheduler = SchedulerResourceAdapter(owner, lambda _: None)
            handle = scheduler.submit(lambda sink: db.read(lambda _: None, report=sink))
            if peer != "running":
                release.set()
            if peer == "missing_report":
                await other
            elif peer == "second_failure":
                with pytest.raises(uow.DependencyUnavailable):
                    await other
            with pytest.raises(ManagerResourceOwnershipError) as caught:
                await scheduler.observe(handle)
            assert caught.value.unresolved_operation_ids == ((2,) if peer == "idle" else (1, 2))
            assert type(caught.value.__context__) is uow.DependencyUnavailable
            assert id(caught.value.unresolved_ownership) in trace._snapshot_active_db
            ManagerSupervisor()._record_failure(ManagerGroup.SCHEDULING_ALLOCATION, caught.value)
        finally:
            release.set()
            snapshot = await owner.drain()
            for executor in executors.values():
                await executor.shutdown()
        assert snapshot.db_admissions_closed
        item = snapshot.unresolved_db_ownership[-1]
        assert item.disposition.value == "unresolved" and item.operation.operation_id == 2

    try:
        asyncio.run(run())
    finally:
        supervisor_logger.removeHandler(handler)
        logger.removeHandler(handler)
        if stale_handler is not None:
            root_logger.removeHandler(stale_handler)
        engine.dispose()
    captured = capsys.readouterr()
    logs = [json.loads(line) for line in trace_stream.getvalue().splitlines()]
    fatal, = [log for log in logs if log["event"] == "manager_group_fatal"]
    if peer in {"missing_report", "second_failure"}:
        assert "manager_operation_id" not in fatal
        diagnostics = [
            json.loads(line)
            for line in captured.out.splitlines()
            if json.loads(line).get("event") == "r11_scheduler_failure_unattributed"
        ]
        diagnostic, = diagnostics
        assert diagnostic["reason"] == "peer_not_attributable"
        assert diagnostic["failed_manager_operation_id"] == 2
        assert diagnostic["peers"]
        assert len(diagnostics) == 1
        return
    assert fatal["manager_operation_id"] == 2
    assert fatal["ownership_lane"] == "scheduler"
    assert fatal["disposition"] == "unresolved"
    assert fatal["empty_evidence"] is True and fatal["conflict"] is False
    event = json.loads(captured.out)
    worker, = [log for log in logs if log["event"] == "bounded_executor_operation_failed"]
    assert event["checkout_error"] == "OperationalError"
    assert event["exception_type"] == worker["exception_type"] == "DependencyUnavailable"
    assert worker["manager_operation_id"] == event["manager_operation_id"] == 2
    assert worker["future_id"] == worker["operation_id"] == 1

    # Replay the actual trace through the candidate with the fixture's Docker clock.
    runtime, _, events, starts = recovery
    for index, emitted in enumerate((event, worker, fatal)):
        events[index] = dict(emitted, timestamp=events[index]["timestamp"])
    record = {}
    recover(runtime, record)
    assert len(starts) == record["replacement_count"] == 1
    assert (record["manager_operation_id"], record["executor_operation_id"]) == (2, 1)


def _synthetic_scheduler_ownership_error(
    owner_id,
    *,
    cause_owner_id=None,
    cause_operation_id=2,
    peer_disposition=None,
    peer_evidence=frozenset(),
    peer_conflict=False,
    duplicate_failed=False,
):
    from gpu_marketplace.common.uow_cleanup import (
        CleanupDisposition,
    )
    from gpu_marketplace.manager.resource_admission import (
        ManagerResourceDbOwnershipSnapshot,
        ManagerResourceLane,
        ManagerResourceOwnershipError,
        ManagerResourceVector,
        OutstandingManagerOperation,
    )
    from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

    def item(operation_id, lane, disposition, evidence=frozenset(), conflict=False):
        operation = OutstandingManagerOperation(
            operation_id, lane, ManagerResourceVector(1, 1, 1)
        )
        return ManagerResourceDbOwnershipSnapshot(
            operation, disposition, evidence, conflict
        )

    peer = item(
        1,
        ManagerResourceLane.OUTBOX,
        peer_disposition,
        peer_evidence,
        peer_conflict,
    )
    failed = item(
        2,
        ManagerResourceLane.SCHEDULER,
        CleanupDisposition.UNRESOLVED,
    )
    unresolved = (peer, failed, failed) if duplicate_failed else (peer, failed)
    try:
        raise DependencyUnavailable(sqlstate="08006")
    except DependencyUnavailable as cause:
        cause._r11_manager_id = cause_operation_id
        cause._r11_owner = owner_id if cause_owner_id is None else cause_owner_id
        try:
            raise ManagerResourceOwnershipError(unresolved)
        except ManagerResourceOwnershipError as error:
            return error, failed, peer


def _install_synthetic_snapshot(monkeypatch, owner, error, active):
    from types import SimpleNamespace

    trace = r11_manager_trace
    unresolved = error.unresolved_ownership
    snapshot = SimpleNamespace(
        owner_id=id(owner),
        unresolved=unresolved,
        active_operation_ids=frozenset(
            operation_id for admission_owner, operation_id in active
            if admission_owner == id(owner)
        ),
        captured_at="2026-12-21T00:00:00+00:00",
    )
    monkeypatch.setattr(trace, "_active_db", set(active))
    monkeypatch.setattr(
        trace, "_snapshot_active_db", {id(unresolved): snapshot}, raising=False
    )
    return snapshot


def test_peer_finishing_after_ownership_snapshot_stays_correlated(monkeypatch, capsys):
    owner = object()
    error, failed, peer = _synthetic_scheduler_ownership_error(id(owner))
    active_peer = (id(owner), peer.operation.operation_id)
    _install_synthetic_snapshot(monkeypatch, owner, error, {active_peer})

    # The owner snapshot froze peer 1 as active. Its clean worker completion
    # before formatting must not erase that phase-boundary evidence.
    r11_manager_trace._active_db.remove(active_peer)

    assert r11_manager_trace._scheduler_failure_record(error) is failed
    assert capsys.readouterr().out == ""


def test_scheduler_failure_diagnostic_reports_snapshot_peer_facts_once(
    monkeypatch, capsys
):
    owner = object()
    error, _, peer = _synthetic_scheduler_ownership_error(id(owner))
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    assert r11_manager_trace._scheduler_failure_record(error) is None
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    diagnostic, = [event for event in events if event["event"] == "r11_scheduler_failure_unattributed"]
    assert diagnostic["reason"] == "peer_not_attributable"
    assert diagnostic["failed_manager_operation_id"] == 2
    assert diagnostic["peers"] == [
        {
            "manager_operation_id": peer.operation.operation_id,
            "lane": "outbox",
            "active_at_snapshot": False,
            "active_at_diagnostic": False,
            "active": False,
            "disposition": None,
            "evidence": [],
            "has_evidence": False,
            "conflict": False,
        }
    ]
    assert diagnostic["snapshot_at"]
    assert diagnostic["timestamp"]
    assert set(diagnostic) == {
        "timestamp",
        "event",
        "instrumentation",
        "reason",
        "failed_manager_operation_id",
        "snapshot_at",
        "peers",
    }
    assert len(events) == 1


def test_scheduler_failure_refuses_snapshot_owner_identity_mismatch(monkeypatch, capsys):
    owner = object()
    other_owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(
        id(owner), cause_owner_id=id(other_owner)
    )
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "snapshot_owner_mismatch"
    assert diagnostic["peers"]


def test_scheduler_failure_refuses_missing_causal_identity(monkeypatch, capsys):
    owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(id(owner))
    error.__context__ = None
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "cause_not_dependency_unavailable"
    assert diagnostic["failed_manager_operation_id"] is None


def test_scheduler_failure_refuses_duplicate_failed_operation_identity(
    monkeypatch, capsys
):
    owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(
        id(owner), duplicate_failed=True
    )
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "failed_operation_not_unique"


def test_scheduler_failure_refuses_unknown_failed_operation_id(monkeypatch, capsys):
    owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(
        id(owner), cause_operation_id=9
    )
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "failed_operation_not_unique"


def test_scheduler_failure_refuses_conflicting_peer_cleanup_reports(
    monkeypatch, capsys
):
    owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(
        id(owner), peer_conflict=True
    )
    peer_active = (id(owner), 1)
    _install_synthetic_snapshot(monkeypatch, owner, error, {peer_active})

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "peer_conflicting_reports"
    assert diagnostic["peers"][0]["active_at_snapshot"] is True
    assert diagnostic["peers"][0]["conflict"] is True


def test_scheduler_failure_refuses_incomplete_settled_peer_evidence(
    monkeypatch, capsys
):
    from gpu_marketplace.common.uow_cleanup import CleanupDisposition

    owner = object()
    error, _, _ = _synthetic_scheduler_ownership_error(
        id(owner), peer_disposition=CleanupDisposition.CLEAN
    )
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is None
    diagnostic = json.loads(capsys.readouterr().out)
    assert diagnostic["reason"] == "peer_cleanup_evidence_invalid"
    assert diagnostic["peers"][0]["disposition"] == "clean"
    assert diagnostic["peers"][0]["evidence"] == []


@pytest.mark.parametrize(
    "disposition,evidence",
    [
        (
            "clean",
            {"session_closed", "checkout_ended"},
        ),
        (
            "invalidated",
            {"session_closed", "checkout_ended", "physical_discard"},
        ),
        (
            "no_ownership_acquired",
            {"no_acquisition"},
        ),
    ],
)
def test_scheduler_failure_accepts_only_exact_settled_peer_cleanup(
    monkeypatch, capsys, disposition, evidence
):
    from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence

    owner = object()
    expected_disposition = CleanupDisposition(disposition)
    expected_evidence = frozenset(CleanupEvidence(item) for item in evidence)
    error, failed, _ = _synthetic_scheduler_ownership_error(
        id(owner),
        peer_disposition=expected_disposition,
        peer_evidence=expected_evidence,
    )
    _install_synthetic_snapshot(monkeypatch, owner, error, set())

    assert r11_manager_trace._scheduler_failure_record(error) is failed
    assert capsys.readouterr().out == ""
