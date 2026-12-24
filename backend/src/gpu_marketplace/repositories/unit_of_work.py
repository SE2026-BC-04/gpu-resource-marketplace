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
``INVALIDATED`` is reported only when the pool record was explicitly invalidated and the
driver connection is observed closed, with the Session closed and checkout returned;
everything short of that is ``UNRESOLVED`` unless the checkout returned normally. A normal
check-in is ``CLEAN`` even when the pool then closes an overflow or NullPool connection as
ordinary retirement. If cleanup itself is interrupted, the remaining steps still run and the
interrupt propagates with the result (``uow_commit``) or the error already in flight
(``uow_primary``).

What cleanup values do not prove. ``Cleanup``, ``cleanup``, ``uow_cleanup`` and
``uow_commit`` are not authoritative proof that a database reservation may be released.
Without ``report`` the pool check-in is not observed: a failed one can leave the slot checked
out while this module says ``INVALIDATED`` or even ``CLEAN``, and an error raised before any
checkout reads ``CLEAN`` by default. Managed production database integration
waits for the authoritative per-operation evidence of ``DEC-P2A-DB-OWNERSHIP-01``, which
extends this unit of work: there is no second unit of work or ledger.

Managed reporting (``DEC-P2A-DB-OWNERSHIP-01``) is optional. ``report`` is the owner-issued
one-shot sink of one operation; it is called exactly once, after cleanup and before the result
or exception leaves this module, with a :class:`UowCleanupReport` built only from what this unit
of work observed about its own checkout, never from exception attributes or pool counts. CLEAN
and INVALIDATED need the Session closed and that checkout ended. CLEAN requires a successful
normal check-in with no explicit pool invalidation; a pool may then retire that connection by
policy (for example, QueuePool overflow or NullPool). INVALIDATED requires explicit
invalidation and a closed driver connection.
A checkout has ended only when the pool's own check-in of its record returned normally, on
the first check-in of that record after this checkout: a proxy that merely forgot its record
does not show that, and neither does a later checkout's return.
NO_OWNERSHIP_ACQUIRED means the Session factory was never entered. Everything else, including
a failed factory or checkout and a refused Session, is UNRESOLVED. Observing the check-in
relies on SQLAlchemy internals (the proxy's private ``_connection_record``, and a per-checkout
wrapper on that record's ``checkin``), verified natively for SQLAlchemy 2.1.5 only: an upgrade
of SQLAlchemy, its pool or dialect needs the native report tests run again. Where the internals
are missing or fail, the report is UNRESOLVED; what the call did and what is known about its
COMMIT are unaffected. The factory is trusted to give a Session with a single bind. A sink that
raises leaves the outcome as it was and the owner without a report; a process-control exception
from the sink propagates like one raised during cleanup, unless one is already in flight.

On a managed call no cleanup value that leaves is better than the report
(``DEC-P2C-FENCE-G1-CLOSEOUT-08``): in the order ``CLEAN``, ``INVALIDATED``, ``UNRESOLVED``,
a result's ``cleanup`` and an exception's ``uow_cleanup``, including what it carries as
``uow_commit`` and ``uow_primary``, are lowered to the attestation and never raised to it,
whether or not the sink accepts the report. Only those values change: the result type, the
exception and the COMMIT classification stay. A returned read value and :class:`Abandoned`
carry no cleanup value, so for them the report is the only evidence.

No driver text, SQL, parameter or carried value appears in messages, logs or reprs.
Adapters must not perform network I/O or wait on other work inside the body.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, Generic, TypeVar

from sqlalchemy import CompoundSelect, Delete, Insert, Select, TextClause, TextualSelect, Update, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
    UowCleanupReportSink,
)
from gpu_marketplace.repositories.commit_outcome import is_definite_commit_rollback

logger = logging.getLogger(__name__)

T = TypeVar("T")
P = TypeVar("P")

_MAX_TIMEOUT_MS = 120_000

_ISOLATION_SQL = text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
_IDENTITY_SQL = text(
    "SELECT current_user, session_user, current_setting('transaction_isolation')"
)
_SET_LOCAL_SQL = text("SELECT set_config(:name, :value, true)")
_PIN_SEARCH_PATH_SQL = text("SELECT pg_catalog.set_config('search_path', :path, true)")
_SET_MARKER_SQL = text("SELECT set_config('gpm.uow_marker', :marker, true)")
_MARKER_SQL = text("SELECT current_setting('gpm.uow_marker', true)")
_READ_ONLY_SQL = text("SELECT set_config('transaction_read_only', 'on', true)")
_NS_PER_MS = 1_000_000

# With no ``;`` there is one statement, and none starting this way controls a transaction.
_DATA_STATEMENT = re.compile(r"\s*(select|insert|update|delete|with)\b", re.IGNORECASE)


class Cleanup(StrEnum):
    """What is known about the Session and connection once the call has ended.

    Not proof of release: see the module docstring.
    """

    CLEAN = "CLEAN"  # release and normal check-in succeeded; pool retirement may close the driver
    INVALIDATED = "INVALIDATED"  # record invalidated and driver closed; Session closed, proxy invalid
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
    # Set for the transaction before the identity check, so that no later name resolves through a login's own path.
    search_path: str | None = None


MANAGER_IDENTITY = RuntimeIdentity(
    "gpm_manager_app", frozenset({"gpm_manager_app", "gpm_manager_rw"})
)
API_IDENTITY = RuntimeIdentity("gpm_api_app", frozenset({"gpm_api_app", "gpm_api_rw"}))
# DEC-P2B-CLOSEOUT-15: the retention purge only (grants of 0015). Temporary objects are searched last.
PURGE_IDENTITY = RuntimeIdentity(
    "gpm_purge_app", frozenset({"gpm_purge_app", "gpm_purge_rw"}), search_path="pg_catalog, pg_temp"
)
INDEXER_IDENTITY = RuntimeIdentity("gpm_indexer_app", frozenset({"gpm_indexer_app", "gpm_indexer_rw"}))
RELAY_IDENTITY = RuntimeIdentity("gpm_relay_app", frozenset({"gpm_relay_app", "gpm_relay_rw"}))
_APPROVED_IDENTITIES = (API_IDENTITY, MANAGER_IDENTITY, PURGE_IDENTITY, INDEXER_IDENTITY, RELAY_IDENTITY)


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
    ``identity`` is one of ``API_IDENTITY``, ``MANAGER_IDENTITY``, ``PURGE_IDENTITY`` or ``INDEXER_IDENTITY``. Timeouts are required:
    their values belong to the runtime budget, not to this module.

    A call may carry an optional keyword-only ``budget_ms`` (DEC-P3-INDEXER-UOW-BUDGET-01): a positive ``int`` counted
    from the moment ``read`` or ``write`` is entered. Time queued before that entry is not seen here: a caller that
    queues passes what is actually left when its worker makes the call. Without it nothing changes. With it, the call is refused with :class:`DependencyUnavailable` before any checkout when less than
    ``budget_floor_ms`` remains, and the remaining budget is read again after the checkout, where the transaction
    timeouts are first set, at the handoff to the body, where the timeouts are set again, and once more after that
    last setting; a call below the floor at any of these is refused and its body never runs. ``lock_timeout`` and
    ``statement_timeout`` are ``min(configured, remaining)`` as read at the handoff, never larger than configured.

    What a budget does not do: ``SET LOCAL`` bounds each later statement of the body by the remaining time at that
    instant, it is not a deadline for the whole call. Pool checkout, driver connect, the statements that run before
    the timeouts are set (isolation, identity) and the COMMIT are not bounded by it, and nothing cancels a body that
    is already running. A caller that needs a hard stop still owns the worker until the call returns.
    """

    def __init__(
        self,
        sessions: Callable[[], Session],
        *,
        identity: RuntimeIdentity,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
        budget_floor_ms: int = 1,
        clock_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        if identity not in _APPROVED_IDENTITIES:
            raise ValueError("identity must be an approved runtime identity")
        for value in (lock_timeout_ms, statement_timeout_ms):
            if type(value) is not int or not 1 <= value <= _MAX_TIMEOUT_MS:
                raise ValueError(
                    f"timeouts must be integer milliseconds in [1, {_MAX_TIMEOUT_MS}]"
                )
        if type(budget_floor_ms) is not int or not 1 <= budget_floor_ms <= _MAX_TIMEOUT_MS:
            raise ValueError(f"budget_floor_ms must be integer milliseconds in [1, {_MAX_TIMEOUT_MS}]")
        self._sessions = sessions
        self._identity = identity
        self._timeouts = (
            ("lock_timeout", f"{lock_timeout_ms}ms"),
            ("statement_timeout", f"{statement_timeout_ms}ms"),
        )
        self._timeouts_ms = (("lock_timeout", lock_timeout_ms), ("statement_timeout", statement_timeout_ms))
        self._budget_floor_ms = budget_floor_ms
        self._clock_ns = clock_ns  # injectable so a test can place the deadline exactly

    def read(
        self,
        work: Callable[[Transaction], T],
        *,
        report: UowCleanupReportSink | None = None,
        budget_ms: int | None = None,
    ) -> T:
        """Run ``work`` read-only and return its value after a clean release."""
        started = self._clock_ns()
        if report is None:
            return self._read(work, _Ownership(), budget_ms, started)
        return _reported(report, work, lambda owned: self._read(work, owned, budget_ms, started))

    def write(
        self,
        work: Callable[[Transaction], T | Abandon[T]],
        *,
        report: UowCleanupReportSink | None = None,
        budget_ms: int | None = None,
    ) -> WriteResult[T]:
        """Run ``work``, then COMMIT once unless it returned :class:`Abandon`."""
        started = self._clock_ns()
        if report is None:
            return self._write(work, _Ownership(), budget_ms, started)
        return _reported(report, work, lambda owned: self._write(work, owned, budget_ms, started))

    def _read(
        self, work: Callable[[Transaction], T], owned: _Ownership, budget_ms: int | None, started: int
    ) -> T:
        session, held, value = self._run(work, owned, budget_ms, started, read_only=True)
        if isinstance(value, Abandon):
            raise _release_after(session, held, TypeError("a read has nothing to abandon"))
        _discard(session, held)
        return value

    def _write(
        self,
        work: Callable[[Transaction], T | Abandon[T]],
        owned: _Ownership,
        budget_ms: int | None,
        started: int,
    ) -> WriteResult[T]:
        session, held, value = self._run(work, owned, budget_ms, started, read_only=False)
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
        self,
        work: Callable[[Transaction], Any],
        owned: _Ownership,
        budget_ms: int | None,
        started: int,
        *,
        read_only: bool,
    ) -> tuple[Session, _Held, Any]:
        """Begin, verify and run ``work``. On any failure the Session is already released."""
        deadline = self._deadline(budget_ms, started)  # refused here: nothing is acquired yet
        owned.factory_entered = True
        try:
            session = self._sessions()
        except SQLAlchemyError as error:
            raise _unavailable("uow_failed", error) from None
        _require_fresh(session)
        held: _Held | None = None
        transaction: Transaction | None = None
        try:
            held = owned.held = _check_out(session)
            if owned.reported:
                _observe_return(held)
            self._remaining_ms(deadline)  # the queue and the checkout may have used it up
            marker = self._begin(session, held, deadline, read_only=read_only)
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

    def _deadline(self, budget_ms: int | None, started: int) -> int | None:
        """The monotonic instant the budget ends, or ``None`` without one. Refuses before anything is acquired."""
        if budget_ms is None:
            return None
        if type(budget_ms) is not int or budget_ms < 1:
            raise ValueError("budget_ms must be a positive integer number of milliseconds")
        deadline = started + budget_ms * _NS_PER_MS
        self._remaining_ms(deadline)
        return deadline

    def _remaining_ms(self, deadline: int | None) -> int | None:
        """Whole milliseconds left, or ``None`` without a budget. Less than the floor refuses the call."""
        if deadline is None:
            return None
        remaining = (deadline - self._clock_ns()) // _NS_PER_MS
        if remaining < self._budget_floor_ms:
            logger.error("uow_budget_refused")
            raise DependencyUnavailable()
        return remaining

    def _begin(self, session: Session, held: _Held, deadline: int | None, *, read_only: bool) -> str:
        """Verify the transaction and mark it as this unit of work's own."""
        if held.driver.autocommit is not False:
            logger.error("uow_session_misconfigured")
            raise DependencyUnavailable()
        session.execute(_ISOLATION_SQL)
        if self._identity.search_path is not None:
            session.execute(_PIN_SEARCH_PATH_SQL, {"path": self._identity.search_path})
        role, login, isolation = session.execute(_IDENTITY_SQL).one()
        if (
            role not in self._identity.roles
            or login != self._identity.login
            or isolation != "read committed"
        ):
            logger.error("uow_session_misconfigured")
            raise DependencyUnavailable()
        self._set_timeouts(session, self._remaining_ms(deadline))
        marker = uuid.uuid4().hex
        session.execute(_SET_MARKER_SQL, {"marker": marker})
        if read_only:
            session.execute(_READ_ONLY_SQL)
        if deadline is not None:
            # The marker and read-only statements used time: take the remaining budget again at the handoff to the
            # body (refusing below the floor) and clamp both timeouts to it, so neither outlives the budget.
            self._set_timeouts(session, self._remaining_ms(deadline))
            self._remaining_ms(deadline)  # those statements used time too: below the floor the body never starts
        return marker

    def _set_timeouts(self, session: Session, remaining: int | None) -> None:
        for name, configured in self._timeouts_ms:
            value = configured if remaining is None else min(configured, remaining)
            session.execute(_SET_LOCAL_SQL, {"name": name, "value": f"{value}ms"})


def attested_connection(
    prepare: Callable[[], P],
    connect: Callable[[], Connection],
    work: Callable[[Connection, P], T],
    *,
    report: UowCleanupReportSink,
) -> T:
    """Run ``work`` on one checkout under its own transaction settings and report that checkout's release.

    Only for a trusted read that :class:`PostgresUnitOfWork`, fixed to ``READ COMMITTED``, cannot carry: the rollout
    readiness inspection reads under ``REPEATABLE READ``. ``prepare`` runs before anything is acquired. Nothing is
    committed: the connection is rolled back and closed, and the one report is built from the same observations as the
    unit of work's own. Isolation, read only mode, identity and timeouts are ``work``'s to establish; none is verified
    here.
    """

    def run(owned: _Ownership) -> T:
        prepared = prepare()
        owned.factory_entered = True
        connection = connect()
        held: _Held | None = None
        try:
            checkout = connection.connection
            held = owned.held = _Held(connection, checkout, checkout.dbapi_connection)
            _observe_return(held)
            value = work(connection, prepared)
        except BaseException as error:
            raised = _release_after(connection, held, error)
            if raised is error:
                raise
            raise raised from None
        _discard(connection, held)
        return value

    return _reported(report, work, run)


@dataclass(slots=True)
class _Held:
    """The connection of one unit of work, its pool checkout and the driver connection."""

    connection: Any
    checkout: Any
    driver: Any
    record: Any = None  # the pool record behind the checkout, once its return is observed
    release: Cleanup | None = None  # set once every release step has been attempted
    session_closed: bool = False
    returned: list[bool] = field(default_factory=list)  # filled when the pool's check-in returns
    invalidated: list[bool] = field(default_factory=list)  # true only for this checkout's pool invalidation


@dataclass(slots=True)
class _Ownership:
    """What one invocation has acquired; the only source of its cleanup report."""

    reported: bool = False
    factory_entered: bool = False
    held: _Held | None = None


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


def _observe_return(held: _Held) -> None:
    """Observe this checkout's normal return and any explicit record invalidation.

    SQLAlchemy reuses a ConnectionRecord across checkouts, and its checkout entry point is a
    classmethod. Bind observations to the exact fairy reference installed for this checkout;
    ``in_use`` alone can describe a later owner while this check-in wrapper is still returning.
    Unknown pool internals leave the return unobserved.
    """
    try:
        record = held.checkout._connection_record
        take_back = type(record).checkin
        invalidate_record = type(record).invalidate
        checkout_ref = record.fairy_ref
        if checkout_ref is None or checkout_ref() is not held.checkout:
            raise RuntimeError("pool checkout identity is unavailable")
        returned = held.returned
        invalidated = held.invalidated
        checkin_attempted = [False]

        def owns_checkout() -> bool:
            return record.fairy_ref is checkout_ref and checkout_ref() is held.checkout

        def checkin(*args: Any, **kwargs: Any) -> None:
            own = (
                owns_checkout()
                and not checkin_attempted[0]
            )
            if own:
                checkin_attempted[0] = True
            take_back(record, *args, **kwargs)
            if own:
                returned.append(True)

        def invalidate(*args: Any, **kwargs: Any) -> None:
            if owns_checkout():
                invalidated.append(True)
            invalidate_record(record, *args, **kwargs)

        record.checkin = checkin
        record.invalidate = invalidate
    except Exception as error:  # noqa: BLE001 - reported as UNRESOLVED, never an outcome
        _log("uow_return_unobservable", error)
        return
    held.record = record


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

_BEST_FIRST = (Cleanup.CLEAN, Cleanup.INVALIDATED, Cleanup.UNRESOLVED)
# The best value each attestation leaves room for. Nothing acquired contradicts nothing.
_ATTESTED = {
    CleanupDisposition.NO_OWNERSHIP_ACQUIRED: Cleanup.CLEAN,
    CleanupDisposition.CLEAN: Cleanup.CLEAN,
    CleanupDisposition.INVALIDATED: Cleanup.INVALIDATED,
    CleanupDisposition.UNRESOLVED: Cleanup.UNRESOLVED,
}


def _settled(result: R, failures: list[BaseException]) -> R:
    """Return ``result``, unless cleanup was interrupted: then the interrupt carries it."""
    interrupt = _interrupt(failures)
    if interrupt is None:
        return result
    interrupt.uow_commit = result  # type: ignore[attr-defined]
    _attach(interrupt, result.cleanup)
    raise interrupt from None


def _release(
    session: Session | Connection, held: _Held | None, *, rollback: bool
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
        cleanup = Cleanup.CLEAN
    elif (
        session_closed
        and held is not None
        and getattr(held.driver, "closed", False)
        and not held.checkout.is_valid
    ):
        cleanup = Cleanup.INVALIDATED
    else:
        logger.error("uow_cleanup_unresolved")
        cleanup = Cleanup.UNRESOLVED
    if held is not None:
        held.session_closed = session_closed
        held.release = cleanup
    return cleanup, failures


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


def _release_after(session: Session | Connection, held: _Held | None, primary: BaseException) -> BaseException:
    """Release with ``primary`` in flight and return the exception that must propagate."""
    cleanup, failures = _release(session, held, rollback=True)
    interrupt = _interrupt(failures)
    if interrupt is not None and isinstance(primary, Exception):
        interrupt.uow_primary = primary  # type: ignore[attr-defined]
        primary = interrupt
    _attach(primary, cleanup)
    return primary


def _discard(session: Session | Connection, held: _Held) -> None:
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


def _reported(
    sink: UowCleanupReportSink, work: Callable[..., Any], operation: Callable[[_Ownership], R]
) -> R:
    """Run one invocation and publish its single cleanup report before anything leaves."""
    owned = _Ownership(reported=True)
    try:
        if not callable(work):
            raise TypeError("work must be callable")
        result = operation(owned)
    except BaseException as primary:
        attested, interrupt = _publish(sink, owned)
        _lower_error(primary, attested)
        if interrupt is None or not isinstance(primary, Exception):
            raise
        interrupt.uow_primary = primary  # type: ignore[attr-defined]
        cleanup = getattr(primary, "uow_cleanup", None)
        if cleanup is not None:
            _attach(interrupt, cleanup)
        raise interrupt from None
    attested, interrupt = _publish(sink, owned)
    result = _lower_result(result, attested)
    if interrupt is None:
        return result
    if isinstance(result, (Committed, Abandoned, CommitRolledBack, CommitUnknown)):
        interrupt.uow_commit = result  # type: ignore[attr-defined]
    if owned.held is not None and owned.held.release is not None:
        _attach(interrupt, owned.held.release)
    _lower_error(interrupt, attested)
    raise interrupt from None


def _publish(sink: UowCleanupReportSink, owned: _Ownership) -> tuple[Cleanup, BaseException | None]:
    """Call the sink once. Hand back what was attested, and only a process-control exception."""
    attested = Cleanup.UNRESOLVED  # stands if the attestation itself cannot be built
    try:
        report = _attest(owned)
        attested = _ATTESTED[report.disposition]
        sink(report)
    except BaseException as error:  # noqa: BLE001 - publication never replaces an outcome
        _log("uow_report_publish_failed", error)
        if not isinstance(error, Exception):
            return attested, error
    return attested, None


def _lower(value: Any, attested: Cleanup) -> Cleanup:
    """The worse of the two; anything that is no cleanup value gives way to ``attested``."""
    return max(value, attested, key=_BEST_FIRST.index) if isinstance(value, Cleanup) else attested


def _lower_result(result: R, attested: Cleanup) -> R:
    if attested is Cleanup.CLEAN or not isinstance(result, (Committed, CommitRolledBack, CommitUnknown)):
        return result
    return replace(result, cleanup=_lower(result.cleanup, attested))


def _lower_error(error: BaseException, attested: Cleanup) -> None:
    """Lower the cleanup values of ``error`` and of what it carries. ``CLEAN`` lowers nothing."""
    if attested is Cleanup.CLEAN:
        return
    primary = getattr(error, "uow_primary", None)
    for carrier in (error, primary):
        if carrier is not None:
            _attach(carrier, _lower(getattr(carrier, "uow_cleanup", None), attested))
    if hasattr(error, "uow_commit"):
        error.uow_commit = _lower_result(error.uow_commit, attested)


def _attest(owned: _Ownership) -> UowCleanupReport:
    """Build the report from observed facts; anything not shown leaves it UNRESOLVED."""
    if not owned.factory_entered:
        return UowCleanupReport(
            CleanupDisposition.NO_OWNERSHIP_ACQUIRED, frozenset({CleanupEvidence.NO_ACQUISITION})
        )
    held = owned.held
    if held is None:
        return UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())
    ended = bool(held.returned) and not held.checkout.is_valid
    driver_closed = getattr(held.driver, "closed", False) is True
    invalidated = bool(held.invalidated)
    evidence = {
        item
        for item, shown in (
            (CleanupEvidence.SESSION_CLOSED, held.session_closed),
            (CleanupEvidence.CHECKOUT_ENDED, ended),
            (CleanupEvidence.PHYSICAL_DISCARD, invalidated and driver_closed),
        )
        if shown
    }
    disposition = CleanupDisposition.UNRESOLVED
    missing = object()
    record_driver = getattr(held.record, "dbapi_connection", missing)
    retained_or_normally_retired = (
        record_driver is held.driver or (record_driver is None and driver_closed)
    )
    if held.session_closed and ended:
        if invalidated and driver_closed:
            disposition = CleanupDisposition.INVALIDATED
        elif (
            not invalidated
            and held.release is Cleanup.CLEAN
            and retained_or_normally_retired
        ):
            disposition = CleanupDisposition.CLEAN
    return UowCleanupReport(disposition, frozenset(evidence))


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
