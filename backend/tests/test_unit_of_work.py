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
    Cleanup,
    Committed,
    CommitRolledBack,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    RuntimeIdentity,
    StatementRefused,
    TransactionOwnershipLost,
)
from sqlalchemy import DDL, column, delete, insert, literal, select, table, text, union, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, OperationalError

SECRET = "hunter2-bound-parameter"
MANAGER_APP = "gpm_manager_app"
BODY = text("SELECT BODY")
PROBE = table("probe", column("id"))


class _PgError(Exception):
    def __init__(self, sqlstate: str | None, constraint: str | None = None) -> None:
        super().__init__(f"driver text {SECRET}")
        self.sqlstate = sqlstate
        self.diag = type("Diag", (), {"constraint_name": constraint})()


def _db_error(sqlstate: str | None, constraint: str | None = None) -> OperationalError:
    return OperationalError(f"SELECT '{SECRET}'", {"p": SECRET}, _PgError(sqlstate, constraint))


def _commit_error(sqlstate: str | None) -> OperationalError:
    """What SQLAlchemy raises when the driver's COMMIT itself fails: no statement attached."""
    return OperationalError(None, None, _PgError(sqlstate))


class _Result:
    def __init__(self, row: Any) -> None:
        self._row = row

    def one(self) -> Any:
        return self._row

    def scalar_one(self) -> Any:
        return self._row


class _FakeDriver:
    def __init__(self) -> None:
        self.closed = False
        self.autocommit = False


class _FakeProxy:
    """The pool checkout; ``is_valid`` until it is returned or discarded."""

    def __init__(self, owner: _FakeConnection) -> None:
        self._owner = owner
        self.dbapi_connection = _FakeDriver()
        self.leaks = False

    @property
    def is_valid(self) -> bool:
        return self.leaks or not (self._owner.closed or self._owner.invalidated)


class _FakeConnection:
    """The Connection checked out for one unit of work; ``closed`` once returned to the pool."""

    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.closed = False
        self.invalidated = False
        self.connection = _FakeProxy(self)

    def invalidate(self) -> None:
        assert not self.closed, "a connection already returned to the pool must not be touched"
        self._session._step("invalidate")
        record = getattr(self.connection, "_connection_record", None)
        if record is not None:
            record.invalidate()
        self.invalidated = True
        self.connection.dbapi_connection.closed = True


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
        self.autoflush = True
        self.held = _FakeConnection(self)
        self.bind: Any = None
        self.new: tuple[Any, ...] = ()
        self.identity_map: dict[Any, Any] = {}
        self.active = False
        self.ownership_lost = False
        self._marker: str | None = None

    def _step(self, name: str) -> None:
        if name != "ownership" or name in self.errors:
            self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]

    def in_transaction(self) -> bool:
        return self.active

    def connection(self) -> _FakeConnection:
        self._step("connection")
        return self.held

    def execute(self, statement: Any, params: Any = None) -> _Result:
        sql = str(statement)
        self.statements.append((sql, params))
        if "current_setting('transaction_isolation')" in sql:
            return _Result(self.identity_row)
        if "set_config('gpm.uow_marker'" in sql:
            self._marker = params["marker"]
        if "current_setting('gpm.uow_marker'" in sql:
            self._step("ownership")
            return _Result("" if self.ownership_lost else self._marker)
        if "BODY" in sql:
            self._step("body")
        return _Result(None)

    def commit(self) -> None:
        self._step("commit")
        self.held.closed = True

    def rollback(self) -> None:
        self._step("rollback")
        self.held.closed = True

    def close(self) -> None:
        self._step("close")
        self.held.closed = True


def _unit(session: _FakeSession, identity: RuntimeIdentity = MANAGER_IDENTITY) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        lambda: session,  # type: ignore[arg-type, return-value]
        identity=identity,
        lock_timeout_ms=1_000,
        statement_timeout_ms=2_000,
    )


def _body(transaction: Any) -> str:
    transaction.execute(BODY)
    return "outcome"


def _lifecycle(session: _FakeSession) -> list[str]:
    return [call for call in session.calls if call != "invalidate"]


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
    assert session.statements[0][0] == "SET TRANSACTION ISOLATION LEVEL READ COMMITTED"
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
    sent = [sql for sql, _params in session.statements]
    assert sent.index("SELECT BODY") > max(i for i, sql in enumerate(sent) if "set_config(:name" in sql)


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
            transaction.execute(BODY)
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
                transaction.execute(BODY)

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
    assert _lifecycle(session)[-2:] == ["rollback", "close"]


@pytest.mark.parametrize("step", ["rollback", "close"])
def test_a_storage_fault_while_abandoning_is_reported_as_unavailable(step: str) -> None:
    session = _FakeSession(errors={step: _db_error("08006")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(lambda _transaction: Abandon("noop"))

    assert _lifecycle(session)[-2:] == ["rollback", "close"]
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
        leaked[0].execute(BODY)
    assert "body" not in session.calls


# -- COMMIT classification ------------------------------------------------------------


@pytest.mark.parametrize("sqlstate", ["23505", "23514", "40000", "40001", "40002", "40P01"])
def test_a_definite_commit_abort_is_a_typed_rolled_back_result(sqlstate: str) -> None:
    session = _FakeSession(errors={"commit": _commit_error(sqlstate)})

    result = _unit(session).write(_body)

    assert result == CommitRolledBack(sqlstate, "outcome")
    assert session.calls == ["connection", "body", "commit", "rollback", "close"]


@pytest.mark.parametrize("sqlstate", ["40003", "08006", "57P01", "XX000", None])
def test_any_other_commit_failure_is_unknown_and_never_retried(sqlstate: str | None) -> None:
    session = _FakeSession(errors={"commit": _commit_error(sqlstate)})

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
    unknown = _FakeSession(errors={"commit": _commit_error("40003"), step: cleanup_error})

    result = _unit(unknown).write(_body)

    assert isinstance(result, CommitUnknown)
    assert (result.sqlstate, result.intended) == ("40003", "outcome")
    assert result.cleanup is not Cleanup.CLEAN
    assert _lifecycle(unknown)[-2:] == ["rollback", "close"]


@pytest.mark.parametrize("cleanup_error", [_db_error("08006"), OSError("cleanup")])
def test_a_close_fault_after_a_durable_commit_stays_committed(cleanup_error: Exception) -> None:
    session = _FakeSession(errors={"close": cleanup_error})

    result = _unit(session).write(_body)

    # Durable, but the release cannot be shown: never presented as a clean cleanup.
    assert result == Committed("outcome", Cleanup.UNRESOLVED)
    assert "invalidate" not in session.calls


def test_an_interrupted_commit_propagates_after_cleanup() -> None:
    session = _FakeSession(errors={"commit": KeyboardInterrupt()})

    with pytest.raises(KeyboardInterrupt):
        _unit(session).write(_body)

    assert session.calls[-2:] == ["rollback", "close"]


# -- cleanup is reported separately from the outcome ----------------------------------


@pytest.mark.parametrize(
    ("sqlstate", "kind"), [("40001", CommitRolledBack), ("40003", CommitUnknown)]
)
def test_a_failed_rollback_after_a_failed_commit_invalidates_the_held_connection(
    sqlstate: str, kind: type
) -> None:
    session = _FakeSession(errors={"commit": _commit_error(sqlstate), "rollback": _db_error("08006")})

    result = _unit(session).write(_body)

    assert result == kind(sqlstate, "outcome", Cleanup.INVALIDATED)
    assert session.calls == ["connection", "body", "commit", "rollback", "invalidate", "close"]


def test_a_failed_invalidation_leaves_the_cleanup_unresolved() -> None:
    session = _FakeSession(
        errors={
            "commit": _commit_error("40003"),
            "rollback": _db_error("08006"),
            "invalidate": OSError("invalidate"),
            "close": _db_error("08006"),
        }
    )

    assert _unit(session).write(_body) == CommitUnknown("40003", "outcome", Cleanup.UNRESOLVED)


@pytest.mark.parametrize(
    ("errors", "expected"),
    [
        ({}, Cleanup.CLEAN),
        ({"rollback": _db_error("08006")}, Cleanup.INVALIDATED),
        ({"rollback": _db_error("08006"), "invalidate": OSError("x")}, Cleanup.UNRESOLVED),
    ],
    ids=["clean", "invalidated", "unresolved"],
)
def test_a_statement_failure_reports_its_cleanup(
    errors: dict[str, BaseException], expected: Cleanup
) -> None:
    session = _FakeSession(errors={"body": _db_error("23505"), **errors})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert caught.value.sqlstate == "23505"
    assert caught.value.uow_cleanup is expected


@pytest.mark.parametrize("run", ["abandon", "read"])
def test_a_cleanup_fault_without_a_commit_is_raised_with_its_status(run: str) -> None:
    session = _FakeSession(errors={"rollback": _db_error("08006")})
    unit = _unit(session)

    with pytest.raises(DependencyUnavailable) as caught:
        if run == "read":
            unit.read(_body)
        else:
            unit.write(lambda _transaction: Abandon("noop"))

    assert caught.value.uow_cleanup is Cleanup.INVALIDATED


@pytest.mark.parametrize(
    ("path", "boom"),
    [("body", KeyError("caller bug")), ("body", KeyboardInterrupt()), ("commit", KeyboardInterrupt())],
    ids=["body-bug", "body-interrupt", "commit-interrupt"],
)
def test_a_propagating_error_carries_the_cleanup_status(path: str, boom: BaseException) -> None:
    session = _FakeSession(errors={path: boom, "rollback": _db_error("08006")})

    with pytest.raises(type(boom)) as caught:
        _unit(session).write(_body)

    assert caught.value is boom
    assert caught.value.uow_cleanup is Cleanup.INVALIDATED  # type: ignore[attr-defined]


def test_a_cleanup_fault_before_any_connection_was_held_is_unresolved() -> None:
    session = _FakeSession(errors={"connection": _db_error("08006"), "close": _db_error("08006")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED
    assert "invalidate" not in session.calls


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


# -- transaction ownership (DB-R04) ---------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        text("ROLLBACK"),
        text("  commit"),
        text("END"),
        text("ABORT"),
        text("BEGIN"),
        text("START TRANSACTION"),
        text("SAVEPOINT s"),
        text("RELEASE SAVEPOINT s"),
        text("ROLLBACK TO SAVEPOINT s"),
        text("PREPARE TRANSACTION 'x'"),
        text("COMMIT PREPARED 'x'"),
        text("SET TRANSACTION READ WRITE"),
        text("SET ROLE postgres"),
        text("DO $$ BEGIN COMMIT; END $$"),
        text("CALL commits()"),
        text("SELECT 1; COMMIT"),
        text("SELECTCOMMIT"),
        text("/* SELECT */ COMMIT"),
        text("COMMIT").columns(column("x")),
        DDL("COMMIT"),
        "SELECT 1",
    ],
    ids=str,
)
def test_a_statement_outside_the_boundary_is_never_sent_nor_committed(statement: Any) -> None:
    session = _FakeSession()
    sent_before: list[int] = []

    def swallow(transaction: Any) -> str:
        sent_before.append(len(session.statements))
        with pytest.raises(StatementRefused):
            transaction.execute(statement)
        with pytest.raises(StatementRefused):
            transaction.execute(BODY)
        sent_before.append(len(session.statements))
        return "pretend success"

    with pytest.raises(StatementRefused) as caught:
        _unit(session).write(swallow)

    assert sent_before[0] == sent_before[1]
    assert "commit" not in session.calls
    assert session.calls[-2:] == ["rollback", "close"]
    assert caught.value.uow_cleanup is Cleanup.CLEAN


@pytest.mark.parametrize(
    "statement",
    [
        text("SELECT :id"),
        text("\n  insert INTO probe (id) VALUES (:id)"),
        text("UPDATE probe SET id = :id"),
        text("DELETE FROM probe WHERE id = :id"),
        text("WITH x AS (SELECT :id AS id) SELECT id FROM x"),
        text("SELECT :id AS id").columns(column("id")),
        select(literal(1)),
        union(select(literal(1)), select(literal(2))),
        insert(PROBE).values(id=1),
        update(PROBE).values(id=2),
        delete(PROBE),
    ],
    ids=str,
)
def test_data_statements_and_ctes_are_accepted(statement: Any) -> None:
    session = _FakeSession()

    assert isinstance(_unit(session).write(lambda tx: tx.execute(statement) and None), Committed)


@pytest.mark.parametrize("path", ["write", "abandon", "read"])
def test_a_transaction_that_was_ended_under_the_unit_of_work_is_never_committed(path: str) -> None:
    session = _FakeSession()

    def escape(_transaction: Any) -> Any:
        session.ownership_lost = True
        return Abandon(SECRET) if path == "abandon" else SECRET

    unit = _unit(session)
    with pytest.raises(TransactionOwnershipLost) as caught:
        unit.read(escape) if path == "read" else unit.write(escape)

    assert "commit" not in session.calls
    assert session.calls[-2:] == ["rollback", "close"]
    assert caught.value.intended == SECRET
    assert SECRET not in repr(caught.value) + str(caught.value)
    assert caught.value.uow_cleanup is Cleanup.CLEAN


def test_ownership_that_cannot_be_checked_means_no_commit_was_attempted() -> None:
    session = _FakeSession(errors={"ownership": _db_error("08006")})

    with pytest.raises(DependencyUnavailable):
        _unit(session).write(_body)

    assert "commit" not in session.calls


@pytest.mark.parametrize("problem", ["active", "pending", "loaded", "external-connection"])
def test_a_session_that_is_not_fresh_is_refused_and_left_alone(problem: str) -> None:
    session = _FakeSession()
    if problem == "active":
        session.active = True
    elif problem == "pending":
        session.new = (object(),)
    elif problem == "loaded":
        session.identity_map = {"key": object()}
    else:
        session.bind = Connection.__new__(Connection)

    with pytest.raises(DependencyUnavailable):
        _unit(session).write(_body)

    assert session.calls == []
    assert session.statements == []


def test_an_autocommit_connection_is_refused_before_any_statement() -> None:
    session = _FakeSession()
    session.held.connection.dbapi_connection.autocommit = True

    with pytest.raises(DependencyUnavailable):
        _unit(session).write(_body)

    assert session.statements == []
    assert session.calls == ["connection", "rollback", "close"]


# -- abnormal COMMIT failures (DB-R05) ------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(SECRET),
        OSError(SECRET),
        _db_error("23505"),
        IntegrityError("SELECT 1", {}, _PgError("23505")),
    ],
    ids=["hook", "driver", "statement-in-commit", "hook-integrity"],
)
def test_a_failure_not_raised_by_the_commit_itself_never_proves_a_rollback(error: Exception) -> None:
    session = _FakeSession(errors={"commit": error})

    result = _unit(session).write(_body)

    assert result == CommitUnknown(None, "outcome")
    assert session.calls == ["connection", "body", "commit", "rollback", "close"]


@pytest.mark.parametrize("boom", [KeyboardInterrupt(), SystemExit(3)], ids=["interrupt", "exit"])
def test_process_control_during_commit_propagates_with_the_unknown_outcome(boom: BaseException) -> None:
    session = _FakeSession(errors={"commit": boom})

    with pytest.raises(type(boom)) as caught:
        _unit(session).write(_body)

    assert caught.value is boom
    assert caught.value.uow_commit == CommitUnknown(None, "outcome")  # type: ignore[attr-defined]
    assert session.calls.count("commit") == 1


@pytest.mark.parametrize(
    ("commit_error", "step", "outcome"),
    [
        (None, "close", Committed("outcome", Cleanup.UNRESOLVED)),
        (_commit_error("40003"), "close", CommitUnknown("40003", "outcome", Cleanup.UNRESOLVED)),
        (_commit_error("40001"), "rollback", CommitRolledBack("40001", "outcome", Cleanup.UNRESOLVED)),
    ],
    ids=["committed", "unknown", "rolled-back"],
)
def test_an_interrupted_cleanup_keeps_the_commit_outcome(
    commit_error: Exception | None, step: str, outcome: Any
) -> None:
    errors: dict[str, BaseException] = {step: KeyboardInterrupt()}
    if commit_error is not None:
        errors["commit"] = commit_error
    if step == "rollback":
        errors["close"] = _db_error("08006")
    session = _FakeSession(errors=errors)

    with pytest.raises(KeyboardInterrupt) as caught:
        _unit(session).write(_body)

    assert caught.value.uow_commit == outcome  # type: ignore[attr-defined]
    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED  # type: ignore[attr-defined]
    assert _lifecycle(session)[-1] == "close"


@pytest.mark.parametrize("path", ["body", "abandon"])
def test_an_interrupted_rollback_still_closes_and_keeps_the_primary_error(path: str) -> None:
    errors: dict[str, BaseException] = {"rollback": KeyboardInterrupt()}
    boom = KeyError("caller bug")
    session = _FakeSession(errors=errors)

    def run(_transaction: Any) -> Any:
        if path == "body":
            raise boom
        return Abandon("noop")

    with pytest.raises(KeyboardInterrupt) as caught:
        _unit(session).write(run)

    assert _lifecycle(session)[-1] == "close"
    assert caught.value.uow_cleanup is Cleanup.INVALIDATED  # type: ignore[attr-defined]
    assert getattr(caught.value, "uow_primary", None) is (boom if path == "body" else None)


# -- approved identities only (DB-R06) ------------------------------------------------


@pytest.mark.parametrize(
    "identity",
    [
        RuntimeIdentity("postgres", frozenset({"postgres"})),
        RuntimeIdentity("gpm_manager_app", frozenset({"gpm_manager_app", "postgres"})),
        RuntimeIdentity("gpm_manager_app", API_IDENTITY.roles),
    ],
    ids=["owner", "widened", "mismatched"],
)
def test_a_caller_made_identity_is_rejected(identity: RuntimeIdentity) -> None:
    with pytest.raises(ValueError, match="approved runtime identity"):
        _unit(_FakeSession(), identity)


# -- release evidence (DB-R07) --------------------------------------------------------


def test_a_discarded_driver_is_not_enough_when_the_session_did_not_close() -> None:
    session = _FakeSession(errors={"body": _db_error("23505"), "rollback": _db_error("08006"), "close": _db_error("08006")})

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert session.held.connection.dbapi_connection.closed
    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED


def test_a_discarded_driver_is_not_enough_while_the_pool_checkout_is_still_valid() -> None:
    session = _FakeSession(errors={"body": _db_error("23505"), "rollback": _db_error("08006")})
    session.held.connection.leaks = True

    with pytest.raises(DependencyUnavailable) as caught:
        _unit(session).write(_body)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED
