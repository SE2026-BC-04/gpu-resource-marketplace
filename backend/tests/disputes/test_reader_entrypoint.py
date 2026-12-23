"""C-COMPARE (C04A): the thin reader process entrypoint. Pure unit tests with fakes: no database, no network, no server.

Every number and secret below is TEST-ONLY and injected (all production parameters stay PENDING_PARAMS).
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import pickle
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import pytest

import gpu_marketplace
from gpu_marketplace.disputes import reader_entrypoint, reader_wire
from gpu_marketplace.disputes.comparison_ports import DisputeSubject
from gpu_marketplace.disputes.reader_config import ConfigRefusal
from gpu_marketplace.disputes.reader_entrypoint import (
    ReaderStartRefused,
    StartRefusal,
    TrustedReaderInputs,
    build_reader_app,
    main,
    start_reader_app,
)
from gpu_marketplace.disputes.reader_service import ROUTE, UNIFORM_BODY, UNIFORM_STATUS, ReaderService
from gpu_marketplace.repositories import protected_reader_deadline
from gpu_marketplace.repositories.protected_reader import SNAPSHOT_PAIR_SQL, SNAPSHOT_SQL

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
SECRET = "k" * 8 + hashlib.sha256(b"test-only entrypoint secret").hexdigest()
OTHER_SECRET = "j" * 8 + hashlib.sha256(b"another test-only entrypoint token").hexdigest()
ENTRYPOINT_SOURCE = Path(reader_entrypoint.__file__)


class FakeResult:
    def one_or_none(self):
        return None  # no such Dispute: the verdict is a typed refusal, which is a valid 200 answer


class FakeConnection:
    def __init__(self, statements: list[object]) -> None:
        self._statements = statements

    def execute(self, statement, parameters):
        self._statements.append(statement)
        return FakeResult()

    def rollback(self) -> None:
        pass


class FakeFactory:
    """The injected reader connection port: records calls and the statements it saw."""

    def __init__(self) -> None:
        self.calls = 0
        self.statements: list[object] = []

    @contextmanager
    def __call__(self):
        self.calls += 1
        yield FakeConnection(self.statements)


def inputs_of(factory=None, **changes: object) -> TrustedReaderInputs:
    values = {
        "connect": factory if factory is not None else FakeFactory(),
        "budget_values": dict(TEST_BUDGET),
        "secret": SECRET,
        "other_secrets": (OTHER_SECRET,),
        **changes,
    }
    return TrustedReaderInputs(**values)


async def post(app, subject: DisputeSubject | None = None, secret: str = SECRET):
    sent: list[dict] = []
    body = reader_wire.encode_request(subject or DisputeSubject(uuid4(), uuid4(), uuid4()))
    parts = [body]

    async def receive():
        if not parts:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": parts.pop(0), "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": ROUTE,
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {secret}".encode()), (b"content-type", b"application/json")],
    }
    await app(scope, receive, send)
    status = next(m for m in sent if m["type"] == "http.response.start")["status"]
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


class RecordingProvider:
    instances: ClassVar[list[RecordingProvider]] = []

    # the same required keyword as the real provider: an entrypoint that omits it fails here too
    def __init__(self, connect, budget, *, receipt_version: bool, allow_single_version_for_tests: bool = False) -> None:
        self.connect = connect
        self.budget = budget
        self.receipt_version = receipt_version
        self.allow_single_version_for_tests = allow_single_version_for_tests
        RecordingProvider.instances.append(self)

    def verdict(self, subject):  # pragma: no cover - never reached in these tests
        raise AssertionError("not called")

    def close(self) -> None:
        pass


@pytest.fixture
def recording(monkeypatch):
    RecordingProvider.instances = []
    monkeypatch.setattr(reader_entrypoint, "BoundedReferenceProvider", RecordingProvider)
    return RecordingProvider


# --- receipt_version=True on every production path ---------------------------------------------------------------


def test_build_passes_receipt_version_true_and_the_injected_factory(recording):
    factory = FakeFactory()
    app = build_reader_app(inputs_of(factory))
    assert type(app) is ReaderService
    (provider,) = recording.instances
    assert provider.receipt_version is True
    assert provider.connect is factory


@pytest.mark.parametrize("path", ["build", "start", "main"])
def test_every_production_path_builds_a_pair_provider(recording, path):
    loader = lambda: inputs_of()
    if path == "build":
        build_reader_app(inputs_of())
    elif path == "start":
        start_reader_app(loader)
    else:
        main(loader)
    assert [(p.receipt_version, p.allow_single_version_for_tests) for p in recording.instances] == [(True, False)]


def test_f1_every_production_caller_of_a_provider_passes_receipt_version_true_and_never_the_test_only_flag():
    package = Path(gpu_marketplace.__file__).parent
    callers, sources = [], []
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", None))
            if name == "PostgresEvidenceSource":  # it takes the same two keywords, so a direct caller is checked too
                sources.append((path.name, sorted(f"{k.arg}={ast.unparse(k.value)}" for k in node.keywords)))
            if name not in ("ProtectedReferenceProvider", "BoundedReferenceProvider"):
                continue
            keywords = {k.arg: k.value for k in node.keywords}  # a ``**mapping`` would appear under the key None
            assert set(keywords) == {"receipt_version"}, path
            value = keywords["receipt_version"]
            assert isinstance(value, ast.Constant) and value.value is True, path
            callers.append(path.name)
    assert callers == ["reader_entrypoint.py"]  # the one production caller; a new one must be reviewed here
    assert sources == [  # only the two providers build a source, and only by forwarding what they were given
        (
            "protected_reader.py",
            ["allow_single_version_for_tests=allow_single_version_for_tests", "receipt_version=receipt_version"],
        ),
        (
            "protected_reader_deadline.py",
            ["allow_single_version_for_tests=self._single_version_allowed", "receipt_version=self._pair"],
        ),
    ]


def test_real_provider_reads_the_pair_statement_never_the_single_version_one():
    factory = FakeFactory()
    app = build_reader_app(inputs_of(factory))
    try:
        status, body = asyncio.run(post(app))
        assert (status, body) == (200, body) and body != UNIFORM_BODY
        assert factory.calls >= 1
        assert factory.statements and all(s is SNAPSHOT_PAIR_SQL for s in factory.statements)
        assert SNAPSHOT_SQL not in factory.statements
    finally:
        app.shutdown()


def test_the_real_provider_class_is_the_bounded_one_with_pair_form():
    app = build_reader_app(inputs_of())
    try:
        provider = app._verdicts
        assert type(provider) is protected_reader_deadline.BoundedReferenceProvider
        assert provider._pair is True
        assert app._single is False
    finally:
        app.shutdown()


# --- no way to ask for the single-version form; unknown keys; fail closed ---------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"receipt_version": False},
        {"receipt_version": True},
        {"allow_single_version_for_tests": True},
        {"single_version": True},
        {"dsn": "postgresql://x"},
        {"anything_else": 1},
    ],
)
def test_unknown_extra_config_keys_are_refused_and_build_nothing(recording, extra):
    factory = FakeFactory()
    values = {**TEST_BUDGET, **extra}
    app = build_reader_app(inputs_of(factory, budget_values=values))
    assert recording.instances == [] and factory.calls == 0
    status, body = asyncio.run(post(app))
    assert (status, body) == (UNIFORM_STATUS, UNIFORM_BODY)
    with pytest.raises(ReaderStartRefused) as refused:
        start_reader_app(lambda: inputs_of(factory, budget_values=values))
    assert refused.value.code is StartRefusal.CONFIG_REFUSED
    assert refused.value.config is ConfigRefusal.UNKNOWN_VALUE


def test_entrypoint_signatures_have_no_switch_for_the_single_version_form():
    import inspect

    for function in (build_reader_app, start_reader_app, main):
        assert not [n for n in inspect.signature(function).parameters if "version" in n or "single" in n]
    keywords = {k.arg for n in ast.walk(_tree()) if isinstance(n, ast.Call) for k in n.keywords}
    assert "allow_single_version_for_tests" not in keywords
    assert [k for k in keywords if k == "receipt_version"] == ["receipt_version"]


def bad_inputs():
    missing = dict(TEST_BUDGET)
    del missing["deadline_ms"]
    short = {**TEST_BUDGET, "deadline_ms": 10}
    return {
        "missing_budget_key": (inputs_of(budget_values=missing), ConfigRefusal.MISSING_VALUE),
        "deadline_too_short": (inputs_of(budget_values=short), ConfigRefusal.DEADLINE_TOO_SHORT),
        "float_value": (inputs_of(budget_values={**TEST_BUDGET, "connect_ms": 100.0}), ConfigRefusal.INVALID_VALUE),
        "budget_not_mapping": (inputs_of(budget_values=None), ConfigRefusal.INVALID_VALUE),
        "no_secret": (inputs_of(secret=None), ConfigRefusal.SECRET_INVALID),
        "short_secret": (inputs_of(secret="short"), ConfigRefusal.SECRET_INVALID),
        "secret_not_distinct": (inputs_of(other_secrets=(SECRET,)), ConfigRefusal.SECRET_NOT_DISTINCT),
    }


@pytest.mark.parametrize("name", list(bad_inputs()))
def test_invalid_trusted_config_fails_closed_with_the_uniform_failure(recording, name):
    inputs, code = bad_inputs()[name]
    app = build_reader_app(inputs)
    assert recording.instances == [] and inputs.connect.calls == 0
    assert asyncio.run(post(app)) == (UNIFORM_STATUS, UNIFORM_BODY)
    with pytest.raises(ReaderStartRefused) as refused:
        start_reader_app(lambda: inputs)
    assert (refused.value.code, refused.value.config) == (StartRefusal.CONFIG_REFUSED, code)
    assert recording.instances == []


@pytest.mark.parametrize("bad", [None, object(), {"connect": FakeFactory()}, "inputs"])
def test_missing_or_mistyped_inputs_give_a_not_ready_app(recording, bad):
    app = build_reader_app(bad)
    assert asyncio.run(post(app)) == (UNIFORM_STATUS, UNIFORM_BODY)
    assert recording.instances == []


def test_a_non_callable_connection_factory_is_refused(recording):
    inputs = inputs_of(connect="postgresql://literal")
    assert asyncio.run(post(build_reader_app(inputs))) == (UNIFORM_STATUS, UNIFORM_BODY)
    with pytest.raises(ReaderStartRefused) as refused:
        start_reader_app(lambda: inputs)
    assert refused.value.code is StartRefusal.CONNECTION_FACTORY_INVALID
    assert recording.instances == []


@pytest.mark.parametrize("others", ["not-a-sequence", None, 7])
def test_other_secrets_must_be_a_sequence(recording, others):
    inputs = inputs_of(other_secrets=others)
    with pytest.raises(ReaderStartRefused) as refused:
        start_reader_app(lambda: inputs)
    assert refused.value.code is StartRefusal.TRUSTED_INPUT_INVALID
    assert asyncio.run(post(build_reader_app(inputs))) == (UNIFORM_STATUS, UNIFORM_BODY)


def test_main_refuses_to_start_without_trusted_config():
    with pytest.raises(ReaderStartRefused) as refused:
        main()
    assert refused.value.code is StartRefusal.TRUSTED_INPUT_MISSING
    with pytest.raises(ReaderStartRefused):
        main("not callable")  # type: ignore[arg-type]


def test_a_failing_loader_refuses_and_keeps_nothing_of_the_error():
    def loader():
        raise RuntimeError(f"cannot read /secret/path with {SECRET}")

    with pytest.raises(ReaderStartRefused) as refused:
        main(loader)
    assert refused.value.code is StartRefusal.TRUSTED_INPUT_MISSING
    assert refused.value.__cause__ is None and refused.value.__suppress_context__ is True
    assert SECRET not in str(refused.value) and "/secret/path" not in repr(refused.value.args)


def test_a_loader_returning_the_wrong_type_refuses():
    with pytest.raises(ReaderStartRefused) as refused:
        main(lambda: {"connect": FakeFactory()})  # type: ignore[arg-type, return-value]
    assert refused.value.code is StartRefusal.TRUSTED_INPUT_INVALID


# --- the produced app: normal answer, uniform failure on refusal, no leak ----------------------------------------


def test_valid_inputs_give_a_ready_app_that_authenticates_and_answers():
    app = main(lambda: inputs_of())
    try:
        status, body = asyncio.run(post(app))
        assert status == 200 and body != UNIFORM_BODY
        assert asyncio.run(post(app, secret="x" * 72)) == (UNIFORM_STATUS, UNIFORM_BODY)
    finally:
        app.shutdown()


def test_a_wrong_secret_against_the_unconfigured_app_is_the_same_uniform_answer():
    refused_app = build_reader_app(None)
    assert asyncio.run(post(refused_app)) == (UNIFORM_STATUS, UNIFORM_BODY)
    assert asyncio.run(post(refused_app, secret="x" * 72)) == (UNIFORM_STATUS, UNIFORM_BODY)


def test_inputs_and_exceptions_show_and_pickle_nothing_secret():
    inputs = inputs_of()
    assert SECRET not in repr(inputs) and repr(inputs) == "TrustedReaderInputs()"
    with pytest.raises(TypeError):
        pickle.dumps(inputs)
    with pytest.raises(ReaderStartRefused) as refused:
        main()
    with pytest.raises(TypeError):
        pickle.dumps(refused.value)


# --- static facts about the module --------------------------------------------------------------------------------


def _tree() -> ast.Module:
    return ast.parse(ENTRYPOINT_SOURCE.read_text(encoding="utf-8"))


def _imported_modules() -> set[str]:
    names: set[str] = set()
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_module_imports_nothing_that_holds_a_credential_or_opens_a_connection():
    allowed_prefixes = (
        "__future__",
        "collections.abc",
        "dataclasses",
        "enum",
        "typing",
        "gpu_marketplace.disputes.reader_config",
        "gpu_marketplace.disputes.reader_service",
        "gpu_marketplace.repositories.protected_reader",
        "gpu_marketplace.repositories.protected_reader_deadline",
    )
    imported = _imported_modules()
    assert imported, "the module must import its two parts"
    assert not [m for m in imported if not m.startswith(allowed_prefixes)], imported
    forbidden = (
        "os",
        "sys",
        "psycopg",
        "sqlalchemy",
        "socket",
        "subprocess",
        "settings",
        "dotenv",
        "pathlib",
        "uvicorn",
    )
    assert not [m for m in imported if m.split(".")[0] in forbidden or "settings" in m or "config.env" in m]


def test_no_environment_read_and_no_literal_connection_target_or_secret():
    tree = _tree()
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not names & {"environ", "getenv", "getenvb", "create_engine", "connect_args", "open", "environment"}
    # string literals outside docstrings: annotations/messages only, no DSN, host, login or secret
    docstrings = {
        id(n.body[0].value)
        for n in ast.walk(tree)
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef))
        and n.body
        and isinstance(n.body[0], ast.Expr)
        and isinstance(n.body[0].value, ast.Constant)
    }
    strings = [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings
    ]
    assert not [s for s in strings if "://" in s or "host" in s.lower() or "dbname" in s or "password" in s.lower()]
    # no numeric literal other than structural ones: every parameter comes from the trusted config
    numbers = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and type(n.value) is int]
    assert set(numbers) <= {0, 1}


def test_module_defines_no_default_for_a_trusted_value():
    tree = _tree()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "TrustedReaderInputs":
            fields = [s for s in node.body if isinstance(s, ast.AnnAssign)]
            assert fields and all(
                isinstance(f.value, ast.Call) and getattr(f.value.func, "id", "") == "field" for f in fields
            )
            assert all(not any(k.arg == "default" for k in f.value.keywords) for f in fields)
