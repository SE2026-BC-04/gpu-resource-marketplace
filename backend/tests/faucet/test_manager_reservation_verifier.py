from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from threading import Event
from types import SimpleNamespace
from uuid import UUID

import pytest
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay import runtime
from gpu_marketplace.chain_relay.relay import Relay
from gpu_marketplace.chain_relay.transaction_validation import RelayManifestBinding, _ROLE_CONTRACT
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.faucet.finish import ClaimFinisher
from gpu_marketplace.faucet.finish_sweep import FinishSweeper, SweepConfig
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.composition import ManagerOwnedResources
from gpu_marketplace.manager.resource_admission import (
    ALL_MANAGER_RESOURCE_LANES,
    ManagerResourceAdmission,
    ManagerResourceBudget,
    ManagerResourceVector,
    Phase3ResourceLane,
)
from gpu_marketplace.repositories.chain_relay import PostgresRelayStore
from gpu_marketplace.repositories.faucet import (
    NotVerified,
    PostgresFaucetStore,
    ReservedClaim,
    ReservedPage,
    VerifiedReservation,
)
from gpu_marketplace.repositories.unit_of_work import (
    INDEXER_IDENTITY,
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    CommitUnknown,
    Committed,
    PostgresUnitOfWork,
)

RESOURCES = ManagerResourceVector(1, 1, 1)
DEPLOYMENT = DeploymentKey(31337, b"\x11" * 20, b"\x22" * 32)


def test_finish_store_capacity_refusal_is_deferred_before_uow() -> None:
    from gpu_marketplace.faucet.finish import FinishNotRun
    from gpu_marketplace.manager.bounded_executor import ExecutorCapacityError
    from gpu_marketplace.manager.composition import _ManagerOwnedFaucetFinishStore

    class RefusingOwner:
        def submit_phase3_db(self, *args, **kwargs):
            raise ExecutorCapacityError()

    async def scenario():
        store = _ManagerOwnedFaucetFinishStore(
            owner=RefusingOwner(), unit_of_work=None, deployment=DEPLOYMENT,
            rule=None, mint_amount=1, resource_vector=RESOURCES,
        )
        with pytest.raises(FinishNotRun):
            await store.read_claim_by_id_async(b"\x01" * 32)
        with pytest.raises(FinishNotRun):
            await ClaimFinisher(store).finish_async(b"\x01" * 32, 1)

    asyncio.run(scenario())
OBLIGATION_ID = UUID(int=401)
ACTION_ID = b"\x33" * 32
CLEAN_REPORT = UowCleanupReport(
    CleanupDisposition.CLEAN,
    frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
)
INVALIDATED_REPORT = UowCleanupReport(
    CleanupDisposition.INVALIDATED,
    frozenset(
        {
            CleanupEvidence.SESSION_CLOSED,
            CleanupEvidence.CHECKOUT_ENDED,
            CleanupEvidence.PHYSICAL_DISCARD,
        }
    ),
)
NO_OWNERSHIP_REPORT = UowCleanupReport(
    CleanupDisposition.NO_OWNERSHIP_ACQUIRED,
    frozenset({CleanupEvidence.NO_ACQUISITION}),
)
UNRESOLVED_REPORT = UowCleanupReport(
    CleanupDisposition.UNRESOLVED,
    frozenset(),
)


def _manager_unit() -> PostgresUnitOfWork:
    return PostgresUnitOfWork(
        lambda: None,
        identity=MANAGER_IDENTITY,
        lock_timeout_ms=1000,
        statement_timeout_ms=1000,
    )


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
    owner = ManagerOwnedResources(
        admission,
        on_outcome,
        1,
        1,
        phase2_readiness_operation=lambda _report_sink: None,
    )
    return owner, admission, executors


def _finish_sweep_inputs():
    return {
        "finish_sweep_config": SweepConfig(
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
        "finish_sweep_deployment": DeploymentKey(
            31337, b"\x44" * 20, b"\x55" * 32
        ),
        "finish_sweep_clock": SimpleNamespace(
            monotonic_ms=lambda: 0, unix_seconds=lambda: 1
        ),
        "finish_sweep_alarm": SimpleNamespace(claim_stuck=lambda *_: None, claim_unsettled=lambda *_: None),
        "on_finish_sweep_report": lambda _report: None,
        "on_finish_sweep_error": lambda: None,
    }


def _manifest_binding(deployment: DeploymentKey, lane: p.LaneKey) -> RelayManifestBinding:
    holders = {role: bytes((0x80 + index,)) * 20 for index, role in enumerate(p.SignerRole, start=1)}
    holders[p.SignerRole.FAUCET_MINTER] = lane.signer
    contracts = {
        "ComputeToken": deployment.contract,
        "GPURegistry": b"\x71" * 20,
        "JobEscrow": b"\x72" * 20,
        "ResultAnchor": b"\x73" * 20,
    }
    return RelayManifestBinding(
        deployment.chain_id,
        deployment.deployment_id,
        contracts,
        _ROLE_CONTRACT,
        holders,
        {role: p.LaneKey(deployment.chain_id, holder) for role, holder in holders.items()},
    )


def _patch_faucet_store_uows(monkeypatch, events, report_sinks, state, *, unknown_commit=False):
    read_number = 0
    unknown_pending = unknown_commit
    deployment = _finish_sweep_inputs()["finish_sweep_deployment"]

    def read_reserved_page(store, call_deployment, after, limit):
        assert call_deployment == deployment and after is None and limit == 1
        events.append("discovery")
        return store._read(
            lambda _transaction: ReservedPage(
                (ReservedClaim(ACTION_ID, 1, 1_800_000_100),), None
            )
        )

    def read_claim_by_id(store, claim_id):
        nonlocal read_number
        assert claim_id == ACTION_ID
        events.append("claim-read" if read_number == 0 else "readback")
        read_number += 1
        return store._read(lambda _transaction: state[0])

    def finish_claim(store, claim_id, version):
        assert claim_id == ACTION_ID and version == 1
        events.append("write")

        def update(_transaction):
            state[0] = replace(state[0], state=ClaimStatus.MINTED, version=2)
            return FinishResult.MINTED

        return store._write(update)

    monkeypatch.setattr(PostgresFaucetStore, "read_reserved_page", read_reserved_page)
    monkeypatch.setattr(PostgresFaucetStore, "read_claim_by_id", read_claim_by_id)
    monkeypatch.setattr(PostgresFaucetStore, "finish_claim", finish_claim)

    def read(work, *, report=None):
        assert report is not None
        report_sinks.append(report)
        value = work(SimpleNamespace())
        report(CLEAN_REPORT)
        return value

    def write(work, *, report=None):
        nonlocal unknown_pending
        assert report is not None
        report_sinks.append(report)
        value = work(SimpleNamespace())
        report(CLEAN_REPORT)
        if unknown_pending:
            unknown_pending = False
            return CommitUnknown(None, value)
        return Committed(value)

    return read, write


async def _shutdown(admission, executors) -> None:
    snapshot = await admission.drain()
    assert snapshot.worker_idle
    for executor in dict.fromkeys(executors.values()):
        await executor.shutdown()


def test_each_verification_is_a_fresh_manager_owned_report_bound_read() -> None:
    async def scenario() -> None:
        completions = []
        reports = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()
        row = SimpleNamespace(state="RESERVED")

        class Result:
            def first(self):
                return row

        class Transaction:
            def execute(self, _statement, _params):
                return Result()

        def read(work, *, report=None):
            assert report is not None
            reports.append(report)
            report(CLEAN_REPORT)
            return work(Transaction())

        unit.read = read
        verifier = owner.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        try:
            expected = VerifiedReservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
            assert (
                await verifier.verify_reservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
                == expected
            )
            assert (
                await verifier.verify_reservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
                == expected
            )
            await admission.wait_for_idle()
            assert await admission.wait_for_db_ownership_resolution()
            assert await admission.wait_for_outcome_delivery()
            assert await admission.wait_for_registry_settlement()

            assert len(reports) == 2 and reports[0] is not reports[1]
            assert len(completions) == 2
            assert all(
                item.operation.lane is Phase3ResourceLane.RELAYER
                for item in completions
            )
            assert all(
                item.operation.owner_identity
                == ("faucet-reservation", str(OBLIGATION_ID))
                for item in completions
            )
            assert admission.snapshot().used.database_connections == 0
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "report_case",
    [
        "invalidated",
        "no-ownership",
        "unresolved",
        "missing",
        "malformed",
        "duplicate",
        "conflicting",
    ],
)
def test_reservation_verification_requires_one_exact_clean_report(report_case) -> None:
    async def scenario() -> None:
        completions = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()
        calls = []
        row = SimpleNamespace(state="RESERVED")

        class Result:
            def first(self):
                return row

        class Transaction:
            def execute(self, _statement, _params):
                return Result()

        def read(work, *, report=None):
            calls.append("read")
            assert report is not None
            report_value = {
                "invalidated": INVALIDATED_REPORT,
                "no-ownership": NO_OWNERSHIP_REPORT,
                "unresolved": UNRESOLVED_REPORT,
                "duplicate": CLEAN_REPORT,
                "conflicting": CLEAN_REPORT,
                "malformed": object(),
            }.get(report_case)
            if report_case != "missing":
                report(report_value)
                if report_case in {"duplicate", "conflicting"}:
                    report(
                        INVALIDATED_REPORT
                        if report_case == "conflicting"
                        else report_value
                    )
            return work(Transaction())

        unit.read = read
        verifier = owner.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        try:
            with pytest.raises(runtime.RelayManagerUowUnresolved):
                await verifier.verify_reservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
            assert calls == ["read"]
            assert len(completions) == 1
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("unknown_commit", "expected_events"),
    [
        (False, ["discovery", "claim-read", "write"]),
        (True, ["discovery", "claim-read", "write", "readback"]),
    ],
    ids=["ordinary-write", "unknown-commit-readback"],
)
def test_finish_sweeper_admits_each_discovery_read_write_and_readback_separately(
    monkeypatch, unknown_commit, expected_events
) -> None:
    async def scenario() -> None:
        completions = []
        reports = []
        events = []
        state = [
            ClaimState(
                ACTION_ID,
                b"\x44" * 32,
                ClaimStatus.RESERVED,
                1,
                UUID(int=402),
                b"\x55" * 20,
                1,
                1_800_000_100,
            )
        ]
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()
        unit.read, unit.write = _patch_faucet_store_uows(
            monkeypatch,
            events,
            reports,
            state,
            unknown_commit=unknown_commit,
        )
        inputs = _finish_sweep_inputs()
        finish_store = owner.create_postgres_faucet_finish_store(
            unit_of_work=unit,
            deployment=inputs["finish_sweep_deployment"],
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        sweeper = FinishSweeper(
            config=inputs["finish_sweep_config"],
            deployment=inputs["finish_sweep_deployment"],
            discovery=finish_store,
            finisher=ClaimFinisher(finish_store),
            clock=inputs["finish_sweep_clock"],
            alarm=inputs["finish_sweep_alarm"],
        )
        try:
            report = await sweeper.run_cycle_async()
            assert report.minted == 1
            assert events == expected_events
            await admission.wait_for_idle()
            await admission.wait_for_db_ownership_resolution()
            await admission.wait_for_outcome_delivery()
            await admission.wait_for_registry_settlement()
            assert len(reports) == len(expected_events)
            assert len({id(item) for item in reports}) == len(expected_events)
            assert len(completions) == len(expected_events)
            assert len({item.operation.operation_id for item in completions}) == len(expected_events)
            assert all(
                item.operation.lane is Phase3ResourceLane.RELAYER
                for item in completions
            )
            assert all(
                item.operation.owner_identity[0] == "faucet-finish-uow"
                for item in completions
            )
            assert admission.snapshot().used.database_connections == 0
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_cancellation_during_finish_read_drains_without_starting_write(monkeypatch) -> None:
    async def scenario() -> None:
        entered = Event()
        release = Event()
        completions = []
        reports = []
        events = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()
        inputs = _finish_sweep_inputs()

        def read_claim_by_id(store, claim_id):
            events.append("claim-read")
            return store._read(lambda _transaction: None)

        def blocked_read(work, *, report=None):
            assert report is not None
            reports.append(report)
            entered.set()
            assert release.wait(timeout=5)
            value = work(SimpleNamespace())
            report(CLEAN_REPORT)
            return value

        monkeypatch.setattr(PostgresFaucetStore, "read_claim_by_id", read_claim_by_id)
        unit.read = blocked_read
        finish_store = owner.create_postgres_faucet_finish_store(
            unit_of_work=unit,
            deployment=inputs["finish_sweep_deployment"],
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        call = asyncio.create_task(finish_store.read_claim_by_id_async(ACTION_ID))
        try:
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            assert completions == []
            release.set()
            await admission.drain()
            assert admission.snapshot().worker_idle
            assert events == ["claim-read"]
            assert len(reports) == len(completions) == 1
            assert completions[0].operation.lane is Phase3ResourceLane.RELAYER
        finally:
            release.set()
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_postgres_relayer_factory_runs_async_finish_tail_after_relay(monkeypatch) -> None:
    async def scenario() -> None:
        completions = []
        reports = []
        events = []
        state = [
            ClaimState(
                ACTION_ID,
                b"\x44" * 32,
                ClaimStatus.RESERVED,
                1,
                UUID(int=403),
                b"\x55" * 20,
                1,
                1_800_000_100,
            )
        ]
        owner, admission, executors = _owned_resources(completions.append)
        manager_unit = _manager_unit()
        manager_unit.read, manager_unit.write = _patch_faucet_store_uows(
            monkeypatch, events, reports, state
        )
        relay_unit = PostgresUnitOfWork(
            lambda: None,
            identity=RELAY_IDENTITY,
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
        )
        inputs = _finish_sweep_inputs()
        # A contract address and its authorized minter are distinct identities.
        lane = p.LaneKey(31337, b"\x66" * 20)
        binding = _manifest_binding(inputs["finish_sweep_deployment"], lane)
        relay = Relay(
            PostgresRelayStore(relay_unit, signed_bytes_match=lambda *_: True),
            lane,
            p.SignerRole.FAUCET_MINTER,
            "trial-relay",
            timedelta(seconds=1),
            lambda *_: b"signed",
            lambda raw: raw,
            validation_context=lambda *_: None,
            manifest_binding=binding,
        )
        relay_calls = []
        sweep_reports = []

        async def resume(**_kwargs):
            relay_calls.append("resume")
            return "SUBMITTED"

        monkeypatch.setattr(runtime, "run_manager_verified_relay_cycle", resume)
        monkeypatch.setattr(
            runtime,
            "create_relay_group_runner",
            lambda **kwargs: kwargs["resume_cycle"],
        )
        inputs["on_finish_sweep_report"] = sweep_reports.append
        inputs["on_finish_sweep_error"] = lambda: pytest.fail(
            "the clean per-UoW finish should produce a report"
        )
        try:
            runner = owner.create_postgres_faucet_relayer_runner(
                relay=relay,
                manifest_binding=binding,
                manager_unit_of_work=manager_unit,
                rule=lambda *_: None,
                mint_amount=1,
                resource_vector=RESOURCES,
                selection_limit=1,
                observe=lambda _item: None,
                **inputs,
                max_attempts_per_cycle=1,
                wait_before_retry=lambda _stop: asyncio.sleep(0, result=False),
                wait_after_cycle=lambda _stop: asyncio.sleep(0, result=False),
            )
            assert await runner() == "SUBMITTED"
            assert relay_calls == ["resume"]
            assert events == ["discovery", "claim-read", "write"]
            assert len(sweep_reports) == 1 and sweep_reports[0].minted == 1
            await admission.wait_for_idle()
            await admission.wait_for_db_ownership_resolution()
            assert len(completions) == 3
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_invalid_exact_key_is_rejected_before_manager_admission() -> None:
    async def scenario() -> None:
        completions = []
        reads = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()
        unit.read = lambda *_args, **_kwargs: reads.append(True)
        verifier = owner.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        try:
            with pytest.raises(ValueError, match="exactly 32 bytes"):
                await verifier.verify_reservation(OBLIGATION_ID, b"short", DEPLOYMENT)
            assert completions == []
            assert reads == []
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_manager_identity_is_required_for_verifier_composition() -> None:
    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        wrong_identity = PostgresUnitOfWork(
            lambda: None,
            identity=INDEXER_IDENTITY,
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
        )
        try:
            with pytest.raises(ValueError, match="gpm_manager_app"):
                owner.create_postgres_faucet_reservation_verifier(
                    unit_of_work=wrong_identity,
                    rule=lambda *_: None,
                    mint_amount=1,
                    resource_vector=RESOURCES,
                )
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_relayer_factory_requires_the_restricted_relay_store_identity() -> None:
    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        manager_unit = _manager_unit()
        relay_unit = PostgresUnitOfWork(
            lambda: None,
            identity=RELAY_IDENTITY,
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
        )
        lane = p.LaneKey(31337, b"\x44" * 20)
        deployment = _finish_sweep_inputs()["finish_sweep_deployment"]
        binding = _manifest_binding(deployment, lane)
        relay = Relay(
            PostgresRelayStore(relay_unit, signed_bytes_match=lambda *_: True),
            lane,
            p.SignerRole.FAUCET_MINTER,
            "trial-relay",
            timedelta(seconds=1),
            lambda *_: b"signed",
            lambda raw: raw,
            validation_context=lambda *_: None,
            manifest_binding=binding,
        )

        async def wait(_stop_event: asyncio.Event) -> bool:
            return False

        try:
            runner = owner.create_postgres_faucet_relayer_runner(
                relay=relay,
                manifest_binding=binding,
                manager_unit_of_work=manager_unit,
                rule=lambda *_: None,
                mint_amount=1,
                resource_vector=RESOURCES,
                selection_limit=1,
                observe=lambda _item: None,
                **_finish_sweep_inputs(),
                max_attempts_per_cycle=1,
                wait_before_retry=wait,
                wait_after_cycle=wait,
            )
            assert callable(runner)

            wrong_relay_unit = _manager_unit()
            wrong_relay = Relay(
                PostgresRelayStore(
                    wrong_relay_unit, signed_bytes_match=lambda *_: True
                ),
                lane,
                p.SignerRole.FAUCET_MINTER,
                "trial-relay",
                timedelta(seconds=1),
                lambda *_: b"signed",
                lambda raw: raw,
                validation_context=lambda *_: None,
                manifest_binding=binding,
            )
            with pytest.raises(ValueError, match="gpm_relay_app"):
                owner.create_postgres_faucet_relayer_runner(
                    relay=wrong_relay,
                    manifest_binding=binding,
                    manager_unit_of_work=manager_unit,
                    rule=lambda *_: None,
                    mint_amount=1,
                    resource_vector=RESOURCES,
                    selection_limit=1,
                    observe=lambda _item: None,
                    **_finish_sweep_inputs(),
                    max_attempts_per_cycle=1,
                    wait_before_retry=wait,
                    wait_after_cycle=wait,
                )
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "report_case",
    [
        "invalidated",
        "no-ownership",
        "unresolved",
        "missing",
        "malformed",
        "duplicate",
        "conflicting",
    ],
)
def test_non_clean_finish_uow_report_is_fatal_to_composed_relay_runner(
    monkeypatch, report_case
) -> None:
    async def scenario() -> None:
        completions = []
        owner, admission, executors = _owned_resources(completions.append)
        manager_unit = _manager_unit()
        uow_calls = []

        def read(work, *, report=None):
            uow_calls.append("read")
            assert report is not None
            report_value = {
                "invalidated": INVALIDATED_REPORT,
                "no-ownership": NO_OWNERSHIP_REPORT,
                "unresolved": UNRESOLVED_REPORT,
                "duplicate": CLEAN_REPORT,
                "conflicting": CLEAN_REPORT,
                "malformed": object(),
            }.get(report_case)
            if report_case != "missing":
                report(report_value)
                if report_case in {"duplicate", "conflicting"}:
                    report(
                        INVALIDATED_REPORT
                        if report_case == "conflicting"
                        else report_value
                    )
            return work(SimpleNamespace())

        manager_unit.read = read
        relay_unit = PostgresUnitOfWork(
            lambda: None,
            identity=RELAY_IDENTITY,
            lock_timeout_ms=1000,
            statement_timeout_ms=1000,
        )
        inputs = _finish_sweep_inputs()
        lane = p.LaneKey(31337, b"\x66" * 20)
        binding = _manifest_binding(inputs["finish_sweep_deployment"], lane)
        relay = Relay(
            PostgresRelayStore(relay_unit, signed_bytes_match=lambda *_: True),
            lane,
            p.SignerRole.FAUCET_MINTER,
            "trial-relay",
            timedelta(seconds=1),
            lambda *_: b"signed",
            lambda raw: raw,
            validation_context=lambda *_: None,
            manifest_binding=binding,
        )
        calls = []

        async def resume(**_kwargs):
            calls.append("resume")
            return "SUBMITTED"

        def discovery(store, deployment, after, limit):
            assert deployment == inputs["finish_sweep_deployment"]
            assert after is None and limit == 1
            calls.append("discovery")
            return store._read(
                lambda _transaction: ReservedPage(
                    (ReservedClaim(ACTION_ID, 1, 1_800_000_100),), None
                )
            )

        monkeypatch.setattr(runtime, "run_manager_verified_relay_cycle", resume)
        monkeypatch.setattr(
            runtime,
            "create_relay_group_runner",
            lambda **kwargs: kwargs["resume_cycle"],
        )
        monkeypatch.setattr(PostgresFaucetStore, "read_reserved_page", discovery)
        inputs["on_finish_sweep_error"] = lambda: calls.append("error-callback")
        try:
            runner = owner.create_postgres_faucet_relayer_runner(
                relay=relay,
                manifest_binding=binding,
                manager_unit_of_work=manager_unit,
                rule=lambda *_: None,
                mint_amount=1,
                resource_vector=RESOURCES,
                selection_limit=1,
                observe=lambda _item: None,
                **inputs,
                max_attempts_per_cycle=1,
                wait_before_retry=lambda _stop: asyncio.sleep(0, result=False),
                wait_after_cycle=lambda _stop: asyncio.sleep(0, result=False),
            )
            with pytest.raises(runtime.RelayFinishTailUnresolved):
                await runner()
            assert calls == ["resume", "discovery"]
            assert uow_calls == ["read"]
            assert len(completions) == 1
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_unavailable_read_is_not_a_verified_reservation() -> None:
    async def scenario() -> None:
        owner, admission, executors = _owned_resources(lambda _completion: None)
        unit = _manager_unit()

        def fail_read(_work, *, report=None):
            assert report is not None
            report(CLEAN_REPORT)
            raise RuntimeError("redacted database failure")

        unit.read = fail_read
        verifier = owner.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        try:
            assert (
                await verifier.verify_reservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
                is NotVerified.UNAVAILABLE
            )
            await admission.wait_for_idle()
        finally:
            await _shutdown(admission, executors)

    asyncio.run(scenario())


def test_cancelled_wait_leaves_accepted_manager_read_owned_until_drain() -> None:
    async def scenario() -> None:
        entered = Event()
        release = Event()
        completions = []
        owner, admission, executors = _owned_resources(completions.append)
        unit = _manager_unit()

        def blocked_read(_work, *, report=None):
            assert report is not None
            entered.set()
            assert release.wait(timeout=5)
            report(CLEAN_REPORT)
            return NotVerified.UNAVAILABLE

        unit.read = blocked_read
        verifier = owner.create_postgres_faucet_reservation_verifier(
            unit_of_work=unit,
            rule=lambda *_: None,
            mint_amount=1,
            resource_vector=RESOURCES,
        )
        call = asyncio.create_task(
            verifier.verify_reservation(OBLIGATION_ID, ACTION_ID, DEPLOYMENT)
        )
        try:
            for _ in range(100):
                if entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert entered.is_set()
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            assert not completions
            release.set()
            await admission.drain()
            assert admission.snapshot().worker_idle
            assert len(completions) == 1
            assert completions[0].operation.lane is Phase3ResourceLane.RELAYER
        finally:
            release.set()
            await _shutdown(admission, executors)

    asyncio.run(scenario())
