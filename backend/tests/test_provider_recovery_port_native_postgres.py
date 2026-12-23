"""The Manager-owned chain-index adapter as the ``ProviderProjectionRecovery`` port, on PostgreSQL 16.

The GPURegistry indexer receives this adapter as its recovery port. Here its two calls run against the store of
``0025`` with a login of ``gpm_indexer_rw`` that the test provisions; it is not a production login or an ACL approval.
The scene of ``test_provider_registrations_postgres`` leaves a finalized event stored and its intent pending, as after a
crash between the chain-index commit and the projection. No RPC and no indexer loop run.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import asyncio

import pytest
from gpu_marketplace.repositories.provider_registrations import ProviderRefused
from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY
from test_chain_relay_postgres import engines, unit  # noqa: F401 - fixtures
from test_manager_phase3_chain_index_resource_adapter import (
    DB_RESOURCES,
    _owned_resources,
    _shutdown,
)
from test_provider_registrations_postgres import (  # noqa: F401 - fixtures
    KEY,
    database,
    h,
    logins,
    manager_engine,
    owner,
    rolled_out,
    scene,
    script,
    store_event_without_projection,
)


def test_the_manager_adapter_recovers_a_pending_projection_as_the_indexer(scene, engines: dict) -> None:
    scene.register()
    store_event_without_projection(scene)
    assert scene.row()["pending_action_id"] is not None

    async def exercise() -> None:
        owned, admission, executors = _owned_resources(lambda _completion: None)
        try:
            port = owned.create_postgres_chain_index_store(
                unit_of_work=unit(engines["indexer"], INDEXER_IDENTITY), stream=KEY, resource_vector=DB_RESOURCES
            )
            # Before the head is observed the guard of 0025 refuses the apply and the intent stays pending.
            with pytest.raises(ProviderRefused):
                await port.reconcile_pending(KEY)
            assert scene.row()["pending_action_id"] is not None
            checkpoint = await port.read_checkpoint(KEY)
            await port.observe(
                KEY,
                block_number=checkpoint.block_number,
                block_hash=checkpoint.block_hash,
                generation=checkpoint.generation,
            )
            assert await port.reconcile_pending(KEY) == 1
            assert await port.reconcile_pending(KEY) == 0
            assert await admission.wait_for_registry_settlement()
            assert admission.snapshot().used.database_connections == 0
            assert admission.snapshot().db_ownership_complete
        finally:
            await _shutdown(admission, executors)

    asyncio.run(exercise())
    assert scene.row()["pending_action_id"] is None
