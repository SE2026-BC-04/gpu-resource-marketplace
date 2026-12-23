"""Native role proof for the Manager threaded bridge; disposable DB fixture only."""

# ruff: noqa: F811 - pytest fixtures are imported and named as test parameters.

from __future__ import annotations

import asyncio

import pytest
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.faucet.finish import (
    FinishReadbackDisposition,
    FinishReconciliationResolution,
)
from gpu_marketplace.faucet.finish_sweep import StopReason, SweepConfig
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import ManagerResourceVector
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    CommitUnknown,
    PostgresUnitOfWork,
)
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker
from test_chain_relay_postgres import engines, make_relay  # noqa: F401 - native fixtures
from test_faucet_service_store_native_postgres import close as close_claim_action
from test_faucet_service_store_native_postgres import (  # noqa: F401 - native fixtures
    database,
    logins,
    relay,
    reserved,
    state_of,
)
from test_faucet_store_postgres import LIMITS, MANAGER_LOGIN, make_store, store  # noqa: F401 - native fixtures
from test_manager_phase3_chain_index_resource_adapter import _owned_resources, _shutdown
from test_rollout_readiness_postgres import owner  # noqa: F401 - native fixture

_RESOURCES = ManagerResourceVector(1, 1, 1)


class _Clock:
    def __init__(self) -> None:
        self.value = 0

    def monotonic_ms(self) -> int:
        self.value += 1
        return self.value

    def unix_seconds(self) -> int:
        return 1_800_000_000


class _Alarm:
    def claim_stuck(self, claim_prefix: bytes, attempts: int) -> None:
        raise AssertionError("a terminal native claim must not reach the stuck alarm")


def _sweep_config() -> SweepConfig:
    return SweepConfig(
        max_asks_per_cycle=2,
        cycle_budget_ms=100,
        page_size=2,
        max_pages_per_cycle=2,
        max_tracked=2,
        max_consecutive_failures=2,
        fast_attempts=1,
        fast_base_delay_ms=10,
        fast_max_delay_ms=10,
        fast_factor=2,
        slow_attempts=1,
        slow_period_ms=10,
        stuck_period_ms=20,
        jitter_permille=0,
        close_margin_s=10,
    )


def test_faucet_sweeper_factory_rejects_relay_identity_before_admission(monkeypatch) -> None:
    owner = object.__new__(ManagerOwnedResources)
    unit = PostgresUnitOfWork(sessionmaker(), identity=RELAY_IDENTITY, lock_timeout_ms=1_000, statement_timeout_ms=1_000)

    def admission_must_not_start(*args, **kwargs):
        raise AssertionError("factory must reject the Relay database identity before Manager admission")

    monkeypatch.setattr(ManagerOwnedResources, "create_threaded_unit_of_work", admission_must_not_start)

    with pytest.raises(ValueError, match="gpm_manager_app database identity"):
        owner.create_postgres_faucet_finish_sweeper(
            unit_of_work=unit,
            resource_vector=_RESOURCES,
            owner_identity=("native-test", "wrong-relay-login"),
            config=None,
            deployment=None,
            clock=None,
            alarm=None,
            rule=None,
            mint_amount=1,
            operation_key=("native-test", "wrong-relay-login"),
        )


def test_native_relay_login_runs_through_relayer_admission_only(test_database, database, engines) -> None:
    engine = engines["relay"]
    target = make_url(test_database.url)
    relay_url = make_url(engine.url)
    if (
        relay_url.username != RELAY_IDENTITY.login
        or (relay_url.host, relay_url.port, relay_url.database) != (target.host, target.port, target.database)
    ):
        pytest.fail("native Relay credential must target the vetted disposable cluster and database")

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

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("unknown_commit", "hide_readback"),
    [(False, False), (True, False), (True, True)],
    ids=["settled", "commit-answer-lost", "unknown-missing-readback"],
)
def test_native_finish_sweep_uses_manager_faucet_grants_and_one_readback(
    database,
    logins,
    relay,
    store,
    unknown_commit: bool,
    hide_readback: bool,
) -> None:
    made = reserved(store, database)
    close_claim_action(relay, database, made, "SUCCEEDED")
    engine = logins.engine(MANAGER_LOGIN)
    unit = PostgresUnitOfWork(
        sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=10_000, statement_timeout_ms=15_000
    )
    read_calls = 0
    write_calls = 0
    read_sessions: list[tuple[str, str]] = []
    write_sessions: list[tuple[str, str]] = []
    read_failures: list[tuple[str, str | None]] = []
    original_read = unit.read
    original_write = unit.write

    def counted_read(work, *, report=None, budget_ms=None):
        nonlocal read_calls
        read_calls += 1

        def observed(tx):
            read_sessions.append(
                tuple(tx.execute(text("SELECT current_user, current_setting('transaction_isolation')")).one())
            )
            result = work(tx)
            if hide_readback and read_calls == 3:
                return None
            return result

        try:
            return original_read(observed, report=report)
        except Exception as error:
            read_failures.append((type(error).__name__, getattr(error, "sqlstate", None)))
            raise

    def counted_write(work, *, report=None, budget_ms=None):
        nonlocal write_calls
        write_calls += 1

        def observed(tx):
            write_sessions.append(
                tuple(tx.execute(text("SELECT current_user, current_setting('transaction_isolation')")).one())
            )
            return work(tx)

        result = original_write(observed, report=report)
        if unknown_commit:
            return CommitUnknown(None, result.value)
        return result

    unit.read = counted_read
    unit.write = counted_write

    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        try:
            _sweeper, run_cycle = owner.create_postgres_faucet_finish_sweeper(
                unit_of_work=unit,
                resource_vector=_RESOURCES,
                owner_identity=("native-faucet-test", "manager-finish"),
                config=_sweep_config(),
                deployment=made.action.deployment,
                clock=_Clock(),
                alarm=_Alarm(),
                rule=decide,
                mint_amount=LIMITS.amount,
                operation_key=("native-faucet-test", "manager-finish", unknown_commit, hide_readback),
            )
            report = await run_cycle()

            if hide_readback:
                assert report.stop is StopReason.OWNER_UNRESOLVED
                assert report.minted == 0 and report.failed == 1 and report.unknown == 1
                assert report.reconciliations == ()
                assert len(report.unknown_outcomes) == 1
                unresolved = report.unknown_outcomes[0]
                assert unresolved.outcome == "UNRESOLVED"
                assert unresolved.readback is FinishReadbackDisposition.UNRESOLVED
                assert unresolved.readback_outcome == "claim_missing"
                assert unresolved.readback_operation_id is not None
            else:
                assert report.stop is StopReason.COMPLETED, read_failures
                assert report.minted == 1 and report.failed == 0 and report.unknown == 0
            assert state_of(database, made.action.action_id) == ("MINTED", 2)
            if unknown_commit and not hide_readback:
                assert len(report.reconciliations) == 1
                reconciliation = report.reconciliations[0]
                assert reconciliation.resolution is FinishReconciliationResolution.COMMITTED
                assert reconciliation.readback_disposition is FinishReadbackDisposition.AUTHORITATIVE
                assert reconciliation.result.value == "MINTED"
                assert reconciliation.close_outcome_type == "CommitUnknown"
                assert reconciliation.close_operation_id != reconciliation.readback_operation_id
            else:
                assert report.reconciliations == ()
            assert write_calls == 1  # no mutation retry after the commit answer is lost
            assert read_calls == (3 if unknown_commit else 2)  # discovery + initial claim read + one readback
            assert read_sessions == [(MANAGER_LOGIN, "read committed")] * read_calls
            assert write_sessions == [(MANAGER_LOGIN, "read committed")]
            assert admission.snapshot().db_ownership_complete
            assert admission.snapshot().completed_operations == read_calls + write_calls
        finally:
            await _shutdown(admission, executors)

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()


def test_native_relay_login_is_denied_faucet_claim_access_by_shipped_grants(database, engines) -> None:
    relay_engine = engines["relay"]
    with relay_engine.connect() as connection:
        assert connection.execute(text("SELECT current_user")).scalar_one() == RELAY_IDENTITY.login
        assert connection.execute(
            text("SELECT has_table_privilege(current_user, 'public.faucet_claims', 'SELECT')")
        ).scalar_one() is False
        with pytest.raises(DBAPIError, match="permission denied for table faucet_claims"):
            connection.execute(text("SELECT id FROM public.faucet_claims LIMIT 0"))
