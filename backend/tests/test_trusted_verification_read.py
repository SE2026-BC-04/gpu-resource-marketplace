"""Database-free tests for the TV2 trusted verification read provider (TV2-P2B-13).

Contract: ``result_verification/trusted_snapshot_v1.py`` (TV3) and
DEC-P2C-TRUSTED-READ-01. A fake Session scripts the rows each statement answers, so
drift between the two statements, dependency faults and cleanup faults are
deterministic. Nothing here proves SQL, grants or snapshot behaviour of PostgreSQL;
``test_trusted_verification_read_postgres.py`` does that.
"""

from __future__ import annotations

import inspect
import logging
import traceback
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from gpu_marketplace.repositories.trusted_verification_read import PostgresTrustedVerificationReadV1
from gpu_marketplace.repositories.unit_of_work import Cleanup
from gpu_marketplace.result_verification import trusted_snapshot_v1 as snapshot_module
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
    read_and_verify_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectionCodeV1,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
)
from test_trusted_snapshot_v1 import (
    ATTEMPT_ID,
    INBOX_ID,
    JOB_ID,
    K1,
    K1_ID,
    LIMITS,
    LISTING_ID,
    OTHER_ID,
    RECEIVED_AT,
    RESULT_ID,
    RETIRED_AT,
    WORKER_ID,
    public_bytes,
    signed_envelope,
)
from test_unit_of_work import SECRET, _db_error, _FakeSession
from test_unit_of_work_report import CLEAN, _PooledSession

RAW = signed_envelope()
TIMEOUTS = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 2_000}


def candidate_row(raw: bytes = RAW, **over: Any) -> SimpleNamespace:
    """What the first statement answers: state and the evidence the key_id is read from."""
    import hashlib

    values = {"state": "PENDING", "original_envelope_raw": raw, "envelope_sha256": hashlib.sha256(raw).digest()}
    values.update(over)
    return SimpleNamespace(**values)


def snapshot_row(raw: bytes = RAW, **over: Any) -> SimpleNamespace:
    """What the second statement answers: Inbox, bound context and key row of one statement."""
    values = {
        **vars(candidate_row(raw)),
        "inbox_id": INBOX_ID,
        "result_id": RESULT_ID,
        "bound_job_id": JOB_ID,
        "bound_attempt_id": ATTEMPT_ID,
        "received_at": RECEIVED_AT,
        "job_id": JOB_ID,
        "attempt_id": ATTEMPT_ID,
        "worker_id": WORKER_ID,
        "listing_id": LISTING_ID,
        "key_id": K1_ID,
        "key_worker_id": WORKER_ID,
        "public_key_raw": public_bytes(K1),
        "retired_at": None,
    }
    values.update(over)
    return SimpleNamespace(**values)


NO_KEY = {"key_id": None, "key_worker_id": None, "public_key_raw": None, "retired_at": None}


class _Rows:
    def __init__(self, row: Any) -> None:
        self._row = row

    def one_or_none(self) -> Any:
        return self._row


class ScriptedSession(_FakeSession):
    """Answers the provider's data statements from a script, in order."""

    def __init__(self, *answers: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.answers = list(answers)
        self.data: list[tuple[str, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> Any:
        sql = str(statement)
        if "result_inbox" not in sql:
            return super().execute(statement, params)
        self.statements.append((sql, params))
        self.data.append((sql, params))
        self._step(f"select{len(self.data)}")
        return _Rows(self.answers.pop(0))


def good_session(**kwargs: Any) -> ScriptedSession:
    return ScriptedSession(candidate_row(), snapshot_row(), **kwargs)


def provider(session: ScriptedSession, **over: Any) -> PostgresTrustedVerificationReadV1:
    arguments: dict[str, Any] = {**TIMEOUTS, **LIMITS}
    arguments.update(over)
    return PostgresTrustedVerificationReadV1(lambda: session, **arguments)  # type: ignore[arg-type, return-value]


def read(session: ScriptedSession) -> VerificationSnapshotV1:
    return provider(session).read_verification_snapshot(INBOX_ID)


def assert_unavailable(session: ScriptedSession) -> TrustedReadUnavailableV1:
    with pytest.raises(TrustedReadUnavailableV1) as caught:
        read(session)
    error = caught.value
    assert type(error) is TrustedReadUnavailableV1
    assert error.args == ("TRUSTED_READ_UNAVAILABLE",)
    assert error.__cause__ is None
    rendered = str(error) + repr(error) + "".join(traceback.format_exception(error))
    assert "driver text " + SECRET not in rendered
    assert str(JOB_ID) not in rendered
    return error


# --- configuration -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["lock_timeout_ms", "statement_timeout_ms", "max_bytes", "max_depth"])
def test_every_budget_is_a_required_keyword_without_default(name: str) -> None:
    parameter = inspect.signature(PostgresTrustedVerificationReadV1).parameters[name]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize("name", ["max_bytes", "max_depth"])
@pytest.mark.parametrize(("value", "error"), [(0, ValueError), (-1, ValueError), (True, TypeError), (None, TypeError)])
def test_an_unusable_parser_limit_is_refused_at_construction(name: str, value: Any, error: type) -> None:
    with pytest.raises(error):
        provider(good_session(), **{name: value})


def test_a_non_uuid_inbox_id_is_a_programming_error_before_any_session() -> None:
    session = good_session()
    with pytest.raises(TypeError):
        provider(session).read_verification_snapshot(str(INBOX_ID))  # type: ignore[arg-type]
    assert session.calls == []


# --- the unit of work ----------------------------------------------------------------


def test_one_read_only_manager_unit_of_work_that_never_commits() -> None:
    session = good_session()

    read(session)

    # The isolation level itself is the shared unit of work's duty and is tested there.
    assert session.calls == ["connection", "select1", "select2", "rollback", "close"]
    assert any("transaction_read_only" in sql for sql, _ in session.statements)
    assert all("FOR UPDATE" not in sql and "FOR SHARE" not in sql for sql, _ in session.statements)


@pytest.mark.parametrize("identity", [{"role": "gpm_api_app", "login": "gpm_api_app"}, {"login": "postgres"}])
def test_only_the_native_manager_identity_may_read(identity: dict[str, str]) -> None:
    session = good_session(**identity)
    assert_unavailable(session)
    assert session.data == []


def test_the_key_is_selected_by_the_signed_key_id_of_the_retained_bytes() -> None:
    session = good_session()

    read(session)

    assert [params for _, params in session.data] == [
        {"inbox_id": INBOX_ID},
        {"inbox_id": INBOX_ID, "key_id": K1_ID},
    ]


# --- the snapshot --------------------------------------------------------------------


def test_the_snapshot_carries_the_rows_and_verifies() -> None:
    taken = read(good_session())

    assert type(taken) is VerificationSnapshotV1
    assert (taken.inbox.inbox_id, taken.inbox.result_id, taken.inbox.received_at) == (INBOX_ID, RESULT_ID, RECEIVED_AT)
    assert (taken.inbox.bound_job_id, taken.inbox.bound_attempt_id) == (JOB_ID, ATTEMPT_ID)
    assert taken.inbox.original_envelope_raw == RAW
    context = taken.context
    assert (context.job_id, context.attempt_id, context.worker_id, context.listing_id) == (
        JOB_ID,
        ATTEMPT_ID,
        WORKER_ID,
        LISTING_ID,
    )
    assert taken.key == TrustedWorkerKeyV1(K1_ID, WORKER_ID, public_bytes(K1), None)
    result = read_and_verify_v1(provider(good_session()), INBOX_ID, **LIMITS)
    assert type(result) is VerifiedV1Receipt


def test_every_snapshot_value_comes_from_the_second_statement() -> None:
    later = RECEIVED_AT.replace(microsecond=7)
    session = ScriptedSession(candidate_row(), snapshot_row(received_at=later, listing_id=OTHER_ID))

    taken = read(session)

    assert taken.inbox.received_at == later
    assert taken.context.listing_id == OTHER_ID


def test_no_key_row_is_key_absent_and_the_verifier_answers_unknown_key() -> None:
    session = ScriptedSession(candidate_row(), snapshot_row(**NO_KEY))
    result = read_and_verify_v1(provider(session), INBOX_ID, **LIMITS)
    assert result.rejection_code is RejectionCodeV1.UNKNOWN_KEY
    assert read(ScriptedSession(candidate_row(), snapshot_row(**NO_KEY))).key is KEY_ABSENT


def test_a_key_row_of_another_worker_is_handed_over_unfiltered() -> None:
    session = ScriptedSession(candidate_row(), snapshot_row(key_worker_id=OTHER_ID))
    result = read_and_verify_v1(provider(session), INBOX_ID, **LIMITS)
    assert result.rejection_code is RejectionCodeV1.KEY_WORKER_MISMATCH


def test_a_retired_key_row_is_handed_over_with_its_retirement() -> None:
    taken = read(ScriptedSession(candidate_row(), snapshot_row(retired_at=RETIRED_AT)))
    assert taken.key.retired_at == RETIRED_AT  # type: ignore[union-attr]


# --- no snapshot ---------------------------------------------------------------------


def test_a_missing_candidate_is_unavailable_after_one_statement() -> None:
    session = ScriptedSession(None)
    assert_unavailable(session)
    assert session.calls == ["connection", "select1", "rollback", "close"]


@pytest.mark.parametrize("state", ["ACCEPTED", "REJECTED"])
def test_a_settled_candidate_is_unavailable_and_its_bytes_are_not_parsed(state: str) -> None:
    # Bytes that would be drift: a settled row must not even reach the parser.
    session = ScriptedSession(candidate_row(b"{}", state=state))
    assert_unavailable(session)
    assert len(session.data) == 1


@pytest.mark.parametrize(
    "second",
    [
        None,
        snapshot_row(state="ACCEPTED"),
        snapshot_row(state="REJECTED"),
        snapshot_row(signed_envelope(key_id=str(OTHER_ID))),
        snapshot_row(envelope_sha256=bytes(32)),
    ],
    ids=["gone", "accepted", "rejected", "other-bytes", "other-hash"],
)
def test_drift_between_the_two_statements_fails_closed(second: Any) -> None:
    session = ScriptedSession(candidate_row(), second)
    assert_unavailable(session)
    assert session.calls[-2:] == ["rollback", "close"]


def test_a_pending_row_without_result_id_is_never_verified_and_raises_an_alert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = ScriptedSession(candidate_row(), snapshot_row(result_id=None))

    with caplog.at_level(logging.ERROR):
        assert_unavailable(session)

    alerts = [record for record in caplog.records if record.getMessage() == "trusted_read_invariant_break"]
    assert len(alerts) == 1
    assert alerts[0].levelno == logging.ERROR
    assert str(INBOX_ID) not in caplog.text and str(JOB_ID) not in caplog.text


@pytest.mark.parametrize(
    "over",
    [{"received_at": datetime(2026, 10, 18)}, {"worker_id": None}, {"public_key_raw": None}],
    ids=["naive-time", "no-worker", "no-key-material"],
)
def test_a_row_the_consumer_types_cannot_hold_is_unreadable(over: dict[str, Any]) -> None:
    assert_unavailable(ScriptedSession(candidate_row(), snapshot_row(**over)))


@pytest.mark.parametrize("step", ["connection", "select1", "select2"])
@pytest.mark.parametrize("sqlstate", ["42501", "57014", "08006", None])
def test_a_dependency_failure_is_unavailable_and_never_key_absent(step: str, sqlstate: str | None) -> None:
    session = good_session(errors={step: _db_error(sqlstate)})
    error = assert_unavailable(session)
    assert error.uow_cleanup is Cleanup.CLEAN  # type: ignore[attr-defined]
    assert session.calls[-1] == "close"


@pytest.mark.parametrize(
    ("raw", "stored_hash", "fault"),
    [(b"{}", None, ParserDriftError), (RAW, bytes(32), EvidenceIntegrityError)],
    ids=["parser-drift", "hash-mismatch"],
)
def test_a_fault_of_the_key_id_read_stays_that_fault_after_release(
    raw: bytes, stored_hash: bytes | None, fault: type
) -> None:
    over = {} if stored_hash is None else {"envelope_sha256": stored_hash}
    session = ScriptedSession(candidate_row(raw, **over))

    with pytest.raises(fault) as caught:
        read(session)

    assert caught.value.uow_cleanup is Cleanup.CLEAN
    assert session.calls == ["connection", "select1", "rollback", "close"]


@pytest.mark.parametrize(
    ("errors", "cleanup"),
    [({}, Cleanup.CLEAN), ({"close": _db_error("08006")}, Cleanup.UNRESOLVED)],
    ids=["clean", "close-fault"],
)
def test_lost_transaction_ownership_is_unavailable_and_carries_no_snapshot(
    errors: dict[str, BaseException], cleanup: Cleanup
) -> None:
    session = good_session(errors=errors)
    session.ownership_lost = True

    error = assert_unavailable(session)

    # The unit of work's error holds the read value; nothing may lead back to it.
    assert error.__context__ is None
    assert error.uow_cleanup is cleanup  # type: ignore[attr-defined]
    assert "commit" not in session.calls


def test_an_ownership_check_that_cannot_run_is_unavailable() -> None:
    assert_unavailable(good_session(errors={"ownership": _db_error("08006")}))


# --- cleanup -------------------------------------------------------------------------


def test_release_is_complete_before_the_verifier_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    session = good_session()
    seen: list[list[str]] = []
    real = snapshot_module.verify_signed_result_v1

    def spy(raw: bytes, **kwargs: Any) -> Any:
        seen.append(list(session.calls))
        return real(raw, **kwargs)

    monkeypatch.setattr(snapshot_module, "verify_signed_result_v1", spy)

    read_and_verify_v1(provider(session), INBOX_ID, **LIMITS)

    assert seen == [["connection", "select1", "select2", "rollback", "close"]]


@pytest.mark.parametrize(
    ("errors", "cleanup"),
    [
        ({"rollback": _db_error("08006")}, Cleanup.INVALIDATED),
        # The rollback already returned the connection to the pool, so nothing can show a release.
        ({"close": _db_error("08006")}, Cleanup.UNRESOLVED),
        ({"rollback": _db_error("08006"), "invalidate": RuntimeError("no")}, Cleanup.UNRESOLVED),
    ],
    ids=["rollback", "close", "invalidate"],
)
def test_a_cleanup_failure_gives_no_snapshot_and_reports_the_cleanup(
    errors: dict[str, BaseException], cleanup: Cleanup
) -> None:
    session = good_session(errors=errors)
    error = assert_unavailable(session)
    assert error.uow_cleanup is cleanup  # type: ignore[attr-defined]
    assert "close" in session.calls


# --- cleanup report forwarding (DEC-P2A-DB-OWNERSHIP-01) ---------------------------------


class ReportingSession(ScriptedSession, _PooledSession):
    """Scripted rows over a fake pool checkout, so the unit of work can attest the release."""


def test_the_report_is_an_optional_keyword() -> None:
    found = inspect.signature(PostgresTrustedVerificationReadV1.read_verification_snapshot).parameters["report"]
    assert (found.kind, found.default) == (inspect.Parameter.KEYWORD_ONLY, None)


def test_a_read_publishes_its_cleanup_report_once() -> None:
    published: list[Any] = []

    snapshot = provider(ReportingSession(candidate_row(), snapshot_row())).read_verification_snapshot(
        INBOX_ID, report=published.append
    )

    assert (type(snapshot), published) == (VerificationSnapshotV1, [CLEAN])


@pytest.mark.parametrize(
    ("session", "raised"),
    [
        (lambda: ReportingSession(errors={"select1": _db_error("57014")}), TrustedReadUnavailableV1),
        (lambda: ReportingSession(None), TrustedReadUnavailableV1),
        (lambda: ReportingSession(candidate_row(envelope_sha256=bytes(32))), EvidenceIntegrityError),
    ],
)
def test_a_read_without_a_snapshot_still_publishes_one_report(session: Any, raised: type) -> None:
    published: list[Any] = []
    with pytest.raises(raised):
        provider(session()).read_verification_snapshot(INBOX_ID, report=published.append)
    assert published == [CLEAN]
