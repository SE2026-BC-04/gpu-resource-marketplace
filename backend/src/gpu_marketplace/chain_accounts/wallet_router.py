"""C-WALLET HTTP layer. NOT mounted: ``api/app.py`` does not import it.

What the approved documents fix is here: the Bearer principal dependency, the ``CLIENT`` and ``WORKER`` roles (Admin is
read-only), the error envelope and headers and the generic codes of API Contract section 3, strict bounded JSON and the
service calls of C-ABI ``SIGNING.md`` section 2.

What they do not fix is required from the composition, with no default and no value in this package:
``WalletTransport`` (``wallet_transport.WalletHttpTransport`` is the one of DEC-P3-CWALLET-HTTP-01) and
``WalletRateLimit`` (``wallet_limiter.InProcessWalletRateLimit`` is its R2 implementation; every number is PENDING_PARAMS).
Lifetime, domain, URI, chain and body limit are arguments too.

Three routes: issue a challenge, prove and bind, and read the current binding of the principal. The read has no body and
no limiter operation; the owner is the principal, so no identifier of another account can be asked for.

A log record holds the server request id only: never a body, message, signature or exception.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Protocol
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from gpu_marketplace.chain_accounts.ports import BindResult, CurrentBinding, IssuedChallenge, WalletStore
from gpu_marketplace.chain_accounts.siwe_v1 import AddressRecovery, ProofRefusal
from gpu_marketplace.chain_accounts.wallet_service import (
    ProofOutcome,
    WalletConfig,
    WalletService,
    WalletUnavailable,
)
from gpu_marketplace.common.chain_values import ChainValueError, require_bytes
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.identity.request_body import (
    BodyTooLarge,
    InvalidBody,
    parse_json,
    read_bounded_body,
    require_json_media_type,
)

_PUBLIC_BASE = "/api/v1/"
_WALLET_ROLES = frozenset({"CLIENT", "WORKER"})
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Refusal:
    status: int
    code: str
    message: str  # fixed public text

    def __post_init__(self) -> None:
        if type(self.status) is not int or not 400 <= self.status <= 599 or not self.code or not self.message:
            raise ValueError("a refusal is a 4xx or 5xx status with a code and a message")


class WalletRequestRefused(Exception):
    def __init__(self, refusal: Refusal) -> None:
        super().__init__(refusal.code)
        self.refusal = refusal


@dataclass(frozen=True)
class WalletProof:
    challenge_id: UUID
    message: str
    signature: bytes


class WalletTransport(Protocol):
    """The wire contract of DEC-P3-CWALLET-HTTP-01. This package has no implementation yet.

    The parsers get the decoded JSON object and raise ``WalletRequestRefused`` for one they do not accept.
    """

    challenge_path: str
    proof_path: str
    current_path: str
    challenge_status: int
    bound_status: int
    unauthenticated_code: str  # API groups differ on this code and none is named for wallets

    def parse_challenge(self, body: dict[str, Any]) -> bytes:
        """The 20 bytes of the address to link."""
        ...

    def parse_proof(self, body: dict[str, Any]) -> WalletProof: ...

    def render_challenge(self, issued: IssuedChallenge) -> dict[str, Any]: ...

    def render_bound(self, outcome: ProofOutcome) -> dict[str, Any]: ...

    def render_current(self, binding: CurrentBinding, chain_id: int) -> dict[str, Any]: ...

    def refuse_outcome(self, status: BindResult | ProofRefusal) -> Refusal:
        """Every status except ``BOUND``."""
        ...

    def refuse_rate_limited(self) -> Refusal: ...


class WalletOperation(StrEnum):
    CHALLENGE = "CHALLENGE"
    PROOF = "PROOF"


class WalletRateLimit(Protocol):
    """PENDING_PARAMS: no limit, window, key scope beyond the account or algorithm is chosen."""

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        """``False`` refuses. Anything but a boolean, or an exception, is answered 503."""
        ...


def _request_id(request: Request) -> str:
    # Trust only a UUIDv4 attached by server middleware, never the caller's X-Request-ID header.
    candidate = getattr(request.state, "request_id", None)
    if isinstance(candidate, str):
        try:
            parsed = UUID(candidate)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.version == 4 and str(parsed) == candidate:
            return candidate
    request.state.request_id = str(uuid4())
    return request.state.request_id


def _headers(request_id: str) -> dict[str, str]:
    return {"X-Request-ID": request_id, "Cache-Control": "no-store"}


def _error(request_id: str, refusal: Refusal, extra: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=refusal.status,
        content={"error": {"code": refusal.code, "message": refusal.message, "request_id": request_id}},
        headers=_headers(request_id) | (extra or {}),
    )


_NOT_FOUND = Refusal(404, "NOT_FOUND", "Resource not found.")
_FORBIDDEN = Refusal(403, "FORBIDDEN", "This operation is not permitted.")
_INVALID_JSON = Refusal(400, "INVALID_JSON", "The request body is not valid JSON.")
_TOO_LARGE = Refusal(413, "PAYLOAD_TOO_LARGE", "The request body is too large.")
_INVALID = Refusal(422, "VALIDATION_ERROR", "The request contains invalid values.")
_UNAVAILABLE = Refusal(503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.")
_INTERNAL = Refusal(500, "INTERNAL_ERROR", "Internal server error.")


def _route_class(unauthenticated: Refusal) -> type[APIRoute]:
    class WalletRoute(APIRoute):
        def get_route_handler(self) -> Callable[..., Any]:
            original = super().get_route_handler()

            async def handler(request: Request) -> Response:
                request_id = _request_id(request)
                try:
                    return await original(request)
                except WalletRequestRefused as exc:
                    return _error(request_id, exc.refusal)
                except HTTPException as exc:  # raised by the principal dependency
                    if exc.status_code == 401:
                        return _error(request_id, unauthenticated, {"WWW-Authenticate": "Bearer"})
                    refusal = {403: _FORBIDDEN, 503: _UNAVAILABLE}.get(exc.status_code, _INTERNAL)
                    return _error(request_id, refusal)
                except WalletUnavailable:
                    return _error(request_id, _UNAVAILABLE)
                except Exception:  # noqa: BLE001 - no body, proof or exception detail leaves or is logged
                    _LOGGER.error("wallet_request_failed", extra={"request_id": request_id})
                    return _error(request_id, _INTERNAL)

            return handler

    return WalletRoute


def create_wallet_router(
    *,
    wallets: WalletStore,
    config: WalletConfig,
    recovery: AddressRecovery,
    clock: Callable[[], datetime],
    principal_dependency: Callable[..., AuthenticatedPrincipal],
    rate_limit: WalletRateLimit,
    transport: WalletTransport,
    max_body_bytes: int,
) -> APIRouter:
    """Build the three wallet routes. Mounting them needs the approved limiter numbers and configuration."""
    if type(max_body_bytes) is not int or max_body_bytes <= 0:
        raise ValueError("max_body_bytes must be a positive integer")
    if not callable(getattr(transport, "render_current", None)):
        raise TypeError("the transport has no renderer for the current binding")
    for path in (transport.challenge_path, transport.proof_path, transport.current_path):
        if not path.startswith(_PUBLIC_BASE):
            raise ValueError("wallet paths must be under the public API base")
    for status in (*(result for result in BindResult if result is not BindResult.BOUND), *ProofRefusal):
        if not isinstance(transport.refuse_outcome(status), Refusal):
            raise TypeError(f"the transport has no refusal for {status.value}")

    service = WalletService(wallets, config, recovery, clock=clock)
    unauthenticated = Refusal(401, transport.unauthenticated_code, "Authentication required.")
    router = APIRouter(tags=["Wallet"], route_class=_route_class(unauthenticated))

    async def admitted_body(
        request: Request, principal: AuthenticatedPrincipal, operation: WalletOperation
    ) -> dict[str, Any]:
        # Role and limit come before the body is read.
        if principal.role not in _WALLET_ROLES:
            raise WalletRequestRefused(_FORBIDDEN)
        try:
            admitted = await run_in_threadpool(rate_limit.admit, principal.user_id, operation)
        except Exception:  # noqa: BLE001 - a limiter fault is not a verdict
            admitted = None
        if admitted is False:
            raise WalletRequestRefused(transport.refuse_rate_limited())
        if admitted is not True:
            raise WalletRequestRefused(_UNAVAILABLE)
        try:
            require_json_media_type(request.headers.get("content-type"))
            data = parse_json(await read_bounded_body(request, max_body_bytes))
        except BodyTooLarge:
            raise WalletRequestRefused(_TOO_LARGE) from None
        except (InvalidBody, ClientDisconnect):
            raise WalletRequestRefused(_INVALID_JSON) from None
        if not isinstance(data, dict):
            raise WalletRequestRefused(_INVALID)
        return data

    # The handlers take the Request only, so FastAPI reads no body on their behalf.
    @router.post(transport.challenge_path)
    async def issue_challenge(
        request: Request, principal: Annotated[AuthenticatedPrincipal, Depends(principal_dependency)]
    ) -> JSONResponse:
        body = await admitted_body(request, principal, WalletOperation.CHALLENGE)
        address = transport.parse_challenge(body)
        try:
            require_bytes(address, 20, "address", nonzero=True)
        except ChainValueError:
            raise WalletRequestRefused(_INVALID) from None
        issued = await run_in_threadpool(service.issue_challenge, principal.user_id, address)
        return JSONResponse(
            transport.render_challenge(issued),
            status_code=transport.challenge_status,
            headers=_headers(_request_id(request)),
        )

    @router.post(transport.proof_path)
    async def prove_and_bind(
        request: Request, principal: Annotated[AuthenticatedPrincipal, Depends(principal_dependency)]
    ) -> JSONResponse:
        proof = transport.parse_proof(await admitted_body(request, principal, WalletOperation.PROOF))
        outcome = await run_in_threadpool(
            service.prove_and_bind, principal.user_id, proof.challenge_id, proof.message, proof.signature
        )
        if outcome.status is not BindResult.BOUND:
            raise WalletRequestRefused(transport.refuse_outcome(outcome.status))
        return JSONResponse(
            transport.render_bound(outcome),
            status_code=transport.bound_status,
            headers=_headers(_request_id(request)),
        )

    @router.get(transport.current_path)
    async def current_binding(
        request: Request, principal: Annotated[AuthenticatedPrincipal, Depends(principal_dependency)]
    ) -> JSONResponse:
        if principal.role not in _WALLET_ROLES:
            raise WalletRequestRefused(_FORBIDDEN)
        binding = await run_in_threadpool(service.current_binding, principal.user_id)
        if binding is None:
            raise WalletRequestRefused(_NOT_FOUND)
        return JSONResponse(transport.render_current(binding, config.chain_id), headers=_headers(_request_id(request)))

    return router
