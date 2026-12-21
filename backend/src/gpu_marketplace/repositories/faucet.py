"""C-FAUCET persistence: the ``FaucetStore`` port over ``faucet_claims`` (PROPOSED, ``TV2_FAUCET_STORE.md``).

The table, its guard and its grants are a candidate for their own G3; no migration carries them yet. Every call is one
``READ COMMITTED`` unit of work as ``gpm_api_app``.

* ``reserve_claim`` takes, in this order: the request-key lock ``faucet-key:{user}:{key}``, the wallet lock
  ``wallet:{user}:{chain}`` (the key ``repositories/wallet.py`` takes), the token-deployment lock
  ``faucet:{chain}:{contract}:{deployment}``, then ``enqueue_action``'s own lock. A claim already stored under
  ``(user, key)``, of any deployment, is answered before the second lock. A refusal abandons the transaction, so it
  leaves no row and no action.
* ``read_claim`` takes the request-key lock, which an in-doubt reservation still holds: ``None`` then means the commit
  did not happen. ``read_claim_by_id`` is a plain read.
* A lost COMMIT answer is :class:`CommitOutcomeUnknown` and is never retried here. Any other database failure is
  :class:`FaucetStoreUnavailable` with nothing durable. Neither carries an address, a key or a claim.
* ``finish_claim`` (Manager unit of work only) takes ``faucet-claim:{claim_id}``, then the claim row ``FOR UPDATE``, and
  reads the claim's action through the Manager's existing ``chain_actions`` read set. ``read_claim_by_id`` takes the
  same lock, so a readback after an in-doubt close waits for it: ``RESERVED`` then means rolled back.

Limits (cooldown, daily cap, amount) are the caller's per-call configuration; nothing here has a default.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from datetime import datetime, timezone
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import text

from gpu_marketplace.chain_accounts.ports import (
    ClaimFacts,
    ClaimRequest,
    ClaimState,
    ClaimStatus,
    EligibilityRule,
    FaucetLimits,
    FinishResult,
    Reservation,
    ReserveResult,
    check_claim_action,
    claim_request_fingerprint,
)
from gpu_marketplace.chain_relay.ports import EnqueueResult, NewAction
from gpu_marketplace.common.chain_values import (
    MAX_UINT256,
    CommitOutcomeUnknown,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)
from gpu_marketplace.repositories.chain_relay import enqueue_action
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

_CALLDATA_LENGTH = 4 + 4 * 32  # selector, claimId, recipient, claimEpoch, expiresAt

_COLUMNS = (
    "id, user_id, request_key, request_fingerprint, wallet_binding_id, chain_id, token_contract, deployment_id,"
    " claim_id, recipient, amount, claim_epoch, expires_at, state, version, created_at"
)
_CLAIM = f"SELECT {_COLUMNS} FROM faucet_claims"
_ACTIVE = (
    "SELECT id, address, version FROM wallet_bindings"
    " WHERE user_id = :user AND chain_id = :chain AND state = 'ACTIVE'"
)
_LIVE = "state <> 'RELEASED'"  # RESERVED and MINTED count against cooldown and cap


class FaucetStoreUnavailable(Exception):
    """The database did not complete the call and nothing is durable."""


class FaucetStoreConflict(FaucetStoreUnavailable):
    """The stored claim of this call's own claim id contradicts the call. Nothing was written."""


class ClaimNotFound(Exception):
    """``finish_claim`` for a claim id that is not stored."""


class ClaimVersionStale(Exception):
    """``finish_claim`` for a ``RESERVED`` claim whose version is not the expected one. Nothing was written."""


@dataclass(frozen=True)
class VerifiedReservation:
    """The one authoritative ``RESERVED`` claim bound to a ``MINT_CLAIM`` action: exactly these three values."""

    obligation_id: UUID
    claim_id: bytes
    deployment: DeploymentKey


class NotVerified(StrEnum):
    """Every outcome of ``verify_reservation`` that is not a verified reservation. None of them permits a send."""

    NOT_FOUND = "NOT_FOUND"  # no claim with this obligation id, claim id and deployment key (a mismatch is the same)
    NOT_RESERVED = "NOT_RESERVED"  # the claim is MINTED or RELEASED
    UNAVAILABLE = "UNAVAILABLE"  # the read failed or the inputs were malformed: indeterminate, never verified


MAX_RESERVED_PAGE = 500
_CURSOR_BYTES = 8 + 32  # claim_epoch (unsigned big endian), claim_id; the port allows 64


@dataclass(frozen=True)
class ReservedClaim:
    """One claim that was ``RESERVED`` when its page was read, with the version a finish must pass."""

    claim_id: bytes
    version: int
    expires_at: int


@dataclass(frozen=True)
class ReservedPage:
    """Rows of one page. ``next_cursor`` is ``None`` exactly when no further ``RESERVED`` claim followed the page."""

    items: tuple[ReservedClaim, ...]
    next_cursor: bytes | None


def encode_reserved_cursor(claim_epoch: int, claim_id: bytes) -> bytes:
    require_int(claim_epoch, "cursor")
    require_bytes(claim_id, 32, "cursor")
    return claim_epoch.to_bytes(8, "big") + claim_id


def decode_reserved_cursor(cursor: bytes) -> tuple[int, bytes]:
    require_bytes(cursor, _CURSOR_BYTES, "cursor")
    epoch = int.from_bytes(cursor[:8], "big")
    require_int(epoch, "cursor")
    return epoch, cursor[8:]


def _lock(tx: Transaction, name: str) -> None:
    tx.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": name})


def _lock_key(tx: Transaction, user_id: UUID, request_key: UUID) -> None:
    _lock(tx, f"faucet-key:{user_id}:{request_key}")


def _lock_wallet(tx: Transaction, user_id: UUID, chain_id: int) -> None:
    _lock(tx, f"wallet:{user_id}:{chain_id}")


def _lock_token(tx: Transaction, token: DeploymentKey) -> None:
    _lock(tx, f"faucet:{token.chain_id}:{token.contract.hex()}:{token.deployment_id.hex()}")


def _utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def _state(row: Any) -> ClaimState:
    return ClaimState(
        bytes(row.claim_id),
        bytes(row.request_fingerprint),
        ClaimStatus(row.state),
        row.version,
        row.wallet_binding_id,
        bytes(row.recipient),
        row.claim_epoch,
        row.expires_at,
    )


def _check_call(request: ClaimRequest, action: NewAction) -> None:
    """Refuse a call whose action does not say what the request says. Nothing is written for it."""
    check_claim_action(action)
    require(isinstance(action.obligation_id, UUID), "obligation_id")
    data = action.calldata
    require(len(data) == _CALLDATA_LENGTH, "calldata")
    require(data[4:36] == action.action_id, "calldata")
    require(data[36:68] == request.recipient.rjust(32, b"\0"), "calldata")
    require(int.from_bytes(data[68:100], "big") == request.claim_epoch, "calldata")
    require(int.from_bytes(data[100:132], "big") == request.expires_at, "calldata")


class PostgresFaucetStore:
    """``FaucetStore``. ``rule`` is C-FAUCET's pure ``EligibilityRule``; ``mint_amount`` is the amount the token
    deployment mints, from the validated manifest. A reservation of another amount is refused, so the units that count
    against the cap are the units that are minted. The reservation calls run as the API login, ``finish_claim`` as the
    Manager login: build one instance per login."""

    def __init__(self, unit_of_work: PostgresUnitOfWork, rule: EligibilityRule, mint_amount: int) -> None:
        # Token base units are uint256, as ``FaucetLimits.amount`` and ``ck_faucet_claims_values`` say; the BIGINT
        # default of ``require_int`` would refuse a real mint of 100 * 10**18.
        require_int(mint_amount, "mint_amount", minimum=1, maximum=MAX_UINT256)
        self._unit = unit_of_work
        self._rule = rule
        self._mint_amount = mint_amount

    # --- units of work --------------------------------------------------------------

    def _read(self, body: Callable[[Transaction], T]) -> T:
        try:
            return self._unit.read(body)
        except DependencyUnavailable:
            raise FaucetStoreUnavailable from None

    def _write(self, body: Callable[[Transaction], T | Abandon[T]]) -> T:
        try:
            result = self._unit.write(body)
        except DependencyUnavailable:
            raise FaucetStoreUnavailable from None
        if isinstance(result, Committed | Abandoned):
            return result.value
        if isinstance(result, CommitUnknown):
            raise CommitOutcomeUnknown
        raise FaucetStoreUnavailable

    # --- port -----------------------------------------------------------------------

    def reserve_claim(self, request: ClaimRequest, limits: FaucetLimits, action: NewAction) -> Reservation:
        require(isinstance(request, ClaimRequest), "request")
        require(isinstance(limits, FaucetLimits), "limits")
        require(isinstance(action, NewAction), "action")
        _check_call(request, action)
        token = action.deployment
        require(request.request_fingerprint == claim_request_fingerprint(token), "request_fingerprint")
        require(limits.amount == self._mint_amount, "amount")
        claim_id = action.action_id

        def refused(result: ReserveResult, *, until: datetime | None = None) -> Abandon[Reservation]:
            return Abandon(Reservation(result, None, until))

        def stored_answer(row: Any) -> Reservation:
            if bytes(row.request_fingerprint) != request.request_fingerprint:
                return Reservation(ReserveResult.KEY_REUSED, None, None)
            if bytes(row.claim_id) != claim_id:
                return Reservation(ReserveResult.ALREADY_RESERVED, bytes(row.claim_id), None)
            # This very call's id: the same reservation seen again. Anything that differs is not a replay.
            sent = (
                row.id,
                row.wallet_binding_id,
                bytes(row.recipient),
                row.claim_epoch,
                row.expires_at,
                (row.chain_id, bytes(row.token_contract), bytes(row.deployment_id)),
            )
            wanted = (
                action.obligation_id,
                request.binding_id,
                request.recipient,
                request.claim_epoch,
                request.expires_at,
                (token.chain_id, token.contract, token.deployment_id),
            )
            if sent != wanted:
                raise FaucetStoreConflict
            return Reservation(ReserveResult.RESERVED, claim_id, None)

        def body(tx: Transaction) -> Reservation | Abandon[Reservation]:
            _lock_key(tx, request.user_id, request.request_key)
            stored = tx.execute(
                text(f"{_CLAIM} WHERE user_id = :user AND request_key = :key"),
                {"user": request.user_id, "key": request.request_key},
            ).first()
            if stored is not None:
                return Abandon(stored_answer(stored))

            _lock_wallet(tx, request.user_id, token.chain_id)
            status = tx.execute(text("SELECT status FROM users WHERE id = :user"), {"user": request.user_id}).scalar()
            binding = tx.execute(text(_ACTIVE), {"user": request.user_id, "chain": token.chain_id}).first()
            if (
                status != "ACTIVE"
                or binding is None
                or binding.id != request.binding_id
                or bytes(binding.address) != request.recipient
            ):
                return refused(ReserveResult.BINDING_STALE)

            _lock_token(tx, token)
            now = _utc(tx.execute(text("SELECT clock_timestamp()")).scalar_one())
            scope = {"chain": token.chain_id, "contract": token.contract, "deployment": token.deployment_id}
            where = " WHERE chain_id = :chain AND token_contract = :contract AND deployment_id = :deployment"
            facts = tx.execute(
                text(
                    f"SELECT (SELECT max(created_at) FROM faucet_claims{where} AND user_id = :user AND {_LIVE})"
                    f" AS account_last, (SELECT max(created_at) FROM faucet_claims{where} AND recipient = :recipient"
                    f" AND {_LIVE}) AS wallet_last, (SELECT COALESCE(sum(amount), 0) FROM faucet_claims{where}"
                    f" AND claim_epoch = :epoch AND {_LIVE}) AS epoch_total"
                ),
                scope | {"user": request.user_id, "recipient": request.recipient, "epoch": request.claim_epoch},
            ).one()
            verdict = self._rule(
                ClaimFacts(
                    None if facts.account_last is None else _utc(facts.account_last),
                    None if facts.wallet_last is None else _utc(facts.wallet_last),
                    int(facts.epoch_total),
                ),
                limits,
                now,
            )
            if verdict.result is not ReserveResult.RESERVED:
                return refused(verdict.result, until=verdict.cooldown_until)

            if enqueue_action(tx, action) is not EnqueueResult.CREATED:
                raise FaucetStoreConflict
            tx.execute(
                text(
                    "INSERT INTO faucet_claims (id, user_id, request_key, request_fingerprint, wallet_binding_id,"
                    " chain_id, token_contract, deployment_id, claim_id, recipient, amount, claim_epoch, expires_at)"
                    " VALUES (:id, :user, :key, :fingerprint, :binding, :chain, :contract, :deployment, :claim,"
                    " :recipient, :amount, :epoch, :expires)"
                ),
                {
                    "id": action.obligation_id,
                    "user": request.user_id,
                    "key": request.request_key,
                    "fingerprint": request.request_fingerprint,
                    "binding": request.binding_id,
                    "chain": token.chain_id,
                    "contract": token.contract,
                    "deployment": token.deployment_id,
                    "claim": claim_id,
                    "recipient": request.recipient,
                    "amount": limits.amount,
                    "epoch": request.claim_epoch,
                    "expires": request.expires_at,
                },
            )
            return Reservation(ReserveResult.RESERVED, claim_id, None)

        return self._write(body)

    def read_claim(self, deployment: DeploymentKey, user_id: UUID, request_key: UUID) -> ClaimState | None:
        """The claim of ``(user_id, request_key)`` whichever deployment reserved it; ``deployment`` is not a filter.

        It waits for the request-key lock of an in-doubt reservation, so ``None`` means that commit did not happen.
        """
        require(isinstance(deployment, DeploymentKey), "deployment")

        def body(tx: Transaction) -> ClaimState | None:
            _lock_key(tx, user_id, request_key)
            row = tx.execute(
                text(f"{_CLAIM} WHERE user_id = :user AND request_key = :key"), {"user": user_id, "key": request_key}
            ).first()
            return None if row is None else _state(row)

        return self._read(body)

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        """Takes the claim lock of ``finish_claim``: after an in-doubt close, ``RESERVED`` means it rolled back."""

        def body(tx: Transaction) -> ClaimState | None:
            _lock(tx, f"faucet-claim:{claim_id.hex()}")
            row = tx.execute(text(f"{_CLAIM} WHERE claim_id = :claim"), {"claim": claim_id}).first()
            return None if row is None else _state(row)

        return self._read(body)

    def verify_reservation(
        self, obligation_id: UUID, action_id: bytes, deployment: DeploymentKey
    ) -> VerifiedReservation | NotVerified:
        """One read, no write and no lock, for the relay's check before it may send a ``MINT_CLAIM`` (the inputs are
        the canonical ``chain_actions`` row). ``VerifiedReservation`` only when one claim matches the obligation id,
        the claim id and the whole deployment key and is ``RESERVED``. Never raises: a failed or indeterminate read
        is ``NotVerified.UNAVAILABLE``."""
        try:
            require(isinstance(obligation_id, UUID), "obligation_id")
            require(type(action_id) is bytes and len(action_id) == 32, "action_id")
            require(isinstance(deployment, DeploymentKey), "deployment")

            def body(tx: Transaction) -> Any:
                return tx.execute(
                    text(
                        "SELECT state FROM faucet_claims WHERE id = :id AND claim_id = :claim AND chain_id = :chain"
                        " AND token_contract = :contract AND deployment_id = :deployment"
                    ),
                    {
                        "id": obligation_id,
                        "claim": action_id,
                        "chain": deployment.chain_id,
                        "contract": deployment.contract,
                        "deployment": deployment.deployment_id,
                    },
                ).first()

            row = self._unit.read(body)
        except Exception:  # noqa: BLE001 - no driver or SQL detail leaves; an unreadable store is never verified
            return NotVerified.UNAVAILABLE
        if row is None:
            return NotVerified.NOT_FOUND
        if row.state != ClaimStatus.RESERVED.value:
            return NotVerified.NOT_RESERVED
        return VerifiedReservation(obligation_id, action_id, deployment)

    def read_reserved_page(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedPage:
        """The read behind the faucet finish sweep's discovery port: at most ``limit`` ``RESERVED`` claims of one
        pinned deployment after the opaque cursor ``after`` (``None`` = from the start), ordered by
        ``(claim_epoch, claim_id)``. One short read-only statement: no advisory lock, no row lock, nothing held after
        it returns, and the unit of work's own statement and lock timeouts bound it. Each claim that stays ``RESERVED``
        appears exactly once per traversal because the cursor is a keyset on that order, never an offset. A claim
        that leaves ``RESERVED`` between pages is simply not listed again. This is a keyset walk, not a snapshot: a
        claim reserved during the walk is listed in it only when its key sorts after the cursor, and otherwise the next
        traversal finds it. The version is read in the same statement, so a finish with it either matches or
        raises :class:`ClaimVersionStale`. Raises :class:`FaucetStoreUnavailable` when the database cannot answer and
        ``ChainValueError`` for a malformed cursor, limit or deployment."""
        require(isinstance(deployment, DeploymentKey), "deployment")
        require_int(limit, "limit", minimum=1, maximum=MAX_RESERVED_PAGE)
        position = None if after is None else decode_reserved_cursor(after)

        def body(tx: Transaction) -> list[Any]:
            seek = " AND (claim_epoch, claim_id) > (:epoch, :claim)" if position is not None else ""
            parameters: dict[str, Any] = {
                "chain": deployment.chain_id,
                "contract": deployment.contract,
                "deployment": deployment.deployment_id,
                "more": limit + 1,
            }
            if position is not None:
                parameters |= {"epoch": position[0], "claim": position[1]}
            return list(
                tx.execute(
                    text(
                        "SELECT claim_id, version, expires_at, claim_epoch FROM faucet_claims"
                        " WHERE chain_id = :chain AND token_contract = :contract AND deployment_id = :deployment"
                        f" AND state = 'RESERVED'{seek} ORDER BY claim_epoch, claim_id LIMIT :more"
                    ),
                    parameters,
                )
            )

        found = self._read(body)
        page = found[:limit]
        items = tuple(ReservedClaim(bytes(row.claim_id), row.version, row.expires_at) for row in page)
        cursor = encode_reserved_cursor(page[-1].claim_epoch, bytes(page[-1].claim_id)) if len(found) > limit else None
        return ReservedPage(items, cursor)

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
        """The one write that leaves ``RESERVED``. ``MINTED`` only for a ``SUCCEEDED`` action, ``RELEASED`` only for a
        ``NOT_APPLICABLE`` one (``0022`` allows that for ``MINT_CLAIM`` only as ``CLAIM_EXPIRED`` with no mined
        attempt); anything else, expiry and any action carrying a ``quarantine_reason`` included, is ``STILL_OPEN``. A terminal claim answers its own state and is
        never written. Raises :class:`ClaimNotFound`, :class:`ClaimVersionStale` and ``CommitOutcomeUnknown``."""
        require(type(claim_id) is bytes and len(claim_id) == 32, "claim_id")
        require_int(expected_version, "expected_version", minimum=1)

        def body(tx: Transaction) -> FinishResult:
            _lock(tx, f"faucet-claim:{claim_id.hex()}")
            row = tx.execute(text(f"{_CLAIM} WHERE claim_id = :claim FOR UPDATE"), {"claim": claim_id}).first()
            if row is None:
                raise ClaimNotFound
            if row.state != ClaimStatus.RESERVED.value:
                return FinishResult(row.state)
            if row.version != expected_version:
                raise ClaimVersionStale
            action = tx.execute(
                text(
                    "SELECT state, quarantine_reason FROM chain_actions WHERE chain_id = :chain AND target_contract = :contract"
                    " AND deployment_id = :deployment AND action_id = :claim AND kind = 'MINT_CLAIM'"
                    " AND obligation_id = :obligation"
                ),
                {
                    "chain": row.chain_id,
                    "contract": bytes(row.token_contract),
                    "deployment": bytes(row.deployment_id),
                    "claim": claim_id,
                    "obligation": row.id,
                },
            ).first()
            if action is None or action.quarantine_reason is not None:
                return FinishResult.STILL_OPEN  # a quarantined action never frees or mints, even when closed
            target = {"SUCCEEDED": FinishResult.MINTED, "NOT_APPLICABLE": FinishResult.RELEASED}.get(action.state)
            if target is None:
                return FinishResult.STILL_OPEN
            tx.execute(
                text("UPDATE faucet_claims SET state = :state, version = :version WHERE id = :id"),
                {"state": target.value, "version": row.version + 1, "id": row.id},
            )
            return target

        return self._write(body)
