"""Cross-path Worker-fence stress for the Manager integration (FEN-DB-14).

This composes the landed PostgreSQL providers under real Manager and provisioning logins. Each fenced path races a
set-hold and a key lifecycle writer for its Worker; all work begins from one barrier. The per-path tests remain the
authority for exact outcomes and both commit orders. This test checks that their combined lock ordering completes
without PostgreSQL deadlocks and that an unrelated Worker continues to make progress.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

import test_domain_fence_allocation_postgres as allocation
import test_domain_fence_outbox_claim_postgres as outbox_claim
import test_domain_fence_repair_postgres as repair_claim
import test_domain_fence_settlement_postgres as settlement
import test_job_purge_postgres as purge
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.key_provisioning.security_hold import SecurityHoldResult, WorkerSecurityHoldV1
from gpu_marketplace.key_provisioning.service import KeyLifecycleResult, WorkerKeyLifecycleV1
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from key_lifecycle_fakes import material
from test_key_provisioning_role_postgres import LOGIN, provisioning_login
from test_finalization_repository_support import manager_engine  # noqa: F401 - imported native fixture
from test_job_purge_postgres import purge_engine  # noqa: F401 - imported native fixture
from test_outbox_delivery_postgres import owner_engine  # noqa: F401 - imported native fixture
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - align D-19 test clock

TEST_LOCK_TIMEOUT_MS = 15_000
TEST_STATEMENT_TIMEOUT_MS = 20_000
TEST_BARRIER_TIMEOUT_SECONDS = 30
TEST_OBSERVATION_TIMEOUT_SECONDS = 30
TEST_FUTURE_TIMEOUT_SECONDS = 45
_UNEXPECTED_SQLSTATES = frozenset({"40P01", "55P03", "57014"})


def _sqlstate(error: Any) -> str | None:
    """Return only a validated SQLSTATE; never include driver messages or SQL in diagnostics."""
    pending = [error]
    visited: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in visited:
            continue
        visited.add(id(current))
        for attribute in ("sqlstate", "pgcode"):
            value = getattr(current, attribute, None)
            if (
                type(value) is str
                and len(value) == 5
                and value.isascii()
                and value.isalnum()
            ):
                return value.upper()
        for attribute in ("orig", "__cause__", "__context__"):
            pending.append(getattr(current, attribute, None))
    return None


def _worker_lock_identity(statement: str, parameters: Any, context: Any) -> str | None:
    """Read the Worker identity from SQLAlchemy's logical parameters for the actual advisory lock."""
    if "gpm:worker-key:" not in statement or "pg_advisory_xact_lock" not in statement:
        return None
    candidates: list[Mapping[str, Any]] = []
    compiled = getattr(context, "compiled_parameters", None)
    if isinstance(compiled, (list, tuple)):
        candidates.extend(item for item in compiled if isinstance(item, Mapping))
    elif isinstance(compiled, Mapping):
        candidates.append(compiled)
    if isinstance(parameters, Mapping):
        candidates.append(parameters)
    for candidate in candidates:
        for name in ("worker_id", "worker", "w"):
            value = candidate.get(name)
            if value is not None:
                return str(value)
    return None


_LOCK_RELATIONSHIP_SQL = text(
    "WITH expected AS ("
    "SELECT worker_id, pg_catalog.hashtextextended('gpm:worker-key:' || worker_id, 0) AS lock_key "
    "FROM unnest(CAST(:worker_ids AS text[])) AS input(worker_id)"
    ") SELECT expected.worker_id, "
    "(SELECT count(*) FROM pg_locks AS holder WHERE holder.locktype = 'advisory' AND holder.granted "
    "AND holder.objsubid = 1 AND holder.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND holder.classid = ((expected.lock_key >> 32) & 4294967295)::oid "
    "AND holder.objid = (expected.lock_key & 4294967295)::oid) AS holders, "
    "(SELECT count(*) FROM pg_locks AS waiter WHERE waiter.locktype = 'advisory' AND NOT waiter.granted "
    "AND waiter.objsubid = 1 AND waiter.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND waiter.classid = ((expected.lock_key >> 32) & 4294967295)::oid "
    "AND waiter.objid = (expected.lock_key & 4294967295)::oid) AS waiters, "
    "(SELECT count(DISTINCT waiter.pid) FROM pg_locks AS waiter "
    "WHERE waiter.locktype = 'advisory' AND NOT waiter.granted AND waiter.objsubid = 1 "
    "AND waiter.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND waiter.classid = ((expected.lock_key >> 32) & 4294967295)::oid "
    "AND waiter.objid = (expected.lock_key & 4294967295)::oid "
    "AND EXISTS (SELECT 1 FROM unnest(pg_catalog.pg_blocking_pids(waiter.pid)) AS blocker(pid) "
    "JOIN pg_locks AS holder ON holder.pid = blocker.pid AND holder.locktype = 'advisory' "
    "AND holder.granted AND holder.objsubid = waiter.objsubid AND holder.database = waiter.database "
    "AND holder.classid = waiter.classid AND holder.objid = waiter.objid)) AS blocked_waiters "
    "FROM expected ORDER BY expected.worker_id"
)


def _worker_lock_relationships(connection: Any, worker_ids: set[str]) -> dict[str, tuple[int, int, int]]:
    rows = connection.execute(_LOCK_RELATIONSHIP_SQL, {"worker_ids": sorted(worker_ids)}).all()
    return {
        str(row.worker_id): (int(row.holders), int(row.waiters), int(row.blocked_waiters))
        for row in rows
    }


def test_worker_lock_observer_reads_actual_provider_bind_names() -> None:
    worker = "2d42a117-d1df-483a-9ab7-744bf0a11fc0"
    statements = (
        (
            "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended("
            "'gpm:worker-key:' || CAST(:worker_id AS pg_catalog.text), 0))",
            {"worker_id": UUID(worker)},
        ),
        (
            "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended("
            "'gpm:worker-key:' || CAST(:worker AS pg_catalog.text), 0))",
            {"worker": UUID(worker)},
        ),
        (
            "SELECT pg_catalog.pg_advisory_xact_lock_shared(pg_catalog.hashtextextended("
            "'gpm:worker-key:' || CAST(:w AS pg_catalog.text), 0))",
            {"w": UUID(worker)},
        ),
    )

    for statement, compiled in statements:
        context = SimpleNamespace(compiled_parameters=[compiled])
        assert _worker_lock_identity(statement, (), context) == worker

    # Some SQLAlchemy/driver combinations retain the original mapping in the event args.
    assert _worker_lock_identity(statements[0][0], {"worker_id": worker}, None) == worker


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (DependencyUnavailable(sqlstate="40P01"), "40P01"),
        (SimpleNamespace(orig=SimpleNamespace(pgcode="55P03")), "55P03"),
        (RuntimeError("wrapped"), None),
    ],
)
def test_cross_path_sqlstate_extraction_covers_typed_and_dbapi_errors(error: Any, expected: str | None) -> None:
    if expected is None:
        assert _sqlstate(error) is None
    else:
        assert _sqlstate(error) == expected


@dataclass(frozen=True)
class _Path:
    name: str
    worker_id: UUID
    run: Callable[[], Any]
    accepts: Callable[[Any], bool]
    attempt_id: UUID | None = None
    cleanup_reports: Callable[[], list[UowCleanupReport]] | None = None


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def _active_key(owner: Engine, worker_id: UUID) -> UUID | None:
    with owner.connect() as connection:
        return connection.execute(
            text(
                "SELECT key_id FROM worker_public_keys "
                "WHERE worker_id = :worker AND retired_at IS NULL ORDER BY key_id LIMIT 1"
            ),
            {"worker": worker_id},
        ).scalar_one_or_none()


def _allocation_outcome_accepted(result: Any) -> bool:
    if type(result) is allocation.Allocated:
        return True
    if type(result) is allocation.Blocked:
        return result.reason in {"SIGNER_NOT_READY", "WORKER_SECURITY_HOLD"}
    return type(result) is allocation.Noop and result.reason == "LOCK_BUSY"


def _outbox_claim_outcome_accepted(result: Any, *, skipped_reasons: set[Any]) -> bool:
    return type(result) is outbox_claim.FencedClaim or (
        type(result) is outbox_claim.ClaimSkipped and result.reason in skipped_reasons
    )


def _paths(owner: Engine, manager: Engine, purge_engine: Engine) -> list[_Path]:
    paths: list[_Path] = []

    queued, proof = allocation.seeded(owner)
    paths.append(
        _Path(
            "allocation",
            UUID(queued.worker_id),
            lambda: allocation.allocate(
                manager, queued.listing_id, proof,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ),
            _allocation_outcome_accepted,
        )
    )

    for name in ("open_intent", "finalize_one", "deadline_fallback", "settle_terminal_pending"):
        arranged = settlement.arrange(
            owner, manager, name,
            lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
            statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
        )
        paths.append(
            _Path(
                name,
                UUID(arranged.job.worker_id),
                lambda arranged=arranged: arranged.call(manager),
                lambda result, arranged=arranged: (
                    type(result) is arranged.effect or arranged.is_held(result)
                ),
                UUID(arranged.job.attempt_id),
            )
        )

    sessions = sessionmaker(manager)
    first = outbox_claim.seed(owner)
    first_hint = outbox_claim.hint(owner, first)
    first_reports = outbox_claim.Reports()
    paths.append(
        _Path(
            "outbox_first_claim",
            first_hint.worker_id,
            lambda: outbox_claim._delivery(
                sessions, outbox_claim.T10,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ).claim_candidate(first_hint, first_reports),
            lambda result: _outbox_claim_outcome_accepted(
                result,
                skipped_reasons={
                    outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                    outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                },
            ),
            cleanup_reports=lambda: first_reports.rows,
        )
    )

    retry = outbox_claim.seed(
        owner,
        state="CLAIMED",
        lease_owner="expired-owner",
        lease_until=outbox_claim.T10,
        lease_version=1,
    )
    retry_hint = outbox_claim.hint(owner, retry)
    retry_reports = outbox_claim.Reports()
    paths.append(
        _Path(
            "outbox_retry_claim",
            retry_hint.worker_id,
            lambda: outbox_claim._delivery(
                sessions, outbox_claim.T10,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ).claim_candidate(retry_hint, retry_reports),
            lambda result: _outbox_claim_outcome_accepted(
                result,
                skipped_reasons={
                    outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                    outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                },
            ),
            cleanup_reports=lambda: retry_reports.rows,
        )
    )

    suppressed = outbox_claim.seed(owner, job_status="FAILED")
    suppressed_hint = outbox_claim.hint(owner, suppressed)
    suppressed_reports = outbox_claim.Reports()
    paths.append(
        _Path(
            "outbox_suppression",
            suppressed_hint.worker_id,
            lambda: outbox_claim._delivery(
                sessions, outbox_claim.T10,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ).claim_candidate(suppressed_hint, suppressed_reports),
            lambda result: type(result) is outbox_claim.ClaimSkipped
            and result.reason
            in {
                outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                outbox_claim.ClaimSkipReason.SUPPRESSED,
            },
            cleanup_reports=lambda: suppressed_reports.rows,
        )
    )

    repair_seed = repair_claim.repair._acked(owner)
    repair_worker = UUID(repair_claim.worker_of(owner, repair_seed))
    repair_reports = repair_claim.repair._Reports()
    paths.append(
        _Path(
            "repair_claim",
            repair_worker,
            lambda: repair_claim.repair._provider(
                sessions, repair_claim.repair.LATE_PROBE,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ).claim_repair_resend(UUID(repair_seed.job_id), report=repair_reports),
            lambda result: type(result) is repair_claim.repair.RepairClaimed
            or (
                type(result) is repair_claim.repair.RepairNoop
                and result.reason
                in {
                    repair_claim.repair.RepairNoopReason.SECURITY_HOLD,
                    repair_claim.repair.RepairNoopReason.LOCK_BUSY,
                }
            ),
            cleanup_reports=lambda: repair_reports.rows,
        )
    )

    purge_job = purge.seeded(owner)
    _, purge_worker = purge.ids_of(owner, purge_job)
    purge_reports: list[UowCleanupReport] = []
    paths.append(
        _Path(
            "retention_purge",
            UUID(purge_worker),
            lambda: purge.provider(
                purge_engine,
                lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
            ).purge(purge_job, report=purge_reports.append),
            lambda result: type(result) is purge.PurgeOutcome
            and (
                result == purge.PurgeOutcome.purged()
                or result == purge.refused(purge.PurgeRefusal.SECURITY_HELD)
            ),
            cleanup_reports=lambda: purge_reports,
        )
    )

    return paths


def test_set_key_writers_and_all_fenced_manager_paths_complete_without_deadlock(
    owner: Engine,
    manager_engine: Engine,
    purge_engine: Engine,
    test_database: Any,
) -> None:
    with provisioning_login(owner, test_database) as provisioning_engine:
        hold_writer = WorkerSecurityHoldV1(
            provisioning_engine.connect,
            expected_db_role=LOGIN,
            lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
            statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
        )
        key_writer = WorkerKeyLifecycleV1(
            provisioning_engine.connect,
            expected_db_role=LOGIN,
            lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
            statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
        )
        paths = _paths(owner, manager_engine, purge_engine)
        assert {path.name for path in paths} == {
            "allocation",
            "open_intent",
            "finalize_one",
            "deadline_fallback",
            "settle_terminal_pending",
            "outbox_first_claim",
            "outbox_retry_claim",
            "outbox_suppression",
            "repair_claim",
            "retention_purge",
        }

        operations: list[tuple[str, Callable[[], Any]]] = []
        path_started: set[str] = set()
        path_completed: dict[str, Any] = {}
        key_plans: dict[str, tuple[UUID | None, Any]] = {}
        path_state_lock = Lock()

        def run_path(path: _Path) -> Any:
            with path_state_lock:
                assert path.name not in path_started, f"duplicate domain path scheduled: {path.name}"
                path_started.add(path.name)
            result = path.run()
            with path_state_lock:
                path_completed[path.name] = result
            return result

        for path in paths:
            operations.append((f"path:{path.name}", lambda path=path: run_path(path)))
            operations.append(
                (
                    f"set:{path.name}",
                    lambda path=path: hold_writer.set_hold(path.worker_id, expected_version=0),
                )
            )
            active_key = _active_key(owner, path.worker_id)
            candidate_key = material(path.worker_id)
            key_plans[path.name] = (active_key, candidate_key)
            if active_key is None:
                rotate = lambda candidate_key=candidate_key: key_writer.register(candidate_key)
            else:
                rotate = lambda candidate_key=candidate_key, active_key=active_key: key_writer.rotate(
                    candidate_key, expected_active_key_id=active_key
                )
            operations.append((f"key:{path.name}", rotate))

        unrelated_seed, unrelated_proof = allocation.seeded(owner)
        operations.append(
            (
                "unrelated_allocation",
                lambda: allocation.allocate(
                    manager_engine,
                    unrelated_seed.listing_id,
                    unrelated_proof,
                    lock_timeout_ms=TEST_LOCK_TIMEOUT_MS,
                    statement_timeout_ms=TEST_STATEMENT_TIMEOUT_MS,
                ),
            )
        )

        start = Barrier(len(operations) + 1)
        expected_workers = {str(path.worker_id) for path in paths}
        assert len(expected_workers) == len(paths), "each fenced path must use its own Worker identity"
        paused_workers: set[str] = set()
        paused_lock = Lock()
        sqlstate_lock = Lock()
        observed_sqlstates: list[tuple[str, str]] = []
        pool_event_lock = Lock()
        pool_event_counts = {
            "provisioning": {"checkout": 0, "checkin": 0},
            "purge": {"checkout": 0, "checkin": 0},
        }
        release_locks = Event()

        def pool_event_handler(pool_name: str, event_name: str) -> Callable[..., None]:
            def count_event(*_args: Any) -> None:
                with pool_event_lock:
                    pool_event_counts[pool_name][event_name] += 1

            return count_event

        def pause_first_worker_lock(
            connection, _cursor, statement, parameters, context, *_args
        ) -> None:  # noqa: ANN001
            worker_id = _worker_lock_identity(statement, parameters, context)
            if worker_id is None:
                return
            if worker_id not in expected_workers:
                return
            with paused_lock:
                first_for_worker = worker_id not in paused_workers
                if first_for_worker:
                    paused_workers.add(worker_id)
            if first_for_worker:
                assert release_locks.wait(TEST_BARRIER_TIMEOUT_SECONDS), (
                    "cross-path lock barrier was not released"
                )

        def capture_sqlstate(engine_name: str) -> Callable[..., None]:
            def record(exception_context: Any) -> None:
                code = _sqlstate(exception_context.original_exception)
                if code is None:
                    code = _sqlstate(exception_context.sqlalchemy_exception)
                if code is not None:
                    with sqlstate_lock:
                        observed_sqlstates.append((engine_name, code))

            return record

        def invoke(operation: Callable[[], Any]) -> Any:
            start.wait(timeout=TEST_BARRIER_TIMEOUT_SECONDS)
            return operation()

        event.listen(manager_engine, "after_cursor_execute", pause_first_worker_lock)
        event.listen(provisioning_engine, "after_cursor_execute", pause_first_worker_lock)
        event.listen(purge_engine, "after_cursor_execute", pause_first_worker_lock)
        sqlstate_handlers = [
            (engine, capture_sqlstate(name))
            for name, engine in (
                ("manager", manager_engine),
                ("provisioning", provisioning_engine),
                ("purge", purge_engine),
            )
        ]
        for engine, handler in sqlstate_handlers:
            event.listen(engine, "handle_error", handler)
        # Both fixtures deliberately use NullPool, which exposes no checkedout() API.
        # Count their actual checkout/checkin events instead of relying on QueuePool-only APIs.
        pool_event_handlers: list[tuple[Any, str, Callable[..., None]]] = []
        for pool_name, engine in (
            ("provisioning", provisioning_engine),
            ("purge", purge_engine),
        ):
            for event_name in ("checkout", "checkin"):
                handler = pool_event_handler(pool_name, event_name)
                pool_event_handlers.append((engine.pool, event_name, handler))
                event.listen(engine.pool, event_name, handler)
        try:
            with ThreadPoolExecutor(max_workers=len(operations)) as pool:
                try:
                    futures = [pool.submit(invoke, operation) for _, operation in operations]
                    future_by_label = dict(zip((label for label, _ in operations), futures, strict=True))
                    start.wait(timeout=TEST_BARRIER_TIMEOUT_SECONDS)
                    deadline = monotonic() + TEST_OBSERVATION_TIMEOUT_SECONDS
                    while True:
                        with paused_lock:
                            observed_workers = set(paused_workers)
                        with owner.connect() as observer:
                            relationships = _worker_lock_relationships(observer, expected_workers)
                        all_workers_are_blocked = (
                            set(relationships) == expected_workers
                            and all(holders > 0 and waiters > 0 and blocked > 0
                                    for holders, waiters, blocked in relationships.values())
                        )
                        if observed_workers == expected_workers and all_workers_are_blocked:
                            break
                        assert monotonic() < deadline, (
                            "cross-path barrier timed out before every expected Worker had a granted holder "
                            "and a waiter blocked by that holder"
                        )
                        sleep(0.01)  # polling cadence only; pg_locks and pg_blocking_pids are the evidence

                    # This independent allocation must finish while every fenced Worker still has a
                    # transaction paused at its shared Worker lock and competing writers are queued.
                    unrelated = future_by_label["unrelated_allocation"].result(timeout=10)
                    assert type(unrelated) is allocation.Allocated

                    # The domain operations are paused at their first Worker lock until this
                    # unrelated allocation proves lock independence. Release them before joining.
                    release_locks.set()

                    results = []
                    for (label, _), future in zip(operations, futures, strict=True):
                        try:
                            results.append((label, future.result(timeout=TEST_FUTURE_TIMEOUT_SECONDS)))
                        except Exception as error:  # any DBAPIError, including 40P01, fails the stress
                            sqlstate = _sqlstate(error) or "unavailable"
                            pytest.fail(
                                f"{label} failed during cross-path stress: "
                                f"{type(error).__name__} sqlstate={sqlstate}",
                                pytrace=True,
                            )
                    unexpected = sorted(
                        {code for _engine, code in observed_sqlstates if code in _UNEXPECTED_SQLSTATES}
                    )
                    assert not unexpected, (
                        "cross-path stress observed an unexpected PostgreSQL timeout, cancellation, or deadlock "
                        f"SQLSTATE: {','.join(unexpected)}"
                    )
                finally:
                    # Release blocked DB transactions and barrier waiters even if setup, polling,
                    # unrelated-worker progress, or a path assertion fails.
                    release_locks.set()
                    start.abort()
        finally:
            release_locks.set()
            event.remove(manager_engine, "after_cursor_execute", pause_first_worker_lock)
            event.remove(provisioning_engine, "after_cursor_execute", pause_first_worker_lock)
            event.remove(purge_engine, "after_cursor_execute", pause_first_worker_lock)
            for engine, handler in sqlstate_handlers:
                event.remove(engine, "handle_error", handler)
            for pool, event_name, handler in pool_event_handlers:
                event.remove(pool, event_name, handler)

    by_label = dict(results)
    expected_path_names = {path.name for path in paths}
    assert path_started == expected_path_names
    assert set(path_completed) == expected_path_names
    for path in paths:
        result = by_label[f"path:{path.name}"]
        assert path_completed[path.name] is result
        assert path.accepts(result), f"{path.name} returned an unaccepted {type(result).__name__} outcome"

        hold_result = by_label[f"set:{path.name}"]
        assert type(hold_result) is SecurityHoldResult
        assert hold_result.outcome == "HELD"
        assert hold_result.worker_id == path.worker_id and hold_result.version == 1
        assert hold_result.held_at is not None

        key_result = by_label[f"key:{path.name}"]
        previous_key, candidate_key = key_plans[path.name]
        assert type(key_result) is KeyLifecycleResult
        assert key_result.worker_id == path.worker_id and key_result.key_id == candidate_key.key_id
        assert key_result.outcome in {"REGISTERED", "ALREADY_REGISTERED"}
        if key_result.outcome == "REGISTERED":
            assert not key_result.reconciled
        else:
            assert key_result.reconciled
        with owner.connect() as connection:
            key_rows = connection.execute(
                text(
                    "SELECT key_id, public_key_raw, retired_at FROM worker_public_keys "
                    "WHERE worker_id = :worker AND key_id IN (:candidate, :previous)"
                ),
                {"worker": path.worker_id, "candidate": candidate_key.key_id, "previous": previous_key},
            ).all()
            active_rows = connection.execute(
                text(
                    "SELECT key_id FROM worker_public_keys "
                    "WHERE worker_id = :worker AND retired_at IS NULL ORDER BY key_id"
                ),
                {"worker": path.worker_id},
            ).scalars().all()
            hold_row = connection.execute(
                text("SELECT security_hold, security_hold_version, security_hold_at FROM workers WHERE id = :worker"),
                {"worker": path.worker_id},
            ).one()
        candidate_rows = [row for row in key_rows if row.key_id == candidate_key.key_id]
        assert len(candidate_rows) == 1
        assert bytes(candidate_rows[0].public_key_raw) == candidate_key.public_key_raw
        assert candidate_rows[0].retired_at is None
        expected_active_keys = {candidate_key.key_id}
        if previous_key is not None:
            previous_rows = [row for row in key_rows if row.key_id == previous_key]
            assert len(previous_rows) == 1 and previous_rows[0].retired_at is None
            expected_active_keys.add(previous_key)
        assert set(active_rows) == expected_active_keys
        assert hold_row.security_hold is True and hold_row.security_hold_version == hold_result.version
        assert hold_row.security_hold_at == hold_result.held_at

    # Each provider's one-shot sink must attest the exact accepted cleanup evidence for its
    # operation. UNRESOLVED, missing reports, and partial/contradictory evidence remain failures.
    accepted_cleanup_evidence = {
        CleanupDisposition.CLEAN: frozenset(
            {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
        ),
        CleanupDisposition.INVALIDATED: frozenset(
            {
                CleanupEvidence.SESSION_CLOSED,
                CleanupEvidence.CHECKOUT_ENDED,
                CleanupEvidence.PHYSICAL_DISCARD,
            }
        ),
    }
    for path in paths:
        if path.cleanup_reports is not None:
            reports = path.cleanup_reports()
            assert len(reports) == 1, path.name
            report = reports[0]
            assert report.disposition in accepted_cleanup_evidence, path.name
            assert report.evidence == accepted_cleanup_evidence[report.disposition], path.name
    assert {path.name for path in paths if path.cleanup_reports is not None} == {
        "outbox_first_claim",
        "outbox_retry_claim",
        "outbox_suppression",
        "repair_claim",
        "retention_purge",
    }
    assert manager_engine.pool.checkedout() == 0
    for pool_name in ("provisioning", "purge"):
        assert pool_event_counts[pool_name]["checkout"] > 0, pool_name
        assert pool_event_counts[pool_name]["checkout"] == pool_event_counts[pool_name]["checkin"], pool_name

    # Fence finalization evidence by its own attempt. Other concurrently scheduled paths may
    # legitimately create rows for their own attempts, so a database-wide count is misleading.
    finalize_path = next(path for path in paths if path.name == "finalize_one")
    finalize_result = by_label["path:finalize_one"]
    with owner.connect() as connection:
        finalization_signed_attempts = connection.execute(
            text("SELECT attempt_id FROM signed_results WHERE attempt_id = :attempt_id"),
            {"attempt_id": finalize_path.attempt_id},
        ).scalars().all()
        fallback_path = next(path for path in paths if path.name == "deadline_fallback")
        fallback_signed_attempts = connection.execute(
            text("SELECT attempt_id FROM signed_results WHERE attempt_id = :attempt_id"),
            {"attempt_id": fallback_path.attempt_id},
        ).scalars().all()
    if type(finalize_result) is settlement.Finalized:
        assert finalization_signed_attempts == [finalize_path.attempt_id]
    else:
        assert not finalization_signed_attempts
    assert not fallback_signed_attempts, "SYSTEM_FAULT/deadline fallback cannot create a Worker signed result"

    for path in paths:
        with owner.connect() as connection:
            assert tuple(
                connection.execute(
                    text(
                        "SELECT security_hold, security_hold_version FROM workers WHERE id = :worker"
                    ),
                    {"worker": path.worker_id},
                ).one()
            ) == (True, 1), path.name

    assert by_label["unrelated_allocation"] is unrelated
