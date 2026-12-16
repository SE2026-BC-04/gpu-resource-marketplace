"""Canonical public API for finalized network and explorer read projections."""
from __future__ import annotations

import re
from typing import Protocol

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from gpu_marketplace.network_explorer import NetworkExplorerSnapshot, PublicNetworkManifest

_CURSOR = re.compile(r"^(?:0x)?[0-9a-fA-F]{64}$")

class NetworkExplorerReader(Protocol):
    def read(self, *, manifest: PublicNetworkManifest | None, after_escrow_id: bytes | None) -> NetworkExplorerSnapshot:
        """Return one bounded snapshot; implementations must never call an RPC endpoint."""
        ...

def create_network_explorer_router(
    reader: NetworkExplorerReader,
    *,
    manifest: PublicNetworkManifest | None,
) -> APIRouter:
    router = APIRouter()

    @router.get(
        "/api/v1/network/explorer",
        response_model=NetworkExplorerSnapshot,
        tags=["network"],
    )
    def get_network_explorer(
        after_escrow_id: str | None = Query(default=None, min_length=64, max_length=66),
    ) -> JSONResponse:
        cursor: bytes | None = None
        if after_escrow_id is not None:
            if _CURSOR.fullmatch(after_escrow_id) is None:
                raise HTTPException(status_code=422, detail="invalid explorer cursor")
            raw = after_escrow_id[2:] if after_escrow_id.startswith("0x") else after_escrow_id
            cursor = bytes.fromhex(raw)
        snapshot = reader.read(manifest=manifest, after_escrow_id=cursor)
        return JSONResponse(
            content=snapshot.model_dump(mode="json"),
            headers={"Cache-Control": "no-store"},
        )

    return router
