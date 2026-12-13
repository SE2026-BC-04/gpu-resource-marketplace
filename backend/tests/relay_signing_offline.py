"""Run explicitly with uv run --project backend --locked --group dev --with eth-account==0.14.0 pytest backend/tests/relay_signing_offline.py."""

from dataclasses import replace
from uuid import UUID

import pytest
from eth_account import Account

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.signing import OfflineSigner
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.common.chain_values import DeploymentKey, ChainValueError


def test_offline_round_trip_and_replacement():
    key = Account.create()
    lane = p.LaneKey(31337, bytes.fromhex(key.address[2:]))
    action = p.NewAction(
        DeploymentKey(31337, b"t" * 20, b"d" * 32),
        b"a" * 32,
        p.ActionKind.REGISTER_PROVIDER,
        b"abcd",
        b"abcdpayload",
        None,
        b"h" * 32,
        b"b" * 32,
        UUID(int=1),
    )
    sign = OfflineSigner(key, 100000, 100, 2)
    raw = sign(lane, action, 5, None)
    assert Account.recover_transaction(raw) == key.address
    assert sign(lane, action, 5, None) == raw
    old = p.StoredAttempt(
        UUID(int=2),
        UUID(int=3),
        5,
        raw,
        transaction_hash(raw),
        "UNRESOLVED",
        None,
        None,
    )
    bump = replace(sign, fee_cap=200, priority_fee=4)
    new = bump(lane, action, 5, old)
    assert new != raw and Account.recover_transaction(new) == key.address
    with pytest.raises(ChainValueError):
        sign(lane, action, 5, old)
    with pytest.raises(ChainValueError):
        bump(lane, replace(action, calldata=b"abcdchanged"), 5, old)
    with pytest.raises(ChainValueError):
        bump(lane, action, 6, old)
    with pytest.raises(ChainValueError):
        bump(replace(lane, signer=b"x" * 20), action, 5, None)
    with pytest.raises(ChainValueError):
        bump(replace(lane, chain_id=1), action, 5, None)
