"""C-ACC (C05C), W60: does an orphaned finalized fund block quarantine each stream by itself? Tests T1 and T2 of
``docs/development/handoffs/phase3/TV3_FINALIZED_REORG_RECOVERY_DESIGN.md`` section 5. Test only.

It settles open item O6 of that design. W47 f3 ran the three streams in one sequential loop (ComputeToken, JobEscrow,
ResultAnchor) in which the first ``ChainIndexFault`` leaves the loop, so the JobEscrow stream was never run after the
ComputeToken stream faulted. Here every stream runs in its own ``try`` and the JobEscrow stream can run ALONE, so the
outcome per stream is observed, not inferred from the rig.

Same harness and disclosures as ``test_relay_indexer_reorg_native`` and ``test_fund_reorg_conservation_native``:

* one in-memory signer key per role lane, random per run, no custody code; the quote signer is a plain test key that holds
  ``QUOTE_SIGNER_ROLE``; the payer wallet is a random key; ``approve`` and the payer credit are raw calldata;
* ``FINALITY_DEPTH`` is a test value, PENDING_PARAMS stays pending;
* the reorg is ONE Anvil node rewinding its own chain with ``evm_snapshot`` / ``evm_revert`` plus new empty blocks. It is
  not a fork between nodes, not a competing block, not a consensus reorg; the dropped fund transaction is not re-included;
* the fault of T2 is raised by the test around one stream's run, it is not a fault of the Indexer.

Skipped with the shared NOT_RUN reason unless the disposable PostgreSQL variables and ``GPU_MARKETPLACE_ANVIL_BINARY`` are
set and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import asyncio

import pytest
from test_builders_anvil_native import _STATE
from test_fund_reorg_conservation_native import fund_with_fund_py
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures and helpers of the existing native test
    _ENABLED,
    FINALITY_DEPTH,
    NOT_RUN_REASON,
    RPC_POLICY,
    Rig,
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
    unit,
)
from test_relay_indexer_reorg_native import checkpoints, conserved, reorg_to, snapshot

from gpu_marketplace.chain_index.indexer import BoundedEscrowIndexer, ChainIndexFault
from gpu_marketplace.common.a_rpc_readonly import JsonRpcReadClient
from gpu_marketplace.repositories.chain_index import PostgresChainIndexStore
from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

REORG = "FINALIZED_REORG"
INJECTED = "INJECTED_FAULT"
_STREAMS = ("ComputeToken", "JobEscrow", "ResultAnchor")


def run_streams(rig: Rig, order: tuple[str, ...], inject: tuple[str, ...] = ()) -> dict[str, str | None]:
    """Run the real Indexer for the named streams only, in ``order``, each stream in its own ``try``.

    Returns the fault reason per stream (``None``: ran to the finalized height). A stream in ``inject`` gets a fault raised by
    the test instead of running; the next stream is run anyway.
    """
    index_store = PostgresChainIndexStore(unit(rig.engines["indexer"], INDEXER_IDENTITY))
    url = str(rig.chain.rpc._client.base_url)
    configs = {config.stream.contract: config for config in rig.configs()}
    outcome: dict[str, str | None] = {}

    async def cycle() -> None:
        async with JsonRpcReadClient(url, RPC_POLICY) as rpc:
            for name in order:
                try:
                    if name in inject:
                        raise RuntimeError("fault injected by the test")
                    indexer = BoundedEscrowIndexer(rpc, index_store, configs[rig.chain.addresses[name]])
                    for _ in range(50):
                        result = await indexer.run_once()
                        if result.checkpoint is not None and result.finalized_backlog_from is None:
                            break
                    else:
                        raise AssertionError("the Indexer did not reach the finalized height")
                    outcome[name] = None
                except ChainIndexFault as fault:
                    outcome[name] = fault.reason
                except RuntimeError:
                    outcome[name] = INJECTED

    asyncio.run(cycle())
    return outcome


class Orphaned:
    """State captured around one orphaned, already indexed fund block."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        chain = rig.chain
        self.escrow, self.token = chain.addresses["JobEscrow"], chain.addresses["ComputeToken"]
        self.anchor = chain.addresses["ResultAnchor"]
        credit_payer(rig)
        self.supply, self.credit = chain.total_supply(), chain.balance_of(chain.keys["payer"].address)
        conserved(rig)
        before = snapshot(rig)
        self.escrow_id, _ = fund_with_fund_py(rig)
        conserved(rig)
        rig.mine()
        # all three streams index the fund block: it is final and indexed before it is orphaned
        assert run_streams(rig, _STREAMS) == dict.fromkeys(_STREAMS)
        assert all(reason is None for _, reason in checkpoints(rig).values())
        self.funded_events = rig.rows("SELECT count(*) FROM chain_events WHERE contract = :c", c=self.escrow)[0][0]
        self.sent = len(rig.sent)
        self.rig_before = before

    def orphan(self) -> None:
        rig, chain = self.rig, self.rig.chain
        reorg_to(rig, self.rig_before, FINALITY_DEPTH + 2)  # the fund block is orphaned, the new chain is higher
        payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
        assert chain.escrow_state(self.escrow_id) == _STATE["NONE"]
        assert chain.balance_of(payer) == self.credit and chain.balance_of(payee) == 0 and chain.total_held() == 0
        assert chain.total_supply() == self.supply
        conserved(rig)

    def assert_nothing_moved(self) -> None:
        rig = self.rig
        # no row rolled back or rewritten, no action, nothing sent, the chain still conserves
        count = rig.rows("SELECT count(*) FROM chain_events WHERE contract = :c", c=self.escrow)[0][0]
        assert count == self.funded_events
        assert rig.rows("SELECT count(*) FROM chain_actions") == [(0,)]
        assert len(rig.sent) == self.sent
        conserved(rig)


def test_t0_the_jobescrow_stream_projects_the_funded_event_of_the_fund_block(rig: Rig) -> None:
    """O5: ``EscrowFunded`` is observed by the JobEscrow stream (state 1 in ``chain_escrows``) before the block is orphaned."""
    state = Orphaned(rig)
    assert state.funded_events >= 1
    assert rig.rows("SELECT state FROM chain_escrows WHERE escrow_id = :e", e=state.escrow_id) == [(1,)]


def test_t1_the_jobescrow_stream_run_alone_quarantines_an_orphaned_fund_block_by_itself(rig: Rig) -> None:
    state = Orphaned(rig)
    state.orphan()

    # the JobEscrow stream ALONE, in its own try, without any ComputeToken run before it
    assert run_streams(rig, ("JobEscrow",)) == {"JobEscrow": REORG}
    assert checkpoints(rig)[state.escrow][1] == REORG
    assert checkpoints(rig)[state.token][1] is None  # ComputeToken was not run: nothing quarantined it
    assert checkpoints(rig)[state.anchor][1] is None  # the unrelated stream was not run and is untouched
    state.assert_nothing_moved()

    # the ComputeToken stream, run afterwards on its own, quarantines by itself too
    assert run_streams(rig, ("ComputeToken",)) == {"ComputeToken": REORG}
    assert checkpoints(rig)[state.token][1] == REORG
    assert checkpoints(rig)[state.anchor][1] is None
    # a quarantine is sticky: a second run of the JobEscrow stream faults again without moving anything
    assert run_streams(rig, ("JobEscrow",)) == {"JobEscrow": "STREAM_QUARANTINED"}
    state.assert_nothing_moved()


def test_t1b_the_token_stream_run_alone_quarantines_and_leaves_the_jobescrow_stream_to_its_own_run(rig: Rig) -> None:
    state = Orphaned(rig)
    state.orphan()
    assert run_streams(rig, ("ComputeToken",)) == {"ComputeToken": REORG}
    assert checkpoints(rig)[state.token][1] == REORG
    assert checkpoints(rig)[state.escrow][1] is None  # not run yet: quarantine is per stream, not manifest-wide
    assert checkpoints(rig)[state.anchor][1] is None
    assert run_streams(rig, ("JobEscrow",)) == {"JobEscrow": REORG}
    state.assert_nothing_moved()


def test_t2_the_reversed_order_quarantines_both_streams_in_one_cycle(rig: Rig) -> None:
    state = Orphaned(rig)
    state.orphan()
    assert run_streams(rig, ("JobEscrow", "ComputeToken")) == {"JobEscrow": REORG, "ComputeToken": REORG}
    marks = checkpoints(rig)
    assert marks[state.escrow][1] == REORG and marks[state.token][1] == REORG and marks[state.anchor][1] is None
    state.assert_nothing_moved()


@pytest.mark.parametrize("first", ["ComputeToken", "JobEscrow"])
def test_t2_a_fault_in_one_stream_does_not_stop_the_next_stream_run(rig: Rig, first: str) -> None:
    state = Orphaned(rig)
    state.orphan()
    second = "JobEscrow" if first == "ComputeToken" else "ComputeToken"
    assert run_streams(rig, (first, second), inject=(first,)) == {first: INJECTED, second: REORG}
    marks = checkpoints(rig)
    assert marks[rig.chain.addresses[first]][1] is None  # the faulted run left it untouched
    assert marks[rig.chain.addresses[second]][1] == REORG
    assert marks[state.anchor][1] is None
    state.assert_nothing_moved()
