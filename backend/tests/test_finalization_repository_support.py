"""Shared fixtures for the TV2-P2B-14 (TX-FINALIZE) tests. Holds no test of its own.

Signed envelopes are really signed (Ed25519 key generated in memory, never written) and the receipts come from
TV3's pure verifier. Rows are seeded by the disposable-cluster owner. ``max_bytes`` / ``max_depth`` are the
PROPOSED_* values (``PENDING_PARAMS``); the canonical TV5 value policy is used. UoW timeouts are test values.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories.finalization_contract import (
    FenceAcknowledged,
    IntentOpened,
    NoEffectClosed,
    SettlementKind,
)
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork
from gpu_marketplace.result_verification.verifier_v1 import (
    SIGNED_RESULT_V1_PREFIX,
    TrustedInboxBindingV1,
    TrustedWorkerKeyV1,
    verify_signed_result_v1,
)
from gpu_marketplace.result_verification.wire_v1 import (
    PROPOSED_MAX_ENVELOPE_BYTES,
    PROPOSED_MAX_NESTING_DEPTH,
    SIGNATURE_ENCODING,
    extract_signed_parts_v1,
)
from phase2_pg_support import insert_allocation, insert_attempt, wire_time
from role_credentials import restored_login_role_credentials
from test_schema_constraints import add_job, add_listing, add_user, add_worker

LIMITS = {"max_bytes": PROPOSED_MAX_ENVELOPE_BYTES, "max_depth": PROPOSED_MAX_NESTING_DEPTH}
MANAGER_LOGIN = "gpm_manager_app"
DIGEST = "sha256:" + hashlib.sha256(b"p2b14 fixture result").hexdigest()
OTHER_DIGEST = "sha256:" + hashlib.sha256(b"p2b14 other result").hexdigest()

_PLACEHOLDER_SIGNATURE = "A" * 86


def signer_for(key_id: str) -> Ed25519PrivateKey:
    """Test-only signing key of one ``key_id``, derived in memory: the registry refuses a reused public key."""
    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"P2B14 TEST ONLY worker " + key_id.encode()).digest())


def public_raw(key_id: str) -> bytes:
    return signer_for(key_id).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def signed_envelope(payload: dict[str, Any], *, valid: bool = True) -> bytes:
    def envelope(signature: str) -> bytes:
        document = {"payload": payload, "signature": signature, "signature_encoding": SIGNATURE_ENCODING}
        return json.dumps(document, separators=(",", ":")).encode("utf-8")

    jcs, _ = extract_signed_parts_v1(envelope(_PLACEHOLDER_SIGNATURE), **LIMITS)
    message = SIGNED_RESULT_V1_PREFIX + jcs + (b"" if valid else b"tampered")
    signature = signer_for(payload["key_id"]).sign(message)
    return envelope(base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii"))


def payload_for(
    *,
    job_id: str,
    attempt_id: str,
    worker_id: str,
    listing_id: str,
    key_id: str,
    outcome: str = "SUCCESS",
    failure_reason: str | None = None,
    result_id: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "result_id": result_id or str(uuid.uuid4()),
        "job_id": job_id,
        "attempt_id": attempt_id,
        "worker_id": worker_id,
        "listing_id": listing_id,
        "outcome": outcome,
        "failure_reason": failure_reason,
        "result_digest": DIGEST,
        "finished_at": "2026-11-27T10:01:00.000000Z",
        "key_id": key_id,
    }


def verify(raw: bytes, inbox_id: str, payload: dict[str, Any]) -> Any:
    """The receipt TV3's verifier issues for these bytes against their own context."""
    binding = TrustedInboxBindingV1(
        inbox_id=UUID(inbox_id),
        result_id=UUID(payload["result_id"]),
        envelope_sha256=hashlib.sha256(raw).digest(),
        job_id=UUID(payload["job_id"]),
        attempt_id=UUID(payload["attempt_id"]),
        worker_id=UUID(payload["worker_id"]),
        listing_id=UUID(payload["listing_id"]),
    )
    key = TrustedWorkerKeyV1(UUID(payload["key_id"]), UUID(payload["worker_id"]), public_raw(payload["key_id"]), None)
    return verify_signed_result_v1(raw, binding=binding, key=key, **LIMITS)


# --- database rows -------------------------------------------------------------------


@dataclass(frozen=True)
class RunningJob:
    worker_id: str
    listing_id: str
    job_id: str
    attempt_id: str
    key_id: str
    hard_deadline_at: datetime


@dataclass(frozen=True)
class Candidate:
    inbox_id: str
    payload: dict[str, Any]
    raw: bytes
    received_at: datetime

    def receipt(self) -> Any:
        return verify(self.raw, self.inbox_id, self.payload)


def seed_running_job(
    connection: Connection,
    *,
    deadline_in: timedelta = timedelta(seconds=-60),
    same_worker_as: RunningJob | None = None,
) -> RunningJob:
    """One RUNNING Job with its attempt, one ACTIVE allocation, the Listing counter and a registered key.

    ``deadline_in`` is ``hard_deadline_at`` relative to the database clock; the default has already passed,
    which is the restart case where only the stored ``received_at`` decides admission.
    """
    now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    hard = now + deadline_in
    finish = hard - timedelta(seconds=120)
    started = finish - timedelta(seconds=60)
    if same_worker_as is None:
        _, worker_id = add_worker(connection)
        listing_id = add_listing(connection, worker_id)
        key_id = str(uuid.uuid4())
        connection.execute(
            text("INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :w, :raw)"),
            {"k": key_id, "w": worker_id, "raw": public_raw(key_id)},
        )
    else:
        worker_id, listing_id, key_id = same_worker_as.worker_id, same_worker_as.listing_id, same_worker_as.key_id
    job_id = add_job(
        connection,
        add_user(connection, "CLIENT"),
        listing_id,
        worker_id,
        {"status": "RUNNING", "started_at": started},
    )
    attempt_id = insert_attempt(connection, job_id, started=started, finish=finish, hard=hard)
    insert_allocation(connection, job_id, listing_id, allocated=started)
    connection.execute(
        text("UPDATE gpu_listings SET allocated_gpu_count = allocated_gpu_count + 1 WHERE id = :l"),
        {"l": listing_id},
    )
    return RunningJob(worker_id, listing_id, job_id, attempt_id, key_id, hard)


def add_candidate(
    connection: Connection,
    job: RunningJob,
    *,
    outcome: str = "SUCCESS",
    failure_reason: str | None = None,
    valid_signature: bool = True,
    before_deadline: timedelta = timedelta(seconds=30),
    null_result_id: bool = False,
) -> Candidate:
    """A bound PENDING Inbox row, stored ``before_deadline`` earlier than the hard deadline (zero is late)."""
    payload = payload_for(
        job_id=job.job_id,
        attempt_id=job.attempt_id,
        worker_id=job.worker_id,
        listing_id=job.listing_id,
        key_id=job.key_id,
        outcome=outcome,
        failure_reason=failure_reason,
    )
    raw = signed_envelope(payload, valid=valid_signature)
    inbox_id = str(uuid.uuid4())
    received_at = job.hard_deadline_at - before_deadline
    connection.execute(
        text(
            "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
            "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at) "
            "VALUES (:id, :result, :job, :attempt, :job, :attempt, :raw, :sha, :received)"
        ),
        {
            "id": inbox_id,
            "result": None if null_result_id else payload["result_id"],
            "job": job.job_id,
            "attempt": job.attempt_id,
            "raw": raw,
            "sha": hashlib.sha256(raw).digest(),
            "received": received_at,
        },
    )
    return Candidate(inbox_id, payload, raw, received_at)


def settle_rejected(connection: Connection, inbox_id: str, code: str = "INVALID_SIGNATURE") -> None:
    connection.execute(
        text(
            "UPDATE result_inbox SET state = 'REJECTED', rejection_code = :code, processed_at = clock_timestamp() "
            "WHERE id = :id"
        ),
        {"id": inbox_id, "code": code},
    )


def _rows(connection: Connection, statement: str, **params: object) -> list[dict[str, Any]]:
    return [dict(row._mapping) for row in connection.execute(text(statement), params)]


def snapshot(engine: Engine, job: RunningJob) -> dict[str, list[dict[str, Any]]]:
    """Every row a finalization may touch, read by the owner. Equality means zero effect."""
    with engine.connect() as c:
        return {
            "job": _rows(c, "SELECT status, terminal_at, failure_reason FROM jobs WHERE id = :j", j=job.job_id),
            "allocation": _rows(c, "SELECT state, released_at FROM allocations WHERE job_id = :j", j=job.job_id),
            "listing": _rows(c, "SELECT allocated_gpu_count FROM gpu_listings WHERE id = :l", l=job.listing_id),
            "inbox": _rows(
                c,
                "SELECT id, state, rejection_code, processed_at FROM result_inbox WHERE bound_job_id = :j ORDER BY id",
                j=job.job_id,
            ),
            "signed": _rows(c, "SELECT * FROM signed_results WHERE job_id = :j", j=job.job_id),
            "contribution": _rows(c, "SELECT * FROM job_reputation_contributions WHERE job_id = :j", j=job.job_id),
            "aggregate": _rows(c, "SELECT * FROM worker_reputation_aggregates WHERE worker_id = :w", w=job.worker_id),
        }


def inbox_row(state: dict[str, list[dict[str, Any]]], inbox_id: str) -> dict[str, Any]:
    return next(row for row in state["inbox"] if str(row["id"]) == inbox_id)


# --- native Manager login ------------------------------------------------------------


@pytest.fixture
def manager_engine(migrated_database_with_teardown: Engine, test_database: Any) -> Iterator[Engine]:
    """An engine that really logs in as ``gpm_manager_app`` (no SET ROLE); the password is random and restored."""
    with restored_login_role_credentials(migrated_database_with_teardown):
        password = secrets.token_hex(16)
        with migrated_database_with_teardown.begin() as connection:
            connection.exec_driver_sql(f"ALTER ROLE {MANAGER_LOGIN} PASSWORD '{password}'")
        url = make_url(test_database.url).set(username=MANAGER_LOGIN, password=password)
        engine = create_engine(url.render_as_string(hide_password=False))
        try:
            yield engine
        finally:
            engine.dispose()


def manager_uow(
    engine: Engine,
    *,
    session_class: type[Session] = Session,
    lock_timeout_ms: int = 1_500,
    statement_timeout_ms: int = 15_000,
) -> Any:
    return PostgresUnitOfWork(
        sessionmaker(engine, class_=session_class),
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=lock_timeout_ms,
        statement_timeout_ms=statement_timeout_ms,
    )


def build_port(
    uow: Any, *, owner_instance: uuid.UUID | None = None, acknowledgement_capacity: int = 64
) -> FinalizationRepository:
    """The canonical GA-7 classifier, explicit parser limits and a fresh owner instance unless one is given.

    The acknowledgement capacity is an explicit test value.
    """
    return FinalizationRepository(
        uow, owner_instance=owner_instance or uuid.uuid4(), acknowledgement_capacity=acknowledgement_capacity, **LIMITS
    )


def open_for(port: FinalizationRepository, job_id: uuid.UUID, verified: Any) -> Any:
    """``T1`` for this candidate, required to open."""
    first = port.open_intent(
        job_id, SettlementKind.FINALIZE, uuid.uuid4(), inbox_id=verified.inbox_id, result_id=verified.result_id
    )
    assert type(first) is IntentOpened, first
    return first.intent


def settle(port: FinalizationRepository, job_id: uuid.UUID, verified: Any) -> Any:
    """``T1``, ``T2`` and, after a closure without effect, its acknowledgement: what one conforming caller does.

    Returns the business outcome: the ``T1`` refusal, the ``T2`` result, or the decision inside ``NoEffectClosed``.
    """
    first = port.open_intent(
        job_id, SettlementKind.FINALIZE, uuid.uuid4(), inbox_id=verified.inbox_id, result_id=verified.result_id
    )
    if type(first) is not IntentOpened:
        return first
    outcome = port.finalize_one(job_id, verified, first.intent)
    if type(outcome) is not NoEffectClosed:
        return outcome
    assert type(port.acknowledge(outcome.closure)) is FenceAcknowledged
    return outcome.outcome
