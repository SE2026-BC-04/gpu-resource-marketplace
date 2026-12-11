from __future__ import annotations

import asyncio
import itertools
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx


class RpcErrorKind(StrEnum):
    TRANSPORT = "transport"
    TIMEOUT = "timeout"
    RPC = "rpc"
    MALFORMED = "malformed_response"
    BLOCK_IDENTITY = "block_identity"
    ABI_DECODE = "abi_decode"
    CONTRACT_MISMATCH = "contract_mismatch"
    RESOURCE_LIMIT = "resource_limit"


class RpcMethod(StrEnum):
    """The complete method allowlist. Mutating/signing JSON-RPC is absent."""

    CHAIN_ID = "eth_chainId"
    BLOCK_BY_NUMBER = "eth_getBlockByNumber"
    CODE = "eth_getCode"
    CALL = "eth_call"
    LOGS = "eth_getLogs"


class RpcFailure(RuntimeError):
    """Sanitized failure; endpoint and provider response details are never exposed."""

    def __init__(
        self,
        kind: RpcErrorKind,
        *,
        attempts: int,
        rpc_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        self.kind = kind
        self.attempts = attempts
        self.rpc_code = rpc_code
        self.retryable = retryable
        super().__init__(f"Read-only JSON-RPC operation failed ({kind.value}).")


@dataclass(frozen=True, slots=True)
class RpcPolicy:
    connect_timeout_seconds: float
    read_timeout_seconds: float
    write_timeout_seconds: float
    pool_timeout_seconds: float
    operation_timeout_seconds: float
    max_attempts: int
    max_in_flight: int
    max_response_bytes: int
    max_request_bytes: int
    retry_delay_seconds: float

    def __post_init__(self) -> None:
        for name in (
            "connect_timeout_seconds",
            "read_timeout_seconds",
            "write_timeout_seconds",
            "pool_timeout_seconds",
            "operation_timeout_seconds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be an explicit finite positive number")
        for name in ("max_attempts", "max_in_flight", "max_response_bytes", "max_request_bytes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be an explicit positive integer")
        delay = self.retry_delay_seconds
        if isinstance(delay, bool) or not isinstance(delay, (int, float)) or not math.isfinite(delay) or delay < 0:
            raise ValueError("retry_delay_seconds must be an explicit finite non-negative number")


@dataclass(frozen=True, slots=True)
class BlockRef:
    number: int
    block_hash: str

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int) or self.number < 0:
            raise ValueError("block number must be a non-negative integer")
        if not isinstance(self.block_hash, str) or not re.fullmatch(r"0x[0-9a-fA-F]{64}", self.block_hash):
            raise ValueError("block hash must be an exact 32-byte hex value")
        object.__setattr__(self, "block_hash", self.block_hash.lower())

    @property
    def eip1898(self) -> dict[str, object]:
        return {"blockHash": self.block_hash, "requireCanonical": True}


_QUANTITY = re.compile(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)\Z")
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\Z")
_HEX_DATA = re.compile(r"0x(?:[0-9a-fA-F]{2})*\Z")


def parse_quantity(value: object) -> int:
    if not isinstance(value, str) or not _QUANTITY.fullmatch(value):
        raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
    return int(value[2:], 16)


def _strict_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def constant(_: str) -> Any:
        raise ValueError("non-standard JSON number")

    return json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=pairs, parse_constant=constant)


class JsonRpcReadClient:
    """Bounded, read-only JSON-RPC client. It has no signing or transaction API."""

    def __init__(
        self,
        endpoint: str,
        policy: RpcPolicy,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        parsed = httpx.URL(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.host or parsed.username or parsed.password:
            raise ValueError("RPC endpoint must be an absolute HTTP(S) URL without user information")
        self._endpoint = endpoint
        self._policy = policy
        self._sleep = sleep
        self._ids = itertools.count(1)
        self._semaphore = asyncio.Semaphore(policy.max_in_flight)
        timeout = httpx.Timeout(
            connect=policy.connect_timeout_seconds,
            read=policy.read_timeout_seconds,
            write=policy.write_timeout_seconds,
            pool=policy.pool_timeout_seconds,
        )
        limits = httpx.Limits(
            max_connections=policy.max_in_flight,
            max_keepalive_connections=policy.max_in_flight,
        )
        self._client = httpx.AsyncClient(timeout=timeout, limits=limits, transport=transport)

    async def __aenter__(self) -> JsonRpcReadClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(self, method: RpcMethod, params: Sequence[object]) -> object:
        if not isinstance(method, RpcMethod):
            raise ValueError("JSON-RPC method is not in the read-only allowlist")
        if not isinstance(params, (list, tuple)):
            raise ValueError("JSON-RPC parameters must be an ordered sequence")
        request_id = next(self._ids)
        body = {"jsonrpc": "2.0", "id": request_id, "method": method.value, "params": list(params)}
        try:
            body_bytes = json.dumps(
                body,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=0) from None
        if len(body_bytes) > self._policy.max_request_bytes:
            raise RpcFailure(RpcErrorKind.RESOURCE_LIMIT, attempts=0)
        attempts_started = 0
        try:
            async with asyncio.timeout(self._policy.operation_timeout_seconds):
                last: RpcFailure | None = None
                for attempt in range(1, self._policy.max_attempts + 1):
                    try:
                        async with self._semaphore:
                            attempts_started = attempt
                            return await self._send_once(body_bytes, request_id)
                    except RpcFailure as exc:
                        last = exc
                        if not exc.retryable or attempt >= self._policy.max_attempts:
                            raise RpcFailure(exc.kind, attempts=attempt, rpc_code=exc.rpc_code) from None
                    except httpx.TimeoutException:
                        last = RpcFailure(RpcErrorKind.TIMEOUT, attempts=attempt, retryable=True)
                        if attempt >= self._policy.max_attempts:
                            raise RpcFailure(RpcErrorKind.TIMEOUT, attempts=attempt) from None
                    except httpx.RequestError:
                        last = RpcFailure(RpcErrorKind.TRANSPORT, attempts=attempt, retryable=True)
                        if attempt >= self._policy.max_attempts:
                            raise RpcFailure(RpcErrorKind.TRANSPORT, attempts=attempt) from None
                    except (TypeError, ValueError):
                        raise RpcFailure(RpcErrorKind.MALFORMED, attempts=attempt) from None
                    if self._policy.retry_delay_seconds:
                        await self._sleep(self._policy.retry_delay_seconds)
                assert last is not None
                raise RpcFailure(last.kind, attempts=self._policy.max_attempts, rpc_code=last.rpc_code) from None
        except TimeoutError:
            raise RpcFailure(RpcErrorKind.TIMEOUT, attempts=attempts_started) from None

    async def _send_once(self, body: bytes, request_id: int) -> object:
        async with self._client.stream("POST", self._endpoint, content=body, headers={"content-type": "application/json"}) as response:
            status = response.status_code
            if status == 429 or 500 <= status <= 599:
                raise RpcFailure(RpcErrorKind.TRANSPORT, attempts=1, retryable=True)
            if status < 200 or status >= 300:
                raise RpcFailure(RpcErrorKind.TRANSPORT, attempts=1)
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    if int(declared) > self._policy.max_response_bytes:
                        raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
                except ValueError:
                    raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1) from None
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > self._policy.max_response_bytes:
                    raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
                chunks.append(chunk)
        try:
            payload = _strict_json(b"".join(chunks))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1) from None
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        if type(payload.get("id")) is not int or payload["id"] != request_id:
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        has_result = "result" in payload
        has_error = "error" in payload
        if has_result == has_error:
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        if has_error:
            error = payload["error"]
            if (
                not isinstance(error, dict)
                or type(error.get("code")) is not int
                or not isinstance(error.get("message"), str)
            ):
                raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
            raise RpcFailure(RpcErrorKind.RPC, attempts=1, rpc_code=error["code"])
        return payload["result"]

    async def get_chain_id(self) -> int:
        return parse_quantity(await self.request(RpcMethod.CHAIN_ID, []))

    async def get_block_by_number(self, number: int) -> BlockRef:
        if isinstance(number, bool) or not isinstance(number, int) or number < 0:
            raise ValueError("an exact non-negative block number is required")
        result = await self.request(RpcMethod.BLOCK_BY_NUMBER, [hex(number), False])
        if not isinstance(result, Mapping):
            raise RpcFailure(RpcErrorKind.BLOCK_IDENTITY, attempts=1)
        try:
            observed_number = parse_quantity(result.get("number"))
            block_hash = result.get("hash")
            block = BlockRef(observed_number, block_hash)  # type: ignore[arg-type]
        except (RpcFailure, ValueError, TypeError):
            raise RpcFailure(RpcErrorKind.BLOCK_IDENTITY, attempts=1) from None
        if observed_number != number:
            raise RpcFailure(RpcErrorKind.BLOCK_IDENTITY, attempts=1)
        return block

    async def get_code(self, address: str, block: BlockRef) -> bytes:
        _validate_address(address)
        result = await self.request(RpcMethod.CODE, [address, block.eip1898])
        if not isinstance(result, str) or not _HEX_DATA.fullmatch(result):
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        return bytes.fromhex(result[2:])

    async def eth_call(self, address: str, calldata: bytes, block: BlockRef) -> bytes:
        _validate_address(address)
        if not isinstance(calldata, bytes) or not calldata or len(calldata) < 4:
            raise ValueError("eth_call requires a four-byte selector and encoded arguments")
        result = await self.request(
            RpcMethod.CALL,
            [{"to": address, "data": "0x" + calldata.hex()}, block.eip1898],
        )
        if not isinstance(result, str) or not _HEX_DATA.fullmatch(result):
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        return bytes.fromhex(result[2:])

    async def get_logs(self, filter_: Mapping[str, object]) -> list[Mapping[str, object]]:
        result = await self.request(RpcMethod.LOGS, [dict(filter_)])
        if not isinstance(result, list) or any(not isinstance(item, Mapping) for item in result):
            raise RpcFailure(RpcErrorKind.MALFORMED, attempts=1)
        return result


def _validate_address(value: str) -> str:
    if not isinstance(value, str) or not _ADDRESS.fullmatch(value):
        raise ValueError("contract address must be a 20-byte hex value")
    return value.lower()


def decode_abi_outputs(outputs: Sequence[Mapping[str, object]], raw: bytes) -> tuple[object, ...]:
    """Strict decoder for getter output types used by the pinned C-ABI proposal."""
    try:
        return _decode_outputs(outputs, raw)
    except RpcFailure:
        raise
    except (IndexError, OverflowError, UnicodeDecodeError, TypeError, ValueError):
        raise RpcFailure(RpcErrorKind.ABI_DECODE, attempts=1) from None


def _decode_outputs(outputs: Sequence[Mapping[str, object]], raw: bytes) -> tuple[object, ...]:
    if not isinstance(outputs, Sequence) or isinstance(outputs, (str, bytes)) or not isinstance(raw, bytes):
        raise ValueError("invalid ABI output data")
    if len(raw) % 32 or len(raw) < 32 * len(outputs):
        raise ValueError("invalid ABI head length")
    head_size = 32 * len(outputs)
    cursor = head_size
    decoded: list[object] = []
    for index, output in enumerate(outputs):
        if not isinstance(output, Mapping) or not isinstance(output.get("type"), str):
            raise ValueError("invalid ABI output description")
        kind = output["type"]
        word = raw[index * 32 : (index + 1) * 32]
        if kind in {"string", "bytes"} or kind == "uint256[]":
            offset = int.from_bytes(word, "big")
            if offset != cursor or offset < head_size or offset % 32:
                raise ValueError("non-canonical ABI offset")
            value, consumed = _decode_dynamic(kind, raw, cursor)
            decoded.append(value)
            cursor += consumed
        else:
            decoded.append(_decode_static(kind, word))
    if cursor != len(raw):
        raise ValueError("trailing or aliased ABI data")
    return tuple(decoded)


def _decode_static(kind: str, word: bytes) -> object:
    uint = re.fullmatch(r"uint([0-9]*)", kind)
    if uint:
        bits = int(uint.group(1) or "256")
        if bits < 8 or bits > 256 or bits % 8:
            raise ValueError("unsupported uint width")
        value = int.from_bytes(word, "big")
        if value >= 1 << bits:
            raise ValueError("uint value exceeds ABI width")
        return value
    if kind == "address":
        if any(word[:12]):
            raise ValueError("non-canonical ABI address")
        return "0x" + word[12:].hex()
    if kind == "bool":
        value = int.from_bytes(word, "big")
        if value not in {0, 1}:
            raise ValueError("invalid ABI bool")
        return bool(value)
    fixed = re.fullmatch(r"bytes([0-9]+)", kind)
    if fixed:
        size = int(fixed.group(1))
        if not 1 <= size <= 32 or any(word[size:]):
            raise ValueError("non-canonical fixed bytes")
        return word[:size]
    raise ValueError("unsupported ABI output type")


def _decode_dynamic(kind: str, raw: bytes, offset: int) -> tuple[object, int]:
    if offset + 32 > len(raw):
        raise ValueError("missing ABI dynamic length")
    length = int.from_bytes(raw[offset : offset + 32], "big")
    start = offset + 32
    if kind == "uint256[]":
        end = start + 32 * length
        if end > len(raw):
            raise ValueError("truncated ABI array")
        return tuple(int.from_bytes(raw[pos : pos + 32], "big") for pos in range(start, end, 32)), 32 + 32 * length
    padded_length = ((length + 31) // 32) * 32
    end = start + padded_length
    if end > len(raw):
        raise ValueError("truncated ABI bytes")
    data = raw[start : start + length]
    if any(raw[start + length : end]):
        raise ValueError("non-zero ABI padding")
    if kind == "string":
        return data.decode("utf-8", errors="strict"), 32 + padded_length
    if kind == "bytes":
        return data, 32 + padded_length
    raise ValueError("unsupported dynamic ABI type")
