"""C-ACC (C05C), reorg: finality, unknown outcome, replay and conservation on the real relay + Indexer + Anvil stack.

Test only. It reuses the harness of ``test_relay_indexer_anvil_native`` by import (the disposable Anvil with the four exact
artifacts, the migrated disposable PostgreSQL, the real ``Relay`` over ``PostgresRelayStore``, the real
``BoundedEscrowIndexer`` over ``PostgresChainIndexStore``) and keeps every setup disclosure of that module's docstring:

* one in-memory signer key per role lane, random per run, ``coincurve`` type-2 signatures, no custody code;
* the finalized observation of the relay is read from Anvil at ``head - FINALITY_DEPTH`` (a test value, PENDING_PARAMS stays
  pending), the Indexer uses the same ``FINALITY_DEPTH``;
* the DB owner inserts the ``BIND`` and ``SETTLE`` action rows that the real builders made (no writer login exists yet), the
  ``SETTLE`` insert with ``trg_chain_actions_settle_backstop`` switched off for that one insert only;
* ``approve``/``fund``/``registerProvider`` and the payer credit are raw calldata, not under test.

What is added here, and played by the test:

* A reorg is made with Anvil ``evm_snapshot`` / ``evm_revert`` followed by new blocks (``evm_increaseTime`` + ``anvil_mine``).
  Anvil drops the reverted transactions; it does not re-gossip them. This is one Anvil node rewinding its own chain, not a
  fork between two nodes or a consensus reorg, and the new blocks are empty.
* The relay sees the chain only through ``Rig.observe`` at ``head - FINALITY_DEPTH``, as in the existing module.
* ``test_r2`` documents what the Indexer does when an already indexed block is orphaned: the stream is quarantined with
  ``FINALIZED_REORG`` and no row is rolled back, deleted or rewritten.

Skipped with the same NOT_RUN reason as the existing native test unless the disposable PostgreSQL variables and
``GPU_MARKETPLACE_ANVIL_BINARY`` are set and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from test_builders_anvil_native import _STATE, random_id
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures and helpers of the existing native test
    _ENABLED,
    ESCROW_AMOUNT,
    FINALITY_DEPTH,
    NOT_RUN_REASON,
    Rig,
    bind_in_queue,
    chain,
    claim_row,
    credit_payer,
    database,
    engines,
    logins,
    make_finisher,
    mint_events,
    owner,
    pending_of,
    rig,
    rolled_out,
    script,
    state_of,
    store,
    sweeper,
)

from gpu_marketplace.chain_index.indexer import ChainIndexFault
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

_Q = "SELECT block_number, quarantine_reason FROM indexer_checkpoints WHERE contract = :c"

# --- reorg helpers: all of them act on the Anvil node only ---------------------------------------------------------------


def snapshot(rig: Rig) -> str:
    return rig.chain.rpc("evm_snapshot")


def reorg_to(rig: Rig, snapshot_id: str, new_blocks: int) -> None:
    """Rewind the node to ``snapshot_id`` and mine ``new_blocks`` empty blocks with a later timestamp."""
    assert rig.chain.rpc("evm_revert", snapshot_id) is True
    rig.chain.rpc("evm_increaseTime", 7)
    rig.chain.rpc("anvil_mine", hex(new_blocks))


def index_fault(rig: Rig) -> str | None:
    """Run the real Indexer once over every stream; the fault reason it raised, or ``None``."""
    try:
        rig.index()
    except ChainIndexFault as fault:
        return fault.reason
    return None


def checkpoints(rig: Rig) -> dict[bytes, tuple[int, str | None]]:
    return {
        bytes(c): (n, r)
        for c, n, r in rig.rows(
            "SELECT contract, block_number, quarantine_reason FROM indexer_checkpoints ORDER BY contract"
        )
    }


def event_keys(rig: Rig) -> list[tuple[bytes, int]]:
    return [
        (bytes(h), i)
        for h, i in rig.rows("SELECT tx_hash, log_index FROM chain_events ORDER BY block_number, log_index")
    ]


def store_of(relay) -> object:
    return relay.store


def conserved(rig: Rig) -> None:
    """The payer, the payee and the escrow hold exactly the supply: no base unit appears or disappears."""
    chain = rig.chain
    parties = (chain.keys["payer"].address, chain.keys["payee"].address)
    assert sum(chain.balance_of(a) for a in parties) + chain.total_held() == chain.total_supply()


# --- (1) a reorg above the finality depth: nothing was indexed, nothing is quarantined ----------------------------------------


def test_r1_a_reorg_above_the_finality_depth_drops_the_block_before_the_indexer_sees_it(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    relay = rig.relay(rig.relay_store(), p.SignerRole.FAUCET_MINTER)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    assert chain.balance_of(chain.keys["payer"].address) == rig.rows("SELECT amount FROM faucet_claims")[0][0]
    assert index_fault(rig) is None and mint_events(rig) == []  # head only: not final, not indexed
    setup_events = event_keys(rig)  # events of the setup transactions (role grants, provider), final and indexed
    first_hash = rig.relay_store().read_attempts(ref)[0].tx_hash

    reorg_to(rig, before, FINALITY_DEPTH + 1)  # the block with the mint is gone; the chain is final past its height
    assert chain.balance_of(chain.keys["payer"].address) == 0 and chain.nonce_of(relay.lane.signer) == 0
    assert index_fault(rig) is None
    assert mint_events(rig) == [] and event_keys(rig) == setup_events
    assert all(reason is None for _, reason in checkpoints(rig).values()) and len(checkpoints(rig)) == 3
    assert rig.rows("SELECT count(*) FROM chain_blocks WHERE contract = :c", c=chain.addresses["ComputeToken"]) != [
        (0,)
    ]
    assert rig.action_state(claim_id) == ("PENDING", 1)
    unchanged = claim_row(database, claim_id)
    assert sweeper(rig).run_cycle().minted == 0 and claim_row(database, claim_id) == unchanged

    # the relay reads back: the nonce is free again, so it re-sends the SAME stored signed transaction, no new attempt
    sent_before = len(rig.sent)
    assert rig.step(relay, ref) == "SUBMITTED"
    assert len(rig.sent) == sent_before + 1 and rig.sent[-1] == rig.sent[0]
    attempts = rig.relay_store().read_attempts(ref)
    assert len(attempts) == 1 and attempts[0].tx_hash == first_hash
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None
    assert len(mint_events(rig)) == 1
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1
    assert chain.balance_of(chain.keys["payer"].address) == chain.total_supply() > 0
    assert chain.nonce_of(relay.lane.signer) == 1  # one nonce, one effect
    assert store_of(relay).read_pending(ref) is None  # closed: nothing is left to close or send a second time
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    assert sweeper(rig).run_cycle().minted == 0


# --- (2) a reorg below an indexed, finalized block --------------------------------------------------------------------------


def test_r2_a_reorg_of_an_indexed_block_quarantines_the_stream_and_closes_nothing(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    store = rig.relay_store()
    relay = rig.relay(store, p.SignerRole.FAUCET_MINTER)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    rig.mine()
    assert index_fault(rig) is None  # the mint block is final and indexed
    (indexed,) = mint_events(rig)
    token = chain.addresses["ComputeToken"]
    (height, reason) = checkpoints(rig)[token]
    assert reason is None and height >= int(chain.rpc("eth_blockNumber"), 16) - FINALITY_DEPTH - 1

    reorg_to(
        rig, before, FINALITY_DEPTH + 2
    )  # the indexed block is orphaned; the new chain is higher than the checkpoint
    assert chain.balance_of(chain.keys["payer"].address) == 0
    assert index_fault(rig) == "FINALIZED_REORG"
    assert checkpoints(rig)[token][1] == "FINALIZED_REORG"
    assert index_fault(rig) == "STREAM_QUARANTINED"  # a replay does not clear or move it
    assert checkpoints(rig)[token][1] == "FINALIZED_REORG"
    # The Indexer does not roll back: the orphaned rows stay as they were written (the stream is stopped, not repaired).
    assert [tuple(bytes(v) for v in e) for e in mint_events(rig)] == [tuple(bytes(v) for v in indexed)]

    # The action was never recorded or closed; with the stream stopped it must not close on the orphaned row.
    assert rig.action_state(claim_id) == ("PENDING", 1)
    before_claim = claim_row(database, claim_id)
    assert sweeper(rig).run_cycle().minted == 0 and claim_row(database, claim_id) == before_claim
    # The relay refuses to send while the stream of the contract is quarantined: no new transaction, nothing minted.
    assert rig.step(relay, ref) == "REFUSED"
    assert len(rig.sent) == 1 and len(store.read_attempts(ref)) == 1  # only the original send, one attempt
    assert chain.nonce_of(relay.lane.signer) == 0 and chain.balance_of(chain.keys["payer"].address) == 0
    rig.mine()
    assert rig.step(relay, ref) == "REFUSED" and len(rig.sent) == 1
    assert rig.action_state(claim_id) == ("PENDING", 1)
    assert sweeper(rig).run_cycle().minted == 0 and claim_row(database, claim_id) == before_claim
    assert chain.total_supply() == 0


# --- (3) unknown outcome, then readback and resume ---------------------------------------------------------------------------


def test_r3_a_send_that_never_reached_the_node_is_resumed_with_the_same_transaction(rig: Rig) -> None:
    chain = rig.chain
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    store = rig.relay_store()

    def never_arrived(raw: bytes) -> bytes:
        raise OSError("connection refused")  # the node got nothing

    lost = rig.relay(store, p.SignerRole.FAUCET_MINTER, send=never_arrived)
    assert rig.step(lost, ref) == "SEND_UNKNOWN"
    signer = lost.lane.signer
    assert rig.sent == [] and chain.nonce_of(signer) == 0
    (attempt,) = store.read_attempts(ref)
    # readback: the node shows nonce 0 and no receipt, so a restarted relay sends the stored bytes, not a new transaction
    restarted_store = rig.relay_store()
    restarted = rig.relay(restarted_store, p.SignerRole.FAUCET_MINTER)
    assert rig.step(restarted, ref) == "SUBMITTED"
    assert len(rig.sent) == 1 and len(restarted_store.read_attempts(ref)) == 1
    assert restarted_store.read_attempts(ref)[0].tx_hash == attempt.tx_hash
    assert chain.nonce_of(signer) == 1 and len({bytes(raw) for raw in rig.sent}) == 1
    rig.mine()
    assert rig.step(restarted, ref) is p.RecordResult.RECORDED
    rig.index()
    assert rig.step(restarted, ref) is p.CloseResult.CLOSED
    assert restarted_store.read_pending(ref) is None  # closed: no second close is possible
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2) and len(mint_events(rig)) == 1
    assert chain.nonce_of(signer) == 1 and chain.balance_of(chain.keys["payer"].address) == chain.total_supply()
    assert sweeper(rig).run_cycle().minted == 1 and sweeper(rig).run_cycle().minted == 0


def test_r4_a_lost_answer_for_a_transaction_that_a_reorg_then_drops_is_resumed_once(rig: Rig) -> None:
    chain = rig.chain
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    store = rig.relay_store()

    def lost_answer(raw: bytes) -> bytes:
        rig.send(raw)
        raise OSError("connection reset")  # mined by the node, never heard by the caller

    lost = rig.relay(store, p.SignerRole.FAUCET_MINTER, send=lost_answer)
    before = snapshot(rig)
    assert rig.step(lost, ref) == "SEND_UNKNOWN"
    signer = lost.lane.signer
    assert chain.nonce_of(signer) == 1  # it was mined after all
    reorg_to(rig, before, FINALITY_DEPTH + 1)  # ... and then dropped by a reorg
    assert chain.nonce_of(signer) == 0 and chain.balance_of(chain.keys["payer"].address) == 0
    assert len(rig.sent) == 1

    restarted_store = rig.relay_store()
    restarted = rig.relay(restarted_store, p.SignerRole.FAUCET_MINTER)
    assert rig.step(restarted, ref) == "SUBMITTED"  # readback found nothing: resume with the stored transaction
    assert len(rig.sent) == 2 and rig.sent[0] == rig.sent[1]
    assert len(restarted_store.read_attempts(ref)) == 1
    rig.mine()
    assert rig.step(restarted, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None
    assert rig.step(restarted, ref) is p.CloseResult.CLOSED
    assert restarted_store.read_pending(ref) is None
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    assert chain.nonce_of(signer) == 1 and len(mint_events(rig)) == 1
    assert chain.balance_of(chain.keys["payer"].address) == chain.total_supply()
    assert sweeper(rig).run_cycle().minted == 1 and sweeper(rig).run_cycle().minted == 0


# --- (4) replay of the same logs after a restart -------------------------------------------------------------------------


def test_r5_replayed_logs_after_restarts_and_a_tail_reorg_keep_the_event_key_unique(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    relay = rig.relay(rig.relay_store(), p.SignerRole.FAUCET_MINTER)
    assert rig.step(relay, ref) == "SUBMITTED"
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None
    first_events = event_keys(rig)
    first_checkpoints = checkpoints(rig)
    assert len(mint_events(rig)) == 1 and len(first_events) >= 1

    # three restarts: every ``index`` builds a new store and a new Indexer, which re-reads the same finalized range
    for _ in range(3):
        assert index_fault(rig) is None
    assert event_keys(rig) == first_events and checkpoints(rig) == first_checkpoints

    # a reorg that drops only blocks above the finality depth leaves every indexed row and the stream alone: the
    # snapshot head is the finalized height after FINALITY_DEPTH more blocks, so only the two newer blocks are replaced
    tail = snapshot(rig)
    rig.mine(FINALITY_DEPTH)
    assert index_fault(rig) is None
    moved = checkpoints(rig)
    reorg_to(rig, tail, 6)  # the two blocks are replaced by six others; every indexed block is untouched
    assert index_fault(rig) is None
    assert all(reason is None for _, reason in checkpoints(rig).values())
    assert event_keys(rig) == first_events
    assert all(checkpoints(rig)[c][0] >= moved[c][0] for c in moved)

    # the key (chain_id, tx_hash, log_index) is a primary key and nothing duplicated it
    assert rig.rows(
        "SELECT array_agg(a.attname::text ORDER BY k.ord) FROM pg_constraint c CROSS JOIN LATERAL"
        " unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) JOIN pg_attribute a ON a.attrelid = c.conrelid"
        " AND a.attnum = k.attnum WHERE c.conrelid = 'public.chain_events'::regclass AND c.contype = 'p'"
    ) == [(["chain_id", "tx_hash", "log_index"],)]
    assert rig.rows("SELECT count(*) = count(DISTINCT (chain_id, tx_hash, log_index)) FROM chain_events") == [(True,)]
    with pytest.raises(IntegrityError), database.begin() as c:  # the DB itself refuses a second copy (owner connection)
        c.exec_driver_sql("INSERT INTO chain_events SELECT * FROM chain_events")
    assert event_keys(rig) == first_events

    # no duplicate effect: one close, one claim finish, one mint
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1
    done = claim_row(database, claim_id)
    for _ in range(2):
        assert index_fault(rig) is None
        assert relay.store.read_pending(ref) is None
        assert sweeper(rig).run_cycle().minted == 0
    assert claim_row(database, claim_id) == done and state_of(database, claim_id)[0] == "MINTED"
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    assert chain.balance_of(chain.keys["payer"].address) == chain.total_supply()


# --- (5) conservation across a reorg of a settle -----------------------------------------------------------------------------


def _bound_escrow(rig: Rig):
    """Credit the payer, fund and BIND one escrow to a closed action. Returns (escrow id, binder relay)."""
    chain = rig.chain
    credit_payer(rig)
    escrow_id, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    action, ref = bind_in_queue(rig, escrow_id)
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.BINDER), ref)
    assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    return escrow_id


def _settle(rig: Rig, escrow_id: bytes, decision: Decision):
    action = settle_action(rig.chain.escrow, escrow_id, decision, random_id(), uuid4())
    assert rig.enqueue_as_owner(action) is not None
    ref = pending_of(rig.relay_store(), p.ActionKind.SETTLE, action.action_id).action_ref
    return action, ref, rig.relay(rig.relay_store(), p.SignerRole.SETTLEMENT)


def test_r6_a_reorg_of_a_settle_above_the_finality_depth_conserves_the_supply_and_pays_once(rig: Rig) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    escrow_id = _bound_escrow(rig)
    supply = chain.total_supply()
    conserved(rig)
    action, ref, relay = _settle(rig, escrow_id, Decision.PAY)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    assert chain.balance_of(payee) == ESCROW_AMOUNT and chain.total_held() == 0
    conserved(rig)

    reorg_to(rig, before, FINALITY_DEPTH + 1)  # the settle block is dropped
    assert chain.balance_of(payee) == 0 and chain.total_held() == ESCROW_AMOUNT
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    assert chain.total_supply() == supply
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
    assert chain.balance_of(payee) == ESCROW_AMOUNT and chain.total_held() == 0
    assert chain.balance_of(payer) == chain.total_supply() - ESCROW_AMOUNT
    assert chain.total_supply() == supply and chain.escrow_state(escrow_id) == _STATE["PAID"]
    assert rig.escrow_state(escrow_id) == _STATE["PAID"]
    assert chain.nonce_of(relay.lane.signer) == 1
    conserved(rig)


def test_r7_a_reorg_of_an_indexed_settle_quarantines_the_stream_and_the_chain_still_conserves(rig: Rig) -> None:
    chain = rig.chain
    payee = chain.keys["payee"].address
    escrow_id = _bound_escrow(rig)
    supply = chain.total_supply()
    action, ref, relay = _settle(rig, escrow_id, Decision.PAY)
    before = snapshot(rig)
    assert rig.step(relay, ref) == "SUBMITTED"
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    assert index_fault(rig) is None  # the settle block is final and indexed
    assert rig.escrow_state(escrow_id) == _STATE["PAID"]  # the Indexer's projection

    reorg_to(rig, before, FINALITY_DEPTH + 2)
    assert chain.balance_of(payee) == 0 and chain.total_held() == ESCROW_AMOUNT and chain.total_supply() == supply
    conserved(rig)
    assert index_fault(rig) == "FINALIZED_REORG"
    assert any(reason == "FINALIZED_REORG" for _, reason in checkpoints(rig).values())
    assert chain.balance_of(payee) == 0 and chain.total_held() == ESCROW_AMOUNT
    # the stream is stopped, the action is not closed on the orphaned event and nothing is paid twice
    assert rig.action_state(action.action_id)[0] == "PENDING"
    result = rig.step(relay, ref)
    assert result == "WAIT"  # no close, no re-send of a settle that the chain no longer shows
    # Characterised, not endorsed: the stopped stream is not repaired, so the DB projection still says PAID while the
    # chain says BOUND. It is the quarantine that protects the system, an operator has to resolve it.
    assert rig.escrow_state(escrow_id) == _STATE["PAID"] and chain.escrow_state(escrow_id) == _STATE["BOUND"]
    assert rig.action_state(action.action_id) == ("PENDING", 1) and len(rig.sent) == 2
    assert chain.balance_of(payee) in (0, ESCROW_AMOUNT) and chain.total_supply() == supply
    conserved(rig)
