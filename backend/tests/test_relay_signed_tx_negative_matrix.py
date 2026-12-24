"""Every approved negative signed-transaction vector against the relay validator (N-01..N-23).

``test_relay_manifest_binding`` runs the first case of each category. This module runs each case of
``negative_cases.json`` as its own mutation of its own base, and requires the refusal to name the mutated
property. It only calls the pure validator: no RPC, store, send or custody.
"""

from __future__ import annotations

import copy
from dataclasses import replace
from uuid import UUID

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.chain_relay.transaction_validation import (
    AttemptFeeAuthority,
    RelayManifestBinding,
    RelayTransactionValidationError,
    _rlp_decode,
    _rlp_encode,
    validate_signed_attempt,
)
from gpu_marketplace.common.chain_values import ChainValueError
from test_relay_manifest_binding import (
    _KEYS,
    NEGATIVE,
    POSITIVE,
    TEST_GAS_LIMIT,
    TEST_MAX_FEE,
    TEST_PRIORITY_FEE,
    PrivateKey,
    _bundle,
    _hex,
    _int_bytes,
    _sign,
)

_BASES = {c["id"]: c for c in POSITIVE["cases"] + POSITIVE["replacementCases"]}
_OLD_FEE, _OLD_PRIORITY = TEST_MAX_FEE - 20, TEST_PRIORITY_FEE - 1
_SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
# The validator takes an authoritative obligation readback only for these kinds.
_READBACK_KINDS = {
    "MINT_CLAIM",
    "REGISTER_PROVIDER",
    "UPDATE_PROVIDER",
    "DEACTIVATE_PROVIDER",
    "REACTIVATE_PROVIDER",
}


def _no_readback(case: dict) -> bool:
    return (
        case["mutation"]["path"] == "stored.obligationId"
        and _BASES[case["base"]]["kind"] not in _READBACK_KINDS
    )


def _validate(bundle, **overrides):
    action_ref, action, binding, lane, attempt, fees, proof = bundle
    arguments = {
        "action_ref": action_ref,
        "action": action,
        "lane": lane,
        "attempt": attempt,
        "binding": binding,
        "fee_authority": fees,
        "obligation": proof,
    }
    arguments.update(overrides)
    return validate_signed_attempt(**arguments)


def _with_raw(attempt, raw: bytes):
    return replace(attempt, signed_tx=raw, tx_hash=transaction_hash(raw))


def _envelope(attempt, field: str, value) -> bytes:
    """Change the envelope of the valid signed bytes without signing again."""
    raw = attempt.signed_tx
    if field == "tx.type":
        return bytes((int(value, 16),)) + raw[1:]
    fields, _ = _rlp_decode(raw[1:])
    if field == "tx.yParity":
        fields[9] = _int_bytes(value)
    elif field == "tx.r":
        assert value == "ZERO"
        fields[10] = b""
    elif field == "tx.s":
        low = int.from_bytes(fields[11], "big")
        fields[11] = _int_bytes({"ZERO": 0, "HIGH_N_MINUS_S": _SECP_N - low}[value])
        if value == "HIGH_N_MINUS_S":
            # The matching parity, so that only the low-s rule can refuse it.
            fields[9] = _int_bytes(1 - int.from_bytes(fields[9], "big"))
    elif value == "TRAILING_BYTE":
        return raw + b"\x00"
    elif value == "LEADING_ZERO_INTEGER":
        fields[1] = b"\x00" + fields[1]
    else:
        assert value == "NON_MINIMAL_LENGTH_PREFIX"
        parts = [_rlp_encode(item) for item in fields]
        parts[5] = b"\xb8" + bytes((len(fields[5]),)) + fields[5]
        payload = b"".join(parts)
        size = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
        return b"\x02" + bytes((0xF7 + len(size),)) + size + payload
    return b"\x02" + _rlp_encode(fields)


def _replacement(bundle, field: str | None = None, value=None):
    """A valid fee-bump of the approved replacement base, with one property of the predecessor changed."""
    action_ref, action, binding, _, attempt, fees, _ = bundle
    old = {
        "nonce": attempt.nonce,
        "target": action.deployment.contract,
        "data": action.calldata,
        "value": 0,
    }
    state = "UNRESOLVED"
    if field == "replaces.nonce":
        old["nonce"] = value
    elif field == "replaces.to":
        old["target"] = _hex(value)
    elif field == "replaces.data":
        old["data"] = _hex(value)
    elif field == "replaces.value":
        old["value"] = int(value)
    elif field == "replaces.attemptState":
        state = "MINED_SUCCESS"  # the stored form of a finalized attempt
    else:
        assert field is None
    raw = _sign(
        _KEYS[p.SIGNER_ROLE_OF[action.kind]],
        binding.chain_id,
        fee=_OLD_FEE,
        priority=_OLD_PRIORITY,
        **old,
    )
    old_id = UUID(int=76)
    previous = p.StoredAttempt(
        old_id,
        action_ref,
        old["nonce"],
        raw,
        transaction_hash(raw),
        state,
        *[None] * 7,
    )
    return _validate(
        bundle,
        attempt=replace(attempt, replaces=old_id),
        fee_authority=replace(fees, replaces=old_id),
        previous=previous,
        previous_fee_authority=AttemptFeeAuthority(
            action_ref, old["nonce"], TEST_GAS_LIMIT, _OLD_FEE, _OLD_PRIORITY, None
        ),
    )


def _run(case: dict):
    """Apply the case's one mutation and call the validator."""
    base = _BASES[case["base"]]
    path, value = case["mutation"]["path"], case["mutation"]["to"]
    bundle = _bundle(base)
    _, _, binding, _, attempt, _, _ = bundle

    if path in {"tx.type", "tx.rlp", "tx.yParity", "tx.r", "tx.s"}:
        raw = _envelope(attempt, path, value)
        return _validate(bundle, attempt=_with_raw(attempt, raw))
    if path == "tx.recoveredSigner":
        # Another role's key when the vector names that role's holder, else a key that holds no role.
        holder = next(
            (
                role
                for role, row in base["pin"]["roleHolders"].items()
                if row["holder"] == value
            ),
            None,
        )
        key = (
            _KEYS[p.SignerRole(holder)] if holder else PrivateKey((999).to_bytes(32, "big"))
        )
        return _validate(_bundle(base, signing_key=key))
    overrides = {
        "tx.chainId": ("chain", lambda: value),
        "tx.nonce": ("nonce", lambda: value),
        # A null "to" is a contract creation: the RLP field is empty.
        "tx.to": ("target", lambda: b"" if value is None else _hex(value)),
        "tx.data": ("data", lambda: _hex(value)),
        "tx.value": ("value", lambda: int(value)),
        "tx.accessList": (
            "access_list",
            lambda: [[_hex(row["address"]), []] for row in value],
        ),
    }
    if path in overrides:
        name, convert = overrides[path]
        return _validate(_bundle(base, tx_overrides={name: convert()}))
    if path == "tx.hashMatchesStored":
        return _validate(bundle, attempt=replace(attempt, tx_hash=b"\xff" * 32))
    if path.startswith("pin.contracts."):
        contracts = dict(binding.contracts)
        contracts[path.rsplit(".", 1)[1]] = _hex(value)
        return _validate(bundle, binding=replace(binding, contracts=contracts))
    if path.startswith("pin.roleHolders."):
        role = p.SignerRole(path.split(".")[2])
        role_contracts, holders = dict(binding.role_contracts), dict(binding.role_holders)
        if path.endswith(".contract"):
            role_contracts[role] = value
        else:
            assert value is None
            del holders[role]
        return RelayManifestBinding(
            binding.chain_id,
            binding.deployment_id,
            binding.contracts,
            role_contracts,
            holders,
            binding.lanes,
        )
    if path.startswith("replaces."):
        return _replacement(bundle, path, value)

    # The stored action changes; the signed bytes, lane, fees and provider readback stay.
    mutated = copy.deepcopy(base)
    mutated["stored"][path.split(".", 1)[1]] = value
    changed = _bundle(mutated)[1]
    return _validate(bundle, action=changed)


_EXPECTED = {
    "tx.type": "tx.type",
    "tx.rlp": "rlp|tx[.]",
    "tx.yParity": "tx.signature",
    "tx.r": "tx.signature",
    "tx.s": "tx.signature",
    "tx.recoveredSigner": "tx.fields",
    "tx.chainId": "tx.fields",
    "tx.nonce": "tx.fields",
    "tx.to": "tx.fields",
    "tx.data": "tx.fields",
    "tx.value": "tx.fields",
    "tx.accessList": "tx.access_list",
    "tx.hashMatchesStored": "tx.fields",
    "replaces.nonce": "replacement.identity",
    "replaces.attemptState": "replacement.identity",
    "replaces.to": "replacement.fields",
    "replaces.data": "replacement.fields",
    "replaces.value": "replacement.fields",
    "stored.decision": "validation.failed|decision",
    "stored.actionId": "validation.failed|action",
    "stored.kind": "validation.failed|action|manifest_binding|decision",
    "stored.obligationId": "action.obligation_proof",
}
_READY = [c for c in NEGATIVE["cases"] if c["status"] == "READY" and not _no_readback(c)]


def test_every_case_is_run_or_named_as_not_run():
    cases = NEGATIVE["cases"]
    not_run = [c for c in cases if c["status"] != "READY"]
    no_readback = [c for c in cases if _no_readback(c)]
    assert len(cases) == len(_READY) + len(not_run) + len(no_readback) == 313
    assert {c["mutation"]["path"] for c in not_run} == {
        "tx.gasLimit",
        "tx.maxFeePerGas",
        "tx.maxPriorityFeePerGas",
    }
    assert len(not_run) == 7
    assert {_BASES[c["base"]]["kind"] for c in no_readback} == {
        "BIND",
        "SETTLE",
        "PUBLISH",
    }


@pytest.mark.parametrize("base", _BASES.values(), ids=_BASES)
def test_each_base_is_accepted_before_it_is_mutated(base):
    bundle = _bundle(base)
    if base["id"].startswith("RV-"):
        _replacement(bundle)
    else:
        _validate(bundle)


@pytest.mark.parametrize(
    "case", _READY, ids=lambda c: f"{c['id']}-{c['n']}-{c['mutation']['path']}"
)
def test_negative_case_is_refused_for_the_mutated_property(case):
    path = case["mutation"]["path"]
    if path.startswith("pin.contracts."):
        expected = "manifest_binding"
    elif path.startswith("pin.roleHolders."):
        expected = "binding[.]"
    else:
        expected = _EXPECTED[path]
    with pytest.raises((RelayTransactionValidationError, ChainValueError), match=expected):
        _run(case)
