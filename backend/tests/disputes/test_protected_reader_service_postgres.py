"""C-COMPARE (C04A): the isolated Protected Evidence Reader end to end on a DISPOSABLE PostgreSQL.

Path under test: Manager client -> ASGI reader service -> ``BoundedReferenceProvider`` -> the test-only reader login ->
PostgreSQL. TEST-ONLY SCHEMA AND ROLES (see ``test_protected_reader_postgres``): nothing here is the real 0031 schema,
ACL or R291-03. The service is called in process through ``httpx.ASGITransport``: no socket is opened, so TLS, the
private network, the published-port check and unauthorized-peer isolation at network level are NOT_RUN (TV5
composition). All numbers are TEST-ONLY and injected; production values stay PENDING_PARAMS.

Without the disposable cluster variables every test is skipped with the shared NOT_RUN reason (``conftest``).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest

# fixtures and helpers of the sibling suites (``world`` is the disposable test-only schema and roles)
import test_protected_reader_postgres as base
from sqlalchemy import text
from test_protected_reader_postgres import (
    CLAIMED_DIGEST,
    EXPECTED_DIGEST,
    GROUP,
    PROTECTED,
    READER,
    SEED,
    World,
    _insert_case,
    stored_pair,
)
from test_reader_service import (
    BASE_URL,
    OTHER_SECRET,
    SECRET,
    asgi_call,
    asgi_transport,
    good_headers,
    make_client,
    make_config,
    own_records,
    request_body,
    run,
)

from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_client import HttpProtectedVerdictClient, ReaderHttpRequest, ReaderHttpResponse
from gpu_marketplace.disputes.reader_service import ROUTE, UNIFORM_BODY, ReaderService, create_reader_app
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.jobs.reputation_policy import ReputationCategory
from gpu_marketplace.repositories.protected_reader_deadline import BoundedReferenceProvider

# TEST-ONLY numbers: required_deadline = 2 * (50 + 50 + 150) = 500 ms.
NATIVE = {
    "pool_acquire_ms": 50,
    "connect_ms": 50,
    "statement_ms": 150,
    "cleanup_ms": 500,
    "ipc_overhead_ms": 100,
    "deadline_ms": 500,
    "max_in_flight": 2,
    "max_body_bytes": 512,
}
# fixtures of the sibling suite, re-exported by name so pytest finds them in this module
world = base.world
pair_world = base.pair_world

RESPONSE_KEYS = {"verdict", "evidence_version", "rule_revision", "expected_category", "refusal"}


@dataclass
class Stack:
    provider: BoundedReferenceProvider
    app: ReaderService
    client: HttpProtectedVerdictClient


@contextmanager
def stack(world: World, *, factory=None, client_total_ms: int = 1500, **budget: int) -> Iterator[Stack]:
    config = make_config(**{**NATIVE, **budget})
    provider = BoundedReferenceProvider(factory or world.reader.connect, config.budget, receipt_version=True)
    app = create_reader_app(provider, config)
    client = make_client(asgi_transport(app), total_timeout_ms=client_total_ms)
    try:
        yield Stack(provider, app, client)
    finally:
        app.shutdown()


def reader_backends(world: World, extra: str = "") -> int:
    with world.owner.connect() as connection:
        count = connection.execute(
            text(f"SELECT count(*) FROM pg_stat_activity WHERE usename = :r AND pid <> pg_backend_pid() {extra}"),
            {"r": READER},
        ).scalar()
        connection.rollback()
    return int(count)


def wait_until(predicate, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def selects(world: World) -> list[str]:
    return [s for s in world.statements if s.lstrip().upper().startswith("SELECT")]


class TableLock:
    """The owner holds ACCESS EXCLUSIVE on ``public.disputes``: the reader's statement blocks until it is released."""

    def __init__(self, world: World) -> None:
        self._connection = world.owner.connect()
        self._connection.execute(text("LOCK TABLE public.disputes IN ACCESS EXCLUSIVE MODE"))

    def release(self) -> None:
        if self._connection is not None:
            self._connection.rollback()
            self._connection.close()
            self._connection = None  # type: ignore[assignment]


def run_in_thread(function) -> tuple[threading.Thread, list]:
    box: list = []
    thread = threading.Thread(target=lambda: box.append(function()), daemon=True)
    thread.start()
    return thread, box


# --- the whole path -------------------------------------------------------------------------------------------------


def test_a_verdict_travels_client_service_provider_database_and_back_with_the_stored_pair(pair_world: World) -> None:
    with pair_world.owner.begin() as connection:
        wrong = _insert_case(connection, expected_outcome="FAILED", expected_reason="WORKER_FAULT")
    with stack(pair_world) as s:
        matched = s.client.verdict(pair_world.subject)
        assert type(matched) is ProtectedVerdict and matched.comparison is Comparison.MATCH
        assert matched.evidence == EvidenceVersion(*stored_pair(pair_world))  # the pair, not the reference alone
        assert matched.evidence != EvidenceVersion(stored_pair(pair_world)[0])
        wrongly = s.client.verdict(wrong)
        assert type(wrongly) is ProtectedVerdict and wrongly.comparison is Comparison.MISMATCH
        assert wrongly.expected_category is ReputationCategory.WORKER_FAULT
        stats = s.provider.stats
        assert wait_until(lambda: s.provider.stats.acquisitions == 4)
        assert stats.verdicts == 2 and stats.deadline_exceeded == 0
    assert len(selects(pair_world)) == 4  # two reads per verdict, exactly the documented acquisition count
    assert not any("seed_value" in statement for statement in pair_world.statements)


def test_typed_refusals_of_the_provider_cross_the_wire_unchanged(pair_world: World) -> None:
    with stack(pair_world) as s:
        unknown = DisputeSubject(dispute_id=_other(), job_id=_other(), result_id=_other())
        assert s.client.verdict(unknown) == Refused(unknown, Refusal.SUBJECT_NOT_ELIGIBLE)
        subject = pair_world.subject
        wrong_job = DisputeSubject(dispute_id=subject.dispute_id, job_id=_other(), result_id=subject.result_id)
        assert s.client.verdict(wrong_job) == Refused(wrong_job, Refusal.IDENTITY_MISMATCH)
        with pair_world.owner.begin() as connection:
            connection.execute(text("UPDATE public.disputes SET status = 'RESOLVED'"))
        assert s.client.verdict(subject) == Refused(subject, Refusal.SUBJECT_NOT_ELIGIBLE)


def _other():
    from uuid import uuid4

    return uuid4()


def test_an_unauthorized_caller_gets_the_uniform_failure_and_the_database_is_never_touched(pair_world: World) -> None:
    subject = pair_world.subject
    with stack(pair_world) as s:
        intruder = HttpProtectedVerdictClient(
            base_url=BASE_URL,
            secret=OTHER_SECRET,
            transport=asgi_transport(s.app),
            connect_timeout_ms=200,
            total_timeout_ms=1500,
            max_response_bytes=512,
        )
        assert intruder.verdict(subject) == Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)
        raw = run(asgi_call(s.app, headers=good_headers(OTHER_SECRET), body=request_body(subject)))
        assert raw[0] == 503 and raw[2] == UNIFORM_BODY and raw[3] == 0
        assert s.provider.stats.verdicts == 0
    assert pair_world.statements == [] and reader_backends(pair_world) == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"body": b'{"dispute_id":"x"}'},
        {"body": b"{" + b" " * 600 + b"}"},
        {"chunks": [b"x" * 300, b"x" * 300]},
        {"method": "GET"},
        {"path": "/api/v1/anything"},
        {"query": b"dispute_id=1"},
    ],
    ids=["extra-or-missing-key", "oversize", "oversize-streamed", "get", "other-path", "query"],
)
def test_a_hostile_request_never_reaches_the_database(pair_world: World, kwargs: dict) -> None:
    with stack(pair_world) as s:
        result = run(
            asgi_call(s.app, **{"headers": good_headers(), "body": request_body(pair_world.subject), **kwargs})
        )
        assert result[0] == 503 and result[2] == UNIFORM_BODY
        assert s.provider.stats.verdicts == 0
    assert pair_world.statements == []


def test_a_tampered_or_hostile_response_is_never_trusted_by_the_client(pair_world: World) -> None:
    with stack(pair_world) as s:
        genuine = asgi_transport(s.app)

        def tamper(edit):
            def transport(request: ReaderHttpRequest) -> ReaderHttpResponse:
                response = genuine(request)
                return ReaderHttpResponse(response.status, response.content_type, edit(response.body))

            return transport

        subject = pair_world.subject
        edits = [
            lambda body: body[:-1] + b',"extra":1}',
            lambda body: body.replace(b'"verdict":"MATCH"', b'"verdict":"MATCH","verdict":"MISMATCH"'),
            lambda body: body.replace(b"MATCH", b"MAYBE"),
            lambda body: body + b" {}",
            lambda body: b"x" * 600,
            lambda body: b"",
        ]
        for edit in edits:
            client = make_client(tamper(edit))
            assert client.verdict(subject) == Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)
        assert type(make_client(genuine).verdict(subject)) is ProtectedVerdict  # the control: untouched is accepted


# --- drift between the read and the confirmation --------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE public.signed_results SET evidence_version = gen_random_uuid() WHERE job_id = :j",
        "UPDATE public.simulation_references SET evidence_version = gen_random_uuid() WHERE job_id = :j",
        "UPDATE public.simulation_references SET expected_digest = 'sha256:' || repeat('a', 64) WHERE job_id = :j",
    ],
    ids=["receipt-version", "reference-version", "reference-content"],
)
def test_evidence_that_drifts_between_read_and_confirmation_is_a_typed_refusal_over_the_wire(
    pair_world: World, sql: str
) -> None:
    calls: list[int] = []

    def factory():
        calls.append(1)
        if len(calls) == 2:  # the confirmation is acquired after the owner committed a change
            with pair_world.owner.begin() as connection:
                connection.execute(text("ALTER TABLE public.signed_results DISABLE TRIGGER test_only_rcpt"))
                connection.execute(text(sql), {"j": pair_world.subject.job_id})
        return pair_world.reader.connect()

    with stack(pair_world, factory=factory) as s:
        subject = pair_world.subject
        assert s.client.verdict(subject) == Refused(subject, Refusal.EVIDENCE_UNAVAILABLE)
    assert len(calls) == 2


# --- hard deadline, cancellation, shutdown, overload ----------------------------------------------------------------


def test_a_statement_blocked_in_the_database_is_cancelled_at_the_deadline_and_the_backend_is_released(
    pair_world: World,
) -> None:
    subject = pair_world.subject
    lock = TableLock(pair_world)  # the reader login has lock_timeout = 2 s: only the deadline can end this early
    try:
        with stack(pair_world) as s:
            started = time.monotonic()
            thread, box = run_in_thread(lambda: s.client.verdict(subject))
            assert wait_until(lambda: reader_backends(pair_world, "AND wait_event_type = 'Lock'") == 1)
            thread.join(5)
            elapsed = time.monotonic() - started
            assert box == [Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)]
            assert elapsed < (NATIVE["deadline_ms"] + NATIVE["cleanup_ms"] + NATIVE["ipc_overhead_ms"]) / 1000 + 0.5
            # cancelled, not merely abandoned: the backend stops waiting well before its own 2 s lock_timeout
            assert wait_until(lambda: reader_backends(pair_world, "AND state = 'active'") == 0, 1.0)
            assert wait_until(lambda: s.provider.stats.in_flight == 0)
            stats = s.provider.stats
            assert (stats.deadline_exceeded, stats.acquisitions) == (1, 1)  # the confirmation was never acquired
    finally:
        lock.release()
    with stack(pair_world) as s:  # the reader recovers: no residue
        assert type(s.client.verdict(subject)) is ProtectedVerdict


def test_shutdown_cancels_a_running_read_and_every_later_request_is_the_uniform_failure(pair_world: World) -> None:
    subject = pair_world.subject
    lock = TableLock(pair_world)
    try:
        with stack(pair_world, deadline_ms=5000, client_total_ms=8000) as s:
            thread, box = run_in_thread(lambda: s.client.verdict(subject))
            assert wait_until(lambda: reader_backends(pair_world, "AND wait_event_type = 'Lock'") == 1)
            started = time.monotonic()
            s.app.shutdown()
            thread.join(5)
            assert box == [Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)]
            assert time.monotonic() - started < 1.5  # far below the 5 s deadline and the 2 s lock_timeout
            assert wait_until(lambda: reader_backends(pair_world, "AND state = 'active'") == 0, 1.0)
            late = run(asgi_call(s.app, headers=good_headers(), body=request_body(subject)))
            assert late[0] == 503 and late[2] == UNIFORM_BODY
    finally:
        lock.release()


def test_over_the_cap_is_refused_at_once_while_the_database_connections_stay_bounded(pair_world: World) -> None:
    lock = TableLock(pair_world)
    try:
        with stack(pair_world, max_in_flight=1, deadline_ms=2000, client_total_ms=4000) as s:
            first, box = run_in_thread(lambda: s.client.verdict(pair_world.subject))
            assert wait_until(lambda: reader_backends(pair_world, "AND wait_event_type = 'Lock'") == 1)
            started = time.monotonic()
            other = DisputeSubject(dispute_id=_other(), job_id=_other(), result_id=_other())
            assert s.client.verdict(other) == Refused(other, Refusal.CAPABILITY_UNAVAILABLE)
            assert time.monotonic() - started < 0.5  # shed at once, never queued behind the blocked read
            assert reader_backends(pair_world) <= 1  # the cap bounds the sessions of the reader login
            assert s.provider.stats.verdicts == 1  # the refused request never reached the provider
            lock.release()
            first.join(5)
            assert type(box[0]) is ProtectedVerdict  # the first request completed once the lock was gone
    finally:
        lock.release()


# --- redaction -------------------------------------------------------------------------------------------------------


def test_nothing_protected_is_on_the_wire_in_a_repr_or_in_the_log(pair_world: World, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    with pair_world.owner.begin() as connection:
        wrong = _insert_case(connection, expected_outcome="FAILED", expected_reason="WORKER_FAULT")
    with stack(pair_world) as s:
        bodies = []
        for subject in (pair_world.subject, wrong, DisputeSubject(_other(), _other(), _other())):
            status, _, body, _ = run(asgi_call(s.app, headers=good_headers(), body=request_body(subject)))
            assert status == 200
            assert set(json.loads(body)) <= RESPONSE_KEYS
            bodies.append(body.decode())
        with pair_world.owner.begin() as connection:
            connection.execute(text(f"REVOKE SELECT (expected_digest) ON public.simulation_references FROM {GROUP}"))
        status, _, body, _ = run(asgi_call(s.app, headers=good_headers(), body=request_body(pair_world.subject)))
        assert (status, json.loads(body)) == (200, {"refusal": "CAPABILITY_UNAVAILABLE"})
        bodies.append(body.decode())
        everything = " ".join(bodies + [repr(s.app), repr(s.provider), repr(s.client), caplog.text])
    for secret in (*PROTECTED, "demo-v1-public1", "FAILED", "permission", "expected_digest", SECRET, OTHER_SECRET):
        assert secret not in everything
    assert SEED not in everything and EXPECTED_DIGEST not in everything and CLAIMED_DIGEST not in everything
    assert not own_records(caplog)


def test_the_whole_stack_works_for_a_login_whose_search_path_is_pg_catalog_only(pair_world: World) -> None:
    with pair_world.owner.begin() as connection:
        connection.execute(text(f"ALTER ROLE {READER} SET search_path = pg_catalog"))
    pair_world.reader.dispose()
    with stack(pair_world) as s:
        result = s.client.verdict(pair_world.subject)
        assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
    assert ROUTE.startswith("/internal/")
