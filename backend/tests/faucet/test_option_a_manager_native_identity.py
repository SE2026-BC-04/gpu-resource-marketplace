"""Native disposable role check for the Option A Manager read boundary."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from gpu_marketplace.chain_accounts.ports import ClaimStatus, FinishResult
from db_safety import TestDatabase
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.faucet.finish import ClaimFinisher
from gpu_marketplace.faucet.finish_sweep import FinishSweeper, SweepConfig
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import (
    ManagerOwnedResources,
    _OperationBoundReadUnitOfWork,
)
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.faucet import NotVerified, PostgresFaucetStore
from gpu_marketplace.repositories.unit_of_work import (
    CommitUnknown,
    Committed,
    MANAGER_IDENTITY,
    PostgresUnitOfWork,
)
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from test_rollout_readiness_postgres import (  # noqa: F401 - import guarded database fixtures
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
)
from test_faucet_store_postgres import (  # noqa: F401 - native disposable fixtures and setup helpers
    call as make_faucet_call,
    close_action,
    database,
    make_finisher,
    make_store,
    new_account,
    reserve,
    store,
)

RESOURCES = ManagerResourceVector(1, 1, 1)


@pytest.fixture
def faucet_database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, "0030_c_faucet_store")
    return owner


@pytest.fixture
def relay_probe_engine(
    faucet_database: Engine,
    logins: Logins,  # noqa: F811
    test_database: TestDatabase,
) -> Iterator[Engine]:
    login = "gpm_tv5_relay_probe"
    password = secrets.token_hex(16)
    with faucet_database.begin() as connection:
        existing = connection.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": login}
        ).scalar_one_or_none()
        if existing is not None:
            pytest.fail("the unique disposable Relay probe role already exists")
        connection.exec_driver_sql(
            f"CREATE ROLE {login} LOGIN PASSWORD '{password}' IN ROLE gpm_relay_rw"
        )
    url = make_url(test_database.url).set(username=login, password=password)
    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()
        with faucet_database.begin() as connection:
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {login}")


def _owned_resources(on_outcome):
    reservations = {lane: RESOURCES for lane in ALL_MANAGER_RESOURCE_LANES}
    executors = {
        lane: BoundedExecutor(max_workers=1, max_pending=0) for lane in reservations
    }
    admission = ManagerResourceAdmission(
        ManagerResourceBudget(
            capacity=ManagerResourceVector(
                len(reservations), len(reservations), len(reservations)
            ),
            reservations=reservations,
        ),
        lane_executors=executors,
    )
    manager_resources = ManagerOwnedResources(
        admission,
        on_outcome,
        1,
        1,
        phase2_readiness_operation=lambda _report_sink: None,
    )
    return manager_resources, admission, executors


async def _shutdown(admission, executors) -> None:
    snapshot = await admission.drain()
    assert snapshot.worker_idle
    for executor in dict.fromkeys(executors.values()):
        await executor.shutdown()


def test_manager_reservation_read_uses_manager_login_and_relay_cannot_read_claims(
    faucet_database: Engine,
    logins: Logins,  # noqa: F811
    relay_probe_engine: Engine,
) -> None:
    async def scenario() -> None:
        manager_engine = create_engine(logins.url(MANAGER_LOGIN))
        unit = PostgresUnitOfWork(
            sessionmaker(manager_engine),
            identity=MANAGER_IDENTITY,
            lock_timeout_ms=10000,
            statement_timeout_ms=10000,
        )
        completions = []
        manager_resources, admission, executors = _owned_resources(completions.append)
        verifier = manager_resources.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=decide,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        try:

            def read_session_identity(report_sink):
                return _OperationBoundReadUnitOfWork(unit, report_sink).read(
                    lambda tx: tx.execute(
                        text(
                            "SELECT session_user, current_user, "
                            "current_setting('transaction_isolation')"
                        )
                    ).one()
                )

            identity_handle = manager_resources.submit_phase3_db(
                Phase3ManagerGroup.RELAYER,
                RESOURCES,
                read_session_identity,
                owner_identity="faucet-manager-session-identity",
            )
            session_user, current_user, isolation = await identity_handle.wait()
            assert session_user == MANAGER_IDENTITY.login
            assert current_user in MANAGER_IDENTITY.roles
            assert isolation.casefold() == "read committed"

            answer = await verifier.verify_reservation(
                UUID(int=9001),
                b"\x90" * 32,
                DeploymentKey(31337, b"\x91" * 20, b"\x92" * 32),
            )
            assert answer is NotVerified.NOT_FOUND
            with (
                relay_probe_engine.connect() as connection,
                pytest.raises(DBAPIError) as denied,
            ):
                connection.execute(
                    text("SELECT state FROM public.faucet_claims LIMIT 0")
                )
            assert getattr(denied.value.orig, "sqlstate", None) == "42501"
            await admission.wait_for_idle()
            assert all(
                completion.operation.lane is Phase3ResourceLane.RELAYER
                for completion in completions
            )
        finally:
            await _shutdown(admission, executors)
            manager_engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("unknown_after_commit", [False, True], ids=["ordinary", "unknown-commit-readback"])
def test_native_finish_sweeper_uses_one_manager_admission_per_uow(
    database: Engine,
    logins: Logins,  # noqa: F811
    relay_probe_engine: Engine,
    store: PostgresFaucetStore,  # noqa: F811
    make_finisher,  # noqa: ANN001, F811
    monkeypatch,
    unknown_after_commit: bool,
) -> None:
    made = make_faucet_call(new_account(database))
    reservation = reserve(store, made)
    assert reservation.result.value == "RESERVED"
    close_action(database, made.action.action_id, "SUCCEEDED")

    effective_roles = []

    def capture_session(work, tx):
        row = tx.execute(
            text(
                "SELECT session_user, current_user, "
                "current_setting('transaction_isolation')"
            )
        ).one()
        effective_roles.append((row.session_user, row.current_user, row[2]))
        return work(tx)

    original_uow_read = PostgresUnitOfWork.read
    original_uow_write = PostgresUnitOfWork.write
    inject_unknown = [unknown_after_commit]

    def tracked_uow_read(self, work, *, report=None):
        return original_uow_read(
            self, lambda tx: capture_session(work, tx), report=report
        )

    def tracked_uow_write(self, work, *, report=None):
        result = original_uow_write(
            self, lambda tx: capture_session(work, tx), report=report
        )
        if inject_unknown[0] and isinstance(result, Committed):
            inject_unknown[0] = False
            return CommitUnknown(None, result.value)
        return result

    monkeypatch.setattr(PostgresUnitOfWork, "read", tracked_uow_read)
    monkeypatch.setattr(PostgresUnitOfWork, "write", tracked_uow_write)
    manager_store = make_finisher(PostgresUnitOfWork)
    call_order = []
    read_number = 0
    original_discovery = PostgresFaucetStore.read_reserved_page
    original_read_claim = PostgresFaucetStore.read_claim_by_id
    original_finish = PostgresFaucetStore.finish_claim

    def tracked_discovery(self, *args, **kwargs):
        call_order.append("discovery")
        return original_discovery(self, *args, **kwargs)

    def tracked_read_claim(self, *args, **kwargs):
        nonlocal read_number
        call_order.append("claim-read" if read_number == 0 else "readback")
        read_number += 1
        return original_read_claim(self, *args, **kwargs)

    def tracked_finish(self, *args, **kwargs):
        call_order.append("write")
        return original_finish(self, *args, **kwargs)

    monkeypatch.setattr(PostgresFaucetStore, "read_reserved_page", tracked_discovery)
    monkeypatch.setattr(PostgresFaucetStore, "read_claim_by_id", tracked_read_claim)
    monkeypatch.setattr(PostgresFaucetStore, "finish_claim", tracked_finish)

    async def scenario() -> None:
        completions = []
        resources, admission, executors = _owned_resources(completions.append)
        finish_store = resources.create_postgres_faucet_finish_store(
            unit_of_work=manager_store._unit,
            deployment=made.action.deployment,
            rule=decide,
            mint_amount=manager_store._mint_amount,
            resource_vector=RESOURCES,
        )
        sweeper = FinishSweeper(
            config=SweepConfig(
                max_asks_per_cycle=1,
                cycle_budget_ms=1000,
                page_size=1,
                max_pages_per_cycle=1,
                max_tracked=2,
                max_consecutive_failures=1,
                fast_attempts=1,
                fast_base_delay_ms=10,
                fast_max_delay_ms=10,
                fast_factor=2,
                slow_attempts=1,
                slow_period_ms=10,
                stuck_period_ms=10,
                jitter_permille=0,
                close_margin_s=1,
            ),
            deployment=made.action.deployment,
            discovery=finish_store,
            finisher=ClaimFinisher(finish_store),
            clock=SimpleNamespace(monotonic_ms=lambda: 0, unix_seconds=lambda: 1),
            alarm=SimpleNamespace(claim_stuck=lambda *_: None, claim_unsettled=lambda *_: None),
        )
        try:
            report = await sweeper.run_cycle_async()
            assert report.minted == 1
            expected_calls = ["discovery", "claim-read", "write"]
            if unknown_after_commit:
                expected_calls.append("readback")
            assert call_order == expected_calls
            expected_count = len(expected_calls)
            await admission.wait_for_idle()
            await admission.wait_for_db_ownership_resolution()
            await admission.wait_for_outcome_delivery()
            assert len(completions) == expected_count
            assert len({item.operation.operation_id for item in completions}) == expected_count
            assert all(
                item.operation.lane is Phase3ResourceLane.RELAYER
                for item in completions
            )
            assert all(
                item.operation.owner_identity[0] == "faucet-finish-uow"
                for item in completions
            )
            assert len(effective_roles) == expected_count
            assert all(login == MANAGER_LOGIN for login, _, _ in effective_roles)
            assert all(role in MANAGER_IDENTITY.roles for _, role, _ in effective_roles)
            assert all(isolation.casefold() == "read committed" for _, _, isolation in effective_roles)
            with database.connect() as connection:
                row = connection.execute(
                    text(
                        "SELECT state, version FROM faucet_claims "
                        "WHERE claim_id = :claim"
                    ),
                    {"claim": made.action.action_id},
                ).one()
            assert (row.state, row.version) == (ClaimStatus.MINTED.value, 2)
            with (
                relay_probe_engine.connect() as connection,
                pytest.raises(DBAPIError) as denied,
            ):
                connection.execute(text("SELECT state FROM public.faucet_claims LIMIT 0"))
            assert getattr(denied.value.orig, "sqlstate", None) == "42501"
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())
