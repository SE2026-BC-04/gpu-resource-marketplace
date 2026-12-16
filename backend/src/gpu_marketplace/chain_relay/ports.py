"""PROPOSED B04D ports for A-RELAY and the action writers (interface §2.3, §4, §5.1).

No adapter, table or grant exists. ``ChainActionStore.enqueue`` joins the writer's transaction, so the obligation and
its action commit together; every ``RelayStore`` call is one transaction owned by the adapter. No RPC call, signing or
send happens inside a database transaction. A call whose commit is not confirmed raises ``CommitOutcomeUnknown``.

Ownership (DEC-P3-PARALLEL-EXECUTION-01): the Manager enqueues provider actions with the provider state change;
A-RELAY owns the lane lease, ``authorize_send``, nonce, stored signed bytes and rebroadcast.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.common.chain_values import DeploymentKey, require, require_bytes, require_int


class ActionKind(StrEnum):
    MINT_CLAIM = "MINT_CLAIM"
    REGISTER_PROVIDER = "REGISTER_PROVIDER"
    UPDATE_PROVIDER = "UPDATE_PROVIDER"
    DEACTIVATE_PROVIDER = "DEACTIVATE_PROVIDER"
    REACTIVATE_PROVIDER = "REACTIVATE_PROVIDER"
    BIND = "BIND"
    SETTLE = "SETTLE"
    PUBLISH = "PUBLISH"


class SignerRole(StrEnum):
    FAUCET_MINTER = "FAUCET_MINTER"
    REGISTRAR = "REGISTRAR"
    BINDER = "BINDER"
    SETTLEMENT = "SETTLEMENT"
    ANCHOR_PUBLISHER = "ANCHOR_PUBLISHER"


SIGNER_ROLE_OF: dict[ActionKind, SignerRole] = {
    ActionKind.MINT_CLAIM: SignerRole.FAUCET_MINTER,
    ActionKind.REGISTER_PROVIDER: SignerRole.REGISTRAR,
    ActionKind.UPDATE_PROVIDER: SignerRole.REGISTRAR,
    ActionKind.DEACTIVATE_PROVIDER: SignerRole.REGISTRAR,
    ActionKind.REACTIVATE_PROVIDER: SignerRole.REGISTRAR,
    ActionKind.BIND: SignerRole.BINDER,
    ActionKind.SETTLE: SignerRole.SETTLEMENT,
    ActionKind.PUBLISH: SignerRole.ANCHOR_PUBLISHER,
}


@dataclass(frozen=True)
class NewAction:
    deployment: DeploymentKey
    action_id: bytes
    kind: ActionKind
    selector: bytes
    calldata: bytes
    decision: int | None  # 1 or 2, exactly for SETTLE
    expected_digest: bytes
    business_id: bytes
    obligation_id: UUID

    def __post_init__(self) -> None:
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require(isinstance(self.kind, ActionKind), "kind")
        require_bytes(self.selector, 4, "selector")
        require(type(self.calldata) is bytes and self.calldata[:4] == self.selector, "calldata")
        is_settle = self.kind is ActionKind.SETTLE
        if is_settle:
            require(type(self.decision) is int and self.decision in (1, 2), "decision")
        else:
            require(self.decision is None, "decision")
        require_bytes(self.expected_digest, 32, "expected_digest", nonzero=True)
        require_bytes(self.business_id, 32, "business_id", nonzero=True)

    def call_fingerprint(self) -> bytes:
        """R215-07: the value the insert guard sets from the stored row; an enqueuer compares for exact equality."""
        fields = (
            self.deployment.chain_id.to_bytes(8, "big"),
            self.deployment.contract,
            self.deployment.deployment_id,
            self.action_id,
            self.kind.value.encode("ascii"),
            self.selector,
            self.calldata,
            b"" if self.decision is None else self.decision.to_bytes(8, "big"),
            self.expected_digest,
            self.business_id,
            self.obligation_id.bytes,
        )
        framed = b"".join(len(value).to_bytes(4, "big") + value for value in fields)
        return hashlib.sha256(b"GPM:CHAIN-ACTION:V1\n" + framed).digest()


class EnqueueResult(StrEnum):
    CREATED = "CREATED"
    ALREADY_RECORDED = "ALREADY_RECORDED"  # deployment key, action_id, kind, digest, obligation and fingerprint equal
    ACTION_CONFLICT = "ACTION_CONFLICT"


@dataclass(frozen=True)
class StoredAction:
    """The identity of an action row; ``calldata`` is not readable by the enqueuing roles."""

    action_ref: UUID
    deployment: DeploymentKey
    action_id: bytes
    kind: ActionKind
    expected_digest: bytes
    obligation_id: UUID
    call_fingerprint: bytes

    def records(self, action: NewAction) -> bool:
        """``ALREADY_RECORDED`` only when all of the identity is equal; otherwise ``ACTION_CONFLICT``."""
        return (
            self.deployment == action.deployment
            and self.action_id == action.action_id
            and self.kind is action.kind
            and self.expected_digest == action.expected_digest
            and self.obligation_id == action.obligation_id
            and self.call_fingerprint == action.call_fingerprint()
        )


class ChainActionStore(Protocol):
    def enqueue(self, action: NewAction) -> EnqueueResult: ...

    def read_action(self, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None:
        """Readback for ``enqueue`` when the writer's commit is unknown."""
        ...


@dataclass(frozen=True)
class LaneKey:
    chain_id: int
    signer: bytes

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id")
        require_bytes(self.signer, 20, "signer", nonzero=True)


@dataclass(frozen=True)
class LaneClaim:
    """A lease. It fences by itself: a write after the database expiry is ``STALE_LANE``."""

    lane: LaneKey
    owner: str
    generation: int
    lane_version: int
    expires_at: datetime


@dataclass(frozen=True)
class PendingAction:
    action_ref: UUID
    action: NewAction
    version: int
    due_at: datetime


@dataclass(frozen=True)
class SignedAttempt:
    """The adapter has decoded ``signed_tx`` and checked chain, signer, nonce, recipient, data, value and hash."""

    action_ref: UUID
    nonce: int
    signed_tx: bytes
    tx_hash: bytes
    replaces: UUID | None
    cleared_block_number: int | None  # both set only when this is a new nonce for the action
    cleared_block_hash: bytes | None

    def __post_init__(self) -> None:
        require_int(self.nonce, "nonce")
        require(type(self.signed_tx) is bytes and len(self.signed_tx) > 0, "signed_tx")
        require_bytes(self.tx_hash, 32, "tx_hash")
        require((self.cleared_block_number is None) == (self.cleared_block_hash is None), "cleared_block_hash")
        if self.cleared_block_number is not None:
            require_int(self.cleared_block_number, "cleared_block_number")
            require_bytes(self.cleared_block_hash, 32, "cleared_block_hash")


class LaneResult(StrEnum):
    READY = "READY"
    BEHIND = "BEHIND"


class OpenAttemptResult(StrEnum):
    OPENED = "OPENED"
    LANE_BUSY = "LANE_BUSY"
    STALE_LANE = "STALE_LANE"
    LANE_QUARANTINED = "LANE_QUARANTINED"
    ACTION_CLOSED = "ACTION_CLOSED"
    ACTION_QUARANTINED = "ACTION_QUARANTINED"  # no new nonce and no replacement
    NOT_CLEARED = "NOT_CLEARED"
    BYTES_MISMATCH = "BYTES_MISMATCH"


@dataclass(frozen=True)
class OpenedAttempt:
    result: OpenAttemptResult
    attempt_id: UUID | None  # set exactly when OPENED


class SendRefusal(StrEnum):
    STALE_LANE = "STALE_LANE"
    LANE_QUARANTINED = "LANE_QUARANTINED"
    ACTION_QUARANTINED = "ACTION_QUARANTINED"
    STREAM_QUARANTINED = "STREAM_QUARANTINED"
    ACTION_CLOSED = "ACTION_CLOSED"
    SUPERSEDED = "SUPERSEDED"


@dataclass(frozen=True)
class SendAuthorization:
    signed_tx: bytes | None
    refusal: SendRefusal | None  # exactly one of the two is set


class MinedOutcome(StrEnum):
    MINED_SUCCESS = "MINED_SUCCESS"
    MINED_REVERTED = "MINED_REVERTED"


@dataclass(frozen=True)
class Finality:
    outcome: MinedOutcome
    block_number: int
    block_hash: bytes
    receipt_status: int
    event: tuple[bytes, int] | None  # (tx_hash, log_index)


class RecordResult(StrEnum):
    RECORDED = "RECORDED"
    ALREADY_RECORDED = "ALREADY_RECORDED"
    STALE = "STALE"


class ClosedState(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    CONFLICT = "CONFLICT"


class PreconditionCode(StrEnum):
    ESCROW_STATE_PASSED = "ESCROW_STATE_PASSED"
    ESCROW_EXPIRED = "ESCROW_EXPIRED"
    CLAIM_EXPIRED = "CLAIM_EXPIRED"
    PROVIDER_VERSION_PASSED = "PROVIDER_VERSION_PASSED"


@dataclass(frozen=True)
class FinalizedProof:
    """Read at one finalized block by block hash. Produced only by A-RELAY reconciliation."""

    deployment: DeploymentKey
    action_id: bytes
    block_number: int
    block_hash: bytes
    digest_at_block: bytes  # zero allowed
    event: tuple[bytes, int] | None
    precondition_code: PreconditionCode | None


class CloseResult(StrEnum):
    CLOSED = "CLOSED"
    STALE = "STALE"
    REFUSED = "REFUSED"
    INDEXER_BEHIND = "INDEXER_BEHIND"


@dataclass(frozen=True)
class LaneState:
    lane: LaneKey
    role: SignerRole
    next_nonce: int
    open_nonce: int | None
    open_action_ref: UUID | None
    lease_owner: str | None
    lease_generation: int
    lease_expires_at: datetime | None
    quarantine_reason: str | None
    version: int


class NotRead(Enum):
    """A column that a readback did not select. Never a stored value."""

    NOT_READ = "NOT_READ"


NOT_READ = NotRead.NOT_READ


@dataclass(frozen=True)
class StoredAttempt:
    attempt_id: UUID
    action_ref: UUID
    nonce: int
    signed_tx: bytes  # send only after ``authorize_send``, even when it equals the intended bytes
    tx_hash: bytes
    outcome: str  # UNRESOLVED, MINED_SUCCESS, MINED_REVERTED or CANNOT_TAKE_EFFECT
    block_number: int | None
    block_hash: bytes | None
    # An adapter fills all of these; ``None`` is a persisted SQL NULL. ``NOT_READ`` only keeps older constructors
    # valid: a row with it matches neither write, also where every written value is NULL.
    replaces: UUID | None | NotRead = NOT_READ
    cleared_block_number: int | None | NotRead = NOT_READ
    cleared_block_hash: bytes | None | NotRead = NOT_READ
    receipt_status: int | None | NotRead = NOT_READ
    event: tuple[bytes, int] | None | NotRead = NOT_READ  # (tx_hash, log_index)

    def records_attempt(self, attempt: SignedAttempt) -> bool:
        """Readback of ``open_attempt``: this row is exactly that write, as inserted.

        A row that already has an outcome or evidence does not match, so the caller sends nothing on it.
        """
        return (
            self.outcome,
            self.block_number,
            self.block_hash,
            self.receipt_status,
            self.event,
            self.action_ref,
            self.nonce,
            self.signed_tx,
            self.tx_hash,
            self.replaces,
            self.cleared_block_number,
            self.cleared_block_hash,
        ) == (
            "UNRESOLVED",
            None,
            None,
            None,
            None,
            attempt.action_ref,
            attempt.nonce,
            attempt.signed_tx,
            attempt.tx_hash,
            attempt.replaces,
            attempt.cleared_block_number,
            attempt.cleared_block_hash,
        )

    def records_outcome(self, finality: Finality) -> bool:
        """Readback of ``record_outcome``: the recorded evidence is exactly this one."""
        return (self.outcome, self.block_number, self.block_hash, self.receipt_status, self.event) == (
            finality.outcome.value,
            finality.block_number,
            finality.block_hash,
            finality.receipt_status,
            finality.event,
        )


@dataclass(frozen=True)
class ActionState:
    action_ref: UUID
    state: str  # PENDING or a ClosedState value
    version: int
    quarantine_reason: str | None


class RelayStore(Protocol):
    def ensure_lane(self, lane: LaneKey, role: SignerRole, observed_nonce: int) -> LaneResult: ...

    def claim_lane(self, lane: LaneKey, owner: str, ttl: timedelta) -> LaneClaim | None:
        """``None`` while another owner's lease has not expired by the database clock."""
        ...

    def next_pending(self, kinds: Collection[ActionKind], limit: int) -> tuple[PendingAction, ...]: ...

    def read_pending(self, action_ref: UUID) -> PendingAction | None:
        """Exactly this action if it is still ``PENDING``, due or not; ``None`` if it is closed or unknown.

        For recovery: the action of an open lane or of a stored attempt need not be in a bounded ``next_pending`` page.
        A quarantine is reported by ``read_action_state``.
        """
        ...

    def open_attempt(self, claim: LaneClaim, attempt: SignedAttempt) -> OpenedAttempt: ...

    def authorize_send(self, claim: LaneClaim, attempt_id: UUID) -> SendAuthorization:
        """Ask before every send and rebroadcast; an authorization is never reused."""
        ...

    def record_outcome(self, claim: LaneClaim, attempt_id: UUID, finality: Finality) -> RecordResult: ...

    def close_action(
        self, action_ref: UUID, state: ClosedState, proof: FinalizedProof, expected_version: int
    ) -> CloseResult: ...

    def quarantine_lane(self, lane: LaneKey, reason: str) -> None: ...

    def quarantine_action(self, action_ref: UUID, reason: str) -> None: ...

    def read_lane(self, lane: LaneKey) -> LaneState | None:
        """Readback for ``ensure_lane``, ``claim_lane`` and ``quarantine_lane``."""
        ...

    def read_attempt(self, chain_id: int, tx_hash: bytes) -> StoredAttempt | None:
        """Readback for ``open_attempt``."""
        ...

    def read_attempt_by_id(self, attempt_id: UUID) -> StoredAttempt | None:
        """Readback for ``record_outcome``."""
        ...

    def read_attempts(self, action_ref: UUID) -> tuple[StoredAttempt, ...]:
        """Every stored attempt of the action, oldest first. Needs no identifier a process held before a restart."""
        ...

    def read_action_state(self, action_ref: UUID) -> ActionState | None:
        """Readback for ``close_action`` and ``quarantine_action``."""
        ...


def recover_open_attempts(store: RelayStore, lane: LaneKey) -> tuple[StoredAttempt, ...]:
    """The attempts of the lane's open nonce, oldest first; the last one is the newest replacement.

    For a process that holds only its configured lane. It gives the ids for ``authorize_send`` and ``record_outcome``
    and authorizes no send by itself; ``read_pending`` gives the action of the returned attempts. A mined nonce leaves
    the lane free: the action is still ``PENDING``, ``next_pending`` returns it when due and ``read_attempts`` gives its
    evidence for ``close_action``.
    """
    state = store.read_lane(lane)
    if state is None or state.open_action_ref is None:
        return ()
    return tuple(row for row in store.read_attempts(state.open_action_ref) if row.nonce == state.open_nonce)
