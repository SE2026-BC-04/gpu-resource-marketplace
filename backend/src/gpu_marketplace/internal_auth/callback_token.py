"""FastAPI dependency that authenticates the Simulator -> API callback (TV3-P2C-09).

Only ``Authorization: Bearer <callback token>`` is accepted. When a token is
configured, the opposite direction token (Manager dispatch), every end-user access
token and any malformed, repeated or missing credential are refused with the same
``401 UNAUTHENTICATED`` and a Bearer challenge, so a caller learns nothing about why.
An unprovisioned server-side token fails closed with ``503 DEPENDENCY_UNAVAILABLE``
(as the dispatch endpoint does) and writes one redacted log record.

This module reads no database, no request body and no clock, and it never logs a token
or a header. It deliberately does not import the user-JWT code of ``identity``: the
service tokens, the user token signing secret and the Worker signing keys are three
separate secret purposes (api-contract.md section 13.3).

Contract of the isolated guard. The ``token`` argument is the validated
``Settings.simulator_callback_token`` (canonical 32-byte unpadded base64url) or None.
The guard does not re-validate it: it compares the presented credential with that one
value in constant time. It therefore refuses the other direction's token only when the
two directions are provisioned with different values.

ACTIVATION GATE (not provided or checked here): distinct values per service and
direction, entropy and provisioning of those values, and verification of the composed
runtime configuration. Separate environment variable names alone prove none of these.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request
from pydantic import SecretStr

_LOGGER = logging.getLogger("gpu_marketplace.internal_auth.callback_token")
# A canonical token is 43 characters; anything far above that is refused unread.
_MAX_AUTHORIZATION_LENGTH = len("Bearer ") + 128


def _supplied_token(values: list[str]) -> bytes | None:
    """Return the Bearer token bytes, or None for any other shape."""
    if len(values) != 1:
        return None
    value = values[0]
    if len(value) > _MAX_AUTHORIZATION_LENGTH or not value.isascii():
        return None
    scheme, separator, token = value.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token:
        return None
    if any(character.isspace() for character in token):
        return None
    return token.encode("ascii")


@dataclass(frozen=True, slots=True)
class CallbackAuthFailure:
    """A refused request, described without any part of the token or header."""

    status_code: int
    code: str
    message: str
    headers: dict[str, str]


def check_callback_token(request: Request, token: SecretStr | None) -> CallbackAuthFailure | None:
    """Return None for the configured callback Bearer token, else why it is refused.

    Reads the ``Authorization`` header only, never the body. A route that renders its own
    error envelope calls this before it touches the body.
    """
    expected = token.get_secret_value().encode("utf-8") if token is not None else b""
    if not expected:
        # Redacted: the record names the condition only.
        _LOGGER.error("callback_token_not_configured")
        return CallbackAuthFailure(
            503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.", {}
        )
    supplied = _supplied_token(request.headers.getlist("authorization"))
    if supplied is None or not hmac.compare_digest(supplied, expected):
        return CallbackAuthFailure(
            401,
            "UNAUTHENTICATED",
            "Simulator authentication is required.",
            {"WWW-Authenticate": "Bearer"},
        )
    return None


def create_callback_token_dependency(token: SecretStr | None) -> Callable[[Request], None]:
    """Build a FastAPI guard around ``check_callback_token`` for one configured token."""

    def require_simulator_callback_token(request: Request) -> None:
        failure = check_callback_token(request, token)
        if failure is not None:
            raise HTTPException(
                status_code=failure.status_code,
                detail={"code": failure.code, "message": failure.message},
                headers=failure.headers or None,
            )

    return require_simulator_callback_token
