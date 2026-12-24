"""Manager-side client of the Protected Evidence Reader (C-COMPARE, C04A): ``ProtectedVerdictPort`` over internal HTTP.

The Manager holds ONLY the IPC secret of this direction (never the reader's database credential or connection factory).
The client is as strict as the service:

* it sends exactly the three UUIDs of the subject, with the dedicated Bearer secret, and nothing else;
* it accepts only ``200``, ``Content-Type: application/json``, a body of at most ``max_response_bytes`` that parses to
  exactly one verdict or one closed refusal (``reader_wire.parse_response``); duplicate keys, extra or missing keys, a
  wrong type, a non-canonical UUID or an unknown code are refused;
* ANY other outcome (transport error, timeout, non-200, redirect, wrong content type, oversize or unparsable body, a
  single-version verdict in production mode, an exception of the transport) is ``Refused(CAPABILITY_UNAVAILABLE)``. No
  underlying error is kept, chained, returned or logged. There is no retry here: the resolver's 15-minute grid is the
  only retry of the system.

The transport is injected (``ReaderTransport``), so tests need no network. ``httpx_transport`` is the production
transport: no redirects, no proxy or netrc from the environment, certificate verification on. TLS and the private network
are decided by the composition (TV5) and are NOT proved here.

All timeouts are injected integers (milliseconds) with no default: a missing or invalid value raises
``ReaderConfigRefused``. ``total_timeout_ms`` should be at least ``ReaderBudget.client_timeout_floor_ms`` of the reader it
talks to, or a good answer can be cut off (the client then defers, which is safe but wasteful).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NoReturn
from urllib.parse import urlsplit

from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.reader_config import MAX_MS_CEILING, ConfigRefusal, ReaderConfigRefused, secret_digest
from gpu_marketplace.disputes.reader_service import ROUTE
from gpu_marketplace.disputes.reader_wire import CONTENT_TYPE, encode_request, parse_response
from gpu_marketplace.disputes.resolution_ports import ProtectedVerdict

MAX_RESPONSE_CEILING = 4096


@dataclass(frozen=True, slots=True)
class ReaderHttpRequest:
    url: str = field(repr=False)
    headers: tuple[tuple[str, str], ...] = field(repr=False)
    body: bytes = field(repr=False)
    connect_timeout_s: float
    total_timeout_s: float
    max_response_bytes: int

    def __repr__(self) -> str:
        return "ReaderHttpRequest()"


@dataclass(frozen=True, slots=True)
class ReaderHttpResponse:
    status: int
    content_type: str | None = field(repr=False)
    body: bytes = field(repr=False)

    def __repr__(self) -> str:
        return "ReaderHttpResponse()"


# A transport sends one request and returns one response, or raises anything. It must not retry or follow redirects.
ReaderTransport = Callable[[ReaderHttpRequest], ReaderHttpResponse]


def _valid_ms(value: object) -> bool:
    return type(value) is int and 0 < value <= MAX_MS_CEILING


class HttpProtectedVerdictClient:
    """``ProtectedVerdictPort`` over the reader service. Stateless apart from its immutable configuration."""

    def __init__(
        self,
        *,
        base_url: object,
        secret: object,
        transport: ReaderTransport,
        connect_timeout_ms: object,
        total_timeout_ms: object,
        max_response_bytes: object,
        other_secrets: tuple[object, ...] = (),
        allow_single_version_for_tests: bool = False,
    ) -> None:
        if not callable(transport):
            raise TypeError("transport is a callable")
        if type(allow_single_version_for_tests) is not bool:
            raise TypeError("allow_single_version_for_tests is a bool")
        digest = secret_digest(secret, other_secrets)
        if type(digest) is ConfigRefusal:
            raise ReaderConfigRefused(digest)
        if (
            not _valid_ms(connect_timeout_ms)
            or not _valid_ms(total_timeout_ms)
            or total_timeout_ms < connect_timeout_ms
        ):  # type: ignore[operator]
            raise ReaderConfigRefused(ConfigRefusal.INVALID_VALUE)
        if type(max_response_bytes) is not int or not 0 < max_response_bytes <= MAX_RESPONSE_CEILING:
            raise ReaderConfigRefused(ConfigRefusal.INVALID_VALUE)
        self._url = _route_url(base_url)
        self._secret = secret.decode("ascii") if type(secret) is bytes else str(secret)
        self._transport = transport
        self._connect_s = connect_timeout_ms / 1000  # type: ignore[operator]
        self._total_s = total_timeout_ms / 1000  # type: ignore[operator]
        self._max_response = max_response_bytes
        self._single = allow_single_version_for_tests

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        try:
            result = self._exchange(subject)
        except Exception:  # noqa: BLE001
            result = None
        return result if result is not None else Refused(subject, Refusal.CAPABILITY_UNAVAILABLE)

    def _exchange(self, subject: DisputeSubject) -> ProtectedVerdict | Refused | None:
        request = ReaderHttpRequest(
            url=self._url,
            headers=(
                ("authorization", f"Bearer {self._secret}"),
                ("content-type", CONTENT_TYPE),
                ("accept", CONTENT_TYPE),
            ),
            body=encode_request(subject),
            connect_timeout_s=self._connect_s,
            total_timeout_s=self._total_s,
            max_response_bytes=self._max_response,
        )
        response = self._send_within_deadline(request)
        if (
            type(response) is not ReaderHttpResponse
            or response.status != 200
            or response.content_type != CONTENT_TYPE
            or type(response.body) is not bytes
            or len(response.body) > self._max_response
        ):
            return None
        return parse_response(response.body, subject, allow_single_version=self._single)

    def _send_within_deadline(self, request: ReaderHttpRequest) -> object:
        """The transport runs in a daemon thread so that a transport which ignores its own timeouts is still cut off."""
        done = threading.Event()
        box: list[object] = []

        def run() -> None:
            try:
                box.append(self._transport(request))
            except BaseException:  # noqa: BLE001, S110
                pass
            finally:
                done.set()

        threading.Thread(target=run, name="protected-reader-client", daemon=True).start()
        if not done.wait(self._total_s):
            return None
        return box[0] if box else None

    def __repr__(self) -> str:
        return "HttpProtectedVerdictClient()"

    def __reduce__(self) -> NoReturn:
        raise TypeError("HttpProtectedVerdictClient holds a credential and cannot be serialized")


def _route_url(base_url: object) -> str:
    if type(base_url) is not str or not base_url:
        raise ReaderConfigRefused(ConfigRefusal.INVALID_VALUE)
    parts = urlsplit(base_url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path not in ("", "/")
    ):
        raise ReaderConfigRefused(ConfigRefusal.INVALID_VALUE)
    return f"{parts.scheme}://{parts.netloc}{ROUTE}"


def httpx_transport(*, _client_transport: object | None = None) -> ReaderTransport:
    """The production transport over ``httpx``. No redirect, no environment proxy/netrc, verification on.

    ``_client_transport`` is for tests only (an ``httpx.MockTransport``); production passes nothing.
    """
    import httpx

    def send(request: ReaderHttpRequest) -> ReaderHttpResponse:
        timeout = httpx.Timeout(request.total_timeout_s, connect=request.connect_timeout_s)
        with httpx.Client(  # noqa: SIM117
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=_client_transport,  # type: ignore[arg-type]
        ) as client:
            with client.stream("POST", request.url, headers=dict(request.headers), content=request.body) as response:
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > request.max_response_bytes:
                        return ReaderHttpResponse(status=0, content_type=None, body=b"")
                    chunks.append(chunk)
                return ReaderHttpResponse(
                    status=response.status_code,
                    content_type=response.headers.get("content-type"),
                    body=b"".join(chunks),
                )

    return send
