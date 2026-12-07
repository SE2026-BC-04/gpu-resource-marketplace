"""Bounded, unlocked Listing hints for the Manager's scheduling pass.

One shared TV2 read-only unit of work contains both keyset segments. A hint
never authorizes allocation; the later allocation UoW rechecks locked state.
Listings of a held Worker are left out, so they cannot fill every page and
starve the others (TV1 R184-05). The keyset order and the cursor are those of
the remaining Listings.
"""

from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.manager.listing_discovery_ports import (
    ListingDiscoveryBatch,
    ListingLocator,
)
from gpu_marketplace.repositories.unit_of_work import (
    PostgresUnitOfWork,
    Transaction,
)

_UNHELD = (
    "SELECT id AS listing_id, worker_id FROM gpu_listings AS listing WHERE EXISTS ("
    "SELECT 1 FROM public.workers AS worker "
    "WHERE worker.id = listing.worker_id AND NOT worker.security_hold) "
)
_FIRST = text(_UNHELD + "ORDER BY id ASC LIMIT :limit")
_AFTER = text(_UNHELD + "AND id > :cursor ORDER BY id ASC LIMIT :limit")
_WRAP = text(_UNHELD + "AND id <= :cursor ORDER BY id ASC LIMIT :limit")


class PostgresListingDiscovery:
    """Use the caller's shared UoW configured for the native Manager identity.

    Production composition must inject ``MANAGER_IDENTITY`` with the
    ``gpm_manager_app`` login. This adapter does not create a second UoW or
    infer the caller's identity from the Listing read grant.
    """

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

        return self._unit_of_work.read(scan)
