"""``deadline_fallback`` and ``reconcile_settlement`` under the Gate B fence over real PostgreSQL (GBA-4..6, GBA-8).

The port calls log in as the native ``gpm_manager_app`` role. ``T1`` and the acknowledgement come from
``FinalizationRepository`` composed with the same owner instance. Without the disposable cluster every test is
NOT_RUN.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.repositories.deadline_fallback import FenceAction
from gpu_marketplace.repositories.finalization_contract import (
    AlreadyTerminalNoop,
    ClosureExpectation,
    CommitOutcomeUnknown,
    ContinueCandidateScan,
    FenceAcknowledged,
    FenceHeld,
    FenceLost,
    FenceState,
    GraphClass,
    IntentOpened,
    NoEffectClosed,
    NotSettled,
    NotYetDue,
    SettlementKind,
    SystemFaultFinalized,
    UnresolvedReason,
)
from test_deadline_fallback_postgres import (  # noqa: F401  (fixtures)
    Due,
    Fenced,
    _due,
    _losing_the_ack,
    _on_time,
    _port,
    _receipt,
    _snapshot,
    manager,
    native,
    owner,
)

FALLBACK = SettlementKind.FALLBACK
Sessions = sessionmaker[Session]


def slot(owner: Engine, due: Due) -> tuple[str, int, str | None, str | None]:
    with owner.connect() as c:
        return tuple(
            c.execute(
                text(
                    "SELECT settlement_state, settlement_version, settlement_closed_as, settlement_unresolved_reason "
                    "FROM execution_attempts WHERE attempt_id = :a"
                ),
                {"a": due.attempt_id},
            ).one()
        )


def lost_t2(manager: Sessions, due: Due, port: Fenced, *, durable: bool) -> tuple[Any, Any]:
    """An intent whose ``T2`` answer is lost. Returns the intent and the expectation."""
    intent = port.open(due.job_id)
    losing = _port(_losing_the_ack(manager, durable=durable), owner_instance=port.instance)
    with pytest.raises(CommitOutcomeUnknown) as caught:
        losing.settlement.deadline_fallback(due.job_id, intent)
    return intent, caught.value.expected


def test_the_fallback_commits_its_effects_and_closure_together(owner: Engine, manager: Sessions) -> None:
    due = _due(owner)
    port = _port(manager)
    intent = port.open(due.job_id)

    outcome = port.settlement.deadline_fallback(due.job_id, intent)

    assert type(outcome) is SystemFaultFinalized
    assert slot(owner, due) == ("CLOSED", 2, "COMMITTED", None)
    again = port.repository.open_intent(due.job_id, FALLBACK, uuid.uuid4())
    assert again == AlreadyTerminalNoop(due.job_id)


@pytest.mark.parametrize("case", ["not-due", "pending"])
def test_an_answer_without_a_write_closes_no_effect(owner: Engine, manager: Sessions, case: str) -> None:
    due = _due(owner, deadline_in=timedelta(hours=1) if case == "not-due" else timedelta(seconds=-5))
    if case == "pending":
        with owner.begin() as c:
            _receipt(c, due, received=_on_time(due))
    port = _port(manager)
    intent = port.open(due.job_id)
    before = _snapshot(owner)

    outcome = port.settlement.deadline_fallback(due.job_id, intent)

    assert type(outcome) is NoEffectClosed
    assert type(outcome.outcome) is (NotYetDue if case == "not-due" else ContinueCandidateScan)
    assert slot(owner, due) == ("CLOSED", 2, "NO_EFFECT", None)
    assert _snapshot(owner) == before
    assert port.repository.acknowledge(outcome.closure) == FenceAcknowledged(due.job_id)


def test_only_the_open_fallback_intent_of_this_job_is_accepted(owner: Engine, manager: Sessions) -> None:
    due, other = _due(owner), _due(owner)
    port = _port(manager)
    intent = port.open(due.job_id)
    before = _snapshot(owner)

    with pytest.raises(ValueError, match="intent"):
        port.settlement.deadline_fallback(other.job_id, intent)
    with pytest.raises(ValueError, match="intent"):
        port.settlement.deadline_fallback(due.job_id, intent._replace(kind=SettlementKind.FINALIZE))
    assert port.settlement.deadline_fallback(due.job_id, intent._replace(version=7)) == FenceLost(due.job_id)
    # A restarted process owns nothing, whatever it remembers of the identity.
    assert _port(manager).settlement.deadline_fallback(due.job_id, intent) == FenceLost(due.job_id)

    assert _snapshot(owner) == before
    assert slot(owner, due) == ("OPEN", 1, None, None)


@pytest.mark.parametrize("state", [FenceState.OPEN, FenceState.UNRESOLVED])
def test_a_due_job_with_a_held_slot_gets_no_fallback(owner: Engine, manager: Sessions, state: FenceState) -> None:
    due = _due(owner)
    port = _port(manager)
    intent = port.open(due.job_id)
    if state is FenceState.UNRESOLVED:
        port.repository.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN)
    before = _snapshot(owner)

    held = _port(manager).repository.open_intent(due.job_id, FALLBACK, uuid.uuid4())

    assert held == FenceHeld(due.job_id, state)
    assert _snapshot(owner) == before


def test_the_unlocked_hint_opens_nothing(owner: Engine, manager: Sessions) -> None:
    waiting = _due(owner, deadline_in=timedelta(hours=1))
    pending, due = _due(owner), _due(owner)
    with owner.begin() as c:
        inbox, _ = _receipt(c, pending, received=_on_time(pending))
    port = _port(manager)

    assert port.settlement.fallback_hint(waiting.job_id) == NotYetDue(waiting.job_id, waiting.deadline)
    hint = port.settlement.fallback_hint(pending.job_id)
    assert type(hint) is ContinueCandidateScan and hint.first_pending_cursor.inbox_id == inbox
    assert port.settlement.fallback_hint(due.job_id) is None
    port.deadline_fallback(due.job_id)
    assert port.settlement.fallback_hint(due.job_id) == AlreadyTerminalNoop(due.job_id)
    assert slot(owner, waiting) == slot(owner, pending) == ("IDLE", 0, None, None)


# --- reconciliation -------------------------------------------------------------------


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_a_lost_fallback_answer_is_finished_or_tightened(owner: Engine, manager: Sessions, durable: bool) -> None:
    due = _due(owner)
    port = _port(manager)
    intent, expected = lost_t2(manager, due, port, durable=durable)
    assert (expected.operation_id, expected.version) == (intent.operation_id, intent.version)
    before = _snapshot(owner), slot(owner, due)

    answer = port.settlement.reconcile_settlement(expected)

    if durable:
        assert (answer.action, answer.reason) == (FenceAction.FINISHED, None)
    else:
        assert answer.answer == NotSettled(GraphClass.RUNNING)
        assert (answer.action, answer.reason) == (FenceAction.TIGHTEN, UnresolvedReason.COMMIT_UNKNOWN)
    assert (_snapshot(owner), slot(owner, due)) == before  # reconciliation writes nothing
    # Another process only reads.
    assert _port(manager).settlement.reconcile_settlement(expected).action is FenceAction.HELD


def test_an_unresolved_slot_stays_held_whatever_the_graph_says(owner: Engine, manager: Sessions) -> None:
    due = _due(owner)
    port = _port(manager)
    intent, expected = lost_t2(manager, due, port, durable=False)
    port.repository.mark_unresolved(intent, UnresolvedReason.COMMIT_UNKNOWN)

    answer = port.settlement.reconcile_settlement(expected)

    assert (answer.answer, answer.action) == (NotSettled(GraphClass.RUNNING), FenceAction.HELD)
    assert port.settlement.deadline_fallback(due.job_id, intent) == FenceLost(due.job_id)


def test_an_open_slot_over_a_settled_graph_is_a_contradiction(owner: Engine, manager: Sessions) -> None:
    due = _due(owner)
    port = _port(manager)
    _, expected = lost_t2(manager, due, port, durable=False)
    with owner.begin() as c:  # only the owner can do this: a write the guards cannot see
        c.execute(
            text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"),
            {"j": due.job_id},
        )

    answer = port.settlement.reconcile_settlement(expected)

    assert (answer.action, answer.reason) == (FenceAction.TIGHTEN, UnresolvedReason.CONTRADICTION)


def test_a_durable_closure_without_effect_is_acknowledged_once(owner: Engine, manager: Sessions) -> None:
    due = _due(owner, deadline_in=timedelta(hours=1))
    port = _port(manager)
    intent = port.open(due.job_id)
    losing = _port(_losing_the_ack(manager, durable=True), owner_instance=port.instance)
    with pytest.raises(CommitOutcomeUnknown) as caught:
        losing.settlement.deadline_fallback(due.job_id, intent)
    expected = caught.value.expected
    assert type(expected) is ClosureExpectation
    with pytest.raises(TypeError):
        port.settlement.reconcile_settlement(expected)  # a closure is confirmed by acknowledging it

    assert port.repository.acknowledge(expected.closure) == FenceAcknowledged(due.job_id)
    assert slot(owner, due) == ("IDLE", 3, "NO_EFFECT", None)


def test_the_startup_read_counts_held_slots_and_blocks_no_other_job(owner: Engine, manager: Sessions) -> None:
    held, unresolved, done, free = (_due(owner) for _ in range(4))
    port = _port(manager)
    port.open(held.job_id)
    port.repository.mark_unresolved(port.open(unresolved.job_id), UnresolvedReason.COMMIT_UNKNOWN)
    port.deadline_fallback(done.job_id)

    report = _port(manager).repository.fence_report()

    assert (report.open, report.closed, report.unresolved, report.finished) == (1, 0, 1, 1)
    assert report.held_gpus == 2
    assert type(_port(manager).repository.open_intent(free.job_id, FALLBACK, uuid.uuid4())) is IntentOpened
