"""The canonical ``BIND`` digest and action against C-ABI vector AD-006 and its negative cases.

The vectors are read from the copy that the Foundry test ``JobEscrowVectors.t.sol`` reads, which runs the same cases
through the real ``JobEscrow.bind``.
"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.bind import bind_action, bind_action_digest
from gpu_marketplace.chain_relay.relay import validate_action
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY_COPY = ROOT / "contracts/test/fixtures/c-abi/action_digest.json"
CANONICAL = ROOT / "docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json"
VECTORS = json.loads(FOUNDRY_COPY.read_text(encoding="utf-8"))
BASE = next(case for case in VECTORS["cases"] if case["id"] == "AD-006")
# AD-N032 changes the selector, which the builder takes from no caller.
NEGATIVE = [c for c in VECTORS["negativeCases"] if c["baseCase"] == "AD-006" and c["changed"] != "selector"]

ACTION_ID = b"\x07" * 32
INTENT_ID = UUID("6f1c1f0a-3d0e-4c55-9d0b-0b9a4a6b2f10")


def _unhex(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def _inputs(case: dict) -> tuple[DeploymentKey, bytes]:
    deployment = DeploymentKey(31337, _unhex(case["target"]), _unhex(case["deploymentId"]))
    return deployment, _unhex(case["arguments"][0]["value"])


def test_the_foundry_copy_holds_the_canonical_vectors() -> None:
    assert VECTORS == json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert [case["id"] for case in NEGATIVE] == ["AD-N029", "AD-N030", "AD-N031"]


@pytest.mark.parametrize("case", [BASE, *NEGATIVE], ids=lambda case: case["id"])
def test_digest_equals_the_vector(case: dict) -> None:
    digest = bind_action_digest(*_inputs(case))
    assert digest == _unhex(case["actionDigest"])
    assert (digest == _unhex(BASE["actionDigest"])) is (case is BASE)


def test_chain_id_is_bound_through_the_deployment_id_only() -> None:
    deployment, escrow_id = _inputs(BASE)
    assert bind_action_digest(replace(deployment, chain_id=1), escrow_id) == bind_action_digest(deployment, escrow_id)


def test_action_takes_its_obligation_from_the_intent() -> None:
    deployment, escrow_id = _inputs(BASE)
    action = bind_action(deployment, escrow_id, ACTION_ID, INTENT_ID)
    selector = _unhex(BASE["selector"])
    assert action == p.NewAction(
        deployment=deployment,
        action_id=ACTION_ID,
        kind=p.ActionKind.BIND,
        selector=selector,
        calldata=selector + escrow_id + ACTION_ID,
        decision=None,
        expected_digest=_unhex(BASE["actionDigest"]),
        business_id=escrow_id,
        obligation_id=INTENT_ID,
    )
    validate_action(action)  # what the relay checks before it signs


@pytest.mark.parametrize("escrow_id", [b"", b"\x11" * 31, b"\x11" * 33, bytes(32), "0x" + "11" * 32])
def test_malformed_escrow_id_is_refused(escrow_id: object) -> None:
    deployment, _ = _inputs(BASE)
    with pytest.raises(ChainValueError):
        bind_action_digest(deployment, escrow_id)


def test_malformed_action_id_or_intent_id_is_refused() -> None:
    deployment, escrow_id = _inputs(BASE)
    with pytest.raises(ChainValueError):
        bind_action(deployment, escrow_id, bytes(32), INTENT_ID)
    with pytest.raises(ChainValueError):
        bind_action(deployment, escrow_id, ACTION_ID, str(INTENT_ID))
