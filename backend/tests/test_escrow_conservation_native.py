"""C-ESCROW (C02C/C04B), integrated: ``fund`` by the payer, BIND, SETTLE and ``reclaimExpired`` on PostgreSQL 16 and Anvil.

Test only. It reuses the rig of ``test_relay_indexer_anvil_native`` (the real ``Relay`` over ``PostgresRelayStore``, the real
``BoundedEscrowIndexer`` over ``PostgresChainIndexStore`` and ``JsonRpcReadClient``, the transaction validator and a
manifest binding of the role lanes, the disposable migrated PostgreSQL and an Anvil with the exact artifacts of
``contracts/out``). What each step is, and who plays it:

* ``fund``: sent by the PAYER key of the run as a type-2 transaction whose calldata is the output of
  ``chain_relay.fund.fund_calldata``. The quote signature is made by a random TEST key that holds ``QUOTE_SIGNER_ROLE``
  (granted by the impersonated governance account in the harness) over ``fund.quote_digest``. No B-ADMIT writer, no API
  quote and no wallet are involved: this test plays the quote consumer and the payer wallet. The approve is raw calldata.
* BIND and SETTLE: the real builders ``bind_action`` and ``settle_action`` make the action and the REAL Relay sends it from
  the BINDER and SETTLEMENT lanes. The ``chain_actions`` rows are inserted by the DB owner, because no login is granted to
  insert them and the real writers need whole job and intent fixtures; for the SETTLE insert only,
  ``trg_chain_actions_settle_backstop`` is switched off for the one insert and switched on again in the same transaction
  (``Rig.enqueue_as_owner``). Every other guard of the table stays in force. These rows are intent, not chain evidence.
* ``reclaimExpired`` and ``pauseFunding``/``resumeFunding``: raw calldata from the payer, the pauser key and the impersonated
  governance account. There is no builder or writer for them.
* Chain rows: written only by the real Indexer. The test reads ``chain_escrows`` and ``chain_events``, never writes them.
* Time: ``evm_increaseTime`` moves the Anvil clock past a quote's ``expiresAt``. Every amount, time and finality depth is a
  test value (PENDING_PARAMS stays pending).

The conservation claim is exactly what is asserted: the total the payer deposited with ``fund`` equals what the payee was
paid plus what the payer got back plus what is still held, the amount held on the chain (``totalHeld`` and the token
balance of the escrow) equals what the Indexer projected as FUNDED or BOUND, and each step's ``totalHeld`` is the expected
value. It is NOT a proof across the API, the Manager and a real writer.

Skipped with the shared NOT_RUN reason of ``test_relay_indexer_anvil_native`` unless the disposable PostgreSQL variables
and ``GPU_MARKETPLACE_ANVIL_BINARY`` are set and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

from uuid import uuid4

import pytest
from faucet.test_faucet_anvil_native import LIMITS, make_finisher, store  # noqa: F401 - fixtures
from test_builders_anvil_native import _STATE, Chain, random_id, selector
from test_chain_relay_postgres import engines  # noqa: F401 - fixtures
from test_fund_anvil_native import approve, quote_of, refuse, signature_of
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures
    _ENABLED,
    ESCROW_AMOUNT,
    NOT_RUN_REASON,
    Rig,
    bind_in_queue,
    chain,
    credit_payer,
    database,
    pending_of,
    rig,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.fund import Quote, fund_calldata
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

SHORT_TTL = 120  # seconds, a test value: the quote of a deposit that is left to expire


class Book:
    """What the test knows independently of the chain: the payer's credit and every deposit it made with ``fund``."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.initial = rig.chain.balance_of(rig.chain.keys["payer"].address)
        self.payee_initial = rig.chain.balance_of(rig.chain.keys["payee"].address)
        self.deposited = 0
        self.quotes: dict[bytes, Quote] = {}
        self.receipts: dict[bytes, dict] = {}

    def fund(self, amount: int, ttl: int = 3000) -> Quote:
        """The payer sends the builder's calldata. The signature is a TEST signer key's over the builder's digest."""
        chain = self.rig.chain
        approve(chain, amount)
        quote = quote_of(chain, amount=amount, expires_at=chain.head_time() + ttl)
        data = fund_calldata(quote, signature_of(chain.keys["quote_signer"], chain, quote))
        self.receipts[quote.escrow_id] = chain.send_ok(chain.keys["payer"], chain.addresses["JobEscrow"], data)
        self.quotes[quote.escrow_id] = quote
        self.deposited += amount
        assert chain.escrow_state(quote.escrow_id) == _STATE["FUNDED"]
        return quote

    def held_expected(self, *amounts: int) -> None:
        """``totalHeld`` and the token balance of the escrow equal ``sum(amounts)``; the payer's balance follows."""
        chain = self.rig.chain
        assert chain.total_held() == sum(amounts)
        assert chain.balance_of(chain.addresses["JobEscrow"]) == sum(amounts)

    def indexed(self, escrow_id: bytes) -> tuple:
        rows = self.rig.rows(
            "SELECT state, amount, payer, payee, funding_tx_hash, funding_log_index, binding_tx_hash, binding_log_index,"
            " terminal_tx_hash, terminal_log_index FROM chain_escrows WHERE escrow_id = :e",
            e=escrow_id,
        )
        assert len(rows) == 1
        row = rows[0]
        return (
            row[0],
            int(row[1]),
            *(None if v is None else bytes(v) if isinstance(v, memoryview) else v for v in row[2:]),
        )

    def index(self) -> None:
        self.rig.mine()
        self.rig.index()

    def conserved(self, held: int) -> None:
        """Deposited = paid + refunded + held, with ``paid`` and ``refunded`` read from the Indexer's projection."""
        rig, chain = self.rig, self.rig.chain
        by_state = {
            state: sum(int(a) for s, a in rig.rows("SELECT state, amount FROM chain_escrows") if s == state)
            for state in (_STATE["FUNDED"], _STATE["BOUND"], _STATE["PAID"], _STATE["REFUNDED"])
        }
        paid, refunded = by_state[_STATE["PAID"]], by_state[_STATE["REFUNDED"]]
        indexed_held = by_state[_STATE["FUNDED"]] + by_state[_STATE["BOUND"]]
        assert self.deposited == paid + refunded + indexed_held
        assert indexed_held == held == chain.total_held() == chain.balance_of(chain.addresses["JobEscrow"])
        assert chain.balance_of(chain.keys["payee"].address) - self.payee_initial == paid
        assert chain.balance_of(chain.keys["payer"].address) == self.initial - self.deposited + refunded
        assert chain.total_supply() == self.initial + self.payee_initial  # fund, settle and reclaim never mint or burn


def settle_through_relay(rig: Rig, escrow_id: bytes, decision: Decision) -> p.NewAction:
    action = settle_action(rig.chain.escrow, escrow_id, decision, random_id(), uuid4())
    assert rig.enqueue_as_owner(action) is not None  # DB owner, settle backstop off for this one insert
    ref = pending_of(rig.relay_store(), p.ActionKind.SETTLE, action.action_id).action_ref
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.SETTLEMENT), ref)
    assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
    assert rig.digest_at(rig.chain.addresses["JobEscrow"], action.action_id) == action.expected_digest
    return action


def bind_through_relay(rig: Rig, escrow_id: bytes) -> p.NewAction:
    action, ref = bind_in_queue(rig, escrow_id)
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.BINDER), ref)
    assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
    return action


def reclaim(chain: Chain, escrow_id: bytes) -> bytes:
    return selector("reclaimExpired(bytes32)") + escrow_id


def test_a_fund_bind_settle_pay_and_refund_conserve_the_deposits(rig: Rig) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"], chain.keys["payee"]
    credit_payer(rig)
    book = Book(rig)
    amount_pay, amount_refund = ESCROW_AMOUNT, ESCROW_AMOUNT // 2
    assert amount_pay != amount_refund and book.initial == LIMITS.amount

    to_pay = book.fund(amount_pay)
    book.held_expected(amount_pay)
    to_refund = book.fund(amount_refund)
    book.held_expected(amount_pay, amount_refund)
    assert chain.balance_of(payer.address) == book.initial - amount_pay - amount_refund
    book.index()
    for quote, receipt in ((to_pay, book.receipts[to_pay.escrow_id]), (to_refund, book.receipts[to_refund.escrow_id])):
        state, amount, indexed_payer, indexed_payee, tx_hash, log_index, bound_tx, bound_log, end_tx, end_log = (
            book.indexed(quote.escrow_id)
        )
        assert (state, amount) == (_STATE["FUNDED"], quote.amount)
        assert (indexed_payer, indexed_payee) == (quote.payer, quote.payee)
        funded = [e for e in receipt["logs"] if bytes.fromhex(e["topics"][1][2:]) == quote.escrow_id]
        assert (tx_hash, log_index) == (bytes.fromhex(receipt["transactionHash"][2:]), int(funded[0]["logIndex"], 16))
        assert (bound_tx, bound_log, end_tx, end_log) == (None, None, None, None)
    book.conserved(amount_pay + amount_refund)

    for quote in (to_pay, to_refund):
        action = bind_through_relay(rig, quote.escrow_id)
        assert chain.escrow_state(quote.escrow_id) == _STATE["BOUND"]
        assert rig.escrow_state(quote.escrow_id) == _STATE["BOUND"]
        assert rig.rows(
            "SELECT action_id, action_digest FROM chain_events WHERE action_id = :a", a=action.action_id
        ) == [(action.action_id, action.expected_digest)]
    book.held_expected(amount_pay, amount_refund)  # BIND moves no token
    assert chain.balance_of(payee.address) == book.payee_initial
    book.conserved(amount_pay + amount_refund)

    settle_through_relay(rig, to_pay.escrow_id, Decision.PAY)
    book.held_expected(amount_refund)
    assert chain.balance_of(payee.address) == book.payee_initial + amount_pay
    assert chain.escrow_state(to_pay.escrow_id) == _STATE["PAID"] == rig.escrow_state(to_pay.escrow_id)
    book.conserved(amount_refund)

    settle_through_relay(rig, to_refund.escrow_id, Decision.REFUND)
    book.held_expected()
    assert chain.escrow_state(to_refund.escrow_id) == _STATE["REFUNDED"] == rig.escrow_state(to_refund.escrow_id)
    assert chain.balance_of(payer.address) == book.initial - amount_pay
    assert chain.balance_of(payee.address) == book.payee_initial + amount_pay
    book.conserved(0)
    assert book.deposited == amount_pay + amount_refund  # = paid (amount_pay) + refunded (amount_refund)

    # Each escrow has exactly one funding, one binding and one terminal event in the Indexer's rows, none twice.
    for quote, final in ((to_pay, _STATE["PAID"]), (to_refund, _STATE["REFUNDED"])):
        state, _, _, _, _, _, bound_tx, bound_log, end_tx, end_log = book.indexed(quote.escrow_id)
        assert state == final and None not in (bound_tx, bound_log, end_tx, end_log)
        assert rig.rows("SELECT count(*) FROM chain_events WHERE topics[2] = :e", e=quote.escrow_id) == [(3,)]
    # A second SETTLE of a terminal escrow is refused by the contract and moves nothing.
    again = settle_action(chain.escrow, to_pay.escrow_id, Decision.REFUND, random_id(), uuid4())
    chain.refused(chain.keys["settlement"], again, "WrongEscrowState")
    book.held_expected()
    book.conserved(0)


def test_b_an_unbound_deposit_is_reclaimed_by_the_payer_after_expiry(rig: Rig) -> None:
    chain = rig.chain
    payer = chain.keys["payer"]
    credit_payer(rig)
    book = Book(rig)
    kept = book.fund(ESCROW_AMOUNT)  # a second, bound and paid escrow keeps the books honest next to the reclaim
    lapsing = book.fund(ESCROW_AMOUNT // 2, ttl=SHORT_TTL)
    book.held_expected(ESCROW_AMOUNT, ESCROW_AMOUNT // 2)
    escrow = chain.addresses["JobEscrow"]

    # not yet expired: the payer cannot reclaim early, and nobody else can ever reclaim
    assert chain.reverts_with(escrow, reclaim(chain, lapsing.escrow_id), payer.address)[:4] == selector(
        "NotYetExpired()"
    )
    assert chain.reverts_with(escrow, reclaim(chain, lapsing.escrow_id), chain.keys["stranger"].address)[
        :4
    ] == selector("PayerMismatch()")
    book.held_expected(ESCROW_AMOUNT, ESCROW_AMOUNT // 2)

    chain.rpc("evm_increaseTime", SHORT_TTL + 5)
    chain.rpc("evm_mine")
    # expired: BIND is refused (the quote expiry applies to bind), the deposit is still held
    late_bind = bind_in_queue(rig, lapsing.escrow_id)[0]
    chain.refused(chain.keys["binder"], late_bind, "QuoteExpired")
    book.held_expected(ESCROW_AMOUNT, ESCROW_AMOUNT // 2)

    assert chain.reverts_with(escrow, reclaim(chain, lapsing.escrow_id), chain.keys["stranger"].address)[
        :4
    ] == selector("PayerMismatch()")
    receipt = chain.send_ok(payer, escrow, reclaim(chain, lapsing.escrow_id))
    book.held_expected(ESCROW_AMOUNT)
    assert chain.escrow_state(lapsing.escrow_id) == _STATE["REFUNDED"]
    assert chain.balance_of(payer.address) == book.initial - ESCROW_AMOUNT  # only the kept deposit is still out
    # a second reclaim is refused and moves nothing
    assert chain.reverts_with(escrow, reclaim(chain, lapsing.escrow_id), payer.address)[:4] == selector(
        "WrongEscrowState()"
    )
    assert chain.send(payer, escrow, reclaim(chain, lapsing.escrow_id))["status"] == "0x0"
    book.held_expected(ESCROW_AMOUNT)

    book.index()
    state, amount, _, _, _, _, bound_tx, bound_log, end_tx, end_log = book.indexed(lapsing.escrow_id)
    assert (state, amount) == (_STATE["REFUNDED"], ESCROW_AMOUNT // 2)
    assert bound_tx is None and bound_log is None  # never bound
    logs = [e for e in receipt["logs"] if bytes.fromhex(e["topics"][1][2:]) == lapsing.escrow_id]
    assert (end_tx, end_log) == (bytes.fromhex(receipt["transactionHash"][2:]), int(logs[0]["logIndex"], 16))
    book.conserved(ESCROW_AMOUNT)

    # the other deposit still binds and pays after the clock moved: the expiry belonged to the quote of its own escrow only
    # (its ttl is longer, so it must not have expired)
    assert chain.head_time() < kept.expires_at
    bind_through_relay(rig, kept.escrow_id)
    settle_through_relay(rig, kept.escrow_id, Decision.PAY)
    book.held_expected()
    book.conserved(0)
    assert chain.balance_of(payer.address) == book.initial - ESCROW_AMOUNT
    assert book.deposited == ESCROW_AMOUNT + ESCROW_AMOUNT // 2  # paid ESCROW_AMOUNT + refunded ESCROW_AMOUNT // 2


def test_c_pause_blocks_a_new_fund_and_a_bind_but_not_a_settle_or_a_reclaim(rig: Rig) -> None:
    chain = rig.chain
    payer, escrow = chain.keys["payer"], chain.addresses["JobEscrow"]
    credit_payer(rig)
    book = Book(rig)
    bound = book.fund(ESCROW_AMOUNT)
    lapsing = book.fund(ESCROW_AMOUNT // 2, ttl=SHORT_TTL)
    unbound = book.fund(ESCROW_AMOUNT // 4)
    bind_through_relay(rig, bound.escrow_id)
    book.held_expected(ESCROW_AMOUNT, ESCROW_AMOUNT // 2, ESCROW_AMOUNT // 4)

    chain.send_ok(chain.keys["pauser"], escrow, selector("pauseFunding()"))
    assert chain.funding_paused()
    # a new fund is refused by the contract and moves nothing (the builder itself has no pause policy)
    approve(chain, ESCROW_AMOUNT)
    blocked = quote_of(chain)
    refuse(
        chain,
        fund_calldata(blocked, signature_of(chain.keys["quote_signer"], chain, blocked)),
        "FundingIsPaused",
        escrow_id=blocked.escrow_id,
    )
    book.held_expected(ESCROW_AMOUNT, ESCROW_AMOUNT // 2, ESCROW_AMOUNT // 4)
    # a new BIND is refused while paused as well: a funded, unbound deposit waits
    stuck, stuck_ref = bind_in_queue(rig, unbound.escrow_id)
    # dry run only: a mined revert from the binder key would move the lane nonce behind the relay's back
    assert chain.reverts_with(escrow, stuck.calldata, chain.keys["binder"].address) == selector("FundingIsPaused()")
    assert chain.escrow_state(unbound.escrow_id) == _STATE["FUNDED"]

    # SETTLE of the already bound escrow is open while paused: it pays out and totalHeld falls
    settle_through_relay(rig, bound.escrow_id, Decision.PAY)
    book.held_expected(ESCROW_AMOUNT // 2, ESCROW_AMOUNT // 4)
    assert chain.funding_paused()
    # reclaimExpired of an expired unbound deposit is open while paused
    chain.rpc("evm_increaseTime", SHORT_TTL + 5)
    chain.rpc("evm_mine")
    chain.send_ok(payer, escrow, reclaim(chain, lapsing.escrow_id))
    book.held_expected(ESCROW_AMOUNT // 4)
    assert chain.escrow_state(lapsing.escrow_id) == _STATE["REFUNDED"]
    book.index()
    book.conserved(ESCROW_AMOUNT // 4)

    # governance resumes funding: the unbound deposit binds and a new fund is accepted again
    chain.governed("JobEscrow", selector("resumeFunding()"))
    assert not chain.funding_paused()
    # the BIND that was refused while paused is still the one queued for this escrow (its action id was not consumed)
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.BINDER), stuck_ref)
    assert rig.action_state(stuck.action_id) == ("SUCCEEDED", 2)
    settle_through_relay(rig, unbound.escrow_id, Decision.REFUND)
    book.held_expected()
    again = book.fund(ESCROW_AMOUNT // 8)
    book.held_expected(ESCROW_AMOUNT // 8)
    bind_through_relay(rig, again.escrow_id)
    settle_through_relay(rig, again.escrow_id, Decision.PAY)
    book.held_expected()
    book.index()
    book.conserved(0)
    assert book.deposited == ESCROW_AMOUNT + ESCROW_AMOUNT // 2 + ESCROW_AMOUNT // 4 + ESCROW_AMOUNT // 8
    # paid ESCROW_AMOUNT + ESCROW_AMOUNT // 8; refunded ESCROW_AMOUNT // 2 (reclaim) + ESCROW_AMOUNT // 4 (REFUND)
    assert chain.balance_of(chain.keys["payee"].address) == book.payee_initial + ESCROW_AMOUNT + ESCROW_AMOUNT // 8
