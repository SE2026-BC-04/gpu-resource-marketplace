from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import UUID

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Observation, Relay, transaction_hash
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    DeploymentKey,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
LANE = p.LaneKey(31337, b"s" * 20)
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
        Mock(return_value=b"signed"),
        Mock(side_effect=transaction_hash),
    )


@pytest.mark.parametrize("committed", [True, False])
def test_restart_after_unknown_open(relay, committed):
    db = relay.store
    persist = db.open_attempt.side_effect

    def lose(*args):
        if committed:
            persist(*args)
        raise CommitOutcomeUnknown

    db.open_attempt.side_effect = lose
    assert relay.step(ITEM, VIEW) == "OPEN_UNKNOWN"
    db.read_attempt.assert_called_once_with(31337, transaction_hash(b"signed"))
    relay.send.assert_not_called()
    db.authorize_send.assert_not_called()
    if committed:
        restarted = replace(relay, sign=Mock(side_effect=AssertionError))
        assert restarted.discover(1) == db.read_attempts.return_value
        assert restarted.step(ITEM, VIEW) == "SUBMITTED"
        relay.send.assert_called_once_with(b"signed")


@pytest.mark.parametrize("readback", ["missing", "different_bytes"])
def test_send_requires_exact_persisted_attempt_readback(relay, readback):
    persist = relay.store.open_attempt.side_effect

    def commit_then_corrupt_readback(claim, attempt):
        opened = persist(claim, attempt)
        saved = relay.store.read_attempt.return_value
        relay.store.read_attempt.return_value = (
            None if readback == "missing" else replace(saved, signed_tx=b"other-bytes")
        )
        return opened

    relay.store.open_attempt.side_effect = commit_then_corrupt_readback
    assert relay.step(ITEM, VIEW) == "WAIT"
    relay.store.read_attempt.assert_called_once_with(
        LANE.chain_id, transaction_hash(b"signed")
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
    relay.sign.return_value = b"replacement"
    assert relay.step(ITEM, VIEW, replace_hash=first.tx_hash) == "SUBMITTED"
    tx = relay.store.open_attempt.call_args.args[1]
    assert (tx.replaces, tx.nonce, tx.action_ref) == (
        first.attempt_id,
        4,
        first.action_ref,
    )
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


def test_fenced(relay):
    relay.store.claim_lane.return_value = replace(CLAIM, generation=2)
    assert relay.step(ITEM, VIEW) == "STALE"
    relay.sign.assert_not_called()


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
    restarted.send.assert_called_once_with(b"signed")
    assert db.open_attempt.call_count == 1
    assert db.authorize_send.call_count == 2


def test_unknown_record_never_releases_or_resends(relay):
    relay.step(ITEM, VIEW)
    (row,) = relay.discover(1)
    receipt = p.Finality(p.MinedOutcome.MINED_REVERTED, 12, PROOF.block_hash, 0, None)
    relay.store.record_outcome.side_effect = CommitOutcomeUnknown
    assert (
        relay.step(
            ITEM, replace(VIEW, nonce=5, receipt=receipt, mined_hash=row.tx_hash)
        )
        == "OUTCOME_UNKNOWN"
    )
    relay.store.read_attempt_by_id.assert_called_once_with(row.attempt_id)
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
        replace(row, outcome="MINED_REVERTED", block_number=10, block_hash=b"r" * 32),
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
    worker = replace(relay, role=p.SIGNER_ROLE_OF[kind])
    worker.store.read_lane.return_value = replace(STATE, role=worker.role)

    def run(a):
        return worker.step(
            replace(ITEM, action=a),
            replace(
                VIEW,
                fingerprint=a.call_fingerprint(),
                proof=replace(PROOF, deployment=a.deployment),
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
        PROOF.block_hash,
    )
    history = {
        "future": (replace(row, block_number=13),),
        "fork": (replace(row, block_hash=b"z" * 32),),
        "duplicate": (row, row),
        "orphan": (
            replace(
                row, outcome="CANNOT_TAKE_EFFECT", block_number=None, block_hash=None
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
