"""Bounded evidence of the acknowledgements one process issued (GBA-3, GBA-5, GBA-10; TV1 #159 comment 7433044079).

The evidence lives in memory. An unanswered acknowledgement is never dropped to make room: when nothing answered is
left to drop, a new one is deferred before it writes. Port calls run as the native ``gpm_manager_app`` login; the
capacities are explicit test values. Without the disposable cluster the database tests are NOT_RUN.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    FenceAcknowledged,
    FenceAcknowledgementDeferred,
    FenceContradiction,
    FenceLost,
    FenceWriteRolledBack,
    IntentOpened,
    SettlementKind,
)
from gpu_marketplace.repositories.finalization_fence import IssuedAcknowledgements
from test_finalization_repository_support import (  # noqa: F401  (fixture)
    RunningJob,
    build_port,
    manager_engine,
    manager_uow,
)
from test_settlement_fence_repository_postgres import job_id, no_effect, owner, slot  # noqa: F401  (fixture)

_IDLE = ("IDLE", 3, "NO_EFFECT", None)
_CLOSED = ("CLOSED", 2, "NO_EFFECT", None)


class Faults:
    """Sessions whose next ``COMMIT`` can lose its answer, durably or not."""

    def __init__(self) -> None:
        self.next: str | None = None
        faults = self

        class Faulty(Session):
            def commit(self) -> None:
                mode, faults.next = faults.next, None
                if mode == "not-durable":
                    raise ConnectionError("lost")
                super().commit()
                if mode == "durable":
                    raise ConnectionError("lost")

        self.session_class = Faulty


def _port(engine: Engine, capacity: int, faults: Faults | None = None, instance: uuid.UUID | None = None) -> Any:
    options = {} if faults is None else {"session_class": faults.session_class}
    return build_port(manager_uow(engine, **options), owner_instance=instance, acknowledgement_capacity=capacity)


def _lose(port: Any, faults: Faults, closure: Any, mode: str) -> None:
    faults.next = mode
    with pytest.raises(CommitOutcomeUnknown) as caught:
        port.acknowledge(closure)
    assert caught.value.expected.closure == closure


def _contradict(owner: Engine, job: RunningJob) -> None:
    """Only the database owner can do this: it models a write the guards cannot see."""
    with owner.begin() as c:
        c.execute(
            text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"),
            {"j": job.job_id},
        )


def test_repeated_settlements_keep_the_evidence_within_its_capacity(owner: Engine, manager_engine: Engine) -> None:
    port = _port(manager_engine, 2)
    closures = []
    for _ in range(5):
        job, outcome = no_effect(port, owner)
        assert port.acknowledge(outcome.closure) == FenceAcknowledged(job_id(job))
        closures.append((job, outcome.closure))

    assert len(port._acknowledgements) == 2
    # The newest answered ones are still repeatable; an older one is only answered as lost, and writes nothing.
    job, closure = closures[-1]
    assert port.acknowledge(closure) == FenceAcknowledged(job_id(job))
    job, closure = closures[0]
    assert port.acknowledge(closure) == FenceLost(job_id(job))
    assert slot(owner, job) == _IDLE


@pytest.mark.parametrize("mode", ["durable", "not-durable"])
def test_an_unanswered_acknowledgement_is_never_dropped_for_a_new_one(
    owner: Engine, manager_engine: Engine, mode: str
) -> None:
    faults = Faults()
    port = _port(manager_engine, 1, faults)
    first, lost = no_effect(port, owner)
    second, waiting = no_effect(port, owner)
    _lose(port, faults, lost.closure, mode)
    reports: list[Any] = []

    for _ in range(3):
        assert port.acknowledge(waiting.closure, report=reports.append) == FenceAcknowledgementDeferred(job_id(second))

    assert slot(owner, second) == _CLOSED
    assert [r.disposition for r in reports] == [CleanupDisposition.CLEAN] * 3
    # Repeating the unanswered one needs no new room; once answered it makes room for the other.
    assert port.acknowledge(lost.closure) == FenceAcknowledged(job_id(first))
    assert slot(owner, first) == _IDLE
    assert port.acknowledge(waiting.closure) == FenceAcknowledged(job_id(second))
    assert slot(owner, second) == _IDLE
    assert len(port._acknowledgements) == 1


def test_a_lost_answer_is_still_known_after_a_newer_intent_took_the_slot(
    owner: Engine, manager_engine: Engine
) -> None:
    faults = Faults()
    port = _port(manager_engine, 1, faults)
    job, outcome = no_effect(port, owner)
    _lose(port, faults, outcome.closure, "durable")
    newer = port.open_intent(job_id(job), SettlementKind.FALLBACK, uuid.uuid4())
    assert type(newer) is IntentOpened, newer
    held = slot(owner, job)

    assert port.acknowledge(outcome.closure) == FenceAcknowledged(job_id(job))
    assert slot(owner, job) == held


def test_a_restarted_process_has_no_evidence_even_on_the_same_instance_id(
    owner: Engine, manager_engine: Engine
) -> None:
    faults, instance = Faults(), uuid.uuid4()
    port = _port(manager_engine, 4, faults, instance)
    job, outcome = no_effect(port, owner)
    _lose(port, faults, outcome.closure, "durable")

    assert _port(manager_engine, 4, instance=instance).acknowledge(outcome.closure) == FenceLost(job_id(job))
    assert slot(owner, job) == _IDLE


def test_a_proven_rollback_withdraws_the_evidence(owner: Engine, manager_engine: Engine) -> None:
    port = _port(manager_engine, 1)
    first, refused = no_effect(port, owner)
    second, other = no_effect(port, owner)
    with owner.begin() as c:
        c.execute(
            text(
                "CREATE FUNCTION public.fn_t_refuse() RETURNS trigger LANGUAGE plpgsql AS "
                "$t$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = '23514'; END; $t$"
            )
        )
        c.execute(
            text(
                "CREATE CONSTRAINT TRIGGER trg_t_refuse AFTER UPDATE ON public.execution_attempts "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.fn_t_refuse()"
            )
        )

    outcome = port.acknowledge(refused.closure)

    assert type(outcome) is FenceWriteRolledBack and outcome.sqlstate == "23514"
    assert (slot(owner, first), len(port._acknowledgements)) == (_CLOSED, 0)
    with owner.begin() as c:
        c.execute(text("DROP TRIGGER trg_t_refuse ON public.execution_attempts"))
    assert port.acknowledge(other.closure) == FenceAcknowledged(job_id(second))


def test_a_full_evidence_set_still_lets_a_contradiction_tighten(owner: Engine, manager_engine: Engine) -> None:
    faults = Faults()
    port = _port(manager_engine, 1, faults)
    _, lost = no_effect(port, owner)
    job, outcome = no_effect(port, owner)
    _lose(port, faults, lost.closure, "durable")
    _contradict(owner, job)

    assert port.acknowledge(outcome.closure) == FenceContradiction(job_id(job))
    assert slot(owner, job) == ("UNRESOLVED", 3, "NO_EFFECT", "CONTRADICTION")


def test_a_slot_that_can_never_be_acknowledged_frees_its_evidence(owner: Engine, manager_engine: Engine) -> None:
    faults = Faults()
    port = _port(manager_engine, 1, faults)
    held, lost = no_effect(port, owner)
    job, outcome = no_effect(port, owner)
    _lose(port, faults, lost.closure, "not-durable")
    _contradict(owner, held)

    assert port.acknowledge(lost.closure) == FenceContradiction(job_id(held))

    assert len(port._acknowledgements) == 0
    assert port.acknowledge(outcome.closure) == FenceAcknowledged(job_id(job))


# --- the evidence set itself (no database) -------------------------------------------


def test_a_late_proof_of_an_earlier_rollback_keeps_a_newer_unanswered_send() -> None:
    evidence, key = IssuedAcknowledgements(1), (uuid.uuid4(), 2)
    earlier = evidence.issue(key)
    newer = evidence.issue(key)
    assert earlier is not None and newer is not None

    evidence.withdraw(key, earlier)

    assert evidence.knows(key)
    assert evidence.issue((uuid.uuid4(), 2)) is None
    evidence.withdraw(key, newer)
    assert not evidence.knows(key)


@pytest.mark.parametrize("capacity", [0, -1, True, 1.5, None])
def test_the_capacity_is_an_explicit_positive_integer(capacity: Any) -> None:
    with pytest.raises(ValueError, match="acknowledgement_capacity"):
        FinalizationRepository(
            object(),  # type: ignore[arg-type]
            max_bytes=1,
            max_depth=1,
            owner_instance=uuid.uuid4(),
            acknowledgement_capacity=capacity,
        )
