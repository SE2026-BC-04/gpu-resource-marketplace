"""C-COMPARE (C04A): hard deadline, cancellation, bounded cleanup and exact acquisition count. No database.

Fake connections stand in for the reader login so that the hang, the cancel and the late connect are exact and fast. The
real cancellation of a statement blocked by PostgreSQL is covered natively in
``test_protected_reader_service_postgres.py``. Every number is TEST-ONLY and injected (all production values stay
PENDING_PARAMS).
"""

from __future__ import annotations

import inspect
import logging
import pickle
import threading
import time
from uuid import uuid4

import pytest

from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_config import ReaderBudget
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict
from gpu_marketplace.repositories.protected_reader import (
    ACQUISITIONS_PER_VERDICT,
    PostgresEvidenceSource,
    ProtectedReferenceProvider,
)
from gpu_marketplace.repositories.protected_reader_deadline import BoundedReferenceProvider

DIGEST = "sha256:" + "c1" * 32
SINGLE_VERSION = {"receipt_version": False, "allow_single_version_for_tests": True}  # the explicit test-only form
# TEST-ONLY: required deadline = 2 * (10 + 10 + 30) = 100 ms; response bound = 100 + 100 ms.
BUDGET = ReaderBudget(
    pool_acquire_ms=10,
    connect_ms=10,
    statement_ms=30,
    cleanup_ms=100,
    ipc_overhead_ms=10,
    deadline_ms=100,
    max_in_flight=1,
    max_body_bytes=512,
)


class FakeDriver:
    def __init__(self, connection: FakeConnection) -> None:
        self._connection = connection
        self.cancel_timeouts: list[float] = []

    def cancel_safe(self, *, timeout: float) -> None:
        self.cancel_timeouts.append(timeout)
        self._connection.cancelled.set()


class FakePooled:
    def __init__(self, connection: FakeConnection) -> None:
        self.driver_connection = FakeDriver(connection)


class FakeResult:
    def __init__(self, row: tuple | None) -> None:
        self._row = row

    def one_or_none(self):
        return self._row


class FakeConnection:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world
        self.cancelled = threading.Event()
        self.connection = FakePooled(self)

    def execute(self, statement, parameters):
        self.world.executes += 1
        mode = self.world.mode
        if mode == "hang-cancellable":
            self.cancelled.wait(5)
            raise RuntimeError(f"canceling statement; seed_value {DIGEST}")
        if mode == "hang-uncancellable":
            self.world.release.wait(5)
        elif mode == "slow":
            time.sleep(self.world.slow_s)
        elif mode == "error":
            raise RuntimeError(f"permission denied for column seed_value {DIGEST}")
        return FakeResult(self.world.row)

    def rollback(self) -> None:
        pass


class FakeContext:
    def __init__(self, world: FakeWorld) -> None:
        self.world = world
        self.connection = FakeConnection(world)

    def __enter__(self) -> FakeConnection:
        self.world.calls += 1
        if self.world.connect_delay_s:
            time.sleep(self.world.connect_delay_s)
        return self.connection

    def __exit__(self, *exc) -> None:
        self.world.exits += 1


class FakeWorld:
    """The connection factory plus the script of what the fake database does."""

    def __init__(self, subject: DisputeSubject, mode: str = "ok") -> None:
        self.mode = mode
        self.calls = 0
        self.exits = 0
        self.executes = 0
        self.connect_delay_s = 0.0
        self.slow_s = 0.0
        self.release = threading.Event()
        self.row = (
            subject.dispute_id,
            subject.job_id,
            subject.result_id,
            "OPEN",
            subject.result_id,
            subject.job_id,
            "SUCCESS",
            None,
            DIGEST,
            subject.job_id,
            "demo-v1-public1",
            "SUCCESS",
            None,
            DIGEST,
            uuid4(),  # the reference version
            uuid4(),  # the receipt version, read by the pair form only
        )

    def __call__(self) -> FakeContext:
        return FakeContext(self)


def subject_of() -> DisputeSubject:
    return DisputeSubject(dispute_id=uuid4(), job_id=uuid4(), result_id=uuid4())


def unavailable(subject: DisputeSubject) -> Refused:
    return Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)


def wait_until(predicate, seconds: float = 2.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_one_verdict_acquires_exactly_the_documented_number_of_times_and_the_counters_say_so() -> None:
    subject = subject_of()
    world = FakeWorld(subject)
    provider = BoundedReferenceProvider(world, BUDGET, receipt_version=True)
    for index in (1, 2):
        result = provider.verdict(subject)
        assert type(result) is ProtectedVerdict and result.comparison is Comparison.MATCH
        assert world.calls == ACQUISITIONS_PER_VERDICT * index
    assert wait_until(lambda: provider.stats.acquisitions == 4)
    stats = provider.stats
    assert (stats.verdicts, stats.deadline_exceeded, stats.rejected_over_cap) == (2, 0, 0)
    assert stats.acquisitions == ACQUISITIONS_PER_VERDICT * stats.verdicts


def test_a_hung_statement_is_cancelled_at_the_deadline_and_no_further_connection_is_taken() -> None:
    subject = subject_of()
    world = FakeWorld(subject, "hang-cancellable")
    provider = BoundedReferenceProvider(world, BUDGET, receipt_version=True)
    # perf_counter: on Windows time.monotonic() moves in 15.6 ms steps and can read a full 100 ms wait as 94 ms
    started = time.perf_counter()
    result = provider.verdict(subject)
    elapsed = time.perf_counter() - started
    assert result == unavailable(subject)
    assert 0.1 <= elapsed < 0.1 + 0.1 + 0.15  # deadline, then at most cleanup
    assert world.calls == 1  # the confirmation was never acquired
    assert wait_until(lambda: provider.stats.in_flight == 0)  # the cancelled worker really ended
    stats = provider.stats
    assert (stats.deadline_exceeded, stats.acquisitions) == (1, 1)
    assert world.calls == world.exits


def test_the_caller_never_waits_past_deadline_plus_cleanup_even_if_the_cancel_does_nothing() -> None:
    subject = subject_of()
    world = FakeWorld(subject, "hang-uncancellable")
    provider = BoundedReferenceProvider(world, BUDGET, receipt_version=True)
    started = time.monotonic()
    assert provider.verdict(subject) == unavailable(subject)
    assert time.monotonic() - started < BUDGET.response_bound_ms / 1000 + 0.15
    # the worker still holds its slot, so the number of reader sessions stays bounded: over the cap is refused at once
    assert provider.stats.in_flight == 1
    started = time.monotonic()
    other = subject_of()
    assert provider.verdict(other) == unavailable(other)  # NOT queued, never reaches the factory
    assert time.monotonic() - started < 0.05
    assert provider.stats.rejected_over_cap == 1 and world.calls == 1
    world.release.set()
    assert wait_until(lambda: provider.stats.in_flight == 0)
    world.mode = "ok"
    assert type(provider.verdict(subject)) is ProtectedVerdict  # the slot came back


def test_a_connect_that_returns_after_the_deadline_is_closed_and_used_for_nothing() -> None:
    subject = subject_of()
    world = FakeWorld(subject)
    world.connect_delay_s = 0.3
    provider = BoundedReferenceProvider(world, BUDGET, receipt_version=True)
    assert provider.verdict(subject) == unavailable(subject)
    assert wait_until(lambda: world.exits == 1)  # the late connection was released
    assert world.executes == 0  # and nothing was read through it
    assert wait_until(lambda: provider.stats.in_flight == 0)


def test_the_deadline_wins_over_a_verdict_that_finishes_while_the_cleanup_waits() -> None:
    subject = subject_of()
    world = FakeWorld(subject, "slow")
    world.slow_s = 0.15  # past the 100 ms deadline, inside the 100 ms cleanup window
    provider = BoundedReferenceProvider(world, BUDGET, receipt_version=True)
    assert provider.verdict(subject) == unavailable(subject)
    assert provider.stats.deadline_exceeded == 1


def test_close_cancels_a_running_verdict_and_refuses_new_ones() -> None:
    subject = subject_of()
    world = FakeWorld(subject, "hang-cancellable")
    budget = ReaderBudget(**_budget_values(deadline_ms=5000))
    provider = BoundedReferenceProvider(world, budget, receipt_version=True)
    box: list[object] = []
    thread = threading.Thread(target=lambda: box.append(provider.verdict(subject)))
    started = time.monotonic()
    thread.start()
    assert wait_until(lambda: world.executes == 1)
    provider.close()
    thread.join(2)
    assert not thread.is_alive() and time.monotonic() - started < 1.0  # far below the 5 s deadline
    assert box == [unavailable(subject)]
    assert provider.verdict(subject) == unavailable(subject) and world.calls == 1
    assert provider.stats.rejected_over_cap == 1


def _budget_values(**changes: int) -> dict[str, int]:
    values = {
        "pool_acquire_ms": 10,
        "connect_ms": 10,
        "statement_ms": 30,
        "cleanup_ms": 100,
        "ipc_overhead_ms": 10,
        "deadline_ms": 100,
        "max_in_flight": 1,
        "max_body_bytes": 512,
    }
    values.update(changes)
    return values


def test_nothing_of_a_database_error_is_kept_returned_or_logged(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    subject = subject_of()
    provider = BoundedReferenceProvider(FakeWorld(subject, "error"), BUDGET, receipt_version=True)
    result = provider.verdict(subject)
    assert result == unavailable(subject)
    rendered = f"{result!r}{result}{provider!r}{caplog.text}"
    assert "seed_value" not in rendered and DIGEST not in rendered and not caplog.records
    with pytest.raises(TypeError):
        pickle.dumps(provider)


def test_the_provider_takes_a_callable_a_budget_and_a_real_bool_only() -> None:
    subject = subject_of()
    with pytest.raises(TypeError, match="connect is a callable"):
        BoundedReferenceProvider(None, BUDGET, receipt_version=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="budget is a ReaderBudget"):
        BoundedReferenceProvider(FakeWorld(subject), {"deadline_ms": 1}, receipt_version=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        BoundedReferenceProvider(FakeWorld(subject), BUDGET, receipt_version=1)  # type: ignore[arg-type]


# --- F-1: the construction contract of the source and both providers; every refusal happens before any acquisition -----------------


def _unbounded(connect, **keywords) -> ProtectedReferenceProvider:
    return ProtectedReferenceProvider(connect, **keywords)


def _bounded(connect, **keywords) -> BoundedReferenceProvider:
    return BoundedReferenceProvider(connect, BUDGET, **keywords)


def _source(connect, **keywords) -> PostgresEvidenceSource:
    return PostgresEvidenceSource(connect, **keywords)


class CountingFactory:
    """A connection factory that must never be called while a provider is being constructed."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self):
        self.calls += 1
        raise AssertionError("no connection may be acquired")


MALFORMED = [0, 1, None, "True", "", 1.0, object()]
MALFORMED_IDS = ["zero", "one", "none", "text", "empty-text", "float", "object"]
both_providers = pytest.mark.parametrize("build", [_unbounded, _bounded], ids=["unbounded", "bounded"])
every_constructor = pytest.mark.parametrize(
    "build", [_unbounded, _bounded, _source], ids=["unbounded", "bounded", "source"]
)


@pytest.mark.parametrize(
    "provider_type", [ProtectedReferenceProvider, BoundedReferenceProvider, PostgresEvidenceSource]
)
def test_f1_receipt_version_is_keyword_only_without_a_default_and_the_test_flag_defaults_to_false(
    provider_type,
) -> None:
    parameters = inspect.signature(provider_type).parameters
    required, flag = parameters["receipt_version"], parameters["allow_single_version_for_tests"]
    assert required.kind is inspect.Parameter.KEYWORD_ONLY and required.default is inspect.Parameter.empty
    assert flag.kind is inspect.Parameter.KEYWORD_ONLY and flag.default is False


@every_constructor
@pytest.mark.parametrize(
    "keywords",
    [{}, {"allow_single_version_for_tests": True}, {"allow_single_version_for_tests": False}],
    ids=["nothing", "flag-true", "flag-false"],
)
def test_f1_a_missing_receipt_version_is_refused_before_any_acquisition(build, keywords) -> None:
    connect = CountingFactory()
    with pytest.raises(TypeError, match="receipt_version"):
        build(connect, **keywords)
    assert connect.calls == 0


@every_constructor
@pytest.mark.parametrize("keywords", [{}, {"allow_single_version_for_tests": False}], ids=["no-flag", "flag-false"])
def test_f1_a_single_version_without_the_test_only_flag_is_refused_before_any_acquisition(build, keywords) -> None:
    connect = CountingFactory()
    with pytest.raises(ValueError, match="allow_single_version_for_tests"):
        build(connect, receipt_version=False, **keywords)
    assert connect.calls == 0


@every_constructor
@pytest.mark.parametrize("wrong", MALFORMED, ids=MALFORMED_IDS)
def test_f1_a_malformed_receipt_version_is_refused_before_any_acquisition(build, wrong) -> None:
    connect = CountingFactory()
    for flag in (False, True):
        with pytest.raises(TypeError, match="receipt_version is a bool"):
            build(connect, receipt_version=wrong, allow_single_version_for_tests=flag)
    assert connect.calls == 0


@every_constructor
@pytest.mark.parametrize("wrong", MALFORMED, ids=MALFORMED_IDS)
def test_f1_a_malformed_test_only_flag_is_refused_before_any_acquisition(build, wrong) -> None:
    connect = CountingFactory()
    for receipt_version in (False, True):  # also when the pair is asked for and the flag would not matter
        with pytest.raises(TypeError, match="allow_single_version_for_tests is a bool"):
            build(connect, receipt_version=receipt_version, allow_single_version_for_tests=wrong)
    assert connect.calls == 0


@both_providers
def test_f1_the_pair_needs_no_flag_and_the_authorized_single_version_never_equals_it(build) -> None:
    subject = subject_of()
    world = FakeWorld(subject)
    reference, receipt = world.row[14:16]
    pair = build(world, receipt_version=True).verdict(subject)
    single = build(world, **SINGLE_VERSION).verdict(subject)
    assert type(pair) is ProtectedVerdict and pair.evidence == EvidenceVersion(reference, receipt)
    assert type(single) is ProtectedVerdict and single.evidence == EvidenceVersion(reference)
    assert single.evidence != pair.evidence
    # the flag only permits the single-version form, it never selects it
    flagged = build(world, receipt_version=True, allow_single_version_for_tests=True).verdict(subject)
    assert type(flagged) is ProtectedVerdict and flagged.evidence == pair.evidence
