"""Orchestrate the finish of one faucet claim (PROPOSED; DEC-P3-FAUCETSTORE-HANDOFF-03).

``FaucetStore.finish_claim`` is the one authority that moves a claim out of ``RESERVED``. This module writes nothing of
its own: it reads the claim and the canonical relay evidence, decides whether a close may be asked for, asks the store
and returns the store's ``FinishResult``. The store reads the action itself and picks the terminal state.

A close is asked for only for a ``SUCCEEDED`` action (``MINTED``) or a ``NOT_APPLICABLE`` one (``RELEASED``) that is
this claim's and is not quarantined. ``PENDING``, ``CONFLICT``, an unknown state, a quarantine, a missing row, a failed
read and the expiry of the claim keep the reservation; nothing here reads a clock. A closed action never changes again,
its quarantine reason included, so what was read before the call still holds during it.

The claim read does not carry the obligation id, so the store alone matches it against the action.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.chain_relay.ports import ActionKind, ActionState, ClosedState, StoredAction
from gpu_marketplace.common.chain_values import (
    ChainValueError,
    CommitOutcomeUnknown,
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)
from gpu_marketplace.faucet.service import FaucetStoreConflict, FaucetUnavailable


class ClaimFinishStore(Protocol):
    """The two ``FaucetStore`` methods a finish uses, with the store's own signatures and errors. A narrowing of that
    port, not another one: any ``FaucetStore`` built for the Manager satisfies it."""

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult: ...

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        """Readback for ``finish_claim``. It must wait for an in-doubt close of the same claim, so that ``RESERVED``
        from it means that close rolled back; when it cannot wait it must raise."""
        ...


class CloseEvidenceReader(Protocol):
    """The canonical relay reads, as ``ChainActionStore.read_action`` and ``RelayStore.read_action_state`` name them."""

    def read_action(self, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None: ...

    def read_action_state(self, action_ref: UUID) -> ActionState | None: ...


class FinishRefusal(StrEnum):
    """Why no ``FinishResult`` can be given. Nothing was written."""

    NOT_FOUND = "NOT_FOUND"
    STALE_VERSION = "STALE_VERSION"  # still ``RESERVED`` under another version than the caller read
    EVIDENCE_MISMATCH = "EVIDENCE_MISMATCH"  # the action read is not this claim's


def close_target(state: object, quarantine_reason: str | None) -> FinishResult | None:
    """The close that canonical evidence allows, or ``None`` to keep the reservation. Pure."""
    if quarantine_reason is not None or not isinstance(state, str):
        return None
    if state == ClosedState.SUCCEEDED:
        return FinishResult.MINTED
    if state == ClosedState.NOT_APPLICABLE:
        return FinishResult.RELEASED
    return None


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
        raise FaucetUnavailable from None


def _checked_claim(claim: object, claim_id: bytes) -> ClaimState:
    """A readback that is not this claim, well-formed, is evidence of nothing."""
    try:
        require(isinstance(claim, ClaimState), "claim")
        assert isinstance(claim, ClaimState)
        require(claim.claim_id == claim_id, "claim_id")
        require(isinstance(claim.state, ClaimStatus), "state")
        require_int(claim.version, "version")
    except ChainValueError:
        raise FaucetStoreConflict from None
    return claim


def _is_claims_action(action: object, token: DeploymentKey, claim_id: bytes) -> bool:
    return (
        isinstance(action, StoredAction)
        and action.deployment == token
        and action.action_id == claim_id
        and action.kind is ActionKind.MINT_CLAIM
    )


class ClaimFinisher:
    def __init__(self, token: DeploymentKey, claims: ClaimFinishStore, evidence: CloseEvidenceReader) -> None:
        self._token = token
        self._claims = claims
        self._evidence = evidence

    def finish(self, claim_id: bytes, expected_version: int) -> FinishResult | FinishRefusal:
        """Ask the store to close the claim if canonical evidence allows it.

        ``expected_version`` is the claim version the caller read. Raises ``ChainValueError`` for a malformed argument,
        ``FaucetUnavailable`` when a store does not answer and its subclass ``FaucetStoreConflict`` when the answer
        cannot be true. The close is asked for at most once: after an unknown COMMIT one readback concludes.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version", minimum=1)

        claim = self._read(claim_id)
        if claim is None:
            return FinishRefusal.NOT_FOUND
        if claim.state is not ClaimStatus.RESERVED:
            # A replay: the store answers it without writing, and it cannot differ from what was just read.
            return self._ask(claim_id, expected_version, FinishResult(claim.state.value))
        if claim.version != expected_version:
            return FinishRefusal.STALE_VERSION

        action = _call(lambda: self._evidence.read_action(self._token, claim_id))
        if action is None:
            return FinishResult.STILL_OPEN
        if not _is_claims_action(action, self._token, claim_id):
            return FinishRefusal.EVIDENCE_MISMATCH
        state = _call(lambda: self._evidence.read_action_state(action.action_ref))
        if state is None:
            return FinishResult.STILL_OPEN
        if not isinstance(state, ActionState) or state.action_ref != action.action_ref:
            return FinishRefusal.EVIDENCE_MISMATCH
        target = close_target(state.state, state.quarantine_reason)
        if target is None:
            return FinishResult.STILL_OPEN
        return self._ask(claim_id, expected_version, target)

    def _read(self, claim_id: bytes) -> ClaimState | None:
        claim = _call(lambda: self._claims.read_claim_by_id(claim_id))
        return None if claim is None else _checked_claim(claim, claim_id)

    def _ask(self, claim_id: bytes, expected_version: int, target: FinishResult) -> FinishResult | FinishRefusal:
        """One ``finish_claim``. Its answer is passed on, unless it is a terminal state the evidence does not allow."""
        try:
            result = self._claims.finish_claim(claim_id, expected_version)
        except CommitOutcomeUnknown:
            return self._readback(claim_id, expected_version, target)
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            raise FaucetUnavailable from None
        if not isinstance(result, FinishResult) or result not in (target, FinishResult.STILL_OPEN):
            raise FaucetStoreConflict
        return result

    def _readback(self, claim_id: bytes, expected_version: int, target: FinishResult) -> FinishResult | FinishRefusal:
        claim = self._read(claim_id)
        if claim is None:
            raise FaucetStoreConflict  # a claim that existed cannot have vanished
        if claim.state is ClaimStatus.RESERVED:
            if claim.version != expected_version:
                return FinishRefusal.STALE_VERSION
            return FinishResult.STILL_OPEN  # the close rolled back
        if claim.state.value != target.value or claim.version <= expected_version:
            raise FaucetStoreConflict  # not the state, or not the version step, of this close
        return target
