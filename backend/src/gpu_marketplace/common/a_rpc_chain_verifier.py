from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from Crypto.Hash import keccak

from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationError,
    ManifestValidationResult,
    PinnedPriorManifest,
    ReadinessDisposition,
    load_and_validate_manifest_json,
    load_cabi_artifacts,
)
from gpu_marketplace.common.a_rpc_readonly import (
    BlockRef,
    JsonRpcReadClient,
    RpcErrorKind,
    RpcFailure,
    decode_abi_outputs,
    parse_quantity,
)


class BlockFinalityStatus(StrEnum):
    NOT_ESTABLISHED = "not-established"


@dataclass(frozen=True, slots=True)
class ManifestChainObservation:
    """Observation at a requested block; finality and readiness are not established."""

    chain_id: int
    block: BlockRef
    code_hashes: Mapping[str, str]
    getter_values: Mapping[str, Mapping[str, object]]
    role_members: Mapping[str, Mapping[str, tuple[str, ...]]]
    manifest_matches: bool
    finality_status: BlockFinalityStatus = BlockFinalityStatus.NOT_ESTABLISHED

    @property
    def requested_block(self) -> BlockRef:
        """The selected observation target; it is not asserted finalized."""
        return self.block


def _failure(kind: RpcErrorKind) -> RpcFailure:
    return RpcFailure(kind, attempts=1)


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw(item) for item in value]
    return value


def _keccak256(raw: bytes) -> bytes:
    digest = keccak.new(digest_bits=256)
    digest.update(raw)
    return digest.digest()


def _bytes32(value: object) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", value):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    return bytes.fromhex(value[2:])


def _address(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    return value.lower()


def _normal(value: object, abi_output: Mapping[str, Any]) -> object:
    """Normalize a decoded getter value according to its ABI type."""
    if not isinstance(abi_output, Mapping):
        raise _failure(RpcErrorKind.ABI_DECODE)
    kind = abi_output.get("type")
    if not isinstance(kind, str):
        raise _failure(RpcErrorKind.ABI_DECODE)

    array = re.fullmatch(r"(.+)\[([0-9]*)\]", kind)
    if array:
        if not isinstance(value, (tuple, list)):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        element_kind, fixed_length = array.groups()
        if fixed_length == "0":
            raise _failure(RpcErrorKind.ABI_DECODE)
        if fixed_length and len(value) != int(fixed_length):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        element_output = dict(abi_output)
        element_output["type"] = element_kind
        return tuple(_normal(item, element_output) for item in value)

    if kind == "tuple":
        components = abi_output.get("components")
        if not isinstance(components, Sequence) or isinstance(components, (str, bytes)):
            raise _failure(RpcErrorKind.ABI_DECODE)
        if any(not isinstance(component, Mapping) for component in components):
            raise _failure(RpcErrorKind.ABI_DECODE)
        if not isinstance(value, (tuple, list)) or len(value) != len(components):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        return tuple(_normal(item, component) for item, component in zip(value, components, strict=True))

    if kind == "string":
        if not isinstance(value, str):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        return value

    if kind == "address":
        return _address(value)

    if kind == "bytes" or re.fullmatch(r"bytes[0-9]+", kind):
        if isinstance(value, bytes):
            raw = value
        elif isinstance(value, str) and re.fullmatch(r"0x(?:[0-9a-fA-F]{2})*", value):
            raw = bytes.fromhex(value[2:])
        else:
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        fixed_bytes = re.fullmatch(r"bytes([0-9]+)", kind)
        if fixed_bytes:
            size = int(fixed_bytes.group(1))
            if not 1 <= size <= 32:
                raise _failure(RpcErrorKind.ABI_DECODE)
            if len(raw) != size:
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        return "0x" + raw.hex()

    integer = re.fullmatch(r"(u?)int([0-9]*)", kind)
    if integer:
        is_unsigned = bool(integer.group(1))
        bits = int(integer.group(2) or "256")
        if bits < 8 or bits > 256 or bits % 8:
            raise _failure(RpcErrorKind.ABI_DECODE)
        if isinstance(value, bool) or not isinstance(value, int):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        lower = 0 if is_unsigned else -(1 << (bits - 1))
        upper = (1 << bits) if is_unsigned else (1 << (bits - 1))
        if not lower <= value < upper:
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        return value

    if kind == "bool":
        if type(value) is not bool:
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        return value

    raise _failure(RpcErrorKind.ABI_DECODE)


def _normal_outputs(values: Sequence[object], outputs: Sequence[Mapping[str, Any]]) -> object:
    if (
        not isinstance(values, (tuple, list))
        or not isinstance(outputs, Sequence)
        or isinstance(outputs, (str, bytes))
        or len(values) != len(outputs)
    ):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    if any(not isinstance(output, Mapping) for output in outputs):
        raise _failure(RpcErrorKind.ABI_DECODE)
    normalized = tuple(_normal(value, output) for value, output in zip(values, outputs, strict=True))
    return normalized[0] if len(normalized) == 1 else normalized


def _normal_expected_output(value: object, outputs: Sequence[Mapping[str, Any]]) -> object:
    if len(outputs) == 1:
        values = (value,)
    elif isinstance(value, (tuple, list)):
        values = value
    else:
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    return _normal_outputs(values, outputs)


def _method_artifacts(contract: str, name: str) -> tuple[bytes, Mapping[str, Any]]:
    artifacts = load_cabi_artifacts()
    abi = artifacts.abis.get(contract, ())
    entries = [entry for entry in abi if entry.get("type") == "function" and entry.get("name") == name]
    signatures = artifacts.signatures["contracts"][contract]["functions"]
    selectors = [entry["selector"] for entry in signatures if entry["signature"].split("(", 1)[0] == name]
    if len(entries) != 1 or len(selectors) != 1:
        raise _failure(RpcErrorKind.ABI_DECODE)
    return bytes.fromhex(selectors[0][2:]), entries[0]


def _encode_has_role(role_id: bytes, account: str) -> bytes:
    if len(role_id) != 32:
        raise _failure(RpcErrorKind.ABI_DECODE)
    holder = _address(account)
    return role_id + bytes(12) + bytes.fromhex(holder[2:])


async def _call_getter(
    client: JsonRpcReadClient,
    contract: str,
    address: str,
    name: str,
    block: BlockRef,
    *,
    arguments: bytes = b"",
) -> tuple[object, ...]:
    selector, abi = _method_artifacts(contract, name)
    raw = await client.eth_call(address, selector + arguments, block)
    return decode_abi_outputs(abi["outputs"], raw)


def _expected_getters(manifest: Mapping[str, Any], contract: str) -> dict[str, object]:
    record = manifest["contracts"][contract]
    governance = record["governanceState"]
    deployment_id = manifest["deploymentId"]
    if contract == "ComputeToken" and record.get("reused"):
        deployment_id = record["provenance"]["constructorArgs"]["deploymentId_"]
    expected: dict[str, object] = {
        "deploymentId": deployment_id,
        "defaultAdmin": governance["defaultAdmin"],
        "defaultAdminDelay": governance["defaultAdminDelaySeconds"],
    }
    pending_admin = governance["pendingDefaultAdmin"]
    expected["pendingDefaultAdmin"] = (
        (pending_admin["newAdmin"], pending_admin["acceptSchedule"])
        if pending_admin is not None
        else ("0x" + "00" * 20, 0)
    )
    pending_delay = governance["pendingDefaultAdminDelay"]
    expected["pendingDefaultAdminDelay"] = (
        (pending_delay["newDelaySeconds"], pending_delay["effectSchedule"])
        if pending_delay is not None
        else (0, 0)
    )
    config = manifest["config"]
    if contract == "ComputeToken":
        token = config["token"]
        faucet = config["faucet"]
        expected.update(
            {
                "name": token["name"],
                "symbol": token["symbol"],
                "decimals": token["decimals"],
                "cap": int(token["supplyCapBaseUnits"]),
                "claimAmount": int(faucet["claimAmountBaseUnits"]),
                "dailyCap": int(faucet["dailyCapBaseUnits"]),
            }
        )
    elif contract == "JobEscrow":
        escrow = config["escrow"]
        expected.update(
            {
                "token": escrow["token"],
                "registry": escrow["registry"],
                "maxQuoteTtl": escrow["maxQuoteTtlSeconds"],
                "quoteTypeHash": manifest["eip712"]["quoteTypeHash"],
            }
        )
    elif contract == "ResultAnchor":
        expected["supportedSchemeVersion"] = manifest["commitment"]["schemeVersion"]
    return expected


def _expected_role_members(manifest: Mapping[str, Any]) -> dict[str, dict[str, set[str]]]:
    expected: dict[str, dict[str, set[str]]] = {name: {} for name in manifest["contracts"]}
    for row in manifest["roles"]:
        expected[row["contract"]].setdefault(row["role"], set()).add(_address(row["holder"]))
    for row in manifest["quoteSigners"]["outgoing"]:
        expected["JobEscrow"].setdefault("QUOTE_SIGNER_ROLE", set()).add(_address(row["address"]))
    return expected


def _event_topics(contract: str) -> tuple[str, str]:
    artifacts = load_cabi_artifacts()
    events = artifacts.signatures["contracts"][contract]["events"]
    topics: dict[str, str] = {}
    for event in events:
        if event["signature"] in {"RoleGranted(bytes32,address,address)", "RoleRevoked(bytes32,address,address)"}:
            topics[event["signature"].split("(", 1)[0]] = event["topic0"].lower()
    try:
        return topics["RoleGranted"], topics["RoleRevoked"]
    except KeyError:
        raise _failure(RpcErrorKind.ABI_DECODE) from None


def _parse_log(log: Mapping[str, object], address: str, role_names: Mapping[str, str], granted_topic: str, revoked_topic: str) -> tuple[int, int, int, str, str, bool, str]:
    topics = log.get("topics")
    if (
        log.get("removed") is not False
        or _address(log.get("address")) != address.lower()
        or not isinstance(topics, list)
        or len(topics) != 4
        or not isinstance(log.get("data"), str)
        or log["data"] != "0x"
    ):
        raise _failure(RpcErrorKind.MALFORMED)
    topic_values = [_bytes32(item) for item in topics]
    event0 = "0x" + topic_values[0].hex()
    if event0 == granted_topic:
        granted = True
    elif event0 == revoked_topic:
        granted = False
    else:
        raise _failure(RpcErrorKind.MALFORMED)
    role_id = "0x" + topic_values[1].hex()
    role_name = role_names.get(role_id)
    if role_name is None or any(topic_values[2][:12]) or any(topic_values[3][:12]):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    account = "0x" + topic_values[2][12:].hex()
    block_number = parse_quantity(log.get("blockNumber"))
    transaction_index = parse_quantity(log.get("transactionIndex"))
    log_index = parse_quantity(log.get("logIndex"))
    block_hash = log.get("blockHash")
    if not isinstance(block_hash, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", block_hash):
        raise _failure(RpcErrorKind.MALFORMED)
    return block_number, transaction_index, log_index, role_name, account, granted, block_hash.lower()


async def _replay_roles(
    client: JsonRpcReadClient,
    manifest: Mapping[str, Any],
    contract: str,
    block: BlockRef,
    max_role_events: int,
) -> dict[str, tuple[str, ...]]:
    artifacts = load_cabi_artifacts()
    record = manifest["contracts"][contract]
    address = _address(record["address"])
    deploy_block = record["provenance"]["deployBlock"]
    if deploy_block > block.number:
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    granted_topic, revoked_topic = _event_topics(contract)
    logs = await client.get_logs(
        {
            "address": address,
            "fromBlock": hex(deploy_block),
            "toBlock": hex(block.number),
            "topics": [[granted_topic, revoked_topic]],
        }
    )
    if len(logs) > max_role_events:
        raise _failure(RpcErrorKind.RESOURCE_LIMIT)
    role_names = {
        value.lower(): name for name, value in artifacts.signatures["roleIds"].items()
    }
    parsed = [_parse_log(log, address, role_names, granted_topic, revoked_topic) for log in logs]
    if any(item[0] < deploy_block or item[0] > block.number for item in parsed):
        raise _failure(RpcErrorKind.BLOCK_IDENTITY)
    parsed.sort(key=lambda item: item[:3])
    positions = [(item[0], item[1], item[2]) for item in parsed]
    if len(set(positions)) != len(positions):
        raise _failure(RpcErrorKind.MALFORMED)
    event_blocks = sorted({item[0] for item in parsed})
    for event_block in event_blocks:
        observed = block if event_block == block.number else await client.get_block_by_number(event_block)
        if any(item[0] == event_block and item[6] != observed.block_hash for item in parsed):
            raise _failure(RpcErrorKind.BLOCK_IDENTITY)
    members: dict[str, set[str]] = {}
    for _, _, _, role_name, account, granted, _ in parsed:
        role_set = members.setdefault(role_name, set())
        if granted:
            if account in role_set:
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
            role_set.add(account)
        else:
            if account not in role_set:
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
            role_set.remove(account)
    expected = _expected_role_members(manifest)[contract]
    role_names_to_check = set(expected) | set(members)
    normalized_expected = {role: set(values) for role, values in expected.items()}
    for role in role_names_to_check:
        replayed = members.get(role, set())
        if replayed != normalized_expected.get(role, set()):
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    for role in sorted(role_names_to_check):
        role_id_text = artifacts.signatures["roleIds"].get(role)
        if not isinstance(role_id_text, str):
            raise _failure(RpcErrorKind.ABI_DECODE)
        role_id = _bytes32(role_id_text)
        for account in sorted(members.get(role, set()) | normalized_expected.get(role, set())):
            observed = await _call_getter(
                client,
                contract,
                address,
                "hasRole",
                block,
                arguments=_encode_has_role(role_id, account),
            )
            if observed != (True,):
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    return {role: tuple(sorted(values)) for role, values in sorted(members.items()) if values}




def _domain_separator(name: str, version: str, chain_id: int, contract_address: str) -> bytes:
    type_hash = _keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
    encoded = (
        type_hash
        + _keccak256(name.encode("utf-8"))
        + _keccak256(version.encode("utf-8"))
        + chain_id.to_bytes(32, "big")
        + bytes(12)
        + bytes.fromhex(contract_address[2:])
    )
    return _keccak256(encoded)


async def verify_manifest_snapshot(
    client: JsonRpcReadClient,
    result: ManifestValidationResult,
    *,
    block_number: int,
    max_role_events: int,
    prior_manifests: Mapping[str, PinnedPriorManifest] | None = None,
) -> ManifestChainObservation:
    """Verify C-ABI evidence at a requested block, without claiming finality or readiness.

    The block hash is checked before and after observation. This detects an observed
    identity change, but does not establish consensus finality.
    """
    if (
        not isinstance(result, ManifestValidationResult)
        or result.purpose is not ManifestPurpose.ANVIL_VERIFICATION
        or result.readiness is ReadinessDisposition.NEVER_READY
    ):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    if isinstance(max_role_events, bool) or not isinstance(max_role_events, int) or max_role_events <= 0:
        raise ValueError("max_role_events must be an explicit positive integer")
    try:
        checked = load_and_validate_manifest_json(
            json.dumps(_thaw(result.manifest), separators=(",", ":")),
            purpose=ManifestPurpose.ANVIL_VERIFICATION,
            prior_manifests=prior_manifests,
        )
    except (ManifestValidationError, TypeError, ValueError):
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH) from None
    manifest = checked.manifest
    if manifest.get("manifestClass") != "anvil-verification" or manifest.get("chainId") != 31337:
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    chain_id = await client.get_chain_id()
    if chain_id != manifest["chainId"]:
        raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
    block = await client.get_block_by_number(block_number)
    artifacts = load_cabi_artifacts()
    contracts = manifest["contracts"]
    code_hashes: dict[str, str] = {}
    getter_values: dict[str, Mapping[str, object]] = {}
    role_members: dict[str, Mapping[str, tuple[str, ...]]] = {}
    for contract in ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"):
        record = contracts[contract]
        address = _address(record["address"])
        code = await client.get_code(address, block)
        code_hash = "0x" + _keccak256(code).hex()
        expected_hash = record["provenance"]["build"]["runtimeBytecodeKeccak256"].lower()
        if not code or code_hash != expected_hash:
            raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
        code_hashes[contract] = code_hash
        observed_getters: dict[str, object] = {}
        for name, expected in _expected_getters(manifest, contract).items():
            observed = await _call_getter(client, contract, address, name, block)
            _, getter_abi = _method_artifacts(contract, name)
            outputs = getter_abi.get("outputs")
            if not isinstance(outputs, Sequence) or isinstance(outputs, (str, bytes)):
                raise _failure(RpcErrorKind.ABI_DECODE)
            normalized = _normal_outputs(observed, outputs)
            if normalized != _normal_expected_output(expected, outputs):
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
            observed_getters[name] = normalized
        if contract == "JobEscrow":
            domain = await _call_getter(client, contract, address, "eip712Domain", block)
            _, domain_abi = _method_artifacts(contract, "eip712Domain")
            domain_outputs = domain_abi.get("outputs")
            if not isinstance(domain_outputs, Sequence) or isinstance(domain_outputs, (str, bytes)):
                raise _failure(RpcErrorKind.ABI_DECODE)
            fields, name, version, observed_chain, verifying, salt, extensions = domain
            if (
                fields != b"\x0f"
                or name != manifest["eip712"]["name"]
                or version != manifest["eip712"]["version"]
                or observed_chain != manifest["chainId"]
                or _address(verifying) != address
                or salt != bytes(32)
                or extensions != ()
            ):
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
            domain_hash = "0x" + _domain_separator(name, version, observed_chain, address).hex()
            if domain_hash != manifest["eip712"]["domainSeparator"].lower():
                raise _failure(RpcErrorKind.CONTRACT_MISMATCH)
            observed_getters["eip712Domain"] = _normal_outputs(domain, domain_outputs)
            observed_getters["domainSeparator"] = domain_hash
        getter_values[contract] = MappingProxyType(observed_getters)
        role_members[contract] = MappingProxyType(
            await _replay_roles(client, manifest, contract, block, max_role_events)
        )
    rechecked_block = await client.get_block_by_number(block_number)
    if rechecked_block != block:
        raise _failure(RpcErrorKind.BLOCK_IDENTITY)
    return ManifestChainObservation(
        chain_id=chain_id,
        block=block,
        code_hashes=MappingProxyType(code_hashes),
        getter_values=MappingProxyType(getter_values),
        role_members=MappingProxyType(role_members),
        manifest_matches=True,
    )
