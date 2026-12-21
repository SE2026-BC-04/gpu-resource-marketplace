"""Disposable PostgreSQL PERF-736 fixture materialization.

Writes only deterministic PERF-736 identity/job IDs to a separately named local
fixture database. Terminal graphs use the real two-transaction settlement fence:
durable OPEN intent first, then CLOSED/COMMITTED and all effects in one second
transaction. Any uncertain commit stops the tool; it never retries a write.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import hashlib
import json
from datetime import timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import NullPool

from gpu_marketplace.domain.evidence import JobReputationContribution, ResultInbox, SignedResult
from gpu_marketplace.domain.execution import Allocation, ExecutionAttempt, ExecutionOutbox
from gpu_marketplace.domain.identity import Role, User, UserRole, Worker, WorkerPublicKey, WorkerReputationAggregate
from gpu_marketplace.domain.jobs import Job, SimulationReference
from gpu_marketplace.domain.listings import GpuListing

from .fixture_provisioner import (
    assert_disposable_target,
    build_identity_records,
    build_queued_records,
    build_terminal_records,
    fixture_id,
    load_signer_source,
    normalized_fixture_snapshot_sha256,
    normalized_snapshot_summary,
    validate_fixture_plan,
)

_MAX_WORKERS = 1_000
_MAX_LISTINGS = 3_000
_MAX_TERMINAL_JOBS = 60_000
_MAX_QUEUED_JOBS = 3_000


class FixtureDatabaseError(RuntimeError):
    """Redacted error for a refused or uncertain disposable fixture operation."""


def _validate_fixture_inventory(
    plan: Mapping[str, Any],
    planned_row_counts: Mapping[str, int],
    total_row_counts: Mapping[str, int],
    listing_rows: Sequence[Mapping[str, Any]],
) -> None:
    """Refuse snapshots with unplanned rows or mutated baseline Listing state."""
    counts = plan["counts"]
    expected = {
        "users": counts["clients"] + counts["admins"] + counts["workers"],
        "workers": counts["workers"],
        "listings": counts["listings"],
        "jobs": counts["terminal_jobs"] + counts["queued_jobs"],
        "attempts": counts["terminal_jobs"],
        "allocations": counts["terminal_jobs"],
        "outbox": counts["terminal_jobs"],
        "references": counts["terminal_jobs"],
        "inbox": counts["terminal_jobs"],
        "signed_results": counts["terminal_jobs"],
        "contributions": counts["terminal_jobs"],
        "reputation_aggregates": counts["workers"],
    }
    if dict(planned_row_counts) != expected:
        raise FixtureDatabaseError("materialized fixture graph is incomplete or inconsistent")
    if dict(total_row_counts) != expected:
        raise FixtureDatabaseError("database contains rows outside the approved disposable fixture")

    expected_listings = {
        item["id"]: (
            item["worker_id"],
            "PERF736-DISPOSABLE",
            16,
            item["total_gpu_count"],
            0,
            item["status"],
            Decimal(item["mock_price_per_hour"]),
        )
        for item in plan["listings"]
    }
    observed_listings = {
        row["listing_id"]: (
            row["worker_id"],
            row["gpu_model"],
            row["vram_gb"],
            row["total_gpu_count"],
            row["allocated_gpu_count"],
            row["status"],
            Decimal(row["mock_price_per_hour"]),
        )
        for row in listing_rows
    }
    if observed_listings != expected_listings:
        raise FixtureDatabaseError("fixture Listing state differs from the approved clean plan")


def database_identity_from_connection(connection) -> dict[str, str]:  # noqa: ANN001
    """Return secret-free identity for one local PostgreSQL database instance."""
    try:
        database, address, port, oid, started = connection.execute(text(
            "SELECT current_database(), inet_server_addr()::text, inet_server_port(), "
            "(SELECT oid::text FROM pg_database WHERE datname=current_database()), "
            "pg_postmaster_start_time()"
        )).one()
        if not all((database, address, port, oid, started)):
            raise ValueError
        lineage = {
            "database_name": str(database),
            "database_oid": str(oid),
        }
        instance = {
            **lineage,
            "postmaster_started_at": started.astimezone(timezone.utc).isoformat(),
        }
        canonical_lineage = json.dumps(lineage, sort_keys=True, separators=(",", ":")).encode("utf-8")
        canonical = json.dumps(instance, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return {
            "database_name": instance["database_name"],
            "server_instance_sha256": hashlib.sha256(canonical).hexdigest(),
            "database_lineage_sha256": hashlib.sha256(canonical_lineage).hexdigest(),
        }
    except Exception:
        raise FixtureDatabaseError("could not verify the live PostgreSQL database identity") from None


def create_fixture_engine(database_url: str) -> tuple[URL, Engine]:
    try:
        parsed = make_url(database_url)
    except Exception:
        raise FixtureDatabaseError("fixture database URL is invalid") from None
    engine = create_engine(parsed, poolclass=NullPool, hide_parameters=True)
    return parsed, engine


def _fixture_ids() -> dict[str, list[UUID]]:
    return {
        "user_ids": [UUID(fixture_id(kind, index)) for kind, size in (("client", 552), ("admin", 37)) for index in range(size)]
        + [UUID(fixture_id("worker-user", index)) for index in range(_MAX_WORKERS)],
        "worker_ids": [UUID(fixture_id("worker", index)) for index in range(_MAX_WORKERS)],
        "listing_ids": [UUID(fixture_id("listing", index)) for index in range(_MAX_LISTINGS)],
        "job_ids": [UUID(fixture_id("terminal-job", index)) for index in range(_MAX_TERMINAL_JOBS)]
        + [UUID(fixture_id("queued-job", index)) for index in range(_MAX_QUEUED_JOBS)],
    }


def _set_local_timeouts(connection, *, lock_timeout_ms: int, statement_timeout_ms: int) -> None:  # noqa: ANN001
    if type(lock_timeout_ms) is not int or lock_timeout_ms < 1 or type(statement_timeout_ms) is not int or statement_timeout_ms < 1:
        raise FixtureDatabaseError("explicit positive fixture lock and statement timeouts are required")
    connection.execute(text("SELECT set_config('lock_timeout', :value, true)"), {"value": f"{lock_timeout_ms}ms"})
    connection.execute(text("SELECT set_config('statement_timeout', :value, true)"), {"value": f"{statement_timeout_ms}ms"})


def _preflight(
    engine: Engine,
    url: URL,
    *,
    expected_database: str,
    expected_role: str,
    confirmation: str,
    expected_alembic_revision: str,
) -> None:
    try:
        with engine.connect() as connection:
            current_database, current_role, current_schema = connection.execute(
                text("SELECT current_database(), current_user, current_schema()")
            ).one()
            assert_disposable_target(
                url,
                expected_database=expected_database,
                expected_role=expected_role,
                current_database=current_database,
                current_role=current_role,
                confirmation=confirmation,
            )
            if current_schema != "public":
                raise FixtureDatabaseError("fixture schema must be public")
            revision = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
            if revision != [expected_alembic_revision]:
                raise FixtureDatabaseError("fixture Alembic revision does not match the explicit expected revision")
            app_writers = connection.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND usename IN ('gpm_api_app','gpm_manager_app','gpm_provision_app') "
                "AND pid <> pg_backend_pid()"
            )).scalar_one()
            if app_writers:
                raise FixtureDatabaseError("runtime or provisioning writers must be stopped during fixture writes")
            roles = set(connection.execute(text("SELECT code FROM public.roles WHERE code IN ('CLIENT','WORKER','ADMIN')")).scalars())
            if roles != {"CLIENT", "WORKER", "ADMIN"}:
                raise FixtureDatabaseError("required identity role rows are missing")
    except FixtureDatabaseError:
        raise
    except Exception:
        raise FixtureDatabaseError("fixture database preflight failed; connection details are redacted") from None


def _assert_only_fixture_rows(connection, table: str, column: str, allowed: set[UUID]) -> None:  # noqa: ANN001
    rows = connection.execute(text(f"SELECT {column} FROM public.{table}")).scalars()
    if any(value not in allowed for value in rows):
        raise FixtureDatabaseError(f"{table} contains rows outside the deterministic disposable fixture")


def _require_fixture_ids_absent(connection, table: str, column: str, ids: Sequence[UUID]) -> None:  # noqa: ANN001
    """Keep fixture restoration from deleting retained evidence or replaying writes."""
    if table not in {"users", "user_roles", "workers", "gpu_listings", "worker_public_keys", "worker_reputation_aggregates", "jobs"}:
        raise FixtureDatabaseError("fixture table is not an approved seed target")
    if column not in {"id", "user_id", "worker_id"}:
        raise FixtureDatabaseError("fixture identity column is not an approved seed target")
    if ids and connection.execute(
        text(f"SELECT 1 FROM public.{table} WHERE {column}=ANY(:ids) LIMIT 1"),
        {"ids": list(ids)},
    ).first() is not None:
        raise FixtureDatabaseError("fixture rows already exist; use a fresh disposable database")


def _execute_batches(connection, table, rows: Sequence[Mapping[str, Any]], batch_size: int) -> None:  # noqa: ANN001
    if type(batch_size) is not int or batch_size < 1:
        raise FixtureDatabaseError("an explicit positive insert batch size is required")
    for start in range(0, len(rows), batch_size):
        connection.execute(table.insert(), list(rows[start : start + batch_size]))


def _delete_batches(connection, table: str, column: str, ids: Sequence[UUID], batch_size: int) -> None:  # noqa: ANN001
    if type(batch_size) is not int or batch_size < 1:
        raise FixtureDatabaseError("an explicit positive delete batch size is required")
    for start in range(0, len(ids), batch_size):
        connection.execute(
            text(f"DELETE FROM public.{table} WHERE {column}=ANY(:ids)"),
            {"ids": list(ids[start : start + batch_size])},
        )


def restore_identity_fixture(
    engine: Engine,
    url: URL,
    plan: Mapping[str, Any],
    *,
    password_hash: str,
    expected_database: str,
    expected_role: str,
    confirmation: str,
    expected_alembic_revision: str,
    lock_timeout_ms: int,
    statement_timeout_ms: int,
    batch_size: int,
) -> dict[str, int]:
    """Seed deterministic identities/Listings into a fresh disposable database."""
    validate_fixture_plan(dict(plan))
    _preflight(engine, url, expected_database=expected_database, expected_role=expected_role, confirmation=confirmation, expected_alembic_revision=expected_alembic_revision)
    ids = _fixture_ids()
    allowed = {key: set(values) for key, values in ids.items()}
    allowed["user_ids"].update(UUID(fixture_id("client", i)) for i in range(552))
    allowed["user_ids"].update(UUID(fixture_id("admin", i)) for i in range(37))
    try:
        with engine.begin() as connection:
            _set_local_timeouts(connection, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
            _assert_only_fixture_rows(connection, "users", "id", allowed["user_ids"])
            _assert_only_fixture_rows(connection, "workers", "id", allowed["worker_ids"])
            _assert_only_fixture_rows(connection, "gpu_listings", "id", allowed["listing_ids"])
            _assert_only_fixture_rows(connection, "jobs", "id", allowed["job_ids"])
            _assert_only_fixture_rows(connection, "worker_public_keys", "worker_id", allowed["worker_ids"])
            for table, column, target_ids in (
                ("jobs", "id", ids["job_ids"]),
                ("users", "id", ids["user_ids"]),
                ("user_roles", "user_id", ids["user_ids"]),
                ("workers", "id", ids["worker_ids"]),
                ("gpu_listings", "id", ids["listing_ids"]),
                ("worker_public_keys", "worker_id", ids["worker_ids"]),
                ("worker_reputation_aggregates", "worker_id", ids["worker_ids"]),
            ):
                _require_fixture_ids_absent(connection, table, column, target_ids)
            records = build_identity_records(plan, password_hash=password_hash)
            _execute_batches(connection, User.__table__, records["users"], batch_size)
            _execute_batches(connection, UserRole.__table__, records["user_roles"], batch_size)
            _execute_batches(connection, Worker.__table__, records["workers"], batch_size)
            _execute_batches(connection, GpuListing.__table__, records["listings"], batch_size)
            _execute_batches(connection, WorkerReputationAggregate.__table__, records["aggregates"], batch_size)
    except FixtureDatabaseError:
        raise
    except Exception:
        # A transaction/COMMIT exception may be outcome-unknown. Stop and require
        # a read-only check or database recreation; never auto-retry fixture writes.
        raise FixtureDatabaseError("identity fixture write failed or COMMIT is unknown; do not retry automatically") from None
    return {"users": len(records["users"]), "workers": len(records["workers"]), "listings": len(records["listings"])}


def _open_terminal_chunk(connection, chunk: Mapping[str, Sequence[Mapping[str, Any]]], batch_size: int) -> None:  # noqa: ANN001
    _execute_batches(connection, Job.__table__, chunk["jobs_running"], batch_size)
    _execute_batches(connection, ExecutionAttempt.__table__, chunk["attempts"], batch_size)
    _execute_batches(connection, Allocation.__table__, chunk["allocations"], batch_size)
    _execute_batches(connection, ExecutionOutbox.__table__, chunk["outbox_rows"], batch_size)
    _execute_batches(connection, SimulationReference.__table__, chunk["references"], batch_size)
    _execute_batches(connection, ResultInbox.__table__, chunk["inbox_rows"], batch_size)
    connection.execute(text(
        "UPDATE public.execution_attempts SET settlement_state='OPEN', settlement_version=1, "
        "settlement_operation_id=:operation_id, settlement_kind='FINALIZE', settlement_inbox_id=:inbox_id, "
        "settlement_result_id=:result_id, settlement_opened_at=:opened_at, settlement_owner_instance=:owner_instance "
        "WHERE job_id=:job_id AND settlement_state='IDLE'"
    ), [
        {"operation_id": item["operation_id"], "inbox_id": item["inbox_id"], "result_id": item["result_id"],
         "opened_at": item["opened_at"], "owner_instance": item["owner_instance"], "job_id": item["job_id"]}
        for item in chunk["settlement_intents"]
    ])


def _close_terminal_chunk(connection, chunk: Mapping[str, Sequence[Mapping[str, Any]]], batch_size: int) -> None:  # noqa: ANN001
    intents = chunk["settlement_intents"]
    connection.execute(text(
        "UPDATE public.execution_attempts SET settlement_state='CLOSED', settlement_version=2, "
        "settlement_closed_as='COMMITTED' WHERE job_id=:job_id AND settlement_state='OPEN' AND settlement_version=1"
    ), [{"job_id": item["job_id"]} for item in intents])
    connection.execute(text(
        "UPDATE public.jobs SET status=:status, terminal_at=:terminal_at, failure_reason=:failure_reason "
        "WHERE id=:id AND status='RUNNING'"
    ), [{"id": item["id"], "status": item["status"], "terminal_at": item["terminal_at"], "failure_reason": item["failure_reason"]} for item in chunk["jobs_terminal"]])
    connection.execute(text(
        "UPDATE public.allocations SET state='RELEASED', released_at=:released_at WHERE job_id=:job_id AND state='ACTIVE'"
    ), [{"job_id": item["id"], "released_at": item["terminal_at"]} for item in chunk["jobs_terminal"]])
    connection.execute(text(
        "UPDATE public.result_inbox SET state='ACCEPTED', processed_at=:processed_at WHERE id=:id AND state='PENDING'"
    ), [{"id": item["inbox_id"], "processed_at": item["opened_at"]} for item in intents])
    _execute_batches(connection, SignedResult.__table__, chunk["signed_results"], batch_size)
    _execute_batches(connection, JobReputationContribution.__table__, chunk["contributions"], batch_size)
    connection.execute(text(
        "UPDATE public.execution_outbox SET state='ACKED', delivery_attempts=1, next_retry_at=:acked_at, "
        "acked_at=:acked_at, lease_owner=NULL, lease_until=NULL, lease_version=1, updated_at=:acked_at "
        "WHERE event_id=:event_id AND state='PENDING'"
    ), [{"event_id": outbox["event_id"], "acked_at": terminal["terminal_at"]} for outbox, terminal in zip(chunk["outbox_rows"], chunk["jobs_terminal"], strict=True)])
    counts: Counter[UUID] = Counter()
    worker_faults: Counter[UUID] = Counter()
    for item in chunk["contributions"]:
        if item["initial_category"] == "SUCCESS":
            counts[item["worker_id"]] += 1
        elif item["initial_category"] == "WORKER_FAULT":
            worker_faults[item["worker_id"]] += 1
    aggregate_rows = [{"worker_id": worker_id, "success_delta": counts[worker_id], "fault_delta": worker_faults[worker_id]} for worker_id in set(counts) | set(worker_faults)]
    connection.execute(text(
        "UPDATE public.worker_reputation_aggregates SET successful_jobs=successful_jobs+:success_delta, "
        "worker_fault_jobs=worker_fault_jobs+:fault_delta, updated_at=clock_timestamp() WHERE worker_id=:worker_id"
    ), aggregate_rows)


def materialize_job_graphs(
    engine: Engine,
    url: URL,
    plan: Mapping[str, Any],
    signer_source_path: str | Path,
    *,
    limits: Mapping[str, int],
    expected_database: str,
    expected_role: str,
    confirmation: str,
    expected_alembic_revision: str,
    lock_timeout_ms: int,
    statement_timeout_ms: int,
    batch_size: int,
) -> dict[str, Any]:
    """Commit terminal graphs in a fresh disposable database, in bounded chunks."""
    validate_fixture_plan(dict(plan))
    if type(batch_size) is not int or batch_size < 1:
        raise FixtureDatabaseError("an explicit positive chunk size is required")
    active_worker_ids = [UUID(item["id"]) for item in plan["workers"] if item["active_test_worker"]]
    bundles = load_signer_source(signer_source_path, expected_worker_ids=active_worker_ids)
    _preflight(engine, url, expected_database=expected_database, expected_role=expected_role, confirmation=confirmation, expected_alembic_revision=expected_alembic_revision)
    ids = _fixture_ids()
    try:
        with engine.begin() as connection:
            _set_local_timeouts(connection, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
            _assert_only_fixture_rows(connection, "jobs", "id", set(ids["job_ids"]))
            _require_fixture_ids_absent(connection, "jobs", "id", ids["job_ids"])
    except FixtureDatabaseError:
        raise
    except Exception:
        raise FixtureDatabaseError("fixture reset failed or COMMIT is unknown; no retry was attempted") from None

    terminal_count = len(plan["terminal_jobs"])
    for start in range(0, terminal_count, batch_size):
        chunk_count = min(batch_size, terminal_count - start)
        chunk = build_terminal_records(plan, bundles, limits=limits, start=start, count=chunk_count)
        try:
            with engine.begin() as connection:
                _set_local_timeouts(connection, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
                _open_terminal_chunk(connection, chunk, batch_size)
            with engine.begin() as connection:
                _set_local_timeouts(connection, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
                _close_terminal_chunk(connection, chunk, batch_size)
        except Exception:
            raise FixtureDatabaseError(f"terminal fixture chunk {start}..{start + chunk_count} failed or has an unknown COMMIT; stop for read-only reconciliation") from None
    queued = build_queued_records(plan)
    try:
        with engine.begin() as connection:
            _set_local_timeouts(connection, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=statement_timeout_ms)
            _execute_batches(connection, Job.__table__, queued, batch_size)
    except Exception:
        raise FixtureDatabaseError("queued fixture insert failed or COMMIT is unknown; no retry was attempted") from None
    return capture_fixture_snapshot(engine, plan)


def capture_fixture_snapshot(engine: Engine, plan: Mapping[str, Any]) -> dict[str, Any]:
    """Read actual fixture rows after commit and return a secret-free normalized hash."""
    validate_fixture_plan(dict(plan))
    ids = _fixture_ids()
    plan_job_ids = [UUID(item["id"]) for item in (*plan["terminal_jobs"], *plan["queued_jobs"])]
    try:
        with engine.connect() as connection:
            database_identity = database_identity_from_connection(connection)
            outcomes = dict(connection.execute(text(
                "SELECT status || ':' || coalesce(failure_reason, 'NONE'), count(*) FROM public.jobs "
                "WHERE id=ANY(:ids) GROUP BY status, failure_reason"
            ), {"ids": plan_job_ids}).all())
            table_queries = {
                "users": ("users", "id", ids["user_ids"]),
                "workers": ("workers", "id", ids["worker_ids"]),
                "listings": ("gpu_listings", "id", ids["listing_ids"]),
                "jobs": ("jobs", "id", plan_job_ids),
                "attempts": ("execution_attempts", "job_id", [UUID(item["id"]) for item in plan["terminal_jobs"]]),
                "allocations": ("allocations", "job_id", plan_job_ids),
                "outbox": ("execution_outbox", "attempt_id", [UUID(fixture_id("attempt", i)) for i in range(len(plan["terminal_jobs"]))]),
                "references": ("simulation_references", "job_id", [UUID(item["id"]) for item in plan["terminal_jobs"]]),
                "inbox": ("result_inbox", "bound_job_id", [UUID(item["id"]) for item in plan["terminal_jobs"]]),
                "signed_results": ("signed_results", "job_id", [UUID(item["id"]) for item in plan["terminal_jobs"]]),
                "contributions": ("job_reputation_contributions", "job_id", [UUID(item["id"]) for item in plan["terminal_jobs"]]),
                "reputation_aggregates": ("worker_reputation_aggregates", "worker_id", [UUID(item["id"]) for item in plan["workers"]]),
            }
            row_counts = {}
            total_row_counts = {}
            for name, (table, column, values) in table_queries.items():
                row_counts[name] = connection.execute(text(f"SELECT count(*) FROM public.{table} WHERE {column}=ANY(:ids)"), {"ids": values}).scalar_one()
                total_row_counts[name] = connection.execute(text(f"SELECT count(*) FROM public.{table}")).scalar_one()
            refs = [dict(row) for row in connection.execute(text(
                "SELECT j.id::text AS job_id, j.client_id::text AS client_id, j.worker_id::text AS worker_id, "
                "j.listing_id::text AS listing_id, j.status, j.failure_reason, r.seed_value, r.algorithm_version, "
                "r.expected_outcome, r.expected_failure_reason, r.expected_digest, j.requested_gpu_count, j.duration_seconds "
                "FROM public.jobs j JOIN public.simulation_references r ON r.job_id=j.id WHERE j.id=ANY(:ids) ORDER BY j.id"
            ), {"ids": [UUID(item["id"]) for item in plan["terminal_jobs"]]}).mappings()]
            workload_queries = {
                "users": (
                    "SELECT u.id::text AS user_id, u.login_name, u.status, ur.role_code "
                    "FROM public.users u JOIN public.user_roles ur ON ur.user_id=u.id "
                    "WHERE u.id=ANY(:ids) ORDER BY u.id, ur.role_code",
                    {"ids": ids["user_ids"]},
                ),
                "workers": (
                    "SELECT id::text AS worker_id, user_id::text AS user_id, role_code, display_name, "
                    "security_hold, security_hold_version FROM public.workers WHERE id=ANY(:ids) ORDER BY id",
                    {"ids": ids["worker_ids"]},
                ),
                "listings": (
                    "SELECT id::text AS listing_id, worker_id::text AS worker_id, gpu_model, vram_gb, "
                    "total_gpu_count, allocated_gpu_count, status, mock_price_per_hour::text AS mock_price_per_hour "
                    "FROM public.gpu_listings WHERE id=ANY(:ids) ORDER BY id",
                    {"ids": ids["listing_ids"]},
                ),
                "jobs": (
                    "SELECT id::text AS job_id, client_id::text AS client_id, client_role, "
                    "listing_id::text AS listing_id, worker_id::text AS worker_id, requested_gpu_count, "
                    "duration_seconds, status, failure_reason, enqueue_seq "
                    "FROM public.jobs WHERE id=ANY(:ids) ORDER BY id",
                    {"ids": plan_job_ids},
                ),
                "attempts": (
                    "SELECT attempt_id::text AS attempt_id, job_id::text AS job_id, settlement_state, "
                    "settlement_version, settlement_operation_id::text AS settlement_operation_id, settlement_kind, "
                    "settlement_inbox_id::text AS settlement_inbox_id, settlement_result_id::text AS settlement_result_id, "
                    "settlement_rejection_code, settlement_closed_as, settlement_unresolved_reason "
                    "FROM public.execution_attempts WHERE job_id=ANY(:ids) ORDER BY job_id",
                    {"ids": [UUID(item["id"]) for item in plan["terminal_jobs"]]},
                ),
                "allocations": (
                    "SELECT job_id::text AS job_id, listing_id::text AS listing_id, gpu_count, state "
                    "FROM public.allocations WHERE job_id=ANY(:ids) ORDER BY job_id",
                    {"ids": plan_job_ids},
                ),
                "outbox": (
                    "SELECT event_id::text AS event_id, attempt_id::text AS attempt_id, event_type, state, "
                    "delivery_attempts, lease_version, repair_version, repair_count "
                    "FROM public.execution_outbox WHERE attempt_id=ANY(:ids) ORDER BY attempt_id",
                    {"ids": [UUID(fixture_id("attempt", i)) for i in range(len(plan["terminal_jobs"]))]},
                ),
                "inbox": (
                    "SELECT id::text AS inbox_id, result_id::text AS result_id, "
                    "claimed_job_id::text AS claimed_job_id, claimed_attempt_id::text AS claimed_attempt_id, "
                    "bound_job_id::text AS bound_job_id, bound_attempt_id::text AS bound_attempt_id, state, rejection_code "
                    "FROM public.result_inbox WHERE bound_job_id=ANY(:ids) ORDER BY bound_job_id",
                    {"ids": [UUID(item["id"]) for item in plan["terminal_jobs"]]},
                ),
                "signed_results": (
                    "SELECT result_id::text AS result_id, job_id::text AS job_id, attempt_id::text AS attempt_id, "
                    "worker_id::text AS worker_id, listing_id::text AS listing_id, schema_version, outcome, "
                    "failure_reason, result_digest FROM public.signed_results WHERE job_id=ANY(:ids) ORDER BY job_id",
                    {"ids": [UUID(item["id"]) for item in plan["terminal_jobs"]]},
                ),
                "contributions": (
                    "SELECT job_id::text AS job_id, worker_id::text AS worker_id, initial_category, "
                    "effective_category, corrected_by_dispute_id::text AS corrected_by_dispute_id, correction_version "
                    "FROM public.job_reputation_contributions WHERE job_id=ANY(:ids) ORDER BY job_id",
                    {"ids": [UUID(item["id"]) for item in plan["terminal_jobs"]]},
                ),
                "reputation_aggregates": (
                    "SELECT worker_id::text AS worker_id, successful_jobs, worker_fault_jobs "
                    "FROM public.worker_reputation_aggregates WHERE worker_id=ANY(:ids) ORDER BY worker_id",
                    {"ids": [UUID(item["id"]) for item in plan["workers"]]},
                ),
            }
            workload_rows = {
                name: [dict(row) for row in connection.execute(text(query), params).mappings()]
                for name, (query, params) in workload_queries.items()
            }
            workload_rows["references"] = refs
    except Exception:
        raise FixtureDatabaseError("fixture snapshot read failed; connection details are redacted") from None
    if len(refs) != plan["counts"]["terminal_jobs"]:
        raise FixtureDatabaseError("materialized fixture reference graph is incomplete")
    _validate_fixture_inventory(plan, row_counts, total_row_counts, workload_rows["listings"])
    summary = normalized_snapshot_summary(
        plan=plan,
        database_identity=database_identity,
        outcome_counts=outcomes,
        row_counts=row_counts,
        reference_rows=refs,
        workload_rows=workload_rows,
    )
    return {"schema": "perf736.fixture-snapshot.v1", "sha256": normalized_fixture_snapshot_sha256(summary), "summary": summary}
