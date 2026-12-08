"""The persistence side of the Worker incident fence (``TV3_INCIDENT_FENCE_DELTA.md`` 3.1; TV1 R184-01).

One place for the lock key and the fence read, so the fenced paths cannot drift from the setter. Both functions run on
the caller's unit of work, which owns the transaction and has already verified ``READ COMMITTED``. The order is:

1. :func:`lock_worker_shared` before any row lock;
2. the caller's row locks and its immutable ``worker_id`` locator recheck;
3. :func:`worker_is_held`, a later statement than the lock, before any write.

Names are qualified, so a ``search_path`` cannot point the read at another table or function.
"""

from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable, Transaction

_LOCK_SHARED = text(
    "SELECT pg_catalog.pg_advisory_xact_lock_shared("
    "pg_catalog.hashtextextended('gpm:worker-key:' || CAST(:worker_id AS pg_catalog.text), 0))"
)
_FENCE = text("SELECT security_hold FROM public.workers WHERE id = :worker_id")


def lock_worker_shared(transaction: Transaction, worker_id: UUID) -> None:
    """The first lock of a fenced transaction; the hold setter and the key writers take it exclusively."""
    transaction.execute(_LOCK_SHARED, {"worker_id": worker_id}).scalar_one()


def worker_is_held(transaction: Transaction, worker_id: UUID) -> bool:
    """Read the fence. Anything but a definite answer fails closed: the caller writes nothing."""
    held = transaction.execute(_FENCE, {"worker_id": worker_id}).scalar_one_or_none()
    if held is not True and held is not False:
        raise DependencyUnavailable()
    return held
