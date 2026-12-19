"""Protected Evidence Reader service (C-COMPARE, C04A; option B of DEC-P3-CCOMPARE-READER-G3-02): ASGI app factory.

One POST route on authenticated internal HTTP, verdict-only. This module is an APP FACTORY and nothing more: it opens no
socket, starts no server, reads no environment, owns no database credential and is wired to no public endpoint. The
process that serves it (a private Compose service, TV5) and its TLS/network isolation are outside this module and are
NOT_RUN here. It imports no repository and no domain package of the API/Manager: it is handed a ``ProtectedVerdictPort``
(``BoundedReferenceProvider`` in the reader process, a fake in tests).

Contract (see ``reader_wire``):

* ``POST /internal/evidence-reader/v1/verdict``, ``Content-Type: application/json``, ``Authorization: Bearer <secret>``,
  body exactly the three UUIDs of a ``DisputeSubject``. Nothing else is accepted: no query string, no other path/method,
  no SQL, no filter.
* ``200`` carries a verdict or a closed typed refusal. EVERY other outcome (not ready, bad or missing credential, wrong
  method/path/type, oversize or malformed body, over the concurrency cap, a failing source, shutdown) is the SAME answer:
  ``503`` with the fixed body ``{"refusal":"CAPABILITY_UNAVAILABLE"}``. It differs by nothing, so a caller learns nothing
  about why. The Manager client maps it to ``CAPABILITY_UNAVAILABLE`` as well.
* The credential is checked BEFORE the body is read, by a constant-time comparison of SHA-256 digests. The service keeps
  only the digest of the secret. The secret is dedicated to this direction and must differ from every other token
  (``reader_config.secret_digest``).
* No cache, no retry, no queue: a request over ``max_in_flight`` is refused at once. The slot is released only when the
  worker of the verdict has ended, so cancelling a request does not free a slot the database still pays for.
* Nothing is logged by this module, and no request body, id, version, credential or exception is kept or returned.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import threading
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any, NoReturn

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refused
from gpu_marketplace.disputes.reader_config import ConfigRefusal, ReaderConfig
from gpu_marketplace.disputes.reader_wire import CONTENT_TYPE, encode_response, parse_request
from gpu_marketplace.disputes.resolution_ports import ProtectedVerdict, ProtectedVerdictPort

ROUTE = "/internal/evidence-reader/v1/verdict"
UNIFORM_STATUS = 503
UNIFORM_BODY = b'{"refusal":"CAPABILITY_UNAVAILABLE"}'

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

_NO_TOKEN = hashlib.sha256(b"").digest()


class ReaderService:
    """The ASGI application. Build it with :func:`create_reader_app`."""

    def __init__(
        self,
        verdicts: ProtectedVerdictPort | None,
        config: ReaderConfig | ConfigRefusal,
        *,
        allow_single_version_for_tests: bool = False,
    ) -> None:
        if type(allow_single_version_for_tests) is not bool:
            raise TypeError("allow_single_version_for_tests is a bool")
        self._verdicts = verdicts
        self._config = config if type(config) is ReaderConfig else None
        self._single = allow_single_version_for_tests
        self._lock = threading.Lock()
        self._in_flight = 0
        self._closing = False
        # Not ready (the uniform failure for every request) without a valid configuration or a usable verdict port.
        self._ready = self._config is not None and callable(getattr(verdicts, "verdict", None))

    # --- ASGI ---------------------------------------------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        if kind == "lifespan":
            await self._lifespan(receive, send)
        elif kind == "http":
            status, body = await self._decide(scope, receive)
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", CONTENT_TYPE.encode()),
                        (b"content-length", str(len(body)).encode()),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
        else:  # websocket or anything else: not served
            try:
                await receive()
                await send({"type": "websocket.close"})
            except Exception:  # noqa: BLE001, S110
                pass

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message.get("type") == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message.get("type") == "lifespan.shutdown":
                self.shutdown()
                await send({"type": "lifespan.shutdown.complete"})
                return

    def shutdown(self) -> None:
        """Stop answering verdicts and close the verdict port (cancels running reads, bounded by its cleanup)."""
        with self._lock:
            self._closing = True
        close = getattr(self._verdicts, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001, S110
                pass

    # --- one request --------------------------------------------------------------------------------------------

    async def _decide(self, scope: Scope, receive: Receive) -> tuple[int, bytes]:
        failure = (UNIFORM_STATUS, UNIFORM_BODY)
        try:
            config = self._config
            if config is None or not self._ready or self._closing:
                return failure
            headers = _headers(scope)
            if headers is None or not self._authorized(headers.get(b"authorization"), config):
                return failure
            if scope.get("method") != "POST" or scope.get("path") != ROUTE or scope.get("query_string"):
                return failure
            if headers.get(b"content-type") != CONTENT_TYPE.encode():
                return failure
            limit = config.budget.max_body_bytes
            declared = headers.get(b"content-length")
            if declared is not None and (not declared.isdigit() or len(declared) > 6 or int(declared) > limit):
                return failure
            body = await _read_body(receive, limit)
            subject = None if body is None else parse_request(body)
            if subject is None or not self._take_slot(config.budget.max_in_flight):
                return failure
            result = await asyncio.to_thread(self._run, subject)
            return self._answer(subject, result)
        except Exception:  # noqa: BLE001
            return failure

    @staticmethod
    def _authorized(header: bytes | None, config: ReaderConfig) -> bool:
        prefix = b"Bearer "
        token = header[len(prefix) :] if header is not None and header.startswith(prefix) else None
        digest = _NO_TOKEN if token is None else hashlib.sha256(token).digest()
        matches = hmac.compare_digest(digest, config.secret_sha256)
        return matches and token is not None

    def _take_slot(self, cap: int) -> bool:
        with self._lock:
            if self._in_flight >= cap:
                return False
            self._in_flight += 1
            return True

    def _run(self, subject: DisputeSubject) -> object:
        try:
            return self._verdicts.verdict(subject)  # type: ignore[union-attr]
        finally:
            with self._lock:
                self._in_flight -= 1

    def _answer(self, subject: DisputeSubject, result: object) -> tuple[int, bytes]:
        if type(result) not in (ProtectedVerdict, Refused) or result.subject != subject:  # type: ignore[union-attr]
            return UNIFORM_STATUS, UNIFORM_BODY
        wire = encode_response(result, allow_single_version=self._single)
        if wire is None:
            return UNIFORM_STATUS, UNIFORM_BODY
        return 200, wire

    def __repr__(self) -> str:
        return "ReaderService()"

    def __reduce__(self) -> NoReturn:
        raise TypeError("ReaderService holds a verdict capability and a credential digest and cannot be serialized")


def _headers(scope: Scope) -> dict[bytes, bytes] | None:
    """Lower-cased headers; ``None`` if a header the service reads is repeated (ambiguous)."""
    result: dict[bytes, bytes] = {}
    for name, value in scope.get("headers") or ():
        key = bytes(name).lower()
        if key in result and key in (b"authorization", b"content-type", b"content-length"):
            return None
        result[key] = bytes(value)
    return result


async def _read_body(receive: Receive, limit: int) -> bytes | None:
    """The whole body if it is at most ``limit`` bytes; ``None`` as soon as it is larger or the peer is gone."""
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            return None
        chunk = message.get("body", b"") or b""
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(bytes(chunk))
        if not message.get("more_body", False):
            return b"".join(chunks)


def create_reader_app(
    verdicts: ProtectedVerdictPort | None,
    config: ReaderConfig | ConfigRefusal,
    *,
    allow_single_version_for_tests: bool = False,
) -> ReaderService:
    """The ASGI app. With a ``ConfigRefusal`` (or no verdict port) it is NOT READY and answers every request with the
    uniform failure; there is no default configuration. The single-version wire form (compatibility/test-only) is
    served only with ``allow_single_version_for_tests=True``."""
    return ReaderService(verdicts, config, allow_single_version_for_tests=allow_single_version_for_tests)


__all__ = ["ROUTE", "UNIFORM_BODY", "UNIFORM_STATUS", "ReaderService", "create_reader_app"]
