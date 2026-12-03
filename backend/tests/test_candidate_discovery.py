"""Database-free tests for the TV2 candidate discovery reads (TV2-P2B-13).

Contract: ``P2B_UOW_INTERFACES.md`` B-IF-05 (``iter_eligible_inbox``) and B-IF-07A
sections 1 and 2 (``list_pending_candidates``, ``list_due_running_jobs``). A fake Session
scripts the rows a statement answers, so paging, argument refusal and unit-of-work use are
deterministic. Nothing here proves SQL, filters, order or grants of PostgreSQL;
``test_discovery_postgres.py`` does that.
"""

from __future__ import annotations

import dataclasses
import inspect
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from gpu_marketplace.repositories import candidate_discovery, finalization_contract
from gpu_marketplace.repositories.candidate_discovery import (
    Batch,
    CandidateBatch,
    CandidateLocator,
    DueBatch,
    DueJob,
    PostgresCandidateDiscovery,
)
from gpu_marketplace.repositories.finalization_contract import PendingCursor
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable, TransactionOwnershipLost
from test_unit_of_work import _db_error, _FakeSession
from test_unit_of_work_report import CLEAN, _PooledSession

TIMEOUTS = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 2_000}
BASE = datetime(2026, 12, 3, 8, 0, 0, 123456, tzinfo=timezone.utc)
JOB_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")


def at(seconds: int) -> datetime:
    return BASE + timedelta(seconds=seconds)


def inbox_row(number: int) -> SimpleNamespace:
    return SimpleNamespace(
        inbox_id=uuid.UUID(int=number), job_id=JOB_ID, attempt_id=uuid.UUID(int=1_000 + number), received_at=at(number)
    )


def due_row(number: int) -> SimpleNamespace:
    return SimpleNamespace(job_id=uuid.UUID(int=number), hard_deadline_at=at(number))


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


class ScriptedSession(_FakeSession):
    """Answers the discovery statement with the scripted rows."""

    def __init__(self, rows: list[Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.rows = rows or []
        self.data: list[tuple[str, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> Any:
        sql = str(statement)
        if "execution_attempts" not in sql and "result_inbox" not in sql:
            return super().execute(statement, params)
        self.statements.append((sql, params))
        self.data.append((sql, params))
        self._step("select")
        return _Rows(self.rows)


def discovery(session: ScriptedSession) -> PostgresCandidateDiscovery:
    return PostgresCandidateDiscovery(lambda: session, **TIMEOUTS)  # type: ignore[arg-type, return-value]


Call = Callable[[PostgresCandidateDiscovery, Any, Any], Any]

CALLS: dict[str, tuple[Call, Callable[[int], SimpleNamespace]]] = {
    "iter_eligible_inbox": (lambda port, after, bound: port.iter_eligible_inbox(JOB_ID, after, bound), inbox_row),
    "list_pending_candidates": (lambda port, after, bound: port.list_pending_candidates(after, bound), inbox_row),
    "list_due_running_jobs": (lambda port, after, bound: port.list_due_running_jobs(after, bound), due_row),
    "list_terminal_pending_rows": (lambda port, after, bound: port.list_terminal_pending_rows(after, bound), inbox_row),
}


@pytest.fixture(params=list(CALLS))
def name(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def items(batch: Batch | CandidateBatch | DueBatch) -> tuple[Any, ...]:
    return batch.jobs if isinstance(batch, DueBatch) else batch.candidates


def page_end(batch: Batch | CandidateBatch | DueBatch) -> Any:
    return batch.scanned_through if isinstance(batch, Batch) else batch.next_after


# --- configuration and arguments -------------------------------------------------------


@pytest.mark.parametrize("parameter", ["lock_timeout_ms", "statement_timeout_ms"])
def test_every_timeout_is_a_required_keyword_without_default(parameter: str) -> None:
    found = inspect.signature(PostgresCandidateDiscovery).parameters[parameter]
    assert found.kind is inspect.Parameter.KEYWORD_ONLY
    assert found.default is inspect.Parameter.empty


def test_no_read_has_a_default_cursor_or_bound(name: str) -> None:
    parameters = inspect.signature(getattr(PostgresCandidateDiscovery, name)).parameters
    assert all(found.default is inspect.Parameter.empty for key, found in parameters.items() if key != "report")


@pytest.mark.parametrize(("bound", "error"), [(0, ValueError), (-1, ValueError), (True, TypeError), (None, TypeError), ("1", TypeError)])
def test_an_unusable_bound_is_refused_before_any_session(name: str, bound: Any, error: type) -> None:
    session = ScriptedSession()
    with pytest.raises(error):
        CALLS[name][0](discovery(session), None, bound)
    assert session.calls == []


@pytest.mark.parametrize(
    ("cursor", "error"),
    [
        ((BASE.replace(tzinfo=None), uuid.UUID(int=1)), ValueError),
        ((BASE, str(uuid.UUID(int=1))), TypeError),
        ((str(BASE), uuid.UUID(int=1)), TypeError),
        ((BASE,), TypeError),
        ([BASE, uuid.UUID(int=1)], TypeError),
    ],
)
def test_a_malformed_cursor_is_refused_before_any_session(name: str, cursor: Any, error: type) -> None:
    session = ScriptedSession()
    with pytest.raises(error):
        CALLS[name][0](discovery(session), cursor, 5)
    assert session.calls == []


@pytest.mark.parametrize("job_id", [str(JOB_ID), None])
def test_a_non_uuid_job_id_is_refused_before_any_session(job_id: Any) -> None:
    session = ScriptedSession()
    with pytest.raises(TypeError):
        discovery(session).iter_eligible_inbox(job_id, None, 5)
    assert session.calls == []


# --- the unit of work --------------------------------------------------------------------


def test_one_read_only_manager_unit_of_work_that_never_commits_or_locks(name: str) -> None:
    session = ScriptedSession()

    CALLS[name][0](discovery(session), None, 5)

    assert session.calls == ["connection", "select", "rollback", "close"]
    assert any("transaction_read_only" in sql for sql, _ in session.statements)
    assert all("FOR UPDATE" not in sql and "FOR SHARE" not in sql for sql, _ in session.statements)


def test_the_statement_reads_identifiers_and_timestamps_only(name: str) -> None:
    session = ScriptedSession()

    CALLS[name][0](discovery(session), None, 5)

    ((sql, _),) = session.data
    assert "*" not in sql
    assert "original_envelope_raw" not in sql
    assert "envelope_sha256" not in sql
    assert ";" not in sql


@pytest.mark.parametrize("identity", [{"role": "gpm_api_app", "login": "gpm_api_app"}, {"login": "postgres"}])
def test_only_the_native_manager_identity_may_discover(name: str, identity: dict[str, str]) -> None:
    session = ScriptedSession(**identity)
    with pytest.raises(DependencyUnavailable):
        CALLS[name][0](discovery(session), None, 5)
    assert session.data == []


def test_a_failed_statement_stays_a_dependency_failure_after_release(name: str) -> None:
    session = ScriptedSession(errors={"select": _db_error("57014")})
    with pytest.raises(DependencyUnavailable) as caught:
        CALLS[name][0](discovery(session), None, 5)
    assert caught.value.sqlstate == "57014"
    assert caught.value.uow_cleanup is Cleanup.CLEAN
    assert session.calls[-2:] == ["rollback", "close"]


def test_lost_transaction_ownership_returns_no_batch(name: str) -> None:
    session = ScriptedSession([CALLS[name][1](1)])
    session.ownership_lost = True
    with pytest.raises(TransactionOwnershipLost):
        CALLS[name][0](discovery(session), None, 5)


# --- pages -------------------------------------------------------------------------------


def test_a_page_with_more_rows_ends_at_the_last_returned_item(name: str) -> None:
    call, row = CALLS[name]
    session = ScriptedSession([row(1), row(2), row(3)])

    batch = call(discovery(session), None, 2)

    assert len(items(batch)) == 2
    assert batch.has_more is True
    last = items(batch)[-1]
    expected = (last.hard_deadline_at, last.job_id) if name == "list_due_running_jobs" else (last.received_at, last.inbox_id)
    assert page_end(batch) == expected
    assert expected[0] == at(2)


@pytest.mark.parametrize("name", ["list_pending_candidates", "list_due_running_jobs", "list_terminal_pending_rows"])
def test_a_final_cross_job_page_has_no_next_cursor(name: str) -> None:
    call, row = CALLS[name]

    batch = call(discovery(ScriptedSession([row(1), row(2)])), None, 2)

    assert len(items(batch)) == 2
    assert (batch.has_more, page_end(batch)) == (False, None)


def test_a_final_job_page_still_says_how_far_it_scanned() -> None:
    batch = discovery(ScriptedSession([inbox_row(1), inbox_row(2)])).iter_eligible_inbox(JOB_ID, None, 2)

    assert (batch.has_more, batch.scanned_through) == (False, (at(2), uuid.UUID(int=2)))


def test_an_empty_page_has_no_cursor(name: str) -> None:
    batch = CALLS[name][0](discovery(ScriptedSession()), (BASE, uuid.UUID(int=9)), 2)

    assert (items(batch), batch.has_more, page_end(batch)) == ((), False, None)


def test_the_statement_asks_for_one_row_beyond_the_bound_after_the_cursor(name: str) -> None:
    session = ScriptedSession()

    CALLS[name][0](discovery(session), (at(7), uuid.UUID(int=7)), 3)

    ((_, params),) = session.data
    assert (params["after_at"], params["after_id"], params["limit"]) == (at(7), uuid.UUID(int=7), 4)


def test_the_first_page_has_no_cursor(name: str) -> None:
    session = ScriptedSession()

    CALLS[name][0](discovery(session), None, 3)

    ((_, params),) = session.data
    assert (params["after_at"], params["after_id"]) == (None, None)


def test_the_job_read_is_bound_to_the_requested_job() -> None:
    session = ScriptedSession()

    discovery(session).iter_eligible_inbox(JOB_ID, None, 3)

    ((_, params),) = session.data
    assert params["job_id"] == JOB_ID


def test_the_values_are_detached_and_immutable() -> None:
    row = inbox_row(1)
    pending = discovery(ScriptedSession([row])).list_pending_candidates(None, 5)
    due = discovery(ScriptedSession([due_row(4)])).list_due_running_jobs(None, 5)

    assert pending.candidates == (CandidateLocator(row.inbox_id, row.job_id, row.attempt_id, row.received_at),)
    assert due.jobs == (DueJob(uuid.UUID(int=4), at(4)),)
    for value in (pending, pending.candidates[0], due, due.jobs[0]):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, dataclasses.fields(value)[0].name, None)


def test_a_locator_carries_no_signed_bytes() -> None:
    assert [field.name for field in dataclasses.fields(CandidateLocator)] == [
        "inbox_id",
        "job_id",
        "attempt_id",
        "received_at",
    ]
    assert [field.name for field in dataclasses.fields(DueJob)] == ["job_id", "hard_deadline_at"]


# --- the shared cursor of finalization_contract.py (#128) --------------------------------

CANDIDATE_READS = ["iter_eligible_inbox", "list_pending_candidates", "list_terminal_pending_rows"]


@pytest.mark.parametrize("read", CANDIDATE_READS)
def test_a_candidate_read_accepts_the_shared_pending_cursor(read: str) -> None:
    session = ScriptedSession()

    CALLS[read][0](discovery(session), PendingCursor(at(7), uuid.UUID(int=7)), 3)

    ((_, params),) = session.data
    assert (params["after_at"], params["after_id"]) == (at(7), uuid.UUID(int=7))


@pytest.mark.parametrize("read", CANDIDATE_READS)
def test_a_candidate_read_hands_out_the_shared_pending_cursor(read: str) -> None:
    batch = CALLS[read][0](discovery(ScriptedSession([inbox_row(1), inbox_row(2)])), None, 1)

    assert type(page_end(batch)) is PendingCursor
    assert page_end(batch) == PendingCursor(at(1), uuid.UUID(int=1))


@pytest.mark.parametrize("read", CANDIDATE_READS)
@pytest.mark.parametrize(
    ("cursor", "error"),
    [
        (PendingCursor(BASE.replace(tzinfo=None), uuid.UUID(int=1)), ValueError),
        (PendingCursor(BASE, str(uuid.UUID(int=1))), TypeError),  # type: ignore[arg-type]
        (PendingCursor(str(BASE), uuid.UUID(int=1)), TypeError),  # type: ignore[arg-type]
    ],
)
def test_the_fields_of_a_pending_cursor_are_validated(read: str, cursor: Any, error: type) -> None:
    session = ScriptedSession()
    with pytest.raises(error):
        CALLS[read][0](discovery(session), cursor, 5)
    assert session.calls == []


def test_the_due_job_read_refuses_a_candidate_cursor() -> None:
    session = ScriptedSession()
    with pytest.raises(TypeError):
        discovery(session).list_due_running_jobs(PendingCursor(BASE, uuid.UUID(int=1)), 5)  # type: ignore[arg-type]
    assert session.calls == []


def test_the_module_keeps_no_second_cursor_type() -> None:
    assert candidate_discovery.PendingCursor is finalization_contract.PendingCursor


# --- cleanup report forwarding (DEC-P2A-DB-OWNERSHIP-01) ---------------------------------


class ReportingSession(ScriptedSession, _PooledSession):
    """Scripted rows over a fake pool checkout, so the unit of work can attest the release."""


def reported(name: str, port: PostgresCandidateDiscovery, sink: Any, bound: Any = 2) -> Any:
    first = (JOB_ID, None) if name == "iter_eligible_inbox" else (None,)
    return getattr(port, name)(*first, bound, report=sink)


def test_the_report_is_an_optional_keyword(name: str) -> None:
    found = inspect.signature(getattr(PostgresCandidateDiscovery, name)).parameters["report"]
    assert (found.kind, found.default) == (inspect.Parameter.KEYWORD_ONLY, None)


def test_a_read_publishes_its_cleanup_report_once(name: str) -> None:
    published: list[Any] = []

    batch = reported(name, discovery(ReportingSession([CALLS[name][1](1)])), published.append)

    assert (len(items(batch)), published) == (1, [CLEAN])


def test_a_failed_read_publishes_its_report_before_the_failure_leaves(name: str) -> None:
    published: list[Any] = []
    with pytest.raises(DependencyUnavailable):
        reported(name, discovery(ReportingSession(errors={"select": _db_error("57014")})), published.append)
    assert published == [CLEAN]


def test_an_argument_refused_before_the_unit_of_work_publishes_nothing(name: str) -> None:
    published: list[Any] = []
    with pytest.raises(ValueError):
        reported(name, discovery(ReportingSession()), published.append, bound=0)
    assert published == []
