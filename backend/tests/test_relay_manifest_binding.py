"""Pure type-2 transaction validation regressions; no production provider is substituted."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from coincurve import PrivateKey
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.chain_relay.transaction_validation import (
    _ACTION_CONTRACT,
    _ROLE_CONTRACT,
    AttemptFeeAuthority,
    RelayManifestBinding,
    RelayTransactionValidationError,
    VerifiedActionObligation,
    _keccak,
    _rlp_decode,
    _rlp_encode,
    validate_signed_attempt,
)
from gpu_marketplace.common.chain_values import DeploymentKey

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "docs/architecture/phases/phase3-mvp/c-preflight/signed-tx-vectors"
POSITIVE = json.loads((VECTORS / "positive_cases.json").read_text(encoding="utf-8"))
NEGATIVE = json.loads((VECTORS / "negative_cases.json").read_text(encoding="utf-8"))
TEST_GAS_LIMIT = 100_000
TEST_MAX_FEE = 100
TEST_PRIORITY_FEE = 2
_ROLES = tuple(p.SignerRole)
_KEYS = {role: PrivateKey((i + 1).to_bytes(32, "big")) for i, role in enumerate(_ROLES)}


def _hex(value: str) -> bytes:
    return bytes.fromhex(value.removeprefix("0x"))


def _int_bytes(value: int) -> bytes:
    return b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")


def _address(key: PrivateKey) -> bytes:
    return _keccak(key.public_key.format(compressed=False)[1:])[-20:]


def _action(case: dict) -> p.NewAction:
    row = case["stored"]
    calldata = _hex(row["calldata"])
    d = row["deployment"]
    return p.NewAction(
        DeploymentKey(d["chainId"], _hex(d["contract"]), _hex(d["deploymentId"])),
        _hex(row["actionId"]),
        p.ActionKind(row["kind"]),
        calldata[:4],
        calldata,
        row["decision"],
        _hex(row["expectedDigest"]),
        _hex(row["businessId"]),
        UUID(row["obligationId"]),
    )


def _binding(case: dict) -> RelayManifestBinding:
    pin = case["pin"]
    chain = pin["chainId"]
    contracts = {name: _hex(addr) for name, addr in pin["contracts"].items()}
    holders = {role: _address(_KEYS[p.SignerRole(role)]) for role in _ROLES}
    lanes = {role: p.LaneKey(chain, holders[role]) for role in _ROLES}
    return RelayManifestBinding(
        chain, _hex(pin["deploymentId"]), contracts, _ROLE_CONTRACT, holders, lanes
    )


def _sign(
    key: PrivateKey,
    chain: int,
    nonce: int,
    target: bytes,
    data: bytes,
    *,
    value: int = 0,
    gas: int = TEST_GAS_LIMIT,
    fee: int = TEST_MAX_FEE,
    priority: int = TEST_PRIORITY_FEE,
    access_list: list[object] | None = None,
) -> bytes:
    fields: list[object] = [
        _int_bytes(chain),
        _int_bytes(nonce),
        _int_bytes(priority),
        _int_bytes(fee),
        _int_bytes(gas),
        target,
        _int_bytes(value),
        data,
        access_list or [],
    ]
    sighash = _keccak(b"\x02" + _rlp_encode(fields))
    signature = key.sign_recoverable(sighash, hasher=None)
    fields.extend(
        (
            _int_bytes(signature[64]),
            _int_bytes(int.from_bytes(signature[:32], "big")),
            _int_bytes(int.from_bytes(signature[32:64], "big")),
        )
    )
    return b"\x02" + _rlp_encode(fields)


def _expected_provider_version(action: p.NewAction) -> int | None:
    if action.kind is p.ActionKind.REGISTER_PROVIDER:
        return 0
    word_index = {
        p.ActionKind.UPDATE_PROVIDER: 2,
        p.ActionKind.DEACTIVATE_PROVIDER: 1,
        p.ActionKind.REACTIVATE_PROVIDER: 2,
    }.get(action.kind)
    if word_index is None:
        return None
    start = 4 + 32 * word_index
    encoded = action.calldata[start : start + 32]
    return int.from_bytes(encoded, "big") if len(encoded) == 32 else None


def _bundle(
    case: dict,
    *,
    tx_overrides: dict | None = None,
    signing_key: PrivateKey | None = None,
):
    action = _action(case)
    binding = _binding(case)
    role = p.SIGNER_ROLE_OF[action.kind]
    lane = binding.lanes[role]
    tx = case["tx"]
    opts = {
        "chain": tx["chainId"],
        "nonce": tx["nonce"],
        "target": _hex(tx["to"]),
        "data": _hex(tx["data"]),
        "value": int(tx["value"]),
        "gas": TEST_GAS_LIMIT,
        "fee": TEST_MAX_FEE,
        "priority": TEST_PRIORITY_FEE,
        "access_list": [],
    }
    opts.update(tx_overrides or {})
    raw = _sign(signing_key or _KEYS[role], **opts)
    action_ref = uuid5(NAMESPACE_URL, case["id"])
    attempt_nonce = case["stored"]["nonce"]
    attempt = p.SignedAttempt(
        action_ref, attempt_nonce, raw, transaction_hash(raw), None, None, None
    )
    authority = AttemptFeeAuthority(
        action_ref, attempt_nonce, TEST_GAS_LIMIT, TEST_MAX_FEE, TEST_PRIORITY_FEE, None
    )
    proof = VerifiedActionObligation(
        action_ref,
        action.obligation_id,
        action.action_id,
        action.kind,
        action.business_id,
        action.deployment,
        action.expected_digest,
        _expected_provider_version(action),
    )
    return action_ref, action, binding, lane, attempt, authority, proof


def _assert_refuses(
    bundle,
    *,
    obligation=None,
    attempt=None,
    binding=None,
    previous=None,
    previous_fee_authority=None,
):
    action_ref, action, pin, lane, signed, fees, proof = bundle
    with pytest.raises(RelayTransactionValidationError):
        validate_signed_attempt(
            action_ref=action_ref,
            action=action,
            lane=lane,
            attempt=attempt or signed,
            binding=binding or pin,
            fee_authority=fees,
            obligation=proof if obligation is None else obligation,
            previous=previous,
            previous_fee_authority=previous_fee_authority,
        )


@pytest.mark.parametrize("case", POSITIVE["cases"], ids=lambda c: c["id"])
def test_all_approved_positive_action_vectors_validate(case):
    bundle = _bundle(case)
    action_ref, action, binding, lane, attempt, fees, proof = bundle
    checked = validate_signed_attempt(
        action_ref=action_ref,
        action=action,
        lane=lane,
        attempt=attempt,
        binding=binding,
        fee_authority=fees,
        obligation=proof
        if action.kind
        in {
            p.ActionKind.MINT_CLAIM,
            p.ActionKind.REGISTER_PROVIDER,
            p.ActionKind.UPDATE_PROVIDER,
            p.ActionKind.DEACTIVATE_PROVIDER,
            p.ActionKind.REACTIVATE_PROVIDER,
        }
        else None,
    )
    assert checked.tx_hash == attempt.tx_hash
    assert checked.target == binding.contracts[_ACTION_CONTRACT[action.kind]]
    assert checked.sender == lane.signer


@pytest.mark.parametrize("case", POSITIVE["replacementCases"], ids=lambda c: c["id"])
def test_approved_replacement_vector_validates_only_with_matching_unresolved_attempt(
    case,
):
    action_ref, action, binding, lane, attempt, fees, _ = _bundle(case)
    replaced_id = UUID(int=76)
    old_fee = TEST_MAX_FEE - 20
    old_priority = TEST_PRIORITY_FEE - 1
    target = binding.contracts[_ACTION_CONTRACT[action.kind]]
    old_raw = _sign(
        _KEYS[p.SIGNER_ROLE_OF[action.kind]],
        binding.chain_id,
        attempt.nonce,
        target,
        action.calldata,
        gas=TEST_GAS_LIMIT,
        fee=old_fee,
        priority=old_priority,
    )
    previous = p.StoredAttempt(
        replaced_id,
        action_ref,
        attempt.nonce,
        old_raw,
        transaction_hash(old_raw),
        "UNRESOLVED",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    replacement = replace(attempt, replaces=replaced_id)
    replacement_fees = replace(fees, replaces=replaced_id)
    previous_fees = AttemptFeeAuthority(
        action_ref, attempt.nonce, TEST_GAS_LIMIT, old_fee, old_priority, None
    )

    checked = validate_signed_attempt(
        action_ref=action_ref,
        action=action,
        lane=lane,
        attempt=replacement,
        binding=binding,
        fee_authority=replacement_fees,
        previous=previous,
        previous_fee_authority=previous_fees,
    )
    assert checked.tx_hash == replacement.tx_hash
    assert checked.nonce == previous.nonce
    assert checked.max_fee_per_gas > previous_fees.max_fee_per_gas
    assert checked.max_priority_fee_per_gas > previous_fees.max_priority_fee_per_gas


def test_replacement_refuses_predecessor_with_nonempty_access_list():
    case = POSITIVE["replacementCases"][0]
    action_ref, action, binding, lane, attempt, fees, proof = _bundle(case)
    old_id = UUID(int=76)
    old_fee, old_priority = TEST_MAX_FEE - 20, TEST_PRIORITY_FEE - 1
    raw = _sign(
        _KEYS[p.SIGNER_ROLE_OF[action.kind]],
        binding.chain_id,
        attempt.nonce,
        binding.contracts[_ACTION_CONTRACT[action.kind]],
        action.calldata,
        gas=TEST_GAS_LIMIT,
        fee=old_fee,
        priority=old_priority,
        access_list=[[lane.signer, []]],
    )
    previous = p.StoredAttempt(
        old_id,
        action_ref,
        attempt.nonce,
        raw,
        transaction_hash(raw),
        "UNRESOLVED",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )
    replacement = replace(attempt, replaces=old_id)
    with pytest.raises(
        RelayTransactionValidationError, match="replacement.previous_access_list"
    ):
        validate_signed_attempt(
            action_ref=action_ref,
            action=action,
            lane=lane,
            attempt=replacement,
            binding=binding,
            fee_authority=replace(fees, replaces=old_id),
            obligation=proof,
            previous=previous,
            previous_fee_authority=AttemptFeeAuthority(
                action_ref, attempt.nonce, TEST_GAS_LIMIT, old_fee, old_priority, None
            ),
        )


@pytest.mark.parametrize("case", POSITIVE["cases"][:1])
def test_manifest_binding_rejects_duplicate_signer_and_lane(case):
    _, _, binding, _, _, _, _ = _bundle(case)
    holders = dict(binding.role_holders)
    lanes = dict(binding.lanes)
    holders[p.SignerRole.BINDER] = holders[p.SignerRole.REGISTRAR]
    lanes[p.SignerRole.BINDER] = p.LaneKey(
        binding.chain_id, holders[p.SignerRole.BINDER]
    )
    with pytest.raises(RelayTransactionValidationError):
        RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            binding.contracts,
            binding.role_contracts,
            holders,
            lanes,
        )


def test_manifest_binding_rejects_shared_lane_and_holder_lane_mismatch():
    case = POSITIVE["cases"][0]
    _, _, binding, _, _, _, _ = _bundle(case)
    lanes = dict(binding.lanes)
    lanes[p.SignerRole.BINDER] = lanes[p.SignerRole.REGISTRAR]
    with pytest.raises(RelayTransactionValidationError):
        RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            binding.contracts,
            binding.role_contracts,
            binding.role_holders,
            lanes,
        )
    holders = dict(binding.role_holders)
    holders.pop(p.SignerRole.BINDER)
    with pytest.raises(RelayTransactionValidationError):
        RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            binding.contracts,
            binding.role_contracts,
            holders,
            binding.lanes,
        )
    role_contracts = dict(binding.role_contracts)
    role_contracts[p.SignerRole.BINDER] = "GPURegistry"
    with pytest.raises(RelayTransactionValidationError):
        RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            binding.contracts,
            role_contracts,
            binding.role_holders,
            binding.lanes,
        )


def _first_negative_by_check() -> dict[str, dict]:
    first = {}
    for case in NEGATIVE["cases"]:
        first.setdefault(case["n"], case)
    return first


@pytest.mark.parametrize("n", [f"N-{i:02d}" for i in range(1, 24)])
def test_each_approved_negative_category_refuses_without_a_send(n):
    negative = _first_negative_by_check()[n]
    bases = {c["id"]: c for c in POSITIVE["cases"] + POSITIVE["replacementCases"]}
    base = bases[negative["base"]]
    bundle = _bundle(base)
    action_ref, action, binding, lane, attempt, fees, proof = bundle
    tx = base["tx"]
    attempt_override = None
    binding_override = binding
    obligation_override = proof
    previous = None
    previous_fees = None
    signer = None

    if n == "N-01":
        raw = b"\x00" + attempt.signed_tx[1:]
        attempt_override = replace(
            attempt, signed_tx=raw, tx_hash=transaction_hash(raw)
        )
    elif n == "N-02":
        raw = attempt.signed_tx + b"\x00"
        attempt_override = replace(
            attempt, signed_tx=raw, tx_hash=transaction_hash(raw)
        )
    elif n == "N-03":
        fields, end = _rlp_decode(attempt.signed_tx[1:])
        assert end == len(attempt.signed_tx) - 1
        fields[9] = b"\x02"
        raw = b"\x02" + _rlp_encode(fields)
        attempt_override = replace(
            attempt, signed_tx=raw, tx_hash=transaction_hash(raw)
        )
    elif n in {"N-04", "N-05"}:
        signer = next(
            key
            for role, key in _KEYS.items()
            if role is not p.SIGNER_ROLE_OF[action.kind]
        )
    elif n == "N-06":
        role_contracts = dict(binding.role_contracts)
        role_contracts[p.SIGNER_ROLE_OF[action.kind]] = "ResultAnchor"
        with pytest.raises(RelayTransactionValidationError):
            RelayManifestBinding(
                binding.chain_id,
                binding.deployment_id,
                binding.contracts,
                role_contracts,
                binding.role_holders,
                binding.lanes,
            )
        return
    elif n == "N-07":
        bundle = _bundle(base, tx_overrides={"chain": 1})
    elif n == "N-08":
        bundle = _bundle(base, tx_overrides={"nonce": attempt.nonce - 1})
    elif n == "N-09":
        other = next(
            v
            for name, v in binding.contracts.items()
            if name != _ACTION_CONTRACT[action.kind]
        )
        bundle = _bundle(base, tx_overrides={"target": other})
    elif n == "N-10":
        prior = base["pin"]["previousDeployment"]["contracts"][
            _ACTION_CONTRACT[action.kind]
        ]
        bundle = _bundle(base, tx_overrides={"target": _hex(prior)})
    elif n == "N-11":
        changed = dict(binding.contracts)
        changed[_ACTION_CONTRACT[action.kind]] = b"\x77" * 20
        binding_override = RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            changed,
            binding.role_contracts,
            binding.role_holders,
            binding.lanes,
        )
    elif n == "N-12":
        original = _hex(tx["data"])
        bundle = _bundle(
            base, tx_overrides={"data": original[:-1] + bytes((original[-1] ^ 1,))}
        )
    elif n == "N-13":
        bundle = _bundle(base, tx_overrides={"data": _hex(tx["data"]) + b"\x00"})
    elif n == "N-14":
        data = bytearray(_hex(tx["data"]))
        data[4 + 32] = 1
        bundle = _bundle(base, tx_overrides={"data": bytes(data)})
    elif n == "N-15":
        bundle = _bundle(
            base, tx_overrides={"data": b"\x00\x00\x00\x00" + _hex(tx["data"])[4:]}
        )
    elif n == "N-16":
        data = bytearray(_hex(tx["data"]))
        data[4 + 32 + 31] = 0
        bundle = _bundle(base, tx_overrides={"data": bytes(data)})
    elif n == "N-17":
        action = replace(action, action_id=b"\xb0" * 32)
        bundle = (action_ref, action, binding, lane, attempt, fees, proof)
    elif n == "N-18":
        bundle = _bundle(base, tx_overrides={"value": 1})
    elif n == "N-19":
        bundle = _bundle(
            base,
            tx_overrides={
                "access_list": [[binding.contracts[_ACTION_CONTRACT[action.kind]], []]]
            },
        )
    elif n == "N-20":
        bundle = _bundle(base, tx_overrides={"gas": 0})
    elif n == "N-21":
        attempt_override = replace(attempt, tx_hash=b"\xff" * 32)
    elif n == "N-22":
        replace_id = UUID(int=77)
        previous_nonce = attempt.nonce - 1
        old_raw = _sign(
            _KEYS[p.SIGNER_ROLE_OF[action.kind]],
            binding.chain_id,
            previous_nonce,
            binding.contracts[_ACTION_CONTRACT[action.kind]],
            action.calldata,
            fee=80,
            priority=1,
        )
        previous = p.StoredAttempt(
            UUID(int=76),
            action_ref,
            previous_nonce,
            old_raw,
            transaction_hash(old_raw),
            "UNRESOLVED",
            None,
            None,
            None,
            None,
            None,
            None,
            None,
        )
        previous_fees = AttemptFeeAuthority(
            action_ref, previous_nonce, TEST_GAS_LIMIT, 80, 1, None
        )
        new_raw = _sign(
            _KEYS[p.SIGNER_ROLE_OF[action.kind]],
            binding.chain_id,
            attempt.nonce,
            binding.contracts[_ACTION_CONTRACT[action.kind]],
            action.calldata,
        )
        attempt_override = replace(
            attempt,
            signed_tx=new_raw,
            tx_hash=transaction_hash(new_raw),
            replaces=replace_id,
        )
        fees = AttemptFeeAuthority(
            action_ref,
            attempt.nonce,
            TEST_GAS_LIMIT,
            TEST_MAX_FEE,
            TEST_PRIORITY_FEE,
            replace_id,
        )
        bundle = (action_ref, action, binding, lane, attempt_override, fees, proof)
    elif n == "N-23":
        obligation_override = replace(proof, obligation_id=UUID(int=78))

    if n in {"N-04", "N-05"}:
        bundle = _bundle(base, signing_key=signer)
    action_ref, action, binding, lane, attempt, fees, proof = bundle
    sent = []
    try:
        validate_signed_attempt(
            action_ref=action_ref,
            action=action,
            lane=lane,
            attempt=attempt_override or attempt,
            binding=binding_override,
            fee_authority=fees,
            obligation=obligation_override,
            previous=previous,
            previous_fee_authority=previous_fees,
        )
        sent.append(True)
    except RelayTransactionValidationError:
        pass
    assert sent == []


def test_provider_readback_requires_normalized_verified_identity():
    from dataclasses import fields
    from types import SimpleNamespace

    from gpu_marketplace.repositories.provider_registrations import (
        NotVerified,
        NotVerifiedReason,
    )

    case = next(
        c for c in POSITIVE["cases"] if _action(c).kind == p.ActionKind.UPDATE_PROVIDER
    )
    bundle = _bundle(case)
    proof = bundle[-1]
    for reason in NotVerifiedReason:
        _assert_refuses(bundle, obligation=NotVerified(reason))
    lookalike = SimpleNamespace(
        **{f.name: getattr(proof, f.name) for f in fields(proof)}
    )
    _assert_refuses(bundle, obligation=lookalike)
    _assert_refuses(bundle, obligation=replace(proof, kind=proof.kind.value))
