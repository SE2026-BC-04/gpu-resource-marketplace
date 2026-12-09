"""Cross-path Worker-fence stress for the Manager integration (FEN-DB-14).

This composes the landed PostgreSQL providers under real Manager and provisioning logins. Each fenced path races a
set-hold and a key lifecycle writer for its Worker; all work begins from one barrier. The per-path tests remain the
authority for exact outcomes and both commit orders. This test checks that their combined lock ordering completes
without PostgreSQL deadlocks and that an unrelated Worker continues to make progress.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, Event, Lock
from time import monotonic, sleep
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
from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.key_provisioning.service import WorkerKeyLifecycleV1
from key_lifecycle_fakes import material
from test_key_provisioning_role_postgres import LOGIN, provisioning_login
from test_finalization_repository_support import manager_engine  # noqa: F401 - imported native fixture
from test_job_purge_postgres import purge_engine  # noqa: F401 - imported native fixture
from test_outbox_delivery_postgres import owner_engine  # noqa: F401 - imported native fixture
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - align D-19 test clock
from test_worker_security_hold_writer_postgres import setter as make_setter


@dataclass(frozen=True)
class _Path:
    name: str
    worker_id: UUID
    run: Callable[[], Any]
    accepts: Callable[[Any], bool]
    attempt_id: UUID | None = None
    cleanup_dispositions: Callable[[], list[CleanupDisposition]] | None = None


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
            lambda: allocation.allocate(manager, queued.listing_id, proof),
            _allocation_outcome_accepted,
        )
    )

    for name in ("open_intent", "finalize_one", "deadline_fallback", "settle_terminal_pending"):
        arranged = settlement.arrange(owner, manager, name)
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
            lambda: outbox_claim._delivery(sessions, outbox_claim.T10).claim_candidate(first_hint, first_reports),
            lambda result: _outbox_claim_outcome_accepted(
                result,
                skipped_reasons={
                    outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                    outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                },
            ),
            cleanup_dispositions=first_reports.dispositions,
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
            lambda: outbox_claim._delivery(sessions, outbox_claim.T10).claim_candidate(retry_hint, retry_reports),
            lambda result: _outbox_claim_outcome_accepted(
                result,
                skipped_reasons={
                    outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                    outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                },
            ),
            cleanup_dispositions=retry_reports.dispositions,
        )
    )

    suppressed = outbox_claim.seed(owner, job_status="FAILED")
    suppressed_hint = outbox_claim.hint(owner, suppressed)
    suppressed_reports = outbox_claim.Reports()
    paths.append(
        _Path(
            "outbox_suppression",
            suppressed_hint.worker_id,
            lambda: outbox_claim._delivery(sessions, outbox_claim.T10).claim_candidate(
                suppressed_hint, suppressed_reports
            ),
            lambda result: type(result) is outbox_claim.ClaimSkipped
            and result.reason
            in {
                outbox_claim.ClaimSkipReason.SECURITY_HOLD,
                outbox_claim.ClaimSkipReason.NOT_DUE_OR_TAKEN,
                outbox_claim.ClaimSkipReason.SUPPRESSED,
            },
            cleanup_dispositions=suppressed_reports.dispositions,
        )
    )

    repair_seed = repair_claim.repair._acked(owner)
    repair_worker = UUID(repair_claim.worker_of(owner, repair_seed))
    repair_reports = repair_claim.repair._Reports()
    paths.append(
        _Path(
            "repair_claim",
            repair_worker,
            lambda: repair_claim.repair._provider(sessions, repair_claim.repair.LATE_PROBE).claim_repair_resend(
                UUID(repair_seed.job_id), report=repair_reports
            ),
            lambda result: type(result) is repair_claim.repair.RepairClaimed
            or (
                type(result) is repair_claim.repair.RepairNoop
                and result.reason
                in {
                    repair_claim.repair.RepairNoopReason.SECURITY_HOLD,
                    repair_claim.repair.RepairNoopReason.LOCK_BUSY,
                }
            ),
            cleanup_dispositions=lambda: [row.disposition for row in repair_reports.rows],
        )
    )

    purge_job = purge.seeded(owner)
    _, purge_worker = purge.ids_of(owner, purge_job)
    purge_reports: list[Any] = []
    paths.append(
        _Path(
            "retention_purge",
            UUID(purge_worker),
            lambda: purge.provider(purge_engine).purge(purge_job, report=purge_reports.append),
            lambda result: type(result) is purge.PurgeOutcome
            and (
                result == purge.PurgeOutcome.purged()
                or result == purge.refused(purge.PurgeRefusal.SECURITY_HELD)
                or result.status is purge.PurgeStatus.BUSY
            ),
            cleanup_dispositions=lambda: [row.disposition for row in purge_reports],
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
        hold_writer = make_setter(provisioning_engine.connect)
        key_writer = WorkerKeyLifecycleV1(
            provisioning_engine.connect,
            expected_db_role=LOGIN,
            lock_timeout_ms=15_000,
            statement_timeout_ms=20_000,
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
                lambda: allocation.allocate(manager_engine, unrelated_seed.listing_id, unrelated_proof),
            )
        )

        start = Barrier(len(operations) + 1)
        expected_workers = {str(path.worker_id) for path in paths}
        assert len(expected_workers) == len(paths), "each fenced path must use its own Worker identity"
        paused_workers: set[str] = set()
        paused_lock = Lock()
        provisioning_pool_lock = Lock()
        provisioning_pool_counts = {"checkout": 0, "checkin": 0}
        release_locks = Event()

        def count_provisioning_checkout(*_args) -> None:  # noqa: ANN002
            with provisioning_pool_lock:
                provisioning_pool_counts["checkout"] += 1

        def count_provisioning_checkin(*_args) -> None:  # noqa: ANN002
            with provisioning_pool_lock:
                provisioning_pool_counts["checkin"] += 1

        def pause_first_worker_lock(connection, _cursor, statement, parameters, *_args) -> None:  # noqa: ANN001
            if "gpm:worker-key:" not in statement or not isinstance(parameters, dict):
                return
            worker_id = str(parameters.get("worker_id", ""))
            if worker_id not in expected_workers:
                return
            with paused_lock:
                first_for_worker = worker_id not in paused_workers
                if first_for_worker:
                    paused_workers.add(worker_id)
            if first_for_worker:
                assert release_locks.wait(30), "cross-path lock barrier was not released"

        def invoke(operation: Callable[[], Any]) -> Any:
            start.wait(timeout=20)
            return operation()

        event.listen(manager_engine, "after_cursor_execute", pause_first_worker_lock)
        event.listen(provisioning_engine, "after_cursor_execute", pause_first_worker_lock)
        event.listen(purge_engine, "after_cursor_execute", pause_first_worker_lock)
        # The provisioning fixture deliberately uses NullPool, which has no checkedout() API.
        # Count its real pool checkout/checkin events during the concurrent work instead.
        event.listen(provisioning_engine.pool, "checkout", count_provisioning_checkout)
        event.listen(provisioning_engine.pool, "checkin", count_provisioning_checkin)
        try:
            with ThreadPoolExecutor(max_workers=len(operations)) as pool:
                futures = [pool.submit(invoke, operation) for _, operation in operations]
                future_by_label = dict(zip((label for label, _ in operations), futures, strict=True))
                start.wait(timeout=20)
                deadline = monotonic() + 30
                while True:
                    with paused_lock:
                        paused_count = len(paused_workers)
                    with owner.connect() as observer:
                        queued = observer.execute(
                            text(
                                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                                "AND objsubid = 1 AND database = "
                                "(SELECT oid FROM pg_database WHERE datname = current_database())"
                            )
                        ).scalar_one()
                    if paused_count == len(expected_workers) and queued >= len(expected_workers):
                        break
                    assert monotonic() < deadline, (
                        f"cross-path barrier timed out: paused={paused_count}, queued={queued}"
                    )
                    sleep(0.01)  # cadence only; pg_locks is the completion evidence

                # This independent allocation must finish while every fenced Worker still has a
                # transaction paused at its shared Worker lock and competing writers are queued.
                unrelated = future_by_label["unrelated_allocation"].result(timeout=10)
                assert type(unrelated) is allocation.Allocated

                results = []
                release_locks.set()
                for (label, _), future in zip(operations, futures, strict=True):
                    try:
                        results.append((label, future.result(timeout=45)))
                    except Exception as error:  # any DBAPIError, including 40P01, fails the stress
                        pytest.fail(f"{label} failed during cross-path stress: {type(error).__name__}", pytrace=True)
        finally:
            release_locks.set()
            event.remove(manager_engine, "after_cursor_execute", pause_first_worker_lock)
            event.remove(provisioning_engine, "after_cursor_execute", pause_first_worker_lock)
            event.remove(purge_engine, "after_cursor_execute", pause_first_worker_lock)
            event.remove(provisioning_engine.pool, "checkout", count_provisioning_checkout)
            event.remove(provisioning_engine.pool, "checkin", count_provisioning_checkin)

    by_label = dict(results)
    expected_path_names = {path.name for path in paths}
    assert path_started == expected_path_names
    assert set(path_completed) == expected_path_names
    for path in paths:
        result = by_label[f"path:{path.name}"]
        assert path_completed[path.name] is result
        assert path.accepts(result), f"{path.name} returned an unaccepted {type(result).__name__} outcome"

    # Each provider's one-shot sink must attest resolved cleanup for the operation that ran.
    # INVALIDATED is resolved only when the authoritative report confirms Session closure,
    # checkout return, and physical discard; UNRESOLVED and missing reports remain failures.
    resolved_cleanup = {CleanupDisposition.CLEAN, CleanupDisposition.INVALIDATED}
    for path in paths:
        if path.cleanup_dispositions is not None:
            dispositions = path.cleanup_dispositions()
            assert len(dispositions) == 1, path.name
            assert dispositions[0] in resolved_cleanup, path.name
    assert manager_engine.pool.checkedout() == 0
    assert provisioning_pool_counts["checkout"] > 0
    assert provisioning_pool_counts["checkout"] == provisioning_pool_counts["checkin"]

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
