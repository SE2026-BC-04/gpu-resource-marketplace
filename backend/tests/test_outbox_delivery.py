"""Database-free contract tests for the Outbox delivery adapter (TV2-P2B-11)."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    ClaimCommitUnknown,
    CommitOutcomeUnknown,
    Exhausted,
    FencedClaim,
    OutboxDelivery,
    RetryAfter,
    SettlementRolledBack,
)
from gpu_marketplace.repositories.unit_of_work import (
    Cleanup,
    CommitRolledBack,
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
    payload_json='{"gpu_count": 1, "simulation_input": {"workload_profile": "demo-v1"}}',
)


class _Unit:
    """Stands in for the unit of work: answers every write with one fixed result."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.calls = 0

    def write(self, work: Callable[[Any], Any]) -> Any:
        self.calls += 1
        return self.result


def _delivery(unit: Any, **overrides: Any) -> OutboxDelivery:
    options: dict[str, Any] = {"owner": "manager-a", "lease": timedelta(seconds=30), "scan_limit": 3}
    options.update(overrides)
    return OutboxDelivery(unit, **options)


def test_owner_lease_and_scan_bound_have_no_defaults() -> None:
    parameters = inspect.signature(OutboxDelivery).parameters

    for name in ("owner", "lease", "scan_limit"):
        assert parameters[name].default is inspect.Parameter.empty
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["clock_sql"].default == "clock_timestamp()"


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
        _delivery(unit).claim_one()

    assert caught.value.sqlstate == "08006"
    assert caught.value.uow_cleanup is Cleanup.INVALIDATED
    assert "demo-v1" not in f"{caught.value!r} {caught.value}"
    assert unit.calls == 1


def test_a_rolled_back_claim_commit_is_a_dependency_failure() -> None:
    unit = _Unit(CommitRolledBack("40001", _CLAIM, Cleanup.CLEAN))

    with pytest.raises(DependencyUnavailable) as caught:
        _delivery(unit).claim_one()

    assert caught.value.sqlstate == "40001"
    assert unit.calls == 1


@pytest.mark.parametrize("decision", [Acknowledged(), RetryAfter(timedelta(seconds=2)), Exhausted()])
def test_settlement_commit_faults_are_returned_and_never_retried(decision: Any) -> None:
    unknown = _Unit(CommitUnknown("40003", None, Cleanup.CLEAN))
    rolled_back = _Unit(CommitRolledBack("40P01", None, Cleanup.CLEAN))

    assert _delivery(unknown).settle(_CLAIM, decision) == CommitOutcomeUnknown(
        _CLAIM.event_id, "40003", Cleanup.CLEAN
    )
    assert _delivery(rolled_back).settle(_CLAIM, decision) == SettlementRolledBack(
        _CLAIM.event_id, "40P01", Cleanup.CLEAN
    )
    assert (unknown.calls, rolled_back.calls) == (1, 1)


def test_an_unknown_decision_is_refused_before_any_unit_of_work() -> None:
    unit = _Unit(None)

    with pytest.raises(TypeError):
        _delivery(unit).settle(_CLAIM, "ACK")  # type: ignore[arg-type]

    assert unit.calls == 0
