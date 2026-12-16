"""Close one faucet claim from canonical relay evidence (PROPOSED; Manager owns finish, handoff Q5).

``FaucetService`` is API-facing and stays as it is; this module is the separate, narrow capability that moves a claim
from ``RESERVED`` to ``MINTED`` or ``RELEASED``. It needs two things and nothing else:

* ``ClaimCloseStore``: a compare and set on the claim version, with a typed answer. No adapter implements it yet.
* ``CloseEvidenceReader``: the two reads the relay ports already have, ``ChainActionStore.read_action`` and
  ``RelayStore.read_action_state``. The action state is ``PENDING`` or a ``ClosedState`` written only by A-RELAY
  reconciliation, so this module reads evidence and never produces it.

``MINTED`` needs ``SUCCEEDED`` and ``RELEASED`` needs ``NOT_APPLICABLE``, both for the action whose id, kind, deployment
and obligation id are this claim's. Everything else keeps the reservation: ``PENDING``, ``CONFLICT``, an unknown state, a
quarantine, a missing row, a failed read and the expiry of the claim. Nothing here reads a clock. A terminal claim is
immutable: a later finish only replays it. The existing ``FaucetStore.finish_claim`` and ``FinishResult`` are not used
and not changed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.chain_accounts.ports import ClaimStatus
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


@dataclass(frozen=True)
class ClaimCloseView:
    """What a close needs of a claim row. ``obligation_id`` is the id of the claim row (``reserve_claim`` docstring)."""

    claim_id: bytes
    state: ClaimStatus
    version: int
    obligation_id: UUID


class CloseWrite(StrEnum):
    CLOSED = "CLOSED"  # the compare and set matched and the claim moved to the requested terminal state
    STALE_VERSION = "STALE_VERSION"  # still ``RESERVED`` under another version; nothing written
    TERMINAL = "TERMINAL"  # already ``MINTED`` or ``RELEASED``; nothing written


class ClaimCloseStore(Protocol):
    def read_claim_for_close(self, claim_id: bytes) -> ClaimCloseView | None:
        """The claim row, or ``None``. After ``CommitOutcomeUnknown`` of ``close_claim`` it is the readback: it takes the
        lock the in-doubt transaction would still hold, so a claim still ``RESERVED`` means the write was rolled back."""
        ...

    def close_claim(self, claim_id: bytes, expected_version: int, target: ClaimStatus) -> CloseWrite:
        """One compare and set: ``RESERVED`` at ``expected_version`` becomes ``target`` (``MINTED`` or ``RELEASED``) and
        its version increases. Never moves a terminal claim. Raises ``CommitOutcomeUnknown``."""
        ...


class CloseEvidenceReader(Protocol):
    """The canonical relay reads, as ``ChainActionStore.read_action`` and ``RelayStore.read_action_state`` name them."""

    def read_action(self, deployment: DeploymentKey, action_id: bytes) -> StoredAction | None: ...

    def read_action_state(self, action_ref: UUID) -> ActionState | None: ...


class FinishStatus(StrEnum):
    CLOSED = "CLOSED"  # this call closed the claim; ``state`` is MINTED or RELEASED
    REPLAY = "REPLAY"  # already terminal (an earlier or competing finish); ``state`` is its own
    STALE_VERSION = "STALE_VERSION"
    KEPT_RESERVED = "KEPT_RESERVED"  # evidence is not enough or not known; the reservation stands
    EVIDENCE_MISMATCH = "EVIDENCE_MISMATCH"  # the action read is not this claim's; refused, the reservation stands
    NOT_FOUND = "NOT_FOUND"


@dataclass(frozen=True)
class FinishOutcome:
    status: FinishStatus
    state: ClaimStatus | None = None  # set for CLOSED and REPLAY
    version: int | None = None  # the claim version last read


def close_target(state: object, quarantine_reason: str | None) -> ClaimStatus | None:
    """The terminal state canonical evidence allows, or ``None`` to keep the reservation. Pure.

    Only an exact ``SUCCEEDED`` gives ``MINTED`` and only an exact ``NOT_APPLICABLE`` gives ``RELEASED``; a quarantined
    action gives neither.
    """
    if quarantine_reason is not None or not isinstance(state, str):
        return None
    if state == ClosedState.SUCCEEDED:
        return ClaimStatus.MINTED
    if state == ClosedState.NOT_APPLICABLE:
        return ClaimStatus.RELEASED
    return None


def _call[T](operation: Callable[[], T]) -> T:
    try:
        return operation()
    except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
        raise FaucetUnavailable from None


def _checked_view(view: object, claim_id: bytes) -> ClaimCloseView:
    """A readback that is not this claim, complete and well-formed is evidence of nothing."""
    try:
        require(isinstance(view, ClaimCloseView), "view")
        assert isinstance(view, ClaimCloseView)
        require(view.claim_id == claim_id, "claim_id")
        require(isinstance(view.state, ClaimStatus), "state")
        require_int(view.version, "version")
        require(isinstance(view.obligation_id, UUID), "obligation_id")
    except ChainValueError:
        raise FaucetStoreConflict from None
    return view


def _is_claims_action(action: object, token: DeploymentKey, view: ClaimCloseView) -> bool:
    return (
        isinstance(action, StoredAction)
        and action.deployment == token
        and action.action_id == view.claim_id
        and action.kind is ActionKind.MINT_CLAIM
        and action.obligation_id == view.obligation_id
    )


class ClaimFinisher:
    def __init__(self, token: DeploymentKey, claims: ClaimCloseStore, evidence: CloseEvidenceReader) -> None:
        self._token = token
        self._claims = claims
        self._evidence = evidence

    def _read(self, claim_id: bytes) -> ClaimCloseView | None:
        view = _call(lambda: self._claims.read_claim_for_close(claim_id))
        return None if view is None else _checked_view(view, claim_id)

    def finish(self, claim_id: bytes, expected_version: int) -> FinishOutcome:
        """Close the claim if canonical evidence allows it; otherwise say why not and change nothing.

        ``expected_version`` is the claim version the caller read. Raises ``ChainValueError`` for a malformed argument,
        ``FaucetUnavailable`` when a store does not answer and its subclass ``FaucetStoreConflict`` when the answer
        cannot be true. A claim is closed at most once: after an unknown COMMIT one readback gives the conclusion and
        the write is not repeated.
        """
        require_bytes(claim_id, 32, "claim_id", nonzero=True)
        require_int(expected_version, "expected_version")

        view = self._read(claim_id)
        if view is None:
            return FinishOutcome(FinishStatus.NOT_FOUND)
        if view.state is not ClaimStatus.RESERVED:
            return FinishOutcome(FinishStatus.REPLAY, view.state, view.version)  # immutable, whatever the evidence
        if view.version != expected_version:
            return FinishOutcome(FinishStatus.STALE_VERSION, None, view.version)

        action = _call(lambda: self._evidence.read_action(self._token, claim_id))
        if action is None:
            return FinishOutcome(FinishStatus.KEPT_RESERVED, None, view.version)
        if not _is_claims_action(action, self._token, view):
            return FinishOutcome(FinishStatus.EVIDENCE_MISMATCH, None, view.version)
        action_state = _call(lambda: self._evidence.read_action_state(action.action_ref))
        if action_state is None:
            return FinishOutcome(FinishStatus.KEPT_RESERVED, None, view.version)
        if not isinstance(action_state, ActionState) or action_state.action_ref != action.action_ref:
            return FinishOutcome(FinishStatus.EVIDENCE_MISMATCH, None, view.version)
        target = close_target(action_state.state, action_state.quarantine_reason)
        if target is None:
            return FinishOutcome(FinishStatus.KEPT_RESERVED, None, view.version)

        write: CloseWrite | None
        try:
            write = self._claims.close_claim(claim_id, expected_version, target)
        except CommitOutcomeUnknown:
            write = None  # one readback below gives the conclusion; the write is never repeated
        except Exception:  # noqa: BLE001 - no store or driver detail leaves the finisher
            raise FaucetUnavailable from None
        if write is not None and not isinstance(write, CloseWrite):
            raise FaucetStoreConflict
        return self._concluded(claim_id, expected_version, target, write)

    def _concluded(
        self, claim_id: bytes, expected_version: int, target: ClaimStatus, write: CloseWrite | None
    ) -> FinishOutcome:
        """One readback after the write: its answer is checked against what the write said, not trusted alone."""
        view = self._read(claim_id)
        if view is None:
            raise FaucetStoreConflict  # a claim that existed cannot have vanished
        if view.state is ClaimStatus.RESERVED:
            if write is CloseWrite.CLOSED or write is CloseWrite.TERMINAL:
                raise FaucetStoreConflict
            if write is CloseWrite.STALE_VERSION and view.version == expected_version:
                raise FaucetStoreConflict  # the claim is not stale: it is at the version that was sent
            if write is None and view.version == expected_version:
                return FinishOutcome(FinishStatus.KEPT_RESERVED, None, view.version)  # the unknown commit was lost
            return FinishOutcome(FinishStatus.STALE_VERSION, None, view.version)
        if write is CloseWrite.TERMINAL or write is CloseWrite.STALE_VERSION:
            return FinishOutcome(FinishStatus.REPLAY, view.state, view.version)  # another finish won
        if view.state is not target or view.version <= expected_version:
            raise FaucetStoreConflict  # not the state, or not the version step, of a close by this compare and set
        return FinishOutcome(FinishStatus.CLOSED, view.state, view.version)
