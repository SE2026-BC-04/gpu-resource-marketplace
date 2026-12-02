"""Database-free tests for the shared Phase 2B unit of work (``repositories/unit_of_work.py``).

A fake Session records every lifecycle call, so ownership, rollback/close and COMMIT
classification are checked deterministically (P2B_UOW_INTERFACES.md section 1).
"""

from __future__ import annotations

from typing import Any

import pytest
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    Abandon,
    Abandoned,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    RuntimeIdentity,
)
from sqlalchemy.exc import OperationalError

SECRET = "hunter2-bound-parameter"
MANAGER_APP = "gpm_manager_app"


class _PgError(Exception):
    def __init__(self, sqlstate: str | None, constraint: str | None = None) -> None:
        super().__init__(f"driver text {SECRET}")
        self.sqlstate = sqlstate
        self.diag = type("Diag", (), {"constraint_name": constraint})()


def _db_error(sqlstate: str | None, constraint: str | None = None) -> OperationalError:
    return OperationalError(f"SELECT '{SECRET}'", {"p": SECRET}, _PgError(sqlstate, constraint))


class _Result:
    def __init__(self, row: Any) -> None:
        self._row = row

    def one(self) -> Any:
        return self._row


class _FakeSession:
    def __init__(
        self,
        *,
        role: str = MANAGER_APP,
        login: str = MANAGER_APP,
        isolation: str = "read committed",
        errors: dict[str, BaseException] | None = None,
    ) -> None:
        self.identity_row = (role, login, isolation)
        self.errors = errors or {}
        self.calls: list[str] = []
        self.statements: list[tuple[str, Any]] = []
        self.isolation_requested: str | None = None
        self.autoflush = True

    def _step(self, name: str) -> None:
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]

    def connection(self, *, execution_options: dict[str, str]) -> None:
        self.isolation_requested = execution_options["isolation_level"]
        self._step("connection")

    def execute(self, statement: Any, params: Any = None) -> _Result:
        sql = str(statement)
        self.statements.append((sql, params))
        if "current_setting('transaction_isolation')" in sql:
            return _Result(self.identity_row)
        if "BODY" in sql:
            self._step("body")
        return _Result(None)

    def commit(self) -> None:
        self._step("commit")

    def rollback(self) -> None:
        self._step("rollback")

    def close(self) -> None:
        self._step("close")


def _unit(session: _FakeSession, identity: RuntimeIdentity = MANAGER_IDENTITY) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        lambda: session,  # type: ignore[arg-type, return-value]
        identity=identity,
        lock_timeout_ms=1_000,
        statement_timeout_ms=2_000,
    )


def _body(transaction: Any) -> str:
    transaction.execute("BODY")
    return "outcome"


def _assert_secret_free(error: BaseException) -> None:
    assert SECRET not in str(error)
    assert SECRET not in repr(error)
    assert error.__cause__ is None
    assert error.__suppress_context__


# -- ownership and the identity guard -------------------------------------------------


def test_write_owns_one_read_committed_session_and_commits_once() -> None:
    session = _FakeSession()

    result = _unit(session).write(_body)

    assert result == Committed("outcome")
    assert session.isolation_requested == "READ COMMITTED"
    assert session.autoflush is False
    assert session.calls == ["connection", "body", "commit", "close"]


def test_the_timeouts_are_set_locally_before_the_body_runs() -> None:
    session = _FakeSession()

    _unit(session).write(_body)

    timeouts = [params for sql, params in session.statements if "set_config(:name" in sql]
    assert timeouts == [
        {"name": "lock_timeout", "value": "1000ms"},
        {"name": "statement_timeout", "value": "2000ms"},
    ]
    assert session.statements[-1][0] == "BODY"


@pytest.mark.parametrize(
    ("identity", "role", "login"),
    [
        (MANAGER_IDENTITY, "gpm_manager_app", "gpm_manager_app"),
        (MANAGER_IDENTITY, "gpm_manager_rw", "gpm_manager_app"),
        (API_IDENTITY, "gpm_api_app", "gpm_api_app"),
        (API_IDENTITY, "gpm_api_rw", "gpm_api_app"),
    ],
)
def test_native_runtime_identities_are_accepted(identity: RuntimeIdentity, role: str, login: str) -> None:
    session = _FakeSession(role=role, login=login)

    assert _unit(session, identity).write(_body) == Committed("outcome")


@pytest.mark.parametrize(
    ("role", "login", "isolation"),
    [
        ("postgres", "postgres", "read committed"),
        ("gpm_manager_rw", "postgres", "read committed"),
        ("gpm_api_app", "gpm_api_app", "read committed"),
        ("gpm_api_rw", "gpm_manager_app", "read committed"),
        ("gpm_manager_app", "gpm_manager_app", "serializable"),
    ],
    ids=["owner", "owner-set-role", "api-login", "foreign-group", "isolation"],
)
def test_a_wrong_identity_or_isolation_fails_closed_before_the_body(
    role: str, login: str, isolation: str
) -> None:
    session = _FakeSession(role=role, login=login, isolation=isolation)

    with pytest.raises(DependencyUnavailable):
        _unit(session).write(_body)

    assert "body" not in session.calls
    assert session.calls == ["connection", "rollback", "close"]


def test_a_failed_begin_releases_the_session_and_hides_driver_text() -> None:
    session = _FakeSession(errors={"connection": _db_error("08006")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert caught.value.sqlstate == "08006"
    assert session.calls == ["connection", "rollback", "close"]
    _assert_secret_free(caught.value)


@pytest.mark.parametrize("value", [True, 0, -1, 120_001, 1.5, "100"])
@pytest.mark.parametrize("name", ["lock_timeout_ms", "statement_timeout_ms"])
def test_timeouts_must_be_bounded_integer_milliseconds(name: str, value: Any) -> None:
    limits: dict[str, Any] = {"lock_timeout_ms": 1_000, "statement_timeout_ms": 1_000, name: value}

    with pytest.raises(ValueError, match="integer milliseconds"):
        PostgresUnitOfWork(_FakeSession, identity=MANAGER_IDENTITY, **limits)


# -- rollback and close ---------------------------------------------------------------


def test_an_abandoned_body_rolls_back_and_returns_its_value_after_close() -> None:
    session = _FakeSession()

    result = _unit(session).write(lambda _transaction: Abandon("lock busy"))

    assert result == Abandoned("lock busy")
    assert session.calls == ["connection", "rollback", "close"]


def test_a_failed_statement_rolls_back_and_reports_only_sqlstate_and_constraint() -> None:
    session = _FakeSession(errors={"body": _db_error("23505", "uq_example")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert (caught.value.sqlstate, caught.value.constraint) == ("23505", "uq_example")
    assert session.calls == ["connection", "body", "rollback", "close"]
    _assert_secret_free(caught.value)


def test_a_swallowed_statement_failure_can_never_be_committed() -> None:
    session = _FakeSession(errors={"body": _db_error("55P03")})

    def swallow(transaction: Any) -> str:
        with pytest.raises(DependencyUnavailable):
            transaction.execute("BODY")
        return "pretend success"

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(swallow)

    assert caught.value.sqlstate == "55P03"
    assert "commit" not in session.calls
    assert session.calls[-2:] == ["rollback", "close"]


def test_no_statement_reaches_the_database_after_a_failure() -> None:
    session = _FakeSession(errors={"body": _db_error("40P01")})

    def retry_inside(transaction: Any) -> None:
        for _attempt in range(2):
            with pytest.raises(DependencyUnavailable):
                transaction.execute("BODY")

    with pytest.raises(DependencyUnavailable):
        _unit(session).write(retry_inside)

    assert session.calls.count("body") == 1


def test_a_programming_error_propagates_unchanged_after_rollback() -> None:
    session = _FakeSession()
    boom = KeyError("caller bug")

    def broken(_transaction: Any) -> None:
        raise boom

    with pytest.raises(KeyError) as caught:
        _unit(session).write(broken)

    assert caught.value is boom
    assert session.calls == ["connection", "rollback", "close"]


@pytest.mark.parametrize("step", ["rollback", "close"])
@pytest.mark.parametrize("cleanup_error", [_db_error("08006"), OSError("cleanup")])
def test_cleanup_never_replaces_the_exception_already_in_flight(
    step: str, cleanup_error: Exception
) -> None:
    session = _FakeSession(errors={step: cleanup_error})
    boom = KeyError("caller bug")

    def broken(_transaction: Any) -> None:
        raise boom

    with pytest.raises(KeyError) as caught:
        _unit(session).write(broken)

    assert caught.value is boom
    assert session.calls[-2:] == ["rollback", "close"]


@pytest.mark.parametrize("step", ["rollback", "close"])
def test_a_storage_fault_while_abandoning_is_reported_as_unavailable(step: str) -> None:
    session = _FakeSession(errors={step: _db_error("08006")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(lambda _transaction: Abandon("noop"))

    assert session.calls[-2:] == ["rollback", "close"]
    _assert_secret_free(caught.value)


def test_an_unexpected_cleanup_fault_before_commit_propagates() -> None:
    session = _FakeSession(errors={"close": OSError("cleanup")})

    with pytest.raises(OSError, match="cleanup"):
        _unit(session).write(lambda _transaction: Abandon("noop"))


def test_the_transaction_handle_is_dead_once_the_unit_of_work_ended() -> None:
    session = _FakeSession()
    leaked: list[Any] = []

    _unit(session).write(leaked.append)

    with pytest.raises(RuntimeError, match="not active"):
        leaked[0].execute("BODY")
    assert "body" not in session.calls


# -- COMMIT classification ------------------------------------------------------------


@pytest.mark.parametrize("sqlstate", ["23505", "23514", "40000", "40001", "40002", "40P01"])
def test_a_definite_commit_abort_is_a_typed_rolled_back_result(sqlstate: str) -> None:
    session = _FakeSession(errors={"commit": _db_error(sqlstate)})

    result = _unit(session).write(_body)

    assert result == CommitRolledBack(sqlstate, "outcome")
    assert session.calls == ["connection", "body", "commit", "rollback", "close"]


@pytest.mark.parametrize("sqlstate", ["40003", "08006", "57P01", "XX000", None])
def test_any_other_commit_failure_is_unknown_and_never_retried(sqlstate: str | None) -> None:
    session = _FakeSession(errors={"commit": _db_error(sqlstate)})

    result = _unit(session).write(_body)

    assert result == CommitUnknown(sqlstate, "outcome")
    assert session.calls.count("commit") == 1
    assert session.calls.count("body") == 1
    assert session.calls[-1] == "close"


@pytest.mark.parametrize("step", ["rollback", "close"])
@pytest.mark.parametrize("cleanup_error", [_db_error("08006"), OSError("cleanup")])
def test_cleanup_never_loses_the_evidence_of_a_commit_attempt(
    step: str, cleanup_error: Exception
) -> None:
    unknown = _FakeSession(errors={"commit": _db_error("40003"), step: cleanup_error})

    assert _unit(unknown).write(_body) == CommitUnknown("40003", "outcome")
    assert unknown.calls[-2:] == ["rollback", "close"]


@pytest.mark.parametrize("cleanup_error", [_db_error("08006"), OSError("cleanup")])
def test_a_close_fault_after_a_durable_commit_stays_committed(cleanup_error: Exception) -> None:
    session = _FakeSession(errors={"close": cleanup_error})

    assert _unit(session).write(_body) == Committed("outcome")


def test_an_interrupted_commit_propagates_after_cleanup() -> None:
    session = _FakeSession(errors={"commit": KeyboardInterrupt()})

    with pytest.raises(KeyboardInterrupt):
        _unit(session).write(_body)

    assert session.calls[-2:] == ["rollback", "close"]


@pytest.mark.parametrize(
    "result",
    [
        Committed(SECRET),
        Abandoned(SECRET),
        CommitRolledBack("40001", SECRET),
        CommitUnknown(None, SECRET),
        Abandon(SECRET),
    ],
    ids=lambda result: type(result).__name__,
)
def test_results_never_print_the_value_they_carry(result: object) -> None:
    assert SECRET not in repr(result)


# -- reads ----------------------------------------------------------------------------


def test_a_read_is_read_only_and_never_commits() -> None:
    session = _FakeSession()

    assert _unit(session).read(_body) == "outcome"

    assert any("transaction_read_only" in sql for sql, _params in session.statements)
    assert session.calls == ["connection", "body", "rollback", "close"]


def test_a_write_is_not_marked_read_only() -> None:
    session = _FakeSession()

    _unit(session).write(_body)

    assert not any("transaction_read_only" in sql for sql, _params in session.statements)


def test_a_failed_read_returns_no_partial_value() -> None:
    session = _FakeSession(errors={"body": _db_error("57014")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).read(_body)

    assert caught.value.sqlstate == "57014"
    _assert_secret_free(caught.value)


def test_a_storage_fault_while_closing_a_read_is_reported_as_unavailable() -> None:
    session = _FakeSession(errors={"close": _db_error("08006")})

    with pytest.raises(DependencyUnavailable):
        _unit(session).read(_body)


def test_a_read_cannot_ask_to_abandon() -> None:
    session = _FakeSession()

    with pytest.raises(TypeError, match="read"):
        _unit(session).read(lambda _transaction: Abandon("nothing to abandon"))

    assert session.calls[-2:] == ["rollback", "close"]
