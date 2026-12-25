"""One bounded relay step. Caller supplies trusted signer and finalized chain observations."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from Crypto.Hash import keccak

from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    require,
    require_bytes,
    require_int,
)

from . import ports as p
from .transaction_validation import (
    RelayManifestBinding,
    RelayTransactionValidationError,
    RelayValidationContext,
    ValidatedRelayTransaction,
    validate_signed_attempt,
)


def transaction_hash(raw: bytes) -> bytes:
    require(type(raw) is bytes and bool(raw), "signed_tx")
    return keccak.new(digest_bits=256, data=raw).digest()


_CALLS = {
    p.ActionKind.MINT_CLAIM: "mintClaim(bytes32,address,uint64,uint64)",
    p.ActionKind.REGISTER_PROVIDER: "registerProvider(bytes32,address,bytes32)",
    p.ActionKind.UPDATE_PROVIDER: "updateProvider(bytes32,address,uint64,bytes32)",
    p.ActionKind.DEACTIVATE_PROVIDER: "deactivateProvider(bytes32,uint64,bytes32)",
    p.ActionKind.REACTIVATE_PROVIDER: "reactivateProvider(bytes32,address,uint64,bytes32)",
    p.ActionKind.BIND: "bind(bytes32,bytes32)",
    p.ActionKind.SETTLE: "settle(bytes32,uint8,bytes32)",
    p.ActionKind.PUBLISH: "publish(bytes32,bytes32,uint16,bytes32)",
}


def validate_action(action: p.NewAction) -> None:
    """SIGNING §8. All eight service calls have static arguments."""
    signature = _CALLS[action.kind]
    types = signature.split("(")[1][:-1].split(",")
    require(transaction_hash(signature.encode())[:4] == action.selector, "selector")
    data = action.calldata[4:]
    require(len(data) == len(types) * 32, "calldata")
    widths = {"address": 20, "uint64": 8, "uint16": 2, "uint8": 1, "bytes32": 32}
    for i, name in enumerate(types):
        require(not any(data[i * 32 : (i + 1) * 32 - widths[name]]), "padding")
    require(data[:32] == action.business_id, "business_id")
    mint = action.kind is p.ActionKind.MINT_CLAIM
    require((data[:32] if mint else data[-32:]) == action.action_id, "action_id")
    if action.kind is p.ActionKind.SETTLE:
        require(data[63] == action.decision, "decision")
    encoded = (
        transaction_hash(b"FOXISM:ACTION:V1")
        + action.deployment.deployment_id
        + action.deployment.contract.rjust(32, b"\0")
        + action.selector.ljust(32, b"\0")
        + (data[32:] if mint else data[:-32])
    )
    require(transaction_hash(encoded) == action.expected_digest, "expected_digest")


_ALLOWED = {
    p.ActionKind.BIND: (
        p.PreconditionCode.ESCROW_STATE_PASSED,
        p.PreconditionCode.ESCROW_EXPIRED,
    ),
    p.ActionKind.SETTLE: (p.PreconditionCode.ESCROW_STATE_PASSED,),
    p.ActionKind.MINT_CLAIM: (p.PreconditionCode.CLAIM_EXPIRED,),
    **{
        kind: (p.PreconditionCode.PROVIDER_VERSION_PASSED,)
        for kind in (
            p.ActionKind.UPDATE_PROVIDER,
            p.ActionKind.DEACTIVATE_PROVIDER,
            p.ActionKind.REACTIVATE_PROVIDER,
        )
    },
}


def _complete_attempt_readback(row: p.StoredAttempt) -> bool:
    return all(
        value is not p.NOT_READ
        for value in (
            row.replaces,
            row.cleared_block_number,
            row.cleared_block_hash,
            row.receipt_status,
            row.event,
        )
    )


def _same_attempt_record(actual: p.StoredAttempt, expected: p.StoredAttempt) -> bool:
    """Compare immutable attempt identity when a record-outcome readback is resolved."""
    return (
        actual.attempt_id,
        actual.action_ref,
        actual.nonce,
        actual.signed_tx,
        actual.tx_hash,
        actual.replaces,
        actual.cleared_block_number,
        actual.cleared_block_hash,
    ) == (
        expected.attempt_id,
        expected.action_ref,
        expected.nonce,
        expected.signed_tx,
        expected.tx_hash,
        expected.replaces,
        expected.cleared_block_number,
        expected.cleared_block_hash,
    )


def _valid_event(event: object, tx_hash: bytes) -> bool:
    return (
        type(event) is tuple
        and len(event) == 2
        and type(event[0]) is bytes
        and len(event[0]) == 32
        and any(event[0])
        and event[0] == tx_hash
        and type(event[1]) is int
        and event[1] >= 0
    )


def _consistent_history(
    rows: tuple[p.StoredAttempt, ...], proof: p.FinalizedProof
) -> bool:
    """Reject incomplete or contradictory B04D history before close, retry, or send."""
    if len({r.attempt_id for r in rows}) != len(rows) or len(
        {r.tx_hash for r in rows}
    ) != len(rows):
        return False
    mined = set()
    unresolved = set()
    excluded = set()
    for row in rows:
        if (
            not _complete_attempt_readback(row)
            or not isinstance(row.attempt_id, UUID)
            or not isinstance(row.action_ref, UUID)
            or type(row.nonce) is not int
            or row.nonce < 0
            or type(row.signed_tx) is not bytes
            or transaction_hash(row.signed_tx) != row.tx_hash
        ):
            return False
        try:
            attempt = p.SignedAttempt(
                row.action_ref,
                row.nonce,
                row.signed_tx,
                row.tx_hash,
                row.replaces,
                row.cleared_block_number,
                row.cleared_block_hash,
            )
        except ChainValueError:
            return False
        if row.outcome in ("MINED_SUCCESS", "MINED_REVERTED"):
            if (
                row.nonce in mined
                or type(row.block_number) is not int
                or not 0 <= row.block_number <= proof.block_number
                or type(row.block_hash) is not bytes
                or len(row.block_hash) != 32
                or not any(row.block_hash)
                or (
                    row.block_number == proof.block_number
                    and row.block_hash != proof.block_hash
                )
            ):
                return False
            if row.outcome == "MINED_SUCCESS":
                if (
                    type(row.receipt_status) is not int
                    or row.receipt_status != 1
                    or not _valid_event(row.event, row.tx_hash)
                ):
                    return False
            elif (
                type(row.receipt_status) is not int
                or row.receipt_status != 0
                or row.event is not None
            ):
                return False
            mined.add(row.nonce)
        elif row.outcome == "UNRESOLVED":
            if not row.records_attempt(attempt):
                return False
            unresolved.add(row.nonce)
        elif row.outcome == "CANNOT_TAKE_EFFECT":
            excluded.add(row.nonce)
        else:
            return False
    return excluded <= mined and not mined.intersection(unresolved)


@dataclass(frozen=True)
class Observation:
    """Trusted finalized view for this lane and action. Event already decoded against pinned ABI."""

    lane: p.LaneKey
    fingerprint: bytes
    nonce: int
    proof: p.FinalizedProof
    receipt: p.Finality | None = None
    mined_hash: bytes | None = None
    retry_cleared: bool = False


@dataclass(frozen=True)
class RelaySelection:
    """One bounded selection made after open-lane recovery has been checked."""

    items: tuple[p.PendingAction, ...]
    open_attempt: bool


@dataclass(frozen=True)
class PendingRelaySend:
    """A persisted attempt waiting for a fresh Manager reservation read before send."""

    pending: p.PendingAction
    claim: p.LaneClaim
    attempt: p.StoredAttempt


@dataclass(frozen=True)
class Relay:
    store: p.RelayStore
    lane: p.LaneKey
    role: p.SignerRole
    owner: str
    ttl: timedelta
    sign: Callable[[p.LaneKey, p.NewAction, int, p.StoredAttempt | None], bytes]
    send: Callable[[bytes], bytes]
    validation_context: Callable[
        [p.NewAction, p.SignedAttempt | p.StoredAttempt, p.StoredAttempt | None],
        RelayValidationContext,
    ] | None = None
    manifest_binding: RelayManifestBinding | None = None

    def _validate_attempt(
        self,
        action: p.NewAction,
        attempt: p.SignedAttempt | p.StoredAttempt,
        previous: p.StoredAttempt | None = None,
        *,
        reservation_verification=None,
    ) -> str | None:
        context_reader = self.validation_context
        if context_reader is None:
            return "VALIDATION_REQUIRED"
        if action.kind is p.ActionKind.MINT_CLAIM:
            if type(self.manifest_binding) is not RelayManifestBinding:
                return "VALIDATION_REQUIRED"
            if reservation_verification is not None:
                if not self._reservation_matches(action, reservation_verification):
                    return "VALIDATION_REFUSED"
            else:
                return "VALIDATION_REQUIRED"
        replaces = attempt.replaces
        if replaces is None:
            if previous is not None:
                return "VALIDATION_REFUSED"
        else:
            if previous is None:
                try:
                    previous = self.store.read_attempt_by_id(replaces)
                except CommitOutcomeUnknown:
                    return "VALIDATION_UNKNOWN"
            if (
                previous is None
                or previous.attempt_id != replaces
                or previous.action_ref != attempt.action_ref
            ):
                return "VALIDATION_REFUSED"
        try:
            context = context_reader(action, attempt, previous)
            if not isinstance(context, RelayValidationContext):
                return "VALIDATION_REFUSED"
            if self.manifest_binding is not None and context.binding != self.manifest_binding:
                return "VALIDATION_REFUSED"
            checked = validate_signed_attempt(
                action_ref=attempt.action_ref,
                action=action,
                lane=self.lane,
                attempt=attempt,
                binding=context.binding,
                fee_authority=context.fee_authority,
                obligation=context.obligation,
                previous=previous,
                previous_fee_authority=context.previous_fee_authority,
            )
        except CommitOutcomeUnknown:
            return "VALIDATION_UNKNOWN"
        except RelayTransactionValidationError:
            return "VALIDATION_REFUSED"
        attempt_id = attempt.attempt_id if isinstance(attempt, p.StoredAttempt) else None
        if not isinstance(checked, ValidatedRelayTransaction) or (
            checked.action_ref,
            checked.attempt_id,
            checked.tx_hash,
            checked.sender,
            checked.nonce,
            checked.target,
            checked.calldata,
        ) != (
            attempt.action_ref,
            attempt_id,
            attempt.tx_hash,
            self.lane.signer,
            attempt.nonce,
            action.deployment.contract,
            action.calldata,
        ):
            return "VALIDATION_REFUSED"
        return None

    @staticmethod
    def _reservation_matches(action: p.NewAction, verification) -> bool:
        from gpu_marketplace.repositories.faucet import VerifiedReservation

        return (
            type(verification) is VerifiedReservation
            and verification.obligation_id == action.obligation_id
            and verification.claim_id == action.action_id
            and verification.deployment == action.deployment
        )

    def discover(self, limit: int):
        require_int(limit, "limit", minimum=1)
        opened = p.recover_open_attempts(self.store, self.lane)
        if opened:
            return opened
        return self.store.next_pending(
            [k for k, role in p.SIGNER_ROLE_OF.items() if role is self.role], limit
        )

    def select_pending(self, limit: int) -> RelaySelection:
        """Select after recovery, without observing, validating, signing, or sending.

        This is the Option A split point: an async owner can perform a separate
        Manager admission for each returned Faucet item before calling ``step``.
        An open lane remains exclusive to its recorded action.
        """
        require_int(limit, "limit", minimum=1)
        state = self.store.read_lane(self.lane)
        ref = state.open_action_ref if state else None
        if ref is not None:
            if not p.recover_open_attempts(self.store, self.lane):
                return RelaySelection((), True)
            item = self.store.read_pending(ref)
            if item is None or item.action_ref != ref:
                return RelaySelection((), True)
            return RelaySelection((item,), True)
        kinds = [k for k, role in p.SIGNER_ROLE_OF.items() if role is self.role]
        items = tuple(
            item
            for item in self.store.next_pending(kinds, limit)
            if item.action.deployment.chain_id == self.lane.chain_id
        )
        return RelaySelection(items, False)

    def resume(self, limit: int, observe: Callable[[p.PendingAction], Observation]):
        """Start with just the configured lane. Never substitute a different due action."""
        selection = self.select_pending(limit)
        if selection.open_attempt:
            if not selection.items:
                return "WAIT"
            item = selection.items[0]
            return self.step(item, observe(item))
        for item in selection.items:
            view = observe(item)
            result = self.step(item, view)
            if result != "WAIT" or not self._can_advance_after_wait(item, view):
                return result
        return "WAIT"

    def _can_advance_after_wait(self, pending: p.PendingAction, view: Observation) -> bool:
        """Advance the pending scan only after proving this action owns no lane nonce."""
        state = self.store.read_lane(self.lane)
        if (
            not state
            or state.lane != self.lane
            or state.role is not self.role
            or state.quarantine_reason is not None
            or state.open_action_ref is not None
            or state.open_nonce is not None
        ):
            return False
        rows = self.store.read_attempts(pending.action_ref)
        return (
            all(row.action_ref == pending.action_ref for row in rows)
            and _consistent_history(rows, view.proof)
            and all(row.outcome != "UNRESOLVED" for row in rows)
        )

    def step(
        self,
        pending: p.PendingAction,
        view: Observation,
        *,
        replace_hash: bytes | None = None,
        reservation_verification=None,
        defer_mint_send: bool = False,
    ):
        action, ref, proof = pending.action, pending.action_ref, view.proof
        require(
            view.lane == self.lane and action.deployment.chain_id == self.lane.chain_id,
            "lane",
        )
        require(p.SIGNER_ROLE_OF[action.kind] is self.role, "role")
        require(view.fingerprint == action.call_fingerprint(), "fingerprint")
        require(
            (proof.deployment, proof.action_id)
            == (action.deployment, action.action_id),
            "proof",
        )
        validate_action(action)
        require_int(view.nonce, "nonce")
        require_int(proof.block_number, "block")
        require_bytes(proof.block_hash, 32, "block_hash", nonzero=True)
        require_bytes(proof.digest_at_block, 32, "digest")
        require(self.ttl > timedelta(0) and bool(self.owner), "lease")
        db = self.store
        try:
            if db.read_lane(self.lane) is None and (
                db.ensure_lane(self.lane, self.role, view.nonce)
                is not p.LaneResult.READY
            ):
                return "WAIT"
            claim = db.claim_lane(self.lane, self.owner, self.ttl)
            if claim is None:
                return "WAIT"
            state = db.read_lane(self.lane)
            if (
                not state
                or state.quarantine_reason is not None
                or state.role is not self.role
            ):
                return "BLOCKED"
            if (
                (
                    claim.lane,
                    claim.owner,
                    claim.generation,
                    claim.lane_version,
                    claim.expires_at,
                )
                != (
                    self.lane,
                    self.owner,
                    state.lease_generation,
                    state.version,
                    state.lease_expires_at,
                )
                or state.lease_owner != self.owner
                or state.lane != self.lane
            ):
                return "STALE"
            if state.open_action_ref not in (None, ref):
                return "BUSY"
            require(
                (state.open_nonce is None) == (state.open_action_ref is None),
                "open_nonce",
            )
            current = db.read_action_state(ref)
            if (
                not current
                or current.action_ref != ref
                or current.state != "PENDING"
                or (
                    current.version != pending.version
                    or current.quarantine_reason is not None
                )
            ):
                return "STALE"
            rows = db.read_attempts(ref)
            for row in rows:
                require(row.action_ref == ref, "attempt")
            if not _consistent_history(rows, proof):
                return "WAIT"
            live = [r for r in rows if r.outcome == "UNRESOLVED"]
            if any(r.nonce != state.open_nonce for r in live) or bool(live) != (
                state.open_nonce is not None
            ):
                return "WAIT"
            if (
                any(proof.digest_at_block)
                and proof.digest_at_block != action.expected_digest
            ):
                db.quarantine_action(ref, "DIGEST_CONFLICT")
                return "CONFLICT"
            if proof.event is not None:
                require_bytes(proof.event[0], 32, "event_hash")
                require_int(proof.event[1], "log_index")
                require(proof.digest_at_block == action.expected_digest, "event_digest")
            if live and view.nonce > state.open_nonce:
                if view.nonce != state.open_nonce + 1:
                    db.quarantine_lane(self.lane, "UNKNOWN_NONCE_CONSUMER")
                    return "QUARANTINED"
                mined = next((r for r in live if r.tx_hash == view.mined_hash), None)
                if mined is None:
                    db.quarantine_lane(self.lane, "UNKNOWN_NONCE_CONSUMER")
                    return "QUARANTINED"
                receipt = view.receipt
                if receipt is None:
                    return "WAIT"
                success = receipt.outcome is p.MinedOutcome.MINED_SUCCESS
                require(isinstance(receipt.outcome, p.MinedOutcome), "outcome")
                require(
                    type(receipt.receipt_status) is int
                    and receipt.receipt_status == int(success),
                    "status",
                )
                require_int(receipt.block_number, "receipt_block")
                require_bytes(receipt.block_hash, 32, "receipt_hash", nonzero=True)
                require(
                    receipt.block_number < proof.block_number
                    or (
                        receipt.block_number == proof.block_number
                        and receipt.block_hash == proof.block_hash
                    ),
                    "finality",
                )
                if success:
                    if not proof.event or proof.event[0] != mined.tx_hash:
                        return "WAIT"
                    require(receipt.event == proof.event, "receipt_event")
                else:
                    require(receipt.event is None, "reverted_receipt_event")
                try:
                    return db.record_outcome(claim, mined.attempt_id, receipt)
                except CommitOutcomeUnknown:
                    saved = db.read_attempt_by_id(mined.attempt_id)
                    if (
                        not saved
                        or not _complete_attempt_readback(saved)
                        or not _same_attempt_record(saved, mined)
                        or saved.action_ref != ref
                        or not saved.records_outcome(receipt)
                    ):
                        return "OUTCOME_UNKNOWN"
                    return p.RecordResult.ALREADY_RECORDED
            nonce = state.open_nonce if live else state.next_nonce
            if view.nonce != nonce:
                if view.nonce > nonce:
                    db.quarantine_lane(self.lane, "UNKNOWN_NONCE_CONSUMER")
                return "WAIT"
            if view.receipt is not None or view.mined_hash is not None:
                return "WAIT"
            if proof.digest_at_block == action.expected_digest:
                if not proof.event:
                    db.quarantine_action(ref, "MISSING_FINALIZED_EVENT")
                    return "WAIT"
                if not live:
                    if proof.precondition_code is not None:
                        return "WAIT"
                    return db.close_action(
                        ref, p.ClosedState.SUCCEEDED, proof, current.version
                    )
            if proof.precondition_code is not None:
                if not isinstance(proof.precondition_code, p.PreconditionCode):
                    return "WAIT"
                if not live:
                    if proof.precondition_code not in _ALLOWED.get(action.kind, ()) or any(
                        r.outcome not in ("MINED_REVERTED", "CANNOT_TAKE_EFFECT")
                        for r in rows
                    ):
                        return "WAIT"
                    return db.close_action(
                        ref, p.ClosedState.NOT_APPLICABLE, proof, current.version
                    )
            latest = live[-1] if live else None
            if replace_hash is not None and (
                not latest or latest.tx_hash != replace_hash
            ):
                return "STALE"
            if latest and replace_hash is None:
                if defer_mint_send and action.kind is p.ActionKind.MINT_CLAIM:
                    return PendingRelaySend(pending, claim, latest)
                return self._broadcast(
                    claim,
                    latest,
                    action,
                    reservation_verification=reservation_verification,
                )
            retry = bool(rows and not live)
            if retry:
                if any(
                    r.outcome not in ("MINED_REVERTED", "CANNOT_TAKE_EFFECT")
                    for r in rows
                ):
                    return "WAIT"
                # Other actions may have used this signer since our last revert.
                last_nonce = max(row.nonce for row in rows)
                winners = [
                    row
                    for row in rows
                    if row.nonce == last_nonce and row.outcome != "CANNOT_TAKE_EFFECT"
                ]
                if (
                    view.retry_cleared is not True
                    or last_nonce >= nonce
                    or len(winners) != 1
                ):
                    return "WAIT"
                prior = winners[0]
                if (
                    prior.outcome != "MINED_REVERTED"
                    or prior.block_number is None
                    or prior.block_hash is None
                    or prior.block_number > proof.block_number
                    or (
                        prior.block_number == proof.block_number
                        and prior.block_hash != proof.block_hash
                    )
                ):
                    return "WAIT"
            if self.validation_context is None:
                return "VALIDATION_REQUIRED"
            raw = self.sign(self.lane, action, nonce, latest)
            tx = p.SignedAttempt(
                ref,
                nonce,
                raw,
                transaction_hash(raw),
                latest.attempt_id if latest else None,
                proof.block_number if retry else None,
                proof.block_hash if retry else None,
            )
            require(all(r.tx_hash != tx.tx_hash for r in rows), "duplicate")
            validation_failure = self._validate_attempt(
                action,
                tx,
                latest if tx.replaces is not None else None,
                reservation_verification=reservation_verification,
            )
            if validation_failure is not None:
                return validation_failure
            try:
                opened = db.open_attempt(claim, tx)
            except CommitOutcomeUnknown:
                saved = db.read_attempt(self.lane.chain_id, tx.tx_hash)
                if not saved or not saved.records_attempt(tx):
                    return "OPEN_UNKNOWN"
                if defer_mint_send and action.kind is p.ActionKind.MINT_CLAIM:
                    return PendingRelaySend(pending, claim, saved)
                return self._broadcast(
                    claim,
                    saved,
                    action,
                    reservation_verification=reservation_verification,
                )
            if (
                opened.result is not p.OpenAttemptResult.OPENED
                or opened.attempt_id is None
            ):
                return "REFUSED"
            saved = db.read_attempt(self.lane.chain_id, tx.tx_hash)
            if (
                not saved
                or saved.attempt_id != opened.attempt_id
                or not saved.records_attempt(tx)
            ):
                return "WAIT"
            if defer_mint_send and action.kind is p.ActionKind.MINT_CLAIM:
                return PendingRelaySend(pending, claim, saved)
            return self._broadcast(
                claim, saved, action, reservation_verification=reservation_verification
            )
        except CommitOutcomeUnknown:
            db.read_lane(self.lane)
            db.read_action_state(ref)
            return "COMMIT_UNKNOWN"

    def send_persisted(self, pending_send: PendingRelaySend, reservation_verification):
        """Authorize and send one persisted Faucet attempt after a fresh exact read."""
        if type(pending_send) is not PendingRelaySend:
            return "VALIDATION_REFUSED"
        action = pending_send.pending.action
        if action.kind is not p.ActionKind.MINT_CLAIM or not self._reservation_matches(
            action, reservation_verification
        ):
            return "VALIDATION_REFUSED"
        return self._broadcast(
            pending_send.claim,
            pending_send.attempt,
            action,
            reservation_verification=reservation_verification,
        )

    def _broadcast(self, claim, row, action, *, reservation_verification=None):
        if transaction_hash(row.signed_tx) != row.tx_hash:
            return "BLOCKED"
        validation_failure = self._validate_attempt(
            action, row, reservation_verification=reservation_verification
        )
        if validation_failure is not None:
            return validation_failure
        auth = self.store.authorize_send(claim, row.attempt_id)
        if (
            auth.refusal is not None
            or type(auth.signed_tx) is not bytes
            or auth.signed_tx != row.signed_tx
        ):
            return "REFUSED"
        try:
            result = self.send(auth.signed_tx)
        except OSError:
            return "SEND_UNKNOWN"
        return "SUBMITTED" if result == row.tx_hash else "SEND_UNKNOWN"
