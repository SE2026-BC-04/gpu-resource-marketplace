"""Executable contract of the proposed ``SettlementStore`` port (BSET-C-01 to BSET-C-08).

``ReferenceStore`` is an in-memory model that follows ``settlement/ports.py`` and ``settlement/policy.py`` and nothing
else: one canonical obligation (the intent id), one serialization point, one action per obligation, the stored identity
returned to every later decider. It has no database, so these tests prove the CONTRACT is coherent and give the future
PostgreSQL adapter a suite to run against; they do not prove the adapter. The adapter joins the ``store`` fixture only
when a scoped G3 and B-ADMIT land (see ``test_settlement_dependencies.py``). Threads meet at barriers; nothing sleeps.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.settlement.policy import (
    DISPUTE_WINDOW,
    Category,
    Decided,
    Decision,
    DisputeState,
    HoldReason,
    JobEnd,
    SettlementFacts,
    decide_settlement,
)
from gpu_marketplace.settlement.ports import (
    ObligationKind,
    SettleOutcome,
    SettleResult,
    StoredSettlement,
    UndecidedObligation,
    replay_outcome,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LATE = T0 + DISPUTE_WINDOW + timedelta(seconds=1)
DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\xdd" * 32)


def action_id(number: int) -> bytes:
    return number.to_bytes(32, "big")


@dataclass
class Obligation:
    kind: ObligationKind
    bound_finalized: bool
    facts: SettlementFacts | None  # None: the Job is not terminal yet


@dataclass
class ReferenceStore:
    obligations: dict[UUID, Obligation] = field(default_factory=dict)
    actions: dict[UUID, StoredSettlement] = field(default_factory=dict)
    gate: threading.Lock = field(default_factory=threading.Lock)  # the canonical obligation lock
    # "after": commit, then lose the answer; "before": lose the answer and roll back. Consumed by one decide call.
    lose_answer: str | None = None

    def decide(self, *, intent_id: UUID, proposed_action_id: bytes) -> SettleResult:
        with self.gate:
            obligation = self.obligations.get(intent_id)
            if obligation is None:
                return SettleResult(SettleOutcome.NOT_FOUND)
            if not obligation.bound_finalized:
                return SettleResult(SettleOutcome.NOT_FUNDED)
            if obligation.facts is None:
                return SettleResult(SettleOutcome.NOT_TERMINAL)
            verdict = decide_settlement(obligation.facts)
            existing = self.actions.get(intent_id)
            if isinstance(verdict, Decided):
                replay = replay_outcome(existing, intent_id=intent_id, verdict=verdict.decision)
                if replay is SettleOutcome.CONFLICT:
                    return SettleResult(SettleOutcome.CONFLICT, existing)
                if replay is SettleOutcome.ALREADY_DECIDED:
                    return SettleResult(SettleOutcome.ALREADY_DECIDED, existing)
            elif existing is not None:  # a committed verdict is never reversed, and the facts now disagree with it
                return SettleResult(SettleOutcome.CONFLICT, existing)
            else:
                return SettleResult(SettleOutcome.HELD, hold=verdict.reason)
            created = StoredSettlement(intent_id, uuid4(), proposed_action_id, verdict.decision)
            if self.lose_answer == "before":
                self.lose_answer = None
                raise CommitOutcomeUnknown
            self.actions[intent_id] = created
            if self.lose_answer == "after":
                self.lose_answer = None
                raise CommitOutcomeUnknown
            return SettleResult(SettleOutcome.ENQUEUED, created)

    def read_settlement(self, *, intent_id: UUID) -> StoredSettlement | None:
        with self.gate:  # takes the lock the in-doubt transaction held, so absent means rolled back
            return self.actions.get(intent_id)

    def find_undecided(self, *, limit: int, after=None) -> tuple[UndecidedObligation, ...]:
        with self.gate:
            found = [
                UndecidedObligation(intent_id, obligation.kind)
                for intent_id, obligation in self.obligations.items()
                if obligation.bound_finalized and obligation.facts is not None and intent_id not in self.actions
            ]
        return tuple(found[:limit])


def signed_facts(*, now=LATE, dispute=DisputeState.NONE) -> SettlementFacts:
    return SettlementFacts(JobEnd.COMPLETED, Category.SUCCESS, Category.SUCCESS, dispute, T0, now,
                           dispute_id=None if dispute is DisputeState.NONE else UUID(int=9))


def abort_facts(now=LATE) -> SettlementFacts:
    return SettlementFacts(JobEnd.NO_JOB_ABORT, None, None, DisputeState.NONE, None, now)


@pytest.fixture
def store() -> ReferenceStore:
    return ReferenceStore()


def add(store: ReferenceStore, facts, *, kind=ObligationKind.ADMITTED_JOB, bound=True) -> UUID:
    intent_id = uuid4()
    store.obligations[intent_id] = Obligation(kind, bound, facts)
    return intent_id


def test_bset_c_01_r290_02_two_deciders_with_different_ids_end_with_one_canonical_identity(store):
    intent = add(store, signed_facts())
    first = store.decide(intent_id=intent, proposed_action_id=action_id(1))
    second = store.decide(intent_id=intent, proposed_action_id=action_id(2))
    assert first.outcome is SettleOutcome.ENQUEUED
    assert second.outcome is SettleOutcome.ALREADY_DECIDED
    assert second.settlement == first.settlement
    assert second.settlement.action_id == action_id(1)  # the loser's proposal never reaches the answer
    assert len(store.actions) == 1


def test_bset_c_02_r290_02_eight_concurrent_deciders_commit_exactly_one_action(store):
    intent = add(store, signed_facts())
    barrier = threading.Barrier(8)
    results: list[SettleResult] = []

    def decider(number: int) -> None:
        barrier.wait()
        results.append(store.decide(intent_id=intent, proposed_action_id=action_id(number + 1)))

    threads = [threading.Thread(target=decider, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(result.outcome.value for result in results) == ["ALREADY_DECIDED"] * 7 + ["ENQUEUED"]
    assert len({result.settlement.action_id for result in results}) == 1
    assert len(store.actions) == 1


def test_bset_c_03_r290_02_lost_ack_after_commit_is_settled_by_readback_and_same_identity(store):
    intent = add(store, signed_facts())
    store.lose_answer = "after"
    with pytest.raises(CommitOutcomeUnknown):
        store.decide(intent_id=intent, proposed_action_id=action_id(7))
    stored = store.read_settlement(intent_id=intent)
    assert stored is not None and stored.action_id == action_id(7)
    retry = store.decide(intent_id=intent, proposed_action_id=action_id(7))
    assert retry.outcome is SettleOutcome.ALREADY_DECIDED and retry.settlement == stored
    # Even a retry that drew a new id (a defect in the caller) cannot change the stored identity.
    assert store.decide(intent_id=intent, proposed_action_id=action_id(8)).settlement == stored


def test_bset_c_04_lost_ack_before_commit_reads_back_absent_and_the_same_id_then_commits(store):
    intent = add(store, signed_facts())
    store.lose_answer = "before"
    with pytest.raises(CommitOutcomeUnknown):
        store.decide(intent_id=intent, proposed_action_id=action_id(7))
    assert store.read_settlement(intent_id=intent) is None
    retry = store.decide(intent_id=intent, proposed_action_id=action_id(7))
    assert retry.outcome is SettleOutcome.ENQUEUED and retry.settlement.action_id == action_id(7)


def test_bset_c_05_r290_03_no_job_abort_refunds_once_under_the_same_obligation_authority(store):
    intent = add(store, abort_facts(), kind=ObligationKind.NO_JOB_ABORT)
    assert store.find_undecided(limit=10) == (UndecidedObligation(intent, ObligationKind.NO_JOB_ABORT),)
    first = store.decide(intent_id=intent, proposed_action_id=action_id(1))
    assert first.outcome is SettleOutcome.ENQUEUED and first.settlement.decision is Decision.REFUND
    assert first.settlement.obligation_id == intent
    assert store.decide(intent_id=intent, proposed_action_id=action_id(2)).outcome is SettleOutcome.ALREADY_DECIDED
    assert store.find_undecided(limit=10) == ()


def test_bset_c_05_r290_03_no_settle_for_unbound_unknown_or_nonterminal(store):
    unbound = add(store, abort_facts(), kind=ObligationKind.NO_JOB_ABORT, bound=False)  # FUNDED but not BOUND
    queued = add(store, None)
    assert store.decide(intent_id=unbound, proposed_action_id=action_id(1)).outcome is SettleOutcome.NOT_FUNDED
    assert store.decide(intent_id=queued, proposed_action_id=action_id(1)).outcome is SettleOutcome.NOT_TERMINAL
    assert store.decide(intent_id=uuid4(), proposed_action_id=action_id(1)).outcome is SettleOutcome.NOT_FOUND
    assert store.actions == {}


def test_bset_c_06_open_dispute_and_open_window_hold_without_writing(store):
    held_open = add(store, signed_facts(dispute=DisputeState.OPEN))
    held_window = add(store, signed_facts(now=T0 + timedelta(hours=1)))
    one = store.decide(intent_id=held_open, proposed_action_id=action_id(1))
    two = store.decide(intent_id=held_window, proposed_action_id=action_id(1))
    assert (one.outcome, one.hold) == (SettleOutcome.HELD, HoldReason.DISPUTE_OPEN)
    assert (two.outcome, two.hold) == (SettleOutcome.HELD, HoldReason.DISPUTE_WINDOW_OPEN)
    assert store.actions == {}
    assert store.find_undecided(limit=10)  # still discoverable: held is not decided


def test_bset_c_07_divergent_stored_decision_is_a_conflict_and_is_never_rewritten(store):
    intent = add(store, signed_facts())
    store.actions[intent] = StoredSettlement(intent, uuid4(), action_id(5), Decision.REFUND)  # facts now say PAY
    result = store.decide(intent_id=intent, proposed_action_id=action_id(6))
    assert result.outcome is SettleOutcome.CONFLICT and result.settlement.action_id == action_id(5)
    assert store.actions[intent].decision is Decision.REFUND


def test_bset_c_07_a_committed_verdict_is_not_reversed_when_the_facts_later_hold(store):
    intent = add(store, signed_facts(dispute=DisputeState.OPEN))
    store.actions[intent] = StoredSettlement(intent, uuid4(), action_id(5), Decision.PAY)
    assert store.decide(intent_id=intent, proposed_action_id=action_id(6)).outcome is SettleOutcome.CONFLICT


def test_bset_c_08_resolved_dispute_decides_before_the_cutoff_with_its_corrected_category(store):
    corrected = SettlementFacts(
        JobEnd.COMPLETED, Category.SUCCESS, Category.WORKER_FAULT, DisputeState.UPHELD, T0, T0 + timedelta(hours=2),
        dispute_id=UUID(int=9), correction_version=1, corrected_by_dispute_id=UUID(int=9),
    )
    intent = add(store, corrected)
    result = store.decide(intent_id=intent, proposed_action_id=action_id(1))
    assert result.outcome is SettleOutcome.ENQUEUED and result.settlement.decision is Decision.REFUND
