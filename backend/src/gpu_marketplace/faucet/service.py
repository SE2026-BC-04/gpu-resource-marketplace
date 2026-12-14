"""Reserve one faucet claim of an authenticated account against the B04A and B04D ports (PROPOSED).

No adapter exists. The caller authenticates the account and supplies the request key, the request fingerprint and the
chain time; nothing here reads a clock. ``FaucetStore.reserve_claim`` inserts the claim and enqueues its ``MINT_CLAIM``
in one transaction and calls the eligibility rule under its lock, so this module decides no eligibility of its own.
The claim id is the ``action_id`` and ``business_id`` of the call (C-ABI ``CONTRACTS.md`` section 10.1), and the
expected digest is the one of ``SIGNING.md`` section 8. Minting, ``finish_claim`` and reconciliation are not here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from secrets import token_bytes
from uuid import UUID, uuid4

from gpu_marketplace.chain_accounts.ports import (
    ClaimRequest,
    ClaimState,
    FaucetLimits,
    FaucetStore,
    ReserveResult,
    WalletStore,
    check_claim_action,
)
from gpu_marketplace.chain_accounts.siwe_v1 import keccak256
from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import (
    MAX_BIGINT,
    CommitOutcomeUnknown,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)

_SECONDS_PER_DAY = 86400
_MINT_CLAIM_SELECTOR = keccak256(b"mintClaim(bytes32,address,uint64,uint64)")[:4]
_ACTION_DOMAIN = keccak256(b"FOXISM:ACTION:V1")


class ClaimOutcomeStatus(StrEnum):
    RESERVED = "RESERVED"
    ALREADY_RESERVED = "ALREADY_RESERVED"  # a replay; the claim may be in any state
    KEY_REUSED = "KEY_REUSED"
    COOLDOWN = "COOLDOWN"
    CAP_REACHED = "CAP_REACHED"
    BINDING_STALE = "BINDING_STALE"
    WALLET_NOT_BOUND = "WALLET_NOT_BOUND"
    NOT_RECORDED = "NOT_RECORDED"  # the commit was unknown and nothing is stored; retry with the same request key


@dataclass(frozen=True)
class ClaimOutcome:
    status: ClaimOutcomeStatus
    claim_id: bytes | None = None  # set for RESERVED and ALREADY_RESERVED
    cooldown_until: datetime | None = None  # set for COOLDOWN


class FaucetUnavailable(Exception):
    """A store did not answer. Fixed text; retrying with the same request key is safe."""

    def __init__(self) -> None:
        super().__init__("faucet unavailable")


@dataclass(frozen=True)
class FaucetConfig:
    """Deployment configuration. The claim lifetime and the daily cap are PENDING_PARAMS, so nothing has a default."""

    token: DeploymentKey
    limits: FaucetLimits
    claim_lifetime_seconds: int

    def __post_init__(self) -> None:
        require_int(self.claim_lifetime_seconds, "claim_lifetime_seconds", minimum=1, maximum=_SECONDS_PER_DAY)


def mint_claim_action(
    token: DeploymentKey,
    claim_id: bytes,
    recipient: bytes,
    claim_epoch: int,
    expires_at: int,
    obligation_id: UUID,
) -> NewAction:
    """The ``MINT_CLAIM`` of ``mintClaim(claimId, recipient, claimEpoch, expiresAt)`` on ``token``."""
    require_bytes(recipient, 20, "recipient", nonzero=True)
    require_int(claim_epoch, "claim_epoch")
    require_int(expires_at, "expires_at")
    # abi.encode of static types: one 32-byte word each. The claim id is in the call data but not in the digest.
    arguments = recipient.rjust(32, b"\0") + claim_epoch.to_bytes(32, "big") + expires_at.to_bytes(32, "big")
    digest = keccak256(
        _ACTION_DOMAIN
        + token.deployment_id
        + token.contract.rjust(32, b"\0")
        + _MINT_CLAIM_SELECTOR.ljust(32, b"\0")
        + arguments
    )
    action = NewAction(
        deployment=token,
        action_id=claim_id,
        kind=ActionKind.MINT_CLAIM,
        selector=_MINT_CLAIM_SELECTOR,
        calldata=_MINT_CLAIM_SELECTOR + claim_id + arguments,
        decision=None,
        expected_digest=digest,
        business_id=claim_id,
        obligation_id=obligation_id,
    )
    check_claim_action(action)
    return action


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
        raise FaucetUnavailable from None


def _existing(state: ClaimState, request_fingerprint: bytes) -> ClaimOutcome:
    if state.request_fingerprint != request_fingerprint:
        return ClaimOutcome(ClaimOutcomeStatus.KEY_REUSED)
    return ClaimOutcome(ClaimOutcomeStatus.ALREADY_RESERVED, state.claim_id)


class FaucetService:
    def __init__(
        self,
        wallets: WalletStore,
        claims: FaucetStore,
        config: FaucetConfig,
        *,
        new_claim_id: Callable[[], bytes] = lambda: token_bytes(32),
        new_obligation_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._wallets = wallets
        self._claims = claims
        self._config = config
        self._new_claim_id = new_claim_id
        self._new_obligation_id = new_obligation_id

    def claim(self, user_id: UUID, request_key: UUID, request_fingerprint: bytes, chain_time: int) -> ClaimOutcome:
        """``user_id`` is the authenticated account; ``chain_time`` is a chain block timestamp in unix seconds.

        Raises ``ChainValueError`` for a value of another type and ``FaucetUnavailable`` when a store does not answer.
        """
        require(isinstance(user_id, UUID), "user_id")
        require(isinstance(request_key, UUID), "request_key")
        require_bytes(request_fingerprint, 32, "request_fingerprint")
        require_int(chain_time, "chain_time", maximum=MAX_BIGINT - _SECONDS_PER_DAY)
        token = self._config.token

        binding = _call(lambda: self._wallets.read_binding(user_id, token.chain_id))
        if binding is None:
            # A replay must still find its claim after the wallet has gone.
            state = _call(lambda: self._claims.read_claim(token, user_id, request_key))
            if state is None:
                return ClaimOutcome(ClaimOutcomeStatus.WALLET_NOT_BOUND)
            return _existing(state, request_fingerprint)

        claim_epoch = chain_time // _SECONDS_PER_DAY
        # mintClaim requires the expiry to be inside the epoch of the claim, its end included.
        expires_at = min(chain_time + self._config.claim_lifetime_seconds, (claim_epoch + 1) * _SECONDS_PER_DAY)
        request = ClaimRequest(
            user_id=user_id,
            request_key=request_key,
            request_fingerprint=request_fingerprint,
            binding_id=binding.binding_id,
            recipient=binding.address,
            claim_epoch=claim_epoch,
            expires_at=expires_at,
        )
        action = mint_claim_action(
            token, self._new_claim_id(), binding.address, claim_epoch, expires_at, self._new_obligation_id()
        )

        try:
            reservation = self._claims.reserve_claim(request, self._config.limits, action)
        except CommitOutcomeUnknown:
            # Read back once; never resend and never draw another claim id.
            state = _call(lambda: self._claims.read_claim(token, user_id, request_key))
            if state is None:
                return ClaimOutcome(ClaimOutcomeStatus.NOT_RECORDED)
            if state.claim_id == action.action_id:
                return ClaimOutcome(ClaimOutcomeStatus.RESERVED, state.claim_id)
            return _existing(state, request_fingerprint)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
            raise FaucetUnavailable from None

        if reservation.result is ReserveResult.COOLDOWN:
            return ClaimOutcome(ClaimOutcomeStatus.COOLDOWN, cooldown_until=reservation.cooldown_until)
        return ClaimOutcome(ClaimOutcomeStatus(reservation.result.value), reservation.claim_id)
