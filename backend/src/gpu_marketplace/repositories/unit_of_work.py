"""Shared Phase 2B unit of work (TV2-P2B-09 foundation).

Implements the contract common to every port, ``P2B_UOW_INTERFACES.md`` section 1:
one logical transaction is one UoW and one ``Session``, created and closed inside one
synchronous call; the native runtime identity and ``READ COMMITTED`` are verified before
any work; a COMMIT is classified from PostgreSQL's answer to it and is never retried here.

The module holds no business statement. A port adapter passes a function that runs its
statements on a :class:`Transaction` and maps what comes back into its own typed outcome:

* :meth:`PostgresUnitOfWork.write` returns ``Committed``, ``Abandoned`` (the body asked
  for a rollback), ``CommitRolledBack`` or ``CommitUnknown``, always after cleanup has
  been attempted. ``CommitUnknown`` must be reconciled from database state, never resent.
* :meth:`PostgresUnitOfWork.read` runs a read-only transaction that is never committed.
* A failed begin or statement raises :class:`DependencyUnavailable` carrying only the
  SQLSTATE and constraint name, so an adapter can recognise ``55P03`` (lock busy),
  ``40001``/``40P01`` (whole-UoW retry with its own finite budget) or a named constraint.
* Programming errors raised by the body propagate unchanged after rollback and close.

Transaction ownership. The Session must be fresh: one already in a transaction, holding
objects or bound to an external ``Connection`` is refused and left untouched, and so is a
connection in driver autocommit. :meth:`Transaction.execute` accepts SQLAlchemy ``select``,
``insert``, ``update`` and ``delete`` constructs and textual SQL that is a single statement
(no ``;``) starting with ``SELECT``, ``INSERT``, ``UPDATE``, ``DELETE`` or ``WITH``;
anything else raises :class:`StatementRefused` without being sent and poisons the unit of
work. As a backstop a transaction-local marker is read back when the body returns: if the
transaction was ended or replaced, :class:`TransactionOwnershipLost` is raised, nothing is
reported as committed and what the body made durable is unknown.

Consumer review checklist. This is a boundary for trusted internal adapters, not an SQL
sandbox (``DEC-P2B-PARALLEL-DELIVERY-01``). A production adapter is acceptable only if its
review confirms that it:

* sends reviewed, parameterized data statements;
* embeds no transaction-control fragment, including inside a construct, and calls no
  function that changes the session or the transaction (such as ``set_config``);
* installs no Session or engine hook that acquires a connection of its own, commits, rolls
  back or otherwise changes who owns the transaction.

Known residual. The statement boundary does not enforce that list. The marker is read after
the body has returned, so it can detect but cannot undo an unauthorized commit made inside
the body, and a body that raises is not checked, so the list also bounds what its error
means. Do not try to close this gap with a general SQL parser.

COMMIT outcome. Only an error PostgreSQL returned for the COMMIT itself can give
``CommitRolledBack``. Any other failure during the COMMIT, including one carrying a
class 23 SQLSTATE from a statement or hook, gives ``CommitUnknown``. A process-control
exception (``KeyboardInterrupt``, ``SystemExit``) propagates after cleanup and carries the
result as ``uow_commit``.

Cleanup is reported separately, as :class:`Cleanup`: on every returned result as
``cleanup`` and on every exception leaving an owned Session as ``uow_cleanup``. A cleanup
fault never changes what is known about the COMMIT. A result that carries anything but
``CLEAN`` must not be counted as a successful release by whoever owns the call.
``INVALIDATED`` is reported when a step failed and afterwards the driver connection is
observed closed, the Session closed and the pool proxy no longer valid; everything short of
that is ``UNRESOLVED``. If cleanup itself is interrupted, the remaining steps still run and
the interrupt propagates with the result (``uow_commit``) or the error already in flight
(``uow_primary``).

What cleanup values do not prove. ``Cleanup``, ``cleanup``, ``uow_cleanup`` and
``uow_commit`` are not authoritative proof that a database reservation may be released. A
failed pool check-in can leave the slot checked out while this module reports
``INVALIDATED``, so that value does not mean the pool slot returned, and an error raised
before any checkout reads ``CLEAN`` by default. Managed production database integration
waits for the authoritative per-operation evidence of ``DEC-P2A-DB-OWNERSHIP-01``, which
extends this unit of work: there is no second unit of work or ledger.

No driver text, SQL, parameter or carried value appears in messages, logs or reprs.
Adapters must not perform network I/O or wait on other work inside the body.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, TypeVar

from sqlalchemy import CompoundSelect, Delete, Insert, Select, TextClause, TextualSelect, Update, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session

from gpu_marketplace.repositories.commit_outcome import is_definite_commit_rollback

logger = logging.getLogger(__name__)

T = TypeVar("T")

_MAX_TIMEOUT_MS = 120_000

_ISOLATION_SQL = text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
_IDENTITY_SQL = text(
    "SELECT current_user, session_user, current_setting('transaction_isolation')"
)
_SET_LOCAL_SQL = text("SELECT set_config(:name, :value, true)")
_SET_MARKER_SQL = text("SELECT set_config('gpm.uow_marker', :marker, true)")
_MARKER_SQL = text("SELECT current_setting('gpm.uow_marker', true)")
_READ_ONLY_SQL = text("SELECT set_config('transaction_read_only', 'on', true)")

# With no ``;`` there is one statement, and none starting this way controls a transaction.
_DATA_STATEMENT = re.compile(r"\s*(select|insert|update|delete|with)\b", re.IGNORECASE)


class Cleanup(StrEnum):
    """What is known about the Session and connection once the call has ended.

    Not proof of release: see the module docstring.
    """

    CLEAN = "CLEAN"  # rollback (where needed) and close succeeded
    INVALIDATED = "INVALIDATED"  # a step failed; driver closed, Session closed, proxy invalid
    UNRESOLVED = "UNRESOLVED"  # a step failed and release cannot be shown


class DependencyUnavailable(Exception):
    """The database could not complete the unit of work; no COMMIT was attempted."""

    def __init__(self, *, sqlstate: str | None = None, constraint: str | None = None) -> None:
        super().__init__("database dependency unavailable")
        self.sqlstate = sqlstate
        self.constraint = constraint
        self.uow_cleanup = Cleanup.CLEAN


class StatementRefused(Exception):
    """The body asked for something outside the statement boundary. It was never sent."""

    def __init__(self) -> None:
        super().__init__("statement is outside the unit-of-work boundary")
        self.uow_cleanup = Cleanup.CLEAN


class TransactionOwnershipLost(Exception):
    """The body ended or replaced the owned transaction. What it made durable is unknown.

    ``intended`` is only what to reconcile. Never retry on this error.
    """

    def __init__(self, intended: Any) -> None:
        super().__init__("the unit of work no longer owns its transaction; durability is unknown")
        self.intended = intended
        self.uow_cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class RuntimeIdentity:
    """The native login (``session_user``) and the roles it may act as (``current_user``)."""

    login: str
    roles: frozenset[str]


MANAGER_IDENTITY = RuntimeIdentity(
    "gpm_manager_app", frozenset({"gpm_manager_app", "gpm_manager_rw"})
)
API_IDENTITY = RuntimeIdentity("gpm_api_app", frozenset({"gpm_api_app", "gpm_api_rw"}))
_APPROVED_IDENTITIES = (API_IDENTITY, MANAGER_IDENTITY)


@dataclass(frozen=True, slots=True)
class Abandon(Generic[T]):
    """Returned by a write body to roll back and still hand ``value`` to the caller."""

    value: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class Committed(Generic[T]):
    """The COMMIT is durable, whatever ``cleanup`` says."""

    value: T = field(repr=False)
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class Abandoned(Generic[T]):
    """Rolled back and closed without a fault; a cleanup fault raises instead."""

    value: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class CommitRolledBack(Generic[T]):
    """PostgreSQL proved the COMMIT failed. ``intended`` was never made durable."""

    sqlstate: str
    intended: T = field(repr=False)
    cleanup: Cleanup = Cleanup.CLEAN


@dataclass(frozen=True, slots=True)
class CommitUnknown(Generic[T]):
    """The COMMIT may or may not be durable. ``intended`` is only what to reconcile."""

    sqlstate: str | None
    intended: T = field(repr=False)
    cleanup: Cleanup = Cleanup.CLEAN


WriteResult = Committed[T] | Abandoned[T] | CommitRolledBack[T] | CommitUnknown[T]


class Transaction:
    """Data statements for one body. It cannot commit, roll back or outlive its UoW."""

    def __init__(self, session: Session) -> None:
        self._session: Session | None = session
        self._failure: tuple[str | None, str | None] | None = None
        self._refused = False

    def execute(self, statement: Any, parameters: Mapping[str, Any] | None = None) -> Any:
        if self._session is None:
            raise RuntimeError("Unit of work is not active")
        self._raise_if_failed()
        if not _is_data_statement(statement):
            self._refused = True
            logger.error("uow_statement_refused")
            raise StatementRefused()
        try:
            return self._session.execute(statement, parameters)
        except SQLAlchemyError as error:
            self._failure = (_sqlstate(error), _constraint(error))
            raise _unavailable("uow_statement_failed", error) from None

    def _raise_if_failed(self) -> None:
        # PostgreSQL answers COMMIT of an aborted transaction with a silent rollback, so a
        # body that swallowed a failure or a refusal must never reach COMMIT.
        if self._refused:
            raise StatementRefused() from None
        if self._failure is not None:
            sqlstate, constraint = self._failure
            raise DependencyUnavailable(sqlstate=sqlstate, constraint=constraint) from None

    def _end(self) -> None:
        self._session = None


class PostgresUnitOfWork:
    """Runs each call in a fresh restricted-role ``READ COMMITTED`` Session.

    ``sessions`` must connect as the native login of ``identity``, never as an owner, and
    ``identity`` is one of ``API_IDENTITY`` or ``MANAGER_IDENTITY``. Timeouts are required:
    their values belong to the runtime budget, not to this module.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        identity: RuntimeIdentity,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        if identity not in _APPROVED_IDENTITIES:
            raise ValueError("identity must be an approved runtime identity")
        for value in (lock_timeout_ms, statement_timeout_ms):
            if type(value) is not int or not 1 <= value <= _MAX_TIMEOUT_MS:
                raise ValueError(
                    f"timeouts must be integer milliseconds in [1, {_MAX_TIMEOUT_MS}]"
                )
        self._sessions = sessions
        self._identity = identity
        self._timeouts = (
            ("lock_timeout", f"{lock_timeout_ms}ms"),
            ("statement_timeout", f"{statement_timeout_ms}ms"),
        )

    def read(self, work: Callable[[Transaction], T]) -> T:
        """Run ``work`` read-only and return its value after a clean release."""
        session, held, value = self._run(work, read_only=True)
        if isinstance(value, Abandon):
            raise _release_after(session, held, TypeError("a read has nothing to abandon"))
        _discard(session, held)
        return value

    def write(self, work: Callable[[Transaction], T | Abandon[T]]) -> WriteResult[T]:
        """Run ``work``, then COMMIT once unless it returned :class:`Abandon`."""
        session, held, value = self._run(work, read_only=False)
        if isinstance(value, Abandon):
            _discard(session, held)
            return Abandoned(value.value)
        try:
            session.commit()
        except BaseException as error:
            return _failed_commit(session, held, value, error)
        # The COMMIT is durable: a close fault is reported beside it and never hides it.
        cleanup, failures = _release(session, held, rollback=False)
        return _settled(Committed(value, cleanup), failures)

    def _run(
        self, work: Callable[[Transaction], Any], *, read_only: bool
    ) -> tuple[Session, _Held, Any]:
        """Begin, verify and run ``work``. On any failure the Session is already released."""
        try:
            session = self._sessions()
        except SQLAlchemyError as error:
            raise _unavailable("uow_failed", error) from None
        _require_fresh(session)
        held: _Held | None = None
        transaction: Transaction | None = None
        try:
            held = _check_out(session)
            marker = self._begin(session, held, read_only=read_only)
            transaction = Transaction(session)
            value = work(transaction)
            transaction._raise_if_failed()
            _require_ownership(session, marker, value)
        except SQLAlchemyError as error:
            raise _release_after(session, held, _unavailable("uow_failed", error)) from None
        except BaseException as error:
            raised = _release_after(session, held, error)
            if raised is error:
                raise
            raise raised from None
        finally:
            if transaction is not None:
                transaction._end()
        return session, held, value

    def _begin(self, session: Session, held: _Held, *, read_only: bool) -> str:
        """Verify the transaction and mark it as this unit of work's own."""
        if held.driver.autocommit is not False:
            logger.error("uow_session_misconfigured")
            raise DependencyUnavailable()
        session.execute(_ISOLATION_SQL)
        role, login, isolation = session.execute(_IDENTITY_SQL).one()
        if (
            role not in self._identity.roles
            or login != self._identity.login
            or isolation != "read committed"
        ):
            logger.error("uow_session_misconfigured")
            raise DependencyUnavailable()
        for name, value in self._timeouts:
            session.execute(_SET_LOCAL_SQL, {"name": name, "value": value})
        marker = uuid.uuid4().hex
        session.execute(_SET_MARKER_SQL, {"marker": marker})
        if read_only:
            session.execute(_READ_ONLY_SQL)
        return marker


@dataclass(frozen=True, slots=True)
class _Held:
    """The connection of one unit of work, its pool checkout and the driver connection."""

    connection: Any
    checkout: Any
    driver: Any


def _require_fresh(session: Session) -> None:
    """Refuse a Session someone else already uses. It is not ours to roll back or close."""
    if (
        session.in_transaction()
        or session.new
        or session.identity_map
        or isinstance(session.bind, Connection)
    ):
        logger.error("uow_session_not_fresh")
        raise DependencyUnavailable()


def _check_out(session: Session) -> _Held:
    session.autoflush = False
    connection = session.connection()
    checkout = connection.connection
    return _Held(connection, checkout, checkout.dbapi_connection)


def _is_data_statement(statement: Any) -> bool:
    if isinstance(statement, TextualSelect):
        statement = statement.element
    if isinstance(statement, TextClause):
        return ";" not in statement.text and _DATA_STATEMENT.match(statement.text) is not None
    return isinstance(statement, (Select, CompoundSelect, Insert, Update, Delete))


def _require_ownership(session: Session, marker: str, value: Any) -> None:
    """A transaction-local setting survives only inside the transaction that set it."""
    if session.execute(_MARKER_SQL).scalar_one() != marker:
        logger.error("uow_transaction_ownership_lost")
        raise TransactionOwnershipLost(value.value if isinstance(value, Abandon) else value)


def _failed_commit(
    session: Session, held: _Held, value: Any, error: BaseException
) -> CommitRolledBack[Any] | CommitUnknown[Any]:
    # SQLAlchemy raises PostgreSQL's answer to a COMMIT as a DBAPIError with no statement.
    # Anything else may follow a durable COMMIT, whatever SQLSTATE it carries.
    from_commit = isinstance(error, DBAPIError) and error.statement is None
    sqlstate = _sqlstate(error) if from_commit else None
    definite = is_definite_commit_rollback(sqlstate)
    _log("uow_commit_aborted" if definite else "uow_commit_unknown", error)
    cleanup, failures = _release(session, held, rollback=True)
    result: CommitRolledBack[Any] | CommitUnknown[Any] = (
        CommitRolledBack(sqlstate, value, cleanup)  # type: ignore[arg-type]
        if definite
        else CommitUnknown(sqlstate, value, cleanup)
    )
    if not isinstance(error, Exception):
        error.uow_commit = result  # type: ignore[attr-defined]
        _attach(error, cleanup)
        raise error
    return _settled(result, failures)


R = TypeVar("R")


def _settled(result: R, failures: list[BaseException]) -> R:
    """Return ``result``, unless cleanup was interrupted: then the interrupt carries it."""
    interrupt = _interrupt(failures)
    if interrupt is None:
        return result
    interrupt.uow_commit = result  # type: ignore[attr-defined]
    _attach(interrupt, result.cleanup)
    raise interrupt from None


def _release(
    session: Session, held: _Held | None, *, rollback: bool
) -> tuple[Cleanup, list[BaseException]]:
    """Roll back if asked, then close. Both are always attempted; failures are returned."""
    steps = (session.rollback, session.close) if rollback else (session.close,)
    failures: list[BaseException] = []
    session_closed = False
    for step in steps:
        try:
            step()
        except BaseException as error:  # noqa: BLE001 - callers decide which error wins
            _log("uow_cleanup_failed", error)
            failures.append(error)
            failures.extend(_invalidate(held))
        else:
            session_closed = step == session.close
    if not failures:
        return Cleanup.CLEAN, failures
    if (
        session_closed
        and held is not None
        and getattr(held.driver, "closed", False)
        and not held.checkout.is_valid
    ):
        return Cleanup.INVALIDATED, failures
    logger.error("uow_cleanup_unresolved")
    return Cleanup.UNRESOLVED, failures


def _invalidate(held: _Held | None) -> list[BaseException]:
    """Discard the connection, only while this unit of work still holds it.

    Returns only a process-control exception; an ordinary fault just leaves the release
    unproven.
    """
    if held is None:
        return []
    try:
        if not held.connection.closed and not held.connection.invalidated:
            held.connection.invalidate()
    except BaseException as error:  # noqa: BLE001 - reported as UNRESOLVED by the caller
        _log("uow_invalidate_failed", error)
        if not isinstance(error, Exception):
            return [error]
    return []


def _release_after(session: Session, held: _Held | None, primary: BaseException) -> BaseException:
    """Release with ``primary`` in flight and return the exception that must propagate."""
    cleanup, failures = _release(session, held, rollback=True)
    interrupt = _interrupt(failures)
    if interrupt is not None and isinstance(primary, Exception):
        interrupt.uow_primary = primary  # type: ignore[attr-defined]
        primary = interrupt
    _attach(primary, cleanup)
    return primary


def _discard(session: Session, held: _Held) -> None:
    """Roll back and close a unit of work that attempted no COMMIT."""
    cleanup, failures = _release(session, held, rollback=True)
    if not failures:
        return
    error = _interrupt(failures) or next(
        (failure for failure in failures if not isinstance(failure, SQLAlchemyError)),
        None,
    )
    if error is None:
        error = DependencyUnavailable()
    _attach(error, cleanup)
    raise error from None


def _interrupt(failures: list[BaseException]) -> BaseException | None:
    return next((failure for failure in failures if not isinstance(failure, Exception)), None)


def _attach(error: BaseException, cleanup: Cleanup) -> None:
    error.uow_cleanup = cleanup  # type: ignore[attr-defined]


def _sqlstate(error: BaseException) -> str | None:
    original = error.orig if isinstance(error, DBAPIError) else None
    value = getattr(original, "sqlstate", None)
    return value if isinstance(value, str) else None


def _constraint(error: BaseException) -> str | None:
    original = error.orig if isinstance(error, DBAPIError) else None
    value = getattr(getattr(original, "diag", None), "constraint_name", None)
    return value if isinstance(value, str) else None


def _log(event: str, error: BaseException) -> None:
    # Exception text can contain SQL, parameters or DSN fragments: log type only.
    logger.error(event, extra={"error_type": type(error).__name__, "sqlstate": _sqlstate(error)})


def _unavailable(event: str, error: SQLAlchemyError) -> DependencyUnavailable:
    _log(event, error)
    return DependencyUnavailable(sqlstate=_sqlstate(error), constraint=_constraint(error))
