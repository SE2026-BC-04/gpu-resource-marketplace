"""Reserve one faucet claim of an authenticated account against the B04A and B04D ports (PROPOSED).

No adapter exists. The caller authenticates and authorizes the account and supplies the request key and the chain time
of the pinned chain; the request fingerprint is derived here from the configured token. Nothing here reads a clock. ``FaucetStore.reserve_claim`` inserts the claim and enqueues its ``MINT_CLAIM``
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
    ClaimStatus,
    FaucetLimits,
    FaucetStore,
    Reservation,
    ReserveResult,
    WalletStore,
    check_claim_action,
    claim_request_fingerprint,
)
from gpu_marketplace.chain_accounts.siwe_v1 import keccak256
from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import (
    MAX_BIGINT,
    ChainValueError,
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


class FaucetStoreConflict(FaucetUnavailable):
    """A store answered with something malformed or contradicting the call. Whether a claim exists is not known."""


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


def _checked_state(state: ClaimState) -> ClaimState:
    """A readback that is not a complete, well-formed claim is evidence of nothing, a rollback included."""
    try:
        require(isinstance(state, ClaimState), "state")
        require_bytes(state.claim_id, 32, "claim_id", nonzero=True)
        require_bytes(state.request_fingerprint, 32, "request_fingerprint")
        require(isinstance(state.state, ClaimStatus), "state")
        require_int(state.version, "version")
        require(isinstance(state.binding_id, UUID), "binding_id")
        require_bytes(state.recipient, 20, "recipient", nonzero=True)
        require_int(state.claim_epoch, "claim_epoch")
        start = state.claim_epoch * _SECONDS_PER_DAY
        require_int(state.expires_at, "expires_at", minimum=start + 1, maximum=start + _SECONDS_PER_DAY)
    except ChainValueError:
        raise FaucetStoreConflict from None
    return state


def _reserved(reservation: Reservation, claim_id: bytes) -> ClaimOutcome:
    """The outcome of ``reserve_claim`` for the call that drew ``claim_id``."""
    try:
        require(isinstance(reservation, Reservation), "reservation")
        result = reservation.result
        require(isinstance(result, ReserveResult), "result")
        if result is ReserveResult.RESERVED:
            require(reservation.claim_id == claim_id, "claim_id")
        elif result is ReserveResult.ALREADY_RESERVED:
            require_bytes(reservation.claim_id, 32, "claim_id", nonzero=True)
            require(reservation.claim_id != claim_id, "claim_id")
        else:
            require(reservation.claim_id is None, "claim_id")
        if result is ReserveResult.COOLDOWN:
            require(isinstance(reservation.cooldown_until, datetime), "cooldown_until")
        else:
            require(reservation.cooldown_until is None, "cooldown_until")
    except ChainValueError:
        raise FaucetStoreConflict from None
    return ClaimOutcome(ClaimOutcomeStatus(result.value), reservation.claim_id, reservation.cooldown_until)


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

    def _read(self, user_id: UUID, request_key: UUID) -> ClaimState | None:
        state = _call(lambda: self._claims.read_claim(self._config.token, user_id, request_key))
        return None if state is None else _checked_state(state)

    def claim(self, user_id: UUID, request_key: UUID, chain_time: int) -> ClaimOutcome:
        """``user_id`` is the authenticated account; ``chain_time`` is a chain block timestamp in unix seconds.

        Raises ``ChainValueError`` for a value of another type, ``FaucetUnavailable`` when a store does not answer and
        its subclass ``FaucetStoreConflict`` when the answer cannot be true.
        """
        require(isinstance(user_id, UUID), "user_id")
        require(isinstance(request_key, UUID), "request_key")
        require_int(chain_time, "chain_time", maximum=MAX_BIGINT - _SECONDS_PER_DAY)
        token = self._config.token
        request_fingerprint = claim_request_fingerprint(token)

        binding = _call(lambda: self._wallets.read_binding(user_id, token.chain_id))
        if binding is None:
            # A replay must still find its claim after the wallet has gone.
            state = self._read(user_id, request_key)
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
            state = self._read(user_id, request_key)
            if state is None:
                return ClaimOutcome(ClaimOutcomeStatus.NOT_RECORDED)
            if state.claim_id != action.action_id:
                # Another call's claim: its recipient and epoch are history, not compared with what was read now.
                return _existing(state, request_fingerprint)
            stored = (state.request_fingerprint, state.binding_id, state.recipient, state.claim_epoch, state.expires_at)
            sent = (request.request_fingerprint, request.binding_id, request.recipient, claim_epoch, expires_at)
            if stored != sent:
                raise FaucetStoreConflict from None
            return ClaimOutcome(ClaimOutcomeStatus.RESERVED, state.claim_id)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
            raise FaucetUnavailable from None

        return _reserved(reservation, action.action_id)
