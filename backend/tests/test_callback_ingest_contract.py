"""TV3-P2C-11: consumer contract of the Inbox ingest port and its HTTP mapping.

The port double below follows B-IF-02/03/04 in memory so that the handler can be exercised
against the contract. It is NOT PostgreSQL evidence: no row lock, no unique index, no
concurrent callers and no real commit. Those belong to the TV2 adapter.
"""

from __future__ import annotations

import hashlib
import inspect
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.result_ingress import http_mapping as mapping_module
from gpu_marketplace.result_ingress.http_mapping import map_ingest_result
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    ResultIngressPort,
    Stored,
    UntrustedContext,
)
from service_token_fixtures import new_service_token
from test_callback_route_handler import (
    ATTEMPT_ID,
    JOB_ID,
    LISTING_ID,
    RESULT_ID,
    WORKER_ID,
    build,
    envelope_bytes,
    post,
)

NOW = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ pure mapping


@pytest.mark.parametrize(
    ("result", "status", "code", "receipt_status"),
    [
        (Stored(uuid4(), NOW), 202, None, "STORED"),
        (ExactDuplicate(), 202, None, "DUPLICATE"),
        (Collision(), 409, "RESULT_ID_COLLISION", None),
        (Ineligible(IneligibleReason.UNBOUND), 404, "RESULT_CONTEXT_NOT_FOUND", None),
        (Ineligible(IneligibleReason.NOT_RUNNING), 409, "RESULT_NOT_ACCEPTABLE", None),
        (Ineligible(IneligibleReason.LATE), 409, "RESULT_NOT_ACCEPTABLE", None),
        (DependencyUnavailable(), 503, "DEPENDENCY_UNAVAILABLE", None),
        (CommitOutcomeUnknown(), 503, "DEPENDENCY_UNAVAILABLE", None),
        (RuntimeError("x"), 503, "DEPENDENCY_UNAVAILABLE", None),
        (None, 503, "DEPENDENCY_UNAVAILABLE", None),
        ("STORED", 503, "DEPENDENCY_UNAVAILABLE", None),
        (Ineligible("late"), 503, "DEPENDENCY_UNAVAILABLE", None),  # type: ignore[arg-type]
    ],
)
def test_every_port_result_has_one_http_answer(result, status, code, receipt_status) -> None:
    mapped = map_ingest_result(result)
    assert (mapped.status_code, mapped.code, mapped.receipt_status) == (status, code, receipt_status)
    assert (mapped.message is None) == (status == 202)


def test_log_codes_never_carry_exception_text() -> None:
    mapped = map_ingest_result(RuntimeError("SECRET-MARKER postgres://u:p@h/db"))
    assert mapped.log_code == "PORT_FAULT:RuntimeError"
    assert "SECRET-MARKER" not in repr(mapped)


def test_mapping_module_is_pure() -> None:
    text = Path(mapping_module.__file__ or "").read_text(encoding="utf-8")
    for forbidden in ("fastapi", "starlette", "logging", "sqlalchemy", "psycopg", "datetime"):
        assert forbidden not in text, forbidden


def test_port_signature_matches_b_if_02() -> None:
    parameters = inspect.signature(ResultIngressPort.ingest_signed_result).parameters
    assert list(parameters) == ["self", "raw", "ctx", "listing_hint"]
    assert issubclass(DependencyUnavailable, Exception)
    assert issubclass(CommitOutcomeUnknown, Exception)


# ------------------------------------------------------- contract double over HTTP


@dataclass
class JobRow:
    """What the real adapter reads from the locked Job and attempt, never from the body."""

    attempt_id: UUID
    running: bool = True
    hard_deadline_at: datetime = NOW + timedelta(seconds=120)


@dataclass(frozen=True)
class InboxRow:
    sha256: bytes
    binding: tuple[UUID, UUID]
    original: bytes
    inbox_id: UUID
    received_at: datetime


class InboxDouble:
    def __init__(self) -> None:
        self.jobs = {UUID(JOB_ID): JobRow(UUID(ATTEMPT_ID))}
        self.rows: dict[UUID, InboxRow] = {}
        self.now = NOW  # trusted database instant, advanced by tests
        self.commit = "ok"  # "ok" | "unavailable" | "unknown"
        self.calls: list[tuple[bytes, UntrustedContext, UUID]] = []

    def _probe(self, raw: bytes, ctx: UntrustedContext) -> str:
        """B-IF-03: only ABSENT, SAME or DIFFERENT; stored bytes are never returned."""
        row = self.rows.get(ctx.result_id)
        if row is None:
            return "ABSENT"
        same = row.sha256 == hashlib.sha256(raw).digest() and row.binding == (ctx.job_id, ctx.attempt_id)
        return "SAME" if same else "DIFFERENT"

    def ingest_signed_result(self, raw: bytes, ctx: UntrustedContext, listing_hint: UUID) -> object:
        self.calls.append((raw, ctx, listing_hint))
        if self.commit == "unavailable":
            raise DependencyUnavailable()
        probe = self._probe(raw, ctx)
        if probe == "SAME":
            return ExactDuplicate()
        if probe == "DIFFERENT":
            return Collision()
        job = self.jobs.get(ctx.job_id)
        if job is None or job.attempt_id != ctx.attempt_id:
            return Ineligible(IneligibleReason.UNBOUND)
        if not job.running:
            return Ineligible(IneligibleReason.NOT_RUNNING)
        if self.now >= job.hard_deadline_at:  # B-IF-04: equality is late
            return Ineligible(IneligibleReason.LATE)
        row = InboxRow(
            hashlib.sha256(raw).digest(), (ctx.job_id, ctx.attempt_id), raw, uuid4(), self.now
        )
        self.rows[ctx.result_id] = row
        if self.commit == "unknown":
            # The write may or may not have landed and the adapter could not reconcile it.
            raise CommitOutcomeUnknown()
        return Stored(row.inbox_id, row.received_at)


@pytest.fixture
def token() -> str:
    return new_service_token()


def send(double: InboxDouble, token: str, raw: bytes):
    return post(build(double, token), token, raw)  # type: ignore[arg-type]


def outcome_of(response) -> tuple[int, str]:
    body = response.json()
    return response.status_code, body.get("receipt_status") or body["error"]["code"]


def test_original_bytes_and_claims_reach_the_port_unchanged(token) -> None:
    raw = b"\n  " + envelope_bytes().replace(b",", b" ,\r\n") + b"  \n"
    double = InboxDouble()
    assert outcome_of(send(double, token, raw)) == (202, "STORED")
    (received, ctx, hint), = double.calls
    assert type(received) is bytes and received == raw
    assert double.rows[UUID(RESULT_ID)].original == raw
    assert ctx == UntrustedContext(UUID(RESULT_ID), UUID(JOB_ID), UUID(ATTEMPT_ID), UUID(WORKER_ID))
    assert hint == UUID(LISTING_ID)


def test_replay_is_duplicate_even_after_the_job_is_terminal_and_keeps_received_at(token) -> None:
    double = InboxDouble()
    raw = envelope_bytes()
    assert outcome_of(send(double, token, raw)) == (202, "STORED")
    first = double.rows[UUID(RESULT_ID)]
    double.jobs[UUID(JOB_ID)].running = False
    double.now = NOW + timedelta(days=1)
    assert outcome_of(send(double, token, raw)) == (202, "DUPLICATE")
    assert double.rows[UUID(RESULT_ID)] == first


def test_same_result_id_with_other_bytes_is_a_collision_and_overwrites_nothing(token) -> None:
    double = InboxDouble()
    raw = envelope_bytes()
    send(double, token, raw)
    first = double.rows[UUID(RESULT_ID)]
    assert outcome_of(send(double, token, raw + b"\n")) == (409, "RESULT_ID_COLLISION")
    assert double.rows[UUID(RESULT_ID)] == first


def test_unbound_job_is_404(token) -> None:
    double = InboxDouble()
    double.jobs.clear()
    assert outcome_of(send(double, token, envelope_bytes())) == (404, "RESULT_CONTEXT_NOT_FOUND")
    assert double.rows == {}


@pytest.mark.parametrize("case", ["not-running", "at-deadline"])
def test_not_running_or_late_is_not_acceptable(token, case) -> None:
    double = InboxDouble()
    job = double.jobs[UUID(JOB_ID)]
    if case == "not-running":
        job.running = False
    else:
        double.now = job.hard_deadline_at
    assert outcome_of(send(double, token, envelope_bytes())) == (409, "RESULT_NOT_ACCEPTABLE")
    assert double.rows == {}


def test_unavailable_dependency_is_503(token) -> None:
    double = InboxDouble()
    double.commit = "unavailable"
    assert outcome_of(send(double, token, envelope_bytes())) == (503, "DEPENDENCY_UNAVAILABLE")


def test_unknown_commit_is_503_and_the_retry_of_the_same_bytes_is_duplicate(token) -> None:
    double = InboxDouble()
    double.commit = "unknown"
    raw = envelope_bytes()
    first = send(double, token, raw)
    assert outcome_of(first) == (503, "DEPENDENCY_UNAVAILABLE")
    assert "receipt_status" not in first.text
    double.commit = "ok"
    assert outcome_of(send(double, token, raw)) == (202, "DUPLICATE")
