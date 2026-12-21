"""``PostgresReservedClaimDiscovery`` through TV3's reusable ``ReservedClaimDiscoveryContract`` on real PostgreSQL.

The claims are made by the real ``reserve_claim`` (with the real ``MINT_CLAIM`` action); only ``version`` is raised
afterwards by the owner with the guard off, because no ordinary write moves a ``RESERVED`` claim's version. Skipped with
the shared NOT_RUN reason when no disposable cluster is set.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

from datetime import timedelta

import pytest
from faucet.test_discovery_port import ReservedClaimDiscoveryContract, Seed
from sqlalchemy import text
from sqlalchemy.engine import Engine
from test_faucet_store_postgres import (  # noqa: F401 - fixtures
    call,
    database,
    make_finisher,
    make_store,
    new_account,
    reserve,
    set_guard,
    store,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

from gpu_marketplace.chain_accounts.ports import FaucetLimits, ReserveResult
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.faucet.discovery import ReservedClaimDiscovery, ReservedClaimRef
from gpu_marketplace.repositories.faucet import PostgresFaucetStore
from gpu_marketplace.repositories.faucet_discovery import PostgresReservedClaimDiscovery

ROOMY = FaucetLimits(amount=10, cooldown=timedelta(hours=1), daily_cap=10_000)  # the contract seeds many in one epoch


class TestPostgresAdapterSatisfiesTheContract(ReservedClaimDiscoveryContract):
    @pytest.fixture(autouse=True)
    def _wire(self, store: PostgresFaucetStore, database: Engine) -> None:
        self._adapter = PostgresReservedClaimDiscovery(store)
        self._store, self._database = store, database

    def make(self) -> tuple[ReservedClaimDiscovery, Seed]:
        def seed(deployment: DeploymentKey, refs: list[ReservedClaimRef]) -> None:
            for item in refs:
                epoch = (item.expires_at - 1) // 86400
                made = call(
                    new_account(self._database),
                    token=deployment,
                    claim_id=item.claim_id,
                    claim_epoch=epoch,
                    expires=item.expires_at,
                )
                assert reserve(self._store, made, ROOMY).result is ReserveResult.RESERVED
                if item.version != 1:
                    set_guard(self._database, False)
                    try:
                        with self._database.begin() as connection:
                            connection.execute(
                                text("UPDATE faucet_claims SET version = :v WHERE claim_id = :c"),
                                {"v": item.version, "c": item.claim_id},
                            )
                    finally:
                        set_guard(self._database, True)

        return self._adapter, seed


def test_fda01_a_store_of_another_kind_is_refused() -> None:
    with pytest.raises(ChainValueError):
        PostgresReservedClaimDiscovery(object())  # type: ignore[arg-type]


def test_fda02_the_page_carries_the_deployment_and_the_store_cursor(store: PostgresFaucetStore, database: Engine) -> None:
    from test_faucet_discovery_postgres import reserve_in
    from test_faucet_store_postgres import EPOCH, TOKEN

    adapter = PostgresReservedClaimDiscovery(store)
    first = reserve_in(store, database, epoch=EPOCH)
    reserve_in(store, database, epoch=EPOCH + 1)
    page = adapter.list_reserved(TOKEN, None, 1)
    assert page.deployment == TOKEN and [item.claim_id for item in page.items] == [first]
    assert page.next_cursor == store.read_reserved_page(TOKEN, None, 1).next_cursor
