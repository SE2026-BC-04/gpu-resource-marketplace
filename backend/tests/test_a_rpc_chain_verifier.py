from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from Crypto.Hash import keccak

from gpu_marketplace.common.a_rpc_chain_verifier import verify_manifest_snapshot
from gpu_marketplace.common.a_rpc_manifest import ManifestPurpose, load_and_validate_manifest_json, load_cabi_artifacts
from gpu_marketplace.common.a_rpc_readonly import BlockRef, JsonRpcReadClient, RpcErrorKind, RpcFailure, RpcPolicy

FIXTURE = Path(__file__).parent / "fixtures" / "a02a" / "manifest_synthetic_anvil_verification.json"
CODE = bytes.fromhex("6001600055")
ZERO_ADDRESS = "0x" + "00" * 20
ZERO_BYTES32 = "0x" + "00" * 32


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _keccak(data: bytes) -> str:
    digest = keccak.new(digest_bits=256)
    digest.update(data)
    return "0x" + digest.hexdigest()


def _manifest() -> Any:
    raw = json.loads(FIXTURE.read_text())
    for contract in raw["contracts"].values():
        contract["provenance"]["build"]["runtimeBytecodeKeccak256"] = _keccak(CODE)
    return load_and_validate_manifest_json(
        json.dumps(raw), purpose=ManifestPurpose.ANVIL_VERIFICATION
    )


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def _encode(outputs: list[dict[str, Any]], values: tuple[object, ...]) -> bytes:
    head_size = 32 * len(outputs)
    head: list[bytes] = []
    tail = bytearray()
    for output, value in zip(outputs, values, strict=True):
        kind = output["type"]
        if kind == "string":
            data = str(value).encode()
            padded = data + bytes((-len(data)) % 32)
            encoded = _word(len(data)) + padded
            head.append(_word(head_size + len(tail)))
            tail.extend(encoded)
        elif kind == "uint256[]":
            items = tuple(value)  # type: ignore[arg-type]
            encoded = _word(len(items)) + b"".join(_word(item) for item in items)
            head.append(_word(head_size + len(tail)))
            tail.extend(encoded)
        elif kind == "address":
            head.append(bytes(12) + bytes.fromhex(str(value)[2:]))
        elif kind == "bool":
            head.append(_word(1 if value else 0))
        elif kind.startswith("bytes"):
            data = value if isinstance(value, bytes) else bytes.fromhex(str(value)[2:])
            head.append(data.ljust(32, bytes(1)))
        else:
            head.append(_word(int(value)))
    return b"".join(head) + bytes(tail)


def _rpc_fixture(
    result: Any,
    *,
    chain_id: int = 31337,
    getter_override: tuple[str, str, object] | None = None,
    bad_code: bool = False,
    role_has_role_override: bool | None = None,
    role_log_block_hash_override: str | None = None,
) -> tuple[httpx.MockTransport, list[dict[str, Any]], str]:
    manifest = result.manifest
    artifacts = load_cabi_artifacts()
    calls: list[dict[str, Any]] = []
    block_number = 5
    block_hash = "0x" + "ab" * 32
    addresses = {record["address"].lower(): name for name, record in manifest["contracts"].items()}
    role_names = {value.lower(): name for name, value in artifacts.signatures["roleIds"].items()}
    role_topics = {
        "RoleGranted": "0x2f8788117e7eff1d82e926ec794901d17c78024a50270940304540a733656f0d",
        "RoleRevoked": "0xf6391f5c32d9c69d2a47ea670b442974b53935d1edc7fd64eb21e047a839171b",
    }
    role_members: dict[str, dict[str, set[str]]] = {name: {} for name in manifest["contracts"]}
    for row in manifest["roles"]:
        role_members[row["contract"]].setdefault(row["role"], set()).add(row["holder"].lower())
    for row in manifest["quoteSigners"]["outgoing"]:
        role_members["JobEscrow"].setdefault("QUOTE_SIGNER_ROLE", set()).add(row["address"].lower())
    functions = {}
    for contract_name, contract in artifacts.signatures["contracts"].items():
        functions[contract_name] = {
            item["selector"].lower(): item["signature"].split("(", 1)[0]
            for item in contract["functions"]
        }

    def hash_for(number: int) -> str:
        return block_hash if number == block_number else "0x" + f"{number:064x}"

    def role_logs(contract_name: str) -> list[dict[str, Any]]:
        record = manifest["contracts"][contract_name]
        logs = []
        for index, row in enumerate(manifest["roles"]):
            if row["contract"] != contract_name:
                continue
            role_id = artifacts.signatures["roleIds"][row["role"]].lower()
            deploy_block = record["provenance"]["deployBlock"]
            logs.append(
                {
                    "address": record["address"],
                    "topics": [
                        role_topics["RoleGranted"],
                        role_id,
                        "0x" + "00" * 12 + row["holder"][2:].lower(),
                        "0x" + "00" * 12 + ZERO_ADDRESS[2:],
                    ],
                    "data": "0x",
                    "blockNumber": hex(deploy_block),
                    "blockHash": role_log_block_hash_override or hash_for(deploy_block),
                    "transactionIndex": "0x0",
                    "logIndex": hex(index),
                }
            )
        return logs

    def getter_values(contract_name: str, name: str) -> tuple[object, ...]:
        record = manifest["contracts"][contract_name]
        governance = record["governanceState"]
        config = manifest["config"]
        values: dict[str, tuple[object, ...]] = {
            "deploymentId": (manifest["deploymentId"],),
            "name": (config["token"]["name"],),
            "symbol": (config["token"]["symbol"],),
            "decimals": (config["token"]["decimals"],),
            "cap": (int(config["token"]["supplyCapBaseUnits"]),),
            "claimAmount": (int(config["faucet"]["claimAmountBaseUnits"]),),
            "dailyCap": (int(config["faucet"]["dailyCapBaseUnits"]),),
            "token": (config["escrow"]["token"],),
            "registry": (config["escrow"]["registry"],),
            "maxQuoteTtl": (config["escrow"]["maxQuoteTtlSeconds"],),
            "quoteTypeHash": (manifest["eip712"]["quoteTypeHash"],),
            "supportedSchemeVersion": (manifest["commitment"]["schemeVersion"],),
            "defaultAdmin": (governance["defaultAdmin"],),
            "defaultAdminDelay": (governance["defaultAdminDelaySeconds"],),
            "pendingDefaultAdmin": (ZERO_ADDRESS, 0),
            "pendingDefaultAdminDelay": (0, 0),
        }
        if name == "eip712Domain":
            return (
                b"\x0f",
                manifest["eip712"]["name"],
                manifest["eip712"]["version"],
                manifest["chainId"],
                manifest["contracts"]["JobEscrow"]["address"],
                bytes(32),
                (),
            )
        if name == "hasRole":
            return ()
        value = values[name]
        if getter_override and getter_override[:2] == (contract_name, name):
            value = (getter_override[2],)
        return value

    async def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        method = payload["method"]
        params = payload["params"]
        if method == "eth_chainId":
            value: object = hex(chain_id)
        elif method == "eth_getBlockByNumber":
            number = int(params[0], 16)
            value = {"number": params[0], "hash": hash_for(number), "transactions": []}
        elif method == "eth_getCode":
            value = "0x6001600054" if bad_code else "0x" + CODE.hex()
        elif method == "eth_getLogs":
            contract_name = addresses[params[0]["address"].lower()]
            value = role_logs(contract_name)
        elif method == "eth_call":
            target = params[0]["to"].lower()
            contract_name = addresses[target]
            data = bytes.fromhex(params[0]["data"][2:])
            selector = "0x" + data[:4].hex()
            function_name = functions[contract_name][selector]
            if function_name == "hasRole":
                role_id = "0x" + data[4:36].hex()
                role_name = role_names.get(role_id)
                account = "0x" + data[48:68].hex()
                observed = bool(role_name and account in role_members[contract_name].get(role_name, set()))
                if role_has_role_override is not None:
                    observed = role_has_role_override
                value = (observed,)
            else:
                value = getter_values(contract_name, function_name)
            abi = next(
                entry
                for entry in artifacts.abis[contract_name]
                if entry.get("type") == "function" and entry.get("name") == function_name
            )
            value = "0x" + _encode(abi["outputs"], value).hex()
        else:
            raise AssertionError(f"unexpected JSON-RPC method: {method}")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": value})

    return httpx.MockTransport(handle), calls, block_hash


def _policy() -> RpcPolicy:
    return RpcPolicy(
        connect_timeout_seconds=0.25,
        read_timeout_seconds=0.5,
        write_timeout_seconds=0.5,
        pool_timeout_seconds=0.25,
        max_attempts=2,
        max_in_flight=3,
        max_response_bytes=256 * 1024,
        max_request_bytes=4096,
        retry_delay_seconds=0,
    )


@pytest.mark.anyio
async def test_manifest_snapshot_reads_all_contracts_and_roles_at_one_exact_block_hash() -> None:
    result = _manifest()
    transport, calls, block_hash = _rpc_fixture(result)

    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        observed = await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)

    assert observed.chain_id == 31337
    assert observed.block == BlockRef(number=5, block_hash=block_hash)
    assert observed.manifest_matches is True
    assert set(observed.code_hashes) == set(result.manifest["contracts"])
    assert set(observed.getter_values) == set(result.manifest["contracts"])
    assert "ready" not in {field.name for field in observed.__dataclass_fields__.values()}
    assert all(call["method"] in {"eth_chainId", "eth_getBlockByNumber", "eth_getCode", "eth_call", "eth_getLogs"} for call in calls)
    pinned = [call for call in calls if call["method"] in {"eth_getCode", "eth_call"}]
    assert pinned and all(call["params"][1] == {"blockHash": block_hash, "requireCanonical": True} for call in pinned)


@pytest.mark.anyio
async def test_chain_mismatch_stops_before_code_or_getter_reads() -> None:
    result = _manifest()
    transport, calls, _ = _rpc_fixture(result, chain_id=1)

    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)

    assert raised.value.kind is RpcErrorKind.CONTRACT_MISMATCH
    assert [call["method"] for call in calls] == ["eth_chainId"]


@pytest.mark.anyio
async def test_code_hash_or_configuration_mismatch_fails_closed() -> None:
    result = _manifest()
    transport, calls, _ = _rpc_fixture(result, bad_code=True)

    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)
    assert raised.value.kind is RpcErrorKind.CONTRACT_MISMATCH
    assert not any(call["method"] == "eth_call" for call in calls)

    result = _manifest()
    transport, _, _ = _rpc_fixture(result, getter_override=("ComputeToken", "name", "changed"))
    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)
    assert raised.value.kind is RpcErrorKind.CONTRACT_MISMATCH


@pytest.mark.anyio
async def test_role_reconciliation_requires_bounded_event_history_and_non_fixture_manifest() -> None:
    result = _manifest()
    transport, _, _ = _rpc_fixture(result)
    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=1)
    assert raised.value.kind is RpcErrorKind.RESOURCE_LIMIT

    fixture = load_and_validate_manifest_json(
        (Path(__file__).parent / "fixtures" / "a02a" / "manifest_fixture_anvil.json").read_text(),
        purpose=ManifestPurpose.FIXTURE,
    )
    transport, calls, _ = _rpc_fixture(fixture)
    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, fixture, block_number=5, max_role_events=64)
    assert raised.value.kind is RpcErrorKind.CONTRACT_MISMATCH
    assert calls == []

@pytest.mark.anyio
async def test_replayed_role_state_must_match_contract_has_role_at_exact_block() -> None:
    result = _manifest()
    transport, calls, _ = _rpc_fixture(result, role_has_role_override=False)

    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)

    assert raised.value.kind is RpcErrorKind.CONTRACT_MISMATCH
    assert any(call["method"] == "eth_call" for call in calls)


@pytest.mark.anyio
async def test_role_log_from_a_different_block_hash_fails_closed() -> None:
    result = _manifest()
    transport, _, _ = _rpc_fixture(result, role_log_block_hash_override="0x" + "cd" * 32)

    async with JsonRpcReadClient("http://rpc.invalid", _policy(), transport=transport) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await verify_manifest_snapshot(rpc, result, block_number=5, max_role_events=64)

    assert raised.value.kind is RpcErrorKind.BLOCK_IDENTITY
