"""Read-only discovery port for ``RESERVED`` faucet claims (PROPOSED; DEC-P3-CFAUCET-FINISH-CALLER-01).

TV3 declares the shape the finish sweep needs; TV2 owns the persistence adapter. The port reads and writes nothing else
and holds nothing between calls: a page is a plain value, so the sweep never keeps a connection or a lock while it waits.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from gpu_marketplace.common.chain_values import (
    DeploymentKey,
    require,
    require_bytes,
    require_int,
)

MAX_CURSOR_BYTES = 64


@dataclass(frozen=True)
class ReservedClaimRef:
    """One claim that was ``RESERVED`` when the page was read: the exact id and the version to pass to the finisher."""

    claim_id: bytes
    version: int
    expires_at: int

    def __post_init__(self) -> None:
        require_bytes(self.claim_id, 32, "claim_id", nonzero=True)
        require_int(self.version, "version", minimum=1)
        require_int(self.expires_at, "expires_at", minimum=1)


@dataclass(frozen=True)
class ReservedClaimPage:
    """A bounded page of one pinned deployment, in a deterministic order.

    ``next_cursor`` is opaque to the sweep. ``None`` means the end of the set; a page without items has no next cursor.
    """

    deployment: DeploymentKey
    items: tuple[ReservedClaimRef, ...]
    next_cursor: bytes | None

    def __post_init__(self) -> None:
        require(isinstance(self.deployment, DeploymentKey), "deployment")
        require(type(self.items) is tuple and all(isinstance(item, ReservedClaimRef) for item in self.items), "items")
        require(len({item.claim_id for item in self.items}) == len(self.items), "items")
        if self.next_cursor is not None:
            require(type(self.next_cursor) is bytes and 1 <= len(self.next_cursor) <= MAX_CURSOR_BYTES, "next_cursor")
            require(bool(self.items), "next_cursor")


class ReservedClaimDiscovery(Protocol):
    """TV2's read-only port. Same pinned deployment as the finisher's store; exact claim and version per item."""

    def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
        """At most ``limit`` ``RESERVED`` claims of ``deployment`` after the opaque cursor ``after`` (``None`` = from the
        start), in one stable order, each exactly once per traversal while it stays ``RESERVED``. One short read: no lock
        is held after it returns. Raises when the source cannot answer."""
        ...


class AsyncReservedClaimDiscovery(Protocol):
    """Event-loop orchestration port for one independently admitted page read.

    Implementations may dispatch the synchronous repository call to a Manager
    worker, but one invocation must cover exactly one page UoW.
    """

    async def list_reserved_async(
        self, deployment: DeploymentKey, after: bytes | None, limit: int
    ) -> ReservedClaimPage:
        """Read one page and release its Manager admission before returning."""
        ...
