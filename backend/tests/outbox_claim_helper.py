"""Test helper for provider tests: lease the next dispatchable Outbox row.

``claim_next`` replaces the removed ``OutboxDelivery.claim_one``. It reads one page of hints and
claims candidates in order until one yields a lease, one candidate per unit of work. Rows a
candidate suppresses or skips are passed over, as the single-transaction scan used to do.

It runs several units of work, so it takes no cleanup report sink and is not an admission
operation: a report speaks for exactly one unit of work. Managed tests submit ``locate_due`` and
``claim_candidate`` separately.
"""

from __future__ import annotations

from gpu_marketplace.repositories.outbox_delivery import FencedClaim, OutboxDelivery


def claim_next(delivery: OutboxDelivery) -> FencedClaim | None:
    batch = delivery.locate_due(after=None, bound=delivery._scan_limit)
    for candidate in batch.candidates:
        result = delivery.claim_candidate(candidate)
        if isinstance(result, FencedClaim):
            return result
    return None
