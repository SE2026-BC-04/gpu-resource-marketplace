"""Native role proof for the Manager threaded bridge; disposable DB fixture only."""

# ruff: noqa: F811 - pytest fixtures are imported and named as test parameters.

from __future__ import annotations

import asyncio

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.faucet.finish import (
    FinishCallDisposition,
    FinishReadbackDisposition,
    FinishReconciliationResolution,
)
from gpu_marketplace.faucet.finish_sweep import StopReason, SweepConfig
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceCapacityError,
    ManagerResourceRejectionReason,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.manager.supervisor import Phase3ManagerGroup
from gpu_marketplace.repositories.unit_of_work import (
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    CommitUnknown,
    PostgresUnitOfWork,
)
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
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
    def claim_unsettled(self, claim_prefix: bytes, reason: str) -> None:
        self.__dict__.setdefault("unsettled", []).append((claim_prefix, reason))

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
            on_report=lambda _report: None,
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
                on_report=lambda _report: None,
            )
            report = await run_cycle()

            if hide_readback:
                assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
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


def test_native_finish_sweep_reconciles_invalidated_commit_with_one_fresh_readback(
    database,
    logins,
    relay,
    store,
) -> None:
    """A committed finish with a discarded Manager checkout is reconciled once."""
    made = reserved(store, database)
    close_claim_action(relay, database, made, "SUCCEEDED")
    engine = logins.engine(MANAGER_LOGIN)
    invalidated_driver_checks: list[bool] = []

    class InvalidateAfterCommitSession(Session):
        def commit(self) -> None:
            # Keep the exact checkout alive through SQLAlchemy's after_commit hook.
            self.info["native_finish_connection"] = self.connection()
            super().commit()

    @event.listens_for(InvalidateAfterCommitSession, "after_commit")
    def invalidate_only_this_checkout(session: Session) -> None:
        connection = session.info.pop("native_finish_connection", None)
        if connection is None:
            return
        connection.invalidate()
        invalidated_driver_checks.append(connection.invalidated)
        # The database COMMIT has completed. The caller must retain UNKNOWN until
        # the attached cleanup report proves physical discard and a fresh read settles.
        raise RuntimeError("native disposable finish commit answer lost after COMMIT")

    unit = PostgresUnitOfWork(
        sessionmaker(engine, class_=InvalidateAfterCommitSession),
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=10_000,
        statement_timeout_ms=15_000,
    )
    read_calls = 0
    write_calls = 0
    read_sessions: list[tuple[str, str]] = []
    write_sessions: list[tuple[str, str]] = []
    original_read = unit.read
    original_write = unit.write

    def counted_read(work, *, report=None, budget_ms=None):
        nonlocal read_calls
        read_calls += 1

        def observed(tx):
            read_sessions.append(
                tuple(tx.execute(text("SELECT current_user, current_setting('transaction_isolation')")).one())
            )
            return work(tx)

        return original_read(observed, report=report)

    def counted_write(work, *, report=None, budget_ms=None):
        nonlocal write_calls
        write_calls += 1

        def observed(tx):
            write_sessions.append(
                tuple(tx.execute(text("SELECT current_user, current_setting('transaction_isolation')")).one())
            )
            return work(tx)

        return original_write(observed, report=report)

    unit.read = counted_read
    unit.write = counted_write

    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        submitted_groups: list[Phase3ManagerGroup] = []
        submitted_owner_ids: list[tuple[str, str] | str | None] = []
        original_submit = owner.submit_phase3_db

        def record_submit(
            group,
            resources,
            operation,
            /,
            *args,
            owner_identity=None,
            on_observed=None,
        ):
            submitted_groups.append(group)
            submitted_owner_ids.append(owner_identity)
            return original_submit(
                group,
                resources,
                operation,
                *args,
                owner_identity=owner_identity,
                on_observed=on_observed,
            )

        owner.submit_phase3_db = record_submit
        try:
            _sweeper, run_cycle = owner.create_postgres_faucet_finish_sweeper(
                unit_of_work=unit,
                resource_vector=_RESOURCES,
                owner_identity=("native-faucet-test", "invalidated-finish"),
                config=_sweep_config(),
                deployment=made.action.deployment,
                clock=_Clock(),
                alarm=_Alarm(),
                rule=decide,
                mint_amount=LIMITS.amount,
                operation_key=("native-faucet-test", "invalidated-finish"),
                on_report=lambda _report: None,
            )
            report = await run_cycle()

            assert report.stop is StopReason.COMPLETED
            assert report.minted == 1 and report.failed == 0 and report.unknown == 0
            assert len(report.reconciliations) == 1
            reconciliation = report.reconciliations[0]
            assert reconciliation.claim_id == made.action.action_id
            assert reconciliation.resolution is FinishReconciliationResolution.COMMITTED
            assert reconciliation.close_disposition is FinishCallDisposition.SETTLED
            assert reconciliation.close_outcome_type == "CommitUnknown"
            assert reconciliation.close_cleanup is CleanupDisposition.INVALIDATED
            assert CleanupEvidence.PHYSICAL_DISCARD in reconciliation.close_cleanup_evidence
            assert reconciliation.readback_disposition is FinishReadbackDisposition.AUTHORITATIVE
            assert reconciliation.readback_cleanup is CleanupDisposition.CLEAN
            assert reconciliation.result.value == "MINTED"
            assert reconciliation.close_operation_id != reconciliation.readback_operation_id

            # The stored row is a disposable test oracle; the Manager report above
            # is the authority for reconciliation and its typed evidence.
            assert state_of(database, made.action.action_id) == ("MINTED", 2)
            assert invalidated_driver_checks == [True]
            assert write_calls == 1  # no retry after the one durable finish write
            assert read_calls == 3  # discovery, claim read, one new admitted readback
            assert read_sessions == [(MANAGER_LOGIN, "read committed")] * read_calls
            assert write_sessions == [(MANAGER_LOGIN, "read committed")]
            assert submitted_groups == [Phase3ManagerGroup.RELAYER] * (read_calls + write_calls)
            assert submitted_owner_ids == [
                ("native-faucet-test", "invalidated-finish")
            ] * (read_calls + write_calls)
            assert admission.snapshot().db_ownership_complete
            assert admission.snapshot().completed_operations == read_calls + write_calls
        finally:
            await _shutdown(admission, executors)

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("readback_failure", "expected_disposition"),
    [
        ("refused", FinishReadbackDisposition.REFUSED),
        ("failed", FinishReadbackDisposition.FAILED),
    ],
    ids=["manager-admission-refused", "accepted-readback-failed"],
)
def test_native_non_authoritative_readback_stops_before_next_reserved_claim(
    database,
    logins,
    relay,
    store,
    readback_failure: str,
    expected_disposition: FinishReadbackDisposition,
) -> None:
    made = sorted(
        (reserved(store, database), reserved(store, database)),
        key=lambda claim: claim.action.action_id,
    )
    # The first claim is eligible to finish; the second remains RESERVED with
    # its action pending, so the shared deployment block proof is indexed once.
    close_claim_action(relay, database, made[0], "SUCCEEDED")
    engine = logins.engine(MANAGER_LOGIN)
    unit = PostgresUnitOfWork(
        sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=10_000, statement_timeout_ms=15_000
    )
    read_calls = 0
    write_calls = 0
    read_sessions: list[tuple[str, str]] = []
    write_sessions: list[tuple[str, str]] = []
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
            if read_calls == 3 and readback_failure == "failed":
                raise RuntimeError("injected readback failure after accepted read")
            return result

        return original_read(observed, report=report)

    def counted_write(work, *, report=None, budget_ms=None):
        nonlocal write_calls
        write_calls += 1

        def observed(tx):
            write_sessions.append(
                tuple(tx.execute(text("SELECT current_user, current_setting('transaction_isolation')")).one())
            )
            return work(tx)

        result = original_write(observed, report=report)
        return CommitUnknown(None, result.value)

    unit.read = counted_read
    unit.write = counted_write

    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        submit_calls = 0
        original_submit = owner.submit_phase3_db

        def refused_readback_admission(group, resources, operation, /, *args, owner_identity=None, on_observed=None):
            nonlocal submit_calls
            submit_calls += 1
            if readback_failure == "refused" and submit_calls == 4:
                raise ManagerResourceCapacityError(
                    Phase3ResourceLane.RELAYER,
                    ManagerResourceRejectionReason.LANE_SHARE_EXHAUSTED,
                    ("database_connections",),
                )
            return original_submit(
                group,
                resources,
                operation,
                *args,
                owner_identity=owner_identity,
                on_observed=on_observed,
            )

        owner.submit_phase3_db = refused_readback_admission
        try:
            _sweeper, run_cycle = owner.create_postgres_faucet_finish_sweeper(
                unit_of_work=unit,
                resource_vector=_RESOURCES,
                owner_identity=("native-faucet-test", "readback-barrier"),
                config=_sweep_config(),
                deployment=made[0].action.deployment,
                clock=_Clock(),
                alarm=_Alarm(),
                rule=decide,
                mint_amount=LIMITS.amount,
                operation_key=("native-faucet-test", "readback-barrier", readback_failure),
                on_report=lambda _report: None,
            )
            report = await run_cycle()

            assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
            assert report.asked == 1 and report.failed == 1 and report.unknown == 1
            assert len(report.unknown_outcomes) == 1
            evidence = report.unknown_outcomes[0]
            assert evidence.claim_id == made[0].action.action_id
            assert evidence.readback is expected_disposition
            assert evidence.outcome == "COMMIT_UNKNOWN"
            assert evidence.close_disposition is FinishCallDisposition.SETTLED
            assert evidence.close_operation_id is not None and evidence.readback_operation_id is not None
            if readback_failure == "refused":
                assert evidence.readback_cleanup is None
                assert evidence.readback_outcome == "ManagerUnitOfWorkNotRun"
                assert len(read_sessions) == 2 and read_calls == 2
                accepted_operations = 3  # discovery, initial claim read, unknown close
            else:
                assert evidence.readback_cleanup is CleanupDisposition.CLEAN
                assert evidence.readback_outcome == "RuntimeError"
                assert len(read_sessions) == 3 and read_calls == 3
                accepted_operations = 4

            states = [state_of(database, claim.action.action_id) for claim in made]
            assert states.count(("MINTED", 2)) == 1
            assert states.count(("RESERVED", 1)) == 1
            assert write_calls == 1  # no mutation retry and no admission for the second claim
            assert submit_calls == 4
            assert all(session == (MANAGER_LOGIN, "read committed") for session in read_sessions)
            assert write_sessions == [(MANAGER_LOGIN, "read committed")]
            assert admission.snapshot().db_ownership_complete
            assert admission.snapshot().completed_operations == accepted_operations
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
