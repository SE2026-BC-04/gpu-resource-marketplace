"""C-COMPARE (C04A): Protected Evidence Reader service, wire, config and Manager client. No database, no network.

Every number below is TEST-ONLY and injected: the reader has no default and these are not a proposal (all production
parameters stay PENDING_PARAMS). The service is exercised through its ASGI interface (httpx ``ASGITransport`` or a direct
ASGI call); nothing listens on a socket. TLS and real network isolation are NOT_RUN here (TV5 composition).
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import hmac
import json
import logging
import pickle
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest

from gpu_marketplace.disputes import reader_client, reader_config, reader_service, reader_wire
from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_client import (
    HttpProtectedVerdictClient,
    ReaderHttpRequest,
    ReaderHttpResponse,
    httpx_transport,
)
from gpu_marketplace.disputes.reader_config import ConfigRefusal, ReaderBudget, ReaderConfigRefused
from gpu_marketplace.disputes.reader_service import ROUTE, UNIFORM_BODY, UNIFORM_STATUS, create_reader_app
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.jobs.reputation_policy import ReputationCategory
from gpu_marketplace.repositories.protected_reader import ACQUISITIONS_PER_VERDICT

# TEST-ONLY numbers, injected by the caller. required_deadline = 2 * (100 + 100 + 300) = 1000.
TEST_BUDGET = {
    "pool_acquire_ms": 100,
    "connect_ms": 100,
    "statement_ms": 300,
    "cleanup_ms": 200,
    "ipc_overhead_ms": 100,
    "deadline_ms": 1000,
    "max_in_flight": 2,
    "max_body_bytes": 512,
}
SECRET = "k" * 8 + hashlib.sha256(b"test-only reader secret").hexdigest()  # 72 chars, test-only
OTHER_SECRET = "j" * 8 + hashlib.sha256(b"another test-only token").hexdigest()
BASE_URL = "http://reader.test"
PAIR = (UUID("11111111-1111-4111-8111-111111111111"), UUID("22222222-2222-4222-8222-222222222222"))
PROTECTED_STRINGS = ("sha256:", "seed_value", "expected_digest", "result_digest", "password", "Bearer", SECRET)


def make_config(**changes: object):
    values = {**TEST_BUDGET, **changes}
    config = reader_config.parse_reader_config(values, secret=SECRET, other_secrets=(OTHER_SECRET,))
    assert not isinstance(config, ConfigRefusal), config
    return config


def subject_of() -> DisputeSubject:
    return DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())


def match(subject: DisputeSubject, evidence: EvidenceVersion | None = None) -> ProtectedVerdict:
    return ProtectedVerdict(
        subject, Comparison.MATCH, None, evidence or EvidenceVersion(*PAIR), COMPARISON_RULE_REVISION
    )


def mismatch(subject: DisputeSubject) -> ProtectedVerdict:
    return ProtectedVerdict(
        subject, Comparison.MISMATCH, ReputationCategory.WORKER_FAULT, EvidenceVersion(*PAIR), COMPARISON_RULE_REVISION
    )


class ScriptedPort:
    """A fake ``ProtectedVerdictPort`` that records calls and can block or raise."""

    def __init__(self, answer=None, *, gate: threading.Event | None = None) -> None:
        self.answer = answer
        self.gate = gate
        self.calls: list[DisputeSubject] = []
        self.entered = threading.Event()
        self.closed = threading.Event()

    def verdict(self, subject: DisputeSubject):
        self.calls.append(subject)
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(10)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer(subject) if callable(self.answer) else (self.answer or match(subject))

    def close(self) -> None:
        self.closed.set()


async def asgi_call(app, *, method="POST", path=ROUTE, headers=None, body=b"", query=b"", chunks=None):
    """Call an ASGI app directly. Returns (status, headers dict, body) and the number of ``receive`` calls."""
    sent: list[dict] = []
    received = {"n": 0}
    parts = list(chunks) if chunks is not None else [body]

    async def receive():
        received["n"] += 1
        if not parts:
            return {"type": "http.disconnect"}
        part = parts.pop(0)
        return {"type": "http.request", "body": part, "more_body": bool(parts)}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query,
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or [])],
    }
    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), payload, received["n"]


def good_headers(secret: str = SECRET):
    return [("authorization", f"Bearer {secret}"), ("content-type", "application/json")]


def request_body(subject: DisputeSubject) -> bytes:
    return reader_wire.encode_request(subject)


def own_records(caplog) -> list[logging.LogRecord]:
    """Log records of the code under test: the event loop's own DEBUG line ("Using proactor") is not ours."""
    return [record for record in caplog.records if record.name != "asyncio"]


def run(coro):
    return asyncio.run(coro)


def asgi_transport(app, *, path: str = ROUTE):
    """A ``ReaderTransport`` that calls the ASGI app in process: no socket, no network."""

    def send(request: ReaderHttpRequest) -> ReaderHttpResponse:
        async def go() -> ReaderHttpResponse:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as client:
                response = await client.post(path, headers=dict(request.headers), content=request.body)
                return ReaderHttpResponse(response.status_code, response.headers.get("content-type"), response.content)

        return asyncio.run(go())

    return send


def make_client(transport, **changes: object) -> HttpProtectedVerdictClient:
    values = {
        "base_url": BASE_URL,
        "secret": SECRET,
        "transport": transport,
        "connect_timeout_ms": 200,
        "total_timeout_ms": 1500,
        "max_response_bytes": 512,
        **changes,
    }
    return HttpProtectedVerdictClient(**values)


# --- configuration: typed refusal, no default -----------------------------------------------------------------------


def test_the_budget_arithmetic_counts_every_acquisition_and_pins_the_repository_count() -> None:
    assert reader_config.ACQUISITIONS_PER_VERDICT == ACQUISITIONS_PER_VERDICT == 2
    budget = make_config().budget
    assert budget.required_deadline_ms == 2 * (100 + 100 + 300)
    assert budget.response_bound_ms == 1000 + 200
    assert budget.client_timeout_floor_ms == 1000 + 200 + 100


@pytest.mark.parametrize("name", reader_config.ALL_FIELDS)
def test_a_missing_value_is_a_typed_refusal_and_never_a_default(name: str) -> None:
    values = {key: value for key, value in TEST_BUDGET.items() if key != name}
    assert reader_config.parse_budget(values) is ConfigRefusal.MISSING_VALUE
    assert reader_config.parse_reader_config(values, secret=SECRET) is ConfigRefusal.MISSING_VALUE


@pytest.mark.parametrize("name", reader_config.ALL_FIELDS)
@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "100", None, 10**9])
def test_an_invalid_value_is_a_typed_refusal(name: str, bad: object) -> None:
    refusal = reader_config.parse_budget({**TEST_BUDGET, name: bad})
    assert refusal in (ConfigRefusal.INVALID_VALUE, ConfigRefusal.DEADLINE_TOO_SHORT)
    assert type(refusal) is ConfigRefusal


def test_an_unknown_key_or_a_non_mapping_is_refused() -> None:
    assert reader_config.parse_budget({**TEST_BUDGET, "retries": 3}) is ConfigRefusal.UNKNOWN_VALUE
    assert reader_config.parse_budget(None) is ConfigRefusal.INVALID_VALUE
    assert reader_config.parse_budget([1, 2]) is ConfigRefusal.INVALID_VALUE


def test_a_deadline_below_the_acquisition_arithmetic_is_refused_and_the_exact_floor_is_accepted() -> None:
    assert reader_config.parse_budget({**TEST_BUDGET, "deadline_ms": 999}) is ConfigRefusal.DEADLINE_TOO_SHORT
    assert type(reader_config.parse_budget({**TEST_BUDGET, "deadline_ms": 1000})) is ReaderBudget


@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        (None, ConfigRefusal.SECRET_INVALID),
        (123, ConfigRefusal.SECRET_INVALID),
        ("x" * 31, ConfigRefusal.SECRET_INVALID),
        (" " + "x" * 40, ConfigRefusal.SECRET_INVALID),
        ("x" * 40 + "\n", ConfigRefusal.SECRET_INVALID),
        ("é" * 40, ConfigRefusal.SECRET_INVALID),
        (b"x" * 31, ConfigRefusal.SECRET_INVALID),
        (OTHER_SECRET, ConfigRefusal.SECRET_NOT_DISTINCT),
        (OTHER_SECRET.encode(), ConfigRefusal.SECRET_NOT_DISTINCT),
    ],
)
def test_the_secret_must_be_at_least_256_bits_and_distinct_from_every_other_token(secret, expected) -> None:
    assert reader_config.parse_reader_config(TEST_BUDGET, secret=secret, other_secrets=(OTHER_SECRET,)) is expected


def test_config_and_budget_never_show_or_pickle_the_secret() -> None:
    config = make_config()
    assert SECRET not in f"{config!r}{config}{config.budget!r}" and repr(config) == "ReaderConfig()"
    with pytest.raises(TypeError):
        pickle.dumps(config)
    assert config.secret_sha256 == hashlib.sha256(SECRET.encode()).digest()  # only the digest is kept
    with pytest.raises(ReaderConfigRefused) as raised:
        ReaderBudget(**{**TEST_BUDGET, "deadline_ms": 1})
    assert str(raised.value) == "DEADLINE_TOO_SHORT" and raised.value.__cause__ is None


# --- wire: strict, closed, verdict-only -----------------------------------------------------------------------------


def test_a_request_round_trips_and_is_exactly_the_three_ids() -> None:
    subject = subject_of()
    raw = reader_wire.encode_request(subject)
    assert set(json.loads(raw)) == {"dispute_id", "job_id", "signed_result_id"}
    assert reader_wire.parse_request(raw) == subject


def _id() -> str:
    return str(uuid4())


def _hostile_requests() -> list[bytes]:
    d, j, r = _id(), _id(), _id()
    good = f'{{"dispute_id":"{d}","job_id":"{j}","signed_result_id":"{r}"}}'
    return [
        b"",
        b"[]",
        b"null",
        b"{}",
        f'{{"dispute_id":"{d}"}}'.encode(),
        b'{"dispute_id":"a","job_id":"b","signed_result_id":"c"}',
        good.replace("}", ',"x":1}').encode(),
        good.replace("{", f'{{"dispute_id":"{d}",', 1).encode(),  # duplicate key
        (good + " {}").encode(),
        (good + "x").encode(),
        good.replace(f'"{r}"', "5").encode(),
        good.replace(f'"{r}"', f'["{r}"]').encode(),
        good.replace(f'"{r}"', "NaN").encode(),
        b"\xef\xbb\xbf" + good.encode(),
        b"\xff\xfe",
    ]


@pytest.mark.parametrize("raw", _hostile_requests())
def test_a_hostile_request_is_not_parsed(raw: bytes) -> None:
    assert reader_wire.parse_request(raw) is None


@pytest.mark.parametrize(
    "bad_id",
    [
        str(uuid4()).upper(),
        str(uuid4()).replace("-", ""),
        "{" + str(uuid4()) + "}",
        "urn:uuid:" + str(uuid4()),
        " " + str(uuid4()),
        str(uuid4()) + "\n",
        "../../etc",
    ],
)
def test_only_the_canonical_lowercase_uuid_form_is_accepted(bad_id: str) -> None:
    body = json.dumps({"dispute_id": bad_id, "job_id": _id(), "signed_result_id": _id()}).encode()
    assert reader_wire.parse_request(body) is None


def test_a_verdict_and_a_refusal_round_trip_and_carry_only_the_closed_fields() -> None:
    subject = subject_of()
    for result in (match(subject), mismatch(subject)):
        wire = reader_wire.encode_response(result)
        assert wire is not None
        body = json.loads(wire)
        expected = {"verdict", "evidence_version", "rule_revision"} | (
            {"expected_category"} if result.comparison is Comparison.MISMATCH else set()
        )
        assert set(body) == expected and set(body["evidence_version"]) == {"reference", "receipt"}
        assert reader_wire.parse_response(wire, subject) == result
    for refusal in Refusal:
        wire = reader_wire.encode_response(Refused(subject, refusal))
        assert json.loads(wire) == {"refusal": refusal.value}
        assert reader_wire.parse_response(wire, subject) == Refused(subject, refusal)


def test_the_single_version_is_not_on_the_wire_in_production_mode() -> None:
    subject = subject_of()
    single = match(subject, EvidenceVersion(PAIR[0]))
    assert reader_wire.encode_response(single) is None
    wire = reader_wire.encode_response(single, allow_single_version=True)
    assert json.loads(wire)["evidence_version"]["receipt"] is None
    assert reader_wire.parse_response(wire, subject) is None  # a production client refuses it
    assert reader_wire.parse_response(wire, subject, allow_single_version=True) == single


def _verdict_body(**changes: object) -> dict:
    body: dict = {
        "verdict": "MATCH",
        "evidence_version": {"reference": str(PAIR[0]), "receipt": str(PAIR[1])},
        "rule_revision": COMPARISON_RULE_REVISION,
    }
    body.update(changes)
    return {key: value for key, value in body.items() if value is not ...}


@pytest.mark.parametrize(
    "body",
    [
        _verdict_body(extra=1),
        _verdict_body(verdict=...),
        _verdict_body(rule_revision=...),
        _verdict_body(evidence_version=...),
        _verdict_body(expected_category="WORKER_FAULT"),  # present for a MATCH
        _verdict_body(verdict="MISMATCH"),  # absent for a MISMATCH
        _verdict_body(verdict="MISMATCH", expected_category="UNKNOWN"),
        _verdict_body(verdict="match"),
        _verdict_body(rule_revision=5),
        _verdict_body(rule_revision="a b"),
        _verdict_body(rule_revision="x" * 65),
        _verdict_body(evidence_version={"reference": str(PAIR[0])}),
        _verdict_body(evidence_version={"reference": str(PAIR[0]), "receipt": str(PAIR[1]), "x": 1}),
        _verdict_body(evidence_version={"reference": "nope", "receipt": str(PAIR[1])}),
        _verdict_body(evidence_version={"reference": str(PAIR[0]), "receipt": "nope"}),
        _verdict_body(evidence_version={"reference": str(PAIR[0]), "receipt": None}),
        _verdict_body(evidence_version=str(PAIR[0])),
        {"refusal": "SOMETHING_ELSE"},
        {"refusal": 1},
        {"refusal": "CAPABILITY_UNAVAILABLE", "detail": "x"},
        {},
        {"verdict": "MATCH", "refusal": "SUBJECT_NOT_ELIGIBLE"},
    ],
)
def test_a_hostile_response_is_not_parsed(body: dict) -> None:
    assert reader_wire.parse_response(json.dumps(body).encode(), subject_of()) is None


@pytest.mark.parametrize(
    "raw",
    [
        b'{"verdict":"MATCH","verdict":"MISMATCH"}',
        b'{"refusal":"CAPABILITY_UNAVAILABLE","refusal":"SUBJECT_NOT_ELIGIBLE"}',
        b'{"refusal":"CAPABILITY_UNAVAILABLE"}{}',
        b'{"refusal":NaN}',
        b"[]",
        b"",
        b"\xff",
    ],
)
def test_a_malformed_or_duplicate_key_response_is_not_parsed(raw: bytes) -> None:
    assert reader_wire.parse_response(raw, subject_of()) is None


def test_another_rule_revision_is_an_unsupported_refusal_of_this_build() -> None:
    subject = subject_of()
    raw = json.dumps(_verdict_body(rule_revision="c04a-999")).encode()
    assert reader_wire.parse_response(raw, subject) == Refused(subject, Refusal.REFERENCE_UNSUPPORTED)


# --- the service: ASGI, uniform failure ------------------------------------------------------------------------------


def uniform(result) -> bool:
    status, _headers, body, _ = result
    return status == UNIFORM_STATUS and body == UNIFORM_BODY


def test_a_verdict_and_a_typed_refusal_are_answered_with_200_and_the_closed_body() -> None:
    subject = subject_of()
    for answer in (match(subject), mismatch(subject), Refused(subject, Refusal.SUBJECT_NOT_ELIGIBLE)):
        port = ScriptedPort(answer)
        app = create_reader_app(port, make_config())
        status, headers, body, _ = run(asgi_call(app, headers=good_headers(), body=request_body(subject)))
        assert status == 200 and headers[b"content-type"] == b"application/json"
        assert headers[b"cache-control"] == b"no-store"
        assert reader_wire.parse_response(body, subject) == answer
        assert port.calls == [subject]


FAILURE_CASES = {
    "no-authorization": {"headers": [("content-type", "application/json")]},
    "wrong-secret": {"headers": good_headers(OTHER_SECRET)},
    "wrong-scheme": {"headers": [("authorization", f"Basic {SECRET}"), ("content-type", "application/json")]},
    "lowercase-bearer": {"headers": [("authorization", f"bearer {SECRET}"), ("content-type", "application/json")]},
    "prefix-of-secret": {"headers": good_headers(SECRET[:-1])},
    "secret-plus-suffix": {"headers": good_headers(SECRET + "x")},
    "two-authorization-headers": {"headers": good_headers() + [("authorization", f"Bearer {SECRET}")]},
    "wrong-method": {"method": "PUT"},
    "get": {"method": "GET"},
    "wrong-path": {"path": ROUTE + "/x"},
    "root-path": {"path": "/"},
    "query-string": {"query": b"a=1"},
    "wrong-content-type": {"headers": [("authorization", f"Bearer {SECRET}"), ("content-type", "text/plain")]},
    "content-type-with-charset": {
        "headers": [("authorization", f"Bearer {SECRET}"), ("content-type", "application/json; charset=utf-8")]
    },
    "missing-content-type": {"headers": [("authorization", f"Bearer {SECRET}")]},
    "bad-content-length": {"headers": good_headers() + [("content-length", "abc")]},
    "oversize-declared": {"headers": good_headers() + [("content-length", "513")]},
    "oversize-streamed": {"chunks": [b"x" * 300, b"x" * 300]},
    "malformed-body": {"body": b"{not json"},
    "extra-key": {"body": b'{"dispute_id":"a"}'},
}


@pytest.mark.parametrize("case", sorted(FAILURE_CASES))
def test_every_failure_is_the_same_uniform_answer(case: str) -> None:
    subject = subject_of()
    port = ScriptedPort()
    app = create_reader_app(port, make_config())
    kwargs = {"headers": good_headers(), "body": request_body(subject), **FAILURE_CASES[case]}
    result = run(asgi_call(app, **kwargs))
    assert uniform(result) and result[1][b"content-type"] == b"application/json"
    assert port.calls == []  # nothing reached the verdict port
    reference = run(asgi_call(app, headers=good_headers(OTHER_SECRET), body=request_body(subject)))
    assert result[:3] == reference[:3]  # identical status, headers and body to a plain auth failure


def test_the_credential_is_checked_before_the_body_is_read() -> None:
    app = create_reader_app(ScriptedPort(), make_config())
    result = run(asgi_call(app, headers=good_headers(OTHER_SECRET), body=request_body(subject_of())))
    assert uniform(result) and result[3] == 0  # receive() was never called


def test_the_secret_is_compared_in_constant_time_on_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, int]] = []
    real = hmac.compare_digest

    def spy(left, right):
        calls.append((len(left), len(right)))
        return real(left, right)

    app = create_reader_app(ScriptedPort(), make_config())  # built first: the config check compares as well
    monkeypatch.setattr(reader_service.hmac, "compare_digest", spy)
    for secret in (SECRET, OTHER_SECRET, SECRET[:-1], "short"):
        run(asgi_call(app, headers=good_headers(secret), body=request_body(subject_of())))
    assert calls == [(32, 32)] * 4  # always two SHA-256 digests, whatever the length presented


def test_a_missing_or_invalid_configuration_is_not_ready_and_answers_every_request_uniformly() -> None:
    subject = subject_of()
    port = ScriptedPort()
    for config in (ConfigRefusal.MISSING_VALUE, ConfigRefusal.SECRET_INVALID, None):
        app = create_reader_app(port, config)
        assert uniform(run(asgi_call(app, headers=good_headers(), body=request_body(subject))))
    assert uniform(
        run(asgi_call(create_reader_app(None, make_config()), headers=good_headers(), body=request_body(subject)))
    )
    assert port.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError(f"db failed with {PROTECTED_STRINGS[0]}{'ab' * 32} and seed_value"),
        "not a verdict",
        None,
        lambda s: match(subject_of()),  # a verdict about ANOTHER subject
        lambda s: Refused(subject_of(), Refusal.IDENTITY_MISMATCH),
        lambda s: match(s, EvidenceVersion(PAIR[0])),  # single version in production mode
    ],
    ids=["raises", "string", "none", "other-subject", "other-subject-refusal", "single-version"],
)
def test_a_failing_or_wrong_verdict_port_is_the_uniform_answer_without_its_error(answer, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    subject = subject_of()
    app = create_reader_app(ScriptedPort(answer if answer is not None else (lambda s: None)), make_config())
    result = run(asgi_call(app, headers=good_headers(), body=request_body(subject)))
    assert uniform(result)
    assert not own_records(caplog) and "seed_value" not in f"{caplog.text}{result[2]!r}"


def test_the_single_version_wire_form_is_served_only_for_tests() -> None:
    subject = subject_of()
    port = ScriptedPort(lambda s: match(s, EvidenceVersion(PAIR[0])))
    app = create_reader_app(port, make_config(), allow_single_version_for_tests=True)
    status, _, body, _ = run(asgi_call(app, headers=good_headers(), body=request_body(subject)))
    assert status == 200 and json.loads(body)["evidence_version"]["receipt"] is None
    with pytest.raises(TypeError):
        create_reader_app(port, make_config(), allow_single_version_for_tests=1)  # type: ignore[arg-type]


def test_over_the_cap_is_refused_at_once_without_a_queue_and_the_slot_returns_when_the_worker_ends() -> None:
    gate = threading.Event()
    port = ScriptedPort(gate=gate)
    app = create_reader_app(port, make_config(max_in_flight=1))
    first = subject_of()
    results: list = []

    async def scenario() -> None:
        task = asyncio.create_task(asgi_call(app, headers=good_headers(), body=request_body(first)))
        while not port.entered.is_set():
            await asyncio.sleep(0.01)
        started = time.monotonic()
        refused = await asgi_call(app, headers=good_headers(), body=request_body(subject_of()))
        assert time.monotonic() - started < 0.5  # never waited on
        assert uniform(refused)
        gate.set()
        results.append(await task)
        again = await asgi_call(app, headers=good_headers(), body=request_body(subject_of()))
        results.append(again)

    run(scenario())
    assert results[0][0] == 200 and results[1][0] == 200
    assert len(port.calls) == 2  # the refused one never reached the port


def test_a_cancelled_request_does_not_free_a_slot_the_worker_still_holds() -> None:
    gate = threading.Event()
    port = ScriptedPort(gate=gate)
    app = create_reader_app(port, make_config(max_in_flight=1))

    async def scenario() -> None:
        task = asyncio.create_task(asgi_call(app, headers=good_headers(), body=request_body(subject_of())))
        while not port.entered.is_set():
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert uniform(await asgi_call(app, headers=good_headers(), body=request_body(subject_of())))  # still full
        gate.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if app._in_flight == 0:
                break
        status = (await asgi_call(app, headers=good_headers(), body=request_body(subject_of())))[0]
        assert status == 200

    run(scenario())


def test_shutdown_closes_the_verdict_port_and_every_later_request_is_uniform() -> None:
    port = ScriptedPort()
    app = create_reader_app(port, make_config())
    messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent: list[str] = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message["type"])

    run(app({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    assert port.closed.is_set()
    assert uniform(run(asgi_call(app, headers=good_headers(), body=request_body(subject_of()))))
    assert port.calls == []


def test_a_websocket_scope_is_closed_and_not_served() -> None:
    app = create_reader_app(ScriptedPort(), make_config())
    sent: list[str] = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message["type"])

    run(app({"type": "websocket"}, receive, send))
    assert sent == ["websocket.close"]


def test_nothing_protected_is_in_the_service_its_repr_pickle_or_the_log(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    app = create_reader_app(ScriptedPort(), make_config())
    for headers in (good_headers(), good_headers(OTHER_SECRET)):
        run(asgi_call(app, headers=headers, body=request_body(subject_of())))
    assert repr(app) == "ReaderService()" and SECRET not in f"{app!r}{app.__dict__!r}".replace(
        hashlib.sha256(SECRET.encode()).hexdigest(), ""
    )
    with pytest.raises(TypeError):
        pickle.dumps(app)
    assert not own_records(caplog)


def test_the_modules_open_no_socket_and_import_no_database_or_domain_package() -> None:
    forbidden_roots = {"socket", "uvicorn", "sqlalchemy", "psycopg", "asyncpg", "subprocess", "os"}
    forbidden_prefixes = ("gpu_marketplace.repositories", "gpu_marketplace.domain", "gpu_marketplace.api")
    for module in (reader_config, reader_wire, reader_service, reader_client):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
            for name in names:
                assert name.split(".")[0] not in forbidden_roots, (module.__name__, name)
                assert not name.startswith(forbidden_prefixes), (module.__name__, name)
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"start_server", "create_server", "bind", "listen", "getenv", "environ"}


# --- the Manager client -----------------------------------------------------------------------------------------------


def test_the_client_and_service_agree_end_to_end_without_a_network() -> None:
    subject = subject_of()
    for answer in (match(subject), mismatch(subject), Refused(subject, Refusal.REFERENCE_UNAVAILABLE)):
        app = create_reader_app(ScriptedPort(answer), make_config())
        assert make_client(asgi_transport(app)).verdict(subject) == answer


def test_the_client_sends_exactly_the_closed_request() -> None:
    subject = subject_of()
    seen: list[ReaderHttpRequest] = []

    def transport(request: ReaderHttpRequest) -> ReaderHttpResponse:
        seen.append(request)
        return ReaderHttpResponse(200, "application/json", reader_wire.encode_response(match(subject)))

    make_client(transport).verdict(subject)
    (request,) = seen
    assert request.url == BASE_URL + ROUTE
    assert dict(request.headers) == {
        "authorization": f"Bearer {SECRET}",
        "content-type": "application/json",
        "accept": "application/json",
    }
    assert set(json.loads(request.body)) == {"dispute_id", "job_id", "signed_result_id"}
    assert (request.connect_timeout_s, request.total_timeout_s, request.max_response_bytes) == (0.2, 1.5, 512)
    assert SECRET not in f"{request!r}"


def unavailable(subject: DisputeSubject) -> Refused:
    return Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)


GOOD = json.dumps(_verdict_body()).encode()


@pytest.mark.parametrize(
    "response",
    [
        ReaderHttpResponse(503, "application/json", UNIFORM_BODY),
        ReaderHttpResponse(302, "application/json", GOOD),
        ReaderHttpResponse(201, "application/json", GOOD),
        ReaderHttpResponse(200, "text/plain", GOOD),
        ReaderHttpResponse(200, "application/json; charset=utf-8", GOOD),
        ReaderHttpResponse(200, None, GOOD),
        ReaderHttpResponse(200, "application/json", b"x" * 513),
        ReaderHttpResponse(200, "application/json", b'{"verdict":"MATCH","verdict":"MATCH"}'),
        ReaderHttpResponse(200, "application/json", b""),
        ReaderHttpResponse(200, "application/json", json.dumps(_verdict_body(extra=1)).encode()),
        ReaderHttpResponse(
            200,
            "application/json",
            json.dumps(_verdict_body(evidence_version={"reference": str(PAIR[0]), "receipt": None})).encode(),
        ),
        "not a response",
        None,
    ],
    ids=[
        "503",
        "redirect",
        "201",
        "text",
        "charset",
        "no-type",
        "oversize",
        "duplicate-keys",
        "empty",
        "extra-key",
        "single-version",
        "string",
        "none",
    ],
)
def test_every_unusable_answer_is_capability_unavailable(response) -> None:
    subject = subject_of()
    assert make_client(lambda request: response).verdict(subject) == unavailable(subject)


def test_a_transport_error_is_capability_unavailable_and_nothing_of_it_leaves(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    subject = subject_of()

    def broken(request):
        raise OSError(f"connect to {BASE_URL} with Bearer {SECRET} failed seed_value")

    result = make_client(broken).verdict(subject)
    assert result == unavailable(subject)
    assert SECRET not in f"{result!r}{result}{caplog.text}" and not caplog.records


def test_a_transport_that_ignores_its_timeout_is_cut_off_at_the_total_deadline() -> None:
    subject = subject_of()
    release = threading.Event()
    client = make_client(
        lambda request: (release.wait(5), ReaderHttpResponse(200, "application/json", GOOD))[1],
        connect_timeout_ms=50,
        total_timeout_ms=150,
    )
    started = time.monotonic()
    assert client.verdict(subject) == unavailable(subject)
    assert time.monotonic() - started < 1.0
    release.set()


def test_the_client_refuses_a_single_version_unless_built_for_tests_and_a_foreign_revision_is_unsupported() -> None:
    subject = subject_of()
    single = reader_wire.encode_response(match(subject, EvidenceVersion(PAIR[0])), allow_single_version=True)
    transport = lambda request: ReaderHttpResponse(200, "application/json", single)
    assert make_client(transport).verdict(subject) == unavailable(subject)
    assert make_client(transport, allow_single_version_for_tests=True).verdict(subject) == match(
        subject, EvidenceVersion(PAIR[0])
    )
    foreign = json.dumps(_verdict_body(rule_revision="c04a-999")).encode()
    result = make_client(lambda request: ReaderHttpResponse(200, "application/json", foreign)).verdict(subject)
    assert result == Refused(subject, Refusal.REFERENCE_UNSUPPORTED)


@pytest.mark.parametrize(
    "changes",
    [
        {"secret": None},
        {"secret": "short"},
        {"secret": OTHER_SECRET, "other_secrets": (OTHER_SECRET,)},
        {"base_url": None},
        {"base_url": ""},
        {"base_url": "ftp://reader.test"},
        {"base_url": "http://user:pw@reader.test"},
        {"base_url": "http://reader.test/path"},
        {"base_url": "http://reader.test?x=1"},
        {"base_url": "http://reader.test#x"},
        {"base_url": "reader.test"},
        {"connect_timeout_ms": None},
        {"connect_timeout_ms": 0},
        {"connect_timeout_ms": True},
        {"connect_timeout_ms": 1.5},
        {"total_timeout_ms": None},
        {"total_timeout_ms": 100, "connect_timeout_ms": 200},
        {"max_response_bytes": None},
        {"max_response_bytes": 0},
        {"max_response_bytes": 10**6},
    ],
)
def test_the_client_refuses_a_missing_or_invalid_configuration(changes: dict) -> None:
    with pytest.raises(ReaderConfigRefused):
        make_client(lambda request: None, **changes)


def test_the_client_has_no_default_for_any_value() -> None:
    for name in ("base_url", "secret", "transport", "connect_timeout_ms", "total_timeout_ms", "max_response_bytes"):
        values = {
            "base_url": BASE_URL,
            "secret": SECRET,
            "transport": lambda request: None,
            "connect_timeout_ms": 200,
            "total_timeout_ms": 1500,
            "max_response_bytes": 512,
        }
        del values[name]
        with pytest.raises(TypeError):
            HttpProtectedVerdictClient(**values)


def test_the_client_never_shows_or_pickles_its_secret() -> None:
    client = make_client(lambda request: None)
    assert repr(client) == "HttpProtectedVerdictClient()" and SECRET not in f"{client!r}"
    with pytest.raises(TypeError):
        pickle.dumps(client)


def test_the_httpx_transport_posts_once_without_following_redirects_and_caps_the_response() -> None:
    subject = subject_of()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == ROUTE:
            return httpx.Response(302, headers={"location": BASE_URL + "/elsewhere"})
        return httpx.Response(200, content=GOOD)

    client = make_client(httpx_transport(_client_transport=httpx.MockTransport(handler)))
    assert client.verdict(subject) == unavailable(subject)
    assert [r.url.path for r in seen] == [ROUTE]  # the redirect was not followed
    assert seen[0].method == "POST" and seen[0].headers["authorization"] == f"Bearer {SECRET}"

    big = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"x" * 5000, headers={"content-type": "application/json"})
    )
    assert make_client(httpx_transport(_client_transport=big)).verdict(subject) == unavailable(subject)

    good = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=reader_wire.encode_response(match(subject)), headers={"content-type": "application/json"}
        )
    )
    assert make_client(httpx_transport(_client_transport=good)).verdict(subject) == match(subject)
