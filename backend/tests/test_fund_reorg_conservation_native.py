"""C-ESCROW / C-ACC (C05C): conservation through ``chain_relay/fund.py`` across a reorg, on the real relay + Indexer + Anvil.

Closes the NOT_RUN "conservation through fund.py" of the W43 reorg tests. Test only. The difference from
``test_relay_indexer_reorg_native`` is that the ``fund`` transaction is built here by ``fund.fund_calldata`` over a
``fund.Quote`` whose signature is made over ``fund.quote_digest`` by a TEST key that holds ``QUOTE_SIGNER_ROLE`` (the
harness grants it), not by the raw helper ``Chain.fund_escrow``. Everything else reuses that module and its disclosures:

* one in-memory signer key per role lane, random per run, ``coincurve`` signatures, no custody code; the quote signer is a
  plain test key and stands in for the API quote signer and for a wallet; the payer wallet is a random key;
* the relay reads the chain at ``head - FINALITY_DEPTH`` (a test value, PENDING_PARAMS stays pending);
* the DB owner inserts the ``BIND`` and ``SETTLE`` action rows (no writer login exists yet), the ``SETTLE`` insert with its
  backstop trigger off for that one insert (see ``Rig.enqueue_as_owner``); ``approve`` and the payer credit are raw calldata;
* a reorg is one Anvil node rewinding its own chain with ``evm_snapshot`` / ``evm_revert`` and new empty blocks; it is not a
  fork between nodes, and Anvil does not re-gossip the dropped transactions. The fund transaction is sent by the test, not by
  a relay lane (``fund`` is the payer's call), so in the cases where the fund block is dropped the test does not re-send it.

Conservation is ``payer + payee + held == totalSupply`` (the escrow contract's own balance equals ``held``).

Skipped with the same NOT_RUN reason as the existing native tests unless the disposable PostgreSQL variables and
``GPU_MARKETPLACE_ANVIL_BINARY`` are set and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import pytest
from test_builders_anvil_native import _STATE, address_word, random_id, selector, word
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures and helpers of the existing native test
    _ENABLED,
    ESCROW_AMOUNT,
    FINALITY_DEPTH,
    NOT_RUN_REASON,
    Rig,
    bind_in_queue,
    chain,
    credit_payer,
    database,
    engines,
    logins,
    make_finisher,
    owner,
    rig,
    rolled_out,
    script,
    store,
)
from test_relay_indexer_reorg_native import (
    _settle,
    checkpoints,
    conserved,
    index_fault,
    reorg_to,
    snapshot,
)

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.fund import Quote, fund_calldata, quote_digest
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

_ERROR_ALREADY_USED = selector("EscrowAlreadyUsed()")


def fund_with_fund_py(rig: Rig, amount: int = ESCROW_AMOUNT) -> tuple[bytes, bytes]:
    """Approve, then fund one escrow with calldata made by ``fund.fund_calldata``. Returns (escrow id, calldata)."""
    chain = rig.chain
    payer = chain.keys["payer"]
    escrow = chain.addresses["JobEscrow"]
    chain.send_ok(
        payer,
        chain.addresses["ComputeToken"],
        selector("approve(address,uint256)") + address_word(escrow) + word(amount),
    )
    quote = Quote(
        escrow_id=random_id(),
        payer=payer.address,
        payee=chain.keys["payee"].address,
        amount=amount,
        expires_at=chain.head_time() + 3000,
        provider_ref=chain.registry_ref,
        provider_version=1,
        deployment_id=chain.deployment_id,
    )
    raw = chain.keys["quote_signer"].secret.sign_recoverable(quote_digest(chain.escrow, quote), hasher=None)
    data = fund_calldata(quote, raw[:64] + bytes([raw[64] + 27]))
    chain.send_ok(payer, escrow, data)
    assert chain.escrow_state(quote.escrow_id) == _STATE["FUNDED"]
    assert chain.balance_of(escrow) == chain.total_held()
    return quote.escrow_id, data


def _bound_via_fund_py(rig: Rig) -> tuple[bytes, bytes]:
    chain = rig.chain
    credit_payer(rig)
    conserved(rig)
    escrow_id, data = fund_with_fund_py(rig)
    assert chain.total_held() == ESCROW_AMOUNT
    conserved(rig)
    action, ref = bind_in_queue(rig, escrow_id)
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.BINDER), ref)
    assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    conserved(rig)
    return escrow_id, data


def _settle_across_reorg(rig: Rig, decision: Decision, final: str) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    escrow_id, _ = _bound_via_fund_py(rig)
    supply, payer_before = chain.total_supply(), chain.balance_of(payer)
    action, ref, relay = _settle(rig, escrow_id, decision)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    paid = ESCROW_AMOUNT if decision is Decision.PAY else 0
    assert chain.balance_of(payee) == paid and chain.total_held() == 0
    conserved(rig)

    reorg_to(rig, before, FINALITY_DEPTH + 1)  # the settle block is above finality and dropped
    assert chain.balance_of(payee) == 0 and chain.total_held() == ESCROW_AMOUNT and chain.total_supply() == supply
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    conserved(rig)
    assert index_fault(rig) is None
    assert rig.action_state(action.action_id) == ("PENDING", 1)

    assert rig.step(relay, ref) == "SUBMITTED"  # the same stored transaction again
    assert len(rig.relay_store().read_attempts(ref)) == 1 and rig.sent[-1] == rig.sent[-2]
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert relay.store.read_pending(ref) is None
    assert chain.escrow_state(escrow_id) == _STATE[final] and rig.escrow_state(escrow_id) == _STATE[final]
    assert chain.balance_of(payee) == paid and chain.total_held() == 0
    assert chain.balance_of(payer) == payer_before + (ESCROW_AMOUNT - paid)
    assert chain.total_supply() == supply and chain.nonce_of(relay.lane.signer) == 1
    conserved(rig)


def test_f1_fund_py_then_bind_then_settle_pay_across_a_reorg_conserves_and_pays_once(rig: Rig) -> None:
    _settle_across_reorg(rig, Decision.PAY, "PAID")


def test_f2_fund_py_then_bind_then_settle_refund_across_a_reorg_conserves_and_refunds_once(rig: Rig) -> None:
    _settle_across_reorg(rig, Decision.REFUND, "REFUNDED")


def test_f3_a_fund_py_block_orphaned_after_indexing_quarantines_the_token_stream_and_sends_nothing(rig: Rig) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    credit_payer(rig)
    supply, credit = chain.total_supply(), chain.balance_of(payer)
    conserved(rig)
    before = snapshot(rig)
    escrow_id, _ = fund_with_fund_py(rig)
    conserved(rig)
    rig.mine()
    assert index_fault(rig) is None  # the fund block is final and indexed (token Transfer, no Funded projection)
    escrow = chain.addresses["JobEscrow"]
    funded = rig.rows("SELECT count(*) FROM chain_events WHERE contract = :c", c=escrow)
    assert checkpoints(rig)[escrow][1] is None
    sent = len(rig.sent)

    reorg_to(rig, before, FINALITY_DEPTH + 2)  # the fund block is orphaned and the new chain is higher
    assert chain.escrow_state(escrow_id) == _STATE["NONE"]
    assert chain.balance_of(payer) == credit and chain.balance_of(payee) == 0 and chain.total_held() == 0
    assert chain.total_supply() == supply
    conserved(rig)
    assert index_fault(rig) == "FINALIZED_REORG"
    # The orphaned block carried the fund transfer: the ComputeToken stream is the one that stops. The JobEscrow stream has
    # no indexed event of the fund block (the Indexer projects Bound/Paid/Refunded, not Funded), so it is not quarantined.
    token = chain.addresses["ComputeToken"]
    assert checkpoints(rig)[token][1] == "FINALIZED_REORG" and checkpoints(rig)[escrow][1] is None
    assert index_fault(rig) == "STREAM_QUARANTINED"
    # nothing rolled back or rewritten, nothing sent by any lane, the chain still conserves
    assert rig.rows("SELECT count(*) FROM chain_events WHERE contract = :c", c=escrow) == funded
    assert len(rig.sent) == sent
    assert rig.rows("SELECT count(*) FROM chain_actions") == [(0,)]
    conserved(rig)


def test_f4_a_replayed_fund_py_calldata_after_settlement_is_refused_and_changes_nothing(rig: Rig) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    escrow_id, data = _bound_via_fund_py(rig)
    _action, ref, relay = _settle(rig, escrow_id, Decision.PAY)
    rig.run_to_close(relay, ref)
    assert chain.escrow_state(escrow_id) == _STATE["PAID"]
    conserved(rig)

    escrow = chain.addresses["JobEscrow"]
    state = (
        chain.balance_of(payer),
        chain.balance_of(payee),
        chain.balance_of(escrow),
        chain.total_held(),
        chain.total_supply(),
        chain.escrow_state(escrow_id),
    )
    # the payer even has the allowance again: the refusal is the contract's replay guard, not a missing allowance
    chain.send_ok(
        chain.keys["payer"],
        chain.addresses["ComputeToken"],
        selector("approve(address,uint256)") + address_word(escrow) + word(ESCROW_AMOUNT),
    )
    assert chain.reverts_with(escrow, data, payer) == _ERROR_ALREADY_USED
    assert chain.send(chain.keys["payer"], escrow, data)["status"] == "0x0"
    after = (
        chain.balance_of(payer),
        chain.balance_of(payee),
        chain.balance_of(escrow),
        chain.total_held(),
        chain.total_supply(),
        chain.escrow_state(escrow_id),
    )
    assert after == state
    conserved(rig)
