"""Database-free tests for the TV2 Inbox ingress provider (TV2-P2B-12).

A scripted fake Session drives the real shared unit of work, so the deadline predicate, the
translation of every unit-of-work result to the ``ResultIngressPort`` contract and the
sanitizing of faults are checked deterministically. Nothing here is PostgreSQL evidence;
see ``test_result_ingress_provider_postgres.py``.
"""

from __future__ import annotations

import hashlib
import logging
import traceback
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from gpu_marketplace.repositories.result_ingress import PostgresResultIngress, is_late
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    Stored,
    UntrustedContext,
)
from test_unit_of_work import _commit_error, _db_error, _FakeSession, _Result

SECRET = "hunter2-bound-parameter"  # the driver text of the shared fake errors
MARKER = b"raw-envelope-marker-5d1c"
RAW = b'{"example":"' + MARKER + b'"}'
JOB, ATTEMPT, WORKER, LISTING, RESULT, INBOX = (uuid4() for _ in range(6))
CTX = UntrustedContext(RESULT, JOB, ATTEMPT, WORKER)
DEADLINE = datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc)
BEFORE = DEADLINE - timedelta(microseconds=1)


def _row(**values: Any) -> SimpleNamespace:
    return SimpleNamespace(**values)


LOCATOR = _row(listing_id=LISTING)
LISTING_LOCK = _row(id=LISTING)
JOB_ROW = _row(listing_id=LISTING, worker_id=WORKER, status="RUNNING")
ATTEMPT_ROW = _row(hard_deadline_at=DEADLINE)


def _evidence(
    *, inbox_id: UUID = INBOX, received_at: datetime = BEFORE, raw: bytes = RAW, job: UUID = JOB
) -> SimpleNamespace:
    return _row(
        id=inbox_id,
        received_at=received_at,
        bound_job_id=job,
        bound_attempt_id=ATTEMPT,
        envelope_sha256=hashlib.sha256(raw).digest(),
    )


def _admission(received_at: datetime = BEFORE) -> list[Any]:
    """The rows of a new candidate: locator, two locks, attempt, empty probe, RETURNING."""
    return [LOCATOR, LISTING_LOCK, JOB_ROW, ATTEMPT_ROW, None, _row(id=INBOX, received_at=received_at)]


class _Rows(_Result):
    def one_or_none(self) -> Any:
        return self._row


class _Scripted(_FakeSession):
    """The shared unit-of-work fake, answering the adapter's data statements from a script."""

    def __init__(self, rows: list[Any], **options: Any) -> None:
        options.setdefault("role", "gpm_api_app")
        options.setdefault("login", "gpm_api_app")
        super().__init__(**options)
        self.rows = list(rows)
        self.data: list[tuple[str, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> Any:
        sql = str(statement)
        if any(own in sql for own in ("set_config", "current_setting", "SET TRANSACTION")):
            return super().execute(statement, params)
        self.data.append((sql, params))
        return _Rows(self.rows.pop(0))


class _Sessions:
    """Hands out the prepared sessions in order; one more than expected is a failure."""

    def __init__(self, *sessions: _Scripted) -> None:
        self.waiting = list(sessions)
        self.opened = 0

    def __call__(self) -> Any:
        self.opened += 1
        return self.waiting.pop(0)


def _provider(*sessions: _Scripted) -> tuple[PostgresResultIngress, _Sessions]:
    factory = _Sessions(*sessions)
    return PostgresResultIngress(factory, lock_timeout_ms=1_000, statement_timeout_ms=2_000), factory


def _ingest(provider: PostgresResultIngress) -> Any:
    return provider.ingest_signed_result(RAW, CTX, LISTING)


def _inserts(*sessions: _Scripted) -> int:
    return sum("INSERT INTO result_inbox" in sql for session in sessions for sql, _ in session.data)


def _assert_sanitized(error: BaseException) -> None:
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.args == ()
    shown = "".join(traceback.format_exception(error))
    assert SECRET not in shown
    assert MARKER.decode() not in shown


# -- the deadline predicate (T-D2 a) --------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "late"),
    [(timedelta(microseconds=-1), False), (timedelta(0), True), (timedelta(microseconds=1), True)],
)
def test_only_a_receipt_strictly_before_the_deadline_is_on_time(offset: timedelta, late: bool) -> None:
    assert is_late(DEADLINE + offset, DEADLINE) is late


# -- admission ------------------------------------------------------------------------


def test_a_stored_instant_before_the_deadline_is_committed_and_returned() -> None:
    session = _Scripted(_admission())

    outcome = _ingest(_provider(session)[0])

    assert outcome == Stored(INBOX, BEFORE)
    assert session.calls == ["connection", "commit", "close"]


@pytest.mark.parametrize("received_at", [DEADLINE, DEADLINE + timedelta(microseconds=1)])
def test_a_stored_instant_at_or_after_the_deadline_is_rolled_back(received_at: datetime) -> None:
    session = _Scripted(_admission(received_at))

    outcome = _ingest(_provider(session)[0])

    assert outcome == Ineligible(IneligibleReason.LATE)
    assert "commit" not in session.calls
    assert session.calls[-2:] == ["rollback", "close"]
    # The late test follows RETURNING immediately: nothing else is written or read.
    assert session.data[-1][0].startswith("INSERT INTO result_inbox")


def test_a_suppressed_conflict_that_the_fresh_probe_cannot_explain_is_not_accepted() -> None:
    session = _Scripted([LOCATOR, LISTING_LOCK, JOB_ROW, ATTEMPT_ROW, None, None, None])

    with pytest.raises(DependencyUnavailable) as caught:
        _ingest(_provider(session)[0])

    assert "commit" not in session.calls
    _assert_sanitized(caught.value)


# -- identity and fault translation ---------------------------------------------------


def test_only_the_native_api_identity_may_ingest() -> None:
    session = _Scripted(_admission(), role="gpm_manager_app", login="gpm_manager_app")

    with pytest.raises(DependencyUnavailable):
        _ingest(_provider(session)[0])

    assert session.data == []


@pytest.mark.parametrize(
    "errors",
    [
        {"connection": _db_error("08006")},
        {"body": _db_error("55P03")},
        {"close": RuntimeError(SECRET)},
    ],
    ids=["connect", "statement", "cleanup-after-abandon"],
)
def test_a_database_fault_is_the_port_dependency_error_without_detail(
    errors: dict[str, BaseException],
) -> None:
    class _Faulty(_Scripted):
        def execute(self, statement: Any, params: Any = None) -> Any:
            result = super().execute(statement, params)
            if "FROM jobs" in str(statement):
                self._step("body")
            return result

    session = _Faulty([None, None], errors=errors)  # unknown Job, empty probe

    with pytest.raises(DependencyUnavailable) as caught:
        _ingest(_provider(session)[0])

    _assert_sanitized(caught.value)


def test_a_factory_or_programming_fault_does_not_cross_the_port() -> None:
    def broken() -> Any:
        raise RuntimeError(SECRET)

    provider = PostgresResultIngress(broken, lock_timeout_ms=1_000, statement_timeout_ms=2_000)

    with pytest.raises(DependencyUnavailable) as caught:
        _ingest(provider)

    _assert_sanitized(caught.value)


def test_a_process_control_exception_is_not_swallowed() -> None:
    session = _Scripted(_admission(), errors={"commit": KeyboardInterrupt()})

    with pytest.raises(KeyboardInterrupt):
        _ingest(_provider(session)[0])


# -- COMMIT outcomes ------------------------------------------------------------------


@pytest.mark.parametrize("sqlstate", ["40001", "23505"])
def test_a_proven_rollback_is_unavailable_and_neither_reconciled_nor_resent(sqlstate: str) -> None:
    session = _Scripted(_admission(), errors={"commit": _commit_error(sqlstate)})
    provider, factory = _provider(session)

    with pytest.raises(DependencyUnavailable) as caught:
        _ingest(provider)

    assert (factory.opened, _inserts(session)) == (1, 1)
    _assert_sanitized(caught.value)


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        (_evidence(), Stored(INBOX, BEFORE)),
        (_evidence(inbox_id=UUID(int=7)), ExactDuplicate()),
        (_evidence(inbox_id=UUID(int=7), raw=b"other"), Collision()),
        (_evidence(inbox_id=UUID(int=7), job=UUID(int=9)), Collision()),
    ],
    ids=["our-row", "same-receipt-other-writer", "other-bytes", "other-binding"],
)
def test_an_unknown_commit_is_decided_from_a_fresh_read_of_durable_evidence(
    found: Any, expected: object
) -> None:
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    fresh = _Scripted([found])
    provider, factory = _provider(first, fresh)

    assert _ingest(provider) == expected

    assert (factory.opened, _inserts(first, fresh)) == (2, 1)
    assert "commit" not in fresh.calls
    ((sql, params),) = fresh.data
    assert sql.startswith("SELECT") and params == {"result_id": RESULT}


@pytest.mark.parametrize("fresh_errors", [{}, {"connection": _db_error("08006")}], ids=["absent", "unreadable"])
def test_an_unreconciled_unknown_commit_is_never_reported_durable(
    fresh_errors: dict[str, BaseException],
) -> None:
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    fresh = _Scripted([None], errors=fresh_errors)
    provider, _factory = _provider(first, fresh)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        _ingest(provider)

    assert _inserts(first, fresh) == 1
    _assert_sanitized(caught.value)


def test_a_lost_transaction_is_unknown_and_never_stored() -> None:
    session = _Scripted(_admission())
    session.ownership_lost = True
    provider, factory = _provider(session)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        _ingest(provider)

    assert factory.opened == 1
    _assert_sanitized(caught.value)


# -- cleanup is reported beside a durable COMMIT --------------------------------------


def test_a_cleanup_fault_keeps_the_known_commit_and_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    session = _Scripted(_admission(), errors={"close": RuntimeError(SECRET)})

    with caplog.at_level(logging.WARNING):
        outcome = _ingest(_provider(session)[0])

    assert outcome == Stored(INBOX, BEFORE)
    records = [r for r in caplog.records if r.getMessage() == "ingress_cleanup_not_clean"]
    assert [r.cleanup for r in records] and records[0].cleanup != "CLEAN"  # type: ignore[attr-defined]
    assert SECRET not in caplog.text and MARKER.decode() not in caplog.text


def test_a_clean_commit_logs_no_cleanup_event(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        _ingest(_provider(_Scripted(_admission()))[0])

    assert caplog.records == []


# -- authoritative cleanup reports (DEC-P2A-DB-OWNERSHIP-01) --------------------------


class _Owner:
    """An operation owner: one sink for the write, and a second one issued only on demand."""

    def __init__(self, refuse: BaseException | None = None) -> None:
        self.write: list[UowCleanupReport] = []
        self.reconcile: list[UowCleanupReport] = []
        self.issued = 0
        self.refuse = refuse

    def issue(self) -> Any:
        self.issued += 1
        if self.refuse is not None:
            raise self.refuse
        return self.reconcile.append

    def ingest(self, provider: PostgresResultIngress) -> Any:
        return provider.ingest_signed_result(
            RAW, CTX, LISTING, report=self.write.append, reconcile_report=self.issue
        )

    def counts(self) -> tuple[int, int, int]:
        return len(self.write), self.issued, len(self.reconcile)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (_admission(), Stored(INBOX, BEFORE)),
        (_admission(DEADLINE), Ineligible(IneligibleReason.LATE)),
        ([LOCATOR, LISTING_LOCK, JOB_ROW, ATTEMPT_ROW, _evidence()], ExactDuplicate()),
    ],
    ids=["committed", "late-rollback", "duplicate-rollback"],
)
def test_the_write_publishes_one_report_and_issues_no_second_sink(
    rows: list[Any], expected: object
) -> None:
    owner = _Owner()

    assert owner.ingest(_provider(_Scripted(rows))[0]) == expected

    assert owner.counts() == (1, 0, 0)


@pytest.mark.parametrize(
    ("errors", "raised"),
    [
        ({"commit": _commit_error("40001")}, DependencyUnavailable),
        ({"connection": _db_error("08006")}, DependencyUnavailable),
    ],
    ids=["proven-rollback", "no-connection"],
)
def test_a_failed_write_publishes_one_report_before_the_port_error(
    errors: dict[str, BaseException], raised: type[Exception]
) -> None:
    owner = _Owner()

    with pytest.raises(raised) as caught:
        owner.ingest(_provider(_Scripted(_admission(), errors=errors))[0])

    assert owner.counts() == (1, 0, 0)
    _assert_sanitized(caught.value)


@pytest.mark.parametrize("found", [_evidence(), None], ids=["reconciled", "unreconciled"])
def test_the_reconciliation_read_reports_to_a_sink_of_its_own(found: Any) -> None:
    owner = _Owner()
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    provider, _factory = _provider(first, _Scripted([found]))

    if found is None:
        with pytest.raises(CommitOutcomeUnknown):
            owner.ingest(provider)
    else:
        assert owner.ingest(provider) == Stored(INBOX, BEFORE)

    assert owner.counts() == (1, 1, 1)
    assert owner.write[0] is not owner.reconcile[0]


def test_the_write_report_is_published_before_the_second_sink_is_issued() -> None:
    owner = _Owner()
    seen: list[int] = []
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    provider, _factory = _provider(first, _Scripted([_evidence()]))

    def issue() -> Any:
        seen.append(len(owner.write))
        return owner.issue()

    provider.ingest_signed_result(RAW, CTX, LISTING, report=owner.write.append, reconcile_report=issue)

    assert seen == [1]


def test_a_refused_second_sink_leaves_the_commit_unknown_and_reads_nothing() -> None:
    owner = _Owner(refuse=RuntimeError(SECRET))
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    provider, factory = _provider(first)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        owner.ingest(provider)

    assert (factory.opened, owner.counts()) == (1, (1, 1, 0))
    _assert_sanitized(caught.value)


@pytest.mark.parametrize("given", ["report", "reconcile_report"])
def test_half_of_the_reporting_pair_is_refused_before_any_unit_of_work(given: str) -> None:
    owner = _Owner()
    provider, factory = _provider(_Scripted(_admission()))
    value = owner.write.append if given == "report" else owner.issue

    with pytest.raises(TypeError, match="given together"):
        provider.ingest_signed_result(RAW, CTX, LISTING, **{given: value})

    assert (factory.opened, owner.counts()) == (0, (0, 0, 0))


def test_a_process_control_exception_still_leaves_after_the_write_report() -> None:
    owner = _Owner()
    session = _Scripted(_admission(), errors={"commit": KeyboardInterrupt()})

    with pytest.raises(KeyboardInterrupt):
        owner.ingest(_provider(session)[0])

    assert owner.counts() == (1, 0, 0)


def test_an_issuer_that_returns_no_sink_reads_nothing() -> None:
    first = _Scripted(_admission(), errors={"commit": _commit_error(None)})
    provider, factory = _provider(first)
    write: list[UowCleanupReport] = []

    with pytest.raises(CommitOutcomeUnknown):
        provider.ingest_signed_result(RAW, CTX, LISTING, report=write.append, reconcile_report=lambda: None)

    assert (factory.opened, len(write)) == (1, 1)
