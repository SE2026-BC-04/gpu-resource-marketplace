"""Bounded, unlocked Listing hints for the Manager's scheduling pass.

One shared TV2 read-only unit of work contains both keyset segments. A hint
never authorizes allocation; the later allocation UoW rechecks locked state.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)
from gpu_marketplace.repositories.unit_of_work import (
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

_FIRST = text(
    "SELECT id AS listing_id, worker_id FROM gpu_listings "
    "ORDER BY id ASC LIMIT :limit"
)
_AFTER = text(
    "SELECT id AS listing_id, worker_id FROM gpu_listings "
    "WHERE id > :cursor ORDER BY id ASC LIMIT :limit"
)
_WRAP = text(
    "SELECT id AS listing_id, worker_id FROM gpu_listings "
    "WHERE id <= :cursor ORDER BY id ASC LIMIT :limit"
)


class PostgresListingDiscovery:
    """Use a native Manager, READ COMMITTED shared UoW supplied by the caller."""

    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit_of_work = unit_of_work

    def discover_listings(
        self, *, cursor: UUID | None, max_listings: int
    ) -> ListingDiscoveryBatch:
        if cursor is not None and not isinstance(cursor, UUID):
            raise ValueError("cursor must be a UUID or None")
        if type(max_listings) is not int or max_listings < 1:
            raise ValueError("max_listings must be a positive integer")

        def scan(transaction: Transaction) -> ListingDiscoveryBatch:
            if cursor is None:
                rows = transaction.execute(_FIRST, {"limit": max_listings}).all()
            else:
                rows = transaction.execute(
                    _AFTER, {"cursor": cursor, "limit": max_listings}
                ).all()
                if len(rows) < max_listings:
                    rows.extend(
                        transaction.execute(
                            _WRAP,
                            {"cursor": cursor, "limit": max_listings - len(rows)},
                        ).all()
                    )
            return ListingDiscoveryBatch(
                tuple(ListingLocator(row.listing_id, row.worker_id) for row in rows),
                starting_cursor=cursor,
            )

        try:
            return self._unit_of_work.read(scan)
        except SQLAlchemyError as error:
            unavailable = DependencyUnavailable()
            unavailable.uow_cleanup = getattr(error, "uow_cleanup", unavailable.uow_cleanup)
            raise unavailable from None
