"""B-SETTLE pure policy (BSET-P-01 to BSET-P-09). No database, no clock, no network.

Rows marked Q1 encode the proposed reading that a decision for a disputable Job waits for its window; they change with
the answer to open question Q1 of ``TV2_B_SETTLE_PREPARATION.md``.
"""

import ast
import dataclasses
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from gpu_marketplace.settlement import policy as module
from gpu_marketplace.settlement.policy import (
    DISPUTE_WINDOW,
    Category,
    Decided,
    Decision,
    DisputeState,
    Hold,
    HoldReason,
    JobEnd,
    SettlementFacts,
    SettlementInputError,
    anchor_obligation_required,
    decide_settlement,
    filing_window_open,
)

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
AFTER_WINDOW = T0 + DISPUTE_WINDOW + timedelta(seconds=1)
INITIAL = {
    JobEnd.COMPLETED: Category.SUCCESS,
    JobEnd.FAILED_WORKER_FAULT: Category.WORKER_FAULT,
    JobEnd.FAILED_JOB_FAULT: Category.NONE,
}


def facts(end, *, dispute=DisputeState.NONE, category="initial", terminal_at=T0, now=AFTER_WINDOW):
    if end is JobEnd.NO_JOB_ABORT:
        terminal_at = None
    if category == "initial":
        category = INITIAL.get(end)
    return SettlementFacts(end, category, dispute, terminal_at, now)


def test_bset_p_01_window_is_half_open_168_hours():
    assert DISPUTE_WINDOW == timedelta(hours=168)
    assert filing_window_open(T0, T0) is True
    assert filing_window_open(T0, T0 + DISPUTE_WINDOW - timedelta(microseconds=1)) is True
    assert filing_window_open(T0, T0 + DISPUTE_WINDOW) is False
    assert filing_window_open(T0, T0 + DISPUTE_WINDOW + timedelta(microseconds=1)) is False


def test_bset_p_01_window_refuses_a_clock_before_the_terminal_instant_and_naive_values():
    with pytest.raises(SettlementInputError):
        filing_window_open(T0, T0 - timedelta(microseconds=1))
    with pytest.raises(SettlementInputError):
        filing_window_open(T0.replace(tzinfo=None), T0)
    with pytest.raises(SettlementInputError):
        filing_window_open(T0, T0.replace(tzinfo=None))


def test_bset_p_01_window_is_zone_independent():
    plus_seven = timezone(timedelta(hours=7))
    assert filing_window_open(T0, (T0 + DISPUTE_WINDOW).astimezone(plus_seven)) is False
    assert filing_window_open(T0.astimezone(plus_seven), T0 + DISPUTE_WINDOW - timedelta(seconds=1)) is True


@pytest.mark.parametrize(
    ("end", "decision"),
    [
        (JobEnd.COMPLETED, Decision.PAY),
        (JobEnd.FAILED_WORKER_FAULT, Decision.REFUND),
        (JobEnd.FAILED_JOB_FAULT, Decision.REFUND),
    ],
)
def test_bset_p_02_signed_outcome_after_a_closed_window_without_dispute(end, decision):
    assert decide_settlement(facts(end)) == Decided(decision)


@pytest.mark.parametrize("end", [JobEnd.FAILED_SYSTEM_FAULT, JobEnd.CANCELLED, JobEnd.NO_JOB_ABORT])
def test_bset_p_03_unsigned_ends_refund_in_full_at_once(end):
    # Not disputable: no signed result, no contribution. The Q1 wait does not apply, so even "now == terminal_at".
    now = T0 if end is not JobEnd.NO_JOB_ABORT else AFTER_WINDOW
    assert decide_settlement(facts(end, now=now)) == Decided(Decision.REFUND)


@pytest.mark.parametrize("end", [JobEnd.COMPLETED, JobEnd.FAILED_WORKER_FAULT, JobEnd.FAILED_JOB_FAULT])
def test_bset_p_04_open_dispute_always_holds(end):
    for now in (T0, AFTER_WINDOW):
        assert decide_settlement(facts(end, dispute=DisputeState.OPEN, now=now)) == Hold(HoldReason.DISPUTE_OPEN)


@pytest.mark.parametrize("end", [JobEnd.COMPLETED, JobEnd.FAILED_WORKER_FAULT, JobEnd.FAILED_JOB_FAULT])
def test_bset_p_05_q1_open_window_holds_a_signed_outcome_without_dispute(end):
    inside = T0 + DISPUTE_WINDOW - timedelta(microseconds=1)
    assert decide_settlement(facts(end, now=inside)) == Hold(HoldReason.DISPUTE_WINDOW_OPEN)
    assert isinstance(decide_settlement(facts(end, now=T0 + DISPUTE_WINDOW)), Decided)


def test_bset_p_06_rejected_dispute_keeps_the_signed_outcome():
    assert decide_settlement(facts(JobEnd.COMPLETED, dispute=DisputeState.REJECTED, now=T0)) == Decided(Decision.PAY)
    assert decide_settlement(facts(JobEnd.FAILED_WORKER_FAULT, dispute=DisputeState.REJECTED, now=T0)) == Decided(
        Decision.REFUND
    )


@pytest.mark.parametrize(
    ("end", "corrected", "decision"),
    [
        (JobEnd.COMPLETED, Category.WORKER_FAULT, Decision.REFUND),
        (JobEnd.COMPLETED, Category.NONE, Decision.REFUND),
        (JobEnd.COMPLETED, Category.SUCCESS, Decision.PAY),  # upheld on the digest, same category
        (JobEnd.FAILED_WORKER_FAULT, Category.SUCCESS, Decision.PAY),
        (JobEnd.FAILED_JOB_FAULT, Category.SUCCESS, Decision.PAY),
    ],
)
def test_bset_p_07_upheld_dispute_uses_the_effective_category(end, corrected, decision):
    verdict = decide_settlement(facts(end, dispute=DisputeState.UPHELD, category=corrected, now=T0))
    assert verdict == Decided(decision)


def test_bset_p_08_verdict_depends_on_the_facts_only():
    one = facts(JobEnd.COMPLETED)
    assert decide_settlement(one) == decide_settlement(dataclasses.replace(one))


@pytest.mark.parametrize(
    "bad",
    [
        # a signed end needs its effective category
        lambda: SettlementFacts(JobEnd.COMPLETED, None, DisputeState.NONE, T0, AFTER_WINDOW),
        # an unsigned end has none, and cannot have a Dispute
        lambda: SettlementFacts(JobEnd.CANCELLED, Category.SUCCESS, DisputeState.NONE, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.CANCELLED, None, DisputeState.OPEN, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.FAILED_SYSTEM_FAULT, None, DisputeState.REJECTED, T0, AFTER_WINDOW),
        # only an upheld Dispute may change the category (correction_version 0 means effective = initial)
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.WORKER_FAULT, DisputeState.NONE, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.NONE, DisputeState.REJECTED, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.NONE, DisputeState.OPEN, T0, AFTER_WINDOW),
        # a no-Job abort has no terminal instant; every other end has one
        lambda: SettlementFacts(JobEnd.NO_JOB_ABORT, None, DisputeState.NONE, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.CANCELLED, None, DisputeState.NONE, None, AFTER_WINDOW),
        # naive or earlier decision time
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.SUCCESS, DisputeState.NONE, T0, AFTER_WINDOW.replace(tzinfo=None)),
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.SUCCESS, DisputeState.NONE, T0, T0 - timedelta(seconds=1)),
        # strings are not enum members
        lambda: SettlementFacts("COMPLETED", Category.SUCCESS, DisputeState.NONE, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.COMPLETED, "SUCCESS", DisputeState.NONE, T0, AFTER_WINDOW),
        lambda: SettlementFacts(JobEnd.COMPLETED, Category.SUCCESS, "NONE", T0, AFTER_WINDOW),
    ],
)
def test_bset_p_09_inconsistent_facts_fail_closed(bad):
    with pytest.raises(SettlementInputError):
        bad()


def test_bset_p_09_decide_refuses_a_non_facts_argument():
    with pytest.raises(SettlementInputError):
        decide_settlement({"end": "COMPLETED"})


def test_bset_p_09_error_never_carries_a_value():
    with pytest.raises(SettlementInputError) as caught:
        SettlementFacts(JobEnd.CANCELLED, Category.SUCCESS, DisputeState.NONE, T0, AFTER_WINDOW)
    assert str(caught.value) == "effective_category"


def test_bset_p_10_decision_codes_match_the_contract():
    assert (int(Decision.PAY), int(Decision.REFUND)) == (1, 2)
    assert {member.value for member in Decision} == {1, 2}


@pytest.mark.parametrize(
    ("funded", "accepted", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_bset_p_11_anchor_obligation_needs_a_funded_job_and_an_accepted_signed_result(funded, accepted, expected):
    assert anchor_obligation_required(funded=funded, accepted_signed_result=accepted) is expected


@pytest.mark.parametrize("value", [1, 0, None, "true"])
def test_bset_p_11_anchor_flags_must_be_bool(value):
    with pytest.raises(SettlementInputError):
        anchor_obligation_required(funded=value, accepted_signed_result=True)
    with pytest.raises(SettlementInputError):
        anchor_obligation_required(funded=True, accepted_signed_result=value)


def test_bset_p_12_module_is_pure():
    """No persistence, network, clock or environment access: only the standard library."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "dataclasses", "datetime", "enum"}
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not calls & {"now", "utcnow", "today", "getenv", "urandom"}
