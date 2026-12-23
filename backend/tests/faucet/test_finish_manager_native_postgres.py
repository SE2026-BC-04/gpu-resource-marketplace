"""Native role proof for the Manager threaded bridge; disposable DB fixture only."""

from __future__ import annotations

import asyncio
import os

import pytest
from db_safety import TestDatabase
from gpu_marketplace.manager.resource_admission import ManagerResourceVector
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import RELAY_IDENTITY, PostgresUnitOfWork
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from test_manager_phase3_chain_index_resource_adapter import _owned_resources, _shutdown

_RESOURCES = ManagerResourceVector(1, 1, 1)


def test_native_relay_login_runs_through_relayer_admission_only(test_database: TestDatabase) -> None:
    relay_url = os.environ.get("GPU_MARKETPLACE_TEST_RELAY_DATABASE_URL")
    if not relay_url:
        pytest.skip("NOT_RUN: no separately provisioned disposable gpm_relay_app credential")
    relay = make_url(relay_url)
    target = make_url(test_database.url)
    if (
        relay.username != RELAY_IDENTITY.login
        or (relay.host, relay.port, relay.database) != (target.host, target.port, target.database)
    ):
        pytest.fail("native Relay credential must target the vetted disposable cluster and database")
    engine = create_engine(relay_url, connect_args={"application_name": "gpm-pytest-relayer", "connect_timeout": 5})

    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        try:
            unit = PostgresUnitOfWork(
                sessionmaker(engine),
                identity=RELAY_IDENTITY,
                lock_timeout_ms=10_000,
                statement_timeout_ms=15_000,
            )
            bridge = owner.create_threaded_unit_of_work(
                unit,
                group=Phase3ManagerGroup.RELAYER,
                resource_vector=_RESOURCES,
                owner_identity=("faucet-finish", "native-role-test"),
            )

            def verify(tx):
                return tx.execute(
                    text("SELECT current_user, session_user, current_setting('transaction_isolation')")
                ).one()

            observed = await owner.run_threaded_operation(
                "faucet-finish-native-role",
                lambda _operation: bridge.read(verify),
            )
            assert tuple(observed) == ("gpm_relay_app", "gpm_relay_app", "read committed")
            assert admission.snapshot().completed_operations == 1
            assert admission.snapshot().db_ownership_complete

            with pytest.raises(ValueError, match="gpm_manager_app identity, or gpm_relay_app on the RELAYER lane"):
                owner.create_threaded_unit_of_work(
                    unit,
                    group=Phase3ManagerGroup.INDEXER,
                    resource_vector=_RESOURCES,
                    owner_identity=("faucet-finish", "wrong-lane-test"),
                )
        finally:
            await _shutdown(admission, executors)

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()
