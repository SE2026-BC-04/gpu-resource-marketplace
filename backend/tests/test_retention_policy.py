"""B-CLEAN retention policy: pure decisions, hold precedence, marker deadlines and the sanitized cleanup result.

No database is used. The figure checks tie the policy to the provider, the discovery query and the migration that hold
the same 552 hours, so a change to one of them fails here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from gpu_marketplace.jobs import retention_policy as policy
from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeStatus
from gpu_marketplace.jobs.retention_policy import (
    CleanupCategory,
    CleanupResult,
    JobRetentionFacts,
    HoldReport,
    MarkerAction,
    MarkerFacts,
    MarkerObligation,
    RetentionDecision,
    RetentionHold,
    SweepSummary,
    adjudication_retry_plan,
    classify,
    cleanup_due_by,
    evaluate_job,
    expiry_at,
    facts_problem,
    hold_report,
    marker_due,
    marker_obligation,
    next_adjudication_retry,
)
from gpu_marketplace.manager import job_purge_runtime
from gpu_marketplace.repositories import job_purge

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
EXPIRY = T0 + timedelta(days=23)
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"


def facts(**overrides: object) -> JobRetentionFacts:
    base: dict[str, object] = {
        "status": "COMPLETED",
        "terminal_at": T0,
        "security_hold": False,
        "settlement_settled": True,
        "allocation_released": True,
        "dispute_status": None,
    }
    base.update(overrides)
    return JobRetentionFacts(**base)  # type: ignore[arg-type]


def test_the_figures_are_the_approved_ones() -> None:
    assert policy.JOB_RETENTION == timedelta(days=23) == timedelta(hours=552)
    assert policy.DISPUTE_FILING_WINDOW == timedelta(days=7)
    assert policy.EXCEPTION_WARNING_AFTER.total_seconds() == 3600
    assert policy.EXCEPTION_CRITICAL_AFTER.total_seconds() == 86400
    assert policy.ADJUDICATION_RETRY_EVERY.total_seconds() == 900
    assert policy.POST_RESOLUTION_CLEANUP_WITHIN.total_seconds() == 3600


def test_every_place_that_states_the_retention_agrees() -> None:
    assert job_purge._RETENTION == "552 hours"  # noqa: SLF001
    for query in (job_purge_runtime._SELECT_ALL, job_purge_runtime._SELECT_AFTER, job_purge_runtime._SELECT_WRAP):  # noqa: SLF001
        assert "INTERVAL '552 hours'" in str(query)
    assert "interval '552 hours'" in (MIGRATIONS / "0004_phase1b_jobs_guard_delete.py").read_text(encoding="utf-8")


def test_the_cutoff_is_half_open_at_the_expiry() -> None:
    assert evaluate_job(facts(), EXPIRY - timedelta(microseconds=1)) is RetentionDecision.NOT_EXPIRED
    assert evaluate_job(facts(), EXPIRY) is RetentionDecision.ELIGIBLE


def test_an_open_dispute_holds_an_expired_job_and_only_that() -> None:
    late = EXPIRY + timedelta(days=400)  # no maximum hold: age never releases it
    assert evaluate_job(facts(dispute_status="OPEN"), late) is RetentionDecision.DISPUTE_HELD
    assert evaluate_job(facts(dispute_status="RESOLVED"), late) is RetentionDecision.ELIGIBLE
    assert evaluate_job(facts(dispute_status="OPEN"), EXPIRY - timedelta(seconds=1)) is RetentionDecision.NOT_EXPIRED


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"security_hold": None}, RetentionDecision.FENCE_UNREADABLE),
        ({"security_hold": True}, RetentionDecision.SECURITY_HELD),
        ({"settlement_settled": False}, RetentionDecision.SETTLEMENT_HELD),
        ({"allocation_released": False}, RetentionDecision.ALLOCATION_ACTIVE),
    ],
)
def test_every_hold_wins_over_expiry_and_a_resolved_dispute(overrides: dict[str, object], expected: RetentionDecision) -> None:
    assert evaluate_job(facts(dispute_status="RESOLVED", **overrides), EXPIRY + timedelta(days=1)) is expected


def test_a_live_job_is_not_terminal() -> None:
    live = facts(status="RUNNING", terminal_at=None)
    assert evaluate_job(live, EXPIRY + timedelta(days=9)) is RetentionDecision.NOT_TERMINAL


def test_the_security_hold_is_checked_before_everything_else() -> None:
    held = facts(security_hold=True, settlement_settled=False, dispute_status="OPEN")
    assert evaluate_job(held, EXPIRY) is RetentionDecision.SECURITY_HELD


@pytest.mark.parametrize(
    "overrides",
    [
        {"security_hold": "false"},
        {"security_hold": 0},
        {"settlement_settled": "true"},
        {"settlement_settled": 1},
        {"settlement_settled": None},
        {"allocation_released": "yes"},
        {"allocation_released": None},
        {"status": "RESUMED"},
        {"status": None},
        {"status": ["COMPLETED"]},
        {"terminal_at": None},  # a terminal status without terminal_at
        {"terminal_at": "2026-01-01"},
        {"terminal_at": datetime(2026, 1, 1)},  # naive
        {"status": "RUNNING"},  # a live Job that still carries terminal_at
        {"status": "QUEUED", "terminal_at": None, "dispute_status": "OPEN"},
        {"dispute_status": "CLOSED"},
        {"dispute_status": "open"},
        {"dispute_status": ["OPEN"]},  # unhashable: must not reach a set membership test (R287-06)
        {"dispute_status": {"OPEN": True}},
        {"dispute_status": {"OPEN"}},
        {"dispute_status": b"OPEN"},
        {"dispute_status": 1},
        {"status": {"COMPLETED"}},
        {"status": {"a": 1}},
        {"status": b"COMPLETED"},
        {"security_hold": ["x"]},
        {"settlement_settled": {}},
        {"allocation_released": []},
        {"terminal_at": []},
        {"terminal_at": {}},
    ],
)
def test_untrusted_facts_keep_the_evidence_and_are_a_typed_anomaly(overrides: dict[str, object]) -> None:
    bad = facts(**overrides)
    now = EXPIRY + timedelta(days=30)
    assert type(facts_problem(bad)) is str  # a fixed code, never a raise
    assert evaluate_job(bad, now) is RetentionDecision.INVALID_FACTS
    assert hold_report(bad).unverifiable  # the bad evidence is named, not dropped
    assert marker_obligation(bad, now) in set(MarkerObligation)  # total


def test_a_wrong_type_facts_object_is_a_typed_anomaly_not_a_crash() -> None:
    for junk in (None, {}, [], "facts", 7):
        assert facts_problem(junk) == "facts_type"  # type: ignore[arg-type]
        assert evaluate_job(junk, EXPIRY) is RetentionDecision.INVALID_FACTS  # type: ignore[arg-type]
        assert hold_report(junk) == HoldReport(frozenset(), frozenset(RetentionHold))  # type: ignore[arg-type]
        assert marker_obligation(junk, EXPIRY) is MarkerObligation.UNVERIFIABLE  # type: ignore[arg-type]


def test_the_reason_code_never_echoes_the_value() -> None:
    secret = "token-4f9a-not-for-logs"
    assert secret not in str(facts_problem(facts(dispute_status=secret)))
    assert secret not in str(facts_problem(facts(status=secret)))


def test_a_naive_or_wrong_type_clock_is_refused() -> None:
    assert evaluate_job(facts(), datetime(2027, 1, 1)) is RetentionDecision.INVALID_FACTS
    assert evaluate_job(facts(), "2027-01-01") is RetentionDecision.INVALID_FACTS  # type: ignore[arg-type]
    assert marker_obligation(facts(dispute_status="OPEN"), datetime(2027, 1, 1)) is MarkerObligation.UNVERIFIABLE
    with pytest.raises(ValueError):
        expiry_at(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        cleanup_due_by(T0, resolved_at=datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        next_adjudication_retry(datetime(2026, 1, 1))
    assert marker_due(marker(detected_at=datetime(2026, 1, 1)), EXPIRY) == (MarkerAction.RECONCILE,)
    assert marker_due(marker(), datetime(2027, 1, 1)) == (MarkerAction.RECONCILE,)


def test_the_retention_is_elapsed_time_across_a_dst_change() -> None:
    zone = ZoneInfo("America/New_York")
    terminal = datetime(2026, 3, 1, 12, 0, tzinfo=zone)  # EST; DST starts on 2026-03-08
    elapsed = datetime(2026, 3, 24, 17, 0, tzinfo=timezone.utc)  # 552 elapsed hours after 17:00 UTC
    assert expiry_at(terminal) == elapsed
    assert expiry_at(terminal).utcoffset() == timedelta(0)
    # Wall-clock arithmetic would expire one hour early, at 16:00 UTC.
    early = (elapsed - timedelta(hours=1)).astimezone(zone)
    assert evaluate_job(facts(terminal_at=terminal), early) is RetentionDecision.NOT_EXPIRED
    assert evaluate_job(facts(terminal_at=terminal), elapsed.astimezone(zone)) is RetentionDecision.ELIGIBLE
    assert cleanup_due_by(terminal) == elapsed + timedelta(hours=1)
    detected = datetime(2026, 3, 7, 23, 30, tzinfo=zone)  # 04:30 UTC; the warning must not cross a wall-clock shift
    assert marker_due(marker(detected_at=detected), detected + timedelta(hours=1)) == (MarkerAction.RAISE_WARNING,)
    sunday = datetime(2026, 3, 8, 1, 30, tzinfo=zone)  # one hour before the clocks jump
    assert next_adjudication_retry(sunday) - sunday.astimezone(timezone.utc) == timedelta(minutes=15)


def test_holds_are_each_reported() -> None:
    assert hold_report(facts()) == HoldReport(frozenset(), frozenset())
    every = facts(security_hold=True, settlement_settled=False, allocation_released=False, dispute_status="OPEN")
    assert hold_report(every) == HoldReport(frozenset(RetentionHold), frozenset())
    assert hold_report(facts(security_hold=None)) == HoldReport(frozenset({RetentionHold.SECURITY}), frozenset())


def test_a_malformed_field_does_not_hide_the_other_holds() -> None:
    report = hold_report(facts(settlement_settled="yes", security_hold=True, dispute_status="OPEN"))
    assert report.holds == frozenset({RetentionHold.SECURITY, RetentionHold.OPEN_DISPUTE})
    assert report.unverifiable == frozenset({RetentionHold.SETTLEMENT})
    report = hold_report(facts(dispute_status=["OPEN"], allocation_released=False))
    assert report.holds == frozenset({RetentionHold.ALLOCATION})
    assert report.unverifiable == frozenset({RetentionHold.OPEN_DISPUTE})


@pytest.mark.parametrize(
    "overrides",
    [{}, {"security_hold": True}, {"settlement_settled": False}, {"allocation_released": False}, {"security_hold": None}],
    ids=["clear", "security", "settlement", "allocation", "fence_unreadable"],
)
def test_the_open_dispute_marker_is_owed_whatever_other_hold_refuses_the_purge(overrides: dict[str, object]) -> None:
    job = facts(dispute_status="OPEN", **overrides)
    assert marker_obligation(job, EXPIRY) is MarkerObligation.REQUIRED
    assert marker_obligation(job, EXPIRY - timedelta(microseconds=1)) is MarkerObligation.NONE
    assert marker_obligation(facts(dispute_status="RESOLVED", **overrides), EXPIRY) is MarkerObligation.NONE
    assert marker_obligation(facts(**overrides), EXPIRY) is MarkerObligation.NONE
    if overrides:
        assert evaluate_job(job, EXPIRY) is not RetentionDecision.DISPUTE_HELD  # the purge reports the first refusal


@pytest.mark.parametrize(
    "unrelated",
    [
        {"settlement_settled": "yes"},
        {"settlement_settled": None},
        {"allocation_released": []},
        {"allocation_released": 1},
        {"security_hold": "maybe"},
        {"security_hold": {}},
    ],
)
def test_a_malformed_unrelated_fact_does_not_erase_the_marker_obligation(unrelated: dict[str, object]) -> None:
    job = facts(dispute_status="OPEN", **unrelated)
    assert evaluate_job(job, EXPIRY) is RetentionDecision.INVALID_FACTS  # the purge gate stays strict
    assert marker_obligation(job, EXPIRY) is MarkerObligation.REQUIRED  # the monitor's own evidence is sound
    assert marker_obligation(job, EXPIRY - timedelta(seconds=1)) is MarkerObligation.NONE


@pytest.mark.parametrize(
    "own",
    [
        {"dispute_status": ["OPEN"]},
        {"dispute_status": "open"},
        {"terminal_at": None},
        {"terminal_at": datetime(2026, 1, 1)},
        {"status": "RESUMED"},
        {"status": "RUNNING", "terminal_at": None},  # a live Job with an OPEN Dispute contradicts itself
    ],
)
def test_bad_evidence_for_the_marker_itself_is_unverifiable_never_no_work(own: dict[str, object]) -> None:
    job = facts(**{"dispute_status": "OPEN", **own})  # an override of dispute_status itself must win
    assert marker_obligation(job, EXPIRY + timedelta(days=5)) is MarkerObligation.UNVERIFIABLE


def test_a_live_job_without_a_dispute_owes_no_marker() -> None:
    assert marker_obligation(facts(status="RUNNING", terminal_at=None), EXPIRY) is MarkerObligation.NONE


def test_cleanup_is_due_an_hour_after_the_latest_of_expiry_resolution_and_hold_release() -> None:
    hour = timedelta(hours=1)
    assert cleanup_due_by(T0) == EXPIRY + hour  # DAT-03
    assert cleanup_due_by(T0, resolved_at=EXPIRY - timedelta(days=1)) == EXPIRY + hour  # resolved before expiry
    resolved = EXPIRY + timedelta(days=3)
    assert cleanup_due_by(T0, resolved_at=resolved) == resolved + hour  # ADR-006 decision 4
    ceased = resolved + timedelta(days=2)
    assert cleanup_due_by(T0, resolved_at=resolved, last_hold_ceased_at=ceased) == ceased + hour
    assert cleanup_due_by(T0, resolved_at=resolved, last_hold_ceased_at=T0) == resolved + hour


def marker(**overrides: object) -> MarkerFacts:
    base: dict[str, object] = {
        "status": "OPEN",
        "detected_at": EXPIRY,
        "warning_raised_at": None,
        "critical_raised_at": None,
        "dispute_status": "OPEN",
    }
    base.update(overrides)
    return MarkerFacts(**base)  # type: ignore[arg-type]


def test_the_warning_is_due_at_one_hour_and_the_critical_at_twenty_four() -> None:
    one = timedelta(seconds=1)
    assert marker_due(marker(), EXPIRY) == ()
    assert marker_due(marker(), EXPIRY + timedelta(hours=1) - one) == ()
    assert marker_due(marker(), EXPIRY + timedelta(hours=1)) == (MarkerAction.RAISE_WARNING,)
    assert marker_due(marker(), EXPIRY + timedelta(hours=24) - one) == (MarkerAction.RAISE_WARNING,)
    assert marker_due(marker(), EXPIRY + timedelta(hours=24)) == (MarkerAction.RAISE_WARNING, MarkerAction.RAISE_CRITICAL)


def test_a_raised_level_is_not_owed_again() -> None:
    raised = EXPIRY + timedelta(hours=1)
    later = EXPIRY + timedelta(hours=30)
    assert marker_due(marker(warning_raised_at=raised), later) == (MarkerAction.RAISE_CRITICAL,)
    assert marker_due(marker(warning_raised_at=raised, critical_raised_at=later), later) == ()


def test_a_resolved_dispute_closes_the_marker_and_a_closed_one_is_owed_nothing() -> None:
    late = EXPIRY + timedelta(days=5)
    assert marker_due(marker(dispute_status="RESOLVED"), late) == (MarkerAction.CLOSE,)
    assert marker_due(marker(status="CLOSED", dispute_status="RESOLVED"), late) == ()


def test_a_closed_marker_with_an_open_dispute_is_a_contradiction_that_keeps_the_hold() -> None:
    late = EXPIRY + timedelta(days=5)
    assert marker_due(marker(status="CLOSED", dispute_status="OPEN"), late) == (MarkerAction.RECONCILE,)
    assert MarkerAction.CLOSE not in marker_due(marker(status="CLOSED", dispute_status="OPEN"), late)


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "PENDING"},
        {"status": None},
        {"status": ["OPEN"]},
        {"dispute_status": "CLOSED"},
        {"dispute_status": ["OPEN"]},
        {"dispute_status": {}},
        {"detected_at": None},
        {"detected_at": "2026-01-01"},
        {"detected_at": datetime(2026, 1, 1)},
        {"detected_at": EXPIRY + timedelta(days=9)},  # in the future
        {"warning_raised_at": datetime(2026, 1, 1)},
        {"warning_raised_at": "x"},
        {"warning_raised_at": EXPIRY - timedelta(hours=1)},  # before detection
        {"warning_raised_at": EXPIRY + timedelta(days=9)},  # in the future
        {"critical_raised_at": EXPIRY + timedelta(hours=30)},  # a CRITICAL without a WARNING
        {"warning_raised_at": EXPIRY + timedelta(hours=3), "critical_raised_at": EXPIRY + timedelta(hours=2)},
    ],
)
def test_a_malformed_or_contradictory_marker_is_reconciled_without_raising(overrides: dict[str, object]) -> None:
    assert marker_due(marker(**overrides), EXPIRY + timedelta(days=5)) == (MarkerAction.RECONCILE,)


def test_a_wrong_type_marker_is_reconciled() -> None:
    for junk in (None, {}, "row", 3):
        assert marker_due(junk, EXPIRY) == (MarkerAction.RECONCILE,)  # type: ignore[arg-type]


def test_the_adjudication_retry_keeps_its_schedule_after_a_late_restart() -> None:
    due = EXPIRY
    assert next_adjudication_retry(due) == due + timedelta(minutes=15)
    assert next_adjudication_retry(next_adjudication_retry(due)) == due + timedelta(minutes=30)


def test_every_port_outcome_has_a_category() -> None:
    for status in PurgeStatus:
        if status is PurgeStatus.REFUSED:
            continue
        assert isinstance(classify(PurgeOutcome(status)).category, CleanupCategory)
    for reason in PurgeRefusal:
        result = classify(PurgeOutcome.refused(reason))
        assert result.reason is reason
        assert result.category is not CleanupCategory.PURGED


@pytest.mark.parametrize(
    ("outcome", "category", "alert"),
    [
        (PurgeOutcome.purged(), CleanupCategory.PURGED, False),
        (PurgeOutcome.not_found(), CleanupCategory.GONE, False),
        (PurgeOutcome.busy(), CleanupCategory.RETRY_LATER, False),
        (PurgeOutcome.unavailable(), CleanupCategory.OPERATOR, True),
        (PurgeOutcome.outcome_unknown(), CleanupCategory.RECONCILE, False),
        (PurgeOutcome.refused(PurgeRefusal.NOT_EXPIRED), CleanupCategory.NOT_DUE, False),
        (PurgeOutcome.refused(PurgeRefusal.SECURITY_HELD), CleanupCategory.HELD, False),
        (PurgeOutcome.refused(PurgeRefusal.SETTLEMENT_HELD), CleanupCategory.HELD, False),
        (PurgeOutcome.refused(PurgeRefusal.DISPUTE_HELD), CleanupCategory.HELD, False),
        (PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED), CleanupCategory.ANOMALY, True),
        (PurgeOutcome.refused(PurgeRefusal.ALLOCATION_ACTIVE), CleanupCategory.ANOMALY, True),
        (PurgeOutcome.refused(PurgeRefusal.LOCATOR_CHANGED), CleanupCategory.ANOMALY, True),
    ],
)
def test_classification_of_the_closed_outcomes(outcome: PurgeOutcome, category: CleanupCategory, alert: bool) -> None:
    result = classify(outcome)
    assert (result.category, result.alert) == (category, alert)


def test_the_retry_catch_up_is_bounded_and_stays_on_the_grid() -> None:
    quarter = timedelta(minutes=15)
    assert adjudication_retry_plan(EXPIRY, EXPIRY - timedelta(seconds=1)).runs == 0
    assert adjudication_retry_plan(EXPIRY, EXPIRY - timedelta(seconds=1)).next_due == EXPIRY
    on_time = adjudication_retry_plan(EXPIRY, EXPIRY)
    assert (on_time.runs, on_time.next_due) == (1, EXPIRY + quarter)
    outage = adjudication_retry_plan(EXPIRY, EXPIRY + timedelta(days=3, minutes=7))  # 288 + 28 missed instants
    assert outage.runs == 1  # no burst
    assert outage.next_due > EXPIRY + timedelta(days=3, minutes=7)
    assert (outage.next_due - EXPIRY) % quarter == timedelta(0)  # still on the original grid
    assert outage.next_due - (EXPIRY + timedelta(days=3, minutes=7)) <= quarter
    assert adjudication_retry_plan(EXPIRY, EXPIRY + 3 * quarter, max_burst=2).runs == 2
    for bad in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            adjudication_retry_plan(EXPIRY, EXPIRY, max_burst=bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        adjudication_retry_plan(EXPIRY, datetime(2027, 1, 1))


def test_a_refusal_that_is_not_a_port_enum_fails_closed() -> None:
    forged = PurgeOutcome(PurgeStatus.REFUSED, "SECURITY_HELD")  # type: ignore[arg-type]
    assert classify(forged) == CleanupResult(CleanupCategory.ANOMALY, None, True)


def test_an_unknown_outcome_fails_closed() -> None:
    result = classify("PURGED")  # type: ignore[arg-type]
    assert (result.category, result.alert) == (CleanupCategory.ANOMALY, True)


def test_the_summary_holds_only_fixed_keys_and_integers() -> None:
    summary = SweepSummary()
    for outcome in (
        PurgeOutcome.purged(),
        PurgeOutcome.purged(),
        PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED),
        PurgeOutcome.busy(),
    ):
        summary.add(outcome)
    fields = summary.fields()
    assert set(fields) == {category.value.lower() for category in CleanupCategory} | {"alerts"}
    assert all(type(value) is int for value in fields.values())
    assert (fields["purged"], fields["anomaly"], fields["retry_later"], fields["alerts"]) == (2, 1, 1, 1)
