from __future__ import annotations

import base64
import asyncio
import csv
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import httpx

import pytest
from benchmarks.perf736.fixture_attestation import process_start_identity
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy.engine import make_url

from benchmarks.perf736.fixture_provisioner import (
    assert_disposable_target,
    build_active_worker_manifest,
    build_identity_records,
    build_terminal_records,
    build_signed_result_v1,
    fixture_id,
    load_signer_source,
    normalized_fixture_snapshot_sha256,
    normalized_snapshot_summary,
    validate_fixture_plan,
    write_private_json,
)
from benchmarks.perf736 import fixture_database
from benchmarks.perf736.fixture_database import FixtureDatabaseError, _close_terminal_chunk

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "a" * 40
EPOCH = "2026-12-01T00:00:00.000Z"
TEST_BOUNDS = {"max_bytes": 16_384, "max_depth": 4}


def plan(tmp_path: Path, dataset: str = "SCA-1X") -> dict[str, object]:
    path = tmp_path / "fixture-plan.json"
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import { writeFile } from 'node:fs/promises'; import { buildFixturePlan } from './benchmarks/perf736/fixture-plan.mjs'; "
            f"await writeFile({json.dumps(str(path))}, JSON.stringify(buildFixturePlan({json.dumps(dataset)}, "
            f"{{sourceRevision:{json.dumps(SOURCE)},fixtureEpochUtc:{json.dumps(EPOCH)}}})));",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_fixture_plan_matches_exact_deterministic_dataset(tmp_path: Path) -> None:
    value = plan(tmp_path)
    assert validate_fixture_plan(value) is value
    assert value["counts"] == {
        "clients": 552,
        "admins": 37,
        "workers": 200,
        "active_workers": 147,
        "listings": 600,
        "terminal_jobs": 12_000,
        "queued_jobs": 600,
    }


def test_fixture_plan_rejects_changed_ownership_even_with_recomputed_hash(tmp_path: Path) -> None:
    value = plan(tmp_path)
    value["listings"][0]["worker_id"] = value["workers"][1]["id"]
    without_hash = {key: item for key, item in value.items() if key != "plan_sha256"}
    value["plan_sha256"] = hashlib.sha256(
        json.dumps(without_hash, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    with pytest.raises(ValueError, match="deterministic|ownership"):
        validate_fixture_plan(value)


def test_disposable_target_requires_exact_local_db_owner_confirmation() -> None:
    url = make_url("postgresql+psycopg://gpu_marketplace:secret@127.0.0.1:55432/gpu_marketplace_perf736_test_a1")
    assert_disposable_target(
        url,
        expected_database="gpu_marketplace_perf736_test_a1",
        expected_role="gpu_marketplace",
        current_database="gpu_marketplace_perf736_test_a1",
        current_role="gpu_marketplace",
        confirmation="gpu_marketplace_perf736_test_a1",
    )


@pytest.mark.parametrize(
    ("url", "database", "expected_role", "current_role", "confirmation"),
    [
        ("postgresql://owner:pw@127.0.0.1:55432/gpu_marketplace", "gpu_marketplace", "owner", "owner", "gpu_marketplace"),
        ("postgresql://gpm_api_app:pw@127.0.0.1:55432/gpu_marketplace_perf736_test_a1", "gpu_marketplace_perf736_test_a1", "gpm_api_app", "gpm_api_app", "gpu_marketplace_perf736_test_a1"),
        ("postgresql://owner:pw@example.test:55432/gpu_marketplace_perf736_test_a1", "gpu_marketplace_perf736_test_a1", "owner", "owner", "gpu_marketplace_perf736_test_a1"),
        ("postgresql://owner:pw@127.0.0.1:55432/gpu_marketplace_perf736_test_a1", "gpu_marketplace_perf736_test_a1", "owner", "owner", "wrong"),
    ],
)
def test_disposable_target_rejects_unsafe_target(
    url: str, database: str, expected_role: str, current_role: str, confirmation: str
) -> None:
    with pytest.raises(ValueError):
        assert_disposable_target(
            make_url(url),
            expected_database=database,
            expected_role=expected_role,
            current_database=database,
            current_role=current_role,
            confirmation=confirmation,
        )


def test_signer_source_must_exactly_cover_the_active_worker_set(tmp_path: Path) -> None:
    worker_id = UUID(fixture_id("worker", 0))
    key_id = UUID(fixture_id("key", 0))
    key = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"perf736 test key").digest())
    public_key = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    encoded = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    source = tmp_path / "signer-source.json"
    source.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "bundles": [
                    {
                        "worker_id": str(worker_id),
                        "key_id": str(key_id),
                        "public_key_raw": encoded(public_key),
                        "private_key_seed": encoded(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())),
                        "registration_outcome": "REGISTERED",
                    }
                ],
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    parsed = load_signer_source(source, expected_worker_ids=(worker_id,))
    assert tuple(item.worker_id for item in parsed) == (worker_id,)
    with pytest.raises(ValueError):
        load_signer_source(source, expected_worker_ids=(UUID(fixture_id("worker", 1)),))


def test_signed_fixture_result_is_canonical_and_verifies_under_supplied_bounds() -> None:
    worker_id = UUID(fixture_id("worker", 0))
    key_id = UUID(fixture_id("key", 0))
    job_id = UUID(fixture_id("terminal-job", 0))
    listing_id = UUID(fixture_id("listing", 0))
    attempt_id = UUID(fixture_id("attempt", 0))
    inbox_id = UUID(fixture_id("inbox", 0))
    result_id = UUID(fixture_id("result", 0))
    key = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"perf736 valid fixture key").digest())
    result = build_signed_result_v1(
        key=key,
        key_id=key_id,
        result_id=result_id,
        job_id=job_id,
        attempt_id=attempt_id,
        worker_id=worker_id,
        listing_id=listing_id,
        outcome="SUCCESS",
        failure_reason=None,
        result_digest="sha256:" + "b" * 64,
        finished_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        inbox_id=inbox_id,
        limits=TEST_BOUNDS,
    )
    assert result.verified_receipt.result_id == result_id
    assert result.verified_receipt.outcome == "SUCCESS"
    assert hashlib.sha256(result.original_envelope_raw).digest() == result.binding.envelope_sha256


def test_normalized_snapshot_is_stable_across_ephemeral_signing_key_ids() -> None:
    value = {
        "schema": "perf736.fixture-snapshot.v1",
        "plan_sha256": "f" * 64,
        "counts": {"users": 736, "jobs": 12_600},
        "records": [
            {
                "job_id": fixture_id("terminal-job", 0),
                "outcome": "SUCCESS",
                "result_digest": "sha256:" + "b" * 64,
                "key_id": fixture_id("key", 0),
                "signature_sha256": "1" * 64,
            }
        ],
    }
    first = normalized_fixture_snapshot_sha256(value)
    value["records"][0]["key_id"] = fixture_id("key", 1)
    value["records"][0]["signature_sha256"] = "2" * 64
    assert normalized_fixture_snapshot_sha256(value) == first
    value["records"][0]["outcome"] = "FAILED"
    assert normalized_fixture_snapshot_sha256(value) != first


def test_private_artifacts_are_external_owner_only_and_never_overwritten(tmp_path: Path) -> None:
    output = tmp_path / "private-token-inventory.json"
    write_private_json(output, {"token": "unit-only"}, repository_root=ROOT)
    assert json.loads(output.read_text(encoding="utf-8")) == {"token": "unit-only"}
    if os.name == "posix":
        assert output.stat().st_mode & 0o777 == 0o600
    else:
        acl = subprocess.run(["icacls.exe", str(output)], check=True, capture_output=True, text=True).stdout
        whoami = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"], check=True, capture_output=True, text=True).stdout
        current_account = next(csv.reader(whoami.splitlines()))[0]
        acl_entries = [line.strip() for line in acl.splitlines() if ":" in line and "(" in line and ")" in line]
        assert len(acl_entries) == 1 and current_account.casefold() in acl_entries[0].casefold() and "(F)" in acl_entries[0]
    with pytest.raises(ValueError, match="new"):
        write_private_json(output, {"token": "replacement"}, repository_root=ROOT)


def test_terminal_fixture_close_releases_allocation_by_terminal_job_identity() -> None:
    from datetime import datetime, timezone
    from uuid import uuid4

    job_id, inbox_id, event_id = uuid4(), uuid4(), uuid4()
    terminal_at = datetime(2026, 12, 10, tzinfo=timezone.utc)

    class ConnectionSpy:
        def __init__(self):
            self.calls = []

        def execute(self, statement, parameters=None):
            self.calls.append((str(statement), parameters))

    connection = ConnectionSpy()
    chunk = {
        "settlement_intents": [{"job_id": job_id, "inbox_id": inbox_id, "opened_at": terminal_at}],
        "jobs_terminal": [{"id": job_id, "status": "COMPLETED", "terminal_at": terminal_at, "failure_reason": None}],
        "outbox_rows": [{"event_id": event_id}],
        "contributions": [],
        "signed_results": [],
    }

    _close_terminal_chunk(connection, chunk, 1)

    allocation_sql, allocation_parameters = next(
        call for call in connection.calls if "UPDATE public.allocations" in call[0]
    )
    assert "WHERE job_id=:job_id" in allocation_sql
    assert allocation_parameters == [{"job_id": job_id, "released_at": terminal_at}]


def test_fixture_seed_refuses_existing_fixture_ids_without_mutating_them() -> None:
    from uuid import uuid4

    fixture_id_value = uuid4()
    calls = []

    class Result:
        def first(self):
            return (fixture_id_value,)

    class ConnectionSpy:
        def execute(self, statement, parameters=None):
            calls.append((str(statement), parameters))
            return Result()

    with pytest.raises(FixtureDatabaseError, match="fresh disposable database"):
        fixture_database._require_fixture_ids_absent(
            ConnectionSpy(), "jobs", "id", [fixture_id_value]
        )

    assert len(calls) == 1
    assert calls[0][0].lstrip().startswith("SELECT")


def test_identity_records_preserve_roles_worker_state_and_listing_capacity(tmp_path: Path) -> None:
    value = plan(tmp_path)
    records = build_identity_records(value, password_hash="scrypt$test-only")
    assert len(records["users"]) == 552 + 37 + 200
    assert len(records["workers"]) == 200
    assert len(records["listings"]) == 600
    assert [row["status"] for row in records["listings"]] == ["ACTIVE"] * 600
    by_login = {row["login_name"]: row for row in records["users"]}
    assert by_login["perf736-worker-0001"]["status"] == "ACTIVE"
    assert by_login["perf736-worker-0148"]["status"] == "DISABLED"
    assert all(row["total_gpu_count"] == 4 and row["allocated_gpu_count"] == 0 for row in records["listings"])
    assert all(row["gpu_model"] and row["vram_gb"] > 0 for row in records["listings"])
    reserved = next(item for item in value["listings"] if item["reserved_for_worker_price_edit"])
    listing_rows = {str(row["id"]): row for row in records["listings"]}
    assert listing_rows[reserved["id"]]["mock_price_per_hour"] == Decimal("12.50")
    assert reserved["worker_price_edit_value"] == "13.50"
    assert build_active_worker_manifest(value)["worker_ids"] == [item["id"] for item in value["workers"] if item["active_test_worker"]]


def test_snapshot_digest_changes_when_listing_or_queued_job_state_changes(tmp_path: Path) -> None:
    fixture_plan = plan(tmp_path)
    row_counts = {"listings": 1, "jobs": 1}
    workload_rows = {
        "listings": [{
            "listing_id": fixture_plan["listings"][0]["id"],
            "worker_id": fixture_plan["listings"][0]["worker_id"],
            "status": "ACTIVE",
            "mock_price_per_hour": "12.50",
            "total_gpu_count": 4,
            "allocated_gpu_count": 0,
        }],
        "jobs": [{
            "job_id": fixture_plan["queued_jobs"][0]["id"],
            "client_id": fixture_plan["queued_jobs"][0]["client_id"],
            "worker_id": fixture_plan["queued_jobs"][0]["worker_id"],
            "listing_id": fixture_plan["queued_jobs"][0]["listing_id"],
            "status": "QUEUED",
            "requested_gpu_count": fixture_plan["queued_jobs"][0]["gpu_count"],
            "duration_seconds": fixture_plan["queued_jobs"][0]["duration_seconds"],
            "enqueue_seq": 1,
        }],
    }

    def digest(rows: dict[str, list[dict[str, object]]]) -> str:
        summary = normalized_snapshot_summary(
            plan=fixture_plan,
            database_identity={
                "database_name": "gpu_marketplace_perf736_test_unit",
                "server_instance_sha256": "a" * 64,
                "database_lineage_sha256": "c" * 64,
            },
            outcome_counts={},
            row_counts=row_counts,
            reference_rows=[],
            workload_rows=rows,
        )
        return normalized_fixture_snapshot_sha256(summary)

    original = digest(workload_rows)
    changed_listing = {key: [dict(row) for row in rows] for key, rows in workload_rows.items()}
    changed_listing["listings"][0]["mock_price_per_hour"] = "13.50"
    assert digest(changed_listing) != original
    changed_listing["listings"][0]["mock_price_per_hour"] = "12.50"
    changed_listing["listings"][0]["status"] = "PAUSED"
    assert digest(changed_listing) != original

    changed_dimensions = {key: [dict(row) for row in rows] for key, rows in workload_rows.items()}
    changed_dimensions["jobs"][0]["requested_gpu_count"] = int(changed_dimensions["jobs"][0]["requested_gpu_count"]) + 1
    assert digest(changed_dimensions) != original

    other_database_identity = normalized_snapshot_summary(
        plan=fixture_plan,
        database_identity={
            "database_name": "gpu_marketplace_perf736_test_unit",
            "server_instance_sha256": "b" * 64,
            "database_lineage_sha256": "d" * 64,
        },
        outcome_counts={},
        row_counts=row_counts,
        reference_rows=[],
        workload_rows=workload_rows,
    )
    assert normalized_fixture_snapshot_sha256(other_database_identity) != original
    changed_owner = {key: [dict(row) for row in rows] for key, rows in workload_rows.items()}
    changed_owner["jobs"][0]["client_id"] = fixture_plan["client_accounts"][1]["user_id"]
    assert digest(changed_owner) != original


def test_terminal_graph_records_rederive_protected_reference_and_valid_v1_evidence(tmp_path: Path) -> None:
    from gpu_marketplace.jobs.reference import create_simulation_reference

    value = plan(tmp_path)
    worker_id = UUID(value["terminal_jobs"][0]["worker_id"])
    private = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"perf736 terminal graph key").digest())
    key_id = UUID(fixture_id("key", 0))
    bundle = SimpleNamespace(worker_id=worker_id, key_id=key_id, private_key_raw=private.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    ))
    chunk = build_terminal_records(value, (bundle,), limits=TEST_BOUNDS, start=0, count=1)
    job = value["terminal_jobs"][0]
    reference = create_simulation_reference(
        job_id=UUID(job["id"]), listing_id=UUID(job["listing_id"]), worker_id=worker_id,
        requested_gpu_count=job["gpu_count"], duration_seconds=job["duration_seconds"],
    )
    assert chunk["references"][0]["expected_digest"] == reference.expected_digest
    assert chunk["references"][0]["expected_outcome"] == reference.expected_outcome
    assert chunk["jobs_terminal"][0]["status"] == ("COMPLETED" if reference.expected_outcome == "SUCCESS" else "FAILED")
    assert chunk["signed_results"][0]["original_envelope_raw"] == chunk["inbox_rows"][0]["original_envelope_raw"]
    assert chunk["signed_results"][0]["key_id"] == key_id
    assert chunk["verified_receipts"][0].result_id == chunk["signed_results"][0]["result_id"]


def test_actor_inventory_uses_login_me_and_existing_role_read_routes(tmp_path: Path) -> None:
    from benchmarks.perf736.actor_token_inventory import authenticate_test_cohort

    value = plan(tmp_path)
    issued: dict[str, dict[str, str]] = {}
    reputation_reads: list[tuple[str, str]] = []
    client_job_reads: list[str] = []
    admin_dashboard_reads: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/login":
            body = json.loads(request.content)
            role, identity = next(
                (role, item)
                for role in ("CLIENT", "WORKER", "ADMIN")
                for item in (
                    value["client_accounts"] if role == "CLIENT" else
                    [row for row in value["workers"] if row["active_test_worker"]] if role == "WORKER" else
                    value["admin_accounts"]
                )
                if item["login_name"] == body["login_name"]
            )
            user = {"id": identity["user_id"], "login_name": identity["login_name"], "role": role}
            token = f"unit-only-token-{identity['user_id']}-never-a-runtime-credential"
            issued[token] = user
            return httpx.Response(200, json={"access_token": token, "expires_in": 900, "user": user})
        if request.url.path == "/api/v1/auth/me":
            token = request.headers["authorization"].removeprefix("Bearer ")
            return httpx.Response(200, json=issued[token])
        if request.url.path in {"/api/v1/gpu-listings", "/api/v1/jobs"}:
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        terminal_job_id = value["terminal_jobs"][0]["id"]
        client_job_routes = {
            f"/api/v1/jobs/{terminal_job_id}",
            f"/api/v1/jobs/{terminal_job_id}/signed-result",
        }
        if request.url.path in client_job_routes:
            token = request.headers["authorization"].removeprefix("Bearer ")
            if issued[token]["role"] != "CLIENT":
                return httpx.Response(403)
            client_job_reads.append(request.url.path)
            return httpx.Response(200, json={})
        if request.url.path == "/api/v1/dashboard/admin":
            token = request.headers["authorization"].removeprefix("Bearer ")
            if issued[token]["role"] != "ADMIN":
                return httpx.Response(403)
            admin_dashboard_reads.append(token)
            return httpx.Response(200, json={})
        if request.url.path.startswith("/api/v1/workers/") and request.url.path.endswith("/reputation"):
            token = request.headers["authorization"].removeprefix("Bearer ")
            worker_id = request.url.path.split("/")[-2]
            reputation_reads.append((issued[token]["role"], worker_id))
            return httpx.Response(200, json={"worker_id": worker_id})
        return httpx.Response(404)

    result = asyncio.run(
        authenticate_test_cohort(
            value,
            fixture_sha256="f" * 64,
            base_urls=["http://api:8000"],
            fixture_attestation={
                "schema": "perf736.disposable-api-attestation.v2",
                "state": "CLEAN",
                "attestation_id": "fixture-test-attestation",
                "fixture_plan_sha256": value["plan_sha256"],
                "fixture_snapshot_sha256": "f" * 64,
                "dirty_marker": os.path.abspath("fixture-test-attestation.json.dirty"),
                "database_identity": {
                    "database_name": "gpu_marketplace_perf736_test_fixture",
                    "server_instance_sha256": "1" * 64,
                    "database_lineage_sha256": "2" * 64,
                },
                "replicas": [{"base_url": "http://api:8000", "pid": os.getpid(), "process_start_identity": process_start_identity(os.getpid()), "database_instance_sha256": "1" * 64}],
            },
            attestation_sha256="2" * 64,
            password="disposable-unit-password",
            timeout_seconds=1.0,
            login_concurrency=2,
            minimum_token_runway_seconds=720,
            transport=httpx.MockTransport(handler),
        )
    )
    assert result["smoke"]["login_and_me_verified"] == {"CLIENT": 552, "WORKER": 147, "ADMIN": 37}
    assert all(len(result["accounts"][role]) == count for role, count in {"CLIENT": 552, "WORKER": 147, "ADMIN": 37}.items())
    assert result["smoke"]["read_route_statuses"] == {"CLIENT": [200, 200, 200], "WORKER": [200, 200, 200], "ADMIN": [200, 200, 200]}
    terminal_job_id = value["terminal_jobs"][0]["id"]
    assert client_job_reads == [
        f"/api/v1/jobs/{terminal_job_id}",
        f"/api/v1/jobs/{terminal_job_id}/signed-result",
    ]
    assert len(admin_dashboard_reads) == 1
    assert issued[admin_dashboard_reads[0]]["role"] == "ADMIN"
    worker_ids = [row["id"] for row in value["workers"] if row["active_test_worker"]]
    assert ("WORKER", worker_ids[0]) in reputation_reads
    assert ("ADMIN", worker_ids[0]) in reputation_reads
    assert [account["review_targets"] for account in result["accounts"]["ADMIN"]] == [
        [{"kind": "reputation", "worker_id": worker_id}] for worker_id in worker_ids[:37]
    ]
