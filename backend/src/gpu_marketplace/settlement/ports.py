"""PROPOSED B-SETTLE store port (``TV2_B_SETTLE_PREPARATION.md`` sections 3, 5 and 9).

No adapter, table or grant exists. The canonical settlement identity is the funded ``escrow_intents.intent_id``
(DEC-P3-BSETTLE-PREPARATION-01, Q4): ``SETTLE.obligation_id = intent_id`` and ``SETTLE.business_id = escrow_id``. The
same identity covers an admitted Job and a proven no-Job abort (Q7, R290-03), so there is one SETTLE authority and one
unique ``(kind, obligation_id)``; no second store exists for an abort refund.

One ``decide`` call is one transaction owned by the adapter. It takes the locks of section 5.1 of the preparation
document, reads the facts, runs ``policy.decide_settlement`` and enqueues the ``SETTLE`` action in the same transaction.
No RPC call, signing, send or sleep happens inside it.

Idempotency has two layers and they are not mixed (R290-02):

* Domain replay, decided here. The store serializes on the canonical obligation first and reads a previously committed
  action. If one exists with the same decision, the result is ``ALREADY_DECIDED`` and it carries the CANONICAL identity
  that is stored. The action id the caller proposed is ignored, so two deciders that proposed different ids both end with
  the winner's id and exactly one action. A different decision, or a stored identity that does not match the obligation,
  is ``CONFLICT``: an incident, never rewritten and never retried with a new id.
* Exact immutable action replay stays in A-RELAY (``enqueue_action``): ``ALREADY_RECORDED`` there still needs equal
  deployment, ``action_id``, kind, digest, obligation and ``call_fingerprint``. This port does not weaken it.

After ``CommitOutcomeUnknown`` the caller calls ``read_settlement`` and uses what it finds; the readback takes the lock
the in-doubt transaction held, so ``None`` means rolled back. It does not draw a second id before that readback.

``SettleActionFactory`` builds the ``NewAction``. TV3 owns the pure frozen-ABI builder (Q6); the port only fixes its
shape. The escrow, its deployment key, payer and payee come from the stored intent, never from the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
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


class ObligationKind(StrEnum):
    ADMITTED_JOB = "ADMITTED_JOB"  # escrow_intents.state = ADMITTED, Job reached a terminal state
    NO_JOB_ABORT = "NO_JOB_ABORT"  # escrow_intents.state = ABORTED_NO_JOB with a finalized BOUND escrow


@dataclass(frozen=True)
class UndecidedObligation:
    """A discovery hint. It is never a decision: ``decide`` re-reads every fact under its locks."""

    intent_id: UUID
    kind: ObligationKind
    decided_at: datetime | None = None  # the intent's decision time: the discovery cursor position

    def __post_init__(self) -> None:
        require(isinstance(self.intent_id, UUID) and isinstance(self.kind, ObligationKind), "obligation")
        require(self.decided_at is None or isinstance(self.decided_at, datetime), "decided_at")

    def cursor(self) -> "DiscoveryCursor":
        return DiscoveryCursor(self.decided_at, self.intent_id)


@dataclass(frozen=True)
class DiscoveryCursor:
    """Keyset position ``(decided_at, intent_id)``. The caller advances it past every row it examined, eligible or not,
    so a held prefix cannot starve a later eligible obligation (R290-07)."""

    decided_at: datetime
    intent_id: UUID

    def __post_init__(self) -> None:
        require(isinstance(self.decided_at, datetime) and isinstance(self.intent_id, UUID), "cursor")


class SettleOutcome(StrEnum):
    ENQUEUED = "ENQUEUED"  # this call committed the one SETTLE action
    ALREADY_DECIDED = "ALREADY_DECIDED"  # a committed action with the same decision exists; its identity is returned
    HELD = "HELD"  # the policy waits; nothing was written
    NOT_FUNDED = "NOT_FUNDED"  # no finalized BOUND escrow: unbound FUNDED, unknown chain state or legacy Job
    # Required evidence is absent, stale, quarantined or contradictory. Nothing is written. A missing or stale
    # checkpoint is retryable; the obligation stays discoverable. Never a proof that the obligation does not exist.
    EVIDENCE_UNAVAILABLE = "EVIDENCE_UNAVAILABLE"
    NOT_TERMINAL = "NOT_TERMINAL"  # the intent is not admitted to a terminal Job or a proven no-Job abort
    NOT_FOUND = "NOT_FOUND"
    # A different decision, or a stored identity that does not match the obligation. An incident: nothing is rewritten.
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class StoredSettlement:
    """The committed SETTLE action of an obligation; ``calldata`` is not part of it."""

    obligation_id: UUID
    action_ref: UUID
    action_id: bytes
    decision: Decision

    def __post_init__(self) -> None:
        require(isinstance(self.obligation_id, UUID) and isinstance(self.action_ref, UUID), "id")
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require(isinstance(self.decision, Decision), "decision")


@dataclass(frozen=True)
class SettleResult:
    outcome: SettleOutcome
    settlement: StoredSettlement | None = None  # ENQUEUED and ALREADY_DECIDED; the stored one for CONFLICT if readable
    hold: HoldReason | None = None  # HELD only

    def __post_init__(self) -> None:
        require(isinstance(self.outcome, SettleOutcome), "outcome")
        outcome = self.outcome
        if outcome in (SettleOutcome.ENQUEUED, SettleOutcome.ALREADY_DECIDED):
            require(isinstance(self.settlement, StoredSettlement), "settlement")
        elif outcome is SettleOutcome.CONFLICT:
            require(self.settlement is None or isinstance(self.settlement, StoredSettlement), "settlement")
        else:
            require(self.settlement is None, "settlement")
        require(isinstance(self.hold, HoldReason) if outcome is SettleOutcome.HELD else self.hold is None, "hold")


def replay_outcome(
    stored: StoredSettlement | None, *, intent_id: UUID, verdict: Decision
) -> SettleOutcome | None:
    """The domain-replay rule of the module docstring, pure so the adapter and its fakes share one reading.

    ``None`` means no action is stored and the caller may enqueue its own. A stored action for another obligation is
    never accepted as this one.
    """
    require(isinstance(intent_id, UUID) and isinstance(verdict, Decision), "replay")
    if stored is None:
        return None
    if stored.obligation_id != intent_id or stored.decision is not verdict:
        return SettleOutcome.CONFLICT
    return SettleOutcome.ALREADY_DECIDED


class SettlementStore(Protocol):
    """Raises ``CommitOutcomeUnknown`` when a commit cannot be confirmed and ``SettlementStoreUnavailable`` otherwise."""

    def decide(self, *, intent_id: UUID, proposed_action_id: bytes) -> SettleResult:
        """``proposed_action_id`` is used only if this call is the first to commit a SETTLE for the intent."""
        ...

    def read_settlement(self, *, intent_id: UUID) -> StoredSettlement | None:
        """Takes the canonical obligation lock the in-doubt transaction holds, then reads, so ``None`` means rolled back."""
        ...

    def find_undecided(self, *, limit: int, after: DiscoveryCursor | None = None) -> tuple[UndecidedObligation, ...]:
        """Read only, no lock: obligations with no SETTLE action, admitted and no-Job abort alike, in ``(decided_at,
        intent_id)`` order strictly after ``after``. Held ones are returned too; the caller rotates the cursor."""
        ...
