"""Detached Listing hints for the Manager's bounded discovery read.

The read adapter supplies one batch; the Scheduler owns the cursor between
calls and advances it only for locators it actually inspected. A locator is
not proof of eligibility for allocation.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ListingLocator:
    listing_id: UUID
    worker_id: UUID


@dataclass(frozen=True, slots=True)
class ListingDiscoveryBatch:
    locators: tuple[ListingLocator, ...]
    starting_cursor: UUID | None

    def cursor_after(self, inspected_count: int) -> UUID | None:
        """Return the last inspected ID, retaining the cursor on zero progress."""
        if (
            type(inspected_count) is not int
            or not 0 <= inspected_count <= len(self.locators)
        ):
            raise ValueError("inspected_count must be within the planned batch")
        if inspected_count == 0:
            return self.starting_cursor
        return self.locators[inspected_count - 1].listing_id


class ListingDiscovery(Protocol):
    def discover_listings(
        self, *, cursor: UUID | None, max_listings: int
    ) -> ListingDiscoveryBatch:
        """Return at most ``max_listings`` distinct, detached Listing hints.

        ``cursor`` is a UUID or None; it remains a valid position even when
        that Listing no longer exists. ``max_listings`` must be an explicit
        positive int, not bool. Reject invalid arguments with ValueError
        before opening a Session.

        Read IDs after the cursor in native PostgreSQL UUID ascending order,
        then wrap to IDs up to the cursor only for remaining capacity. The
        adapter owns these two bounded keyset segments in one synchronous,
        read-only READ COMMITTED transaction selecting only Listing ID and
        Worker ID. The caller owns inspected-prefix progress and later
        revisits. Hints do not authorize allocation.

        Production composition supplies TV2's shared PostgresUnitOfWork with
        MANAGER_IDENTITY and the native gpm_manager_app login. API_IDENTITY
        is not the Manager discovery identity.

        On database or cleanup failure, raise sanitized
        DependencyUnavailable after cleanup, without returning a partial
        batch or retrying. The caller retains its previous cursor.
        """
        ...
