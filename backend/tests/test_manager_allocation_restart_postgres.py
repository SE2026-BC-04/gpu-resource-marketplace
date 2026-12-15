"""Native PostgreSQL proof that an unknown TX-ALLOCATE survives Manager restart."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Iterator
from uuid import UUID

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.manager.allocation_ports import Allocated, CommitOutcomeUnknown, Noop
from gpu_marketplace.manager.composition import AllocationReconciliationDeferred
from gpu_marketplace.manager.resource_admission import ManagerResourceOutcomeDeliveryError
from gpu_marketplace.repositories.allocation_reconciliation import (
    AllocationCommitted,
    AllocationUnknown,
)
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    CommitUnknown,
    Committed,
    PostgresUnitOfWork,
)
from conftest import reset_schema
from db_safety import TestDatabase
from phase2_pg_support import seed_phase1
from role_credentials import restored_login_role_credentials
from test_allocation_transaction_postgres import signer
from test_manager_scheduler_recovery import _close_admission, _new_adapter, _report_clean
from test_phase2_role_grants_postgres import MANAGER_LOGIN, R1_REVISION, R2_REVISION


@pytest.fixture
def r1_database(clean_database: Engine, alembic_config: Config, test_database: TestDatabase) -> Iterator[Engine]:
    command.upgrade(alembic_config, R1_REVISION)
    try:
        yield clean_database
    finally:
        reset_schema(clean_database, test_database)


@pytest.fixture
def r2_database(r1_database: Engine, alembic_config: Config) -> Engine:
    command.upgrade(alembic_config, R2_REVISION)
    return r1_database


@pytest.fixture
def native_engines(r2_database: Engine, test_database: TestDatabase) -> Iterator[dict[str, Engine]]:
    with restored_login_role_credentials(r2_database):
        password = secrets.token_hex(16)
        with r2_database.begin() as connection:
            connection.exec_driver_sql(f'ALTER ROLE "{MANAGER_LOGIN}" LOGIN PASSWORD \'{password}\'')
        manager = create_engine(
            make_url(test_database.url)
            .set(username=MANAGER_LOGIN, password=password)
            .render_as_string(hide_password=False),
            connect_args={"application_name": "gpm-manager-restart-recovery", "connect_timeout": 5},
        )
        try:
            yield {MANAGER_LOGIN: manager}
        finally:
            manager.dispose()


def _manager_uow(engine: Engine) -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        sessionmaker(engine),
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=1_500,
        statement_timeout_ms=7_000,
    )


class _CommittedButReplyLost(PostgresUnitOfWork):
    """Commit on PostgreSQL, then report a lost answer and defer readback."""

    def __init__(self, delegate: PostgresUnitOfWork) -> None:
        self._delegate = delegate
        self.last_unknown: CommitUnknown[Allocated] | None = None
        self.read_calls = 0

    def write(self, operation, *, report=None):
        result = self._delegate.write(operation, report=report)
        if isinstance(result, Committed):
            self.last_unknown = CommitUnknown("08006", result.value, result.cleanup)
            return self.last_unknown
        return result

    def read(self, operation, *, report=None):
        self.read_calls += 1
        if report is not None:
            _report_clean(report)
        return AllocationUnknown()


def test_native_unknown_allocation_is_reconciled_from_durable_state_after_manager_restart(
    r2_database: Engine, native_engines: dict[str, Engine]
) -> None:
    with r2_database.begin() as owner:
        seed = seed_phase1(owner, status="QUEUED")
        proof = signer(owner, seed)

    manager = native_engines["gpm_manager_app"]

    async def scenario() -> None:
        stop_event = asyncio.Event()
        waits: list[float] = []

        async def wait_for_interval(_stop_event: asyncio.Event, seconds: float) -> bool:
            waits.append(seconds)
            return False

        first_adapter, first_admission = _new_adapter()
        lost_uow = _CommittedButReplyLost(_manager_uow(manager))
        first_adapter.configure_recovery(
            stop_event=stop_event,
            claims_allowed=lambda: True,
            wait_for_interval=wait_for_interval,
            scan_interval_seconds=7.5,
        )
        try:
            with pytest.raises(AllocationReconciliationDeferred):
                await first_adapter.resolve_allocation(
                    lambda: first_adapter.submit_allocation_transaction(
                        lost_uow,
                        listing_id=UUID(seed.listing_id),
                        signer=proof,
                    ),
                    lost_uow,
                )

            assert lost_uow.read_calls == 3
            assert waits == [7.5, 7.5]
            unknown = lost_uow.last_unknown
            assert unknown is not None and type(unknown.intended) is Allocated
            expected = (
                UUID(seed.listing_id),
                unknown.intended.job_id,
                unknown.intended.attempt_id,
                unknown.intended.event_id,
            )
            assert first_adapter.has_pending_allocation_for_listing(expected[0])
            with pytest.raises(ManagerResourceOutcomeDeliveryError) as raised:
                await first_adapter.drain()
            assert (str(expected[1]), str(expected[2])) in raised.value.unresolved_owner_identities
            assert (str(expected[0]), str(expected[3])) in raised.value.unresolved_owner_identities
        finally:
            first_adapter.clear_recovery()
            await _close_admission(first_admission)

        # A fresh Manager has no process-local pending record. Re-enter through
        # its normal discovery UoW and locked TX-ALLOCATE recheck.
        restarted_adapter, restarted_admission = _new_adapter()
        try:
            assert await restarted_adapter.reconcile_pending_allocations() == frozenset()
            batch = await restarted_adapter.observe(
                restarted_adapter.submit_listing_discovery(
                    _manager_uow(manager), cursor=None, max_listings=64
                )
            )
            assert any(locator.listing_id == expected[0] for locator in batch.locators)

            restarted = await restarted_adapter.observe(
                restarted_adapter.submit_allocation_transaction(
                    _manager_uow(manager),
                    listing_id=expected[0],
                    signer=proof,
                )
            )
            assert restarted == Noop("NO_QUEUED_HEAD")

            # Durable readback uses the original operation identities from the
            # canonical allocation/Attempt/Outbox graph.
            reconciled = await restarted_adapter.observe(
                restarted_adapter.submit_allocation_reconciliation(
                    _manager_uow(manager), expected=expected
                )
            )
            assert reconciled == AllocationCommitted(
                expected[1], expected[2], expected[3], "RUNNING", "ACTIVE"
            )
            with r2_database.connect() as owner:
                graph = owner.execute(
                    text(
                        "SELECT "
                        "(SELECT count(*) FROM allocations WHERE job_id = :job_id), "
                        "(SELECT count(*) FROM execution_attempts WHERE job_id = :job_id), "
                        "(SELECT count(*) FROM execution_outbox WHERE attempt_id = :attempt_id "
                        "AND event_id = :event_id), "
                        "(SELECT allocated_gpu_count FROM gpu_listings WHERE id = :listing_id)"
                    ),
                    {
                        "job_id": expected[1],
                        "attempt_id": expected[2],
                        "event_id": expected[3],
                        "listing_id": expected[0],
                    },
                ).one()
            assert tuple(graph) == (1, 1, 1, 1)
        finally:
            await _close_admission(restarted_admission)

    asyncio.run(scenario())
    assert manager.pool.checkedout() == 0
