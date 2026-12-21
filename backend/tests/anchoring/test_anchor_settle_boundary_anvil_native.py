"""C-ESCROW / C-ANCHOR: contract-boundary regressions of the Python ``SETTLE`` and ``PUBLISH`` builders on Anvil.

Contract-boundary evidence only, NOT funded end-to-end acceptance: no API, Manager, relay, Indexer, PostgreSQL, admission
or finality is involved. ``fund`` and BIND are test setup, and the anchor store is the in-memory fake of the port.
It adds to ``tests/test_builders_anvil_native.py`` (same chain fixture, same skip gate) only what that module does not
send to the chain: a consumed action id with a changed payload, the commitment of ``commitment_v1`` carried by
``AnchorPublisher``, a wrong target contract or deployment id, and anchoring next to settlement.
"""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
import test_builders_anvil_native as builders
from fake_anchor_store import FakeAnchorStore
from test_builders_anvil_native import (
    _ENABLED,
    _STATE,
    _UNAUTHORIZED,
    CHAIN_ID,
    DEPOSIT,
    NOT_RUN_REASON,
    Chain,
    _bound,
    address_word,
    random_address,
    random_id,
    role,
)

from gpu_marketplace.anchoring.commitment_v1 import AnchorContextV1, result_commitment_v1
from gpu_marketplace.anchoring.ports import AnchorObligation, AnchorPublisher, PublishOutcome, ReserveOutcome
from gpu_marketplace.chain_relay.publish import publish_action
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.settlement.policy import Decision

chain = builders.chain  # the fixture of the builders module
pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)


def _money(chain: Chain) -> tuple[int, int, int, int, int]:
    """Payer, payee and escrow token balances, ``totalHeld`` and the supply."""
    return (
        chain.balance_of(chain.keys["payer"].address),
        chain.balance_of(chain.keys["payee"].address),
        chain.balance_of(chain.escrow.contract),
        chain.total_held(),
        chain.total_supply(),
    )


@pytest.mark.parametrize("decision", [Decision.PAY, Decision.REFUND])
def test_a_consumed_settle_action_id_with_a_changed_payload_moves_nothing(chain: Chain, decision: Decision) -> None:
    settlement = chain.keys["settlement"]
    first, second = _bound(chain), _bound(chain)
    done = settle_action(chain.escrow, first, decision, random_id(), uuid4())
    chain.send_ok(settlement, done.deployment.contract, done.calldata)
    after = _money(chain)
    assert after[2] == after[3] == DEPOSIT  # only the second escrow is still held
    other = Decision.REFUND if decision is Decision.PAY else Decision.PAY
    for escrow_id, changed in ((first, other), (second, decision), (second, other)):
        replay = settle_action(chain.escrow, escrow_id, changed, done.action_id, uuid4())
        assert replay.expected_digest != done.expected_digest
        chain.refused(settlement, replay, "ActionIdUsed")
    assert chain.escrow_digest(done.action_id) == done.expected_digest
    assert chain.escrow_state(second) == _STATE["BOUND"]
    assert _money(chain) == after


def test_the_stored_commitment_is_the_one_commitment_v1_computed_and_cannot_be_replaced(chain: Chain) -> None:
    publisher = chain.keys["publisher"]
    anchor_id = random_id()
    context = AnchorContextV1(
        chain_id=CHAIN_ID,
        anchor_contract=chain.anchor.contract,
        deployment_id=chain.deployment_id,
        anchor_id=anchor_id,
        salt=random_id(),
        scheme_version=1,
    )
    payload, signature = b'{"test":"payload"}', os.urandom(64)  # bytes to commit to; no verification is claimed
    commitment = result_commitment_v1(payload, signature, context)
    obligation = AnchorObligation(chain.anchor, anchor_id, commitment, 1, random_id(), uuid4())
    publisher_port = AnchorPublisher(FakeAnchorStore())
    reserved = publisher_port.reserve(obligation, funded=True, accepted_signed_result=True)
    assert reserved.outcome is PublishOutcome.RESERVED
    action = publisher_port.prepare(obligation_id=obligation.obligation_id).action
    assert action is not None
    chain.send_ok(publisher, action.deployment.contract, action.calldata)
    assert chain.anchor_of(anchor_id) == (commitment, 1)
    assert chain.anchor_digest(action.action_id) == action.expected_digest
    # a restart before the obligation is marked published prepares the same bytes, and the chain refuses them
    again = publisher_port.prepare(obligation_id=obligation.obligation_id).action
    assert again == action
    chain.refused(publisher, again, "ActionIdUsed")

    changed = result_commitment_v1(b'{"test":"changed"}', signature, context)
    assert changed != commitment
    # the same action id carrying another commitment or another anchor
    other_anchor = random_id()
    for target_anchor, value in ((anchor_id, changed), (other_anchor, commitment)):
        replay = publish_action(chain.anchor, target_anchor, value, 1, action.action_id, uuid4())
        chain.refused(publisher, replay, "ActionIdUsed")
    # a new action id cannot rewrite the record
    chain.refused(
        publisher, publish_action(chain.anchor, anchor_id, changed, 1, random_id(), uuid4()), "AnchorConflict"
    )
    assert chain.anchor_of(anchor_id) == (commitment, 1)
    assert chain.anchor_of(other_anchor) == (bytes(32), 0)
    assert chain.anchor_digest(action.action_id) == action.expected_digest
    # the store port refuses the changed payload too, and keeps the first value
    conflicting = AnchorObligation(chain.anchor, anchor_id, changed, 1, obligation.action_id, obligation.obligation_id)
    store = FakeAnchorStore()
    assert store.reserve(obligation).outcome is ReserveOutcome.RESERVED
    assert store.reserve(conflicting).outcome is ReserveOutcome.CONFLICT
    assert store.read(obligation_id=obligation.obligation_id) == obligation


def test_settle_and_publish_built_for_another_target_contract_change_nothing(chain: Chain) -> None:
    escrow_id, anchor_id = _bound(chain), random_id()
    before = _money(chain)
    cases = [
        ("settlement", settle_action(DeploymentKey(CHAIN_ID, chain.anchor.contract, chain.deployment_id),
                                     escrow_id, Decision.PAY, random_id(), uuid4())),
        ("publisher", publish_action(DeploymentKey(CHAIN_ID, chain.escrow.contract, chain.deployment_id),
                                     anchor_id, random_id(), 1, random_id(), uuid4())),
    ]  # fmt: skip
    for lane, action in cases:
        # no such function on the other contract: empty revert data
        chain.refused(chain.keys[lane], action, b"")
        assert chain.anchor_digest(action.action_id) == chain.escrow_digest(action.action_id) == bytes(32)
    # an address with no code takes the transaction and records nothing: a mined status alone is not success
    nowhere = settle_action(
        DeploymentKey(CHAIN_ID, random_address(), chain.deployment_id), escrow_id, Decision.PAY, random_id(), uuid4()
    )
    assert chain.send_action(chain.keys["settlement"], nowhere)["logs"] == []
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    assert chain.anchor_of(anchor_id) == (bytes(32), 0)
    assert _money(chain) == before


def test_a_wrong_deployment_id_is_not_refused_on_chain_and_only_the_digest_shows_it(chain: Chain) -> None:
    """Frozen ABI: neither call carries a deployment id or digest, so the contract computes its own and executes.

    The off-chain relay binding and digest comparison are the defence; neither is exercised here.
    """
    wrong_escrow = DeploymentKey(CHAIN_ID, chain.escrow.contract, random_id())
    wrong_anchor = DeploymentKey(CHAIN_ID, chain.anchor.contract, random_id())
    escrow_id, anchor_id, commitment = _bound(chain), random_id(), random_id()

    settle = settle_action(wrong_escrow, escrow_id, Decision.REFUND, random_id(), uuid4())
    chain.send_ok(chain.keys["settlement"], settle.deployment.contract, settle.calldata)
    stored = chain.escrow_digest(settle.action_id)
    assert stored != settle.expected_digest
    assert stored == settle_action(chain.escrow, escrow_id, Decision.REFUND, settle.action_id, uuid4()).expected_digest

    publish = publish_action(wrong_anchor, anchor_id, commitment, 1, random_id(), uuid4())
    chain.send_ok(chain.keys["publisher"], publish.deployment.contract, publish.calldata)
    stored = chain.anchor_digest(publish.action_id)
    assert stored != publish.expected_digest
    right = publish_action(chain.anchor, anchor_id, commitment, 1, publish.action_id, uuid4())
    assert stored == right.expected_digest


@pytest.mark.parametrize("publish_first", [True, False])
def test_anchoring_and_settlement_succeed_and_fail_independently(chain: Chain, publish_first: bool) -> None:
    publisher, settlement = chain.keys["publisher"], chain.keys["settlement"]
    escrow_id, anchor_id, action_id = _bound(chain), random_id(), random_id()
    # one action id for both: each contract has its own used set
    publish = publish_action(chain.anchor, anchor_id, random_id(), 1, action_id, uuid4())
    settle = settle_action(chain.escrow, escrow_id, Decision.PAY, action_id, uuid4())
    held = _money(chain)

    # a refused attempt on each side first: it consumes nothing on either contract
    chain.refused(settlement, publish, _unauthorized(chain, "settlement", "ANCHOR_PUBLISHER_ROLE"))
    chain.refused(publisher, settle, _unauthorized(chain, "publisher", "SETTLEMENT_ROLE"))
    assert chain.anchor_digest(action_id) == chain.escrow_digest(action_id) == bytes(32)

    def do_publish() -> None:
        money = _money(chain)
        chain.send_ok(publisher, publish.deployment.contract, publish.calldata)
        assert _money(chain) == money  # anchoring moves no value

    def do_settle() -> None:
        chain.send_ok(settlement, settle.deployment.contract, settle.calldata)

    steps = [do_publish, do_settle] if publish_first else [do_settle, do_publish]
    steps[0]()
    if publish_first:
        assert chain.escrow_state(escrow_id) == _STATE["BOUND"] and _money(chain) == held
    else:
        assert chain.anchor_of(anchor_id) == (bytes(32), 0)
    steps[1]()
    assert chain.anchor_digest(action_id) == publish.expected_digest
    assert chain.escrow_digest(action_id) == settle.expected_digest != publish.expected_digest
    # a failed replay on one side leaves the other side's record and the terminal balances alone
    final = _money(chain)
    chain.refused(publisher, publish, "ActionIdUsed")
    chain.refused(settlement, settle, "ActionIdUsed")
    assert _money(chain) == final
    assert final[2] == final[3] == 0 and final[1] - held[1] == DEPOSIT


def _unauthorized(chain: Chain, lane: str, role_name: str) -> bytes:
    return _UNAUTHORIZED + address_word(chain.keys[lane].address) + role(role_name)
