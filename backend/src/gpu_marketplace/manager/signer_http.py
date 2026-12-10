"""Bounded authenticated HTTP transport for the Manager signer proof."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from urllib.parse import urlsplit

import httpx

from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.signer_readiness import SignerProofHttpResponse


# libc/Winsock getaddrinfo cannot be cancelled in a Python thread. Resolve in
# one short-lived child owned by the current admission worker instead. It has
# no application imports, credentials, HTTP client or independent work queue.
# A timeout kills and reaps it before this worker releases its executor slot.
_DNS_LOOKUP = (
    "import json,socket,sys; "
    "print(json.dumps(socket.getaddrinfo(*json.loads(sys.argv[1]))))"
)
_DNS_RESPONSE_LIMIT = 65536


async def _finish_owned_task(task):
    """Join an owned process operation despite repeated caller cancellation."""
    cancellation = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as error:
            if cancellation is None:
                cancellation = error
    return task.result(), cancellation


async def _reap_dns_process(process):
    # After killing a child, discard any already buffered pipe bytes. Waiting
    # without draining a paused stdout pipe can otherwise deadlock shutdown.
    while await process.stdout.read(_DNS_RESPONSE_LIMIT):
        pass
    return await process.wait()


async def _owned_getaddrinfo(host, port, *, family=0, type=0, proto=0, flags=0):
    if isinstance(host, bytes):
        host = host.decode('ascii')
    arguments = json.dumps((host, port, family, type, proto, flags))
    options = {}
    if sys.platform == 'win32':
        options['creationflags'] = subprocess.CREATE_NO_WINDOW
    # Do not inherit database credentials, dispatch Bearers or PYTHONPATH.
    environment = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ}
    creation = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, '-I', '-S', '-c', _DNS_LOOKUP, arguments,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=environment, **options,
    ))
    process = None
    primary_error = None
    cleanup_cancellation = None
    try:
        # Shield creation so timeout during spawn still leaves a joinable owner.
        process = await asyncio.shield(creation)
        data = bytearray()
        while True:
            chunk = await process.stdout.read(_DNS_RESPONSE_LIMIT + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > _DNS_RESPONSE_LIMIT:
                raise socket.gaierror(socket.EAI_FAIL, 'signer address response exceeds limit')
        if await process.wait() != 0:
            raise socket.gaierror(socket.EAI_FAIL, 'signer address resolution failed')
        try:
            records = json.loads(data)
            return [tuple(record[:4]) + (tuple(record[4]),) for record in records]
        except (ValueError, TypeError, IndexError):
            raise socket.gaierror(socket.EAI_FAIL, 'invalid signer address response') from None
    except BaseException as error:
        primary_error = error
        raise
    finally:
        if process is None:
            try:
                process, cleanup_cancellation = await _finish_owned_task(creation)
            except BaseException:
                if primary_error is None:
                    raise
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            _, cancelled = await _finish_owned_task(asyncio.create_task(_reap_dns_process(process)))
            if cleanup_cancellation is None:
                cleanup_cancellation = cancelled
        if primary_error is None and cleanup_cancellation is not None:
            raise cleanup_cancellation


class SignerProofHttpTransport:
    """Run one asynchronous exchange inside the admission-owned worker."""

    def __init__(self, *, base_url, config, transport=None, isolated_test_only=False):
        parsed = urlsplit(base_url) if isinstance(base_url, str) else None
        if (parsed is None or parsed.scheme not in {'http', 'https'} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in {'', '/'}):
            raise ValueError('base_url must be an origin without credentials or path')
        if type(config) is not ManagerPhase2Config:
            raise TypeError('config must be a validated ManagerPhase2Config')
        if (transport is not None) != (isolated_test_only is True):
            raise ValueError('custom transport requires isolated_test_only')
        self._url = base_url.rstrip('/') + '/internal/v1/signer-proof'
        self._token = config.dispatch_token.get_secret_value()
        self._transport = transport

    def post_signer_proof(self, *, body, timeout_seconds, max_response_bytes):
        if type(body) is not bytes or type(max_response_bytes) is not int or max_response_bytes < 1:
            raise ValueError('invalid signer proof request')
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds < float('inf'):
            raise ValueError('timeout_seconds must be finite and positive')

        async def exchange():
            try:
                async with asyncio.timeout(timeout_seconds):
                    async with httpx.AsyncClient(transport=self._transport, follow_redirects=False, trust_env=False,
                                                 timeout=httpx.Timeout(timeout_seconds),
                                                 headers={'Accept-Encoding': 'identity'}) as client:
                        async with client.stream('POST', self._url, content=body, headers={
                            'Authorization': f'Bearer {self._token}', 'Content-Type': 'application/json',
                        }) as response:
                            if response.is_stream_consumed:
                                return SignerProofHttpResponse(response.status_code, response.content[:max_response_bytes + 1])
                            data = bytearray()
                            async for chunk in response.aiter_raw():
                                data.extend(chunk[:max_response_bytes + 1 - len(data)])
                                if len(data) > max_response_bytes:
                                    break
                            return SignerProofHttpResponse(response.status_code, bytes(data))
            except httpx.TimeoutException:
                raise TimeoutError('signer proof exchange timed out') from None
        with asyncio.Runner() as runner:
            # Override only this worker-local loop. Manager's event loop and
            # unrelated application resolvers retain their existing policies.
            runner.get_loop().getaddrinfo = _owned_getaddrinfo
            return runner.run(exchange())
