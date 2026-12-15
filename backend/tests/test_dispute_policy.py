"""Pure B-DIS rules: filing decision, half-open 168 hour window, single net reputation delta. No database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from gpu_marketplace.disputes.policy import (
    DISPUTE_WINDOW,
    CorrectionDelta,
    FilingFacts,
    FilingRefusal,
    correction_delta,
    decide_filing,
    next_retry_due,
    window_open,
)
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C

T0 = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
US = timedelta(microseconds=1)


def facts(**overrides: object) -> FilingFacts:
    client = uuid4()
    values: dict[str, object] = {
        "requester_id": client,
        "client_id": client,
        "job_status": "COMPLETED",
        "terminal_at": T0,
        "receipt_id": uuid4(),
        "dispute_exists": False,
        "decided_at": T0 + timedelta(hours=1),
    }
    values.update(overrides)
    return FilingFacts(**values)  # type: ignore[arg-type]


def test_window_is_168_hours() -> None:
    assert DISPUTE_WINDOW == timedelta(hours=168)


@pytest.mark.parametrize(
    ("offset", "expected"),
    [
        (-US, False),  # before the terminal instant
        (timedelta(0), True),  # closed start
        (US, True),
        (DISPUTE_WINDOW - US, True),
        (DISPUTE_WINDOW, False),  # open end: exactly at the cutoff
        (DISPUTE_WINDOW + US, False),
    ],
)
def test_window_boundaries(offset: timedelta, expected: bool) -> None:
    assert window_open(T0, T0 + offset) is expected


NEW_YORK = ZoneInfo("America/New_York")


def test_window_counts_elapsed_hours_across_a_daylight_saving_change() -> None:
    """Spring forward (2027-03-14 in New York) falls inside the window: 168 ELAPSED hours is not 7 wall-clock days."""
    terminal = datetime(2027, 3, 10, 12, 0, tzinfo=NEW_YORK)
    cutoff = terminal.astimezone(UTC) + DISPUTE_WINDOW
    assert terminal + DISPUTE_WINDOW != cutoff.astimezone(NEW_YORK)  # wall-clock arithmetic would be an hour off
    assert window_open(terminal, (cutoff - US).astimezone(NEW_YORK)) is True
    assert window_open(terminal, cutoff.astimezone(NEW_YORK)) is False
    assert window_open(terminal, (terminal + DISPUTE_WINDOW).astimezone(NEW_YORK)) is True  # 167 elapsed hours


def test_window_counts_elapsed_hours_across_the_autumn_change() -> None:
    terminal = datetime(2027, 11, 3, 12, 0, tzinfo=NEW_YORK)  # fall back is 2027-11-07
    cutoff = terminal.astimezone(UTC) + DISPUTE_WINDOW
    assert window_open(terminal, (cutoff - US).astimezone(NEW_YORK)) is True
    assert window_open(terminal, cutoff.astimezone(NEW_YORK)) is False


def test_the_same_instant_in_other_offsets_decides_the_same() -> None:
    plus7 = datetime(2026, 12, 1, 19, 0, tzinfo=timezone(timedelta(hours=7)))  # equals T0
    for offset in (-US, DISPUTE_WINDOW - US, DISPUTE_WINDOW):
        assert window_open(plus7, (T0 + offset).astimezone(NEW_YORK)) is window_open(T0, T0 + offset)


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError):
        window_open(T0.replace(tzinfo=None), T0)
    with pytest.raises(ValueError):
        window_open(T0, T0.replace(tzinfo=None))


def test_eligible_filing_is_allowed() -> None:
    assert decide_filing(facts()) is None
    assert decide_filing(facts(job_status="FAILED")) is None


def test_other_clients_job_is_not_found() -> None:
    assert decide_filing(facts(requester_id=uuid4())) is FilingRefusal.JOB_NOT_FOUND


@pytest.mark.parametrize("status", ["QUEUED", "RUNNING", "CANCELLED"])
def test_non_terminal_or_cancelled_is_not_eligible(status: str) -> None:
    assert decide_filing(facts(job_status=status, terminal_at=None)) is FilingRefusal.NOT_ELIGIBLE


def test_no_accepted_receipt_is_not_eligible() -> None:
    assert decide_filing(facts(receipt_id=None)) is FilingRefusal.NOT_ELIGIBLE  # also the SYSTEM_FAULT case


def test_second_filing_is_refused() -> None:
    assert decide_filing(facts(dispute_exists=True)) is FilingRefusal.ALREADY_FILED


def test_cutoff_is_closed_and_the_instant_before_is_open() -> None:
    assert decide_filing(facts(decided_at=T0 + DISPUTE_WINDOW - US)) is None
    assert decide_filing(facts(decided_at=T0 + DISPUTE_WINDOW)) is FilingRefusal.WINDOW_CLOSED
    assert decide_filing(facts(decided_at=T0 + DISPUTE_WINDOW + US)) is FilingRefusal.WINDOW_CLOSED


def test_refusal_order_owner_then_eligibility_then_duplicate_then_window() -> None:
    late = T0 + DISPUTE_WINDOW
    assert decide_filing(facts(requester_id=uuid4(), receipt_id=None, dispute_exists=True, decided_at=late)) is (
        FilingRefusal.JOB_NOT_FOUND
    )
    assert decide_filing(facts(receipt_id=None, dispute_exists=True, decided_at=late)) is FilingRefusal.NOT_ELIGIBLE
    assert decide_filing(facts(dispute_exists=True, decided_at=late)) is FilingRefusal.ALREADY_FILED


@pytest.mark.parametrize(
    ("signed", "expected", "successful", "fault"),
    [
        (C.SUCCESS, C.WORKER_FAULT, -1, 1),
        (C.SUCCESS, C.NONE, -1, 0),
        (C.WORKER_FAULT, C.SUCCESS, 1, -1),
        (C.WORKER_FAULT, C.NONE, 0, -1),
        (C.NONE, C.SUCCESS, 1, 0),
        (C.NONE, C.WORKER_FAULT, 0, 1),
        (C.SUCCESS, C.SUCCESS, 0, 0),
        (C.WORKER_FAULT, C.WORKER_FAULT, 0, 0),
        (C.NONE, C.NONE, 0, 0),
    ],
)
def test_correction_delta_is_single_net_change(signed: C, expected: C, successful: int, fault: int) -> None:
    delta = correction_delta(signed, expected)
    assert delta == CorrectionDelta(successful, fault)
    assert delta.is_zero is (successful == 0 and fault == 0)


def test_correction_delta_rejects_untyped_categories() -> None:
    with pytest.raises(TypeError):
        correction_delta("SUCCESS", C.NONE)  # type: ignore[arg-type]


GRID = timedelta(seconds=900)


@pytest.mark.parametrize(
    ("late", "expected_steps"),
    [
        (timedelta(0), 1),  # exactly due
        (timedelta(seconds=1), 1),
        (GRID - US, 1),
        (GRID, 2),  # a whole step late: the grid instant after now, not now + 900 s
        (timedelta(hours=10), 41),  # long outage: back on the original grid, no catch-up burst of due times
    ],
)
def test_retry_stays_on_the_900_second_grid_of_the_previous_due_instant(late: timedelta, expected_steps: int) -> None:
    due = T0
    assert next_retry_due(due, due + late) == due + expected_steps * GRID


def test_the_first_refusal_starts_the_grid_at_now() -> None:
    assert next_retry_due(None, T0) == T0 + GRID


def test_retry_before_it_is_due_is_refused() -> None:
    with pytest.raises(ValueError):
        next_retry_due(T0, T0 - US)
