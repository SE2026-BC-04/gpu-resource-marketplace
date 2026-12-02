"""Reusable fixtures for purpose-scoped internal service-token guards (TV3-P2C-09).

The same case list serves the callback dependency here and can be reused by the
dispatch guard owner (TV5). Tokens are canonical 32-byte base64url values created
in memory per call; nothing here is a secret or is written anywhere.
"""

from __future__ import annotations

import base64
import secrets
from dataclasses import dataclass


def new_service_token() -> str:
    """Return a fresh canonical unpadded base64url encoding of 32 random bytes."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class AuthCase:
    case_id: str
    headers: dict[str, str | bytes]
    accepted: bool


def service_token_cases(expected: str, opposite: str, user_jwt: str) -> list[AuthCase]:
    """Standard accept/reject matrix for one service-token direction.

    ``expected`` is the configured token, ``opposite`` the other direction's token and
    ``user_jwt`` an end-user access token. Only the first case is accepted.
    """
    wrong_same_length = ("A" if expected[0] != "A" else "B") + expected[1:]
    return [
        AuthCase("correct", {"Authorization": f"Bearer {expected}"}, True),
        AuthCase("correct-scheme-lowercase", {"Authorization": f"bearer {expected}"}, True),
        AuthCase("wrong-token", {"Authorization": f"Bearer {wrong_same_length}"}, False),
        AuthCase("wrong-length", {"Authorization": f"Bearer {expected[:-1]}"}, False),
        AuthCase("missing-header", {}, False),
        AuthCase("empty-bearer", {"Authorization": "Bearer "}, False),
        AuthCase("basic-scheme", {"Authorization": f"Basic {expected}"}, False),
        AuthCase("no-scheme", {"Authorization": expected}, False),
        AuthCase("double-space", {"Authorization": f"Bearer  {expected}"}, False),
        AuthCase("trailing-space", {"Authorization": f"Bearer {expected} "}, False),
        AuthCase("token-with-inner-space", {"Authorization": f"Bearer {expected[:10]} {expected[10:]}"}, False),
        AuthCase("non-ascii", {"Authorization": f"Bearer {expected}".encode("ascii") + b"\xe9"}, False),
        AuthCase("user-jwt", {"Authorization": f"Bearer {user_jwt}"}, False),
        AuthCase("opposite-direction-token", {"Authorization": f"Bearer {opposite}"}, False),
    ]
