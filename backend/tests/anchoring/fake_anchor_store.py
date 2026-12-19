"""FAKE in-memory anchor store, for tests only. It is not an adapter and proves nothing about PostgreSQL.

Deterministic: one lock stands for the obligation lock, there is no clock and no randomness. ``lose_next_commit`` models
a lost commit answer: ``"after"`` keeps the write, ``"before"`` rolls it back; both raise ``CommitOutcomeUnknown``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace
from uuid import UUID

from gpu_marketplace.anchoring.ports import (
    AnchorObligation,
    AnchorStateConflict,
    AnchorStatus,
    ReserveOutcome,
    ReserveResult,
)
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown


@dataclass
class _State:
    rows: dict[UUID, AnchorObligation] = field(default_factory=dict)
    gate: threading.Lock = field(default_factory=threading.Lock)
    lose: str | None = None


class FakeAnchorStore:
    def __init__(self, state: _State | None = None) -> None:
        self._s = state or _State()

    def restart(self) -> FakeAnchorStore:
        """A new process over the same durable state."""
        return FakeAnchorStore(self._s)

    def lose_next_commit(self, *, after: bool) -> None:
        self._s.lose = "after" if after else "before"

    def _commit(self, apply) -> None:
        mode, self._s.lose = self._s.lose, None
        if mode != "before":
            apply()
        if mode:
            raise CommitOutcomeUnknown

    def reserve(self, obligation: AnchorObligation) -> ReserveResult:
        with self._s.gate:
            rows = self._s.rows
            same = rows.get(obligation.obligation_id)
            if same is not None:
                same_values = replace(same, status=AnchorStatus.RESERVED) == obligation
                return ReserveResult(ReserveOutcome.ALREADY_RESERVED if same_values else ReserveOutcome.CONFLICT, same)
            for other in rows.values():
                if other.anchor_id == obligation.anchor_id:
                    return ReserveResult(ReserveOutcome.DUPLICATE_ANCHOR, other)
                if (other.deployment, other.action_id) == (obligation.deployment, obligation.action_id):
                    return ReserveResult(ReserveOutcome.CONFLICT)
            self._commit(lambda: rows.__setitem__(obligation.obligation_id, obligation))
            return ReserveResult(ReserveOutcome.RESERVED, obligation)

    def read(self, *, obligation_id: UUID) -> AnchorObligation | None:
        with self._s.gate:
            return self._s.rows.get(obligation_id)

    def _move(self, obligation_id: UUID, wanted: AnchorStatus) -> AnchorObligation:
        with self._s.gate:
            row = self._s.rows[obligation_id]
            if row.status is wanted:
                return row
            if row.status is not AnchorStatus.RESERVED:
                raise AnchorStateConflict
            moved = replace(row, status=wanted)
            self._commit(lambda: self._s.rows.__setitem__(obligation_id, moved))
            return moved

    def mark_published(self, *, obligation_id: UUID) -> AnchorObligation:
        return self._move(obligation_id, AnchorStatus.PUBLISHED)

    def mark_failed(self, *, obligation_id: UUID) -> AnchorObligation:
        return self._move(obligation_id, AnchorStatus.FAILED)

    def mark_duplicate(self, *, obligation_id: UUID) -> AnchorObligation:
        return self._move(obligation_id, AnchorStatus.DUPLICATE)
