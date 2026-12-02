"""Shared Phase 2B unit of work (TV2-P2B-09 foundation).

Implements the contract common to every port, ``P2B_UOW_INTERFACES.md`` section 1:
one logical transaction is one UoW and one ``Session``, created and closed inside one
synchronous call; the native runtime identity and ``READ COMMITTED`` are verified before
any work; a COMMIT is classified from its SQLSTATE and is never retried here.

The module holds no business statement. A port adapter passes a function that runs its
statements on a :class:`Transaction` and maps what comes back into its own typed outcome:

* :meth:`PostgresUnitOfWork.write` returns ``Committed``, ``Abandoned`` (the body asked
  for a rollback), ``CommitRolledBack`` or ``CommitUnknown``, always after the ``Session``
  is closed. ``CommitUnknown`` must be reconciled from database state, never resent.
* :meth:`PostgresUnitOfWork.read` runs a read-only transaction that is never committed.
* A failed begin or statement raises :class:`DependencyUnavailable` carrying only the
  SQLSTATE and constraint name, so an adapter can recognise ``55P03`` (lock busy),
  ``40001``/``40P01`` (whole-UoW retry with its own finite budget) or a named constraint.
* Programming errors raised by the body propagate unchanged after rollback and close.

No driver text, SQL, parameter or carried value appears in messages, logs or reprs.
Adapters must not perform network I/O or wait on other work inside the body.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session

from gpu_marketplace.repositories.commit_outcome import is_definite_commit_rollback

logger = logging.getLogger(__name__)

T = TypeVar("T")

_MAX_TIMEOUT_MS = 120_000

_IDENTITY_SQL = text(
    "SELECT current_user, session_user, current_setting('transaction_isolation')"
)
_SET_LOCAL_SQL = text("SELECT set_config(:name, :value, true)")
_READ_ONLY_SQL = text("SELECT set_config('transaction_read_only', 'on', true)")


class DependencyUnavailable(Exception):
    """The database could not complete the unit of work; nothing was committed."""

    def __init__(self, *, sqlstate: str | None = None, constraint: str | None = None) -> None:
        super().__init__("database dependency unavailable")
        self.sqlstate = sqlstate
        self.constraint = constraint


@dataclass(frozen=True, slots=True)
class RuntimeIdentity:
    """The native login (``session_user``) and the roles it may act as (``current_user``)."""

    login: str
    roles: frozenset[str]


MANAGER_IDENTITY = RuntimeIdentity(
    "gpm_manager_app", frozenset({"gpm_manager_app", "gpm_manager_rw"})
)
API_IDENTITY = RuntimeIdentity("gpm_api_app", frozenset({"gpm_api_app", "gpm_api_rw"}))


@dataclass(frozen=True, slots=True)
class Abandon(Generic[T]):
    """Returned by a write body to roll back and still hand ``value`` to the caller."""

    value: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class Committed(Generic[T]):
    value: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class Abandoned(Generic[T]):
    value: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class CommitRolledBack(Generic[T]):
    """PostgreSQL proved the COMMIT failed. ``intended`` was never made durable."""

    sqlstate: str
    intended: T = field(repr=False)


@dataclass(frozen=True, slots=True)
class CommitUnknown(Generic[T]):
    """The COMMIT may or may not be durable. ``intended`` is only what to reconcile."""

    sqlstate: str | None
    intended: T = field(repr=False)


WriteResult = Committed[T] | Abandoned[T] | CommitRolledBack[T] | CommitUnknown[T]


class Transaction:
    """Statement access for one body. It cannot commit, roll back or outlive its UoW."""

    def __init__(self, session: Session) -> None:
        self._session: Session | None = session
        self._failure: tuple[str | None, str | None] | None = None

    def execute(self, statement: Any, parameters: Mapping[str, Any] | None = None) -> Any:
        if self._session is None:
            raise RuntimeError("Unit of work is not active")
        self._raise_if_failed()
        try:
            return self._session.execute(statement, parameters)
        except SQLAlchemyError as error:
            self._failure = (_sqlstate(error), _constraint(error))
            raise _unavailable("uow_statement_failed", error) from None

    def _raise_if_failed(self) -> None:
        # PostgreSQL answers COMMIT of an aborted transaction with a silent rollback, so a
        # body that swallowed a statement failure must never reach COMMIT.
        if self._failure is not None:
            sqlstate, constraint = self._failure
            raise DependencyUnavailable(sqlstate=sqlstate, constraint=constraint) from None

    def _end(self) -> None:
        self._session = None


class PostgresUnitOfWork:
    """Runs each call in a fresh restricted-role ``READ COMMITTED`` Session.

    ``sessions`` must connect as the native login of ``identity``, never as an owner.
    Timeouts are required: their values belong to the runtime budget, not to this module.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        identity: RuntimeIdentity,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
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
        """Run ``work`` read-only and return its value after the Session is closed."""
        session, value = self._run(work, read_only=True)
        if isinstance(value, Abandon):
            _release(session, rollback=True)
            raise TypeError("a read has nothing to abandon")
        _raise_cleanup(_release(session, rollback=True))
        return value

    def write(self, work: Callable[[Transaction], T | Abandon[T]]) -> WriteResult[T]:
        """Run ``work``, then COMMIT once unless it returned :class:`Abandon`."""
        session, value = self._run(work, read_only=False)
        if isinstance(value, Abandon):
            _raise_cleanup(_release(session, rollback=True))
            return Abandoned(value.value)
        try:
            session.commit()
        except SQLAlchemyError as error:
            sqlstate = _sqlstate(error)
            result: WriteResult[T]
            if is_definite_commit_rollback(sqlstate):
                _log("uow_commit_aborted", error)
                result = CommitRolledBack(sqlstate, value)  # type: ignore[arg-type]
            else:
                _log("uow_commit_unknown", error)
                result = CommitUnknown(sqlstate, value)
            _release(session, rollback=True)
            return result
        except BaseException:
            _release(session, rollback=True)
            raise
        # The COMMIT is durable: a close fault is logged and must not hide that.
        _release(session, rollback=False)
        return Committed(value)

    def _run(self, work: Callable[[Transaction], Any], *, read_only: bool) -> tuple[Session, Any]:
        """Begin, verify and run ``work``. On any failure the Session is already released."""
        session: Session | None = None
        transaction: Transaction | None = None
        try:
            session = self._sessions()
            self._begin(session, read_only=read_only)
            transaction = Transaction(session)
            value = work(transaction)
            transaction._raise_if_failed()
        except SQLAlchemyError as error:
            if session is not None:
                _release(session, rollback=True)
            raise _unavailable("uow_failed", error) from None
        except BaseException:
            if session is not None:
                _release(session, rollback=True)
            raise
        finally:
            if transaction is not None:
                transaction._end()
        return session, value

    def _begin(self, session: Session, *, read_only: bool) -> None:
        session.autoflush = False
        session.connection(execution_options={"isolation_level": "READ COMMITTED"})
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
        if read_only:
            session.execute(_READ_ONLY_SQL)


def _release(session: Session, *, rollback: bool) -> list[Exception]:
    """Roll back if asked, then close. Both are always attempted; failures are returned."""
    steps = (session.rollback, session.close) if rollback else (session.close,)
    failures: list[Exception] = []
    for step in steps:
        try:
            step()
        except Exception as error:  # noqa: BLE001 - callers decide which error wins
            _log("uow_cleanup_failed", error)
            failures.append(error)
    return failures


def _raise_cleanup(failures: list[Exception]) -> None:
    """For a path with no error in flight and no COMMIT attempted."""
    for error in failures:
        if not isinstance(error, SQLAlchemyError):
            raise error
    if failures:
        raise DependencyUnavailable() from None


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
