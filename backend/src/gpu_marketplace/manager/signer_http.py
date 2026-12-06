"""Bounded authenticated HTTP transport for the Manager signer proof."""

import asyncio
from urllib.parse import urlsplit

import httpx

from gpu_marketplace.manager.config import ManagerPhase2Config
from gpu_marketplace.manager.signer_readiness import SignerProofHttpResponse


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
        return asyncio.run(exchange())
