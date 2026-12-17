"""TEST DOUBLES for the two injected interfaces of ``chain_accounts/wallet_router.py``. Not production code.

``ContractTransport`` writes down the wire contract TV1 approved in DEC-P3-CWALLET-HTTP-01 (#325 comment 7811006055,
sections (a) to (c) of the proposal, comment 7807550253), so that tests can hold the router to it. The limiters stand
for options R1 and R2 of that proposal; neither has a window, a production number or a memory bound.
"""

from __future__ import annotations

import re
import threading
from datetime import UTC
from typing import Any
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import BindResult, IssuedChallenge
from gpu_marketplace.chain_accounts.siwe_v1 import ProofRefusal, parse_eip55
from gpu_marketplace.chain_accounts.wallet_router import (
    Refusal,
    WalletOperation,
    WalletProof,
    WalletRequestRefused,
)
from gpu_marketplace.chain_accounts.wallet_service import ProofOutcome

CHALLENGE_PATH = "/api/v1/wallet/challenges"
PROOF_PATH = "/api/v1/wallet/bindings"

_SIGNATURE = re.compile(r"0x[0-9a-fA-F]{130}")
_UNKNOWN_FIELD = Refusal(400, "UNKNOWN_FIELD", "The request contains an unknown field.")
_INVALID = Refusal(422, "VALIDATION_ERROR", "The request contains invalid values.")
_PROOF_INVALID = Refusal(422, "WALLET_PROOF_INVALID", "The wallet proof is not valid.")
_EXPIRED = Refusal(409, "WALLET_CHALLENGE_EXPIRED", "The wallet challenge has expired.")
_STALE = Refusal(409, "WALLET_BINDING_STALE", "The wallet binding has changed. Request a new challenge.")
_REFUSALS: dict[BindResult | ProofRefusal, Refusal] = {
    BindResult.NOT_FOUND: Refusal(404, "WALLET_CHALLENGE_NOT_FOUND", "The wallet challenge was not found."),
    BindResult.CONSUMED: Refusal(409, "WALLET_CHALLENGE_CONSUMED", "The wallet challenge was already used."),
    BindResult.EXPIRED: _EXPIRED,
    BindResult.STALE_VERSION: _STALE,
    BindResult.PURPOSE_MISMATCH: _STALE,
    BindResult.ADDRESS_IN_USE: Refusal(409, "WALLET_ADDRESS_IN_USE", "The wallet address is already in use."),
    ProofRefusal.CHALLENGE_EXPIRED: _EXPIRED,
    ProofRefusal.MESSAGE_MISMATCH: _PROOF_INVALID,
    ProofRefusal.SIGNATURE_LENGTH: _PROOF_INVALID,
    ProofRefusal.SIGNATURE_V: _PROOF_INVALID,
    ProofRefusal.SIGNATURE_SCALAR: _PROOF_INVALID,
    ProofRefusal.SIGNATURE_HIGH_S: _PROOF_INVALID,
    ProofRefusal.RECOVERY_FAILED: _PROOF_INVALID,
    ProofRefusal.SIGNER_MISMATCH: _PROOF_INVALID,
}


def _strings(body: dict[str, Any], *names: str) -> list[str]:
    if set(body) - set(names):
        raise WalletRequestRefused(_UNKNOWN_FIELD)
    values = [body.get(name) for name in names]
    if any(type(value) is not str for value in values):
        raise WalletRequestRefused(_INVALID)
    return values  # type: ignore[return-value]


class ContractTransport:
    challenge_path = CHALLENGE_PATH
    proof_path = PROOF_PATH
    challenge_status = 201
    bound_status = 200
    unauthenticated_code = "UNAUTHORIZED"

    def parse_challenge(self, body: dict[str, Any]) -> bytes:
        (address,) = _strings(body, "address")
        try:
            return parse_eip55(address)
        except ValueError:
            raise WalletRequestRefused(_INVALID) from None

    def parse_proof(self, body: dict[str, Any]) -> WalletProof:
        challenge_id, message, signature = _strings(body, "challenge_id", "message", "signature")
        try:
            parsed = UUID(challenge_id)
        except ValueError:
            raise WalletRequestRefused(_INVALID) from None
        if parsed.version != 4 or str(parsed) != challenge_id or not _SIGNATURE.fullmatch(signature):
            raise WalletRequestRefused(_INVALID)
        return WalletProof(parsed, message, bytes.fromhex(signature[2:]))

    def render_challenge(self, issued: IssuedChallenge) -> dict[str, Any]:
        # The signed text states milliseconds; API Contract 3.1 asks for six fractional digits.
        expires_at = issued.expires_at.astimezone(UTC)
        expires_at = expires_at.replace(microsecond=expires_at.microsecond // 1000 * 1000)
        return {
            "challenge_id": str(issued.challenge_id),
            "message": issued.message,
            "expires_at": expires_at.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        }

    def render_bound(self, outcome: ProofOutcome) -> dict[str, Any]:
        return {"binding_id": str(outcome.binding_id), "version": outcome.version, "purpose": outcome.purpose.value}

    def refuse_outcome(self, status: BindResult | ProofRefusal) -> Refusal:
        return _REFUSALS[status]

    def refuse_rate_limited(self) -> Refusal:
        return Refusal(429, "RATE_LIMITED", "Too many requests.")


class AlwaysAdmitLimiter:
    """TEST DOUBLE of option R1."""

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        return True


class CountingLimiter:
    """TEST DOUBLE of option R2: a count per account and operation in this process that never resets."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._counts: dict[tuple[UUID, WalletOperation], int] = {}
        self._lock = threading.Lock()

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        with self._lock:
            count = self._counts.get((user_id, operation), 0)
            if count >= self._limit:
                return False
            self._counts[user_id, operation] = count + 1
            return True
