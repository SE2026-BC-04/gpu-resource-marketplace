"""``decode_get_escrow`` against the real ``JobEscrow`` on Anvil and the rows the real Indexer wrote on PostgreSQL 16.

Test only, on the rig of ``test_relay_indexer_anvil_native``. It covers the decoder and the field comparison of the
report for NONE, FUNDED, BOUND, PAID and REFUNDED. It builds no report over a validated manifest and rewinds no block, so
it is not the T3 finalized-reorg drill. Skipped with the shared NOT_RUN reason without the disposable PostgreSQL,
Anvil and ``forge build`` outputs.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import pytest
from faucet.test_faucet_anvil_native import LIMITS, make_finisher, store  # noqa: F401 - fixtures
from gpu_marketplace.chain_index.recovery_report import EscrowValue, decode_get_escrow
from gpu_marketplace.settlement.policy import Decision
from test_builders_anvil_native import selector
from test_chain_relay_postgres import engines  # noqa: F401 - fixtures
from test_escrow_conservation_native import (
    Book,
    bind_through_relay,
    reclaim,
    settle_through_relay,
)
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures
    _ENABLED,
    NOT_RUN_REASON,
    Rig,
    chain,
    credit_payer,
    database,
    rig,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)


def _from_chain(rig: Rig, escrow_id: bytes) -> EscrowValue:
    data = selector("getEscrow(bytes32)") + escrow_id
    value = decode_get_escrow(rig.chain.call(rig.chain.addresses["JobEscrow"], data))
    assert value is not None
    return value


def _from_projection(rig: Rig, escrow_id: bytes) -> EscrowValue:
    (row,) = rig.rows(
        "SELECT state, payer, payee, amount, expires_at FROM chain_escrows WHERE escrow_id = :e", e=escrow_id
    )
    return EscrowValue(row[0], bytes(row[1]), bytes(row[2]), int(row[3]), int(row[4]))


def test_decoded_chain_escrows_equal_the_indexed_rows_in_every_state(rig: Rig) -> None:
    credit_payer(rig)
    book = Book(rig)
    amount = book.initial // 4
    unknown = _from_chain(rig, b"\x7f" * 32)
    assert (unknown.state, unknown.payer, unknown.amount) == (0, bytes(20), 0)

    paid = book.fund(amount).escrow_id
    bound = book.fund(amount).escrow_id
    expired = book.fund(amount, ttl=120).escrow_id
    book.index()
    for escrow_id in (paid, bound, expired):
        value = _from_chain(rig, escrow_id)
        assert value.state == 1 and value == _from_projection(rig, escrow_id)

    bind_through_relay(rig, paid)
    bind_through_relay(rig, bound)
    settle_through_relay(rig, paid, Decision.PAY)
    rig.chain.rpc("evm_increaseTime", 121)
    rig.mine()
    rig.chain.send_ok(rig.chain.keys["payer"], rig.chain.addresses["JobEscrow"], reclaim(rig.chain, expired))
    book.index()
    for escrow_id, state in ((bound, 2), (paid, 3), (expired, 4)):
        value = _from_chain(rig, escrow_id)
        assert value.state == state and value == _from_projection(rig, escrow_id)
