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

        with caplog.at_level("WARNING"):
            claim = await owner.claim_one(_context())

        assert type(claim) is FencedClaim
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
        skipped_prefix = DueEventBatch(None, (), 17, False)
        exhausted_tail = DueEventBatch(17, (), 17, True)
        operations = FakeOperations([skipped_prefix, exhausted_tail], [])
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2,
            monotonic_clock=lambda: 1.0,
        )

        assert await owner.claim_one(_context()) is None
        assert owner.cursor == 17
        assert await owner.claim_one(_context()) is None
        assert owner.cursor is None
        assert operations.locates == [(None, 2), (17, 2)]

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
            claim_one_committed=lambda: owner.claim_one(_context()),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda _claim, _outcome: _no_settlement(),
        )

        with pytest.raises(TypeError, match="does not match"):
            await coordinator.run_once()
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
            claim_one_committed=lambda: owner.claim_one(_context()),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda _claim, _outcome: _no_settlement(),
        )

        with pytest.raises(type(failure)):
            await coordinator.run_once()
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


def test_budget_spent_by_locate_advances_completed_prefix_before_next_poll():
    async def scenario() -> None:
        skipped_prefix = (_candidate(1), _candidate(2))
        next_candidate = _candidate(3)
        operations = FakeOperations(
            [
                DueEventBatch(None, skipped_prefix, skipped_prefix[-1].cursor, False),
                DueEventBatch(
                    skipped_prefix[-1].cursor,
                    (next_candidate,),
                    next_candidate.cursor,
                    True,
                ),
            ],
            [_claim(next_candidate)],
        )
        # The first read consumes the whole scan budget. The next scheduled
        # poll gets a fresh budget and must begin after the completed prefix.
        clock_values = iter((10.0, 12.0, 12.0, 12.0, 12.0))
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        assert await owner.claim_one(_context()) is None
        assert operations.claims == []
        assert owner.cursor == skipped_prefix[-1].cursor

        claim = await owner.claim_one(_context())
        assert claim is not None and claim.event_id == next_candidate.event_id
        assert operations.locates == [
            (None, 2),
            (skipped_prefix[-1].cursor, 2),
        ]
        assert operations.claims == [next_candidate]

    asyncio.run(scenario())


def test_repeated_budget_exhaustion_revisits_prefix_after_bounded_advances():
    async def scenario() -> None:
        first_page = (_candidate(1), _candidate(2))
        next_page = (_candidate(3), _candidate(4))
        operations = FakeOperations(
            [
                DueEventBatch(None, first_page, first_page[-1].cursor, False),
                DueEventBatch(
                    first_page[-1].cursor, next_page, next_page[-1].cursor, False
                ),
                DueEventBatch(None, first_page, first_page[-1].cursor, False),
            ],
            [_claim(first_page[0])],
        )
        # Two consecutive reads exhaust their per-poll time budgets. The
        # bounded revisit window must return to the head before any candidate
        # is lost behind a continuously non-exhausted prefix.
        clock_values = iter((10.0, 12.0, 13.0, 15.0, 16.0, 16.0, 16.5))
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=1.0,
            monotonic_clock=lambda: next(clock_values),
        )

        assert await owner.claim_one(_context()) is None
        assert operations.claims == []
        assert owner.cursor == first_page[-1].cursor

        assert await owner.claim_one(_context()) is None
        assert operations.claims == []
        assert owner.cursor is None

        claim = await owner.claim_one(_context())
        assert claim is not None and claim.event_id == first_page[0].event_id
        assert operations.locates == [
            (None, 2),
            (first_page[-1].cursor, 2),
            (None, 2),
        ]
        assert operations.claims == [first_page[0]]

    asyncio.run(scenario())


def test_cursor_revisit_prevents_a_due_candidate_behind_newer_rows_from_starving():
    async def scenario() -> None:
        due_again = _candidate(1)
        newer = _candidate(2)
        newest = _candidate(3)
        operations = FakeOperations(
            [
                DueEventBatch(None, (due_again, newer), newer.cursor, False),
                DueEventBatch(due_again.cursor, (newest,), newest.cursor, False),
                DueEventBatch(None, (due_again, newer), newer.cursor, False),
            ],
            [_claim(due_again), _claim(newest), _claim(due_again)],
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=2,
            scan_budget_seconds=2.0,
            monotonic_clock=lambda: 10.0,
        )

        first = await owner.claim_one(_context())
        assert first is not None and first.event_id == due_again.event_id
        assert owner.cursor == due_again.cursor

        second = await owner.claim_one(_context())
        assert second is not None and second.event_id == newest.event_id
        assert owner.cursor is None

        revisited = await owner.claim_one(_context())
        assert revisited is not None and revisited.event_id == due_again.event_id
        assert operations.locates == [
            (None, 2),
            (due_again.cursor, 2),
            (None, 2),
        ]
        assert operations.claims == [due_again, newest, due_again]

    asyncio.run(scenario())


@pytest.mark.parametrize("gate", ["shutdown", "budget"])
def test_known_claim_is_not_dispatched_if_cycle_gate_closes_after_claim(gate):
    async def scenario() -> None:
        candidate = _candidate(1)
        stop = asyncio.Event()

        class CloseAfterKnownClaim(FakeOperations):
            async def claim_candidate(self, received):
                claim = await super().claim_candidate(received)
                if gate == "shutdown":
                    stop.set()
                return claim

        operations = CloseAfterKnownClaim(
            [DueEventBatch(None, (candidate,), candidate.cursor, True)],
            [_claim(candidate)],
        )
        clock_values = iter((10.0, 10.0, 12.0)) if gate == "budget" else None
        monotonic_clock = (
            (lambda: next(clock_values)) if clock_values else (lambda: 10.0)
        )
        owner = ManagerOutboxClaimOwner(
            operations=operations,
            max_candidates_per_cycle=1,
            scan_budget_seconds=1.0,
            monotonic_clock=monotonic_clock,
        )
        sends = []
        settlements = []
        coordinator = OutboxDispatchCoordinator(
            claim_one_committed=lambda: owner.claim_one(_context(stop_event=stop)),
            dispatch=lambda claim: _append(sends, claim),
            settle=lambda claim, outcome: _append(settlements, (claim, outcome)),
        )

        await coordinator.run_once()

        assert len(operations.claims) == 1
        assert owner.cursor is None
        assert sends == []
        assert settlements == []

    asyncio.run(scenario())
