"""Issue a wallet challenge and bind on a proof of it, over the B04A ``WalletStore`` port (PROPOSED).

The caller authenticates and authorizes the account. Signature recovery happens here, between two store calls and so
outside any transaction; ``consume_and_bind`` still decides account status, expiry by the database clock, unused state,
binding version and purpose (C-ABI ``SIGNING.md`` section 2). A rebind is the ``BOUND`` of a ``REBIND`` challenge: the
outcome carries the purpose. Nothing is logged, and no error carries the message, the nonce or the signature.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_hex
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import (
    Binding,
    BindResult,
    ChallengePurpose,
    ChallengeState,
    CurrentBinding,
    IssuedChallenge,
    NewChallenge,
    StoredChallenge,
    WalletStore,
)
from gpu_marketplace.chain_accounts.siwe_v1 import (
    AddressRecovery,
    ProofRefusal,
    WalletProofError,
    challenge_renderer,
    verify_wallet_proof,
)
from gpu_marketplace.common.chain_values import (
    CommitOutcomeUnknown,
    require,
    require_bytes,
    require_int,
)

_NONCE_BYTES = 16  # 128 bits, 32 hex characters
_NONCE_LINE = re.compile(r"^Nonce: ([A-Za-z0-9]{22,})$", re.MULTILINE)
_URI_LINE = re.compile(r"^URI: ([!-~]+)$", re.MULTILINE)
_CONTEXT_TEXT = re.compile(r"[!-~]+")  # what the signed message accepts as domain and URI
_DOMAIN_LENGTH = 255  # wallet_challenges.domain


@dataclass(frozen=True)
class WalletConfig:
    """Deployment configuration. The challenge lifetime is PENDING_PARAMS, so nothing has a default."""

    chain_id: int
    domain: str
    uri: str
    challenge_ttl: timedelta

    def __post_init__(self) -> None:
        require_int(self.chain_id, "chain_id", minimum=1)
        for name, value in (("domain", self.domain), ("uri", self.uri)):
            require(type(value) is str and _CONTEXT_TEXT.fullmatch(value), name)
        require(len(self.domain) <= _DOMAIN_LENGTH, "domain")
        require(
            type(self.challenge_ttl) is timedelta and self.challenge_ttl >= timedelta(milliseconds=1), "challenge_ttl"
        )


@dataclass(frozen=True)
class ProofOutcome:
    """``status`` is the store's label, or the ``ProofRefusal`` of a proof that never reached the store's write."""

    status: BindResult | ProofRefusal
    binding_id: UUID | None = None  # set for BOUND, as are ``version`` and ``purpose``
    version: int | None = None
    purpose: ChallengePurpose | None = None


class WalletUnavailable(Exception):
    """The call has no known result. Fixed text.

    A challenge that was asked for is requested again. A proof may be submitted again: if the challenge was consumed
    the answer is ``CONSUMED`` and ``read_binding`` shows the current binding; if it was not, the proof is judged as
    for a first submission and is refused, for instance as expired, once its time has passed.
    """

    def __init__(self) -> None:
        super().__init__("wallet service unavailable")


class WalletStoreConflict(WalletUnavailable):
    """The store answered with something malformed or contradicting the call. Whether it wrote is not known."""


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
        raise WalletUnavailable from None


def _nonce_digest(nonce: str) -> bytes:
    """The lookup key of a challenge. Issue and the readback of a consumption both use it."""
    return sha256(nonce.encode("ascii")).digest()


def _checked(condition: object) -> None:
    if not condition:
        raise WalletStoreConflict


def _bound(binding_id: object, version: object, stored: StoredChallenge) -> ProofOutcome:
    _checked(isinstance(binding_id, UUID) and type(version) is int and version == stored.binding_version + 1)
    return ProofOutcome(BindResult.BOUND, binding_id, version, stored.purpose)


class WalletService:
    def __init__(
        self,
        wallets: WalletStore,
        config: WalletConfig,
        recovery: AddressRecovery,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._wallets = wallets
        self._config = config
        self._recovery = recovery
        self._clock = clock

    def issue_challenge(self, user_id: UUID, address: bytes) -> IssuedChallenge:
        """``user_id`` is the authenticated account; ``address`` is the 20 bytes of the wallet to link.

        Raises ``ChainValueError`` for a value of another type and ``WalletUnavailable`` when no challenge is known to
        be stored. The purpose is ``REBIND`` when the account has a binding on the chain, else ``BIND``.
        """
        require(isinstance(user_id, UUID), "user_id")
        require_bytes(address, 20, "address", nonzero=True)
        config = self._config

        current = _call(lambda: self._wallets.read_binding(user_id, config.chain_id))
        purpose = ChallengePurpose.BIND if current is None else ChallengePurpose.REBIND
        nonce = token_hex(_NONCE_BYTES)
        request = NewChallenge(
            user_id=user_id,
            chain_id=config.chain_id,
            address=address,
            domain=config.domain,
            purpose=purpose,
            binding_version=0 if current is None else current.version,
            nonce_digest=_nonce_digest(nonce),
            render=challenge_renderer(
                domain=config.domain,
                uri=config.uri,
                address=address,
                chain_id=config.chain_id,
                purpose=purpose,
                nonce=nonce,
            ),
            ttl=config.challenge_ttl,
        )

        try:
            issued = self._wallets.issue_challenge(request)
        except CommitOutcomeUnknown:
            # Read back once; never resend. A challenge that was not stored is simply asked for again.
            state = _call(lambda: self._wallets.read_challenge(request.nonce_digest))
            if state is None:
                raise WalletUnavailable from None
            _checked(isinstance(state, ChallengeState) and state.user_id == user_id)
            issued = state.challenge
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
            raise WalletUnavailable from None

        _checked(isinstance(issued, IssuedChallenge) and _NONCE_LINE.findall(issued.message) == [nonce])
        return issued

    def current_binding(self, user_id: UUID) -> CurrentBinding | None:
        """The ACTIVE binding of the account on the configured chain, read from the store; ``None`` if it has none.

        Raises ``WalletUnavailable`` when the store fails and ``WalletStoreConflict`` when its answer cannot be true.
        """
        require(isinstance(user_id, UUID), "user_id")
        found = _call(lambda: self._wallets.read_binding(user_id, self._config.chain_id))
        if found is None:
            return None
        _checked(
            isinstance(found, CurrentBinding)
            and isinstance(found.binding_id, UUID)
            and type(found.address) is bytes
            and len(found.address) == 20
            and any(found.address)
            and type(found.version) is int
            and found.version >= 1
        )
        return found

    def prove_and_bind(self, user_id: UUID, challenge_id: UUID, message: str, signature: bytes) -> ProofOutcome:
        """Bind the challenged wallet if ``signature`` proves it over the stored ``message``.

        Raises ``ChainValueError`` for an identifier of another type, ``WalletUnavailable`` when the result is not
        known and its subclass ``WalletStoreConflict`` when the store's answer cannot be true.
        """
        require(isinstance(user_id, UUID), "user_id")
        require(isinstance(challenge_id, UUID), "challenge_id")

        stored = _call(lambda: self._wallets.load_challenge(challenge_id, user_id))
        if stored is None:
            return ProofOutcome(BindResult.NOT_FOUND)
        _checked(
            isinstance(stored, StoredChallenge)
            and stored.user_id == user_id
            and stored.challenge.challenge_id == challenge_id
        )
        # A challenge of another chain, domain or URI is not one of this service. The table has no uri column, so the
        # URI is read from the stored message, as the signed text has it.
        if (stored.chain_id, stored.domain) != (self._config.chain_id, self._config.domain):
            return ProofOutcome(BindResult.NOT_FOUND)
        uris = _URI_LINE.findall(stored.challenge.message)
        _checked(len(uris) == 1)
        if uris[0] != self._config.uri:
            return ProofOutcome(BindResult.NOT_FOUND)
        if stored.consumed_at is not None:
            # The store answers CONSUMED to every second submission, before it looks at the expiry. So does the service,
            # whatever the clock says, and it writes nothing.
            return ProofOutcome(BindResult.CONSUMED)

        try:
            verify_wallet_proof(
                challenge=stored, message=message, signature=signature, now=self._clock(), recovery=self._recovery
            )
        except WalletProofError as error:
            return ProofOutcome(error.refusal)

        try:
            binding = self._wallets.consume_and_bind(challenge_id, user_id)
        except CommitOutcomeUnknown:
            return self._read_back(user_id, stored)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the service
            raise WalletUnavailable from None

        _checked(isinstance(binding, Binding) and isinstance(binding.result, BindResult))
        if binding.result is BindResult.BOUND:
            return _bound(binding.binding_id, binding.version, stored)
        _checked(binding.binding_id is None and binding.version is None)
        return ProofOutcome(binding.result)

    def _read_back(self, user_id: UUID, stored: StoredChallenge) -> ProofOutcome:
        """Settle a consumption whose COMMIT answer was lost. Read once; the write is never sent again.

        ``load_challenge`` does not return the nonce digest, so it is derived from the nonce in the stored message.
        The readback holds the lock of the in-doubt transaction, so an unused challenge means that it rolled back.
        """
        found = _NONCE_LINE.findall(stored.challenge.message)
        _checked(len(found) == 1)
        state = _call(lambda: self._wallets.read_challenge(_nonce_digest(found[0])))
        _checked(
            isinstance(state, ChallengeState)
            and state.user_id == user_id
            and state.challenge.challenge_id == stored.challenge.challenge_id
        )
        if state.consumed_at is None:
            raise WalletUnavailable
        return _bound(state.binding_id, state.version, stored)
