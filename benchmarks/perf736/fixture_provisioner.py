"""Disposable PERF-736 fixture primitives.

The database writer in this module is intended to run only with an explicitly
confirmed fixture-owner connection against a fresh ``gpu_marketplace_perf736``
database. Runtime roles are never used for fixture writes. Signing keys and
actor tokens are inputs/outputs outside the source tree and are never logged.
"""
from __future__ import annotations

import base64
import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Sequence
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from rfc8785 import dumps as jcs_dumps
from sqlalchemy.engine import URL
from sqlalchemy import text

from gpu_marketplace.result_verification.verifier_v1 import (
    SIGNED_RESULT_V1_PREFIX,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import SIGNATURE_ENCODING


_COUNTS = {
    "SCA-1X": {"clients": 552, "admins": 37, "workers": 200, "active_workers": 147, "listings": 600, "terminal_jobs": 12_000, "queued_jobs": 600},
    "SCA-5X": {"clients": 552, "admins": 37, "workers": 1_000, "active_workers": 147, "listings": 3_000, "terminal_jobs": 60_000, "queued_jobs": 3_000},
}
_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_SOURCE_SHA = re.compile(r"[0-9a-f]{40}\Z")
_HASH_SHA = re.compile(r"[0-9a-f]{64}\Z")
_DISPOSABLE_DB = re.compile(r"gpu_marketplace_perf736_test_[a-z0-9]{1,16}\Z")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "postgres"})
_RUNTIME_ROLES = frozenset({"gpm_api_app", "gpm_manager_app", "gpm_purge_app", "gpm_provision_app"})
_NORMALIZE_DROP = frozenset({
    "access_token", "authorization", "envelope_sha256", "original_envelope_raw",
    "password", "password_hash", "private_key_seed", "signature", "signature_raw",
    "signature_sha256", "token", "key_id",
})


@dataclass(frozen=True, slots=True)
class SignedFixtureResult:
    """A generated envelope plus a receipt independently verified by the V1 verifier."""

    original_envelope_raw: bytes
    payload_jcs_raw: bytes
    signature_raw: bytes
    binding: TrustedInboxBindingV1
    verified_receipt: VerifiedV1Receipt
    key_id: UUID


def _hash32(value: str, salt: int) -> str:
    result = (0x811C9DC5 ^ salt) & 0xFFFFFFFF
    for byte in value.encode("ascii"):
        result ^= byte
        result = (result * 0x01000193) & 0xFFFFFFFF
    return f"{result:08x}"


def fixture_id(kind: str, ordinal: int, seed: int = 20261017) -> str:
    """Match the source-pinned UUIDv4-shaped identifier used by fixture-plan.mjs."""
    if not isinstance(kind, str) or not kind.isascii() or type(ordinal) is not int or ordinal < 0:
        raise ValueError("invalid deterministic fixture identity")
    source = f"{seed}|{kind}|{ordinal}"
    value = "".join(_hash32(source, salt) for salt in range(4))
    return f"{value[:8]}-{value[8:12]}-4{value[13:16]}-a{value[17:20]}-{value[20:32]}"


def _canonical_hash(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validate_fixture_plan(plan: object) -> Mapping[str, Any]:
    """Validate counts, deterministic identities, ownership edges and the plan digest."""
    if type(plan) is not dict or plan.get("schema") != "perf736.fixture-plan.v1":
        raise ValueError("fixture plan schema is invalid")
    dataset = plan.get("dataset")
    expected = _COUNTS.get(dataset) if type(dataset) is str else None
    if expected is None or plan.get("profile") != "PERF-736-V1" or plan.get("seed") != 20261017:
        raise ValueError("fixture plan profile is invalid")
    source_revision = plan.get("source_revision")
    if type(source_revision) is not str or _SOURCE_SHA.fullmatch(source_revision) is None:
        raise ValueError("fixture plan source revision is invalid")
    epoch = plan.get("fixture_epoch_utc")
    if type(epoch) is not str or not epoch.endswith("Z"):
        raise ValueError("fixture plan epoch must be explicit UTC")
    try:
        datetime.fromisoformat(epoch[:-1] + "+00:00")
    except ValueError:
        raise ValueError("fixture plan epoch is invalid") from None
    if plan.get("counts") != expected:
        raise ValueError("fixture plan counts differ from the approved ADR-007 dataset")
    supplied_hash = plan.get("plan_sha256")
    if type(supplied_hash) is not str or _HASH_SHA.fullmatch(supplied_hash) is None:
        raise ValueError("fixture plan digest is invalid")
    unsigned = {key: value for key, value in plan.items() if key != "plan_sha256"}
    # JavaScript JSON.stringify preserves insertion order; all current fixture fields are ASCII.
    raw = json.dumps(unsigned, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != supplied_hash:
        raise ValueError("fixture plan digest does not match its contents")

    clients = plan.get("client_accounts")
    admins = plan.get("admin_accounts")
    workers = plan.get("workers")
    listings = plan.get("listings")
    terminal = plan.get("terminal_jobs")
    queued = plan.get("queued_jobs")
    collections = (clients, admins, workers, listings, terminal, queued)
    if any(type(value) is not list for value in collections):
        raise ValueError("fixture plan collections are invalid")
    if tuple(map(len, collections)) != (
        expected["clients"], expected["admins"], expected["workers"], expected["listings"],
        expected["terminal_jobs"], expected["queued_jobs"],
    ):
        raise ValueError("fixture plan collection count is invalid")
    for name, records, id_field in (("client", clients, "user_id"), ("admin", admins, "user_id")):
        for index, record in enumerate(records):
            if type(record) is not dict or record.get(id_field) != fixture_id(name, index):
                raise ValueError("fixture plan identity is not deterministic")
            expected_login = f"perf736-{name}-{index + 1:04d}" if name == "client" else f"perf736-admin-{index + 1:03d}"
            if record.get("login_name") != expected_login or record.get("role") != name.upper():
                raise ValueError("fixture plan account role or login is invalid")
    worker_ids: set[str] = set()
    for index, worker in enumerate(workers):
        if type(worker) is not dict or worker.get("id") != fixture_id("worker", index):
            raise ValueError("fixture plan Worker identity is not deterministic")
        if worker.get("user_id") != fixture_id("worker-user", index):
            raise ValueError("fixture plan Worker account identity is not deterministic")
        active = index < expected["active_workers"]
        if worker.get("active_test_worker") is not active or worker.get("status") != ("ACTIVE" if active else "DISABLED"):
            raise ValueError("fixture plan Worker status is invalid")
        worker_ids.add(worker["id"])
    for index, listing in enumerate(listings):
        worker_index = index // 3
        if (
            type(listing) is not dict
            or listing.get("id") != fixture_id("listing", index)
            or listing.get("worker_id") != fixture_id("worker", worker_index)
            or listing.get("status") != "ACTIVE"
            or listing.get("total_gpu_count") != 4
            or listing.get("allocated_gpu_count") != 0
        ):
            raise ValueError("fixture plan Listing ownership or capacity is invalid")
    active_ids = [fixture_id("worker", index) for index in range(expected["active_workers"])]
    client_ids = [fixture_id("client", index) for index in range(expected["clients"])]
    for index, job in enumerate(terminal):
        if (
            type(job) is not dict
            or job.get("id") != fixture_id("terminal-job", index)
            or job.get("client_id") != client_ids[index % len(client_ids)]
            or job.get("worker_id") != active_ids[index % len(active_ids)]
            or job.get("listing_id") != fixture_id("listing", (index % len(active_ids)) * 3)
            or job.get("gpu_count") not in (1, 2, 4)
            or job.get("duration_seconds") not in (2, 5, 10)
            or type(job.get("terminal_age_days")) is not int
            or not 1 <= job["terminal_age_days"] <= 7
        ):
            raise ValueError("fixture plan terminal Job ownership or retention age is invalid")
    for index, job in enumerate(queued):
        if (
            type(job) is not dict
            or job.get("id") != fixture_id("queued-job", index)
            or job.get("client_id") != client_ids[index % len(client_ids)]
            or job.get("worker_id") != active_ids[index % len(active_ids)]
            or job.get("listing_id") != fixture_id("listing", (index % len(active_ids)) * 3)
            or job.get("status") != "QUEUED"
            or job.get("allocated_gpu_count") != 0
            or job.get("gpu_count") not in (1, 2, 4)
            or job.get("duration_seconds") not in (2, 5, 10)
        ):
            raise ValueError("fixture plan queued Job ownership or submit dimensions are invalid")
    return plan


def build_identity_records(plan: Mapping[str, Any], *, password_hash: str) -> dict[str, list[dict[str, Any]]]:
    """Build source-pinned identity and Listing rows for the disposable fixture only."""
    validate_fixture_plan(dict(plan))
    if not isinstance(password_hash, str) or not password_hash.startswith("scrypt$") or len(password_hash) > 256:
        raise ValueError("a bounded application scrypt hash is required")
    users: list[dict[str, Any]] = []
    user_roles: list[dict[str, Any]] = []
    for account in (*plan["client_accounts"], *plan["admin_accounts"]):
        users.append({"id": UUID(account["user_id"]), "login_name": account["login_name"], "password_hash": password_hash, "status": "ACTIVE"})
        role = "CLIENT" if account in plan["client_accounts"] else "ADMIN"
        user_roles.append({"user_id": UUID(account["user_id"]), "role_code": role})
    workers = []
    listings = []
    aggregates = []
    worker_users = {worker["user_id"]: worker for worker in plan["workers"]}
    for worker in plan["workers"]:
        users.append({
            "id": UUID(worker["user_id"]),
            "login_name": worker["login_name"],
            "password_hash": password_hash,
            "status": "ACTIVE" if worker["active_test_worker"] else "DISABLED",
        })
        user_roles.append({"user_id": UUID(worker["user_id"]), "role_code": "WORKER"})
        workers.append({"id": UUID(worker["id"]), "user_id": UUID(worker["user_id"]), "role_code": "WORKER", "display_name": worker["login_name"]})
        aggregates.append({"worker_id": UUID(worker["id"]), "successful_jobs": 0, "worker_fault_jobs": 0})
    for listing in plan["listings"]:
        worker = next(item for item in plan["workers"] if item["id"] == listing["worker_id"])
        if worker_users.get(worker["user_id"]) is None:
            raise ValueError("Listing owner is not in the source-pinned Worker set")
        listings.append({
            "id": UUID(listing["id"]), "worker_id": UUID(listing["worker_id"]),
            "gpu_model": "PERF736-DISPOSABLE", "vram_gb": 16,
            "total_gpu_count": listing["total_gpu_count"], "allocated_gpu_count": 0,
            "status": listing["status"], "mock_price_per_hour": Decimal(listing["mock_price_per_hour"]),
        })
    return {"users": users, "user_roles": user_roles, "workers": workers, "listings": listings, "aggregates": aggregates}


def _fixture_time(plan: Mapping[str, Any], age_days: int, ordinal: int, duration_seconds: int) -> datetime:
    epoch = datetime.fromisoformat(plan["fixture_epoch_utc"].replace("Z", "+00:00"))
    return epoch - timedelta(days=age_days, seconds=(ordinal * 17) % 86_400)


def _wire_timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_terminal_records(
    plan: Mapping[str, Any],
    signer_bundles: Sequence[Any],
    *,
    limits: Mapping[str, int],
    start: int,
    count: int,
) -> dict[str, list[dict[str, Any]]]:
    """Build a bounded terminal graph chunk from the protected reference and real signer bundles."""
    validate_fixture_plan(dict(plan))
    if type(start) is not int or type(count) is not int or start < 0 or count < 1 or start + count > len(plan["terminal_jobs"]):
        raise ValueError("terminal fixture chunk is outside the approved plan")
    bundles: dict[UUID, Any] = {}
    for bundle in signer_bundles:
        worker_id = getattr(bundle, "worker_id", None)
        key_id = getattr(bundle, "key_id", None)
        private_key_raw = getattr(bundle, "private_key_raw", None)
        if type(worker_id) is not UUID or type(key_id) is not UUID or type(private_key_raw) is not bytes or len(private_key_raw) != 32 or worker_id in bundles:
            raise ValueError("signer bundles must contain unique verified Worker keys")
        bundles[worker_id] = bundle
    required_workers = {UUID(item["worker_id"]) for item in plan["terminal_jobs"][start : start + count]}
    if not required_workers.issubset(bundles):
        raise ValueError("signer source must cover every Worker used by this terminal chunk")

    from gpu_marketplace.jobs.reference import create_simulation_reference

    chunk: dict[str, list[dict[str, Any]]] = {
        name: [] for name in (
            "jobs_running", "jobs_terminal", "attempts", "allocations", "outbox_rows",
            "references", "inbox_rows", "signed_results", "contributions", "settlement_intents", "verified_receipts",
        )
    }
    owner_id = UUID(fixture_id("settlement-owner", 0))
    for index in range(start, start + count):
        spec = plan["terminal_jobs"][index]
        job_id, listing_id, worker_id, client_id = map(UUID, (spec["id"], spec["listing_id"], spec["worker_id"], spec["client_id"]))
        attempt_id = UUID(fixture_id("attempt", index))
        event_id = UUID(fixture_id("outbox-event", index))
        inbox_id = UUID(fixture_id("inbox", index))
        result_id = UUID(fixture_id("signed-result", index))
        operation_id = UUID(fixture_id("settlement-operation", index))
        bundle = bundles[worker_id]
        reference = create_simulation_reference(
            job_id=job_id, listing_id=listing_id, worker_id=worker_id,
            requested_gpu_count=spec["gpu_count"], duration_seconds=spec["duration_seconds"],
        )
        finished_at = _fixture_time(plan, spec["terminal_age_days"], index, spec["duration_seconds"])
        started_at = finished_at - timedelta(seconds=spec["duration_seconds"])
        submitted_at = started_at - timedelta(seconds=30)
        finish_due_at = started_at + timedelta(seconds=spec["duration_seconds"])
        hard_deadline_at = finish_due_at + timedelta(seconds=120)
        status = "COMPLETED" if reference.expected_outcome == "SUCCESS" else "FAILED"
        category = {"SUCCESS": "SUCCESS", "WORKER_FAULT": "WORKER_FAULT", "JOB_FAULT": "NONE"}[
            "SUCCESS" if reference.expected_outcome == "SUCCESS" else reference.expected_failure_reason
        ]
        private_key = Ed25519PrivateKey.from_private_bytes(bundle.private_key_raw)
        signed = build_signed_result_v1(
            key=private_key, key_id=bundle.key_id, result_id=result_id, job_id=job_id,
            attempt_id=attempt_id, worker_id=worker_id, listing_id=listing_id,
            outcome=reference.expected_outcome, failure_reason=reference.expected_failure_reason,
            result_digest=reference.expected_digest, finished_at=finished_at, inbox_id=inbox_id,
            limits=limits,
        )
        chunk["jobs_running"].append({
            "id": job_id, "client_id": client_id, "client_role": "CLIENT", "listing_id": listing_id,
            "worker_id": worker_id, "requested_gpu_count": spec["gpu_count"], "duration_seconds": spec["duration_seconds"],
            "status": "RUNNING", "submitted_at": submitted_at, "started_at": started_at,
            "correlation_id": UUID(fixture_id("correlation", index)),
        })
        chunk["jobs_terminal"].append({"id": job_id, "status": status, "terminal_at": finished_at, "failure_reason": reference.expected_failure_reason})
        chunk["attempts"].append({
            "attempt_id": attempt_id, "job_id": job_id, "started_at": started_at,
            "finish_due_at": finish_due_at, "hard_deadline_at": hard_deadline_at,
        })
        chunk["settlement_intents"].append({
            "attempt_id": attempt_id, "job_id": job_id, "operation_id": operation_id,
            "kind": "FINALIZE", "inbox_id": inbox_id, "result_id": result_id,
            "opened_at": finished_at, "owner_instance": owner_id,
        })
        chunk["allocations"].append({
            "id": UUID(fixture_id("allocation", index)), "job_id": job_id, "listing_id": listing_id,
            "gpu_count": spec["gpu_count"], "state": "ACTIVE", "allocated_at": started_at,
        })
        dispatch = {
            "outbox_event_id": str(event_id), "job_id": str(job_id), "attempt_id": str(attempt_id),
            "worker_id": str(worker_id), "listing_id": str(listing_id), "gpu_count": spec["gpu_count"],
            "duration_seconds": spec["duration_seconds"], "simulation_input": {"workload_profile": "demo-v1"},
            "finish_due_at": _wire_timestamp(finish_due_at), "hard_deadline_at": _wire_timestamp(hard_deadline_at),
        }
        chunk["outbox_rows"].append({
            "event_id": event_id, "attempt_id": attempt_id, "event_type": "EXECUTE_JOB",
            "dispatch_payload": dispatch, "state": "PENDING", "delivery_attempts": 0, "next_retry_at": finish_due_at,
        })
        chunk["references"].append({
            "job_id": job_id, "seed_value": reference.seed_value, "algorithm_version": reference.algorithm_version,
            "expected_outcome": reference.expected_outcome, "expected_failure_reason": reference.expected_failure_reason,
            "expected_digest": reference.expected_digest,
        })
        chunk["inbox_rows"].append({
            "id": inbox_id, "result_id": result_id, "claimed_job_id": job_id, "claimed_attempt_id": attempt_id,
            "bound_job_id": job_id, "bound_attempt_id": attempt_id,
            "original_envelope_raw": signed.original_envelope_raw,
            "envelope_sha256": hashlib.sha256(signed.original_envelope_raw).digest(),
            "received_at": finished_at, "state": "PENDING",
        })
        chunk["signed_results"].append({
            "result_id": result_id, "job_id": job_id, "attempt_id": attempt_id, "worker_id": worker_id,
            "listing_id": listing_id, "key_id": bundle.key_id, "schema_version": "1",
            "outcome": reference.expected_outcome, "failure_reason": reference.expected_failure_reason,
            "result_digest": reference.expected_digest, "finished_at_wire": _wire_timestamp(finished_at),
            "payload_jcs_raw": signed.payload_jcs_raw, "original_envelope_raw": signed.original_envelope_raw,
            "signature_raw": signed.signature_raw, "verified_at": finished_at, "accepted_at": finished_at,
        })
        chunk["contributions"].append({
            "job_id": job_id, "worker_id": worker_id, "initial_category": category,
            "effective_category": category, "correction_version": 0,
            "applied_at": finished_at, "updated_at": finished_at,
        })
        chunk["verified_receipts"].append(signed.verified_receipt)
    return chunk


def build_queued_records(plan: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Build QUEUED Jobs with valid owner, Listing and exact accepted submit dimensions."""
    validate_fixture_plan(dict(plan))
    epoch = datetime.fromisoformat(plan["fixture_epoch_utc"].replace("Z", "+00:00"))
    return [
        {
            "id": UUID(item["id"]), "client_id": UUID(item["client_id"]), "client_role": "CLIENT",
            "listing_id": UUID(item["listing_id"]), "worker_id": UUID(item["worker_id"]),
            "requested_gpu_count": item["gpu_count"], "duration_seconds": item["duration_seconds"],
            "status": "QUEUED", "submitted_at": epoch - timedelta(seconds=index),
            "correlation_id": UUID(fixture_id("queued-correlation", index)),
        }
        for index, item in enumerate(plan["queued_jobs"])
    ]


def assert_disposable_target(
    url: URL,
    *,
    expected_database: str,
    expected_role: str,
    current_database: str,
    current_role: str,
    confirmation: str,
) -> None:
    """Refuse writes unless URL, live database, owner role and human confirmation agree."""
    database = url.database or ""
    host = (url.host or "").lower()
    role = url.username or ""
    if (
        not _DISPOSABLE_DB.fullmatch(database)
        or database != expected_database
        or database != current_database
        or confirmation != database
        or host not in _LOCAL_HOSTS
        or role != expected_role
        or current_role != expected_role
        or role in _RUNTIME_ROLES
        or role.startswith("gpm_")
        or role not in {"gpu_marketplace", "perf736_fixture_owner"}
    ):
        raise ValueError("fixture writes require the explicitly confirmed disposable owner database")


def load_signer_source(path: str | Path, *, expected_worker_ids: Sequence[UUID]) -> tuple[Any, ...]:
    """Use the Simulator's bounded parser to validate the exact source bundle set."""
    source_root = Path(__file__).resolve().parents[2] / "simulator" / "src"
    if not source_root.is_dir():
        raise ValueError("Simulator signer-source parser is unavailable")
    if str(source_root) not in sys.path:
        sys.path.insert(0, str(source_root))
    try:
        parser = importlib.import_module("gpu_marketplace_simulator.disposable_signer_source")
        if Path(parser.__file__).resolve(strict=True) != (
            source_root / "gpu_marketplace_simulator" / "disposable_signer_source.py"
        ).resolve(strict=True):
            raise ValueError("unexpected signer-source parser")
        payload = Path(path).read_bytes()
        records = parser.parse_disposable_signer_source(payload, expected_worker_ids=expected_worker_ids)
    except Exception:
        raise ValueError("disposable signer source is invalid or unavailable") from None
    if len(records) != len(expected_worker_ids):
        raise ValueError("disposable signer source does not cover the exact active Workers")
    return records


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _wire_time(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Signed Result V1 fixture time must be timezone-aware")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def build_signed_result_v1(
    *,
    key: Ed25519PrivateKey,
    key_id: UUID,
    result_id: UUID,
    job_id: UUID,
    attempt_id: UUID,
    worker_id: UUID,
    listing_id: UUID,
    outcome: str,
    failure_reason: str | None,
    result_digest: str,
    finished_at: datetime,
    inbox_id: UUID,
    limits: Mapping[str, int],
) -> SignedFixtureResult:
    """Create and immediately verify one canonical ADR-004 Signed Result V1 fixture."""
    if (
        not isinstance(key, Ed25519PrivateKey)
        or any(type(value) is not UUID or value.version != 4 for value in (key_id, result_id, job_id, attempt_id, worker_id, listing_id, inbox_id))
        or outcome not in {"SUCCESS", "FAILED"}
        or (outcome == "SUCCESS" and failure_reason is not None)
        or (outcome == "FAILED" and failure_reason not in {"WORKER_FAULT", "JOB_FAULT"})
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", result_digest or "")
        or set(limits) != {"max_bytes", "max_depth"}
        or any(type(limits[name]) is not int or limits[name] < 1 for name in limits)
    ):
        raise ValueError("invalid Signed Result V1 fixture inputs")
    payload = {
        "schema_version": "1",
        "result_id": str(result_id),
        "job_id": str(job_id),
        "attempt_id": str(attempt_id),
        "worker_id": str(worker_id),
        "listing_id": str(listing_id),
        "outcome": outcome,
        "failure_reason": failure_reason,
        "result_digest": result_digest,
        "finished_at": _wire_time(finished_at),
        "key_id": str(key_id),
    }
    payload_jcs = jcs_dumps(payload)
    signature = key.sign(SIGNED_RESULT_V1_PREFIX + payload_jcs)
    envelope = json.dumps(
        {"payload": payload, "signature": _b64url(signature), "signature_encoding": SIGNATURE_ENCODING},
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    public_raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    binding = TrustedInboxBindingV1(
        inbox_id=inbox_id,
        result_id=result_id,
        envelope_sha256=hashlib.sha256(envelope).digest(),
        job_id=job_id,
        attempt_id=attempt_id,
        worker_id=worker_id,
        listing_id=listing_id,
    )
    receipt = verify_signed_result_v1(
        envelope,
        binding=binding,
        key=TrustedWorkerKeyV1(key_id, worker_id, public_raw, None),
        max_bytes=limits["max_bytes"],
        max_depth=limits["max_depth"],
    )
    if type(receipt) is not VerifiedV1Receipt:
        raise ValueError("generated Signed Result V1 fixture did not verify")
    return SignedFixtureResult(envelope, payload_jcs, signature, binding, receipt, key_id)


def _drop_volatile(value: object) -> object:
    if type(value) is dict:
        return {key: _drop_volatile(item) for key, item in value.items() if key not in _NORMALIZE_DROP}
    if type(value) is list:
        return [_drop_volatile(item) for item in value]
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise ValueError("fixture snapshot contains an unsupported value")


def normalized_fixture_snapshot_sha256(snapshot: Mapping[str, Any]) -> str:
    """Hash deterministic business facts, excluding ephemeral tokens and signing material."""
    if type(snapshot) is not dict or snapshot.get("schema") != "perf736.fixture-snapshot.v1":
        raise ValueError("unsupported normalized fixture snapshot")
    plan_hash = snapshot.get("plan_sha256")
    if type(plan_hash) is not str or _HASH_SHA.fullmatch(plan_hash) is None:
        raise ValueError("fixture snapshot is not bound to a plan")
    normalized = _drop_volatile(snapshot)
    if type(normalized) is not dict:
        raise ValueError("fixture snapshot is invalid")
    return _canonical_hash(normalized)


def normalized_snapshot_summary(
    *,
    plan: Mapping[str, Any],
    database_identity: Mapping[str, Any],
    outcome_counts: Mapping[str, int],
    row_counts: Mapping[str, int],
    reference_rows: Sequence[Mapping[str, Any]],
    workload_rows: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """Build a stable, secret-free snapshot input for a restored fixture."""
    validate_fixture_plan(dict(plan))
    if (
        type(database_identity) is not dict
        or not isinstance(database_identity.get("database_name"), str)
        or _DISPOSABLE_DB.fullmatch(database_identity["database_name"]) is None
        or not isinstance(database_identity.get("server_instance_sha256"), str)
        or _HASH_SHA.fullmatch(database_identity["server_instance_sha256"]) is None
        or not isinstance(database_identity.get("database_lineage_sha256"), str)
        or _HASH_SHA.fullmatch(database_identity["database_lineage_sha256"]) is None
    ):
        raise ValueError("fixture snapshot database identity is invalid")
    if any(type(value) is not int or value < 0 for value in (*outcome_counts.values(), *row_counts.values())):
        raise ValueError("fixture snapshot counters must be non-negative integers")
    records = []
    for row in reference_rows:
        required = {"job_id", "client_id", "worker_id", "listing_id", "status", "failure_reason", "seed_value", "algorithm_version", "expected_outcome", "expected_failure_reason", "expected_digest", "requested_gpu_count", "duration_seconds"}
        if type(row) is not dict or not required.issubset(row):
            raise ValueError("fixture snapshot reference row is incomplete")
        records.append({key: row[key] for key in sorted(required)})
    records.sort(key=lambda item: item["job_id"])
    if type(workload_rows) is not dict or set(workload_rows) != set(row_counts):
        raise ValueError("fixture snapshot workload rows do not match row counts")
    workload_digests = {}
    for name, rows in sorted(workload_rows.items()):
        if type(rows) is not list or len(rows) != row_counts[name] or any(type(row) is not dict for row in rows):
            raise ValueError("fixture snapshot workload rows are incomplete")
        normalized_rows = [_drop_volatile(row) for row in rows]
        canonical_rows = sorted(
            normalized_rows,
            key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False),
        )
        workload_digests[name] = _canonical_hash(canonical_rows)
    return {
        "schema": "perf736.fixture-snapshot.v1",
        "dataset": plan["dataset"],
        "source_revision": plan["source_revision"],
        "fixture_epoch_utc": plan["fixture_epoch_utc"],
        "plan_sha256": plan["plan_sha256"],
        "database_identity": dict(database_identity),
        "outcome_counts": dict(sorted(outcome_counts.items())),
        "row_counts": dict(sorted(row_counts.items())),
        "workload_row_sha256": workload_digests,
        "records": records,
    }


def write_private_bytes(path: str | Path, payload: bytes, *, repository_root: str | Path) -> None:
    """Create a new owner-only byte artifact outside the checkout; never overwrite."""
    if type(payload) is not bytes:
        raise ValueError("private benchmark artifact payload must be bytes")
    destination = Path(path)
    root = Path(repository_root).resolve(strict=True)
    if not destination.is_absolute():
        raise ValueError("private benchmark artifacts require an absolute path")
    resolved = destination.resolve(strict=False)
    if resolved == root or root in resolved.parents or destination.exists() or destination.is_symlink():
        raise ValueError("private benchmark artifact must be new and outside the repository")
    if not destination.parent.is_dir():
        raise ValueError("private benchmark artifact directory must exist")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(destination, flags, 0o600)
        if os.name == "nt":
            os.close(descriptor)
            descriptor = -1
            _restrict_windows_file_acl(destination)
            if destination.is_symlink():
                raise ValueError("private artifact path changed during ACL restriction")
            descriptor = os.open(destination, os.O_WRONLY | os.O_TRUNC)
        with os.fdopen(descriptor, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
        if os.name == "posix":
            os.chmod(destination, 0o600)
    except BaseException:
        if "descriptor" in locals() and descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError:
                pass
        destination.unlink(missing_ok=True)
        raise


def write_private_json(path: str | Path, value: object, *, repository_root: str | Path) -> None:
    """Create a new owner-only JSON artifact outside the checkout; never overwrite."""
    payload = (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    write_private_bytes(path, payload, repository_root=repository_root)


def _restrict_windows_file_acl(path: Path) -> None:
    """Disable inherited access and grant only the current SID before writing tokens."""
    try:
        identity = subprocess.run(
            ["whoami.exe", "/user", "/fo", "csv", "/nh"],
            check=False, capture_output=True, text=True, timeout=5,
        )
        rows = list(csv.reader(identity.stdout.splitlines())) if identity.returncode == 0 else []
        account_name = rows[0][0] if rows and len(rows[0]) >= 2 else ""
        sid = rows[0][1] if rows and len(rows[0]) >= 2 else ""
        if not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+)+", sid):
            raise ValueError
        inherited = subprocess.run(
            ["icacls.exe", str(path), "/inheritance:r"],
            check=False, capture_output=True, text=True, timeout=5,
        )
        granted = subprocess.run(
            ["icacls.exe", str(path), "/grant:r", f"*{sid}:(F)"],
            check=False, capture_output=True, text=True, timeout=5,
        )
        verified = subprocess.run(
            ["icacls.exe", str(path)], check=False, capture_output=True, text=True, timeout=5,
        )
        if inherited.returncode != 0 or granted.returncode != 0 or verified.returncode != 0:
            raise ValueError
        ace_lines = [line.strip() for line in verified.stdout.splitlines() if ":" in line and "(" in line and ")" in line]
        if len(ace_lines) != 1 or account_name.casefold() not in ace_lines[0].casefold() or "(F)" not in ace_lines[0] or "(I)" in ace_lines[0]:
            raise ValueError
    except Exception:
        raise ValueError("could not establish owner-only Windows ACL for private benchmark artifact") from None


def build_active_worker_manifest(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact source-pinned identity projection consumed by the Simulator tool."""
    validate_fixture_plan(dict(plan))
    workers = [item for item in plan["workers"] if item["active_test_worker"] is True]
    if len(workers) != 147 or len({item["id"] for item in workers}) != 147:
        raise ValueError("fixture plan must identify exactly 147 active test Workers")
    return {
        "schema": "perf736.active-test-workers.v1",
        "source_revision": plan["source_revision"],
        "dataset": plan["dataset"],
        "fixture_epoch_utc": plan["fixture_epoch_utc"],
        "fixture_plan_sha256": plan["plan_sha256"],
        "worker_ids": [item["id"] for item in workers],
    }
