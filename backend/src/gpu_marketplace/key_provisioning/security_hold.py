"""Set the Worker incident hold. Set only: no clear, lift or recovery exists.

``TV3_INCIDENT_FENCE_DELTA.md`` section 2.2 (``DEC-P2C-FENCE-FINAL-04``). The columns come
from migration ``0013_worker_security_hold`` (TV2). Without them every call fails with
``DATABASE_UNAVAILABLE``, and until every effect path reads the fence, setting it holds
nothing: do not claim an incident hold works.

One short ``READ COMMITTED`` transaction on the provisioning identity: identity check,
exclusive D-18 Worker advisory lock, then one compare-and-set ``UPDATE``. No key lock, no
explicit row lock and no network call. The guard of ``0013`` assigns the stored time.
An unknown COMMIT is never re-driven: the state is read again under the same lock. A failure
after the transaction began but before COMMIT (a lock or statement timeout, a lost connection)
proves only that this transaction wrote nothing, not that the Worker is unheld: another setter
may have set it. One bounded read-back then runs in a new transaction under the same exclusive
Worker lock and reports only what it read; it never repeats the ``UPDATE``. Closed codes:
STALE_VERSION, WORKER_NOT_FOUND, IDENTITY_NOT_ALLOWED, COMMIT_OUTCOME_UNKNOWN, HOLD_NOT_COMMITTED,
UNEXPECTED_HOLD_STATE, DATABASE_UNAVAILABLE (no transaction began) and HOLD_STATE_UNKNOWN (nothing
was committed by this call, but no read could tell whether the Worker is held).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from gpu_marketplace.common.db_roles import RoleNames
from gpu_marketplace.key_provisioning.service import (
    _IDENTITY,
    _ISOLATION,
    _KEY_TABLE,
    _LOCK_WORKER,
    KeyLifecycleError,
    _close,
    _failure_code,
)

_SET = text(
    "UPDATE public.workers SET security_hold = true, security_hold_at = pg_catalog.clock_timestamp(), "
    "security_hold_version = security_hold_version + 1 "
    "WHERE id = :worker_id AND security_hold_version = :expected_version AND NOT security_hold "
    "RETURNING security_hold_version, security_hold_at"
)
_READ = text(
    "SELECT security_hold, security_hold_at, security_hold_version FROM public.workers WHERE id = :worker_id"
)
_TABLES = (_KEY_TABLE, "public.workers")
# Every name this writer uses is bound: the relation as ``public.workers`` and the functions of the writer's own
# statements as ``pg_catalog``. The first statement of the transaction also pins ``search_path`` (after the
# transaction mode, which resolves no name), so a role-level or session ``search_path``, a shadow schema or a
# temporary relation cannot redirect the statements shared with the key writer either. ``pg_temp`` comes last.
_SET_CONFIG = text("SELECT pg_catalog.set_config(:name, :value, true)")
_PINNED_SEARCH_PATH = "pg_catalog, pg_temp"
# The only identity that may set a hold: the approved reserved login (KL-05), never the NOLOGIN group and never
# whatever name the operator passes. The operator's input must equal it; it does not choose it.
PROVISION_LOGIN = RoleNames().provision_login
PROVISION_GROUP = RoleNames().provision_group
# The approved memberships exactly, as the role bootstrap defines them: every membership row of the login is its group,
# with ADMIN FALSE, INHERIT TRUE and SET TRUE (PostgreSQL 16 keeps one row per grantor), and the group is a member of
# nothing, so no chain leads further. An allow list: a role that does not exist yet is refused too.
_MEMBERSHIPS = text(
    "SELECT COALESCE(pg_catalog.bool_and(g.rolname = CAST(:group AS name) AND NOT m.admin_option "
    "AND m.inherit_option AND m.set_option), false) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members above "
    "JOIN pg_catalog.pg_roles held ON held.oid = above.member WHERE held.rolname = CAST(:group AS name)) "
    "FROM pg_catalog.pg_auth_members m "
    "JOIN pg_catalog.pg_roles member ON member.oid = m.member "
    "JOIN pg_catalog.pg_roles g ON g.oid = m.roleid "
    "WHERE member.rolname = session_user"
)
# The authenticated user of this backend is not changed by SET SESSION AUTHORIZATION, so a superuser acting as the
# login is told apart from the login itself; a role that cannot log in (the group) never passes.
_LOGIN_IDENTITY = text(
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname = session_user AND r.rolcanlogin) "
    "AND EXISTS (SELECT 1 FROM pg_catalog.pg_stat_activity a WHERE a.pid = pg_catalog.pg_backend_pid() "
    "AND a.usename = CAST(:role AS name))"
)


@dataclass(frozen=True, slots=True)
class SecurityHoldResult:
    """``outcome``: HELD, or ALREADY_HELD when this call changed nothing.

    ``reconciled`` means the COMMIT answer was lost: the Worker is held at the expected
    version, but that this call set it cannot be proven.
    """

    outcome: str
    worker_id: UUID
    version: int
    held_at: datetime
    reconciled: bool = False


class _CommitUnknown(Exception):
    pass


class _FailedBeforeCommit(Exception):
    """The transaction began and failed before COMMIT was sent: nothing of this call is committed."""


class WorkerSecurityHoldV1:
    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        expected_db_role: str,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        if type(expected_db_role) is not str or not expected_db_role:
            raise ValueError("the expected provisioning role must be a non-empty name")
        for value in (lock_timeout_ms, statement_timeout_ms):
            if type(value) is not int or value < 1:
                raise ValueError("timeouts must be positive integer milliseconds")
        self._connect = connect
        self._expected_db_role = expected_db_role
        self._timeouts = (
            ("lock_timeout", f"{lock_timeout_ms}ms"),
            ("statement_timeout", f"{statement_timeout_ms}ms"),
        )

    def set_hold(self, worker_id: UUID, *, expected_version: int) -> SecurityHoldResult:
        """Report success only after a known COMMIT or a read of the committed state."""
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("the expected version must be a non-negative integer")
        if self._expected_db_role != PROVISION_LOGIN:
            raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")  # before any connection is opened

        def work(connection: Any) -> tuple[SecurityHoldResult, bool]:
            parameters = {"worker_id": worker_id, "expected_version": expected_version}
            row = connection.execute(_SET, parameters).one_or_none()
            if row is not None:
                return SecurityHoldResult(
                    "HELD", worker_id, row.security_hold_version, row.security_hold_at
                ), True
            current = self._read(connection, worker_id)
            if current.security_hold:
                return SecurityHoldResult(
                    "ALREADY_HELD", worker_id,
                    current.security_hold_version, current.security_hold_at,
                ), False
            raise KeyLifecycleError("STALE_VERSION")

        try:
            return self._transaction(worker_id, work)
        except _CommitUnknown:
            pass
        except _FailedBeforeCommit:
            return self._observe(worker_id, expected_version)

        def reconcile(connection: Any) -> tuple[Any, bool]:
            return self._read(connection, worker_id), False

        current = None
        try:
            current = self._transaction(worker_id, reconcile)
        except Exception:  # noqa: BLE001, S110 - a failed read-back leaves the outcome unknown
            pass
        if current is None:
            raise KeyLifecycleError("COMMIT_OUTCOME_UNKNOWN")
        if current.security_hold and current.security_hold_version == expected_version + 1:
            return SecurityHoldResult(
                "HELD", worker_id, current.security_hold_version, current.security_hold_at,
                reconciled=True,
            )
        if not current.security_hold and current.security_hold_version == expected_version:
            raise KeyLifecycleError("HOLD_NOT_COMMITTED")
        raise KeyLifecycleError("UNEXPECTED_HOLD_STATE")  # stop and escalate

    def _observe(self, worker_id: UUID, expected_version: int) -> SecurityHoldResult:
        """One read-back after a failure before COMMIT. It reports the observed state and writes nothing."""
        try:
            current = self._transaction(worker_id, lambda connection: (self._read(connection, worker_id), False))
        except KeyLifecycleError as error:
            if error.code in ("WORKER_NOT_FOUND", "IDENTITY_NOT_ALLOWED"):
                raise  # an authoritative answer of that read
            raise KeyLifecycleError("HOLD_STATE_UNKNOWN") from None
        except Exception:  # noqa: BLE001 - no read, so no claim about the hold
            raise KeyLifecycleError("HOLD_STATE_UNKNOWN") from None
        if current.security_hold:
            # Not set by this call (it did not commit); another writer held the Worker.
            return SecurityHoldResult(
                "ALREADY_HELD", worker_id, current.security_hold_version, current.security_hold_at
            )
        if current.security_hold_version == expected_version:
            raise KeyLifecycleError("HOLD_NOT_COMMITTED")  # observed unheld: a repeat is the operator's decision
        raise KeyLifecycleError("STALE_VERSION")  # unheld at another version: the operator re-reads

    @staticmethod
    def _read(connection: Any, worker_id: UUID) -> Any:
        row = connection.execute(_READ, {"worker_id": worker_id}).one_or_none()
        if row is None:
            raise KeyLifecycleError("WORKER_NOT_FOUND")
        return row

    def _transaction(self, worker_id: UUID, work: Callable) -> Any:
        connection = None
        committing = False
        began = False
        code = None
        try:
            connection = self._connect()
            transaction = connection.begin()
            began = True
            connection.execute(_ISOLATION)
            connection.execute(_SET_CONFIG, {"name": "search_path", "value": _PINNED_SEARCH_PATH})
            for name, value in self._timeouts:
                connection.execute(_SET_CONFIG, {"name": name, "value": value})
            for table in _TABLES:
                identity = {"role": self._expected_db_role, "table": table}
                if connection.execute(_IDENTITY, identity).scalar_one() is not True:
                    raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")  # closing rolls back
            login = {"role": self._expected_db_role}
            if connection.execute(_LOGIN_IDENTITY, login).scalar_one() is not True:
                raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")
            if connection.execute(_MEMBERSHIPS, {"group": PROVISION_GROUP}).scalar_one() is not True:
                raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")
            connection.execute(_LOCK_WORKER, {"worker_id": worker_id})
            value, wrote = work(connection)
            if wrote:
                committing = True
                transaction.commit()
            else:
                transaction.rollback()
            return value
        except SQLAlchemyError as error:
            code = _failure_code(error, committing=committing)
        except Exception:
            if not committing:
                raise
        finally:
            if connection is not None:
                _close(connection)
        # Raised outside ``except`` so that no driver exception is kept as context.
        if code is None:
            raise _CommitUnknown()
        if began:
            raise _FailedBeforeCommit()
        raise KeyLifecycleError(code)
