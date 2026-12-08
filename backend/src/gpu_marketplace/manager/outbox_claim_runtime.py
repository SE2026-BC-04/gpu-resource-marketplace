"""Manager-owned bounded consumer for TV2's fenced Outbox claim operations.

The database provider owns the Worker/Outbox locks and the one-operation
cleanup reports. This owner only keeps a volatile keyset cursor and bounds one
poll cycle; it does not create a ledger, retry a failed claim, or hold DB
resources while dispatch runs.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerGroupContext
from gpu_marketplace.repositories.outbox_delivery import FencedClaim

logger = logging.getLogger(__name__)
_CLAIM_SKIPPED_MODULE = "gpu_marketplace.repositories.outbox_delivery"
_CLAIM_SKIPPED_REASONS = frozenset(
    {"SECURITY_HOLD", "NOT_DUE_OR_TAKEN", "SUPPRESSED"}
)


@dataclass
class _PendingDuePage:
    """One bounded detached discovery page awaiting provider revalidation."""

    starting_cursor: object | None
    candidates: tuple[object, ...]
    cursors_after: tuple[object, ...]
    last_inspected_cursor: object | None
    exhausted_prefix: bool
    next_index: int = 0


class OutboxFencedClaimOperations(Protocol):
    async def locate_due(self, *, after, bound: int) -> object: ...

    async def claim_candidate(self, candidate: object) -> object: ...


class ManagerOutboxClaimOwner:
    """Inspect one bounded due prefix and return at most one committed claim.

    ``scan_budget_seconds`` and ``max_candidates_per_cycle`` are mandatory
    injected settings. The existing Outbox poller still supplies its fixed
    two-second cadence. A failed or cancelled DB operation leaves the cursor at
    the last completed inspected prefix and never produces dispatch authority.
    """

    def __init__(
        self,
        *,
        operations: OutboxFencedClaimOperations,
        max_candidates_per_cycle: int,
        scan_budget_seconds: float,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(max_candidates_per_cycle) is not int or max_candidates_per_cycle < 1:
            raise ValueError("max_candidates_per_cycle must be a positive integer")
        if (
            isinstance(scan_budget_seconds, bool)
            or not isinstance(scan_budget_seconds, (int, float))
            or not math.isfinite(scan_budget_seconds)
            or scan_budget_seconds <= 0
        ):
            raise ValueError("scan_budget_seconds must be finite and positive")
        if not callable(getattr(operations, "locate_due", None)) or not callable(
            getattr(operations, "claim_candidate", None)
        ):
            raise TypeError("both managed fenced Outbox operations are required")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._operations = operations
        self._max_candidates = max_candidates_per_cycle
        self._scan_budget_seconds = float(scan_budget_seconds)
        self._clock = monotonic_clock
        self._cursor = None
        self._non_exhausted_advances = 0
        self._pending_page: _PendingDuePage | None = None
        self._last_clock: float | None = None

    @property
    def cursor(self):
        """Last completed inspected keyset position; process restart starts at None."""
        return self._cursor

    @staticmethod
    def _allowed(context: ManagerGroupContext) -> bool:
        return context.claims_allowed is True and not context.stop_event.is_set()

    def _now(self) -> float:
        value = self._clock()
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or (self._last_clock is not None and value < self._last_clock)
        ):
            raise ValueError("monotonic clock must be finite and nondecreasing")
        self._last_clock = float(value)
        return float(value)

    def _record_prefix_progress(
        self, *, after, exhausted: bool, fully_inspected: bool, advances: int = 1
    ) -> None:
        """Bound how long a moving keyset cursor can stay ahead of the head.

        Once a non-exhausted page is fully claimed or skipped, count one
        inspected page toward the revisit window. The next scheduled poll
        revisits the head after that bounded window, without an inner retry or
        an extension to the monotonic scan deadline.
        """
        if type(advances) is not int or advances < 0:
            raise ValueError("cursor progress advances must be a non-negative integer")
        if exhausted and fully_inspected:
            self._cursor = None
            self._non_exhausted_advances = 0
            return
        if exhausted or self._cursor == after:
            return
        self._non_exhausted_advances += advances
        # A one-candidate page must still allow one forward page before a
        # revisit, otherwise a continuously busy head can be selected forever.
        revisit_after = max(2, self._max_candidates)
        if self._non_exhausted_advances >= revisit_after:
            self._cursor = None
            self._non_exhausted_advances = 0

    def _finish_pending_page(self, page: _PendingDuePage) -> None:
        if self._pending_page is not page or page.next_index != len(page.candidates):
            raise RuntimeError("Outbox due page completion is inconsistent")
        self._pending_page = None
        if page.exhausted_prefix:
            self._cursor = None
            self._non_exhausted_advances = 0
            return
        if page.candidates:
            self._cursor = page.cursors_after[-1]
        elif page.last_inspected_cursor is not None:
            self._cursor = page.last_inspected_cursor
        self._record_prefix_progress(
            after=page.starting_cursor,
            exhausted=False,
            fully_inspected=True,
        )

    def _make_pending_page(
        self,
        *,
        after,
        candidates: tuple[object, ...],
        last_inspected,
        exhausted: bool,
        cursor_after: Callable[[int], object | None],
    ) -> _PendingDuePage:
        cursors_after = tuple(cursor_after(index + 1) for index in range(len(candidates)))
        previous = after
        for next_cursor in cursors_after:
            if next_cursor is None or next_cursor == previous:
                raise ValueError("Outbox candidate page did not advance its cursor")
            previous = next_cursor
        if last_inspected != cursors_after[-1]:
            raise ValueError("Outbox last-inspected cursor does not match its page")
        page = _PendingDuePage(
            starting_cursor=after,
            candidates=candidates,
            cursors_after=cursors_after,
            last_inspected_cursor=last_inspected,
            exhausted_prefix=exhausted,
        )
        self._pending_page = page
        return page

    @staticmethod
    def _batch_fields(batch, *, after, bound: int):
        missing = object()
        candidates = getattr(batch, "candidates", None)
        starting_cursor = getattr(batch, "starting_cursor", missing)
        last_inspected_cursor = getattr(batch, "last_inspected_cursor", missing)
        exhausted_prefix = getattr(batch, "exhausted_prefix", None)
        cursor_after = getattr(batch, "cursor_after", None)
        if starting_cursor != after:
            raise ValueError("Outbox due batch does not match its requested cursor")
        if type(candidates) is not tuple or len(candidates) > bound:
            raise ValueError("Outbox due batch exceeds its detached candidate bound")
        if type(exhausted_prefix) is not bool or not callable(cursor_after):
            raise TypeError("Outbox due batch is missing its prefix progress contract")
        if last_inspected_cursor is missing:
            raise TypeError("Outbox due batch is missing last-inspected cursor evidence")
        if not candidates and not exhausted_prefix:
            raise ValueError("empty Outbox due batch must exhaust its inspected prefix")
        if candidates and not exhausted_prefix and last_inspected_cursor is None:
            raise ValueError("non-exhausted Outbox batch must retain its inspected cursor")
        return candidates, last_inspected_cursor, exhausted_prefix, cursor_after

    @staticmethod
    def _claim_skipped_reason(result) -> str | None:
        result_type = type(result)
        if (
            result_type.__module__ != _CLAIM_SKIPPED_MODULE
            or result_type.__name__ != "ClaimSkipped"
        ):
            return None
        reason = getattr(result, "reason", None)
        if not isinstance(reason, str) or str(reason) not in _CLAIM_SKIPPED_REASONS:
            raise TypeError("Outbox claim returned an unrecognized skip reason")
        return str(reason)

    @staticmethod
    def _candidate_identity(candidate) -> tuple[UUID, UUID]:
        event_id = getattr(candidate, "event_id", None)
        attempt_id = getattr(candidate, "attempt_id", None)
        if type(event_id) is not UUID or type(attempt_id) is not UUID:
            raise TypeError("Outbox due candidate has invalid event/attempt identity")
        return event_id, attempt_id

    @classmethod
    def _validate_claim(cls, claim, candidate) -> None:
        if type(claim) is not FencedClaim:
            raise TypeError("Outbox candidate returned an unrecognized claim outcome")
        event_id, attempt_id = cls._candidate_identity(candidate)
        if (claim.event_id, claim.attempt_id) != (event_id, attempt_id):
            raise TypeError("committed Outbox claim does not match its due candidate")

    async def claim_one(self, context: ManagerGroupContext) -> FencedClaim | None:
        """Run one bounded locate/claim pass; never retry a fault inside the cycle."""
        if context.group is not ManagerGroup.OUTBOX_DISPATCH_RETRY:
            raise ValueError("fenced Outbox owner requires the Outbox group context")
        if not self._allowed(context):
            return None

        after = self._cursor
        started = self._now()
        deadline = started + self._scan_budget_seconds
        page = self._pending_page
        if page is None:
            batch = await self._operations.locate_due(
                after=after, bound=self._max_candidates
            )
            candidates, last_inspected, exhausted, cursor_after = self._batch_fields(
                batch, after=after, bound=self._max_candidates
            )
            if not candidates:
                if exhausted:
                    self._cursor = None
                    self._non_exhausted_advances = 0
                elif last_inspected is not None and last_inspected != after:
                    self._cursor = last_inspected
                    self._record_prefix_progress(
                        after=after, exhausted=False, fully_inspected=True
                    )
                else:
                    raise ValueError("non-exhausted empty Outbox prefix made no progress")
                return None
            page = self._make_pending_page(
                after=after,
                candidates=candidates,
                last_inspected=last_inspected,
                exhausted=exhausted,
                cursor_after=cursor_after,
            )

        for index in range(page.next_index, len(page.candidates)):
            candidate = page.candidates[index]
            if not self._allowed(context):
                return None
            if self._now() >= deadline:
                # Keep this bounded detached page for the next scheduled poll.
                # Claim still rechecks due state and every binding under lock.
                return None
            # Validate identities before admitting the write UoW. The provider
            # still rechecks all bindings and due state under its own locks.
            try:
                self._candidate_identity(candidate)
                result = await self._operations.claim_candidate(candidate)
                reason = self._claim_skipped_reason(result)
                if reason is None:
                    self._validate_claim(result, candidate)
            except BaseException:
                # A fault/cancelled waiter cannot keep dispatch authority in a
                # volatile page. The next scheduled cycle must rediscover and
                # obtain a fresh, provider-validated outcome.
                self._pending_page = None
                raise

            next_cursor = page.cursors_after[index]
            if next_cursor == self._cursor:
                self._pending_page = None
                raise ValueError("Outbox claim prefix did not advance its cursor")
            self._cursor = next_cursor
            page.next_index = index + 1

            if reason == "SECURITY_HOLD":
                # The hold is already enforced by the DB fence. Alert without
                # logging Worker, Job, Attempt, or event identifiers.
                logger.warning("manager_outbox_worker_security_hold")
                continue
            if reason is not None:
                continue

            page_complete = page.next_index == len(page.candidates)
            if page_complete:
                self._finish_pending_page(page)

            # Advance/reset the inspected prefix before checking dispatch
            # authority. A stopped or over-budget cycle must still leave the
            # cursor ready for the next scheduled poll; the committed lease is
            # allowed to expire, but never starts HTTP from this cycle.
            if not self._allowed(context) or self._now() >= deadline:
                return None
            return result

        self._finish_pending_page(page)
        return None
