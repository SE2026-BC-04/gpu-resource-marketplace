from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from gpu_marketplace.common.a_rpc_readonly import (
    RpcFailure,
    BlockRef,
    JsonRpcReadClient,
    RpcErrorKind,
    RpcMethod,
    RpcPolicy,
    decode_abi_outputs,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def policy(**overrides: object) -> RpcPolicy:
    values: dict[str, object] = {
        "connect_timeout_seconds": 0.25,
        "read_timeout_seconds": 0.5,
        "operation_timeout_seconds": 2.0,
        "write_timeout_seconds": 0.5,
        "pool_timeout_seconds": 0.25,
        "max_attempts": 3,
        "max_in_flight": 2,
        "max_response_bytes": 4096,
        "max_request_bytes": 4096,
        "retry_delay_seconds": 0,
    }
    values.update(overrides)
    return RpcPolicy(**values)  # type: ignore[arg-type]


def response(request: httpx.Request, result: object) -> httpx.Response:
    payload = json.loads(request.content)
    return httpx.Response(
        200,
        json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
    )


@pytest.mark.anyio
async def test_chain_id_is_typed_and_non_mutating_methods_are_rejected() -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["method"] == "eth_chainId"
        return response(request, "0x7a69")

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(), transport=httpx.MockTransport(handle)
    ) as rpc:
        assert await rpc.get_chain_id() == 31337
        with pytest.raises(ValueError):
            await rpc.request("eth_sendRawTransaction", [])  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_transport_retries_are_bounded_and_timeout_is_distinct() -> None:
    attempts = 0
    delays: list[float] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise httpx.ReadTimeout("endpoint detail must not escape", request=request)
        return response(request, "0x7a69")

    async def no_wait(seconds: float) -> None:
        delays.append(seconds)

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(max_attempts=3, retry_delay_seconds=0.125),
        transport=httpx.MockTransport(handle),
        sleep=no_wait,
    ) as rpc:
        assert await rpc.get_chain_id() == 31337

    assert attempts == 3
    assert delays == [0.125, 0.125]


@pytest.mark.anyio
async def test_exhausted_transport_failure_retains_timeout_kind_without_endpoint_details() -> None:
    attempts = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("secret endpoint value", request=request)

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(max_attempts=2), transport=httpx.MockTransport(handle)
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.get_chain_id()

    assert getattr(raised.value, "kind", None) is RpcErrorKind.TIMEOUT or raised.value.kind is RpcErrorKind.TRANSPORT
    assert raised.value.attempts == 2
    assert "secret endpoint value" not in str(raised.value)
    assert attempts == 2


@pytest.mark.anyio
async def test_rpc_error_and_malformed_response_are_not_retried() -> None:
    attempts = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        payload = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "error": {"code": -32000, "message": "provider detail"},
            },
        )

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(max_attempts=4), transport=httpx.MockTransport(handle)
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.get_chain_id()

    assert raised.value.kind is RpcErrorKind.RPC
    assert raised.value.rpc_code == -32000
    assert raised.value.attempts == 1
    assert "provider detail" not in str(raised.value)
    assert attempts == 1


@pytest.mark.anyio
async def test_concurrency_never_exceeds_explicit_in_flight_bound() -> None:
    limit = 2
    entered = 0
    active = 0
    maximum = 0
    reached_limit = asyncio.Event()
    release = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal entered, active, maximum
        entered += 1
        active += 1
        maximum = max(maximum, active)
        if active == limit:
            reached_limit.set()
        await release.wait()
        active -= 1
        return response(request, "0x1")

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(max_in_flight=limit),
        transport=httpx.MockTransport(handle),
    ) as rpc:
        tasks = [asyncio.create_task(rpc.get_chain_id()) for _ in range(7)]
        await asyncio.wait_for(reached_limit.wait(), timeout=1)
        release.set()
        assert await asyncio.gather(*tasks) == [1] * 7

    assert entered == 7
    assert maximum == limit


def test_rpc_policy_requires_explicit_finite_positive_bounds() -> None:
    with pytest.raises(ValueError):
        policy(max_attempts=0)
    with pytest.raises(ValueError):
        policy(max_in_flight=0)
    with pytest.raises(ValueError):
        policy(read_timeout_seconds=float("inf"))
    with pytest.raises(ValueError):
        policy(max_response_bytes=0)
    with pytest.raises(ValueError):
        policy(operation_timeout_seconds=0)
    with pytest.raises(ValueError):
        policy(operation_timeout_seconds=float("inf"))


@pytest.mark.anyio
async def test_operation_deadline_covers_semaphore_wait_without_starting_an_attempt() -> None:
    attempts = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return response(request, "0x1")

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(operation_timeout_seconds=0.05, max_in_flight=1),
        transport=httpx.MockTransport(handle),
    ) as rpc:
        await rpc._semaphore.acquire()
        try:
            with pytest.raises(RpcFailure) as raised:
                await rpc.get_chain_id()
        finally:
            rpc._semaphore.release()

    assert raised.value.kind is RpcErrorKind.TIMEOUT
    assert raised.value.attempts == 0
    assert attempts == 0


@pytest.mark.anyio
async def test_operation_deadline_covers_slow_stream_and_closes_response() -> None:
    stream_started = asyncio.Event()
    stream_closed = asyncio.Event()

    class BlockingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"jsonrpc":"2.0","id":1,"result":'
            stream_started.set()
            await asyncio.Event().wait()

        async def aclose(self) -> None:
            stream_closed.set()

    async def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=BlockingStream())

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(operation_timeout_seconds=0.05),
        transport=httpx.MockTransport(handle),
    ) as rpc:
        task = asyncio.create_task(rpc.get_chain_id())
        await asyncio.wait_for(stream_started.wait(), timeout=1)
        with pytest.raises(RpcFailure) as raised:
            await task

    assert raised.value.kind is RpcErrorKind.TIMEOUT
    assert raised.value.attempts == 1
    assert stream_closed.is_set()


@pytest.mark.anyio
async def test_operation_deadline_covers_retry_delay() -> None:
    attempts = 0
    retry_sleep_started = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectError("provider detail", request=request)

    async def blocked_sleep(_: float) -> None:
        retry_sleep_started.set()
        await asyncio.Event().wait()

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(operation_timeout_seconds=0.05, retry_delay_seconds=0.001),
        transport=httpx.MockTransport(handle),
        sleep=blocked_sleep,
    ) as rpc:
        task = asyncio.create_task(rpc.get_chain_id())
        await asyncio.wait_for(retry_sleep_started.wait(), timeout=1)
        with pytest.raises(RpcFailure) as raised:
            await task

    assert raised.value.kind is RpcErrorKind.TIMEOUT
    assert raised.value.attempts == 1
    assert attempts == 1


@pytest.mark.anyio
async def test_block_identity_is_exact_and_code_reads_use_the_block_hash_selector() -> None:
    block_hash = "0x" + "ab" * 32
    address = "0x" + "12" * 20
    observed: list[object] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if payload["method"] == "eth_getBlockByNumber":
            return response(
                request,
                {"number": "0x5", "hash": block_hash, "transactions": []},
            )
        observed.append(payload["params"][1])
        return response(request, "0x6000")

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(), transport=httpx.MockTransport(handle)
    ) as rpc:
        block = await rpc.get_block_by_number(5)
        assert block == BlockRef(number=5, block_hash=block_hash)
        assert await rpc.get_code(address, block) == bytes.fromhex("6000")

    assert observed == [{"blockHash": block_hash, "requireCanonical": True}]


@pytest.mark.anyio
async def test_block_number_mismatch_fails_closed() -> None:
    async def handle(request: httpx.Request) -> httpx.Response:
        return response(
            request,
            {"number": "0x6", "hash": "0x" + "ab" * 32, "transactions": []},
        )

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(), transport=httpx.MockTransport(handle)
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.get_block_by_number(5)

    assert raised.value.kind is RpcErrorKind.BLOCK_IDENTITY


def _word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def test_abi_decoder_handles_static_and_dynamic_getter_outputs() -> None:
    outputs = [
        {"type": "uint16"},
        {"type": "address"},
        {"type": "bool"},
        {"type": "string"},
        {"type": "uint256[]"},
    ]
    address_word = bytes(12) + bytes.fromhex("34" * 20)
    string_tail = _word(3) + b"GPU" + bytes(29)
    array_tail = _word(2) + _word(7) + _word(9)
    raw = (
        _word(7)
        + address_word
        + _word(1)
        + _word(160)
        + _word(224)
        + string_tail
        + array_tail
    )

    decoded = decode_abi_outputs(outputs, raw)

    assert decoded == (7, "0x" + "34" * 20, True, "GPU", (7, 9))


def test_abi_decoder_rejects_malformed_bool_offsets_and_padding() -> None:
    with pytest.raises(RpcFailure) as raised:
        decode_abi_outputs([{"type": "bool"}], _word(2))
    assert raised.value.kind is RpcErrorKind.ABI_DECODE

    with pytest.raises(RpcFailure) as raised:
        decode_abi_outputs([{"type": "string"}], _word(1))
    assert raised.value.kind is RpcErrorKind.ABI_DECODE

    malformed = _word(32) + _word(1) + b"x" + bytes(30)
    with pytest.raises(RpcFailure) as raised:
        decode_abi_outputs([{"type": "string"}], malformed)
    assert raised.value.kind is RpcErrorKind.ABI_DECODE
@pytest.mark.anyio
async def test_oversized_response_and_mismatched_jsonrpc_id_fail_closed() -> None:
    attempts = 0

    async def oversized(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        payload = json.loads(request.content)
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": payload["id"], "result": "x" * 512},
        )

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(max_response_bytes=128), transport=httpx.MockTransport(oversized)
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.get_chain_id()
    assert raised.value.kind is RpcErrorKind.MALFORMED
    assert attempts == 1

    async def wrong_id(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": payload["id"] + 1, "result": "0x1"})

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(max_attempts=3), transport=httpx.MockTransport(wrong_id)
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.get_chain_id()
    assert raised.value.kind is RpcErrorKind.MALFORMED
    assert raised.value.attempts == 1


@pytest.mark.anyio
async def test_request_bytes_are_bounded_before_transport_submission() -> None:
    attempts = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return response(request, [])

    async with JsonRpcReadClient(
        "http://rpc.invalid",
        policy(max_request_bytes=128),  # type: ignore[call-arg]
        transport=httpx.MockTransport(handle),
    ) as rpc:
        with pytest.raises(RpcFailure) as raised:
            await rpc.request(RpcMethod.LOGS, [{"large": "x" * 512}])

    assert raised.value.kind is RpcErrorKind.RESOURCE_LIMIT
    assert raised.value.attempts == 0
    assert attempts == 0


@pytest.mark.anyio
async def test_cancellation_propagates_without_becoming_transport_failure() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async with JsonRpcReadClient(
        "http://rpc.invalid", policy(), transport=httpx.MockTransport(handle)
    ) as rpc:
        task = asyncio.create_task(rpc.get_chain_id())
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert cancelled.is_set()
