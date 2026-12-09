"""Test helper: lease the next dispatchable Outbox row through the split fenced claim.

``claim_next`` replaces the removed ``OutboxDelivery.claim_one``. It reads one page of hints and
claims candidates in order until one yields a lease, one candidate per unit of work. Rows a
candidate suppresses or skips are passed over, as the single-transaction scan used to do.
"""

from __future__ import annotations

from typing import Any

from gpu_marketplace.repositories.outbox_delivery import FencedClaim, OutboxDelivery


def claim_next(delivery: OutboxDelivery, report: Any = None) -> FencedClaim | None:
    batch = delivery.locate_due(report, after=None, bound=delivery._scan_limit)
    for candidate in batch.candidates:
        result = delivery.claim_candidate(candidate, report)
        if isinstance(result, FencedClaim):
            return result
    return None


def claimer(delivery: OutboxDelivery) -> Any:
    """``claim_next`` bound to ``delivery``, taking the sink as ``submit_db`` supplies it."""
    return lambda report=None: claim_next(delivery, report)
