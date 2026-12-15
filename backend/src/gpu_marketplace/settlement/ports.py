"""PROPOSED B-SETTLE store port (``TV2_B_SETTLE_PREPARATION.md`` sections 5 and 9).

No adapter, table or grant exists. One ``decide_for_job`` call is one transaction owned by the adapter. It takes the
locks of section 5.1 of the preparation document, reads the facts, runs ``policy.decide_settlement`` and enqueues the
``SETTLE`` action in the same transaction. No RPC call, signing, send or sleep happens inside it.

* The caller draws ``action_id`` (32 random non-zero bytes) once per obligation, before the first call, and passes the
  same value to every retry. After ``CommitOutcomeUnknown`` it calls ``read_settlement`` and never draws another.
* ``SettleActionFactory`` builds the ``NewAction``: selector, calldata and the expected digest of ``SIGNING.md``
  section 8. Its owner is open (question Q6); the port only fixes its shape.
* The escrow, its deployment key and its payer and payee come from the stored intent, never from the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_relay.ports import NewAction
from gpu_marketplace.common.chain_values import DeploymentKey, require, require_bytes
from gpu_marketplace.settlement.policy import Decision, HoldReason


class SettlementStoreUnavailable(Exception):
    """The store failed with nothing durable. Carries no SQL, key or value."""


@dataclass(frozen=True)
class EscrowRef:
    """The escrow of a funded intent, on the deployment that holds it (not the currently pinned one)."""

    deployment: DeploymentKey
    escrow_id: bytes

    def __post_init__(self) -> None:
        require(isinstance(self.deployment, DeploymentKey), "deployment")
        require_bytes(self.escrow_id, 32, "escrow_id", nonzero=True)


class SettleActionFactory(Protocol):
    def build(self, *, escrow: EscrowRef, decision: Decision, action_id: bytes, obligation_id: UUID) -> NewAction:
        """A ``SETTLE`` action whose ``decision``, ``business_id`` (the escrow id) and digest are consistent."""
        ...


class SettleOutcome(StrEnum):
    ENQUEUED = "ENQUEUED"  # a new SETTLE action committed with this decision
    ALREADY_RECORDED = "ALREADY_RECORDED"  # the stored action has the same identity and the same decision
    HELD = "HELD"  # the policy waits; nothing was written
    NOT_FUNDED = "NOT_FUNDED"  # legacy or unfunded Job: no obligation exists
    NOT_TERMINAL = "NOT_TERMINAL"  # the Job has no terminal state yet
    NOT_FOUND = "NOT_FOUND"
    # A different decision or action identity is already stored for this obligation. A defect: nothing is rewritten.
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class SettleResult:
    outcome: SettleOutcome
    decision: Decision | None = None  # ENQUEUED, ALREADY_RECORDED; the stored decision for CONFLICT
    hold: HoldReason | None = None  # HELD only

    def __post_init__(self) -> None:
        require(isinstance(self.outcome, SettleOutcome), "outcome")
        outcome = self.outcome
        if outcome in (SettleOutcome.ENQUEUED, SettleOutcome.ALREADY_RECORDED):
            require(isinstance(self.decision, Decision), "decision")
        elif outcome is SettleOutcome.CONFLICT:
            require(self.decision is None or isinstance(self.decision, Decision), "decision")
        else:
            require(self.decision is None, "decision")
        require(isinstance(self.hold, HoldReason) if outcome is SettleOutcome.HELD else self.hold is None, "hold")


@dataclass(frozen=True)
class StoredSettlement:
    """Readback of a committed SETTLE action; ``calldata`` is not part of it."""

    obligation_id: UUID
    action_ref: UUID
    action_id: bytes
    decision: Decision

    def __post_init__(self) -> None:
        require(isinstance(self.obligation_id, UUID) and isinstance(self.action_ref, UUID), "id")
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require(isinstance(self.decision, Decision), "decision")


class SettlementStore(Protocol):
    """Raises ``CommitOutcomeUnknown`` when a commit cannot be confirmed and ``SettlementStoreUnavailable`` otherwise."""

    def decide_for_job(self, *, job_id: UUID, action_id: bytes) -> SettleResult: ...

    def read_settlement(self, *, job_id: UUID) -> StoredSettlement | None:
        """Takes the Listing and Job locks the in-doubt transaction holds, then reads, so ``None`` means rolled back."""
        ...

    def find_undecided(self, *, limit: int) -> tuple[UUID, ...]:
        """Read only, no lock: terminal funded Jobs with no SETTLE action. A hint, never a decision."""
        ...
