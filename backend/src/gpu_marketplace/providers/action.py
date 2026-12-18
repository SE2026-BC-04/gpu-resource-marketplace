"""Pure frozen-ABI construction of the four ``GPURegistry`` provider actions (TV3; #295 packet section 8, item 4).

It reads only the bundled C-ABI artifacts: no database, key, RPC or lock, and it decides nothing.

* Calls and argument order come from the bundled ABI, whose bytes must match the hash in ``signatures.json``.
* ``expected_digest``: ``SIGNING.md`` section 8, over every argument except ``actionId``.
* ``business_id`` is the provider reference; ``obligation_id`` is the registration row id (#295).
"""

from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from uuid import UUID

from Crypto.Hash import keccak

from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import MAX_BIGINT, DeploymentKey, require, require_bytes, require_int
from gpu_marketplace.providers.ports import ProviderKind

_CONTRACT = "GPURegistry"
_CALLS = {
    ProviderKind.REGISTER: ("registerProvider", ActionKind.REGISTER_PROVIDER),
    ProviderKind.UPDATE: ("updateProvider", ActionKind.UPDATE_PROVIDER),
    ProviderKind.DEACTIVATE: ("deactivateProvider", ActionKind.DEACTIVATE_PROVIDER),
    ProviderKind.REACTIVATE: ("reactivateProvider", ActionKind.REACTIVATE_PROVIDER),
}


def _read_bundled(name: str) -> bytes:
    return files("gpu_marketplace.common.cabi_manifest").joinpath("abi", name).read_bytes()


def _keccak256(raw: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=raw).digest()


def _load_calls() -> dict[ProviderKind, tuple[bytes, tuple[tuple[str, str], ...]]]:
    """Per kind, the selector and the ``(name, type)`` arguments from the hash-checked ABI."""
    raw = _read_bundled(f"{_CONTRACT}.abi.json")
    recorded = json.loads(_read_bundled("signatures.json"))["contracts"][_CONTRACT]["abiSha256"]
    require("0x" + hashlib.sha256(raw).hexdigest() == recorded, "abi")
    functions = {row["name"]: row["inputs"] for row in json.loads(raw) if row["type"] == "function"}
    calls = {}
    for kind, (name, _) in _CALLS.items():
        arguments = tuple((item["name"], item["type"]) for item in functions[name])
        signature = f"{name}({','.join(type_ for _, type_ in arguments)})"
        calls[kind] = (_keccak256(signature.encode("ascii"))[:4], arguments)
    return calls


def _word(type_: str, value: bytes | int) -> bytes:
    """One static ABI word. Only the types these four calls have are encoded; another type is refused."""
    if type_ == "bytes32":
        return value
    if type_ == "address":
        return value.rjust(32, b"\x00")
    require(type_ == "uint64", "abi")
    return value.to_bytes(32, "big")


class ProviderActionBuilder:
    """Actions against one manifest-pinned ``GPURegistry`` deployment."""

    def __init__(self, registry: DeploymentKey) -> None:
        require(isinstance(registry, DeploymentKey), "registry")
        self._registry = registry
        self._calls = _load_calls()

    def build(
        self,
        kind: ProviderKind,
        *,
        provider_ref: bytes,
        wallet: bytes | None,
        expected_version: int,
        action_id: bytes,
        obligation_id: UUID,
    ) -> NewAction:
        """``expected_version`` is 0 exactly for a registration; ``wallet`` is absent exactly for a deactivation."""
        require(isinstance(kind, ProviderKind), "kind")
        require_bytes(provider_ref, 32, "provider_ref", nonzero=True)
        require_bytes(action_id, 32, "action_id", nonzero=True)
        require(isinstance(obligation_id, UUID), "obligation_id")
        if kind is ProviderKind.REGISTER:
            require(type(expected_version) is int and expected_version == 0, "expected_version")
        else:
            require_int(expected_version, "expected_version", minimum=1, maximum=MAX_BIGINT)
        if kind is ProviderKind.DEACTIVATE:
            require(wallet is None, "wallet")
        else:
            require_bytes(wallet, 20, "wallet", nonzero=True)

        selector, arguments = self._calls[kind]
        values = {"ref": provider_ref, "wallet": wallet, "expectedVersion": expected_version, "actionId": action_id}
        words = [(name, _word(type_, values[name])) for name, type_ in arguments]
        digest = _keccak256(
            _keccak256(b"FOXISM:ACTION:V1")
            + self._registry.deployment_id
            + self._registry.contract.rjust(32, b"\x00")
            + selector.ljust(32, b"\x00")
            + b"".join(word for name, word in words if name != "actionId")
        )
        return NewAction(
            deployment=self._registry,
            action_id=action_id,
            kind=_CALLS[kind][1],
            selector=selector,
            calldata=selector + b"".join(word for _, word in words),
            decision=None,
            expected_digest=digest,
            business_id=provider_ref,
            obligation_id=obligation_id,
        )
