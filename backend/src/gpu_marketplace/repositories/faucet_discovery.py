"""The PostgreSQL adapter of TV3's ``ReservedClaimDiscovery`` port (C-FAUCET finish sweep).

It adds no SQL of its own: the one short read-only statement, its keyset cursor and its bounds are
``PostgresFaucetStore.read_reserved_page``. This class only maps that page onto the port's value objects.

Ordering contract, chosen with TV3 and TV5 (option a of #337 comment 7882327470): a traversal is a keyset walk over
``(claim_epoch, claim_id)``, not a snapshot. A claim reserved after the walk started is listed in it only when its key
sorts after the cursor; otherwise the next traversal finds it. Nothing is listed twice and nothing that stays
``RESERVED`` and sorts after the cursor is skipped. The sweep rediscovers on every cycle, so no high-water mark is needed.
"""

from __future__ import annotations

from gpu_marketplace.common.chain_values import DeploymentKey, require
from gpu_marketplace.faucet.discovery import ReservedClaimPage, ReservedClaimRef
from gpu_marketplace.repositories.faucet import PostgresFaucetStore


class PostgresReservedClaimDiscovery:
    """``ReservedClaimDiscovery`` over one ``PostgresFaucetStore``. Run it on the Manager login, like the finisher."""

    def __init__(self, store: PostgresFaucetStore) -> None:
        require(isinstance(store, PostgresFaucetStore), "store")
        self._store = store

    def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
        page = self._store.read_reserved_page(deployment, after, limit)
        return ReservedClaimPage(
            deployment,
            tuple(ReservedClaimRef(item.claim_id, item.version, item.expires_at) for item in page.items),
            page.next_cursor,
        )
