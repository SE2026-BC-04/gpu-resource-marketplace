"""Read-only native PostgreSQL correctness snapshot for PERF-736-V1."""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from phase2a_acceptance_support import SnapshotQuery, capture_committed_snapshot


ORACLE_QUERIES = {
    "capacity_consistent": SnapshotQuery(
        """SELECT count(*) FROM gpu_listings gl
           WHERE gl.allocated_gpu_count <> COALESCE((
             SELECT sum(a.gpu_count) FROM allocations a
             WHERE a.listing_id = gl.id AND a.state = 'ACTIVE'
           ), 0)
           OR gl.allocated_gpu_count < 0
           OR gl.allocated_gpu_count > gl.total_gpu_count"""
    ),
    "allocation_unique": SnapshotQuery(
        """SELECT count(*) FROM (
             SELECT job_id FROM allocations GROUP BY job_id HAVING count(*) > 1
           ) violations"""
    ),
    "release_counter_consistent": SnapshotQuery(
        """SELECT
             (SELECT count(*) FROM allocations a JOIN jobs j ON j.id = a.job_id
              WHERE (a.state = 'ACTIVE' AND j.status IN ('COMPLETED','FAILED','CANCELLED'))
                 OR (a.state = 'RELEASED' AND j.status IN ('QUEUED','RUNNING')))
             +
             (SELECT count(*) FROM gpu_listings gl
              WHERE gl.allocated_gpu_count <> COALESCE((
                SELECT sum(a.gpu_count) FROM allocations a
                WHERE a.listing_id = gl.id AND a.state = 'ACTIVE'
              ), 0))"""
    ),
    "settlement_unique_and_aggregate_consistent": SnapshotQuery(
        """SELECT
             (SELECT count(*) FROM (
                SELECT job_id FROM job_reputation_contributions
                GROUP BY job_id HAVING count(*) > 1
              ) duplicates)
             +
             (SELECT count(*) FROM workers w
              LEFT JOIN worker_reputation_aggregates a ON a.worker_id = w.id
              WHERE COALESCE(a.successful_jobs, 0) <> (
                SELECT count(*) FROM job_reputation_contributions c
                WHERE c.worker_id = w.id AND c.effective_category = 'SUCCESS'
              ) OR COALESCE(a.worker_fault_jobs, 0) <> (
                SELECT count(*) FROM job_reputation_contributions c
                WHERE c.worker_id = w.id AND c.effective_category = 'WORKER_FAULT'
              ))"""
    ),
    "terminal_graph_consistent": SnapshotQuery(
        """SELECT count(*) FROM jobs j
           LEFT JOIN allocations a ON a.job_id = j.id
           LEFT JOIN execution_attempts ea ON ea.job_id = j.id
           LEFT JOIN signed_results sr ON sr.job_id = j.id
           WHERE (a.id IS NOT NULL AND (a.listing_id <> j.listing_id OR a.gpu_count <> j.requested_gpu_count))
              OR (j.status = 'QUEUED' AND (a.id IS NOT NULL OR ea.attempt_id IS NOT NULL))
              OR (j.status = 'RUNNING' AND (a.state IS DISTINCT FROM 'ACTIVE' OR ea.attempt_id IS NULL))
              OR (j.status IN ('COMPLETED','FAILED') AND
                  (a.state IS DISTINCT FROM 'RELEASED' OR ea.attempt_id IS NULL OR
                   (j.failure_reason = 'SYSTEM_FAULT' AND sr.result_id IS NOT NULL) OR
                   (j.status = 'COMPLETED' AND (j.failure_reason IS NOT NULL OR sr.outcome IS DISTINCT FROM 'SUCCESS')) OR
                   (j.status = 'FAILED' AND j.failure_reason IN ('JOB_FAULT','WORKER_FAULT') AND
                     (sr.outcome IS DISTINCT FROM 'FAILED' OR sr.failure_reason IS DISTINCT FROM j.failure_reason))))
              OR (j.status = 'CANCELLED' AND (a.id IS NOT NULL OR ea.attempt_id IS NOT NULL OR sr.result_id IS NOT NULL))"""
    ),
}


def build_oracle_report(
    snapshot: Any,
    *,
    source_revision: str,
    expected_alembic_revision: str,
    observed_alembic_revision: str,
    fixture_sha256: str,
) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{40}", source_revision):
        raise ValueError("source revision must be a full SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", fixture_sha256):
        raise ValueError("fixture snapshot hash must be SHA-256")
    if not expected_alembic_revision or observed_alembic_revision != expected_alembic_revision:
        raise ValueError("database Alembic revision does not match the explicitly expected revision")
    checks = {}
    for name in ORACLE_QUERIES:
        rows = snapshot.rows.get(name)
        if rows is None or len(rows) != 1 or len(rows[0]) != 1 or not isinstance(rows[0][0], int):
            raise ValueError(f"native snapshot is incomplete for {name}")
        checks[name] = rows[0][0]
    return {
        "schema": "perf736.oracle.v1",
        "evidence_source": "native_postgres_read_only_snapshot",
        "source_revision": source_revision,
        "expected_alembic_revision": expected_alembic_revision,
        "observed_alembic_revision": observed_alembic_revision,
        "fixture_sha256": fixture_sha256,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
    }


def collect_oracle_report(
    engine: Engine,
    *,
    source_revision: str,
    expected_alembic_revision: str,
    fixture_sha256: str,
) -> dict[str, Any]:
    queries = {
        "observed_alembic_revision": SnapshotQuery("SELECT version_num FROM alembic_version"),
        **ORACLE_QUERIES,
    }
    snapshot = capture_committed_snapshot(engine, queries)
    revision_rows = snapshot.rows["observed_alembic_revision"]
    if len(revision_rows) != 1 or len(revision_rows[0]) != 1:
        raise ValueError("database must report exactly one Alembic revision")
    report = build_oracle_report(
        snapshot,
        source_revision=source_revision,
        expected_alembic_revision=expected_alembic_revision,
        observed_alembic_revision=str(revision_rows[0][0]),
        fixture_sha256=fixture_sha256,
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--expected-alembic-revision", required=True)
    parser.add_argument("--fixture-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    database_url = os.environ.get("PERF736_ORACLE_DATABASE_URL")
    if not database_url:
        parser.error("PERF736_ORACLE_DATABASE_URL must be supplied through the protected environment")
    engine = create_engine(database_url, echo=False, pool_pre_ping=True)
    try:
        report = collect_oracle_report(
            engine,
            source_revision=args.source_revision,
            expected_alembic_revision=args.expected_alembic_revision,
            fixture_sha256=args.fixture_sha256,
        )
    finally:
        engine.dispose()
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, sort_keys=True)
        output.write("\n")
    os.chmod(args.output, 0o600)
    print(json.dumps({"schema": report["schema"], "captured_at_utc": report["captured_at_utc"], "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
