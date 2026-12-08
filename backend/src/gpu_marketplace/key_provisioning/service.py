"""Serialized Worker signing key lifecycle: register, rotate K1 to K2, retire.

Contract: ``TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md`` (KL-06..19) with
``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01``. The caller supplies ``connect`` and the name of the
expected provisioning role: the exact login ``gpm_provision_app``, never the ``NOLOGIN`` group
``gpm_provision_rw``. Credentials and grants are not chosen here.
Only public key material passes through this module.

Every relation is written as ``public.<name>`` and every catalog function as ``pg_catalog.<name>``,
and each transaction also pins ``search_path`` to ``pg_catalog, pg_temp`` before anything else (R180-07).

Both provisioning writers share one identity boundary (``_require_identity``), checked on the writer's own
connection before any lock or write (KL-35). The expected role must be ``gpm_provision_app`` itself; it must
be ``current_user`` and ``session_user``, able to log in and the authenticated user of the backend, so no
``SET ROLE`` or ``SET SESSION AUTHORIZATION`` reaches it or any other role. It is not and cannot act as a
superuser, a runtime group or the owner of a table written, its only memberships are direct ones in
``gpm_provision_rw`` with ``ADMIN FALSE``, ``INHERIT TRUE`` and ``SET TRUE``, and that group is a member of nothing.

Every writer step is one short ``READ COMMITTED`` transaction that takes, in this order,
the exclusive Worker advisory lock (D-18), the exclusive ``key_id`` advisory lock
(ACCEPT-03, two-integer space) and only then reads and writes in later statements. No row
is locked explicitly. A key is inserted once and later only gets ``retired_at``; no row
is ever removed and key facts are never edited.

An unknown COMMIT is never retried: the same ``key_id`` is read again under the same
locks. Any exception from COMMIT is unknown, whatever its type, unless it is PostgreSQL's
own answer proving a rollback; process-control exceptions propagate.
Errors carry a fixed code only, never driver text, parameters or key bytes.

The incident hold (KL-22..25) is only partly implemented: ``security_hold`` sets it, but no
path reads it yet. Nothing holds evidence or blocks allocation across a restart.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from gpu_marketplace.common.db_roles import RoleNames
from gpu_marketplace.repositories.commit_outcome import is_definite_commit_rollback
from gpu_marketplace.result_verification.verifier_v1 import admit_worker_public_key_v1

_ISOLATION = text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
_SET_CONFIG = text("SELECT pg_catalog.set_config(:name, :value, true)")
_PINNED_SEARCH_PATH = "pg_catalog, pg_temp"  # ``pg_temp`` last, so a temporary object never comes first
# The only identity that may write: the approved reserved login (KL-05), never the NOLOGIN group and never
# whatever name the operator passes. The operator's input must equal it; it does not choose it.
PROVISION_LOGIN = RoleNames().provision_login
PROVISION_GROUP = RoleNames().provision_group
_IDENTITY = text(
    "SELECT current_user = CAST(:role AS text) AND session_user = CAST(:role AS text) "
    "AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles r WHERE (r.rolsuper OR r.rolname IN "
    "('gpm_api_rw', 'gpm_api_app', 'gpm_manager_rw', 'gpm_manager_app')) "
    "AND pg_catalog.pg_has_role(session_user, r.oid, 'MEMBER')) "
    "AND EXISTS (SELECT 1 FROM pg_catalog.pg_class c WHERE c.oid = pg_catalog.to_regclass(CAST(:table AS text)) "
    "AND NOT pg_catalog.pg_has_role(session_user, c.relowner, 'MEMBER'))"
)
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
_KEY_TABLE = "public.worker_public_keys"
# The same hashing of the Worker as TX-ALLOCATE (repositories/allocation.py), exclusive.
_LOCK_WORKER = text(
    "SELECT pg_catalog.pg_advisory_xact_lock("
    "pg_catalog.hashtextextended('gpm:worker-key:' || CAST(:worker_id AS text), 0))"
)
_LOCK_KEY = text(
    "SELECT pg_catalog.pg_advisory_xact_lock("
    "pg_catalog.hashtext('gpm:worker-key-id'), pg_catalog.hashtext(CAST(:key_id AS text)))"
)
_WORKER = text("SELECT id FROM public.workers WHERE id = :worker_id")
_KEY = text("SELECT worker_id, public_key_raw, retired_at FROM public.worker_public_keys WHERE key_id = :key_id")
_ACTIVE = text("SELECT key_id FROM public.worker_public_keys WHERE worker_id = :worker_id AND retired_at IS NULL")
# Attempts do not record a key, so any RUNNING Job of the Worker counts (KL-17).
_RUNNING = text("SELECT pg_catalog.count(*) FROM public.jobs WHERE worker_id = :worker_id AND status = 'RUNNING'")
_INSERT = text(
    "INSERT INTO public.worker_public_keys (key_id, worker_id, public_key_raw) "
    "VALUES (:key_id, :worker_id, :public_key_raw)"
)
_RETIRE = text(
    "UPDATE public.worker_public_keys SET retired_at = pg_catalog.clock_timestamp() "
    "WHERE key_id = :key_id AND worker_id = :worker_id AND retired_at IS NULL RETURNING key_id"
)

_CONSTRAINT_CODES = {
    "uq_worker_public_keys_raw": "PUBLIC_KEY_ALREADY_REGISTERED",  # KL-D04, added by TV2
    "pk_worker_public_keys": "KEY_ID_CONFLICT",
    "uq_worker_public_keys_worker_id_key_id": "KEY_ID_CONFLICT",
}


class KeyLifecycleError(Exception):
    """A refused or unfinished step. ``code`` is a fixed word.

    Every code except ``COMMIT_OUTCOME_UNKNOWN`` means this call committed nothing.
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"KEY_LIFECYCLE: {code}")
        self.code = code


def _require_identity(connection: Any, role: str, tables: tuple[str, ...]) -> None:
    """The one identity boundary of both provisioning writers. Raising closes, so rolls back, the transaction."""
    for table in tables:
        if connection.execute(_IDENTITY, {"role": role, "table": table}).scalar_one() is not True:
            raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")
    if connection.execute(_LOGIN_IDENTITY, {"role": role}).scalar_one() is not True:
        raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")
    if connection.execute(_MEMBERSHIPS, {"group": PROVISION_GROUP}).scalar_one() is not True:
        raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")


@dataclass(frozen=True, slots=True)
class KeyMaterialV1:
    """What registration receives: identities, public key and its self-check signature."""

    worker_id: UUID
    key_id: UUID
    public_key_raw: bytes = field(repr=False)
    self_check_signature: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class KeyLifecycleResult:
    """``outcome``: REGISTERED, ALREADY_REGISTERED, RETIRED or ALREADY_RETIRED.

    ``reconciled`` means the COMMIT answer was lost and the row was read back.
    """

    outcome: str
    worker_id: UUID
    key_id: UUID
    reconciled: bool = False


class _CommitUnknown(Exception):
    pass


def admit(material: KeyMaterialV1) -> None:
    admit_worker_public_key_v1(
        worker_id=material.worker_id,
        key_id=material.key_id,
        public_key_raw=material.public_key_raw,
        self_check_signature=material.self_check_signature,
    )


class WorkerKeyLifecycleV1:
    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        expected_db_role: str,
        lock_timeout_ms: int,
        statement_timeout_ms: int,
    ) -> None:
        """``connect`` returns a new SQLAlchemy ``Connection``. Nothing has a default."""
        if type(expected_db_role) is not str or not expected_db_role:
            raise ValueError("the expected provisioning role must be a non-empty name")
        self._expected_db_role = expected_db_role
        for value in (lock_timeout_ms, statement_timeout_ms):
            if type(value) is not int or value < 1:
                raise ValueError("timeouts must be positive integer milliseconds")
        self._connect = connect
        self._timeouts = (
            ("lock_timeout", f"{lock_timeout_ms}ms"),
            ("statement_timeout", f"{statement_timeout_ms}ms"),
        )

    # --- operations ---------------------------------------------------------------

    def register(self, material: KeyMaterialV1) -> KeyLifecycleResult:
        """First key of a Worker with no active key (KL-08). A second one needs ``rotate``."""
        return self._add_key(material, expected_active_key_id=None)

    def rotate(self, material: KeyMaterialV1, *, expected_active_key_id: UUID) -> KeyLifecycleResult:
        """Register K2 only while exactly K1 is active (KL-16 step 1).

        The two active rows fence new allocation. Drain, install K2 in the signer, pass its
        self-check, then call ``complete_rotation``.
        """
        return self._add_key(material, expected_active_key_id=expected_active_key_id)

    def retire(self, worker_id: UUID, key_id: UUID) -> KeyLifecycleResult:
        """Retire the Worker's only active key. Refused during a rotation or a RUNNING Job."""
        return self._retire(worker_id, key_id, expected_active={key_id}, after={frozenset()})

    def complete_rotation(
        self, worker_id: UUID, retire_key_id: UUID, *, keep_key_id: UUID, signer_self_check_passed: bool
    ) -> KeyLifecycleResult:
        """Retire one of exactly two active keys (KL-17; with K2 as ``retire_key_id``, KL-18).

        ``signer_self_check_passed`` is the operator's statement that the signer self-check of
        the kept key passed; it cannot be verified here.
        """
        if signer_self_check_passed is not True:
            raise KeyLifecycleError("SIGNER_SELF_CHECK_REQUIRED")
        if retire_key_id == keep_key_id:
            raise KeyLifecycleError("UNEXPECTED_ACTIVE_KEYS")
        return self._retire(
            worker_id, retire_key_id,
            expected_active={retire_key_id, keep_key_id}, after={frozenset({keep_key_id})},
        )

    # --- steps --------------------------------------------------------------------

    def _add_key(self, material: KeyMaterialV1, *, expected_active_key_id: UUID | None) -> KeyLifecycleResult:
        admit(material)  # before any connection or write
        worker_id, key_id = material.worker_id, material.key_id

        def result(outcome: str, reconciled: bool = False) -> KeyLifecycleResult:
            return KeyLifecycleResult(outcome, worker_id, key_id, reconciled)

        def registered_already(row: Any) -> None:
            if row.worker_id != worker_id or bytes(row.public_key_raw) != material.public_key_raw:
                raise KeyLifecycleError("KEY_ID_CONFLICT")
            if row.retired_at is not None:
                raise KeyLifecycleError("KEY_RETIRED")

        def work(connection: Any) -> tuple[KeyLifecycleResult, bool]:
            if connection.execute(_WORKER, {"worker_id": worker_id}).scalar_one_or_none() is None:
                raise KeyLifecycleError("WORKER_NOT_FOUND")
            row = connection.execute(_KEY, {"key_id": key_id}).one_or_none()
            if row is not None:
                registered_already(row)
                return result("ALREADY_REGISTERED"), False
            active = self._active(connection, worker_id)
            if len(active) >= 2:
                raise KeyLifecycleError("TOO_MANY_ACTIVE_KEYS")
            if expected_active_key_id is None:
                if active:
                    raise KeyLifecycleError("ROTATION_REQUIRED")
            elif active != {expected_active_key_id}:
                raise KeyLifecycleError("UNEXPECTED_ACTIVE_KEYS")
            connection.execute(
                _INSERT,
                {"key_id": key_id, "worker_id": worker_id, "public_key_raw": material.public_key_raw},
            )
            return result("REGISTERED"), True

        def reconcile(connection: Any) -> KeyLifecycleResult | None:
            row = connection.execute(_KEY, {"key_id": key_id}).one_or_none()
            if row is None:
                return None
            registered_already(row)
            return result("ALREADY_REGISTERED", reconciled=True)

        return self._run(worker_id, key_id, work, reconcile)

    def _retire(
        self, worker_id: UUID, key_id: UUID, *, expected_active: set[UUID], after: set[frozenset[UUID]]
    ) -> KeyLifecycleResult:
        def result(outcome: str, reconciled: bool = False) -> KeyLifecycleResult:
            return KeyLifecycleResult(outcome, worker_id, key_id, reconciled)

        def owned(connection: Any) -> Any:
            row = connection.execute(_KEY, {"key_id": key_id}).one_or_none()
            if row is None or row.worker_id != worker_id:
                raise KeyLifecycleError("KEY_NOT_FOUND")
            return row

        def work(connection: Any) -> tuple[KeyLifecycleResult, bool]:
            row = owned(connection)
            active = self._active(connection, worker_id)
            if row.retired_at is not None:
                if frozenset(active) not in after:
                    raise KeyLifecycleError("UNEXPECTED_ACTIVE_KEYS")
                return result("ALREADY_RETIRED"), False
            if active != expected_active:
                raise KeyLifecycleError("UNEXPECTED_ACTIVE_KEYS")
            if connection.execute(_RUNNING, {"worker_id": worker_id}).scalar_one():
                raise KeyLifecycleError("JOB_RUNNING")
            retired = connection.execute(_RETIRE, {"key_id": key_id, "worker_id": worker_id})
            if retired.scalar_one_or_none() != key_id:
                raise KeyLifecycleError("DATABASE_UNAVAILABLE")
            return result("RETIRED"), True

        def reconcile(connection: Any) -> KeyLifecycleResult | None:
            return None if owned(connection).retired_at is None else result("RETIRED", reconciled=True)

        return self._run(worker_id, key_id, work, reconcile)

    @staticmethod
    def _active(connection: Any, worker_id: UUID) -> set[UUID]:
        return {row.key_id for row in connection.execute(_ACTIVE, {"worker_id": worker_id}).all()}

    # --- transaction --------------------------------------------------------------

    def _run(self, worker_id: UUID, key_id: UUID, work: Callable, reconcile: Callable) -> KeyLifecycleResult:
        try:
            return self._transaction(worker_id, key_id, work)
        except _CommitUnknown:
            pass
        # Taking the same locks first waits out a transaction that is still ending.
        found = None
        try:
            found = self._transaction(worker_id, key_id, lambda connection: (reconcile(connection), False))
        except KeyLifecycleError as error:
            # Neither says anything about the earlier COMMIT.
            if error.code not in ("DATABASE_UNAVAILABLE", "IDENTITY_NOT_ALLOWED"):
                raise
        except Exception:  # noqa: BLE001 - a failed read-back leaves the outcome unknown
            pass
        if found is None:
            raise KeyLifecycleError("COMMIT_OUTCOME_UNKNOWN")
        return found

    def _transaction(self, worker_id: UUID, key_id: UUID, work: Callable) -> Any:
        """Lock, run ``work`` and COMMIT only if it says it wrote. Errors leave redacted."""
        if self._expected_db_role != PROVISION_LOGIN:
            raise KeyLifecycleError("IDENTITY_NOT_ALLOWED")  # before any connection is opened
        connection = None
        committing = False
        code = None
        try:
            connection = self._connect()
            transaction = connection.begin()
            connection.execute(_ISOLATION)
            connection.execute(_SET_CONFIG, {"name": "search_path", "value": _PINNED_SEARCH_PATH})
            for name, value in self._timeouts:
                connection.execute(_SET_CONFIG, {"name": name, "value": value})
            _require_identity(connection, self._expected_db_role, (_KEY_TABLE,))
            connection.execute(_LOCK_WORKER, {"worker_id": worker_id})
            connection.execute(_LOCK_KEY, {"key_id": key_id})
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
            # code stays None: whether the COMMIT happened is unknown
        finally:
            if connection is not None:
                _close(connection)  # closing rolls back whatever was not committed
        # Raised outside ``except`` so that no driver exception is kept as context.
        if code is None:
            raise _CommitUnknown()
        raise KeyLifecycleError(code)


def _failure_code(error: SQLAlchemyError, *, committing: bool) -> str | None:
    """Fixed code for a failure that committed nothing, or ``None`` if the COMMIT is unknown."""
    original = error.orig if isinstance(error, DBAPIError) else None
    if committing:
        # Only PostgreSQL's own answer to COMMIT (no statement) can prove a rollback.
        sqlstate = getattr(original, "sqlstate", None) if getattr(error, "statement", "") is None else None
        if not is_definite_commit_rollback(sqlstate):
            return None
    constraint = getattr(getattr(original, "diag", None), "constraint_name", None)
    return _CONSTRAINT_CODES.get(constraint, "DATABASE_UNAVAILABLE")


def _close(connection: Any) -> None:
    try:
        connection.close()
    except Exception:  # noqa: BLE001 - a close fault never changes what is known about the COMMIT
        pass
