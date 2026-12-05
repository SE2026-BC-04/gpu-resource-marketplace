"""Database-free contract tests for TV2-P2B-15: ``reconcile_settlement`` decision table.

Covers the pure part of ``P2B_UOW_INTERFACES.md`` ``B-IF-07A`` section 4 (``P2B-DRT-50``): the four
exhaustive, mutually exclusive graph classes, the expected Inbox row classes and the per-kind answer.
Native-role proofs are in ``test_deadline_fallback_postgres.py``.
"""

from __future__ import annotations

import itertools
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import Mock

import pytest
from gpu_marketplace.jobs import reputation_policy
from gpu_marketplace.repositories import deadline_fallback, finalization_contract
from gpu_marketplace.repositories.deadline_fallback import (
    DEFINITIVE_REJECTION_CODES,
    CommitOutcomeUnknown,
    ExpectedRow,
    FallbackExpectation,
    FinalizeExpectation,
    GraphClass,
    InboxRowFacts,
    NotSettled,
    PendingCursor,
    PostgresDeadlineSettlement,
    RejectExpectation,
    Settled,
    SettledOther,
    SettlementInvariantBroken,
    SettlementSnapshot,
    SettlementUnknown,
    classify_expected_row,
    classify_graph,
    reconcile_snapshot,
)
from gpu_marketplace.repositories.unit_of_work import Abandoned
from gpu_marketplace.result_verification.verifier_v1 import RejectionCodeV1

JOB = uuid.UUID("11111111-1111-4111-8111-111111111111")
ATTEMPT = uuid.UUID("22222222-2222-4222-8222-222222222222")
INBOX = uuid.UUID("33333333-3333-4333-8333-333333333333")
RESULT = uuid.UUID("44444444-4444-4444-8444-444444444444")
OTHER = uuid.UUID("55555555-5555-4555-8555-555555555555")
DEADLINE = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)

OPERATION = uuid.UUID(int=0x2B15)
FALLBACK = FallbackExpectation(JOB, ATTEMPT, OPERATION, 1)
FINALIZE = FinalizeExpectation(JOB, ATTEMPT, INBOX, RESULT, OPERATION, 1)
REJECT = RejectExpectation(JOB, ATTEMPT, INBOX, RESULT, "INVALID_SIGNATURE", OPERATION, 1)


def row(state: str, code: str | None = None, **overrides: Any) -> InboxRowFacts:
    facts = InboxRowFacts(
        result_id=RESULT, bound_job_id=JOB, bound_attempt_id=ATTEMPT, state=state, rejection_code=code
    )
    return replace(facts, **overrides)


def running(**overrides: Any) -> SettlementSnapshot:
    snapshot = SettlementSnapshot(
        job_status="RUNNING",
        job_failure_reason=None,
        requested_gpu_count=2,
        attempt_id=ATTEMPT,
        hard_deadline_at=DEADLINE,
        allocation_gpu_count=2,
        allocation_state="ACTIVE",
        signed_result_id=None,
        signed_outcome=None,
        signed_failure_reason=None,
        contribution_category=None,
        accepted_count=0,
        accepted_result_id=None,
        has_housekeeping_rejection=False,
        has_definitive_rejection=False,
        has_forbidden_row=False,
        first_pending_on_time=None,
        expected_row=None,
        signed_graph_matches=True,
    )
    return replace(snapshot, **overrides)


def finalized(
    outcome: str = "SUCCESS", reason: str | None = None, category: str = "SUCCESS", **overrides: Any
) -> SettlementSnapshot:
    return running(
        **{
            "job_status": "COMPLETED" if outcome == "SUCCESS" else "FAILED",
            "job_failure_reason": reason,
            "allocation_state": "RELEASED",
            "signed_result_id": RESULT,
            "signed_outcome": outcome,
            "signed_failure_reason": reason,
            "contribution_category": category,
            "accepted_count": 1,
            "accepted_result_id": RESULT,
            **overrides,
        }
    )


def fallen_back(**overrides: Any) -> SettlementSnapshot:
    return running(
        **{
            "job_status": "FAILED",
            "job_failure_reason": "SYSTEM_FAULT",
            "allocation_state": "RELEASED",
            **overrides,
        }
    )


@pytest.mark.parametrize(
    "name",
    [
        "DEFINITIVE_REJECTION_CODES",
        "AlreadyTerminalNoop",
        "CommitOutcomeUnknown",
        "FallbackExpectation",
        "FinalizeExpectation",
        "PendingCursor",
        "RejectExpectation",
        "SettlementExpectation",
        "SettlementInvariantBroken",
    ],
)
def test_shared_types_are_the_one_copy_of_the_neutral_contract(name: str) -> None:
    """``DEC-P2B-GATE-A-SCOPED-01`` IF-2: no second copy."""
    assert getattr(deadline_fallback, name) is getattr(finalization_contract, name)


@pytest.mark.parametrize(
    "name",
    [
        "ContinueCandidateScan",
        "FallbackOutcome",
        "FallbackRolledBack",
        "GraphClass",
        "NotSettled",
        "NotYetDue",
        "Reconciliation",
        "Settled",
        "SettledOther",
        "SettlementUnknown",
        "SystemFaultFinalized",
    ],
)
def test_externally_consumed_types_live_in_the_neutral_contract(name: str) -> None:
    """``DEC-P2B-GATE-B-DIRECTION-01`` IF-1."""
    assert getattr(finalization_contract, name) is getattr(deadline_fallback, name)


@pytest.mark.parametrize("name", ["ExpectedRow", "InboxRowFacts", "SettlementSnapshot"])
def test_port_private_helpers_stay_out_of_the_contract(name: str) -> None:
    assert not hasattr(finalization_contract, name)


def test_the_housekeeping_codes_are_the_one_copy_of_the_contract() -> None:
    assert deadline_fallback.HOUSEKEEPING_CODES is finalization_contract.HOUSEKEEPING_CODES
    assert not hasattr(deadline_fallback, "HOUSEKEEPING_REJECTION_CODES")


def test_a_finalized_graph_is_judged_by_the_canonical_mapping_only() -> None:
    """``DEC-P2B-BATCH-CLOSEOUT-02`` GA-7: TV5 owns the one mapping; no second classifier."""
    assert deadline_fallback.classify_verified_values is reputation_policy.classify_verified_values
    assert not hasattr(deadline_fallback, "_SETTLEMENTS")


def test_a_signed_graph_that_does_not_match_itself_is_invalid() -> None:
    """``DEC-P2B-BATCH-CLOSEOUT-02`` C2: identities and the accepted winner, not row existence."""
    assert classify_graph(finalized(signed_graph_matches=False), ATTEMPT) is GraphClass.INVALID


def test_reconciliation_refuses_a_housekeeping_batch_before_any_database_work() -> None:
    def never() -> Any:
        raise AssertionError("no unit of work may be opened")

    port = PostgresDeadlineSettlement(never, lock_timeout_ms=1, statement_timeout_ms=1, owner_instance=OPERATION)
    expected = finalization_contract.HousekeepingExpectation(JOB, (INBOX,), "ALREADY_TERMINAL")

    with pytest.raises(TypeError, match="not reconciled by this port"):
        port.reconcile_settlement(expected)


def test_rejection_code_sets_match_the_verifier_and_the_database_check() -> None:
    assert DEFINITIVE_REJECTION_CODES == {code.value for code in RejectionCodeV1}
    assert finalization_contract.HOUSEKEEPING_CODES == {"NOT_SELECTED", "ALREADY_TERMINAL"}


@pytest.mark.parametrize(
    "snapshot",
    [
        running(),
        running(has_definitive_rejection=True),
        running(first_pending_on_time=PendingCursor(DEADLINE - timedelta(seconds=1), INBOX)),
    ],
    ids=["no-receipt", "definitive-rejection", "pending"],
)
def test_a_running_job_with_an_active_allocation_is_g_running(snapshot: SettlementSnapshot) -> None:
    assert classify_graph(snapshot, ATTEMPT) is GraphClass.RUNNING


@pytest.mark.parametrize(
    ("outcome", "reason", "category"),
    [("SUCCESS", None, "SUCCESS"), ("FAILED", "WORKER_FAULT", "WORKER_FAULT"), ("FAILED", "JOB_FAULT", "NONE")],
)
def test_the_complete_finalization_graph_is_g_finalized(outcome: str, reason: str | None, category: str) -> None:
    assert classify_graph(finalized(outcome, reason, category), ATTEMPT) is GraphClass.FINALIZED


def test_the_complete_fallback_graph_is_g_fallback() -> None:
    assert classify_graph(fallen_back(), ATTEMPT) is GraphClass.FALLBACK


INVALID_GRAPHS = {
    "job-missing": running(job_status=None),
    "attempt-missing": running(attempt_id=None, hard_deadline_at=None),
    "other-attempt": running(attempt_id=OTHER),
    "queued": running(job_status="QUEUED"),
    "cancelled": running(job_status="CANCELLED", allocation_state="RELEASED"),
    "allocation-missing": running(allocation_state=None, allocation_gpu_count=None),
    "allocation-gpu-count": running(allocation_gpu_count=1),
    "running-released": running(allocation_state="RELEASED"),
    "running-accepted": running(accepted_count=1, accepted_result_id=RESULT),
    "running-signed": running(signed_result_id=RESULT, signed_outcome="SUCCESS"),
    "running-contribution": running(contribution_category="SUCCESS"),
    "running-housekeeping-rejection": running(has_housekeeping_rejection=True),
    "forbidden-row": running(has_forbidden_row=True),
    "two-accepted": finalized(accepted_count=2),
    "accepted-without-signed": finalized(signed_result_id=None, signed_outcome=None),
    "signed-without-accepted": finalized(accepted_count=0, accepted_result_id=None),
    "signed-other-result": finalized(signed_result_id=OTHER),
    "finalized-without-contribution": finalized(contribution_category=None),
    "finalized-wrong-category": finalized(category="WORKER_FAULT"),
    "finalized-wrong-status": finalized(job_status="FAILED", job_failure_reason="WORKER_FAULT"),
    "finalized-wrong-reason": finalized("FAILED", "WORKER_FAULT", "WORKER_FAULT", job_failure_reason="JOB_FAULT"),
    "finalized-still-active": finalized(allocation_state="ACTIVE"),
    "system-fault-with-signed": finalized("FAILED", "WORKER_FAULT", "WORKER_FAULT", job_failure_reason="SYSTEM_FAULT"),
    "fallback-with-contribution": fallen_back(contribution_category="NONE"),
    "fallback-with-accepted": fallen_back(accepted_count=1, accepted_result_id=RESULT),
    "fallback-still-active": fallen_back(allocation_state="ACTIVE"),
    "fallback-forbidden-row": fallen_back(has_forbidden_row=True),
    "failed-without-signed": fallen_back(job_failure_reason="WORKER_FAULT"),
}


@pytest.mark.parametrize("snapshot", INVALID_GRAPHS.values(), ids=INVALID_GRAPHS.keys())
def test_every_partial_or_contradictory_graph_is_g_invalid_and_fails_closed(snapshot: SettlementSnapshot) -> None:
    assert classify_graph(snapshot, ATTEMPT) is GraphClass.INVALID
    for expected in (FALLBACK, FINALIZE, REJECT):
        answer = reconcile_snapshot(replace(snapshot, expected_row=row("PENDING")), expected)
        assert answer == SettlementUnknown(GraphClass.INVALID)


@pytest.mark.parametrize(
    ("facts", "expected_class"),
    [
        (row("ACCEPTED"), ExpectedRow.WIN),
        (row("PENDING"), ExpectedRow.PENDING),
        (row("REJECTED", "INVALID_SIGNATURE"), ExpectedRow.DEFINITIVE),
        (row("REJECTED", "NOT_SELECTED"), ExpectedRow.HOUSEKEEPING),
        (row("REJECTED", "ALREADY_TERMINAL"), ExpectedRow.HOUSEKEEPING),
        (None, ExpectedRow.BAD),
        (row("PENDING", result_id=OTHER), ExpectedRow.BAD),
        (row("PENDING", result_id=None), ExpectedRow.BAD),
        (row("ACCEPTED", bound_job_id=OTHER), ExpectedRow.BAD),
        (row("ACCEPTED", bound_job_id=None, bound_attempt_id=None), ExpectedRow.BAD),
        (row("PENDING", bound_attempt_id=OTHER), ExpectedRow.BAD),
    ],
)
def test_the_expected_inbox_row_is_classified(facts: InboxRowFacts | None, expected_class: ExpectedRow) -> None:
    assert classify_expected_row(facts, FINALIZE) is expected_class


GRAPHS = {
    GraphClass.RUNNING: running(),
    GraphClass.FINALIZED: finalized(),
    GraphClass.FALLBACK: fallen_back(),
    GraphClass.INVALID: running(allocation_state="RELEASED"),
}
ROWS = {
    "E-WIN": row("ACCEPTED"),
    "E-PEND": row("PENDING"),
    "E-DEF-same": row("REJECTED", "INVALID_SIGNATURE"),
    "E-DEF-other": row("REJECTED", "UNKNOWN_KEY"),
    "E-HK": row("REJECTED", "NOT_SELECTED"),
    "E-BAD": None,
}
R, F, B = GraphClass.RUNNING, GraphClass.FINALIZED, GraphClass.FALLBACK
# Every (kind, graph, row) not listed here must answer SettlementUnknown.
FINALIZE_TABLE: dict[tuple[GraphClass, str], type] = {
    (F, "E-WIN"): Settled,
    (F, "E-PEND"): SettledOther,
    (F, "E-HK"): SettledOther,
    (B, "E-PEND"): SettledOther,
    (B, "E-HK"): SettledOther,
    (R, "E-PEND"): NotSettled,
}
REJECT_TABLE: dict[tuple[GraphClass, str], type] = {
    (R, "E-DEF-same"): Settled,
    (F, "E-DEF-same"): Settled,
    (B, "E-DEF-same"): Settled,
    (F, "E-PEND"): SettledOther,
    (F, "E-HK"): SettledOther,
    (B, "E-PEND"): SettledOther,
    (B, "E-HK"): SettledOther,
    (R, "E-PEND"): NotSettled,
}


@pytest.mark.parametrize(
    ("expected", "table"), [(FINALIZE, FINALIZE_TABLE), (REJECT, REJECT_TABLE)], ids=["FINALIZE", "REJECT"]
)
@pytest.mark.parametrize(("graph", "name"), list(itertools.product(GRAPHS, ROWS)))
def test_every_combination_with_an_inbox_row_has_exactly_one_answer(
    expected: Any, table: dict[tuple[GraphClass, str], type], graph: GraphClass, name: str
) -> None:
    snapshot = replace(GRAPHS[graph], expected_row=ROWS[name])

    answer = reconcile_snapshot(snapshot, expected)

    assert answer == table.get((graph, name), SettlementUnknown)(graph)


@pytest.mark.parametrize(
    ("graph", "answer"),
    [(R, NotSettled), (B, Settled), (F, SettledOther), (GraphClass.INVALID, SettlementUnknown)],
)
def test_fallback_is_answered_from_the_graph_alone(graph: GraphClass, answer: type) -> None:
    assert reconcile_snapshot(GRAPHS[graph], FALLBACK) == answer(graph)


def test_fallback_with_another_attempt_fails_closed() -> None:
    assert reconcile_snapshot(fallen_back(), FallbackExpectation(JOB, OTHER, OPERATION, 1)) == SettlementUnknown(GraphClass.INVALID)


@pytest.mark.parametrize("code", ["NOT_SELECTED", "ALREADY_TERMINAL", "INVALID_STRUCTURE", ""])
def test_a_reject_expectation_carries_only_a_definitive_code(code: str) -> None:
    with pytest.raises(ValueError):
        RejectExpectation(JOB, ATTEMPT, INBOX, RESULT, code, OPERATION, 1)


def test_the_pending_cursor_is_the_contract_pair() -> None:
    cursor = PendingCursor(DEADLINE, INBOX)

    received_at, inbox_id = cursor

    assert (received_at, inbox_id) == (DEADLINE, INBOX) and cursor == (DEADLINE, INBOX)


def test_a_fallback_expectation_has_no_inbox_or_result_identity() -> None:
    assert not hasattr(FALLBACK, "inbox_id") and not hasattr(FALLBACK, "result_id")


def test_typed_errors_carry_identity_only() -> None:
    unknown = CommitOutcomeUnknown(FALLBACK, "40003")
    broken = SettlementInvariantBroken(JOB, "GRAPH_INVALID")

    assert unknown.expected == FALLBACK and unknown.sqlstate == "40003"
    assert broken.job_id == JOB and broken.reason == "GRAPH_INVALID"
    assert str(JOB) not in str(unknown) + str(broken)


@pytest.mark.parametrize("missing", ["lock_timeout_ms", "statement_timeout_ms"])
def test_the_adapter_has_no_default_budget(missing: str) -> None:
    budgets = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 2_000}
    del budgets[missing]

    with pytest.raises(TypeError):
        PostgresDeadlineSettlement(lambda: None, owner_instance=OPERATION, **budgets)  # type: ignore[arg-type,return-value]


def test_deadline_fallback_forwards_the_operation_cleanup_sink() -> None:
    report = object()
    unit = Mock()
    unit.write.return_value = Abandoned("fallback-result")
    port = PostgresDeadlineSettlement(lambda: None, lock_timeout_ms=1, statement_timeout_ms=1, owner_instance=OPERATION)
    port._unit = unit
    intent = finalization_contract.FenceIntent(
        JOB, ATTEMPT, OPERATION, finalization_contract.SettlementKind.FALLBACK, None, None, None, 1
    )

    result = port.deadline_fallback(JOB, intent, report=report)

    assert result == "fallback-result"
    assert unit.write.call_args.kwargs["report"] is report


def test_settlement_reconciliation_forwards_the_operation_cleanup_sink() -> None:
    report = object()
    unit = Mock()
    unit.read.return_value = running()
    port = PostgresDeadlineSettlement(lambda: None, lock_timeout_ms=1, statement_timeout_ms=1, owner_instance=OPERATION)
    port._unit = unit

    result = port.reconcile_settlement(FALLBACK, report=report)

    assert type(result.answer) is NotSettled
    assert unit.read.call_args.kwargs["report"] is report
