from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from gpu_marketplace.repositories.outbox_delivery import (
    ClaimCleanupFault,
    ClaimCommitUnknown,
    FencedClaim,
)
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable
from gpu_marketplace.manager.outbox import OutboxDispatchCoordinator
from gpu_marketplace.manager.supervisor import ManagerGroup
from gpu_marketplace.manager.outbox_claim_runtime import ManagerOutboxClaimOwner


class ClaimSkipped:
    """Isolated fixture matching the provider-owned type added by TV2."""

    __module__ = "gpu_marketplace.repositories.outbox_delivery"

    def __init__(self, reason: str) -> None:
        self.reason = reason


@dataclass(frozen=True)
class Candidate:
    event_id: object
    attempt_id: object
    cursor: int


@dataclass(frozen=True)
class DueEventBatch:
    starting_cursor: int | None
    candidates: tuple[Candidate, ...]
    last_inspected_cursor: int | None
    exhausted_prefix: bool

    def cursor_after(self, inspected_count: int) -> int | None:
        if inspected_count == 0:
            return self.starting_cursor
        return self.candidates[inspected_count - 1].cursor


class FakeOperations:
    def __init__(self, batches, outcomes) -> None:
        self.batches = list(batches)
        self.outcomes = list(outcomes)
        self.locates = []
        self.claims = []

    async def locate_due(self, *, after, bound):
        self.locates.append((after, bound))
        return self.batches.pop(0)

    async def claim_candidate(self, candidate):
        self.claims.append(candidate)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _candidate(cursor: int) -> Candidate:
    return Candidate(uuid4(), uuid4(), cursor)


def _claim(candidate: Candidate) -> FencedClaim:
    now = datetime.now(timezone.utc)
    return FencedClaim(
        event_id=candidate.event_id,
        attempt_id=candidate.attempt_id,
        owner="manager-test",
        lease_version=1,
        delivery_attempts=1,
        lease_until=now + timedelta(seconds=30),
        claimed_at=now,
        hard_deadline_at=now + timedelta(minutes=2),
        payload_json='{"workload_profile":"demo-v1"}',
    )


def _context(*, claims_allowed=True, stop_event=None):
    return SimpleNamespace(
        group=ManagerGroup.OUTBOX_DISPATCH_RETRY,
        claims_allowed=claims_allowed,
        stop_event=stop_event or asyncio.Event(),
    )


def test_outbox_candidate_owner_bounds_scan_alerts_hold_and_stops_at_first_claim(caplog):
    async def scenario() -> None:
        candidates = tuple(_candidate(index) for index in range(1, 5))
        batch = DueEventBatch(None, candidates[:3], candidates[2].cursor, False)
        operations = FakeOperations(
            [batch],
            [
                ClaimSkipped("SECURITY_HOLD"),
                ClaimSkipped("SUPPRESSED"),
                _claim(candidates[2]),
            ],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=3,
            scan_budget_seconds=4,
            monotonic_clock=lambda: 10.0,
        )
        sent = []
        settled = []
        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda context: owner.claim_one(context),
            dispatch=lambda claim: _append(sent, claim),
            settle=lambda claim, outcome: _append(settled, (claim, outcome)),
        )

        with caplog.at_level("WARNING"):
            await coordinator.run_once(_context())

        assert len(sent) == 1
        assert type(sent[0]) is FencedClaim
        assert sent[0].event_id == candidates[2].event_id
        assert len(settled) == 1
        assert operations.locates == [(None, 3)]
        assert operations.claims == list(candidates[:3])
        assert owner.cursor == candidates[2].cursor
        assert caplog.messages == ["manager_outbox_worker_security_hold"]
        assert all(str(candidate.event_id) not in caplog.text for candidate in candidates)

    asyncio.run(scenario())


def test_outbox_candidate_owner_resets_exhausted_prefix_without_busy_retry():
    async def scenario() -> None:
        candidates = (_candidate(1),)
        batch = DueEventBatch(None, candidates, candidates[-1].cursor, True)
        operations = FakeOperations([batch], [ClaimSkipped("NOT_DUE_OR_TAKEN")])
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )

        assert await owner.claim_one(_context()) is None
        assert owner.cursor is None
        assert len(operations.locates) == 1
        assert len(operations.claims) == 1

    asyncio.run(scenario())


def test_outbox_candidate_owner_wrap_reset_revisits_the_prefix_on_next_poll():
    async def scenario() -> None:
        candidate = _candidate(1)
        inspected_prefix = DueEventBatch(None, (candidate,), candidate.cursor, False)
        exhausted_tail = DueEventBatch(candidate.cursor, (), candidate.cursor, True)
        operations = FakeOperations(
            [inspected_prefix, exhausted_tail],
            [ClaimSkipped("NOT_DUE_OR_TAKEN")],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )

        assert await owner.claim_one(_context()) is None
        assert owner.cursor == candidate.cursor
        assert await owner.claim_one(_context()) is None
        assert owner.cursor is None
        assert operations.locates == [(None, 2), (candidate.cursor, 2)]
        assert operations.claims == [candidate]

    asyncio.run(scenario())


def test_non_exhausted_empty_provider_page_is_rejected():
    async def scenario() -> None:
        operations = FakeOperations([DueEventBatch(None, (), None, False)], [])
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )

        with pytest.raises(ValueError, match="empty Outbox due batch"):
            await owner.claim_one(_context())

    asyncio.run(scenario())


def test_outbox_candidate_owner_rejects_stale_claim_binding_before_http():
    async def scenario() -> None:
        candidate = _candidate(1)
        stale_claim = _claim(_candidate(1))
        operations = FakeOperations(
            [DueEventBatch(None, (candidate,), candidate.cursor, True)], [stale_claim]
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )
        sends = []
        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda context: owner.claim_one(context),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda _claim, _outcome: _no_settlement(),
        )

        with pytest.raises(TypeError, match="does not match"):
            await coordinator.run_once(_context())
        assert sends == []
        assert owner.cursor is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "failure",
    [
        ClaimCommitUnknown(sqlstate="08006", cleanup=Cleanup.CLEAN),
        ClaimCleanupFault(cleanup=Cleanup.CLEAN),
        DependencyUnavailable(sqlstate="08006"),
    ],
)
def test_outbox_candidate_owner_never_returns_http_authority_for_claim_faults(failure):
    async def scenario() -> None:
        candidate = _candidate(1)
        operations = FakeOperations(
            [DueEventBatch(None, (candidate,), candidate.cursor, False)], [failure]
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )
        sends = []
        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda context: owner.claim_one(context),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda _claim, _outcome: _no_settlement(),
        )

        with pytest.raises(type(failure)):
            await coordinator.run_once(_context())
        assert sends == []
        assert owner.cursor is None

    asyncio.run(scenario())


async def _append(target, value):
    target.append(value)
    return object()


async def _no_settlement():
    return None


def test_outbox_candidate_owner_checks_stop_between_candidate_claims():
    async def scenario() -> None:
        candidates = (_candidate(1), _candidate(2))
        batch = DueEventBatch(None, candidates, candidates[-1].cursor, True)
        stop = asyncio.Event()

        class StopAfterFirst(FakeOperations):
            async def claim_candidate(self, candidate):
                result = await super().claim_candidate(candidate)
                stop.set()
                return result

        operations = StopAfterFirst(
            [batch], [ClaimSkipped("NOT_DUE_OR_TAKEN"), ClaimSkipped("SUPPRESSED")]
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )

        assert await owner.claim_one(_context(stop_event=stop)) is None
        assert operations.claims == [candidates[0]]
        assert owner.cursor == candidates[0].cursor

    asyncio.run(scenario())


def test_outbox_candidate_owner_uses_monotonic_budget_before_new_claim():
    async def scenario() -> None:
        candidates = (_candidate(1), _candidate(2))
        operations = FakeOperations(
            [DueEventBatch(None, candidates, candidates[-1].cursor, False)],
            [ClaimSkipped("SUPPRESSED")],
        )
        clock_values = iter((10.0, 10.0, 12.0))
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        assert await owner.claim_one(_context()) is None
        assert operations.claims == [candidates[0]]
        assert owner.cursor == candidates[0].cursor

    asyncio.run(scenario())


def test_budget_spent_by_locate_defers_bounded_page_for_next_poll_claim():
    async def scenario() -> None:
        candidate = _candidate(1)
        operations = FakeOperations(
            [DueEventBatch(None, (candidate,), candidate.cursor, True)],
            [_claim(candidate)],
        )
        # Discovery uses up the first poll's budget. The detached page is
        # reused on the next scheduled poll, which gets a fresh budget for the
        # claim instead of spending it on an identical discovery read.
        clock_values = iter((10.0, 12.0, 12.0, 12.0, 12.5))
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        assert await owner.claim_one(_context()) is None
        assert operations.claims == []
        assert owner.cursor is None

        claim = await owner.claim_one(_context())
        assert claim is not None and claim.event_id == candidate.event_id
        assert operations.locates == [(None, 2)]
        assert operations.claims == [candidate]

    asyncio.run(scenario())


def test_repeated_discovery_budget_exhaustion_still_claims_each_detached_page():
    async def scenario() -> None:
        first = _candidate(1)
        second = _candidate(2)
        operations = FakeOperations(
            [
                DueEventBatch(None, (first,), first.cursor, False),
                DueEventBatch(first.cursor, (second,), second.cursor, False),
            ],
            [ClaimSkipped("NOT_DUE_OR_TAKEN"), _claim(second)],
        )
        # Each fresh discovery read exhausts its poll budget. Candidate pages
        # survive only in bounded volatile memory, and later polls claim them
        # on their own budgets without an inner retry or another read.
        clock_values = iter((10.0, 12.0, 12.0, 12.0, 13.0, 15.0, 15.0, 15.0, 15.5))
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        assert await owner.claim_one(_context()) is None
        assert operations.claims == []
        assert owner.cursor is None

        assert await owner.claim_one(_context()) is None
        assert operations.claims == [first]
        assert owner.cursor == first.cursor

        assert await owner.claim_one(_context()) is None
        assert operations.claims == [first]
        assert owner.cursor == first.cursor

        claim = await owner.claim_one(_context())
        assert claim is not None and claim.event_id == second.event_id
        assert operations.locates == [
            (None, 2),
            (first.cursor, 2),
        ]
        assert operations.claims == [first, second]

    asyncio.run(scenario())


def test_cursor_revisit_prevents_a_due_candidate_behind_newer_rows_from_starving():
    async def scenario() -> None:
        became_due_behind_cursor = _candidate(1)
        first_page_first = _candidate(2)
        first_page_last = _candidate(3)
        forward_page = _candidate(4)
        operations = FakeOperations(
            [
                DueEventBatch(None, (first_page_first, first_page_last), first_page_last.cursor, False),
                DueEventBatch(first_page_last.cursor, (forward_page,), forward_page.cursor, False),
                DueEventBatch(
                    None,
                    (became_due_behind_cursor, first_page_first),
                    first_page_first.cursor,
                    False,
                ),
            ],
            [
                ClaimSkipped("NOT_DUE_OR_TAKEN"),
                ClaimSkipped("NOT_DUE_OR_TAKEN"),
                ClaimSkipped("NOT_DUE_OR_TAKEN"),
                _claim(became_due_behind_cursor),
            ],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2.0,
            monotonic_clock=lambda: 10.0,
        )

        assert await owner.claim_one(_context()) is None
        assert owner.cursor == first_page_last.cursor

        assert await owner.claim_one(_context()) is None
        assert owner.cursor is None

        revisited = await owner.claim_one(_context())
        assert revisited is not None
        assert revisited.event_id == became_due_behind_cursor.event_id
        assert operations.locates == [
            (None, 2),
            (first_page_last.cursor, 2),
            (None, 2),
        ]
        assert operations.claims == [
            first_page_first,
            first_page_last,
            forward_page,
            became_due_behind_cursor,
        ]

    asyncio.run(scenario())


def test_repeated_discovery_budget_exhaustion_still_revisits_and_claims_behind_cursor():
    async def scenario() -> None:
        first_forward = _candidate(1)
        second_forward = _candidate(2)
        became_due_behind_cursor = _candidate(0)
        operations = FakeOperations(
            [
                DueEventBatch(None, (first_forward,), first_forward.cursor, False),
                DueEventBatch(first_forward.cursor, (second_forward,), second_forward.cursor, False),
                DueEventBatch(
                    None,
                    (became_due_behind_cursor,),
                    became_due_behind_cursor.cursor,
                    False,
                ),
            ],
            [
                ClaimSkipped("NOT_DUE_OR_TAKEN"),
                ClaimSkipped("NOT_DUE_OR_TAKEN"),
                _claim(became_due_behind_cursor),
            ],
        )
        # Every locate consumes the whole poll budget. Each detached page is
        # claimed only on the next scheduled poll; two completed forward pages
        # trigger a bounded head revisit before the newly due older row can
        # starve. No poll performs an inner locate/claim retry.
        clock_values = iter(
            (
                10.0, 11.0,  # locate first page exhausts poll one
                11.0, 11.0,  # claim first page on poll two
                12.0, 13.0,  # locate second page exhausts poll three
                13.0, 13.0,  # claim second page on poll four; reset cursor
                14.0, 15.0,  # revisit head, discovery exhausts poll five
                15.0, 15.0, 15.0,  # claim older candidate on poll six
            )
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        for _ in range(5):
            assert await owner.claim_one(_context()) is None
        assert owner.cursor is None

        claim = await owner.claim_one(_context())

        assert claim is not None
        assert claim.event_id == became_due_behind_cursor.event_id
        assert operations.locates == [(None, 1), (1, 1), (None, 1)]
        assert operations.claims == [first_forward, second_forward, became_due_behind_cursor]

    asyncio.run(scenario())


def test_single_candidate_bound_allows_one_forward_page_before_cursor_revisit():
    async def scenario() -> None:
        busy = _candidate(1)
        available = _candidate(2)
        operations = FakeOperations(
            [
                DueEventBatch(None, (busy,), busy.cursor, False),
                DueEventBatch(busy.cursor, (available,), available.cursor, True),
            ],
            [ClaimSkipped("NOT_DUE_OR_TAKEN"), _claim(available)],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=2.0,
            monotonic_clock=lambda: 10.0,
        )

        assert await owner.claim_one(_context()) is None
        assert owner.cursor == busy.cursor
        claim = await owner.claim_one(_context())

        assert claim is not None and claim.event_id == available.event_id
        assert operations.locates == [(None, 1), (busy.cursor, 1)]
        assert operations.claims == [busy, available]

    asyncio.run(scenario())


def test_known_claim_is_not_dispatched_if_stop_closes_after_claim():
    async def scenario() -> None:
        candidate = _candidate(1)
        stop = asyncio.Event()

        class CloseAfterKnownClaim(FakeOperations):
            async def claim_candidate(self, received):
                claim = await super().claim_candidate(received)
                stop.set()
                return claim

        operations = CloseAfterKnownClaim(
            [DueEventBatch(None, (candidate,), candidate.cursor, True)],
            [_claim(candidate)],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: 10.0,
        )
        sends = []
        settlements = []
        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda context: owner.claim_one(context),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda claim, outcome: _append(settlements, (claim, outcome)),
        )

        await coordinator.run_once(_context(stop_event=stop))

        assert len(operations.claims) == 1
        assert owner.cursor is None
        assert sends == []
        assert settlements == []

    asyncio.run(scenario())


def test_slow_known_claim_is_forwarded_after_scan_budget_expires():
    async def scenario() -> None:
        candidate = _candidate(1)
        monotonic = {"now": 10.0, "reads": 0}

        def clock() -> float:
            monotonic["reads"] += 1
            return monotonic["now"]

        class SlowCommittedClaim(FakeOperations):
            async def claim_candidate(self, received):
                claim = await super().claim_candidate(received)
                # Simulate a claim UoW that commits after the scan budget.
                # Once admitted, the committed result must reach the executor;
                # the persisted lease/deadline and live stop/admission guards
                # still decide whether HTTP may begin.
                monotonic["now"] = 12.0
                return claim

        operations = SlowCommittedClaim(
            [DueEventBatch(None, (candidate,), candidate.cursor, True)],
            [_claim(candidate)],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=1.0,
            monotonic_clock=clock,
        )
        sends = []
        settlements = []
        coordinator = OutboxDispatchCoordinator(
            claim_for_context=lambda context: owner.claim_one(context),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda claim, outcome: _append(settlements, (claim, outcome)),
        )

        await coordinator.run_once(_context())

        assert len(operations.claims) == 1
        assert len(sends) == 1
        assert type(sends[0]) is FencedClaim
        assert sends[0].event_id == candidate.event_id
        assert len(settlements) == 1
        # The scan budget is checked before starting a new claim only.
        assert monotonic["reads"] == 2
        assert owner.cursor is None

    asyncio.run(scenario())
