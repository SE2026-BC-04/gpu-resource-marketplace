from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
from coincurve import PrivateKey
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Observation, Relay, transaction_hash
from gpu_marketplace.chain_relay.transaction_validation import (
    _ACTION_CONTRACT,
    _ROLE_CONTRACT,
    AttemptFeeAuthority,
    RelayManifestBinding,
    RelayTransactionValidationError,
    RelayValidationContext,
    VerifiedActionObligation,
    _decode_type2,
    _keccak,
    _rlp_encode,
)
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    DeploymentKey,
)
from gpu_marketplace.repositories.faucet import VerifiedReservation

NOW = datetime(2026, 1, 1, tzinfo=UTC)
_SIGNING_KEY = PrivateKey((97).to_bytes(32, "big"))
_SIGNER = _keccak(_SIGNING_KEY.public_key.format(compressed=False)[1:])[-20:]
LANE = p.LaneKey(31337, _SIGNER)
ROLE = p.SignerRole.REGISTRAR


def vector_action(kind):
    import json
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[2]
        / "docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json"
    )
    case = json.loads(path.read_text(encoding="utf8"))["cases"][
        list(p.ActionKind).index(kind)
    ]
    args = bytes.fromhex(case["preimage"][2:])[128:]
    selector = bytes.fromhex(case["selector"][2:])
    identity = b"a" * 32
    data = identity + args if kind is p.ActionKind.MINT_CLAIM else args + identity
    return p.NewAction(
        DeploymentKey(
            31337,
            bytes.fromhex(case["target"][2:]),
            bytes.fromhex(case["deploymentId"][2:]),
        ),
        identity,
        kind,
        selector,
        selector + data,
        int.from_bytes(args[32:64], "big") if kind is p.ActionKind.SETTLE else None,
        bytes.fromhex(case["actionDigest"][2:]),
        data[:32],
        UUID(int=1),
    )


ACTION = vector_action(p.ActionKind.REGISTER_PROVIDER)


def _binding_for(action):
    names = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
    target_name = _ACTION_CONTRACT[action.kind]
    active_role = p.SIGNER_ROLE_OF[action.kind]
    contracts = {target_name: action.deployment.contract}
    candidate = 1
    for name in names:
        if name == target_name:
            continue
        while True:
            address = bytes((candidate,)) * 20
            candidate += 1
            if address not in contracts.values() and any(address):
                contracts[name] = address
                break
    holders = {}
    for index, role in enumerate(p.SignerRole, start=1):
        holders[role] = LANE.signer if role is active_role else bytes((0x60 + index,)) * 20
    lanes = {role: p.LaneKey(action.deployment.chain_id, holder) for role, holder in holders.items()}
    return RelayManifestBinding(
        action.deployment.chain_id,
        action.deployment.deployment_id,
        contracts,
        _ROLE_CONTRACT,
        holders,
        lanes,
    )


def _int_bytes(value):
    return b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")


def _sign_tx(lane, action, nonce, previous, *, access_list=None):
    previous_tx = _decode_type2(previous.signed_tx) if previous is not None else None
    gas = 100_000
    fee = 100 if previous_tx is None else previous_tx.fee + 1
    priority = 2 if previous_tx is None else previous_tx.priority + 1
    fields = [
        _int_bytes(lane.chain_id),
        _int_bytes(nonce),
        _int_bytes(priority),
        _int_bytes(fee),
        _int_bytes(gas),
        action.deployment.contract,
        b"",
        action.calldata,
        access_list or [],
    ]
    digest = _keccak(b"\x02" + _rlp_encode(fields))
    signature = _SIGNING_KEY.sign_recoverable(digest, hasher=None)
    fields.extend((
        _int_bytes(signature[64]),
        _int_bytes(int.from_bytes(signature[:32], "big")),
        _int_bytes(int.from_bytes(signature[32:64], "big")),
    ))
    return b"\x02" + _rlp_encode(fields)


def _expected_provider_version(action):
    if action.kind is p.ActionKind.REGISTER_PROVIDER:
        return 0
    word_index = {
        p.ActionKind.UPDATE_PROVIDER: 2,
        p.ActionKind.DEACTIVATE_PROVIDER: 1,
        p.ActionKind.REACTIVATE_PROVIDER: 2,
    }.get(action.kind)
    if word_index is None:
        return None
    start = 4 + 32 * word_index
    return int.from_bytes(action.calldata[start : start + 32], "big")


def _validation_context(action, attempt, previous):
    tx = _decode_type2(attempt.signed_tx)
    fees = AttemptFeeAuthority(
        attempt.action_ref, attempt.nonce, tx.gas, tx.fee, tx.priority, attempt.replaces
    )
    previous_fees = None
    if previous is not None:
        old = _decode_type2(previous.signed_tx)
        previous_fees = AttemptFeeAuthority(
            previous.action_ref, previous.nonce, old.gas, old.fee, old.priority, previous.replaces
        )
    obligation = VerifiedActionObligation(
        attempt.action_ref,
        action.obligation_id,
        action.action_id,
        action.kind,
        action.business_id,
        action.deployment,
        action.expected_digest,
        _expected_provider_version(action),
    )
    return RelayValidationContext(
        _binding_for(action), fees, obligation=obligation, previous_fee_authority=previous_fees
    )


_SIGNED = _sign_tx(LANE, ACTION, 4, None)
ITEM = p.PendingAction(UUID(int=2), ACTION, 1, NOW)
PROOF = p.FinalizedProof(
    ACTION.deployment, ACTION.action_id, 12, b"x" * 32, bytes(32), None, None
)
VIEW = Observation(LANE, ACTION.call_fingerprint(), 4, PROOF)
CLAIM = p.LaneClaim(LANE, "worker", 3, 10, NOW)
STATE = p.LaneState(LANE, ROLE, 4, None, None, "worker", 3, NOW, None, 10)


@pytest.fixture
def relay():
    db = Mock(spec=p.RelayStore)
    db.read_lane.return_value = STATE
    db.claim_lane.return_value = CLAIM
    db.read_action_state.return_value = p.ActionState(
        ITEM.action_ref, "PENDING", 1, None
    )
    db.read_attempts.return_value = ()

    def persist(claim, tx):
        row = p.StoredAttempt(
            UUID(int=len(db.read_attempts.return_value) + 3),
            tx.action_ref,
            tx.nonce,
            tx.signed_tx,
            tx.tx_hash,
            "UNRESOLVED",
            None,
            None,
            replaces=tx.replaces,
            cleared_block_number=tx.cleared_block_number,
            cleared_block_hash=tx.cleared_block_hash,
            receipt_status=None,
            event=None,
        )
        db.read_attempts.return_value += (row,)
        db.read_attempt.return_value = row
        db.read_lane.return_value = replace(
            STATE, open_nonce=4, open_action_ref=ITEM.action_ref, next_nonce=5
        )
        db.authorize_send.return_value = p.SendAuthorization(tx.signed_tx, None)
        return p.OpenedAttempt(p.OpenAttemptResult.OPENED, row.attempt_id)

    db.open_attempt.side_effect = persist
    return Relay(
        db,
        LANE,
        ROLE,
        "worker",
        timedelta(seconds=3),
        Mock(side_effect=_sign_tx),
        Mock(side_effect=transaction_hash),
        validation_context=_validation_context,
        manifest_binding=_binding_for(ACTION),
    )


def test_missing_transaction_validator_fails_closed_before_sign_or_send(relay):
    unbound = replace(relay, validation_context=None)

    assert unbound.step(ITEM, VIEW) == "VALIDATION_REQUIRED"

    unbound.sign.assert_not_called()
    unbound.store.open_attempt.assert_not_called()
    unbound.store.authorize_send.assert_not_called()
    unbound.send.assert_not_called()


@pytest.mark.parametrize(
    "kind",
    [
        p.ActionKind.REGISTER_PROVIDER,
        p.ActionKind.UPDATE_PROVIDER,
        p.ActionKind.DEACTIVATE_PROVIDER,
        p.ActionKind.REACTIVATE_PROVIDER,
    ],
    ids=lambda kind: kind.value,
)
@pytest.mark.parametrize("mismatch", ["different", "missing"])
def test_provider_obligation_version_mismatch_refuses_before_persist_or_send(relay, kind, mismatch):
    action = vector_action(kind)
    if kind is p.ActionKind.REGISTER_PROVIDER:
        calldata_version = 0
    else:
        version_word = 1 if kind is p.ActionKind.DEACTIVATE_PROVIDER else 2
        start = 4 + 32 * version_word
        calldata_version = int.from_bytes(action.calldata[start : start + 32], "big")

    def mismatched_context(candidate_action, attempt, previous):
        context = _validation_context(candidate_action, attempt, previous)
        proof = context.obligation
        mismatched = replace(
            proof,
            expected_version=calldata_version + 1 if mismatch == "different" else None,
        )
        return replace(context, obligation=mismatched)

    candidate = replace(relay, validation_context=mismatched_context)
    pending = replace(ITEM, action=action)
    view = replace(
        VIEW,
        fingerprint=action.call_fingerprint(),
        proof=replace(PROOF, deployment=action.deployment, action_id=action.action_id),
    )

    assert candidate.step(pending, view) == "VALIDATION_REFUSED"
    candidate.store.open_attempt.assert_not_called()
    candidate.store.authorize_send.assert_not_called()
    candidate.send.assert_not_called()


def test_transaction_validation_precedes_persist_and_every_authorized_send(relay):
    events = []
    db = relay.store
    persist = db.open_attempt.side_effect

    def validate(action, attempt, previous):
        events.append("validate")
        return _validation_context(action, attempt, previous)

    def open_attempt(claim, attempt):
        events.append("persist")
        return persist(claim, attempt)

    def authorize(claim, attempt_id):
        events.append("authorize")
        saved = db.read_attempt.return_value
        return p.SendAuthorization(saved.signed_tx, None)

    def send(raw):
        events.append("send")
        return transaction_hash(raw)

    db.open_attempt.side_effect = open_attempt
    db.authorize_send.side_effect = authorize
    candidate = replace(relay, validation_context=validate, send=Mock(side_effect=send))

    assert candidate.step(ITEM, VIEW) == "SUBMITTED"
    assert events == ["validate", "persist", "validate", "authorize", "send"]


def test_invalid_or_unavailable_validation_never_persists_or_authorizes_send(relay):
    db = relay.store

    def refuse(action, attempt, previous):
        raise RelayTransactionValidationError("test.invalid")

    candidate = replace(relay, validation_context=refuse)
    assert candidate.step(ITEM, VIEW) == "VALIDATION_REFUSED"
    assert db.open_attempt.call_count == 0
    assert db.authorize_send.call_count == 0
    candidate.send.assert_not_called()

    def unknown(action, attempt, previous):
        raise CommitOutcomeUnknown

    candidate = replace(relay, validation_context=unknown)
    assert candidate.step(ITEM, VIEW) == "VALIDATION_UNKNOWN"
    assert db.open_attempt.call_count == 0
    assert db.authorize_send.call_count == 0
    candidate.send.assert_not_called()


def test_duplicate_signer_binding_refuses_before_state_or_send(relay):
    before = relay.store.read_lane.return_value

    def duplicate_signer(action, attempt, previous):
        context = _validation_context(action, attempt, previous)
        binding = context.binding
        holders = dict(binding.role_holders)
        lanes = dict(binding.lanes)
        holders[p.SignerRole.BINDER] = holders[p.SignerRole.REGISTRAR]
        lanes[p.SignerRole.BINDER] = p.LaneKey(binding.chain_id, holders[p.SignerRole.BINDER])
        return replace(context, binding=RelayManifestBinding(
            binding.chain_id, binding.deployment_id, binding.contracts,
            binding.role_contracts, holders, lanes,
        ))

    candidate = replace(relay, validation_context=duplicate_signer)
    assert candidate.step(ITEM, VIEW) == "VALIDATION_REFUSED"
    assert relay.store.open_attempt.call_count == 0
    assert relay.store.authorize_send.call_count == 0
    assert relay.store.read_attempts.return_value == ()
    assert relay.store.read_lane.return_value == before
    relay.store.record_outcome.assert_not_called()
    relay.send.assert_not_called()


def test_replacement_with_invalid_previous_access_list_does_not_advance_state(relay):
    db = relay.store
    old_raw = _sign_tx(LANE, ITEM.action, 4, None, access_list=[[LANE.signer, []]])
    previous = p.StoredAttempt(
        UUID(int=31), ITEM.action_ref, 4, old_raw, transaction_hash(old_raw),
        "UNRESOLVED", None, None, None, None, None, None, None,
    )
    before = replace(STATE, open_nonce=4, open_action_ref=ITEM.action_ref, next_nonce=5)
    db.read_lane.return_value = before
    db.read_attempts.return_value = (previous,)

    assert relay.step(ITEM, VIEW, replace_hash=previous.tx_hash) == "VALIDATION_REFUSED"
    assert db.open_attempt.call_count == 0
    assert db.read_attempts.return_value == (previous,)
    assert db.read_lane.return_value == before
    db.authorize_send.assert_not_called()
    db.record_outcome.assert_not_called()
    relay.send.assert_not_called()

def test_persisted_rebroadcast_is_revalidated_before_fresh_authorization(relay):
    db = relay.store
    row = p.StoredAttempt(
        UUID(int=31),
        ITEM.action_ref,
        4,
        _SIGNED,
        transaction_hash(_SIGNED),
        "UNRESOLVED",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    db.read_lane.return_value = replace(
        STATE, open_nonce=4, open_action_ref=ITEM.action_ref, next_nonce=5
    )
    db.read_attempts.return_value = (row,)
    db.read_pending.return_value = ITEM
    events = []

    def refuse(action, attempt, previous):
        events.append("validate")
        raise RelayTransactionValidationError("stored.bytes.invalid")

    def authorize(claim, attempt_id):
        events.append("authorize")
        return p.SendAuthorization(row.signed_tx, None)

    db.authorize_send.side_effect = authorize
    candidate = replace(relay, validation_context=refuse)
    assert candidate.step(ITEM, VIEW) == "VALIDATION_REFUSED"
    assert events == ["validate"]
    db.authorize_send.assert_not_called()
    candidate.send.assert_not_called()


@pytest.mark.parametrize("committed", [True, False])
def test_restart_after_unknown_open_commit_reconciles_before_broadcast(relay, committed):
    db = relay.store
    persist = db.open_attempt.side_effect

    def lose(*args):
        if committed:
            persist(*args)
        else:
            db.read_attempt.return_value = None
        raise CommitOutcomeUnknown

    db.open_attempt.side_effect = lose
    result = relay.step(ITEM, VIEW)
    db.read_attempt.assert_called_once_with(31337, transaction_hash(_SIGNED))
    if not committed:
        assert result == "OPEN_UNKNOWN"
        db.authorize_send.assert_not_called()
        relay.send.assert_not_called()
        return

    assert result == "SUBMITTED"
    saved = db.read_attempt.return_value
    assert saved.records_attempt(db.open_attempt.call_args.args[1])
    db.authorize_send.assert_called_once_with(CLAIM, saved.attempt_id)
    relay.send.assert_called_once_with(_SIGNED)

    # Restart reuses the one persisted attempt and asks for fresh authorization before rebroadcast.
    db.read_pending.return_value = ITEM
    restarted = replace(
        relay,
        sign=Mock(side_effect=AssertionError),
        send=Mock(side_effect=transaction_hash),
    )
    assert restarted.resume(1, lambda _: VIEW) == "SUBMITTED"
    assert db.open_attempt.call_count == 1
    assert restarted.sign.call_count == 0
    assert restarted.send.call_count == 1
    assert db.authorize_send.call_count == 2


@pytest.mark.parametrize(
    "corruption",
    [
        "foreign_action",
        "resolved",
        "partial_projection",
        "different_bytes",
        "replacement",
        "retry_clearance",
        "tx_hash",
    ],
)
def test_unknown_open_commit_never_sends_without_exact_complete_readback(relay, corruption):
    db = relay.store
    persist = db.open_attempt.side_effect

    def commit_then_lose(claim, attempt):
        persist(claim, attempt)
        saved = db.read_attempt.return_value
        if corruption == "foreign_action":
            saved = replace(saved, action_ref=UUID(int=999))
        elif corruption == "resolved":
            saved = replace(
                saved,
                outcome="MINED_SUCCESS",
                block_number=12,
                block_hash=PROOF.block_hash,
                receipt_status=1,
                event=(transaction_hash(_SIGNED), 0),
            )
        elif corruption == "partial_projection":
            saved = replace(saved, replaces=p.NOT_READ)
        elif corruption == "replacement":
            saved = replace(saved, replaces=UUID(int=98))
        elif corruption == "retry_clearance":
            saved = replace(
                saved, cleared_block_number=13, cleared_block_hash=b"c" * 32
            )
        elif corruption == "tx_hash":
            saved = replace(saved, tx_hash=b"h" * 32)
        else:
            saved = replace(saved, signed_tx=b"other")
        db.read_attempt.return_value = saved
        raise CommitOutcomeUnknown

    db.open_attempt.side_effect = commit_then_lose
    assert relay.step(ITEM, VIEW) == "OPEN_UNKNOWN"
    db.read_attempt.assert_called_once_with(LANE.chain_id, transaction_hash(_SIGNED))
    db.authorize_send.assert_not_called()
    relay.send.assert_not_called()


@pytest.mark.parametrize(
    "readback",
    ["missing", "different_bytes", "wrong_attempt_id", "foreign_action", "partial_projection"],
)
def test_send_requires_exact_persisted_attempt_readback(relay, readback):
    persist = relay.store.open_attempt.side_effect

    def commit_then_corrupt_readback(claim, attempt):
        opened = persist(claim, attempt)
        saved = relay.store.read_attempt.return_value
        if readback == "missing":
            saved = None
        elif readback == "different_bytes":
            saved = replace(saved, signed_tx=b"other-bytes")
        elif readback == "wrong_attempt_id":
            saved = replace(saved, attempt_id=UUID(int=999))
        elif readback == "foreign_action":
            saved = replace(saved, action_ref=UUID(int=999))
        else:
            saved = replace(saved, event=p.NOT_READ)
        relay.store.read_attempt.return_value = saved
        return opened

    relay.store.open_attempt.side_effect = commit_then_corrupt_readback
    assert relay.step(ITEM, VIEW) == "WAIT"
    relay.store.read_attempt.assert_called_once_with(
        LANE.chain_id, transaction_hash(_SIGNED)
    )
    relay.store.authorize_send.assert_not_called()
    relay.send.assert_not_called()


@pytest.mark.parametrize("refusal", list(p.SendRefusal))
def test_reauthorize_after_timeout(relay, refusal):
    relay.send.side_effect = TimeoutError
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    relay.store.authorize_send.return_value = p.SendAuthorization(None, refusal)
    assert replace(relay).step(ITEM, VIEW) == "REFUSED"
    assert relay.store.authorize_send.call_count == 2
    assert relay.send.call_count == relay.sign.call_count == 1
    relay.store.record_outcome.assert_not_called()


def test_replacement_original_wins(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (first,) = relay.discover(1)
    relay.store.read_attempt_by_id.return_value = first
    assert relay.step(ITEM, VIEW, replace_hash=first.tx_hash) == "SUBMITTED"
    tx = relay.store.open_attempt.call_args.args[1]
    assert (tx.replaces, tx.nonce, tx.action_ref) == (
        first.attempt_id,
        4,
        first.action_ref,
    )
    assert relay.store.read_attempt.return_value.records_attempt(tx)
    event = (first.tx_hash, 0)
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest, event=event)
    receipt = p.Finality(p.MinedOutcome.MINED_SUCCESS, 12, proof.block_hash, 1, event)
    relay.step(
        ITEM,
        replace(VIEW, proof=proof, nonce=5, receipt=receipt, mined_hash=first.tx_hash),
    )
    relay.store.record_outcome.assert_called_once_with(CLAIM, first.attempt_id, receipt)
    relay.store.close_action.assert_not_called()
    assert relay.send.call_count == 2


@pytest.mark.parametrize(
    "readback",
    ["missing", "foreign_attempt", "foreign_action", "unknown"],
)
def test_replacement_requires_exact_previous_attempt_readback(relay, readback):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (first,) = relay.discover(1)
    relay.store.read_attempt_by_id.reset_mock()
    relay.store.authorize_send.reset_mock()
    relay.send.reset_mock()

    if readback == "missing":
        relay.store.read_attempt_by_id.return_value = None
    elif readback == "foreign_attempt":
        relay.store.read_attempt_by_id.return_value = replace(
            first, attempt_id=UUID(int=999)
        )
    elif readback == "foreign_action":
        relay.store.read_attempt_by_id.return_value = replace(
            first, action_ref=UUID(int=999)
        )
    else:
        relay.store.read_attempt_by_id.side_effect = CommitOutcomeUnknown

    result = relay.step(ITEM, VIEW, replace_hash=first.tx_hash)

    assert result == (
        "VALIDATION_UNKNOWN" if readback == "unknown" else "VALIDATION_REFUSED"
    )
    relay.store.read_attempt_by_id.assert_called_once_with(first.attempt_id)
    assert relay.store.open_attempt.call_count == 2
    replacement = relay.store.open_attempt.call_args.args[1]
    assert replacement.replaces == first.attempt_id
    relay.store.authorize_send.assert_not_called()
    relay.send.assert_not_called()


def test_fenced(relay):
    relay.store.claim_lane.return_value = replace(CLAIM, generation=2)
    assert relay.step(ITEM, VIEW) == "STALE"
    relay.sign.assert_not_called()
    relay.store.authorize_send.assert_not_called()
    relay.send.assert_not_called()


def test_stale_lane_fence_blocks_restart_rebroadcast(relay):
    relay.send.side_effect = TimeoutError
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    relay.store.claim_lane.return_value = replace(CLAIM, generation=CLAIM.generation + 1)
    restarted = replace(
        relay,
        sign=Mock(side_effect=AssertionError),
        send=Mock(side_effect=AssertionError),
    )

    assert restarted.step(ITEM, VIEW) == "STALE"
    restarted.sign.assert_not_called()
    restarted.send.assert_not_called()
    assert relay.store.authorize_send.call_count == 1


def test_unknown_authorization(relay):
    relay.store.authorize_send.side_effect = CommitOutcomeUnknown
    assert relay.step(ITEM, VIEW) == "COMMIT_UNKNOWN"
    relay.send.assert_not_called()


def test_proof_and_indexer(relay):
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest)
    assert relay.step(ITEM, replace(VIEW, proof=proof)) == "WAIT"
    relay.store.close_action.assert_not_called()
    proof = replace(proof, event=(b"m" * 32, 0))
    relay.store.close_action.return_value = p.CloseResult.INDEXER_BEHIND
    assert relay.step(ITEM, replace(VIEW, proof=proof)) is p.CloseResult.INDEXER_BEHIND
    relay.store.close_action.assert_called_once_with(
        ITEM.action_ref, p.ClosedState.SUCCEEDED, proof, 1
    )
    relay.send.assert_not_called()


@pytest.mark.parametrize(
    ("kind", "precondition"),
    [
        (p.ActionKind.MINT_CLAIM, p.PreconditionCode.CLAIM_EXPIRED),
        (p.ActionKind.BIND, p.PreconditionCode.ESCROW_EXPIRED),
        (p.ActionKind.SETTLE, p.PreconditionCode.ESCROW_STATE_PASSED),
        (p.ActionKind.UPDATE_PROVIDER, p.PreconditionCode.PROVIDER_VERSION_PASSED),
    ],
)
@pytest.mark.parametrize("replace_live_attempt", [False, True], ids=["rebroadcast", "replace"])
def test_live_attempt_progresses_when_finalized_precondition_is_false(
    relay, kind, precondition, replace_live_attempt
):
    action = vector_action(kind)
    worker = replace(
        relay,
        role=p.SIGNER_ROLE_OF[kind],
        manifest_binding=_binding_for(action),
    )
    worker.store.read_lane.return_value = replace(STATE, role=worker.role)
    persist_attempt = worker.store.open_attempt.side_effect

    def persist_with_role(claim, tx):
        result = persist_attempt(claim, tx)
        worker.store.read_lane.return_value = replace(
            worker.store.read_lane.return_value, role=worker.role
        )
        return result

    worker.store.open_attempt.side_effect = persist_with_role
    item = replace(ITEM, action=action)
    view = replace(
        VIEW,
        fingerprint=action.call_fingerprint(),
        proof=replace(PROOF, deployment=action.deployment, action_id=action.action_id),
    )
    reservation = (
        VerifiedReservation(action.obligation_id, action.action_id, action.deployment)
        if action.kind is p.ActionKind.MINT_CLAIM
        else None
    )

    assert worker.step(item, view, reservation_verification=reservation) == "SUBMITTED"
    (first,) = worker.store.read_attempts.return_value
    worker.send.reset_mock()
    worker.store.authorize_send.reset_mock()

    finalized = replace(view, proof=replace(view.proof, precondition_code=precondition))
    if replace_live_attempt:
        worker.store.read_attempt_by_id.return_value = first
        result = worker.step(
            item,
            finalized,
            replace_hash=first.tx_hash,
            reservation_verification=reservation,
        )
        assert result == "SUBMITTED"
        replacement_tx = worker.store.open_attempt.call_args.args[1]
        assert replacement_tx.replaces == first.attempt_id
        assert replacement_tx.nonce == first.nonce
        worker.store.read_attempt_by_id.assert_called_once_with(first.attempt_id)
        worker.send.assert_called_once_with(replacement_tx.signed_tx)
    else:
        assert worker.step(item, finalized, reservation_verification=reservation) == "SUBMITTED"
        worker.store.open_attempt.assert_called_once()
        worker.store.authorize_send.assert_called_once_with(CLAIM, first.attempt_id)
        worker.send.assert_called_once_with(first.signed_tx)


def test_live_attempt_progresses_when_finalized_digest_event_is_present(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (first,) = relay.store.read_attempts.return_value
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest, event=(b"m" * 32, 0))

    assert relay.step(ITEM, replace(VIEW, proof=proof)) == "SUBMITTED"
    relay.store.open_attempt.assert_called_once()
    relay.store.authorize_send.assert_called_with(CLAIM, first.attempt_id)
    relay.send.assert_called_with(first.signed_tx)


def test_resume_skips_waiting_action_without_open_attempt_and_advances(relay):
    action_b = vector_action(p.ActionKind.REGISTER_PROVIDER)
    action_id_b = b"b" * 32
    business_id_b = b"c" * 32
    calldata_b = bytearray(action_b.calldata)
    calldata_b[4:36] = business_id_b
    calldata_b[-32:] = action_id_b
    payload = bytes(calldata_b[4:-32])
    digest_preimage = (
        transaction_hash(b"FOXISM:ACTION:V1")
        + action_b.deployment.deployment_id
        + action_b.deployment.contract.rjust(32, b"\0")
        + action_b.selector.ljust(32, b"\0")
        + payload
    )
    action_b = replace(
        action_b,
        action_id=action_id_b,
        business_id=business_id_b,
        calldata=bytes(calldata_b),
        expected_digest=transaction_hash(digest_preimage),
        obligation_id=UUID(int=77),
    )
    item_b = p.PendingAction(UUID(int=3), action_b, 1, NOW)
    relay.store.next_pending.return_value = (ITEM, item_b)
    relay.store.read_action_state.side_effect = lambda ref: p.ActionState(ref, "PENDING", 1, None)
    attempts_by_action = {ITEM.action_ref: (), item_b.action_ref: ()}
    relay.store.read_attempts.side_effect = lambda ref: attempts_by_action[ref]

    def persist(claim, tx):
        row = p.StoredAttempt(
            UUID(int=90),
            tx.action_ref,
            tx.nonce,
            tx.signed_tx,
            tx.tx_hash,
            "UNRESOLVED",
            None,
            None,
            replaces=tx.replaces,
            cleared_block_number=tx.cleared_block_number,
            cleared_block_hash=tx.cleared_block_hash,
            receipt_status=None,
            event=None,
        )
        attempts_by_action[tx.action_ref] = (row,)
        relay.store.read_attempt.return_value = row
        relay.store.read_lane.return_value = replace(
            STATE, open_nonce=tx.nonce, open_action_ref=tx.action_ref, next_nonce=tx.nonce + 1
        )
        relay.store.authorize_send.return_value = p.SendAuthorization(tx.signed_tx, None)
        return p.OpenedAttempt(p.OpenAttemptResult.OPENED, row.attempt_id)

    relay.store.open_attempt.side_effect = persist
    observed = []

    def observe(item):
        observed.append(item.action_ref)
        if item.action_ref == ITEM.action_ref:
            proof = replace(PROOF, precondition_code=p.PreconditionCode.PROVIDER_VERSION_PASSED)
            return replace(VIEW, proof=proof)
        return replace(
            VIEW,
            fingerprint=item.action.call_fingerprint(),
            proof=replace(PROOF, deployment=item.action.deployment, action_id=item.action.action_id),
        )

    assert relay.resume(2, observe) == "SUBMITTED"
    assert observed == [ITEM.action_ref, item_b.action_ref]
    relay.store.open_attempt.assert_called_once()
    submitted_tx = relay.store.open_attempt.call_args.args[1]
    assert submitted_tx.action_ref == item_b.action_ref
    relay.send.assert_called_once_with(submitted_tx.signed_tx)


def test_conflicts(relay):
    with pytest.raises(ChainValueError):
        relay.step(ITEM, replace(VIEW, fingerprint=bytes(32)))
    assert (
        relay.step(ITEM, replace(VIEW, proof=replace(PROOF, digest_at_block=b"z" * 32)))
        == "CONFLICT"
    )
    relay.store.quarantine_action.assert_called_once()
    relay.sign.assert_not_called()


def test_unknown_nonce(relay):
    relay.step(ITEM, VIEW)
    assert relay.step(ITEM, replace(VIEW, nonce=5)) == "QUARANTINED"
    relay.store.quarantine_lane.assert_called_once()
    assert relay.send.call_count == 1


def test_restart_using_only_lane(relay):
    relay.send.side_effect = TimeoutError
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    db = relay.store
    db.next_pending.return_value = (replace(ITEM, action_ref=UUID(int=999)),)
    db.read_pending.return_value = ITEM
    restarted = replace(
        relay,
        sign=Mock(side_effect=AssertionError),
        send=Mock(side_effect=transaction_hash),
    )
    assert restarted.resume(1, lambda item: VIEW) == "SUBMITTED"
    db.read_pending.assert_called_once_with(ITEM.action_ref)
    db.next_pending.assert_not_called()
    restarted.send.assert_called_once_with(_SIGNED)
    assert db.open_attempt.call_count == 1
    assert db.authorize_send.call_count == 2


def test_restart_fails_closed_on_partial_b04d_attempt_readback(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (row,) = relay.discover(1)
    relay.store.read_attempts.return_value = (replace(row, receipt_status=p.NOT_READ),)
    relay.store.authorize_send.reset_mock()
    restarted = replace(
        relay,
        sign=Mock(side_effect=AssertionError),
        send=Mock(side_effect=AssertionError),
    )

    assert restarted.step(ITEM, VIEW) == "WAIT"
    restarted.sign.assert_not_called()
    relay.store.authorize_send.assert_not_called()
    restarted.send.assert_not_called()


def test_unknown_record_commit_uses_exact_finality_readback_without_resending(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (row,) = relay.discover(1)
    receipt = p.Finality(p.MinedOutcome.MINED_REVERTED, 12, PROOF.block_hash, 0, None)
    relay.store.record_outcome.side_effect = CommitOutcomeUnknown
    relay.store.read_attempt_by_id.return_value = replace(
        row,
        outcome="MINED_REVERTED",
        block_number=receipt.block_number,
        block_hash=receipt.block_hash,
        receipt_status=receipt.receipt_status,
        event=receipt.event,
    )

    result = relay.step(
        ITEM, replace(VIEW, nonce=5, receipt=receipt, mined_hash=row.tx_hash)
    )

    assert result is p.RecordResult.ALREADY_RECORDED
    readback = relay.store.read_attempt_by_id.return_value
    assert readback.records_outcome(receipt)
    relay.store.read_attempt_by_id.assert_called_once_with(row.attempt_id)
    assert relay.store.open_attempt.call_count == 1
    assert relay.send.call_count == 1
    relay.store.close_action.assert_not_called()


@pytest.mark.parametrize(
    "corruption",
    [
        "foreign_attempt",
        "foreign_action",
        "changed_nonce",
        "changed_bytes",
        "changed_replacement",
        "wrong_outcome",
        "wrong_finality",
        "partial_projection",
    ],
)
def test_unknown_record_commit_stays_unknown_on_nonexact_readback(relay, corruption):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (row,) = relay.discover(1)
    receipt = p.Finality(p.MinedOutcome.MINED_REVERTED, 12, PROOF.block_hash, 0, None)
    saved = replace(
        row,
        outcome="MINED_REVERTED",
        block_number=receipt.block_number,
        block_hash=receipt.block_hash,
        receipt_status=receipt.receipt_status,
        event=receipt.event,
    )
    mutations = {
        "foreign_attempt": {"attempt_id": UUID(int=99)},
        "foreign_action": {"action_ref": UUID(int=99)},
        "changed_nonce": {"nonce": row.nonce + 1},
        "changed_bytes": {"signed_tx": b"tampered"},
        "changed_replacement": {"replaces": UUID(int=99)},
        "wrong_outcome": {
            "outcome": "MINED_SUCCESS",
            "receipt_status": 1,
            "event": (row.tx_hash, 0),
        },
        "wrong_finality": {"block_hash": b"z" * 32},
        "partial_projection": {"event": p.NOT_READ},
    }
    relay.store.read_attempt_by_id.return_value = replace(
        saved, **mutations[corruption]
    )
    relay.store.record_outcome.side_effect = CommitOutcomeUnknown

    result = relay.step(
        ITEM, replace(VIEW, nonce=5, receipt=receipt, mined_hash=row.tx_hash)
    )

    assert result == "OUTCOME_UNKNOWN"
    relay.store.read_attempt_by_id.assert_called_once_with(row.attempt_id)
    assert relay.store.open_attempt.call_count == 1
    assert relay.send.call_count == 1
    relay.store.close_action.assert_not_called()


def test_unexplained_nonce_blocks_terminal_proof(relay):
    proof = replace(PROOF, precondition_code=p.PreconditionCode.PROVIDER_VERSION_PASSED)
    relay.step(ITEM, replace(VIEW, nonce=5, proof=proof))
    relay.store.quarantine_lane.assert_called_once()
    relay.store.close_action.assert_not_called()


def test_mined_without_event_only_records_nonce(relay):
    relay.step(ITEM, VIEW)
    (row,) = relay.discover(1)
    receipt = p.Finality(p.MinedOutcome.MINED_SUCCESS, 12, PROOF.block_hash, 1, None)
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest)
    result = relay.step(
        ITEM,
        replace(VIEW, nonce=5, proof=proof, receipt=receipt, mined_hash=row.tx_hash),
    )
    assert result == "WAIT"
    relay.store.record_outcome.assert_not_called()
    relay.store.close_action.assert_not_called()


def test_reverted_action_can_retry_after_intervening_nonce(relay):
    relay.step(ITEM, VIEW)
    (row,) = relay.discover(1)
    db = relay.store
    db.read_lane.return_value = replace(STATE, next_nonce=6)
    db.read_attempts.return_value = (
        replace(
            row,
            outcome="MINED_REVERTED",
            block_number=10,
            block_hash=b"r" * 32,
            receipt_status=0,
            event=None,
        ),
    )
    relay.sign.return_value = b"retry"
    assert relay.step(ITEM, replace(VIEW, nonce=6)) == "WAIT"
    assert relay.step(ITEM, replace(VIEW, nonce=6, retry_cleared=True)) == "SUBMITTED"
    tx = db.open_attempt.call_args.args[1]
    assert (tx.nonce, tx.cleared_block_number, tx.cleared_block_hash) == (
        6,
        12,
        PROOF.block_hash,
    )


@pytest.mark.parametrize("kind", list(p.ActionKind))
def test_canonical_digest_before_signing(relay, kind):
    action = vector_action(kind)
    worker = replace(
        relay,
        role=p.SIGNER_ROLE_OF[kind],
        manifest_binding=_binding_for(action),
    )
    worker.store.read_lane.return_value = replace(STATE, role=worker.role)

    def run(a):
        return worker.step(
            replace(ITEM, action=a),
            replace(
                VIEW,
                fingerprint=a.call_fingerprint(),
                proof=replace(PROOF, deployment=a.deployment),
            ),
            reservation_verification=(
                VerifiedReservation(a.obligation_id, a.action_id, a.deployment)
                if a.kind is p.ActionKind.MINT_CLAIM
                else None
            ),
        )

    with pytest.raises(ChainValueError):
        run(replace(action, expected_digest=b"z" * 32))
    with pytest.raises(ChainValueError):
        run(replace(action, calldata=action.calldata + b"x"))
    worker.sign.assert_not_called()
    assert run(action) == "SUBMITTED"


def test_register_has_no_terminal_precondition(relay):
    proof = replace(PROOF, precondition_code=p.PreconditionCode.PROVIDER_VERSION_PASSED)
    relay.step(ITEM, replace(VIEW, proof=proof))
    relay.store.close_action.assert_not_called()
    relay.send.assert_not_called()


@pytest.mark.parametrize(
    "fault", ["future", "fork", "duplicate", "orphan", "unknown", "hash"]
)
def test_invalid_history_cannot_advance_or_send(relay, fault):
    db = relay.store
    row = p.StoredAttempt(
        UUID(int=9),
        ITEM.action_ref,
        3,
        b"old",
        transaction_hash(b"old"),
        "MINED_REVERTED",
        12,
        b"b" * 32,
        replaces=None,
        cleared_block_number=None,
        cleared_block_hash=None,
        receipt_status=0,
        event=None,
    )
    history = {
        "future": (replace(row, block_number=13),),
        "fork": (replace(row, block_number=12, block_hash=b"z" * 32),),
        "duplicate": (row, row),
        "orphan": (
            replace(
                row,
                outcome="CANNOT_TAKE_EFFECT",
                block_number=None,
                block_hash=None,
                receipt_status=None,
                event=None,
            ),
        ),
        "unknown": (replace(row, outcome="UNKNOWN"),),
        "hash": (replace(row, signed_tx=b"tampered"),),
    }
    db.read_attempts.return_value = history[fault]
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest, event=(b"a" * 32, 1))
    relay.step(ITEM, replace(VIEW, proof=proof))
    db.close_action.assert_not_called()
    relay.step(ITEM, replace(VIEW, retry_cleared=True))
    db.open_attempt.assert_not_called()
    relay.send.assert_not_called()


def test_missing_provenance_is_quarantined(relay):
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest)
    relay.step(ITEM, replace(VIEW, proof=proof))
    relay.store.quarantine_action.assert_called_once_with(
        ITEM.action_ref, "MISSING_FINALIZED_EVENT"
    )
    relay.store.close_action.assert_not_called()


def test_nonce_jump_after_known_mined_attempt_quarantines_lane(relay):
    relay.step(ITEM, VIEW)
    (row,) = relay.discover(1)
    event = (row.tx_hash, 0)
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest, event=event)
    receipt = p.Finality(p.MinedOutcome.MINED_SUCCESS, 12, proof.block_hash, 1, event)
    result = relay.step(
        ITEM,
        replace(VIEW, nonce=6, proof=proof, receipt=receipt, mined_hash=row.tx_hash),
    )
    assert result == "QUARANTINED"
    relay.store.quarantine_lane.assert_called_once_with(LANE, "UNKNOWN_NONCE_CONSUMER")
    relay.store.record_outcome.assert_not_called()
    assert relay.send.call_count == 1


def test_reverted_receipt_can_coexist_with_other_finalized_action_event(relay):
    relay.step(ITEM, VIEW)
    (row,) = relay.discover(1)
    external_event = (b"e" * 32, 7)
    proof = replace(PROOF, digest_at_block=ACTION.expected_digest, event=external_event)
    receipt = p.Finality(p.MinedOutcome.MINED_REVERTED, 12, proof.block_hash, 0, None)
    relay.store.record_outcome.return_value = p.RecordResult.RECORDED
    result = relay.step(
        ITEM,
        replace(VIEW, nonce=5, proof=proof, receipt=receipt, mined_hash=row.tx_hash),
    )
    assert result == p.RecordResult.RECORDED
    relay.store.record_outcome.assert_called_once_with(CLAIM, row.attempt_id, receipt)
    relay.store.close_action.assert_not_called()
    assert relay.send.call_count == 1


def test_restart_reads_open_action_by_identity(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    db = relay.store
    (row,) = db.read_attempts.return_value
    db.read_lane.return_value = replace(
        STATE, open_nonce=4, open_action_ref=ITEM.action_ref, next_nonce=5
    )
    db.read_pending.return_value = ITEM
    db.next_pending.return_value = (replace(ITEM, action_ref=UUID(int=999)),)
    restarted = replace(relay, sign=Mock(side_effect=AssertionError))
    assert restarted.resume(1, lambda item: VIEW) == "SUBMITTED"
    db.read_pending.assert_called_once_with(ITEM.action_ref)
    db.next_pending.assert_not_called()
    db.authorize_send.assert_called_with(CLAIM, row.attempt_id)
    assert relay.sign.call_count == 1
    assert relay.send.call_count == 2


@pytest.mark.parametrize(
    "pending",
    [None, replace(ITEM, action_ref=UUID(int=999))],
    ids=["missing", "foreign-identity"],
)
def test_restart_fails_closed_when_open_action_lookup_is_not_exact(relay, pending):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    db = relay.store
    (row,) = db.read_attempts.return_value
    db.read_lane.return_value = replace(
        STATE, open_nonce=4, open_action_ref=ITEM.action_ref, next_nonce=5
    )
    db.read_pending.return_value = pending
    db.next_pending.return_value = (ITEM,)
    db.authorize_send.reset_mock()
    restarted = replace(
        relay,
        sign=Mock(side_effect=AssertionError),
        send=Mock(side_effect=AssertionError),
    )
    assert restarted.resume(1, lambda _: pytest.fail("must not observe another action")) == "WAIT"
    db.read_pending.assert_called_once_with(ITEM.action_ref)
    db.next_pending.assert_not_called()
    db.authorize_send.assert_not_called()
    db.record_outcome.assert_not_called()
    assert row.action_ref == ITEM.action_ref

@pytest.mark.parametrize("unproven", ["quarantined_lane", "foreign_attempt_history"])
def test_resume_does_not_advance_after_wait_without_safe_continuation(
    relay, monkeypatch, unproven
):
    next_item = replace(ITEM, action_ref=UUID(int=99))
    relay.store.next_pending.return_value = (ITEM, next_item)
    if unproven == "quarantined_lane":
        relay.store.read_lane.return_value = replace(
            STATE, quarantine_reason="TEST_QUARANTINE"
        )
        relay.store.read_attempts.return_value = ()
    else:
        relay.store.read_lane.return_value = STATE
        relay.store.read_attempts.return_value = (Mock(action_ref=UUID(int=99)),)

    observed = []

    def observe(item):
        observed.append(item.action_ref)
        return VIEW

    monkeypatch.setattr(Relay, "step", lambda _self, _pending, _view: "WAIT")

    assert relay.resume(2, observe) == "WAIT"
    assert observed == [ITEM.action_ref]
    relay.store.next_pending.assert_called_once()
