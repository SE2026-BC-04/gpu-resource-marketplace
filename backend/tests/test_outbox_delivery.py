"""Database-free contract tests for the Outbox delivery adapter (TV2-P2B-11)."""

from __future__ import annotations

import asyncio
import inspect
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.outbox_executor import OutboxExecutorAdapter
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    ClaimCleanupFault,
    ClaimCommitUnknown,
    ClaimSkipped,
    ClaimSkipReason,
    CommitOutcomeUnknown,
    DueEvent,
    Exhausted,
    FencedClaim,
    FixedTestClock,
    IntendedWrite,
    OutboxDelivery,
    RetryAfter,
    SettlementRequest,
    SettlementRolledBack,
    reported_settlement_operation,
    settlement_operation,
)
from gpu_marketplace.repositories.unit_of_work import (
    Cleanup,
    CommitRolledBack,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
)

_CLAIM = FencedClaim(
    event_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
    attempt_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
    owner="manager-a",
    lease_version=1,
    delivery_attempts=0,
    lease_until=datetime(2026, 11, 27, 10, 0, 30, tzinfo=UTC),
    claimed_at=datetime(2026, 11, 27, 10, 0, 0, tzinfo=UTC),
    hard_deadline_at=datetime(2026, 11, 27, 10, 3, 0, tzinfo=UTC),
    payload_json='{"gpu_count": 1, "simulation_input": {"workload_profile": "demo-v1"}}',
)


_CANDIDATE = DueEvent(
    _CLAIM.event_id,
    _CLAIM.attempt_id,
    uuid.UUID("33333333-3333-4333-8333-333333333333"),
    uuid.UUID("44444444-4444-4444-8444-444444444444"),
    datetime(2026, 11, 27, 10, 0, 0, tzinfo=UTC),
)
_SUPPRESSED = ClaimSkipped(ClaimSkipReason.SUPPRESSED)


class _Unit:
    """Stands in for the unit of work: answers every write with one fixed result."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls = 0
        self.reports: list[Any] = []

    def write(self, work: Callable[[Any], Any], *, report: Any = None) -> Any:
        self.calls += 1
        self.reports.append(report)
        return self.result


def _delivery(unit: Any, **overrides: Any) -> OutboxDelivery:
    options: dict[str, Any] = {
        "owner": "manager-a",
        "lease": timedelta(seconds=30),
        "scan_limit": 3,
    }
    options.update(overrides)
    return OutboxDelivery(unit, **options)


def test_owner_lease_and_scan_bound_have_no_defaults() -> None:
    parameters = inspect.signature(OutboxDelivery).parameters

    for name in ("owner", "lease", "scan_limit"):
        assert parameters[name].default is inspect.Parameter.empty
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["test_clock"].default is None
    assert "clock_sql" not in parameters


@pytest.mark.parametrize(
    "clock", ["clock_timestamp()", datetime(2026, 11, 27, tzinfo=UTC)], ids=["sql", "bare-instant"]
)
def test_configuration_text_cannot_become_the_clock(clock: Any) -> None:
    with pytest.raises(ValueError):
        _delivery(_Unit(None), test_clock=clock)


@pytest.mark.parametrize("instant", [datetime(2026, 11, 27), "2026-11-27T00:00:00Z"])
def test_the_test_clock_takes_only_an_aware_instant(instant: Any) -> None:
    with pytest.raises(ValueError):
        FixedTestClock(instant)


@pytest.mark.parametrize(
    "overrides",
    [
        {"owner": ""},
        {"owner": "   "},
        {"owner": "m" * 129},
        {"owner": 7},
        {"lease": timedelta(0)},
        {"lease": timedelta(seconds=-1)},
        {"lease": 30},
        {"scan_limit": 0},
        {"scan_limit": True},
        {"scan_limit": 1.5},
    ],
)
def test_invalid_parameters_are_refused(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _delivery(_Unit(None), **overrides)


def test_an_owner_of_128_characters_fits_the_column() -> None:
    _delivery(_Unit(None), owner="m" * 128)


@pytest.mark.parametrize("delay", [timedelta(0), timedelta(seconds=-2), 2])
def test_a_retry_needs_a_positive_delay(delay: Any) -> None:
    with pytest.raises(ValueError):
        RetryAfter(delay)


def test_the_claim_hands_out_a_fresh_payload_and_never_prints_it() -> None:
    first = _CLAIM.payload()
    first["simulation_input"]["workload_profile"] = "changed"

    assert _CLAIM.payload()["simulation_input"] == {"workload_profile": "demo-v1"}
    assert "demo-v1" not in repr(_CLAIM)
    assert _CLAIM.cleanup is Cleanup.CLEAN


def test_an_unknown_claim_commit_raises_and_returns_no_handle() -> None:
    unit = _Unit(CommitUnknown("08006", _CLAIM, Cleanup.INVALIDATED))

    with pytest.raises(ClaimCommitUnknown) as caught:
        _delivery(unit).claim_candidate(_CANDIDATE)

    assert caught.value.sqlstate == "08006"
    assert caught.value.uow_cleanup is Cleanup.INVALIDATED
    assert "demo-v1" not in f"{caught.value!r} {caught.value}"
    assert unit.calls == 1


def test_a_rolled_back_claim_commit_is_a_dependency_failure() -> None:
    unit = _Unit(CommitRolledBack("40001", _CLAIM, Cleanup.CLEAN))

    with pytest.raises(DependencyUnavailable) as caught:
        _delivery(unit).claim_candidate(_CANDIDATE)

    assert caught.value.sqlstate == "40001"
    assert unit.calls == 1


_RECORDED_AT = datetime(2026, 11, 27, 10, 0, 5, tzinfo=UTC)
_DECISIONS = [Acknowledged(), RetryAfter(timedelta(seconds=2)), Exhausted()]


def _request(decision: Any) -> SettlementRequest:
    return SettlementRequest(_CLAIM.event_id, _CLAIM.attempt_id, "manager-a", 1, decision)


@pytest.mark.parametrize("decision", _DECISIONS)
def test_settlement_commit_faults_keep_the_whole_identity_and_are_never_retried(
    decision: Any,
) -> None:
    intended = IntendedWrite("PENDING", _RECORDED_AT, _RECORDED_AT + timedelta(seconds=2))
    unknown = _Unit(CommitUnknown("40003", intended, Cleanup.UNRESOLVED))
    rolled_back = _Unit(CommitRolledBack("40P01", intended, Cleanup.CLEAN))

    assert _delivery(unknown).settle(_CLAIM, decision) == CommitOutcomeUnknown(
        _request(decision), intended, "40003", Cleanup.UNRESOLVED
    )
    assert _delivery(rolled_back).settle(_CLAIM, decision) == SettlementRolledBack(
        _request(decision), intended, "40P01", Cleanup.CLEAN
    )
    assert (unknown.calls, rolled_back.calls) == (1, 1)


def test_an_unknown_decision_is_refused_before_any_unit_of_work() -> None:
    unit = _Unit(None)

    with pytest.raises(TypeError):
        _delivery(unit).settle(_CLAIM, "ACK")  # type: ignore[arg-type]

    assert unit.calls == 0


def test_a_suppression_only_claim_does_not_swallow_an_unclean_release() -> None:
    clean = _delivery(_Unit(Committed(_SUPPRESSED))).claim_candidate(_CANDIDATE)
    assert clean == _SUPPRESSED

    with pytest.raises(ClaimCleanupFault) as caught:
        _delivery(_Unit(Committed(_SUPPRESSED, Cleanup.UNRESOLVED))).claim_candidate(_CANDIDATE)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED


# -- the settlement port returns None; the typed outcome has one explicit consumer ------


class _BlockingUnit(_Unit):
    def __init__(self, result: Any) -> None:
        super().__init__(result)
        self.entered = threading.Event()
        self.release = threading.Event()

    def write(self, work: Callable[[Any], Any], *, report: Any = None) -> Any:
        self.entered.set()
        assert self.release.wait(20), "barrier timeout"
        return super().write(work, report=report)


_FAULTS = [
    CommitUnknown("40003", IntendedWrite("ACKED", _RECORDED_AT, None), Cleanup.CLEAN),
    CommitRolledBack("40001", IntendedWrite("ACKED", _RECORDED_AT, None), Cleanup.CLEAN),
]


@pytest.mark.parametrize("late", [False, True], ids=["awaited", "waiter-cancelled"])
@pytest.mark.parametrize("fault", _FAULTS, ids=["unknown", "rolled-back"])
def test_the_typed_outcome_reaches_its_consumer_exactly_once(fault: Any, late: bool) -> None:
    unit = _BlockingUnit(fault)
    consumed: list[Any] = []
    operation = settlement_operation(
        _delivery(unit), decide=lambda _claim, _status: Acknowledged(), consume=consumed.append
    )

    async def run() -> None:
        executor = BoundedExecutor(max_workers=1, max_pending=0)
        try:
            settle = OutboxExecutorAdapter(
                executor, isolated_test_only=True
            ).wrap_settlement(operation)
            waiter = asyncio.ensure_future(settle(_CLAIM, 202))
            assert await asyncio.to_thread(unit.entered.wait, 20)
            if late:
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                assert consumed == []
            unit.release.set()
            if not late:
                assert await waiter is None
        finally:
            unit.release.set()
            await executor.shutdown()

    asyncio.run(run())

    expected = CommitOutcomeUnknown if isinstance(fault, CommitUnknown) else SettlementRolledBack
    assert [type(outcome) for outcome in consumed] == [expected]
    assert consumed[0].request == _request(Acknowledged())
    assert unit.calls == 1


def test_a_consumer_failure_keeps_the_outcome_and_does_not_settle_again() -> None:
    unit = _Unit(_FAULTS[0])

    def refuse(_outcome: Any) -> None:
        raise RuntimeError("consumer unavailable")

    operation = settlement_operation(
        _delivery(unit), decide=lambda _claim, _status: Acknowledged(), consume=refuse
    )

    with pytest.raises(RuntimeError) as caught:
        operation(_CLAIM, 202)

    assert isinstance(caught.value.outbox_outcome, CommitOutcomeUnknown)  # type: ignore[attr-defined]
    assert unit.calls == 1


@pytest.mark.parametrize("missing", ["decide", "consume"])
def test_the_settlement_operation_requires_both_owners(missing: str) -> None:
    parts: dict[str, Any] = {"decide": lambda *_: Acknowledged(), "consume": lambda _: None}
    parts[missing] = None

    with pytest.raises(TypeError):
        settlement_operation(_delivery(_Unit(None)), **parts)


# -- the cleanup report sink is only ever handed to the unit of work -----------------------


def test_the_claim_takes_the_sink_as_the_argument_submit_db_supplies() -> None:
    parameters = list(inspect.signature(OutboxDelivery.claim_candidate).parameters.values())

    assert [p.name for p in parameters] == ["self", "candidate", "report"]
    assert parameters[2].default is None


def test_claim_and_settlement_hand_the_sink_to_the_unit_of_work() -> None:
    def sink(_report: Any) -> None:
        raise AssertionError("only the unit of work may call the sink")

    settling = _Unit(_FAULTS[0])
    delivery = _delivery(settling)
    delivery.settle(_CLAIM, Acknowledged(), report=sink)
    reported_settlement_operation(
        delivery, decide=lambda *_: Acknowledged(), consume=lambda _: None
    )(sink, _CLAIM, 202)
    delivery.settle(_CLAIM, Acknowledged())

    assert settling.reports == [sink, sink, None]


class _PublishingUnit(_Unit):
    """Publishes one report from inside the write, as the unit of work does after cleanup."""

    def write(self, work: Callable[[Any], Any], *, report: Any = None) -> Any:
        try:
            report("published")
        except RuntimeError:  # the shared unit of work only logs a refusing sink
            pass
        return super().write(work, report=report)


def test_the_claim_forwards_the_report_to_its_sink() -> None:
    received: list[Any] = []
    unit = _PublishingUnit(Committed(_SUPPRESSED))

    assert _delivery(unit).claim_candidate(_CANDIDATE, received.append) == _SUPPRESSED
    assert received == ["published"] and unit.calls == 1


def test_a_claim_whose_sink_refuses_the_report_answers_with_a_fault() -> None:
    def refuse(_report: Any) -> None:
        raise RuntimeError("sink unavailable")

    unit = _PublishingUnit(Committed(_SUPPRESSED))
    with pytest.raises(ClaimCleanupFault):
        _delivery(unit).claim_candidate(_CANDIDATE, refuse)

    assert unit.calls == 1


@pytest.mark.parametrize("missing", ["decide", "consume"])
def test_the_reported_settlement_operation_requires_both_owners(missing: str) -> None:
    parts: dict[str, Any] = {"decide": lambda *_: Acknowledged(), "consume": lambda _: None}
    parts[missing] = None

    with pytest.raises(TypeError):
        reported_settlement_operation(_delivery(_Unit(None)), **parts)
