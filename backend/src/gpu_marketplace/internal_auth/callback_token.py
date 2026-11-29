"""FastAPI dependency that authenticates the Simulator -> API callback (TV3-P2C-09).

Only ``Authorization: Bearer <SIMULATOR_CALLBACK_TOKEN>`` is accepted. The opposite
direction token (Manager dispatch), every end-user access token and any malformed or
missing credential are refused with the same ``401`` and a Bearer challenge, so a
caller learns nothing about why. A missing server-side configuration fails closed the
same way and writes one redacted log record.

This module reads no database, no request body and no clock, and it never logs a token
or a header. It deliberately does not import the user-JWT code of ``identity``: the
service tokens, the user token signing secret and the Worker signing keys are three
separate secret purposes (api-contract.md section 13.3).
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable

from fastapi import HTTPException, Request
from pydantic import SecretStr

_LOGGER = logging.getLogger("gpu_marketplace.internal_auth.callback_token")
_CHALLENGE = {"WWW-Authenticate": "Bearer"}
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


def create_callback_token_dependency(token: SecretStr | None) -> Callable[[Request], None]:
    """Build the guard for one configured callback token (or ``None`` = fail closed)."""
    expected = token.get_secret_value().encode("utf-8") if token is not None else b""

    def require_simulator_callback_token(request: Request) -> None:
        if not expected:
            # Redacted: the record names the condition only.
            _LOGGER.error("callback_token_not_configured")
            raise HTTPException(status_code=401, headers=_CHALLENGE)
        supplied = _supplied_token(request.headers.getlist("authorization"))
        if supplied is None or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, headers=_CHALLENGE)

    return require_simulator_callback_token
