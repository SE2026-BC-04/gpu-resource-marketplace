"""The four ``GPURegistry`` ``NewAction`` vectors (TV3 handoff 7760265057 on #295).

Digests are the accepted C-ABI vectors AD-002 to AD-005. Calldata was produced independently with ``cast calldata``
(Foundry 1.10.1). ``obligation_id`` is the registration row id (#295 packet section 8, item 4).
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.chain_relay.ports import ActionKind
from gpu_marketplace.chain_relay.relay import validate_action
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.providers.action import ProviderActionBuilder
from gpu_marketplace.providers.ports import ProviderKind

_VECTORS = Path(__file__).parents[3] / "docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json"

REGISTRY = DeploymentKey(31337, bytes.fromhex("22" * 20), bytes.fromhex("dd" * 32))
REF = bytes.fromhex("22" * 32)
WALLET = bytes.fromhex("3C44CdDdB6a900fa2b585dd299e03d12FA4293BC")
ACTION_ID = bytes.fromhex("ee" * 32)
ROW = UUID("11111111-1111-4111-8111-111111111111")

_WORD_REF = "22" * 32
_WORD_WALLET = "0000000000000000000000003c44cdddb6a900fa2b585dd299e03d12fa4293bc"
_WORD_V7 = "00" * 31 + "07"
_WORD_ID = "ee" * 32

# kind, wallet, expected_version, action kind, selector, calldata
CASES = [
    (
        ProviderKind.REGISTER,
        WALLET,
        0,
        ActionKind.REGISTER_PROVIDER,
        "ca027f5d",
        "ca027f5d" + _WORD_REF + _WORD_WALLET + _WORD_ID,
    ),
    (
        ProviderKind.UPDATE,
        WALLET,
        7,
        ActionKind.UPDATE_PROVIDER,
        "43f716d4",
        "43f716d4" + _WORD_REF + _WORD_WALLET + _WORD_V7 + _WORD_ID,
    ),
    (
        ProviderKind.DEACTIVATE,
        None,
        7,
        ActionKind.DEACTIVATE_PROVIDER,
        "bfaf3972",
        "bfaf3972" + _WORD_REF + _WORD_V7 + _WORD_ID,
    ),
    (
        ProviderKind.REACTIVATE,
        WALLET,
        7,
        ActionKind.REACTIVATE_PROVIDER,
        "609f33fb",
        "609f33fb" + _WORD_REF + _WORD_WALLET + _WORD_V7 + _WORD_ID,
    ),
]


def _build(kind, wallet, version, **changes):
    arguments = {
        "provider_ref": REF,
        "wallet": wallet,
        "expected_version": version,
        "action_id": ACTION_ID,
        "obligation_id": ROW,
    } | changes
    return ProviderActionBuilder(REGISTRY).build(kind, **arguments)


@pytest.mark.parametrize(("kind", "wallet", "version", "action_kind", "selector", "calldata"), CASES)
def test_identity_of_each_kind(kind, wallet, version, action_kind, selector, calldata):
    action = _build(kind, wallet, version)
    assert action.deployment == REGISTRY
    assert action.kind is action_kind
    assert action.selector.hex() == selector
    assert action.calldata.hex() == calldata
    assert action.action_id == ACTION_ID
    assert action.business_id == REF
    assert action.obligation_id == ROW
    assert action.decision is None


@pytest.mark.parametrize(("kind", "wallet", "version"), [(case[0], case[1], case[2]) for case in CASES])
def test_the_relay_accepts_each_action(kind, wallet, version):
    validate_action(_build(kind, wallet, version))


@pytest.mark.parametrize(
    ("vector", "kind", "wallet", "version"),
    [
        ("AD-002", ProviderKind.REGISTER, WALLET, 0),
        ("AD-003", ProviderKind.UPDATE, WALLET, 3),
        ("AD-004", ProviderKind.DEACTIVATE, None, 3),
        ("AD-005", ProviderKind.REACTIVATE, WALLET, 3),
    ],
)
def test_expected_digest_is_the_accepted_c_abi_vector(vector, kind, wallet, version):
    cases = json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"]
    (case,) = [row for row in cases if row["id"] == vector]
    assert "0x" + _build(kind, wallet, version).expected_digest.hex() == case["actionDigest"]


@pytest.mark.parametrize(
    ("kind", "wallet", "version", "changes"),
    [
        (ProviderKind.REGISTER, None, 0, {}),
        (ProviderKind.REGISTER, WALLET, 1, {}),
        (ProviderKind.REGISTER, WALLET, False, {}),
        (ProviderKind.REGISTER, WALLET, 0.0, {}),
        (ProviderKind.REGISTER, WALLET, True, {}),
        (ProviderKind.REGISTER, WALLET, 1.0, {}),
        (ProviderKind.UPDATE, None, 1, {}),
        (ProviderKind.UPDATE, WALLET, 0, {}),
        (ProviderKind.UPDATE, WALLET, 2**63, {}),
        (ProviderKind.UPDATE, WALLET, True, {}),
        (ProviderKind.UPDATE, WALLET, 1.0, {}),
        (ProviderKind.DEACTIVATE, None, 1.0, {}),
        (ProviderKind.REACTIVATE, WALLET, 2.0, {}),
        (ProviderKind.DEACTIVATE, WALLET, 1, {}),
        (ProviderKind.REACTIVATE, b"\x00" * 20, 1, {}),
        (ProviderKind.REACTIVATE, b"\x01" * 19, 1, {}),
        (ProviderKind.UPDATE, WALLET, 1, {"provider_ref": b"\x00" * 32}),
        (ProviderKind.UPDATE, WALLET, 1, {"action_id": b"\x00" * 32}),
        (ProviderKind.UPDATE, WALLET, 1, {"obligation_id": "row"}),
    ],
)
def test_refuses_values_outside_the_call(kind, wallet, version, changes):
    with pytest.raises(ChainValueError):
        _build(kind, wallet, version, **changes)
