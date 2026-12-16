"""B-SETTLE pure policy (BSET-P-01 to BSET-P-09). No database, no clock, no network.

Rows marked Q1 encode DEC-P3-BSETTLE-PREPARATION-01 Q1 (TV1): a decision for a signed, disputable outcome waits for the
exact cutoff unless a lawful, final Dispute resolution exists. Rows marked R290-01 pin 168 ELAPSED hours across
daylight-saving offset changes and repeated wall-clock times, using a small in-test zone so no tz database is needed.
"""

import ast
import dataclasses
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from uuid import UUID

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
    filing_cutoff,
    filing_window_open,
)

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
AFTER_WINDOW = T0 + DISPUTE_WINDOW + timedelta(seconds=1)
INITIAL = {
    JobEnd.COMPLETED: Category.SUCCESS,
    JobEnd.FAILED_WORKER_FAULT: Category.WORKER_FAULT,
    JobEnd.FAILED_JOB_FAULT: Category.NONE,
}


DISPUTE_ID = UUID(int=0xD15)
OTHER_DISPUTE_ID = UUID(int=0xBAD)


def facts(end, *, dispute=DisputeState.NONE, category="initial", terminal_at=T0, now=AFTER_WINDOW, **overrides):
    """A consistent fact set; ``category`` is the effective category, ``initial`` its default for the end."""
    if end is JobEnd.NO_JOB_ABORT:
        terminal_at = None
    initial = INITIAL.get(end)
    if category == "initial":
        category = initial
    values = {"dispute_id": None if dispute is DisputeState.NONE else DISPUTE_ID}
    if dispute is DisputeState.UPHELD:
        values.update(correction_version=1, corrected_by_dispute_id=DISPUTE_ID)
    values.update(overrides)
    return SettlementFacts(end, initial, category, dispute, terminal_at, now, **values)


class NewYork(tzinfo):
    """US Eastern for 2026 only: EST (-5h) except EDT (-4h) from 2026-03-08 03:00 until 2026-11-01 02:00 wall time.

    ``fold`` picks the first (EDT) or second (EST) pass of the repeated hour 01:00 to 02:00 on 2026-11-01. It is a
    stand-in so these tests need no tz database; it behaves like ``zoneinfo`` for these instants.
    """

    _SPRING = datetime(2026, 3, 8, 3, 0)
    _FALL_START = datetime(2026, 11, 1, 1, 0)
    _FALL_END = datetime(2026, 11, 1, 2, 0)

    def utcoffset(self, dt):
        wall = dt.replace(tzinfo=None)
        if self._SPRING <= wall < self._FALL_START:
            return timedelta(hours=-4)
        if self._FALL_START <= wall < self._FALL_END:
            return timedelta(hours=-4) if dt.fold == 0 else timedelta(hours=-5)
        return timedelta(hours=-5)

    def dst(self, dt):
        return timedelta(hours=1) if self.utcoffset(dt) == timedelta(hours=-4) else timedelta(0)

    def tzname(self, dt):
        return "EDT" if self.dst(dt) else "EST"


NY = NewYork()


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


def test_bset_p_01_r290_01_spring_forward_window_is_168_elapsed_hours_not_167():
    # 2026-03-04 12:00 EST is 17:00Z. 168 elapsed hours later is 2026-03-11 17:00Z = 13:00 EDT, not 12:00 EDT.
    start = datetime(2026, 3, 4, 12, 0, tzinfo=NY)
    assert filing_cutoff(start) == datetime(2026, 3, 11, 17, 0, tzinfo=UTC)
    wall_clock_week = datetime(2026, 3, 11, 12, 0, tzinfo=NY)  # 167 elapsed hours
    assert wall_clock_week.astimezone(UTC) == start.astimezone(UTC) + DISPUTE_WINDOW - timedelta(hours=1)
    assert filing_window_open(start, wall_clock_week) is True
    assert filing_window_open(start, datetime(2026, 3, 11, 12, 59, 59, 999999, tzinfo=NY)) is True
    assert filing_window_open(start, datetime(2026, 3, 11, 13, 0, tzinfo=NY)) is False


def test_bset_p_01_r290_01_fall_back_window_is_168_elapsed_hours_not_169():
    # 2026-10-28 12:00 EDT is 16:00Z. 168 elapsed hours later is 2026-11-04 16:00Z = 11:00 EST, not 12:00 EST.
    start = datetime(2026, 10, 28, 12, 0, tzinfo=NY)
    assert filing_cutoff(start) == datetime(2026, 11, 4, 16, 0, tzinfo=UTC)
    assert filing_window_open(start, datetime(2026, 11, 4, 10, 59, 59, tzinfo=NY)) is True
    assert filing_window_open(start, datetime(2026, 11, 4, 11, 0, tzinfo=NY)) is False
    assert filing_window_open(start, datetime(2026, 11, 4, 12, 0, tzinfo=NY)) is False  # 169 elapsed hours


def test_bset_p_01_r290_01_exact_cutoff_is_closed_across_an_offset_change():
    start = datetime(2026, 3, 4, 12, 0, tzinfo=NY)
    cutoff_in_utc = datetime(2026, 3, 11, 17, 0, tzinfo=UTC)
    assert filing_window_open(start, cutoff_in_utc - timedelta(microseconds=1)) is True
    assert filing_window_open(start, cutoff_in_utc) is False
    assert filing_window_open(start, cutoff_in_utc.astimezone(NY)) is False


def test_bset_p_01_r290_01_repeated_wall_time_is_resolved_by_fold_not_by_wall_clock():
    first = datetime(2026, 11, 1, 1, 30, tzinfo=NY)  # EDT, 05:30Z
    second = first.replace(fold=1)  # EST, 06:30Z, the same wall time one hour later
    assert first.astimezone(UTC) == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert second.astimezone(UTC) == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)
    # Python compares two aware values of ONE tzinfo by wall time alone, so these look equal. The policy must not.
    assert first == second
    assert filing_cutoff(first) == datetime(2026, 11, 8, 5, 30, tzinfo=UTC)
    assert filing_cutoff(second) == datetime(2026, 11, 8, 6, 30, tzinfo=UTC)
    # Same tzinfo, later wall time, but an EARLIER instant than the terminal time: a clock before the terminal instant.
    with pytest.raises(SettlementInputError):
        filing_window_open(second, datetime(2026, 11, 1, 1, 40, tzinfo=NY))
    with pytest.raises(SettlementInputError):
        facts(JobEnd.COMPLETED, terminal_at=second, now=datetime(2026, 11, 1, 1, 40, tzinfo=NY))


def test_bset_p_01_r290_01_facts_are_normalized_to_utc():
    local = facts(JobEnd.COMPLETED, terminal_at=T0.astimezone(NY), now=AFTER_WINDOW.astimezone(NY))
    assert local.terminal_at.utcoffset() == timedelta(0)
    assert local.decided_at.utcoffset() == timedelta(0)
    assert local.terminal_at == T0 and local.decided_at == AFTER_WINDOW
    assert decide_settlement(local) == decide_settlement(facts(JobEnd.COMPLETED))


def test_bset_p_01_r290_01_decision_at_a_spring_forward_cutoff_waits_exactly_168_elapsed_hours():
    start = datetime(2026, 3, 4, 12, 0, tzinfo=NY)
    inside = datetime(2026, 3, 11, 12, 30, tzinfo=NY)  # 167.5 elapsed hours
    at_cutoff = datetime(2026, 3, 11, 13, 0, tzinfo=NY)
    assert decide_settlement(facts(JobEnd.COMPLETED, terminal_at=start, now=inside)) == Hold(
        HoldReason.DISPUTE_WINDOW_OPEN
    )
    assert decide_settlement(facts(JobEnd.COMPLETED, terminal_at=start, now=at_cutoff)) == Decided(Decision.PAY)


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


def _raw(end, initial, effective, dispute, terminal_at=T0, now=AFTER_WINDOW, **extra):
    return lambda: SettlementFacts(end, initial, effective, dispute, terminal_at, now, **extra)


S, W, N = Category.SUCCESS, Category.WORKER_FAULT, Category.NONE
UPHELD_PROVENANCE = {"dispute_id": DISPUTE_ID, "correction_version": 1, "corrected_by_dispute_id": DISPUTE_ID}


@pytest.mark.parametrize(
    "bad",
    [
        # a signed end needs both categories, and the initial one must be the one its receipt implies
        _raw(JobEnd.COMPLETED, None, None, DisputeState.NONE),
        _raw(JobEnd.COMPLETED, S, None, DisputeState.NONE),
        _raw(JobEnd.COMPLETED, W, W, DisputeState.NONE),
        # an unsigned end has no category, no Dispute and no correction
        _raw(JobEnd.CANCELLED, S, S, DisputeState.NONE),
        _raw(JobEnd.CANCELLED, None, None, DisputeState.OPEN, dispute_id=DISPUTE_ID),
        _raw(JobEnd.FAILED_SYSTEM_FAULT, None, None, DisputeState.REJECTED, dispute_id=DISPUTE_ID),
        _raw(JobEnd.FAILED_SYSTEM_FAULT, None, None, DisputeState.NONE, correction_version=1),
        # without an upheld Dispute the effective category is the initial one (correction_version 0)
        _raw(JobEnd.COMPLETED, S, W, DisputeState.NONE),
        _raw(JobEnd.COMPLETED, S, N, DisputeState.REJECTED, dispute_id=DISPUTE_ID),
        _raw(JobEnd.COMPLETED, S, N, DisputeState.OPEN, dispute_id=DISPUTE_ID),
        # R290-04 correction provenance: an upheld Dispute needs version 1 by its own Dispute id
        _raw(JobEnd.COMPLETED, S, W, DisputeState.UPHELD, dispute_id=DISPUTE_ID),
        _raw(JobEnd.COMPLETED, S, W, DisputeState.UPHELD, dispute_id=DISPUTE_ID, correction_version=1),
        _raw(
            JobEnd.COMPLETED, S, W, DisputeState.UPHELD, dispute_id=DISPUTE_ID, correction_version=1,
            corrected_by_dispute_id=OTHER_DISPUTE_ID,
        ),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.UPHELD, dispute_id=DISPUTE_ID, correction_version=0,
             corrected_by_dispute_id=DISPUTE_ID),
        # a correction without an upheld Dispute, a bad version, a Dispute id that does not match the state
        _raw(JobEnd.COMPLETED, S, S, DisputeState.REJECTED, dispute_id=DISPUTE_ID, correction_version=1,
             corrected_by_dispute_id=DISPUTE_ID),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, corrected_by_dispute_id=DISPUTE_ID),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, correction_version=2),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, correction_version=True),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, dispute_id=DISPUTE_ID),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.OPEN),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.OPEN, dispute_id="not-a-uuid"),
        # a no-Job abort has no terminal instant; every other end has one
        _raw(JobEnd.NO_JOB_ABORT, None, None, DisputeState.NONE, terminal_at=T0),
        _raw(JobEnd.CANCELLED, None, None, DisputeState.NONE, terminal_at=None),
        # naive or earlier decision time
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, now=AFTER_WINDOW.replace(tzinfo=None)),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, now=T0 - timedelta(seconds=1)),
        _raw(JobEnd.COMPLETED, S, S, DisputeState.NONE, terminal_at=T0.replace(tzinfo=None)),
        # strings are not enum members
        _raw("COMPLETED", S, S, DisputeState.NONE),
        _raw(JobEnd.COMPLETED, "SUCCESS", S, DisputeState.NONE),
        _raw(JobEnd.COMPLETED, S, S, "NONE"),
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
        SettlementFacts(JobEnd.CANCELLED, S, S, DisputeState.NONE, T0, AFTER_WINDOW)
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
    assert imported <= {"__future__", "dataclasses", "datetime", "enum", "uuid"}
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not calls & {"now", "utcnow", "today", "getenv", "urandom"}


def test_bset_p_13_worker_security_hold_defers_a_new_pay_only():
    held = {"worker_held": True}
    assert decide_settlement(facts(JobEnd.COMPLETED, **held)) == Hold(HoldReason.WORKER_SECURITY_HOLD)
    assert decide_settlement(facts(JobEnd.FAILED_WORKER_FAULT, **held)) == Decided(Decision.REFUND)
    assert decide_settlement(facts(JobEnd.FAILED_SYSTEM_FAULT, **held)) == Decided(Decision.REFUND)
    assert decide_settlement(facts(JobEnd.NO_JOB_ABORT, **held)) == Decided(Decision.REFUND)
    # an upheld correction to a refund is not deferred; a correction to a pay is
    assert decide_settlement(
        facts(JobEnd.COMPLETED, dispute=DisputeState.UPHELD, category=Category.WORKER_FAULT, now=T0, **held)
    ) == Decided(Decision.REFUND)
    assert decide_settlement(
        facts(JobEnd.FAILED_JOB_FAULT, dispute=DisputeState.UPHELD, category=Category.SUCCESS, now=T0, **held)
    ) == Hold(HoldReason.WORKER_SECURITY_HOLD)
    # an OPEN Dispute and an open window report themselves first
    assert decide_settlement(facts(JobEnd.COMPLETED, dispute=DisputeState.OPEN, **held)) == Hold(
        HoldReason.DISPUTE_OPEN
    )
    assert decide_settlement(facts(JobEnd.COMPLETED, now=T0, **held)) == Hold(HoldReason.DISPUTE_WINDOW_OPEN)


def test_bset_p_13_worker_held_must_be_bool():
    for bad in (1, None, "true"):
        with pytest.raises(SettlementInputError):
            facts(JobEnd.COMPLETED, worker_held=bad)
