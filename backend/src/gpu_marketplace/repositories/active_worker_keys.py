"""Active Worker key read for the Manager's G1 gate (TV2 provider of TV3's ``ActiveWorkerKeyReadPortV1``).

``TV3_KEY_LIFECYCLE_PROVISIONING_CONTRACT.md`` KL-29 and KL-34, ``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01``. One short
``READ COMMITTED``, read-only unit of work on the native Manager login. It takes no advisory or row lock, so it has no
row or advisory wait: the snapshot may be stale once returned, and the recheck of ``TX-ALLOCATE`` under the Worker lock
stays authoritative. The plain read still takes the table's ``ACCESS SHARE`` lock, so a holder of ``ACCESS EXCLUSIVE``
(a migration, for example) makes it wait, at most ``lock_timeout_ms``.

The database time is read first, so a proof expiry counted from it can only be earlier than one counted from the
moment the rows were seen. The consumer types and obligations are in ``manager/signer_readiness.py``. Nothing mounts
or calls this yet.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timezone
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.manager.signer_readiness import ActiveWorkerKeySnapshotV1, ActiveWorkerKeyV1
from gpu_marketplace.repositories.unit_of_work import MANAGER_IDENTITY, PostgresUnitOfWork, Transaction

_DB_TIME = text("SELECT clock_timestamp()")
# Two rows are enough to tell a rotation window, or anything worse, from a sole active key.
_ACTIVE = text(
    "SELECT worker_id, key_id, public_key_raw FROM worker_public_keys "
    "WHERE worker_id = :worker_id AND retired_at IS NULL ORDER BY registered_at, key_id LIMIT 2"
)


class PostgresActiveWorkerKeyReadV1:
    """``read_active_worker_keys`` over the shared unit of work.

    ``sessions`` must connect as the native Manager login. The two timeouts belong to the runtime budget and have no
    default. A failed read raises the unit of work's ``DependencyUnavailable`` or ``TransactionOwnershipLost``, each
    carrying ``uow_cleanup``; neither is a "no key" answer.
    """

    def __init__(self, sessions: Callable[[], Session], *, lock_timeout_ms: int, statement_timeout_ms: int) -> None:
        self._unit = PostgresUnitOfWork(
            sessions,
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    def read_active_worker_keys(
        self, worker_id: UUID, *, report: UowCleanupReportSink | None = None
    ) -> ActiveWorkerKeySnapshotV1:
        """The Worker's committed rows with ``retired_at IS NULL`` (at most two) and the database time.

        ``report`` is the optional one-shot cleanup sink of this operation, handed to the unit of work only; a refused
        ``worker_id`` publishes nothing.
        """
        if type(worker_id) is not UUID:
            raise TypeError("worker_id must be a uuid.UUID")
        return self._unit.read(lambda transaction: self._read(transaction, worker_id), report=report)

    @staticmethod
    def _read(transaction: Transaction, worker_id: UUID) -> ActiveWorkerKeySnapshotV1:
        db_now = transaction.execute(_DB_TIME).scalar_one()
        rows = transaction.execute(_ACTIVE, {"worker_id": worker_id}).all()
        return ActiveWorkerKeySnapshotV1(
            db_now=db_now.astimezone(timezone.utc),
            keys=tuple(ActiveWorkerKeyV1(row.worker_id, row.key_id, bytes(row.public_key_raw)) for row in rows),
        )
