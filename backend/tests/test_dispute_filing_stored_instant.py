"""R291-01: the stored ``filed_at`` is checked against the same window as the decision. No database.

The API cannot write ``filed_at`` (0016), so the INSERT stores the database default, sampled a moment after the decision
sample. Near the cutoff the two can disagree; the transaction must then roll back instead of committing evidence that
lies outside the half-open window.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from gpu_marketplace.disputes.filing_ports import Filed, FilingRefused, FilingRequest
from gpu_marketplace.disputes.policy import DISPUTE_WINDOW, FilingRefusal
from gpu_marketplace.repositories.dispute_filing import _file
from gpu_marketplace.repositories.unit_of_work import Abandon

TERMINAL = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
US = timedelta(microseconds=1)


class Rows:
    def __init__(self, value: object) -> None:
        self._value = value

    def one_or_none(self) -> object:
        return self._value

    def one(self) -> object:
        return self._value

    def scalar_one(self) -> object:
        return self._value

    def scalar_one_or_none(self) -> object:
        return self._value

    def first(self) -> object:
        return self._value


class FakeTransaction:
    def __init__(self, *, client: object, decided_at: datetime, stored_at: datetime) -> None:
        self.client = client
        self.decided_at = decided_at
        self.stored_at = stored_at
        self.dispute_id = uuid4()
        self.inserted = False

    def execute(self, statement: object, params: object = None) -> Rows:
        sql = str(statement)
        if "FROM public.gpu_listings" in sql:
            return Rows(None)
        if "FROM public.jobs" in sql:
            return Rows(
                SimpleNamespace(listing_id=1, client_id=self.client, status="COMPLETED", terminal_at=TERMINAL)
            )
        if "clock_timestamp" in sql:
            return Rows(self.decided_at)
        if "FROM public.signed_results" in sql:
            return Rows(uuid4())
        if "FROM public.disputes" in sql:
            return Rows(None)
        assert "INSERT INTO public.disputes" in sql
        self.inserted = True
        return Rows(SimpleNamespace(id=self.dispute_id, filed_at=self.stored_at))


def run(decided_at: datetime, stored_at: datetime) -> tuple[object, FakeTransaction]:
    client = uuid4()
    tx = FakeTransaction(client=client, decided_at=decided_at, stored_at=stored_at)
    request = FilingRequest(requester_id=client, job_id=uuid4(), reason="wrong")
    return _file(tx, request), tx  # type: ignore[arg-type]


def test_stored_instant_inside_the_window_commits() -> None:
    outcome, tx = run(TERMINAL + DISPUTE_WINDOW - 2 * US, TERMINAL + DISPUTE_WINDOW - US)
    assert isinstance(outcome, Filed)
    assert outcome.dispute_id == tx.dispute_id


def test_decision_inside_but_stored_instant_at_the_cutoff_is_rolled_back() -> None:
    outcome, tx = run(TERMINAL + DISPUTE_WINDOW - US, TERMINAL + DISPUTE_WINDOW)
    assert tx.inserted is True
    assert outcome == Abandon(FilingRefused(FilingRefusal.WINDOW_CLOSED))


def test_decision_inside_but_stored_instant_after_the_cutoff_is_rolled_back() -> None:
    outcome, _ = run(TERMINAL + DISPUTE_WINDOW - US, TERMINAL + DISPUTE_WINDOW + timedelta(seconds=1))
    assert outcome == Abandon(FilingRefused(FilingRefusal.WINDOW_CLOSED))
