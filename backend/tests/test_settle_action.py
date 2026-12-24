"""The canonical ``SETTLE`` digest and action against C-ABI vector AD-007 and its negative cases.

The vectors are read from the copy that the Foundry test ``JobEscrowVectors.t.sol`` reads, which runs AD-007 and
AD-N033..N036 through the real ``JobEscrow.settle``. AD-N037 changes the selector, which the builder takes from no caller.
"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import validate_action
from gpu_marketplace.chain_relay.settle import SettleBuilder, settle_action, settle_action_digest
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.settlement.policy import Decision
from gpu_marketplace.settlement.ports import EscrowRef

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY_COPY = ROOT / "contracts/test/fixtures/c-abi/action_digest.json"
CANONICAL = ROOT / "docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json"
VECTORS = json.loads(FOUNDRY_COPY.read_text(encoding="utf-8"))
BASE = next(case for case in VECTORS["cases"] if case["id"] == "AD-007")
NEGATIVE = [c for c in VECTORS["negativeCases"] if c["baseCase"] == "AD-007" and c["changed"] != "selector"]

ACTION_ID = b"\x07" * 32
OBLIGATION = UUID("6f1c1f0a-3d0e-4c55-9d0b-0b9a4a6b2f10")


def _unhex(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def _inputs(case: dict) -> tuple[DeploymentKey, bytes, Decision]:
    deployment = DeploymentKey(31337, _unhex(case["target"]), _unhex(case["deploymentId"]))
    return deployment, _unhex(case["arguments"][0]["value"]), Decision(case["arguments"][1]["value"])


def test_the_foundry_copy_holds_the_canonical_vectors() -> None:
    assert VECTORS == json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert [case["id"] for case in NEGATIVE] == ["AD-N033", "AD-N034", "AD-N035", "AD-N036"]


@pytest.mark.parametrize("case", [BASE, *NEGATIVE], ids=lambda case: case["id"])
def test_digest_equals_the_vector(case: dict) -> None:
    digest = settle_action_digest(*_inputs(case))
    assert digest == _unhex(case["actionDigest"])
    assert (digest == _unhex(BASE["actionDigest"])) is (case is BASE)


def test_decision_values_are_the_contract_constants() -> None:
    # JobEscrow.sol DECISION_PAY = 1, DECISION_REFUND = 2 (the vector encodes decision 1 and AD-N034 decision 2)
    assert (int(Decision.PAY), int(Decision.REFUND)) == (1, 2)
    assert {int(d) for d in Decision} == {1, 2}


def test_chain_id_is_bound_through_the_deployment_id_only() -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    other = replace(deployment, chain_id=1)
    assert settle_action_digest(other, escrow_id, decision) == settle_action_digest(deployment, escrow_id, decision)


@pytest.mark.parametrize("case", [BASE, next(c for c in NEGATIVE if c["id"] == "AD-N034")], ids=["PAY", "REFUND"])
def test_action_matches_the_vector_and_passes_the_relay_check(case: dict) -> None:
    deployment, escrow_id, decision = _inputs(case)
    action = settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)
    selector = _unhex(BASE["selector"])
    assert action == p.NewAction(
        deployment=deployment,
        action_id=ACTION_ID,
        kind=p.ActionKind.SETTLE,
        selector=selector,
        calldata=selector + escrow_id + bytes(31) + bytes([int(decision)]) + ACTION_ID,
        decision=int(decision),
        expected_digest=_unhex(case["actionDigest"]),
        business_id=escrow_id,
        obligation_id=OBLIGATION,
    )
    assert type(action.decision) is int
    validate_action(action)


def test_pay_and_refund_differ_only_in_decision_and_digest() -> None:
    deployment, escrow_id, _ = _inputs(BASE)
    pay = settle_action(deployment, escrow_id, Decision.PAY, ACTION_ID, OBLIGATION)
    refund = settle_action(deployment, escrow_id, Decision.REFUND, ACTION_ID, OBLIGATION)
    assert pay.expected_digest != refund.expected_digest
    assert pay.calldata != refund.calldata
    assert pay.call_fingerprint() != refund.call_fingerprint()


def test_a_different_action_id_gives_a_different_action_with_the_same_digest() -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    first = settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)
    second = settle_action(deployment, escrow_id, decision, b"\x08" * 32, OBLIGATION)
    assert first.expected_digest == second.expected_digest  # the digest does not cover the action id
    assert first.calldata != second.calldata
    assert first.call_fingerprint() != second.call_fingerprint()


def test_the_same_inputs_give_an_equal_action() -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    assert settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION) == settle_action(
        deployment, escrow_id, decision, ACTION_ID, OBLIGATION
    )


def test_factory_builds_from_the_escrow_ref_deployment() -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    built = SettleBuilder().build(
        escrow=EscrowRef(deployment, escrow_id), decision=decision, action_id=ACTION_ID, obligation_id=OBLIGATION
    )
    assert built == settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)


@pytest.mark.parametrize(
    "escrow_id", [b"", b"\x11" * 31, b"\x11" * 33, bytes(32), "0x" + "11" * 32, bytearray(32), None]
)
def test_malformed_escrow_id_is_refused(escrow_id: object) -> None:
    deployment, _, decision = _inputs(BASE)
    with pytest.raises(ChainValueError):
        settle_action_digest(deployment, escrow_id, decision)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("decision", [0, 1, 2, 3, 255, True, False, 1.0, "PAY", None, b"\x01"])
def test_only_a_decision_member_is_accepted(decision: object) -> None:
    # a plain int, even 1 or 2, is refused: the caller must hold a policy Decision
    deployment, escrow_id, _ = _inputs(BASE)
    with pytest.raises(ChainValueError):
        settle_action_digest(deployment, escrow_id, decision)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "action_id", [b"", bytes(32), b"\x07" * 31, b"\x07" * 33, "0x" + "07" * 32, bytearray(32), None]
)
def test_malformed_action_id_is_refused(action_id: object) -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    with pytest.raises(ChainValueError):
        settle_action(deployment, escrow_id, decision, action_id, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("obligation", [str(OBLIGATION), OBLIGATION.bytes, OBLIGATION.int, None])
def test_malformed_obligation_id_is_refused(obligation: object) -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    with pytest.raises(ChainValueError):
        settle_action(deployment, escrow_id, decision, ACTION_ID, obligation)  # type: ignore[arg-type]


@pytest.mark.parametrize("deployment", [None, (31337, b"\x33" * 20, b"\xdd" * 32)])
def test_malformed_deployment_is_refused(deployment: object) -> None:
    _, escrow_id, decision = _inputs(BASE)
    with pytest.raises(ChainValueError):
        settle_action_digest(deployment, escrow_id, decision)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        settle_action(deployment, escrow_id, decision, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


def test_factory_refuses_a_non_escrow_ref() -> None:
    deployment, escrow_id, decision = _inputs(BASE)
    with pytest.raises(ChainValueError):
        SettleBuilder().build(
            escrow=(deployment, escrow_id),
            decision=decision,
            action_id=ACTION_ID,
            obligation_id=OBLIGATION,  # type: ignore[arg-type]
        )
