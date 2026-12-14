"""B04D persistence: the ``ChainActionStore`` and ``RelayStore`` ports over ``0022_chain_relay_schema``.

Every call is one ``READ COMMITTED`` unit of work and no RPC, signing or send runs inside it.

* Lock order: the lane, the action, the transaction hash (advisory locks), then rows. A readback takes the lock the
  in-doubt write would hold, so "absent" means rolled back.
* A lease is judged again, by the database clock, after the last lock wait of each call that needs it.
* A lost COMMIT answer is :class:`CommitOutcomeUnknown` and is never retried here. Any other database failure is
  :class:`ChainStoreUnavailable` with nothing durable. Neither carries calldata or signed bytes.
* PostgreSQL cannot decode a transaction. ``signed_bytes_match`` is required: it decodes ``signed_tx`` and judges chain,
  signer, nonce, recipient, data, value and digest against the stored action. The store itself checks the hash.
* :func:`enqueue_action` runs inside the writer's own transaction, so the obligation and its action commit together.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar
from uuid import UUID, uuid4

from Crypto.Hash import keccak
from sqlalchemy import text

from gpu_marketplace.chain_relay.ports import (
    SIGNER_ROLE_OF,
    ActionKind,
    ActionState,
    ClosedState,
    CloseResult,
    EnqueueResult,
    Finality,
    FinalizedProof,
    LaneClaim,
    LaneKey,
    LaneResult,
    LaneState,
    MinedOutcome,
    NewAction,
    OpenAttemptResult,
    OpenedAttempt,
    PendingAction,
    PreconditionCode,
    RecordResult,
    SendAuthorization,
    SendRefusal,
    SignedAttempt,
    SignerRole,
    StoredAction,
    StoredAttempt,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey, require, require_int
from gpu_marketplace.repositories.unit_of_work import (
    Abandoned,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

T = TypeVar("T")
SignedBytesMatch = Callable[[NewAction, LaneKey, int, bytes], bool]

_REASON = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_ZERO32 = bytes(32)

_ALLOWED_PRECONDITIONS: dict[ActionKind, tuple[PreconditionCode, ...]] = {
    ActionKind.BIND: (PreconditionCode.ESCROW_STATE_PASSED, PreconditionCode.ESCROW_EXPIRED),
    ActionKind.SETTLE: (PreconditionCode.ESCROW_STATE_PASSED,),
    ActionKind.MINT_CLAIM: (PreconditionCode.CLAIM_EXPIRED,),
    ActionKind.UPDATE_PROVIDER: (PreconditionCode.PROVIDER_VERSION_PASSED,),
    ActionKind.DEACTIVATE_PROVIDER: (PreconditionCode.PROVIDER_VERSION_PASSED,),
    ActionKind.REACTIVATE_PROVIDER: (PreconditionCode.PROVIDER_VERSION_PASSED,),
}

_ACTION = (
    "SELECT id, chain_id, target_contract, deployment_id, action_id, kind, selector, calldata, decision,"
    " expected_digest, business_id, obligation_id, state, quarantine_reason, version, due_at FROM chain_actions"
)
_LANE = (
    "SELECT signer_role, next_nonce, open_nonce, open_action_ref, lease_owner, lease_expires_at, lease_generation,"
    " quarantine_reason, version, COALESCE(clock_timestamp() < lease_expires_at, false) AS live"
    " FROM chain_nonce_lanes WHERE chain_id = :chain AND signer = :signer"
)
_ATTEMPT = (
    "SELECT id, action_ref, chain_id, signer, nonce, signed_tx, tx_hash, replaces, cleared_block_number,"
    " cleared_block_hash, outcome, block_number, block_hash, receipt_status, event_tx_hash, event_log_index"
    " FROM chain_tx_attempts"
)
_STREAM = "chain_id = :chain AND contract = :contract AND deployment_id = :deployment"


class ChainStoreUnavailable(Exception):
    """The database did not complete the call and nothing is durable."""


def _lock(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


def _lock_lane(tx: Transaction, lane: LaneKey) -> None:
    _lock(tx, f"chain_lane:{lane.chain_id}:{lane.signer.hex()}")


def _lock_action(tx: Transaction, action_ref: UUID) -> None:
    _lock(tx, f"chain_action:{action_ref}")


def _lock_hash(tx: Transaction, chain_id: int, tx_hash: bytes) -> None:
    _lock(tx, f"chain_tx:{chain_id}:{tx_hash.hex()}")


def _lock_key(tx: Transaction, deployment: DeploymentKey, action_id: bytes) -> None:
    _lock(
        tx,
        f"chain_enqueue:{deployment.chain_id}:{deployment.contract.hex()}:{deployment.deployment_id.hex()}:"
        f"{action_id.hex()}",
    )


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _bytes(value: Any) -> bytes | None:
    return None if value is None else bytes(value)


def _deployment(row: Any) -> DeploymentKey:
    return DeploymentKey(row.chain_id, bytes(row.target_contract), bytes(row.deployment_id))


# --- enqueue --------------------------------------------------------------------------


def _stored_action(tx: Transaction, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None:
    row = tx.execute(
        text(
            "SELECT id, chain_id, target_contract, deployment_id, action_id, kind, expected_digest, obligation_id,"
            " call_fingerprint FROM chain_actions WHERE chain_id = :chain AND target_contract = :contract"
            " AND deployment_id = :deployment AND action_id = :action"
        ),
        {
            "chain": deployment.chain_id,
            "contract": deployment.contract,
            "deployment": deployment.deployment_id,
            "action": action_id,
        },
    ).first()
    if row is None:
        return None
    return StoredAction(
        row.id,
        _deployment(row),
        bytes(row.action_id),
        ActionKind(row.kind),
        bytes(row.expected_digest),
        row.obligation_id,
        bytes(row.call_fingerprint),
    )


def enqueue_action(tx: Transaction, action: NewAction) -> EnqueueResult:
    """Insert the action in the caller's transaction, or compare it with what is stored under the same key."""
    _lock_key(tx, action.deployment, action.action_id)
    inserted = tx.execute(
        text(
            "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
            " calldata, decision, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract,"
            " :deployment, :action, :kind, :selector, :calldata, :decision, :digest, :business, :obligation)"
            " ON CONFLICT DO NOTHING RETURNING id"
        ),
        {
            "id": uuid4(),
            "chain": action.deployment.chain_id,
            "contract": action.deployment.contract,
            "deployment": action.deployment.deployment_id,
            "action": action.action_id,
            "kind": action.kind.value,
            "selector": action.selector,
            "calldata": action.calldata,
            "decision": action.decision,
            "digest": action.expected_digest,
            "business": action.business_id,
            "obligation": action.obligation_id,
        },
    ).first()
    if inserted is not None:
        return EnqueueResult.CREATED
    stored = _stored_action(tx, action.deployment, action.action_id)
    if stored is not None and stored.records(action):
        return EnqueueResult.ALREADY_RECORDED
    return EnqueueResult.ACTION_CONFLICT


class _Store:
    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit = unit_of_work

    def _read(self, body: Callable[[Transaction], T]) -> T:
        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise ChainStoreUnavailable from None

    def _write(self, body: Callable[[Transaction], Any]) -> Any:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable:
            raise ChainStoreUnavailable from None
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise ChainStoreUnavailable


class PostgresChainActionStore(_Store):
    """For a writer that has nothing else to commit, and for its readback."""

    def enqueue(self, action: NewAction) -> EnqueueResult:
        return self._write(lambda tx: enqueue_action(tx, action))

    def read_action(self, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None:
        def body(tx: Transaction) -> StoredAction | None:
            _lock_key(tx, deployment, action_id)
            return _stored_action(tx, deployment, action_id)

        return self._read(body)


# --- rows -----------------------------------------------------------------------------


def _new_action(row: Any) -> NewAction:
    return NewAction(
        _deployment(row),
        bytes(row.action_id),
        ActionKind(row.kind),
        bytes(row.selector),
        bytes(row.calldata),
        row.decision,
        bytes(row.expected_digest),
        bytes(row.business_id),
        row.obligation_id,
    )


def _pending(row: Any) -> PendingAction:
    return PendingAction(row.id, _new_action(row), row.version, _utc(row.due_at))


def _attempt(row: Any) -> StoredAttempt:
    event = None if row.event_tx_hash is None else (bytes(row.event_tx_hash), row.event_log_index)
    return StoredAttempt(
        row.id,
        row.action_ref,
        row.nonce,
        bytes(row.signed_tx),
        bytes(row.tx_hash),
        row.outcome,
        row.block_number,
        _bytes(row.block_hash),
        replaces=row.replaces,
        cleared_block_number=row.cleared_block_number,
        cleared_block_hash=_bytes(row.cleared_block_hash),
        receipt_status=row.receipt_status,
        event=event,
    )


def _lane_row(tx: Transaction, lane: LaneKey, *, for_update: bool = False) -> Any:
    return tx.execute(
        text(_LANE + (" FOR UPDATE" if for_update else "")), {"chain": lane.chain_id, "signer": lane.signer}
    ).first()


def _holds(row: Any, claim: LaneClaim) -> bool:
    return (
        row is not None
        and row.live
        and row.lease_owner == claim.owner
        and row.lease_generation == claim.generation
    )


def _attempt_of_lane(tx: Transaction, attempt_id: UUID, lane: LaneKey) -> Any:
    return tx.execute(
        text(f"{_ATTEMPT} WHERE id = :id AND chain_id = :chain AND signer = :signer"),
        {"id": attempt_id, "chain": lane.chain_id, "signer": lane.signer},
    ).first()


class PostgresRelayStore(_Store):
    def __init__(self, unit_of_work: PostgresUnitOfWork, *, signed_bytes_match: SignedBytesMatch) -> None:
        super().__init__(unit_of_work)
        self._signed_bytes_match = signed_bytes_match

    # --- lanes ----------------------------------------------------------------------

    def ensure_lane(self, lane: LaneKey, role: SignerRole, observed_nonce: int) -> LaneResult:
        require(isinstance(role, SignerRole), "role")
        require_int(observed_nonce, "observed_nonce")

        def body(tx: Transaction) -> LaneResult:
            _lock_lane(tx, lane)
            row = _lane_row(tx, lane, for_update=True)
            key = {"chain": lane.chain_id, "signer": lane.signer}
            if row is None:
                tx.execute(
                    text(
                        "INSERT INTO chain_nonce_lanes (chain_id, signer, signer_role, next_nonce)"
                        " VALUES (:chain, :signer, :role, :nonce)"
                    ),
                    key | {"role": role.value, "nonce": observed_nonce},
                )
                return LaneResult.READY
            require(row.signer_role == role.value, "role")
            if row.open_nonce is None and observed_nonce > row.next_nonce:
                self._quarantine_lane(tx, lane, row, "UNKNOWN_NONCE_CONSUMER")
                return LaneResult.BEHIND
            return LaneResult.READY

        return self._write(body)

    def claim_lane(self, lane: LaneKey, owner: str, ttl: timedelta) -> LaneClaim | None:
        require(type(owner) is str and 0 < len(owner) <= 128, "owner")
        require(type(ttl) is timedelta and ttl > timedelta(0), "ttl")

        def body(tx: Transaction) -> LaneClaim | None:
            _lock_lane(tx, lane)
            row = _lane_row(tx, lane, for_update=True)
            if row is None or (row.live and row.lease_owner != owner):
                return None
            claimed = tx.execute(
                text(
                    "UPDATE chain_nonce_lanes SET lease_owner = :owner,"
                    " lease_expires_at = clock_timestamp() + make_interval(secs => :seconds),"
                    " lease_generation = lease_generation + 1, version = version + 1"
                    " WHERE chain_id = :chain AND signer = :signer"
                    " RETURNING lease_generation, version, lease_expires_at"
                ),
                {"owner": owner, "seconds": ttl.total_seconds(), "chain": lane.chain_id, "signer": lane.signer},
            ).one()
            return LaneClaim(lane, owner, claimed.lease_generation, claimed.version, _utc(claimed.lease_expires_at))

        return self._write(body)

    def read_lane(self, lane: LaneKey) -> LaneState | None:
        def body(tx: Transaction) -> LaneState | None:
            _lock_lane(tx, lane)
            row = _lane_row(tx, lane)
            if row is None:
                return None
            return LaneState(
                lane,
                SignerRole(row.signer_role),
                row.next_nonce,
                row.open_nonce,
                row.open_action_ref,
                row.lease_owner,
                row.lease_generation,
                None if row.lease_expires_at is None else _utc(row.lease_expires_at),
                row.quarantine_reason,
                row.version,
            )

        return self._read(body)

    def _quarantine_lane(self, tx: Transaction, lane: LaneKey, row: Any, reason: str) -> None:
        if row.quarantine_reason is None:  # final: the first reason stays
            tx.execute(
                text(
                    "UPDATE chain_nonce_lanes SET quarantine_reason = :reason, version = version + 1"
                    " WHERE chain_id = :chain AND signer = :signer"
                ),
                {"reason": reason, "chain": lane.chain_id, "signer": lane.signer},
            )

    def quarantine_lane(self, lane: LaneKey, reason: str) -> None:
        require(type(reason) is str and _REASON.fullmatch(reason) is not None, "reason")

        def body(tx: Transaction) -> None:
            _lock_lane(tx, lane)
            row = _lane_row(tx, lane, for_update=True)
            if row is not None:
                self._quarantine_lane(tx, lane, row, reason)

        self._write(body)

    # --- actions --------------------------------------------------------------------

    def next_pending(self, kinds: Collection[ActionKind], limit: int) -> tuple[PendingAction, ...]:
        require_int(limit, "limit", minimum=1)
        wanted = [ActionKind(kind).value for kind in kinds]

        def body(tx: Transaction) -> tuple[PendingAction, ...]:
            rows = tx.execute(
                text(
                    f"{_ACTION} WHERE state = 'PENDING' AND quarantine_reason IS NULL AND due_at <= clock_timestamp()"
                    " AND kind = ANY(:kinds) ORDER BY due_at, id LIMIT :limit"
                ),
                {"kinds": wanted, "limit": limit},
            )
            return tuple(_pending(row) for row in rows)

        return self._read(body)

    def read_pending(self, action_ref: UUID) -> PendingAction | None:
        def body(tx: Transaction) -> PendingAction | None:
            _lock_action(tx, action_ref)
            row = tx.execute(text(f"{_ACTION} WHERE id = :id AND state = 'PENDING'"), {"id": action_ref}).first()
            return None if row is None else _pending(row)

        return self._read(body)

    def read_action_state(self, action_ref: UUID) -> ActionState | None:
        def body(tx: Transaction) -> ActionState | None:
            _lock_action(tx, action_ref)
            row = tx.execute(text(f"{_ACTION} WHERE id = :id"), {"id": action_ref}).first()
            return None if row is None else ActionState(row.id, row.state, row.version, row.quarantine_reason)

        return self._read(body)

    def quarantine_action(self, action_ref: UUID, reason: str) -> None:
        require(type(reason) is str and _REASON.fullmatch(reason) is not None, "reason")

        def body(tx: Transaction) -> None:
            _lock_action(tx, action_ref)
            tx.execute(
                text(
                    "UPDATE chain_actions SET quarantine_reason = :reason, version = version + 1"
                    " WHERE id = :id AND state = 'PENDING' AND quarantine_reason IS NULL"
                ),
                {"id": action_ref, "reason": reason},
            )

        self._write(body)

    def close_action(
        self, action_ref: UUID, state: ClosedState, proof: FinalizedProof, expected_version: int
    ) -> CloseResult:
        require(isinstance(state, ClosedState), "state")

        def body(tx: Transaction) -> CloseResult:
            _lock_action(tx, action_ref)
            row = tx.execute(text(f"{_ACTION} WHERE id = :id FOR UPDATE"), {"id": action_ref}).first()
            if row is None:
                return CloseResult.REFUSED
            if row.state != "PENDING" or row.version != expected_version:
                return CloseResult.STALE
            deployment = _deployment(row)
            if (proof.deployment, proof.action_id) != (deployment, bytes(row.action_id)):
                return CloseResult.REFUSED
            stream = {
                "chain": deployment.chain_id,
                "contract": deployment.contract,
                "deployment": deployment.deployment_id,
            }
            # The indexer's own lock, so that the checkpoint and the blocks do not move under the decision.
            _lock(
                tx,
                f"chain_index:{deployment.chain_id}:{deployment.contract.hex()}:{deployment.deployment_id.hex()}",
            )
            checkpoint = tx.execute(
                text(f"SELECT block_number, quarantine_reason FROM indexer_checkpoints WHERE {_STREAM}"), stream
            ).first()
            if checkpoint is not None and checkpoint.quarantine_reason is not None:
                return CloseResult.REFUSED
            if checkpoint is None or checkpoint.block_number < proof.block_number:
                return CloseResult.INDEXER_BEHIND
            if not self._proven(tx, row, state, proof, stream):
                return CloseResult.REFUSED
            event = proof.event if state is ClosedState.SUCCEEDED else None
            tx.execute(
                text(
                    "UPDATE chain_actions SET state = :state, close_block_number = :block, close_block_hash = :hash,"
                    " close_digest = :digest, precondition_code = :code, event_tx_hash = :tx, event_log_index = :log,"
                    " quarantine_reason = COALESCE(quarantine_reason, :reason), version = version + 1 WHERE id = :id"
                ),
                {
                    "id": action_ref,
                    "state": state.value,
                    "block": proof.block_number,
                    "hash": proof.block_hash,
                    "digest": proof.digest_at_block,
                    "code": proof.precondition_code.value if state is ClosedState.NOT_APPLICABLE else None,
                    "tx": None if event is None else event[0],
                    "log": None if event is None else event[1],
                    "reason": "DIGEST_CONFLICT" if state is ClosedState.CONFLICT else None,
                },
            )
            return CloseResult.CLOSED

        return self._write(body)

    @staticmethod
    def _proven(
        tx: Transaction, row: Any, state: ClosedState, proof: FinalizedProof, stream: dict[str, Any]
    ) -> bool:
        """The shape of the proof and its agreement with indexed rows; chain truth is the caller's."""
        block = tx.execute(
            text(f"SELECT block_hash FROM chain_blocks WHERE {_STREAM} AND block_number = :block"),
            stream | {"block": proof.block_number},
        ).first()
        if block is None or bytes(block.block_hash) != proof.block_hash:
            return False
        attempts = tx.execute(
            text("SELECT outcome, block_number, cleared_block_number FROM chain_tx_attempts WHERE action_ref = :id"),
            {"id": row.id},
        ).all()
        later = (value for a in attempts for value in (a.block_number, a.cleared_block_number) if value is not None)
        if any(value > proof.block_number for value in later):
            return False
        digest, expected = proof.digest_at_block, bytes(row.expected_digest)
        if state is ClosedState.CONFLICT:
            return digest not in (_ZERO32, expected)
        if state is ClosedState.NOT_APPLICABLE:
            return (
                digest == _ZERO32
                and proof.precondition_code in _ALLOWED_PRECONDITIONS.get(ActionKind(row.kind), ())
                and all(a.outcome in ("MINED_REVERTED", "CANNOT_TAKE_EFFECT") for a in attempts)
            )
        if digest != expected or proof.event is None or proof.precondition_code is not None:
            return False
        if any(a.outcome == "UNRESOLVED" for a in attempts):  # reconcile the nonce first
            return False
        found = tx.execute(
            text(
                f"SELECT 1 FROM chain_events WHERE {_STREAM} AND tx_hash = :tx AND log_index = :log"
                " AND action_id = :action AND action_digest = :digest AND block_number <= :block"
            ),
            stream
            | {
                "tx": proof.event[0],
                "log": proof.event[1],
                "action": bytes(row.action_id),
                "digest": expected,
                "block": proof.block_number,
            },
        ).first()
        return found is not None

    # --- attempts -------------------------------------------------------------------

    def open_attempt(self, claim: LaneClaim, attempt: SignedAttempt) -> OpenedAttempt:
        def refused(result: OpenAttemptResult) -> OpenedAttempt:
            return OpenedAttempt(result, None)

        if keccak.new(digest_bits=256, data=attempt.signed_tx).digest() != attempt.tx_hash:
            return refused(OpenAttemptResult.BYTES_MISMATCH)
        lane = claim.lane

        def body(tx: Transaction) -> OpenedAttempt:
            _lock_lane(tx, lane)
            _lock_action(tx, attempt.action_ref)
            _lock_hash(tx, lane.chain_id, attempt.tx_hash)
            held = _lane_row(tx, lane, for_update=True)
            if not _holds(held, claim) or held.version != claim.lane_version:
                return refused(OpenAttemptResult.STALE_LANE)
            if held.quarantine_reason is not None:
                return refused(OpenAttemptResult.LANE_QUARANTINED)
            row = tx.execute(text(f"{_ACTION} WHERE id = :id FOR UPDATE"), {"id": attempt.action_ref}).first()
            if row is None or row.state != "PENDING":
                return refused(OpenAttemptResult.ACTION_CLOSED)
            if row.quarantine_reason is not None:
                return refused(OpenAttemptResult.ACTION_QUARANTINED)
            action = _new_action(row)
            require(action.deployment.chain_id == lane.chain_id, "chain")
            require(SIGNER_ROLE_OF[action.kind].value == held.signer_role, "role")
            if not self._signed_bytes_match(action, lane, attempt.nonce, attempt.signed_tx):
                return refused(OpenAttemptResult.BYTES_MISMATCH)
            earlier = tx.execute(
                text(f"{_ATTEMPT} WHERE action_ref = :ref ORDER BY seq"), {"ref": attempt.action_ref}
            ).all()
            used = tx.execute(
                text("SELECT 1 FROM chain_tx_attempts WHERE chain_id = :chain AND tx_hash = :hash"),
                {"chain": lane.chain_id, "hash": attempt.tx_hash},
            ).first()
            if used is not None:
                return refused(OpenAttemptResult.BYTES_MISMATCH)
            if not _holds(_lane_row(tx, lane), claim):  # the waits above may have outlived the lease
                return refused(OpenAttemptResult.STALE_LANE)
            if attempt.replaces is None:
                if held.open_nonce is not None:
                    return refused(OpenAttemptResult.LANE_BUSY)
                if attempt.nonce != held.next_nonce:
                    return refused(OpenAttemptResult.STALE_LANE)
                cleared = attempt.cleared_block_number
                if (
                    (cleared is None) != (not earlier)
                    or any(a.outcome not in ("MINED_REVERTED", "CANNOT_TAKE_EFFECT") for a in earlier)
                    or any(a.block_number is not None and a.block_number > cleared for a in earlier)
                ):
                    return refused(OpenAttemptResult.NOT_CLEARED)
                tx.execute(
                    text(
                        "UPDATE chain_nonce_lanes SET open_nonce = :nonce, open_action_ref = :ref,"
                        " next_nonce = :nonce + 1, version = version + 1 WHERE chain_id = :chain AND signer = :signer"
                    ),
                    {"nonce": attempt.nonce, "ref": attempt.action_ref, "chain": lane.chain_id, "signer": lane.signer},
                )
            else:
                open_here = (held.open_nonce, held.open_action_ref) == (attempt.nonce, attempt.action_ref)
                replaced = next((a for a in earlier if a.id == attempt.replaces), None)
                if (
                    not open_here
                    or replaced is None
                    or replaced.outcome != "UNRESOLVED"
                    or any(a.replaces == attempt.replaces for a in earlier)
                ):
                    return refused(OpenAttemptResult.LANE_BUSY)
                if attempt.cleared_block_number is not None:
                    return refused(OpenAttemptResult.NOT_CLEARED)
            attempt_id = uuid4()
            tx.execute(
                text(
                    "INSERT INTO chain_tx_attempts (id, action_ref, chain_id, target_contract, signer, nonce,"
                    " signed_tx, tx_hash, replaces, cleared_block_number, cleared_block_hash) VALUES (:id, :ref,"
                    " :chain, :contract, :signer, :nonce, :signed, :hash, :replaces, :cleared, :cleared_hash)"
                ),
                {
                    "id": attempt_id,
                    "ref": attempt.action_ref,
                    "chain": lane.chain_id,
                    "contract": action.deployment.contract,
                    "signer": lane.signer,
                    "nonce": attempt.nonce,
                    "signed": attempt.signed_tx,
                    "hash": attempt.tx_hash,
                    "replaces": attempt.replaces,
                    "cleared": attempt.cleared_block_number,
                    "cleared_hash": attempt.cleared_block_hash,
                },
            )
            return OpenedAttempt(OpenAttemptResult.OPENED, attempt_id)

        return self._write(body)

    def authorize_send(self, claim: LaneClaim, attempt_id: UUID) -> SendAuthorization:
        def refused(reason: SendRefusal) -> SendAuthorization:
            return SendAuthorization(None, reason)

        def body(tx: Transaction) -> SendAuthorization:
            _lock_lane(tx, claim.lane)
            held = _lane_row(tx, claim.lane, for_update=True)
            if not _holds(held, claim):
                return refused(SendRefusal.STALE_LANE)
            if held.quarantine_reason is not None:
                return refused(SendRefusal.LANE_QUARANTINED)
            stored = _attempt_of_lane(tx, attempt_id, claim.lane)
            if stored is None:
                return refused(SendRefusal.SUPERSEDED)
            _lock_action(tx, stored.action_ref)
            row = tx.execute(text(f"{_ACTION} WHERE id = :id"), {"id": stored.action_ref}).one()
            if row.state != "PENDING":
                return refused(SendRefusal.ACTION_CLOSED)
            if row.quarantine_reason is not None:
                return refused(SendRefusal.ACTION_QUARANTINED)
            stream = tx.execute(
                text(
                    f"SELECT 1 FROM indexer_checkpoints WHERE {_STREAM} AND quarantine_reason IS NOT NULL"
                ),
                {"chain": row.chain_id, "contract": bytes(row.target_contract), "deployment": bytes(row.deployment_id)},
            ).first()
            if stream is not None:
                return refused(SendRefusal.STREAM_QUARANTINED)
            replaced = tx.execute(
                text("SELECT 1 FROM chain_tx_attempts WHERE replaces = :id"), {"id": attempt_id}
            ).first()
            if (
                (held.open_nonce, held.open_action_ref) != (stored.nonce, stored.action_ref)
                or stored.outcome != "UNRESOLVED"
                or replaced is not None
            ):
                return refused(SendRefusal.SUPERSEDED)
            if not _holds(_lane_row(tx, claim.lane), claim):  # the action lock may have outlived the lease
                return refused(SendRefusal.STALE_LANE)
            return SendAuthorization(bytes(stored.signed_tx), None)

        return self._write(body)

    def record_outcome(self, claim: LaneClaim, attempt_id: UUID, finality: Finality) -> RecordResult:
        success = finality.outcome is MinedOutcome.MINED_SUCCESS
        require(isinstance(finality.outcome, MinedOutcome), "outcome")
        require_int(finality.block_number, "block_number")
        require(finality.receipt_status == int(success), "receipt_status")
        require((finality.event is not None) == success, "event")

        def body(tx: Transaction) -> RecordResult:
            _lock_lane(tx, claim.lane)
            held = _lane_row(tx, claim.lane, for_update=True)
            if not _holds(held, claim):
                return RecordResult.STALE
            stored = _attempt_of_lane(tx, attempt_id, claim.lane)
            if stored is None:
                return RecordResult.STALE
            _lock_action(tx, stored.action_ref)
            if not _holds(_lane_row(tx, claim.lane), claim):
                return RecordResult.STALE
            if stored.outcome != "UNRESOLVED":
                same = _attempt(stored).records_outcome(finality)
                return RecordResult.ALREADY_RECORDED if same else RecordResult.STALE
            if (held.open_nonce, held.open_action_ref) != (stored.nonce, stored.action_ref):
                return RecordResult.STALE
            tx.execute(
                text(
                    "UPDATE chain_tx_attempts SET outcome = :outcome, block_number = :block, block_hash = :hash,"
                    " receipt_status = :status, event_tx_hash = :tx, event_log_index = :log WHERE id = :id"
                ),
                {
                    "id": attempt_id,
                    "outcome": finality.outcome.value,
                    "block": finality.block_number,
                    "hash": finality.block_hash,
                    "status": finality.receipt_status,
                    "tx": finality.event[0] if success else None,
                    "log": finality.event[1] if success else None,
                },
            )
            tx.execute(
                text(
                    "UPDATE chain_tx_attempts SET outcome = 'CANNOT_TAKE_EFFECT' WHERE chain_id = :chain"
                    " AND signer = :signer AND nonce = :nonce AND action_ref = :ref AND outcome = 'UNRESOLVED'"
                ),
                {
                    "chain": claim.lane.chain_id,
                    "signer": claim.lane.signer,
                    "nonce": stored.nonce,
                    "ref": stored.action_ref,
                },
            )
            tx.execute(
                text(
                    "UPDATE chain_nonce_lanes SET open_nonce = NULL, open_action_ref = NULL, version = version + 1"
                    " WHERE chain_id = :chain AND signer = :signer"
                ),
                {"chain": claim.lane.chain_id, "signer": claim.lane.signer},
            )
            return RecordResult.RECORDED

        return self._write(body)

    def read_attempt(self, chain_id: int, tx_hash: bytes) -> StoredAttempt | None:
        def body(tx: Transaction) -> StoredAttempt | None:
            _lock_hash(tx, chain_id, tx_hash)
            row = tx.execute(
                text(f"{_ATTEMPT} WHERE chain_id = :chain AND tx_hash = :hash"), {"chain": chain_id, "hash": tx_hash}
            ).first()
            return None if row is None else _attempt(row)

        return self._read(body)

    def read_attempt_by_id(self, attempt_id: UUID) -> StoredAttempt | None:
        def body(tx: Transaction) -> StoredAttempt | None:
            query = text(f"{_ATTEMPT} WHERE id = :id")
            found = tx.execute(query, {"id": attempt_id}).first()
            if found is None:
                return None
            _lock_lane(tx, LaneKey(found.chain_id, bytes(found.signer)))
            return _attempt(tx.execute(query, {"id": attempt_id}).one())

        return self._read(body)

    def read_attempts(self, action_ref: UUID) -> tuple[StoredAttempt, ...]:
        def body(tx: Transaction) -> tuple[StoredAttempt, ...]:
            _lock_action(tx, action_ref)
            rows = tx.execute(text(f"{_ATTEMPT} WHERE action_ref = :ref ORDER BY seq"), {"ref": action_ref})
            return tuple(_attempt(row) for row in rows)

        return self._read(body)
