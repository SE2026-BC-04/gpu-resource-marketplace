"""PROPOSED B04A ports for C-WALLET and C-FAUCET (interface §2.1, §5.3).

No adapter, table or grant exists. Signature verification happens before ``consume_and_bind``, outside the transaction;
the call re-checks expiry, ownership and consumption under lock. Limits are the caller's configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_relay.ports import NewAction
from gpu_marketplace.common.chain_values import MAX_UINT256, require, require_bytes, require_int


class ChallengePurpose(StrEnum):
    LINK = "LINK"
    REBIND = "REBIND"


@dataclass(frozen=True)
class NewChallenge:
    user_id: UUID
    chain_id: int
    address: bytes
    domain: str
    purpose: ChallengePurpose
    nonce_digest: bytes  # the nonce itself is never passed or stored
    ttl: timedelta

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id")
        require_bytes(self.address, 20, "address", nonzero=True)
        require(type(self.domain) is str and self.domain, "domain")
        require(isinstance(self.purpose, ChallengePurpose), "purpose")
        require_bytes(self.nonce_digest, 32, "nonce_digest", nonzero=True)
        require(type(self.ttl) is timedelta and self.ttl > timedelta(0), "ttl")


@dataclass(frozen=True)
class IssuedChallenge:
    challenge_id: UUID
    issued_at: datetime
    expires_at: datetime


class BindResult(StrEnum):
    BOUND = "BOUND"
    ALREADY_BOUND = "ALREADY_BOUND"  # same challenge, same user
    EXPIRED = "EXPIRED"
    CONSUMED = "CONSUMED"
    ADDRESS_IN_USE = "ADDRESS_IN_USE"
    STALE_VERSION = "STALE_VERSION"


@dataclass(frozen=True)
class Binding:
    result: BindResult
    binding_id: UUID | None  # set for BOUND and ALREADY_BOUND
    version: int | None


@dataclass(frozen=True)
class ChallengeState:
    challenge: IssuedChallenge
    user_id: UUID
    consumed_at: datetime | None
    binding_id: UUID | None  # ACTIVE binding of this user, chain and address, if consumed
    version: int | None


class WalletStore(Protocol):
    def issue_challenge(self, challenge: NewChallenge) -> IssuedChallenge: ...

    def consume_and_bind(self, challenge_id: UUID, user_id: UUID, expected_version: int) -> Binding:
        """``expected_version`` is the current binding version, 0 when the user has none on that chain.

        Raises ``CommitOutcomeUnknown``: ``read_challenge`` shows whether it was consumed and the binding it made.
        """
        ...

    def read_challenge(self, nonce_digest: bytes) -> ChallengeState | None:
        """Readback for ``issue_challenge`` and ``consume_and_bind``."""
        ...


@dataclass(frozen=True)
class FaucetLimits:
    amount: int
    cooldown: timedelta
    daily_cap: int

    def __post_init__(self) -> None:
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require(type(self.cooldown) is timedelta and self.cooldown >= timedelta(0), "cooldown")
        require_int(self.daily_cap, "daily_cap", minimum=1, maximum=MAX_UINT256)


@dataclass(frozen=True)
class ClaimRequest:
    user_id: UUID
    request_key: UUID
    request_fingerprint: bytes
    binding_id: UUID

    def __post_init__(self) -> None:
        require_bytes(self.request_fingerprint, 32, "request_fingerprint")


class ReserveResult(StrEnum):
    RESERVED = "RESERVED"
    ALREADY_RESERVED = "ALREADY_RESERVED"
    KEY_REUSED = "KEY_REUSED"  # other fingerprint
    COOLDOWN = "COOLDOWN"
    CAP_REACHED = "CAP_REACHED"
    BINDING_STALE = "BINDING_STALE"


@dataclass(frozen=True)
class Reservation:
    result: ReserveResult
    claim_id: bytes | None  # set for RESERVED and ALREADY_RESERVED
    cooldown_until: datetime | None  # set for COOLDOWN


class FinishResult(StrEnum):
    MINTED = "MINTED"
    RELEASED = "RELEASED"
    STILL_OPEN = "STILL_OPEN"


@dataclass(frozen=True)
class ClaimState:
    claim_id: bytes
    request_fingerprint: bytes
    state: str  # RESERVED, MINTED or RELEASED
    version: int


class FaucetStore(Protocol):
    def reserve_claim(self, request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        """Insert the claim and enqueue its ``MINT_CLAIM`` in one transaction."""
        ...

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult: ...

    def read_claim(self, user_id: UUID, request_key: UUID) -> ClaimState | None:
        """Readback for ``reserve_claim``."""
        ...

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        """Readback for ``finish_claim``."""
        ...
