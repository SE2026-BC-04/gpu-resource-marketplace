"""The canonical ``PUBLISH`` digest and action against C-ABI vector AD-008 and its negative cases.

The vectors are read from the copy that the Foundry test ``ResultAnchor.t.sol`` (``ResultAnchorVectorsTest``) reads,
which runs AD-008 and AD-N038..N042 through the real ``ResultAnchor.publish``. AD-N040 (scheme version 2) is refused by
the contract and AD-N043 changes the selector, which the builder takes from no caller.
"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from gpu_marketplace.anchoring.commitment_v1 import SCHEME_VERSION_V1
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.publish import publish_action, publish_action_digest
from gpu_marketplace.chain_relay.relay import transaction_hash, validate_action
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY_COPY = ROOT / "contracts/test/fixtures/c-abi/action_digest.json"
CANONICAL = ROOT / "docs/architecture/phases/phase3-mvp/c-abi/vectors/action_digest.json"
VECTORS = json.loads(FOUNDRY_COPY.read_text(encoding="utf-8"))
BASE = next(case for case in VECTORS["cases"] if case["id"] == "AD-008")
NEGATIVE = [c for c in VECTORS["negativeCases"] if c["baseCase"] == "AD-008" and c["changed"] != "selector"]

ACTION_ID = b"\x07" * 32
OBLIGATION = UUID("6f1c1f0a-3d0e-4c55-9d0b-0b9a4a6b2f10")


def _unhex(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def _inputs(case: dict) -> tuple[DeploymentKey, bytes, bytes, int]:
    deployment = DeploymentKey(31337, _unhex(case["target"]), _unhex(case["deploymentId"]))
    anchor_id, commitment, scheme = (arg["value"] for arg in case["arguments"])
    return deployment, _unhex(anchor_id), _unhex(commitment), scheme


def test_the_foundry_copy_holds_the_canonical_vectors() -> None:
    assert VECTORS == json.loads(CANONICAL.read_text(encoding="utf-8"))
    assert [case["id"] for case in NEGATIVE] == ["AD-N038", "AD-N039", "AD-N040", "AD-N041", "AD-N042"]


def test_selector_is_the_vector_and_the_signature_hash() -> None:
    assert BASE["function"] == "publish(bytes32,bytes32,uint16,bytes32)"
    assert _unhex(BASE["selector"]) == transaction_hash(BASE["function"].encode())[:4] == bytes.fromhex("29f774be")


@pytest.mark.parametrize("case", [BASE, *NEGATIVE], ids=lambda case: case["id"])
def test_digest_equals_the_vector(case: dict) -> None:
    deployment, anchor_id, commitment, scheme = _inputs(case)
    if scheme != 1:  # AD-N040 is a valid digest input of the vector but not a publishable scheme
        with pytest.raises(ChainValueError):
            publish_action_digest(deployment, anchor_id, commitment, scheme)
        return
    digest = publish_action_digest(deployment, anchor_id, commitment, scheme)
    assert digest == _unhex(case["actionDigest"])
    assert (digest == _unhex(BASE["actionDigest"])) is (case is BASE)


def test_the_scheme_is_the_commitment_scheme_version_one() -> None:
    assert SCHEME_VERSION_V1 == 1
    assert _inputs(BASE)[3] == SCHEME_VERSION_V1


def test_chain_id_is_bound_through_the_deployment_id_only() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    other = replace(deployment, chain_id=1)
    assert publish_action_digest(other, anchor_id, commitment, scheme) == publish_action_digest(
        deployment, anchor_id, commitment, scheme
    )


def test_action_matches_the_vector_and_passes_the_relay_check() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    action = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    selector = _unhex(BASE["selector"])
    assert action == p.NewAction(
        deployment=deployment,
        action_id=ACTION_ID,
        kind=p.ActionKind.PUBLISH,
        selector=selector,
        calldata=selector + anchor_id + commitment + bytes(31) + bytes([1]) + ACTION_ID,
        decision=None,
        expected_digest=_unhex(BASE["actionDigest"]),
        business_id=anchor_id,
        obligation_id=OBLIGATION,
    )
    assert action.decision is None
    validate_action(action)


def test_calldata_layout_has_no_extra_bytes() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    calldata = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION).calldata
    assert len(calldata) == 4 + 4 * 32 == 132
    words = [calldata[4 + 32 * i : 36 + 32 * i] for i in range(4)]
    assert words == [anchor_id, commitment, (1).to_bytes(32, "big"), ACTION_ID]


def test_nothing_but_the_four_arguments_is_in_the_calldata() -> None:
    # the deployment, the obligation and the digest are not call data; the commitment is the only result-derived value
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    action = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    for hidden in (deployment.deployment_id, deployment.contract, OBLIGATION.bytes, action.expected_digest):
        assert hidden not in action.calldata


def test_the_action_id_is_not_part_of_the_digest() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    first = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    second = publish_action(deployment, anchor_id, commitment, scheme, b"\x08" * 32, OBLIGATION)
    assert first.expected_digest == second.expected_digest
    assert first.calldata != second.calldata
    assert first.call_fingerprint() != second.call_fingerprint()


def test_identical_inputs_give_an_equal_action_and_fingerprint() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    first = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    second = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    assert first == second
    assert first.call_fingerprint() == second.call_fingerprint()


def test_a_different_anchor_or_commitment_gives_a_different_action() -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    base = publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)
    other_anchor = publish_action(deployment, b"\xac" * 32, commitment, scheme, ACTION_ID, OBLIGATION)
    other_commitment = publish_action(deployment, anchor_id, b"\xce" * 32, scheme, ACTION_ID, OBLIGATION)
    assert len({base.call_fingerprint(), other_anchor.call_fingerprint(), other_commitment.call_fingerprint()}) == 3
    assert other_anchor.business_id == b"\xac" * 32


_BAD_BYTES32 = [b"", b"\x11" * 31, b"\x11" * 33, bytes(32), "0x" + "11" * 32, bytearray(b"\x11" * 32), None, 17]


@pytest.mark.parametrize("anchor_id", _BAD_BYTES32)
def test_malformed_anchor_id_is_refused(anchor_id: object) -> None:
    deployment, _, commitment, scheme = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action_digest(deployment, anchor_id, commitment, scheme)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("commitment", _BAD_BYTES32)
def test_malformed_commitment_is_refused(commitment: object) -> None:
    deployment, anchor_id, _, scheme = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action_digest(deployment, anchor_id, commitment, scheme)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("scheme", [0, 2, 255, 65536, -1, True, False, 1.0, "1", None, b"\x01"])
def test_only_scheme_version_one_as_a_plain_int_is_accepted(scheme: object) -> None:
    deployment, anchor_id, commitment, _ = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action_digest(deployment, anchor_id, commitment, scheme)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("action_id", _BAD_BYTES32)
def test_malformed_action_id_is_refused(action_id: object) -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, action_id, OBLIGATION)  # type: ignore[arg-type]


@pytest.mark.parametrize("obligation", [str(OBLIGATION), OBLIGATION.bytes, OBLIGATION.int, None])
def test_malformed_obligation_id_is_refused(obligation: object) -> None:
    deployment, anchor_id, commitment, scheme = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, obligation)  # type: ignore[arg-type]


@pytest.mark.parametrize("deployment", [None, (31337, b"\x44" * 20, b"\xdd" * 32)])
def test_malformed_deployment_is_refused(deployment: object) -> None:
    _, anchor_id, commitment, scheme = _inputs(BASE)
    with pytest.raises(ChainValueError):
        publish_action_digest(deployment, anchor_id, commitment, scheme)  # type: ignore[arg-type]
    with pytest.raises(ChainValueError):
        publish_action(deployment, anchor_id, commitment, scheme, ACTION_ID, OBLIGATION)  # type: ignore[arg-type]


def test_errors_never_contain_the_value() -> None:
    deployment, anchor_id, _, scheme = _inputs(BASE)
    secret = b"\x5e" * 31
    with pytest.raises(ChainValueError) as caught:
        publish_action_digest(deployment, anchor_id, secret, scheme)
    assert secret.hex() not in str(caught.value) and repr(secret) not in str(caught.value)
