"""PROPOSED B04A ports for C-WALLET and C-FAUCET (interface §2.1, §5.3).

No adapter, table or grant exists. C-WALLET loads the stored message, compares the submitted text with it byte for
byte and recovers the signer outside the transaction (C-ABI ``SIGNING.md`` section 2); ``consume_and_bind`` re-checks
account, expiry, unused state and binding version under lock. Limits are the caller's configuration.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import (
    MAX_UINT256,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)


class ChallengePurpose(StrEnum):
    """The words named in the signed statement (``SIGNING.md`` section 2.1)."""

    BIND = "BIND"
    REBIND = "REBIND"


MessageRenderer = Callable[[UUID, datetime, datetime], str]
"""``(challenge_id, issued_at, expires_at)`` to the exact text to sign. Pure: the store calls it inside its insert."""


@dataclass(frozen=True)
class NewChallenge:
    user_id: UUID
    chain_id: int
    address: bytes
    domain: str
    purpose: ChallengePurpose
    binding_version: int  # current at issue, from ``read_binding``; 0 when there is none
    nonce_digest: bytes  # lookup key; the nonce itself is only inside the stored message
    render: MessageRenderer
    ttl: timedelta

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id")
        require_bytes(self.address, 20, "address", nonzero=True)
        require(type(self.domain) is str and self.domain, "domain")
        require(isinstance(self.purpose, ChallengePurpose), "purpose")
        require_int(self.binding_version, "binding_version")
        require_bytes(self.nonce_digest, 32, "nonce_digest", nonzero=True)
        require(callable(self.render), "render")
        require(type(self.ttl) is timedelta and self.ttl > timedelta(0), "ttl")


@dataclass(frozen=True)
class IssuedChallenge:
    challenge_id: UUID
    issued_at: datetime
    expires_at: datetime
    message: str


@dataclass(frozen=True)
class StoredChallenge:
    """What verification compares against. ``binding_version`` is the one stored at issue."""

    challenge: IssuedChallenge
    user_id: UUID
    chain_id: int
    address: bytes
    domain: str
    purpose: ChallengePurpose
    binding_version: int
    consumed_at: datetime | None


class BindResult(StrEnum):
    BOUND = "BOUND"
    NOT_FOUND = "NOT_FOUND"  # unknown, another account's, or the account is not active
    EXPIRED = "EXPIRED"
    CONSUMED = "CONSUMED"  # every second submission, also the same proof again
    ADDRESS_IN_USE = "ADDRESS_IN_USE"
    STALE_VERSION = "STALE_VERSION"
    PURPOSE_MISMATCH = "PURPOSE_MISMATCH"  # BIND needs no ACTIVE binding, REBIND needs one


@dataclass(frozen=True)
class Binding:
    result: BindResult
    binding_id: UUID | None  # set for BOUND
    version: int | None


@dataclass(frozen=True)
class CurrentBinding:
    """The ACTIVE binding of one account on one chain."""

    binding_id: UUID
    address: bytes
    version: int


@dataclass(frozen=True)
class ChallengeState:
    challenge: IssuedChallenge
    user_id: UUID
    consumed_at: datetime | None
    binding_id: UUID | None  # the binding this consumption made, even if revoked since; ``read_binding`` is current
    version: int | None


class WalletStore(Protocol):
    def issue_challenge(self, challenge: NewChallenge) -> IssuedChallenge:
        """Store the challenge with the text ``render`` returns for it."""
        ...

    def load_challenge(self, challenge_id: UUID, user_id: UUID) -> StoredChallenge | None:
        """``None`` for an unknown challenge or another account's."""
        ...

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        """Chooses BIND or REBIND, gives C-FAUCET the recipient and is read again after an unknown COMMIT."""
        ...

    def consume_and_bind(self, challenge_id: UUID, user_id: UUID) -> Binding:
        """Valid only while the database clock is before ``expires_at``; at or after it the result is ``EXPIRED``.

        The stored ``binding_version`` must equal the current one and the stored purpose must fit it; a refusal
        consumes nothing. Raises ``CommitOutcomeUnknown``: ``read_challenge`` shows whether it was consumed and the
        binding it made.
        """
        ...

    def read_challenge(self, nonce_digest: bytes) -> ChallengeState | None:
        """Readback for ``issue_challenge`` and ``consume_and_bind``.

        It takes the lock of the nonce that both calls hold, so it returns only after a transaction in doubt has ended:
        a challenge that is unused then was rolled back, and a consumed one shows the binding it made.
        """
        ...


@dataclass(frozen=True)
class FaucetLimits:
    """``amount`` and ``daily_cap`` are token base units. The supply cap stays a manifest and contract check."""

    amount: int
    cooldown: timedelta
    daily_cap: int

    def __post_init__(self) -> None:
        require_int(self.amount, "amount", minimum=1, maximum=MAX_UINT256)
        require(type(self.cooldown) is timedelta and self.cooldown > timedelta(0), "cooldown")
        require_int(self.daily_cap, "daily_cap", minimum=self.amount, maximum=MAX_UINT256)


_SECONDS_PER_DAY = 86400


@dataclass(frozen=True)
class ClaimRequest:
    """``claim_epoch`` comes from chain time, ``expires_at`` is in unix seconds inside that UTC day."""

    user_id: UUID
    request_key: UUID
    request_fingerprint: bytes
    binding_id: UUID
    recipient: bytes
    claim_epoch: int
    expires_at: int

    def __post_init__(self) -> None:
        require_bytes(self.request_fingerprint, 32, "request_fingerprint")
        require_bytes(self.recipient, 20, "recipient", nonzero=True)
        require_int(self.claim_epoch, "claim_epoch")
        start = self.claim_epoch * _SECONDS_PER_DAY
        require_int(self.expires_at, "expires_at", minimum=start + 1, maximum=start + _SECONDS_PER_DAY)


def check_claim_action(action: NewAction) -> None:
    """The claim id of a ``MINT_CLAIM`` is its ``action_id`` and its ``business_id``."""
    require(action.kind is ActionKind.MINT_CLAIM, "kind")
    require(action.business_id == action.action_id, "business_id")


_REQUEST_DOMAIN = b"FOXISM:FAUCET-REQUEST:V1\x00"


def claim_request_fingerprint(token: DeploymentKey) -> bytes:
    """The ``request_fingerprint`` of a faucet claim, version 1 (DEC-P3-CFAUCET-SERVICE-01, D1).

    SHA-256 of these bytes: the ASCII ``FOXISM:FAUCET-REQUEST:V1`` and one zero byte, ``chain_id`` as 8 bytes
    big-endian, the 20 bytes of ``contract``, the 32 bytes of ``deployment_id``. The server derives it; a claim request
    has no business payload. Another set of fields needs another version.
    """
    preimage = _REQUEST_DOMAIN + token.chain_id.to_bytes(8, "big") + token.contract + token.deployment_id
    return sha256(preimage).digest()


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


@dataclass(frozen=True)
class ClaimFacts:
    """Gathered by the store under its lock. Every RESERVED and MINTED claim counts."""

    account_last_claim_at: datetime | None
    wallet_last_claim_at: datetime | None
    claimed_in_epoch: int  # base units of the request's ``claim_epoch``


@dataclass(frozen=True)
class Eligibility:
    result: ReserveResult  # RESERVED means eligible
    cooldown_until: datetime | None

    def __post_init__(self) -> None:
        require(
            self.result in (ReserveResult.RESERVED, ReserveResult.COOLDOWN, ReserveResult.CAP_REACHED), "result"
        )
        require((self.cooldown_until is not None) == (self.result is ReserveResult.COOLDOWN), "cooldown_until")


class EligibilityRule(Protocol):
    """C-FAUCET's pure rule; the store calls it inside the lock with database time."""

    def __call__(self, facts: ClaimFacts, limits: FaucetLimits, now: datetime) -> Eligibility: ...


class FinishResult(StrEnum):
    MINTED = "MINTED"
    RELEASED = "RELEASED"
    STILL_OPEN = "STILL_OPEN"


class ClaimStatus(StrEnum):
    RESERVED = "RESERVED"
    MINTED = "MINTED"
    RELEASED = "RELEASED"


@dataclass(frozen=True)
class ClaimState:
    claim_id: bytes
    request_fingerprint: bytes
    state: ClaimStatus
    version: int
    binding_id: UUID
    recipient: bytes
    claim_epoch: int
    expires_at: int


class FaucetStore(Protocol):
    def reserve_claim(self, request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        """Insert the claim and enqueue its ``MINT_CLAIM`` in one transaction.

        The claim id is ``action.action_id`` (``check_claim_action``), ``action.deployment`` is the token and
        ``action.obligation_id`` is the id of the claim row.

        ``(user_id, request_key)`` is unique across deployments. A claim already stored under it is answered first,
        before binding, cooldown and cap: ``ALREADY_RESERVED`` for the same fingerprint, ``KEY_REUSED`` for another.
        A new claim needs an active account and its active binding, both checked in this transaction; a recipient or
        chain that does not match the binding is ``BINDING_STALE``. Eligibility is the ``EligibilityRule`` the store was
        built with.
        """
        ...

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult: ...

    def read_claim(self, deployment: DeploymentKey, user_id: UUID, request_key: UUID) -> ClaimState | None:
        """Readback for ``reserve_claim``: the claim of ``(user_id, request_key)``, whichever deployment reserved it.

        It serializes on that key, so ``None`` after ``CommitOutcomeUnknown`` means the commit did not happen. A lock on
        ``deployment`` alone is not enough for that.
        """
        ...

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        """Readback for ``finish_claim``."""
        ...
