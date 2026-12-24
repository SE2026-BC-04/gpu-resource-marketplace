"""PROPOSED C-ANCHOR obligation port (``TV3_C_ANCHOR_OBLIGATION_CONTRACT.md``).

No adapter, table, grant or migration exists; TV2 owns the persistence and its ACL. This module is pure: Protocols,
frozen dataclasses and one service that composes the store with the pure ``PUBLISH`` builder. It does no IO, no SQL, no
signing, no clock and draws no random value.

One anchor obligation is one row owed by one funded Job with an accepted, verified V1 receipt (the pure decision is
``settlement.policy.anchor_obligation_required``, reused here and not restated). The obligation stores only what the
chain call needs: the pinned ``ResultAnchor`` deployment, ``anchor_id``, the 32-byte ``commitment``, the scheme version,
the ``action_id`` and the ``obligation_id``. The payload, signature, salt and any receipt or Job id stay in the evidence
store of TV2/TV5 and never enter this record, the action or an error.

Replay rule: the commitment is computed ONCE, by ``anchoring.commitment_v1``, before ``reserve``. After that the stored
values are the only source. ``AnchorPublisher.prepare`` is a pure function of the stored obligation: every call, also
after a crash or restart, builds an equal ``NewAction`` (same calldata, digest and ``call_fingerprint``). It never
recomputes the commitment and never draws a new ``action_id``.

State machine: ``RESERVED`` moves once to ``PUBLISHED``, ``FAILED`` or ``DUPLICATE`` and then never changes. Repeating
the same move is a no-op; a different move raises ``AnchorStateConflict``.

After ``CommitOutcomeUnknown`` the caller reads the obligation back by ``obligation_id`` (the readback takes the lock the
in-doubt transaction holds, so ``None`` means rolled back) and does not draw a new identity before that.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from gpu_marketplace.anchoring.commitment_v1 import SCHEME_VERSION_V1
from gpu_marketplace.chain_relay.ports import NewAction
from gpu_marketplace.chain_relay.publish import publish_action
from gpu_marketplace.common.chain_values import (
    CommitOutcomeUnknown,
    DeploymentKey,
    require,
    require_bytes,
)
from gpu_marketplace.settlement.policy import anchor_obligation_required


class AnchorStoreUnavailable(Exception):
    """The store failed with nothing durable. Carries no SQL, key or value."""


class AnchorStateConflict(Exception):
    """A second, different terminal move on one obligation. An incident; carries no value."""


class AnchorStatus(StrEnum):
    RESERVED = "RESERVED"  # stored, not yet known to be on chain
    PUBLISHED = "PUBLISHED"  # the chain holds the record for this anchor
    FAILED = "FAILED"  # publishing ended without a record and will not be retried under this obligation
    DUPLICATE = "DUPLICATE"  # the chain already held a record for this anchor id; nothing was rewritten


@dataclass(frozen=True, slots=True)
class AnchorObligation:
    """The stored obligation. These are the only fields; there is no payload, signature, salt, receipt or Job id."""

    deployment: DeploymentKey
    anchor_id: bytes
    commitment: bytes
    scheme_version: int
    action_id: bytes
    obligation_id: UUID
    status: AnchorStatus = AnchorStatus.RESERVED

    def __post_init__(self) -> None:
        require(type(self.deployment) is DeploymentKey, "deployment")
        require_bytes(self.anchor_id, 32, "anchor_id", nonzero=True)
        require_bytes(self.commitment, 32, "commitment", nonzero=True)
        require(type(self.scheme_version) is int and self.scheme_version == SCHEME_VERSION_V1, "scheme_version")
        require_bytes(self.action_id, 32, "action_id", nonzero=True)
        require(type(self.obligation_id) is UUID, "obligation_id")
        require(type(self.status) is AnchorStatus, "status")


class ReserveOutcome(StrEnum):
    RESERVED = "RESERVED"  # this call committed the obligation
    ALREADY_RESERVED = "ALREADY_RESERVED"  # an equal obligation exists; the stored one is returned, nothing written
    DUPLICATE_ANCHOR = "DUPLICATE_ANCHOR"  # another obligation owns this anchor id; nothing written, nothing rewritten
    # The obligation id or action id exists with different values. An incident: nothing is rewritten.
    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True)
class ReserveResult:
    outcome: ReserveOutcome
    stored: AnchorObligation | None = None  # the row that decided the outcome; None only where none is readable

    def __post_init__(self) -> None:
        require(type(self.outcome) is ReserveOutcome, "outcome")
        require(self.stored is None or type(self.stored) is AnchorObligation, "stored")
        if self.outcome in (ReserveOutcome.RESERVED, ReserveOutcome.ALREADY_RESERVED):
            require(self.stored is not None, "stored")


class AnchorStore(Protocol):
    """Raises ``CommitOutcomeUnknown`` when a commit cannot be confirmed and ``AnchorStoreUnavailable`` otherwise.

    Uniqueness the adapter must enforce: ``obligation_id``, ``anchor_id`` and ``(deployment, action_id)`` are each unique.
    """

    def reserve(self, obligation: AnchorObligation) -> ReserveResult:
        """Insert a ``RESERVED`` obligation. An equal replay is ``ALREADY_RESERVED`` and returns the stored row."""
        ...

    def read(self, *, obligation_id: UUID) -> AnchorObligation | None:
        """Takes the obligation lock an in-doubt transaction holds, then reads: ``None`` means rolled back."""
        ...

    def mark_published(self, *, obligation_id: UUID) -> AnchorObligation: ...

    def mark_failed(self, *, obligation_id: UUID) -> AnchorObligation: ...

    def mark_duplicate(self, *, obligation_id: UUID) -> AnchorObligation:
        """The chain reported an existing record for the anchor. Idempotent; never changes a stored value."""
        ...


class PublishOutcome(StrEnum):
    NOT_REQUIRED = "NOT_REQUIRED"  # legacy, unfunded, cancelled or SYSTEM_FAULT: no obligation was created
    RESERVED = "RESERVED"  # stored and not yet published
    PREPARED = "PREPARED"  # carries the ``NewAction`` to enqueue
    ALREADY_PUBLISHED = "ALREADY_PUBLISHED"
    DUPLICATE_ANCHOR = "DUPLICATE_ANCHOR"  # an anchor already exists: terminal, idempotent, never an error
    FAILED = "FAILED"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    COMMIT_UNKNOWN = "COMMIT_UNKNOWN"  # the readback did not show the wanted state: repeat with the same identity


@dataclass(frozen=True, slots=True)
class PublishResult:
    outcome: PublishOutcome
    obligation: AnchorObligation | None = None
    action: NewAction | None = None  # PREPARED only

    def __post_init__(self) -> None:
        require(type(self.outcome) is PublishOutcome, "outcome")
        require(self.obligation is None or type(self.obligation) is AnchorObligation, "obligation")
        require((self.action is not None) is (self.outcome is PublishOutcome.PREPARED), "action")
        if self.outcome is PublishOutcome.PREPARED:
            require(type(self.action) is NewAction, "action")


_FROM_STATUS = {
    AnchorStatus.RESERVED: PublishOutcome.RESERVED,
    AnchorStatus.PUBLISHED: PublishOutcome.ALREADY_PUBLISHED,
    AnchorStatus.FAILED: PublishOutcome.FAILED,
    AnchorStatus.DUPLICATE: PublishOutcome.DUPLICATE_ANCHOR,
}


def build_publish_action(obligation: AnchorObligation) -> NewAction:
    """The ``PUBLISH`` action as a pure function of the stored obligation: no clock, no draw, no recomputation."""
    require(type(obligation) is AnchorObligation, "obligation")
    return publish_action(
        obligation.deployment,
        obligation.anchor_id,
        obligation.commitment,
        obligation.scheme_version,
        obligation.action_id,
        obligation.obligation_id,
    )


class AnchorPublisher:
    """Composes the store and the builder. It holds no state of its own, so a restart loses nothing."""

    def __init__(self, store: AnchorStore) -> None:
        self._store = store

    def reserve(self, obligation: AnchorObligation, *, funded: bool, accepted_signed_result: bool) -> PublishResult:
        """Store the obligation if the policy requires one; otherwise write nothing."""
        require(type(obligation) is AnchorObligation and obligation.status is AnchorStatus.RESERVED, "obligation")
        if not anchor_obligation_required(funded=funded, accepted_signed_result=accepted_signed_result):
            return PublishResult(PublishOutcome.NOT_REQUIRED)
        try:
            result = self._store.reserve(obligation)
        except CommitOutcomeUnknown:
            stored = self._store.read(obligation_id=obligation.obligation_id)
            if stored is None or _identity(stored) != _identity(obligation):
                return PublishResult(PublishOutcome.COMMIT_UNKNOWN)
            return PublishResult(_FROM_STATUS[stored.status], stored)
        if result.outcome is ReserveOutcome.DUPLICATE_ANCHOR:
            return PublishResult(PublishOutcome.DUPLICATE_ANCHOR, result.stored)
        if result.outcome is ReserveOutcome.CONFLICT:
            return PublishResult(PublishOutcome.CONFLICT)
        assert result.stored is not None
        return PublishResult(_FROM_STATUS[result.stored.status], result.stored)

    def prepare(self, *, obligation_id: UUID) -> PublishResult:
        """``PREPARED`` with an equal action on every call while the obligation is ``RESERVED``."""
        require(type(obligation_id) is UUID, "obligation_id")
        stored = self._store.read(obligation_id=obligation_id)
        if stored is None:
            return PublishResult(PublishOutcome.NOT_FOUND)
        if stored.status is AnchorStatus.RESERVED:
            return PublishResult(PublishOutcome.PREPARED, stored, build_publish_action(stored))
        return PublishResult(_FROM_STATUS[stored.status], stored)

    def record_published(self, *, obligation_id: UUID) -> PublishResult:
        return self._move(obligation_id, AnchorStatus.PUBLISHED)

    def record_failed(self, *, obligation_id: UUID) -> PublishResult:
        return self._move(obligation_id, AnchorStatus.FAILED)

    def record_duplicate(self, *, obligation_id: UUID) -> PublishResult:
        return self._move(obligation_id, AnchorStatus.DUPLICATE)

    def _move(self, obligation_id: UUID, wanted: AnchorStatus) -> PublishResult:
        require(type(obligation_id) is UUID, "obligation_id")
        mark = {
            AnchorStatus.PUBLISHED: self._store.mark_published,
            AnchorStatus.FAILED: self._store.mark_failed,
            AnchorStatus.DUPLICATE: self._store.mark_duplicate,
        }[wanted]
        try:
            stored = mark(obligation_id=obligation_id)
        except AnchorStateConflict:
            return PublishResult(PublishOutcome.CONFLICT)
        except CommitOutcomeUnknown:
            stored = self._store.read(obligation_id=obligation_id)
            if stored is None or stored.status is not wanted:
                return PublishResult(PublishOutcome.COMMIT_UNKNOWN)
        return PublishResult(_FROM_STATUS[stored.status], stored)


def _identity(obligation: AnchorObligation) -> tuple[object, ...]:
    """Everything but the status: the values that must never change after ``reserve``."""
    return (
        obligation.deployment,
        obligation.anchor_id,
        obligation.commitment,
        obligation.scheme_version,
        obligation.action_id,
        obligation.obligation_id,
    )


__all__ = [
    "AnchorObligation",
    "AnchorPublisher",
    "AnchorStateConflict",
    "AnchorStatus",
    "AnchorStore",
    "AnchorStoreUnavailable",
    "PublishOutcome",
    "PublishResult",
    "ReserveOutcome",
    "ReserveResult",
    "build_publish_action",
]
