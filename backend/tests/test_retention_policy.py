"""B-CLEAN retention policy: pure decisions, hold precedence, marker deadlines and the sanitized cleanup result.

No database is used. The figure checks tie the policy to the provider, the discovery query and the migration that hold
the same 552 hours, so a change to one of them fails here.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gpu_marketplace.jobs import retention_policy as policy
from gpu_marketplace.jobs.purge_ports import PurgeOutcome, PurgeRefusal, PurgeStatus
from gpu_marketplace.jobs.retention_policy import (
    CleanupCategory,
    JobRetentionFacts,
    MarkerAction,
    MarkerFacts,
    RetentionDecision,
    SweepSummary,
    classify,
    cleanup_due_by,
    evaluate_job,
    marker_due,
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
        ({"status": "RUNNING"}, RetentionDecision.NOT_TERMINAL),
        ({"terminal_at": None}, RetentionDecision.NOT_TERMINAL),
        ({"settlement_settled": False}, RetentionDecision.SETTLEMENT_HELD),
        ({"allocation_released": False}, RetentionDecision.ALLOCATION_ACTIVE),
    ],
)
def test_every_hold_wins_over_expiry_and_a_resolved_dispute(overrides: dict[str, object], expected: RetentionDecision) -> None:
    assert evaluate_job(facts(dispute_status="RESOLVED", **overrides), EXPIRY + timedelta(days=1)) is expected


def test_the_security_hold_is_checked_before_everything_else() -> None:
    held = facts(security_hold=True, status="RUNNING", settlement_settled=False, dispute_status="OPEN")
    assert evaluate_job(held, EXPIRY) is RetentionDecision.SECURITY_HELD


def test_a_bad_dispute_status_is_refused_at_construction() -> None:
    with pytest.raises(ValueError):
        facts(dispute_status="CLOSED")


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
        (PurgeOutcome.refused(PurgeRefusal.GUARD_REFUSED), CleanupCategory.ANOMALY, True),
        (PurgeOutcome.refused(PurgeRefusal.ALLOCATION_ACTIVE), CleanupCategory.ANOMALY, True),
        (PurgeOutcome.refused(PurgeRefusal.LOCATOR_CHANGED), CleanupCategory.ANOMALY, True),
    ],
)
def test_classification_of_the_closed_outcomes(outcome: PurgeOutcome, category: CleanupCategory, alert: bool) -> None:
    result = classify(outcome)
    assert (result.category, result.alert) == (category, alert)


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
