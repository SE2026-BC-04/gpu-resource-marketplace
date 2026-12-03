"""P2D-20: classify the one-statement durable allocation graph."""

from types import SimpleNamespace
from uuid import UUID

import pytest

from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationNotCommitted,
    AllocationUnknown,
    PostgresAllocationReconciliation,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable


EXPECTED = tuple(UUID(int=value) for value in range(1, 5))


def graph(**changes: object) -> SimpleNamespace:
    values = {
        "job_id": EXPECTED[1],
        "job_listing_id": EXPECTED[0],
        "job_status": "RUNNING",
        "attempt_id": EXPECTED[2],
        "attempt_job_id": EXPECTED[1],
        "allocation_job_id": EXPECTED[1],
        "allocation_listing_id": EXPECTED[0],
        "allocation_state": "ACTIVE",
        "event_id": EXPECTED[3],
        "event_attempt_id": EXPECTED[2],
    }
    values.update(changes)
    return SimpleNamespace(**values)


class ReadUnit:
    def __init__(self, row: SimpleNamespace | None) -> None:
        self.row = row
        self.reads = 0
        self.statements: list[str] = []

    def read(self, work):  # type: ignore[no-untyped-def]
        self.reads += 1
        return work(self)

    def execute(self, statement, parameters):  # type: ignore[no-untyped-def]
        self.statements.append(str(statement))
        assert parameters == {"job_id": EXPECTED[1]}
        return SimpleNamespace(one_or_none=lambda: self.row)


@pytest.mark.parametrize(
    "job_status,allocation_state",
    [("RUNNING", "ACTIVE"), ("COMPLETED", "RELEASED"), ("FAILED", "RELEASED")],
)
def test_complete_graph_is_committed_even_after_release(job_status: str, allocation_state: str) -> None:
    unit = ReadUnit(graph(job_status=job_status, allocation_state=allocation_state))

    outcome = PostgresAllocationReconciliation(unit).reconcile_allocation(expected=EXPECTED)

    assert outcome == AllocationCommitted(
        EXPECTED[1], EXPECTED[2], EXPECTED[3], job_status, allocation_state
    )
    assert unit.reads == 1
    assert len(unit.statements) == 1
    statement = unit.statements[0].upper()
    assert "LEFT JOIN EXECUTION_ATTEMPTS" in statement
    assert "LEFT JOIN ALLOCATIONS" in statement
    assert "LEFT JOIN EXECUTION_OUTBOX" in statement
    assert "FOR UPDATE" not in statement and "SKIP LOCKED" not in statement
    assert "UPDATE " not in statement and "DELETE " not in statement


def test_absent_graph_is_not_committed_only_while_job_is_queued() -> None:
    absent = dict(
        attempt_id=None,
        attempt_job_id=None,
        allocation_job_id=None,
        allocation_listing_id=None,
        allocation_state=None,
        event_id=None,
        event_attempt_id=None,
    )
    assert PostgresAllocationReconciliation(ReadUnit(graph(job_status="QUEUED", **absent))).reconcile_allocation(
        expected=EXPECTED
    ) == AllocationNotCommitted()
    assert PostgresAllocationReconciliation(ReadUnit(graph(job_status="RUNNING", **absent))).reconcile_allocation(
        expected=EXPECTED
    ) == AllocationUnknown()


@pytest.mark.parametrize(
    "changes",
    [
        {"attempt_id": None, "attempt_job_id": None},
        {"allocation_job_id": None, "allocation_listing_id": None, "allocation_state": None},
        {"event_id": None, "event_attempt_id": None},
        {"attempt_id": UUID(int=9)},
        {"event_id": UUID(int=9)},
        {"allocation_listing_id": UUID(int=9)},
        {"event_attempt_id": UUID(int=9)},
        {"job_status": "QUEUED"},
        {"job_status": "COMPLETED", "allocation_state": "ACTIVE"},
        {"job_status": "RUNNING", "allocation_state": "RELEASED"},
        {"job_status": "CANCELLED"},
    ],
)
def test_partial_mismatched_or_contradictory_graph_fails_closed(changes: dict[str, object]) -> None:
    assert PostgresAllocationReconciliation(ReadUnit(graph(**changes))).reconcile_allocation(
        expected=EXPECTED
    ) == AllocationUnknown()


def test_missing_job_is_unknown_and_bad_expected_ids_fail_before_read() -> None:
    unit = ReadUnit(None)
    assert PostgresAllocationReconciliation(unit).reconcile_allocation(expected=EXPECTED) == AllocationUnknown()
    assert unit.reads == 1
    for bad in ((), EXPECTED[:3], (EXPECTED[0], EXPECTED[1], EXPECTED[2], "4")):
        with pytest.raises(ValueError):
            PostgresAllocationReconciliation(unit).reconcile_allocation(expected=bad)  # type: ignore[arg-type]
    assert unit.reads == 1


def test_read_failure_is_sanitized_and_has_no_retry() -> None:
    class FailingRead(ReadUnit):
        def execute(self, statement, parameters):  # type: ignore[no-untyped-def]
            raise DependencyUnavailable()

    unit = FailingRead(graph())
    with pytest.raises(DependencyUnavailable) as caught:
        PostgresAllocationReconciliation(unit).reconcile_allocation(expected=EXPECTED)
    assert "database" in str(caught.value)
    assert unit.reads == 1
