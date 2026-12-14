"""B04A persistence: the ``WalletStore`` port over ``0021_wallet_binding_schema``.

Every call is one ``READ COMMITTED`` unit of work as ``gpm_api_app``. Signature verification happens in C-WALLET before
``consume_and_bind`` and outside any transaction.

* Lock order: the nonce advisory lock, the account-and-chain advisory lock, then the challenge row. A readback takes the
  lock the in-doubt transaction would hold, so "absent" means rolled back.
* Expiry is judged by the database clock, on whole milliseconds, the precision of the signed message. Times are returned
  in UTC.
* A lost COMMIT answer is :class:`CommitOutcomeUnknown` and is never retried here. Any other database failure is
  :class:`WalletStoreUnavailable` with nothing durable. Neither carries the message, the nonce or an address.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import text

from gpu_marketplace.chain_accounts.ports import (
    Binding,
    BindResult,
    ChallengePurpose,
    ChallengeState,
    CurrentBinding,
    IssuedChallenge,
    NewChallenge,
    StoredChallenge,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, require
from gpu_marketplace.repositories.unit_of_work import (
    Abandon,
    Abandoned,
    Committed,
    CommitUnknown,
    DependencyUnavailable,
    PostgresUnitOfWork,
    Transaction,
)

T = TypeVar("T")

_MILLISECOND = timedelta(milliseconds=1)
_ADDRESS_INDEX = "uq_wallet_bindings_active_address"
_CHALLENGE_GUARD = "trg_wallet_challenges_guard"

_CHALLENGE = (
    "SELECT id, user_id, chain_id, address, domain, purpose, binding_version, message, nonce_digest, issued_at,"
    " expires_at, consumed_at, clock_timestamp() >= expires_at AS expired FROM wallet_challenges"
)
_ACTIVE = (
    "SELECT id, address, version FROM wallet_bindings"
    " WHERE user_id = :user AND chain_id = :chain AND state = 'ACTIVE'"
)


class WalletStoreUnavailable(Exception):
    """The database did not complete the call and nothing is durable."""


def _lock(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


def _lock_nonce(tx: Transaction, nonce_digest: bytes) -> None:
    _lock(tx, f"wallet-nonce:{nonce_digest.hex()}")


def _lock_account(tx: Transaction, user_id: UUID, chain_id: int) -> None:
    _lock(tx, f"wallet:{user_id}:{chain_id}")


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _issued(row: Any) -> IssuedChallenge:
    return IssuedChallenge(row.id, _utc(row.issued_at), _utc(row.expires_at), row.message)


class PostgresWalletStore:
    def __init__(self, unit_of_work: PostgresUnitOfWork) -> None:
        self._unit = unit_of_work

    # --- units of work --------------------------------------------------------------

    def _read(self, body: Callable[[Transaction], T]) -> T:
        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise WalletStoreUnavailable from None

    def _write(self, body: Callable[[Transaction], T | Abandon[T]]) -> T:
        result = self._unit.write(body)
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise WalletStoreUnavailable

    # --- port -----------------------------------------------------------------------

    def issue_challenge(self, challenge: NewChallenge) -> IssuedChallenge:
        lifetime = challenge.ttl // _MILLISECOND * _MILLISECOND
        require(lifetime > timedelta(0), "ttl")

        def body(tx: Transaction) -> IssuedChallenge:
            _lock_nonce(tx, challenge.nonce_digest)
            issued_at = _utc(tx.execute(text("SELECT date_trunc('milliseconds', clock_timestamp())")).scalar_one())
            challenge_id, expires_at = uuid4(), issued_at + lifetime
            message = challenge.render(challenge_id, issued_at, expires_at)
            tx.execute(
                text(
                    "INSERT INTO wallet_challenges (id, user_id, chain_id, address, domain, purpose, binding_version,"
                    " message, nonce_digest, issued_at, expires_at) VALUES (:id, :user, :chain, :address, :domain,"
                    " :purpose, :version, :message, :digest, :issued, :expires)"
                ),
                {
                    "id": challenge_id,
                    "user": challenge.user_id,
                    "chain": challenge.chain_id,
                    "address": challenge.address,
                    "domain": challenge.domain,
                    "purpose": challenge.purpose.value,
                    "version": challenge.binding_version,
                    "message": message,
                    "digest": challenge.nonce_digest,
                    "issued": issued_at,
                    "expires": expires_at,
                },
            )
            return IssuedChallenge(challenge_id, issued_at, expires_at, message)

        try:
            return self._write(body)
        except DependencyUnavailable:
            raise WalletStoreUnavailable from None

    def load_challenge(self, challenge_id: UUID, user_id: UUID) -> StoredChallenge | None:
        def body(tx: Transaction) -> StoredChallenge | None:
            row = tx.execute(
                text(f"{_CHALLENGE} WHERE id = :id AND user_id = :user"), {"id": challenge_id, "user": user_id}
            ).first()
            if row is None:
                return None
            return StoredChallenge(
                _issued(row),
                row.user_id,
                row.chain_id,
                bytes(row.address),
                row.domain,
                ChallengePurpose(row.purpose),
                row.binding_version,
                None if row.consumed_at is None else _utc(row.consumed_at),
            )

        return self._read(body)

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        def body(tx: Transaction) -> CurrentBinding | None:
            _lock_account(tx, user_id, chain_id)
            row = tx.execute(text(_ACTIVE), {"user": user_id, "chain": chain_id}).first()
            return None if row is None else CurrentBinding(row.id, bytes(row.address), row.version)

        return self._read(body)

    def consume_and_bind(self, challenge_id: UUID, user_id: UUID) -> Binding:
        def refused(result: BindResult) -> Abandon[Binding]:
            return Abandon(Binding(result, None, None))

        def body(tx: Transaction) -> Binding | Abandon[Binding]:
            owned = {"id": challenge_id, "user": user_id}
            found = tx.execute(text(f"{_CHALLENGE} WHERE id = :id AND user_id = :user"), owned).first()
            if found is None:
                return refused(BindResult.NOT_FOUND)
            _lock_nonce(tx, bytes(found.nonce_digest))
            _lock_account(tx, user_id, found.chain_id)
            row = tx.execute(text(f"{_CHALLENGE} WHERE id = :id AND user_id = :user FOR UPDATE"), owned).one()
            status = tx.execute(text("SELECT status FROM users WHERE id = :user"), {"user": user_id}).scalar_one()
            if status != "ACTIVE":
                return refused(BindResult.NOT_FOUND)
            if row.consumed_at is not None:
                return refused(BindResult.CONSUMED)
            if row.expired:
                return refused(BindResult.EXPIRED)
            account = {"user": user_id, "chain": row.chain_id}
            current = tx.execute(text(_ACTIVE), account).first()
            if row.binding_version != (0 if current is None else current.version):
                return refused(BindResult.STALE_VERSION)
            if row.purpose != (ChallengePurpose.BIND if current is None else ChallengePurpose.REBIND):
                return refused(BindResult.PURPOSE_MISMATCH)
            tx.execute(text("UPDATE wallet_challenges SET consumed_at = clock_timestamp() WHERE id = :id"), owned)
            if current is not None:
                tx.execute(
                    text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                    {"id": current.id},
                )
            binding_id = uuid4()
            version = tx.execute(
                text(
                    "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version) VALUES (:id, :user, :chain,"
                    " :address, 1 + COALESCE((SELECT max(version) FROM wallet_bindings"
                    " WHERE user_id = :user AND chain_id = :chain), 0)) RETURNING version"
                ),
                account | {"id": binding_id, "address": bytes(row.address)},
            ).scalar_one()
            return Binding(BindResult.BOUND, binding_id, version)

        try:
            return self._write(body)
        except DependencyUnavailable as error:
            # Both are raised by a statement, so the whole transaction is rolled back and the challenge stays unused.
            if error.constraint == _ADDRESS_INDEX:
                return Binding(BindResult.ADDRESS_IN_USE, None, None)
            if error.constraint == _CHALLENGE_GUARD:
                return Binding(BindResult.EXPIRED, None, None)
            raise WalletStoreUnavailable from None

    def read_challenge(self, nonce_digest: bytes) -> ChallengeState | None:
        def body(tx: Transaction) -> ChallengeState | None:
            _lock_nonce(tx, nonce_digest)
            row = tx.execute(text(f"{_CHALLENGE} WHERE nonce_digest = :digest"), {"digest": nonce_digest}).first()
            if row is None:
                return None
            binding = None
            if row.consumed_at is not None:
                # The row this consumption inserted, whatever its state is now; a later rebind does not change it.
                binding = tx.execute(
                    text(
                        "SELECT id, version FROM wallet_bindings WHERE user_id = :user AND chain_id = :chain"
                        " AND address = :address AND version = :version"
                    ),
                    {
                        "user": row.user_id,
                        "chain": row.chain_id,
                        "address": bytes(row.address),
                        "version": row.binding_version + 1,
                    },
                ).first()
            return ChallengeState(
                _issued(row),
                row.user_id,
                None if row.consumed_at is None else _utc(row.consumed_at),
                None if binding is None else binding.id,
                None if binding is None else binding.version,
            )

        return self._read(body)
