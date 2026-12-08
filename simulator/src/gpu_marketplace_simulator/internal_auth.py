"""Authentication helpers shared by Simulator internal service routes."""
from __future__ import annotations

import hmac
from collections.abc import Sequence

from pydantic import SecretStr


def manager_bearer_token_matches(
    authorization_values: Sequence[str], manager_token: SecretStr | None
) -> bool:
    """Apply the existing Manager Bearer policy without exposing credentials."""
    if manager_token is None or not manager_token.get_secret_value():
        return False
    if len(authorization_values) != 1:
        return False

    authorization = authorization_values[0]
    scheme, separator, supplied_token = authorization.partition(" ")
    if not separator or not scheme.isascii() or scheme.lower() != "bearer":
        return False
    if not supplied_token or any(character.isspace() for character in supplied_token):
        return False

    expected_token = manager_token.get_secret_value()
    return hmac.compare_digest(
        supplied_token.encode("utf-8"), expected_token.encode("utf-8")
    )
