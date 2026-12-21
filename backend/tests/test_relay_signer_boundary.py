"""Relay custody boundary: a replaced signer, a foreign role or lane, and an unknown send.

The store is the mock of ``test_a_relay``; the transaction validator is the real one. The manifest binding
given to the validator is the only thing that names the current holder of a lane. No custody is rotated.
"""

# ruff: noqa: F811  (the ``relay`` fixture is imported and then named as a test argument)
from dataclasses import replace

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.common.chain_values import ChainValueError
from test_a_relay import (
    ITEM,
    LANE,
    PROOF,
    ROLE,
    STATE,
    VIEW,
    _sign_tx,
    _validation_context,
    relay,  # noqa: F401  (fixture)
    vector_action,
)

NEW_HOLDER = b"\x5a" * 20
NEW_LANE = p.LaneKey(LANE.chain_id, NEW_HOLDER)


def _rotated_context(action, attempt, previous):
    """The same readback as before, with a manifest that names another holder for the lane's role."""
    context = _validation_context(action, attempt, previous)
    binding = context.binding
    holders, lanes = dict(binding.role_holders), dict(binding.lanes)
    holders[ROLE], lanes[ROLE] = NEW_HOLDER, NEW_LANE
    return replace(context, binding=replace(binding, role_holders=holders, lanes=lanes))


def _assert_nothing_authorized(worker):
    worker.store.authorize_send.assert_not_called()
    worker.send.assert_not_called()
    worker.store.record_outcome.assert_not_called()
    worker.store.close_action.assert_not_called()


def _submitted(relay):
    assert relay.step(ITEM, VIEW) == "SUBMITTED"
    (row,) = relay.discover(1)
    for mock in (relay.sign, relay.send, relay.store.authorize_send, relay.store.open_attempt):
        mock.reset_mock()
    return row


def test_replaced_signer_cannot_open_a_new_attempt(relay):
    old = replace(relay, validation_context=_rotated_context)
    assert old.step(ITEM, VIEW) == "VALIDATION_REFUSED"
    old.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(old)


def test_replaced_signer_cannot_rebroadcast_its_persisted_attempt(relay):
    _submitted(relay)
    old = replace(relay, validation_context=_rotated_context)
    assert old.step(ITEM, VIEW) == "VALIDATION_REFUSED"
    old.sign.assert_not_called()
    old.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(old)


def test_replaced_signer_cannot_fee_bump_its_persisted_attempt(relay):
    first = _submitted(relay)
    relay.store.read_attempt_by_id.return_value = first
    old = replace(relay, validation_context=_rotated_context)
    assert old.step(ITEM, VIEW, replace_hash=first.tx_hash) == "VALIDATION_REFUSED"
    old.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(old)


def test_new_lane_neither_adopts_nor_re_signs_the_old_lane_attempt(relay):
    _submitted(relay)
    state = replace(STATE, lane=NEW_LANE)
    relay.store.read_lane.return_value = state
    relay.store.claim_lane.return_value = p.LaneClaim(
        NEW_LANE, "worker", 3, 10, state.lease_expires_at
    )
    successor = replace(relay, lane=NEW_LANE, validation_context=_rotated_context)
    # The action still has an unresolved attempt of the old lane, and the new lane owns no nonce.
    assert successor.step(ITEM, replace(VIEW, lane=NEW_LANE)) == "WAIT"
    successor.sign.assert_not_called()
    successor.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(successor)


def test_signer_backend_that_holds_another_key_is_refused_before_persist(relay):
    foreign = replace(LANE, signer=NEW_HOLDER)
    # Bytes signed by the fixture key, offered by a relay and manifest that name another holder.
    state = replace(STATE, lane=foreign)
    relay.store.read_lane.return_value = state
    relay.store.claim_lane.return_value = p.LaneClaim(
        foreign, "worker", 3, 10, state.lease_expires_at
    )
    worker = replace(relay, lane=foreign, validation_context=_rotated_context)
    assert worker.step(ITEM, replace(VIEW, lane=foreign)) == "VALIDATION_REFUSED"
    worker.sign.assert_called_once()
    worker.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(worker)


@pytest.mark.parametrize(
    "kind",
    [k for k in p.ActionKind if p.SIGNER_ROLE_OF[k] is not ROLE],
    ids=lambda k: k.value,
)
def test_action_of_another_role_never_reaches_this_lane_signer(relay, kind):
    action = vector_action(kind)
    item = replace(ITEM, action=action)
    proof = replace(PROOF, deployment=action.deployment, action_id=action.action_id)
    view = replace(VIEW, fingerprint=action.call_fingerprint(), proof=proof)
    with pytest.raises(ChainValueError, match="role"):
        relay.step(item, view)
    assert relay.store.method_calls == []
    relay.sign.assert_not_called()
    relay.send.assert_not_called()


def test_observation_of_another_lane_is_refused_before_the_store(relay):
    with pytest.raises(ChainValueError, match="lane"):
        relay.step(ITEM, replace(VIEW, lane=NEW_LANE))
    assert relay.store.method_calls == []
    relay.sign.assert_not_called()


def test_lane_registered_for_another_role_is_blocked(relay):
    relay.store.read_lane.return_value = replace(STATE, role=p.SignerRole.BINDER)
    assert relay.step(ITEM, VIEW) == "BLOCKED"
    relay.sign.assert_not_called()
    relay.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(relay)


@pytest.mark.parametrize("answer", [b"\x11" * 32, b"", None], ids=["other-hash", "empty", "none"])
def test_unrecognized_send_answer_is_unknown_and_is_not_signed_again(relay, answer):
    relay.send.side_effect = None
    relay.send.return_value = answer
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    (row,) = relay.discover(1)

    # The next cycle may only offer the persisted bytes again, under a fresh authorization.
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    assert relay.sign.call_count == relay.store.open_attempt.call_count == 1
    assert [c.args for c in relay.send.call_args_list] == [(row.signed_tx,)] * 2
    assert relay.store.authorize_send.call_count == 2
    relay.store.record_outcome.assert_not_called()
    relay.store.close_action.assert_not_called()


def test_consumed_nonce_after_unknown_send_waits_for_the_receipt(relay):
    relay.send.side_effect = TimeoutError
    assert relay.step(ITEM, VIEW) == "SEND_UNKNOWN"
    (row,) = relay.discover(1)
    view = replace(VIEW, nonce=5, mined_hash=row.tx_hash, receipt=None)
    assert relay.step(ITEM, view) == "WAIT"
    assert relay.sign.call_count == relay.send.call_count == 1
    assert relay.store.authorize_send.call_count == 1
    relay.store.quarantine_lane.assert_not_called()
    relay.store.record_outcome.assert_not_called()


def test_fee_bump_naming_a_hash_that_is_not_the_latest_attempt_signs_nothing(relay):
    _submitted(relay)
    stale = transaction_hash(_sign_tx(LANE, ITEM.action, 3, None))
    assert relay.step(ITEM, VIEW, replace_hash=stale) == "STALE"
    relay.sign.assert_not_called()
    relay.store.open_attempt.assert_not_called()
    _assert_nothing_authorized(relay)
