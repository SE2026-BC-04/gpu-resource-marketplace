from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from gpu_marketplace.chain_accounts.ports import ClaimState, ClaimStatus, FinishResult
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.faucet import finish as finish_module
from gpu_marketplace.faucet.discovery import ReservedClaimPage, ReservedClaimRef
from gpu_marketplace.faucet.finish import (
    ClaimFinisher,
    FinishAttemptReport,
    FinishCallDisposition,
    FinishDbCallEvidence,
    FinishReadbackDisposition,
    FinishReconciliationEvidence,
    FinishReconciliationResolution,
    UnknownFinishEvidence,
    UnknownFinishOutcome,
)
from gpu_marketplace.faucet.finish_sweep import FinishSweeper, StopReason, SweepConfig
from gpu_marketplace.manager.composition import _ManagerObservedFaucetUnitOfWork, create_relay_finish_tail_cycle

CLAIM_ID = b"\xc1" * 32
DEPLOYMENT = DeploymentKey(31337, b"\x10" * 20, b"\x20" * 32)


def _clean_report(disposition: CleanupDisposition = CleanupDisposition.CLEAN) -> UowCleanupReport:
    evidence = {
        CleanupDisposition.CLEAN: frozenset(
            {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
        ),
        CleanupDisposition.INVALIDATED: frozenset(
            {
                CleanupEvidence.SESSION_CLOSED,
                CleanupEvidence.CHECKOUT_ENDED,
                CleanupEvidence.PHYSICAL_DISCARD,
            }
        ),
    }
    return UowCleanupReport(disposition, evidence[disposition])


@pytest.mark.parametrize("second_report", [None, UowCleanupReport(
    CleanupDisposition.NO_OWNERSHIP_ACQUIRED, frozenset({CleanupEvidence.NO_ACQUISITION})
)])
def test_observed_uow_does_not_reuse_previous_cleanup_after_missing_report(second_report) -> None:
    class Unit:
        def __init__(self):
            self.calls = 0

        def read(self, work, *, report):
            self.calls += 1
            if self.calls == 1:
                report(_clean_report())
            elif second_report is not None:
                report(second_report)
            return "done"

    unit = _ManagerObservedFaucetUnitOfWork(Unit())
    assert unit.read(lambda _: None) == "done"
    assert unit.last_call().disposition is FinishCallDisposition.SETTLED
    with pytest.raises(ValueError, match="cleanup evidence"):
        unit.read(lambda _: None)
    assert unit.last_call() is None


def test_observed_store_does_not_reuse_evidence_if_provider_refuses_before_uow() -> None:
    from gpu_marketplace.manager.composition import _ManagerObservedFaucetStore

    class Unit:
        def read(self, work, *, report):
            report(_clean_report())
            return "ok"

    observed = _ManagerObservedFaucetUnitOfWork(Unit())

    class Store:
        def read_claim_by_id(self, claim_id):
            if claim_id == b"bad":
                raise ValueError("invalid input")
            return observed.read(lambda _: None)

    store = _ManagerObservedFaucetStore(Store(), observed)
    assert store.read_claim_by_id(b"good") == "ok"
    assert store.last_uow_call() is not None
    with pytest.raises(ValueError):
        store.read_claim_by_id(b"bad")
    assert store.last_uow_call() is None


def test_observed_uow_preserves_sanitized_capacity_refusal() -> None:
    from gpu_marketplace.manager.threaded_unit_of_work import ManagerUnitOfWorkNotRun

    class Unit:
        def read(self, work, *, report):
            raise ManagerUnitOfWorkNotRun("busy")

    unit = _ManagerObservedFaucetUnitOfWork(Unit())
    with pytest.raises(ManagerUnitOfWorkNotRun):
        unit.read(lambda _: None)
    assert unit.last_call().refusal_reason == "capacity"


def test_observed_uow_report_sink_failure_is_unresolved() -> None:
    class Unit:
        def read(self, work, *, report):
            report(_clean_report())
            return "ok"

    def reject(_report):
        raise RuntimeError("sink failed")

    unit = _ManagerObservedFaucetUnitOfWork(Unit())
    with pytest.raises(RuntimeError):
        unit.read(lambda _: None, report=reject)
    assert unit.last_call().disposition is FinishCallDisposition.UNRESOLVED


def test_finish_report_is_delivered_before_worker_returns() -> None:
    from gpu_marketplace.manager.composition import _deliver_faucet_sweep_report

    events = []
    report = object()

    class Sweeper:
        def run_cycle(self):
            events.append("sweep")
            return report

    def deliver(value):
        assert value is report
        events.append("delivered")

    assert _deliver_faucet_sweep_report(Sweeper(), deliver) is report
    assert events == ["sweep", "delivered"]


def test_cancelled_sweep_delivers_report_before_cancellation_escapes() -> None:
    import threading
    from gpu_marketplace.manager.composition import _deliver_faucet_sweep_report
    from gpu_marketplace.manager.threaded_unit_of_work import ManagerThreadedOperations

    async def scenario():
        entered, release = threading.Event(), threading.Event()
        reports = []
        report = object()

        class Sweeper:
            def run_cycle(self):
                entered.set()
                assert release.wait(5)
                return report

        owner = ManagerThreadedOperations()
        task = asyncio.create_task(owner.run("faucet", lambda _: _deliver_faucet_sweep_report(Sweeper(), reports.append)))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await owner.drain()
        assert reports == [report]

    asyncio.run(scenario())


def test_cancelled_sweep_retains_report_sink_failure_as_cause() -> None:
    import threading
    from gpu_marketplace.manager.composition import _deliver_faucet_sweep_report
    from gpu_marketplace.manager.threaded_unit_of_work import ManagerThreadedOperations

    async def scenario():
        entered, release = threading.Event(), threading.Event()
        report = object()

        class Sweeper:
            def run_cycle(self):
                entered.set()
                assert release.wait(5)
                return report

        def fail(_report):
            raise RuntimeError("report sink unavailable")

        owner = ManagerThreadedOperations()
        task = asyncio.create_task(owner.run("faucet", lambda _: _deliver_faucet_sweep_report(Sweeper(), fail)))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await task
        assert isinstance(caught.value.__cause__, RuntimeError)
        assert caught.value.__cause__.report is report
        await owner.drain()

    asyncio.run(scenario())


def _call(kind: str, outcome: str, cleanup: CleanupDisposition) -> FinishDbCallEvidence:
    return FinishDbCallEvidence(
        uuid4(),
        kind,
        FinishCallDisposition.SETTLED,
        _clean_report(cleanup),
        outcome,
    )


def _unknown(
    *,
    claim_id: bytes = CLAIM_ID,
    cleanup: CleanupDisposition | None = CleanupDisposition.CLEAN,
    readback: FinishReadbackDisposition = FinishReadbackDisposition.FAILED,
    outcome: str = "COMMIT_UNKNOWN",
) -> UnknownFinishEvidence:
    return UnknownFinishEvidence(
        claim_id=claim_id,
        operation_id=uuid4(),
        close_operation_id=None if cleanup is None else uuid4(),
        close_disposition=(
            FinishCallDisposition.UNRESOLVED
            if cleanup is None
            else FinishCallDisposition.SETTLED
        ),
        outcome=outcome,
        close_outcome_type="CommitOutcomeUnknown",
        cleanup=cleanup,
        cleanup_evidence=frozenset() if cleanup is None else _clean_report(cleanup).evidence,
        readback_operation_id=None if readback is FinishReadbackDisposition.NOT_RUN else uuid4(),
        readback=readback,
        readback_cleanup=None if readback is FinishReadbackDisposition.NOT_RUN else CleanupDisposition.CLEAN,
        readback_cleanup_evidence=(
            frozenset()
            if readback is FinishReadbackDisposition.NOT_RUN
            else _clean_report().evidence
        ),
        readback_outcome=(
            "cleanup_or_ownership_unresolved"
            if readback is FinishReadbackDisposition.NOT_RUN
            else "readback_unavailable"
        ),
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 0

    def monotonic_ms(self) -> int:
        self.now += 1
        return self.now

    def unix_seconds(self) -> int:
        return 1_800_000_000


class _Alarm:
    def claim_unsettled(self, claim_prefix: bytes, reason: str) -> None:
        self.__dict__.setdefault("unsettled", []).append((claim_prefix, reason))

    def claim_stuck(self, claim_prefix: bytes, attempts: int) -> None:
        raise AssertionError("one unknown close must not be retained as a retry track")


class _Discovery:
    def __init__(self, pages: list[ReservedClaimPage]) -> None:
        self.pages = pages
        self.calls = 0

    def list_reserved(self, deployment, after, limit):
        assert deployment == DEPLOYMENT
        assert after is None
        self.calls += 1
        if self.pages:
            page = self.pages.pop(0)
            assert len(page.items) <= limit
            return page
        return ReservedClaimPage(DEPLOYMENT, (), None)


class _UnknownFinisher:
    def __init__(self, errors: list[UnknownFinishOutcome]) -> None:
        self.errors = errors
        self.calls: list[tuple[bytes, int]] = []

    def finish(self, claim_id: bytes, expected_version: int):
        self.calls.append((claim_id, expected_version))
        raise self.errors.pop(0)


class _ReconciledFinisher:
    def __init__(self, attempts: list[FinishAttemptReport]) -> None:
        self.attempts = attempts
        self.calls: list[tuple[bytes, int]] = []

    def finish_with_evidence(self, claim_id: bytes, expected_version: int) -> FinishAttemptReport:
        self.calls.append((claim_id, expected_version))
        return self.attempts.pop(0)

    def finish(self, claim_id: bytes, expected_version: int):
        raise AssertionError("sweep should preserve reconciliation evidence")


class _UnknownCommitReadbackStore:
    """Exercise the real finisher and sweep while modeling an invalid one-call readback."""

    def __init__(self, readback: str) -> None:
        self.readback = readback
        self.reads = 0
        self.finish_calls = 0
        self.last_call: FinishDbCallEvidence | None = None
        self.row = ClaimState(
            CLAIM_ID,
            b"\x11" * 32,
            ClaimStatus.RESERVED,
            4,
            uuid4(),
            b"\x22" * 20,
            1,
            1_800_000_500,
        )

    def last_uow_call(self) -> FinishDbCallEvidence | None:
        return self.last_call

    def read_claim_by_id(self, claim_id: bytes) -> ClaimState | None:
        self.reads += 1
        self.last_call = _call(
            "read",
            "ClaimState" if self.reads == 1 else f"{self.readback}_readback",
            CleanupDisposition.CLEAN,
        )
        if self.reads == 1:
            return self.row
        if self.readback == "missing":
            return None
        return ClaimState(
            b"\xd1" * 32 if self.readback == "contradictory_identity" else CLAIM_ID,
            self.row.request_fingerprint,
            ClaimStatus.RESERVED if self.readback == "reserved_regression" else ClaimStatus.MINTED,
            self.row.version - 1 if self.readback == "reserved_regression" else self.row.version,
            self.row.binding_id,
            self.row.recipient,
            self.row.claim_epoch,
            self.row.expires_at,
        )

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
        self.finish_calls += 1
        self.last_call = _call("write", "CommitOutcomeUnknown", CleanupDisposition.INVALIDATED)
        raise CommitOutcomeUnknown


@pytest.mark.parametrize(
    ("readback", "expected_outcome"),
    [
        ("missing", "claim_missing"),
        ("contradictory_identity", "claim_mismatch_or_malformed"),
        ("contradictory_state", "claim_state_conflict"),
        ("reserved_regression", "claim_state_conflict"),
    ],
    ids=[
        "missing-claim",
        "contradictory-identity",
        "impossible-terminal-version",
        "reserved-version-regression",
    ],
)
def test_sweep_preserves_unknown_for_missing_or_contradictory_immediate_readback(
    readback: str,
    expected_outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _UnknownCommitReadbackStore(readback)
    finisher = ClaimFinisher(store)
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=_Discovery([_page()]),
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    report = sweep.run_cycle()

    assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
    assert report.asked == report.failed == report.unknown == 1
    assert len(report.unknown_outcomes) == 1
    evidence = report.unknown_outcomes[0]
    assert evidence.claim_id == CLAIM_ID
    assert evidence.outcome == "UNRESOLVED"
    assert evidence.close_outcome_type == "CommitOutcomeUnknown"
    assert evidence.close_disposition is FinishCallDisposition.SETTLED
    assert evidence.cleanup is CleanupDisposition.INVALIDATED
    assert evidence.cleanup_evidence == _clean_report(CleanupDisposition.INVALIDATED).evidence
    assert evidence.readback is FinishReadbackDisposition.UNRESOLVED
    assert evidence.readback_outcome == expected_outcome
    assert evidence.readback_cleanup is CleanupDisposition.CLEAN
    assert evidence.readback_cleanup_evidence == _clean_report().evidence
    assert evidence.close_operation_id is not None
    assert evidence.readback_operation_id is not None
    assert evidence.close_operation_id != evidence.readback_operation_id
    assert store.finish_calls == 1
    assert store.reads == 2  # initial state plus exactly one immediate readback
    assert len(report.unknown_outcomes) <= _config().max_asks_per_cycle
    assert CLAIM_ID.hex() not in repr(report)
    assert CLAIM_ID.hex() not in str(UnknownFinishOutcome(evidence))
    assert CLAIM_ID.hex() not in caplog.text


class _MixedFinisher:
    def __init__(self, errors: list[Exception]) -> None:
        self.errors = errors
        self.calls: list[tuple[bytes, int]] = []

    def finish(self, claim_id: bytes, expected_version: int):
        self.calls.append((claim_id, expected_version))
        error = self.errors.pop(0)
        if error is not None:
            raise error
        return "STILL_OPEN"


class _FallbackOwnerUnresolved(Exception):
    def __init__(self, *, claim_id: bytes, operation_id, call) -> None:
        self.evidence = type("Evidence", (), {"claim_id": claim_id, "operation_id": operation_id, "call": call})()


_OwnerUnresolved = getattr(finish_module, "FinishOwnerUnresolved", _FallbackOwnerUnresolved)


def _config() -> SweepConfig:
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


def _page(claim_id: bytes = CLAIM_ID) -> ReservedClaimPage:
    return ReservedClaimPage(DEPLOYMENT, (ReservedClaimRef(claim_id, 4, 1_800_000_500),), None)


def _reconciliation(
    claim_id: bytes,
    result: FinishResult,
    resolution: FinishReconciliationResolution,
    observed_state: ClaimStatus,
    observed_version: int,
) -> FinishReconciliationEvidence:
    return FinishReconciliationEvidence(
        claim_id=claim_id,
        operation_id=uuid4(),
        close_operation_id=uuid4(),
        close_disposition=FinishCallDisposition.SETTLED,
        close_outcome_type="CommitOutcomeUnknown",
        close_cleanup=CleanupDisposition.CLEAN,
        close_cleanup_evidence=_clean_report().evidence,
        readback_operation_id=uuid4(),
        readback_disposition=FinishReadbackDisposition.AUTHORITATIVE,
        readback_outcome_type="ClaimState",
        readback_cleanup=CleanupDisposition.CLEAN,
        readback_cleanup_evidence=_clean_report().evidence,
        resolution=resolution,
        result=result,
        observed_state=observed_state,
        observed_version=observed_version,
    )


def test_unknown_cycle_evidence_is_typed_bounded_and_not_queued() -> None:
    discovery = _Discovery([_page()])
    error = UnknownFinishOutcome(_unknown())
    finisher = _UnknownFinisher([error])
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=discovery,
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    first = sweep.run_cycle()
    assert first.failed == 1 and first.unknown == 1
    assert first.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
    assert first.unknown_outcomes == (error.evidence,)
    assert first.unknown_outcomes[0].claim_id == CLAIM_ID
    assert first.unknown_outcomes[0].close_outcome_type == "CommitOutcomeUnknown"
    assert first.unknown_outcomes[0].cleanup_evidence == _clean_report().evidence
    assert len(first.unknown_outcomes) <= _config().max_asks_per_cycle
    assert sweep.tracked_count == 0

    second = sweep.run_cycle()
    assert second.unknown == 0 and second.unknown_outcomes == ()
    assert finisher.calls == [(CLAIM_ID, 4)]


def test_successful_immediate_readback_is_kept_as_bounded_cycle_reconciliation() -> None:
    second_claim_id = b"\xc2" * 32
    first = _reconciliation(
        CLAIM_ID,
        FinishResult.MINTED,
        FinishReconciliationResolution.COMMITTED,
        ClaimStatus.MINTED,
        5,
    )
    second = _reconciliation(
        second_claim_id,
        FinishResult.STILL_OPEN,
        FinishReconciliationResolution.ROLLED_BACK,
        ClaimStatus.RESERVED,
        5,
    )
    discovery = _Discovery(
        [
            ReservedClaimPage(
                DEPLOYMENT,
                (
                    ReservedClaimRef(CLAIM_ID, 4, 1_800_000_500),
                    ReservedClaimRef(second_claim_id, 5, 1_800_000_500),
                ),
                None,
            )
        ]
    )
    finisher = _ReconciledFinisher(
        [
            FinishAttemptReport(FinishResult.MINTED, first),
            FinishAttemptReport(FinishResult.STILL_OPEN, second),
        ]
    )
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=discovery,
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    report = sweep.run_cycle()

    assert report.asked == 2 and report.minted == 1 and report.still_open == 1
    assert report.unknown == 0 and report.unknown_outcomes == ()
    assert report.reconciliations == (first, second)
    assert all(item.readback_disposition is FinishReadbackDisposition.AUTHORITATIVE for item in report.reconciliations)
    assert len(report.reconciliations) <= _config().max_asks_per_cycle
    assert CLAIM_ID.hex() not in repr(report)

    next_report = sweep.run_cycle()
    assert next_report.reconciliations == ()
    assert len(finisher.calls) == 2


def test_cycle_report_repr_redacts_claim_id_and_does_not_expose_raw_error() -> None:
    evidence = _unknown()
    report = repr(evidence)
    assert CLAIM_ID.hex() not in report
    assert "claim_id=<redacted>" in report
    assert "driver" not in str(UnknownFinishOutcome(evidence))


def test_invalidated_is_not_commit_authority_and_requires_all_cleanup_evidence() -> None:
    evidence = _unknown(cleanup=CleanupDisposition.INVALIDATED)
    assert evidence.cleanup is CleanupDisposition.INVALIDATED
    assert CleanupEvidence.PHYSICAL_DISCARD in evidence.cleanup_evidence

    with pytest.raises(ValueError, match="insufficient cleanup evidence"):
        UowCleanupReport(
            CleanupDisposition.INVALIDATED,
            frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}),
        )


def test_rollback_readback_can_be_followed_only_by_a_new_authoritative_operation() -> None:
    first_operation = _unknown(readback=FinishReadbackDisposition.FAILED)
    second_operation_id = uuid4()
    assert first_operation.operation_id != second_operation_id
    assert first_operation.outcome == "COMMIT_UNKNOWN"
    assert first_operation.readback is FinishReadbackDisposition.FAILED
    # No retry token or pending claim list is represented in the evidence shape.
    assert not hasattr(first_operation, "pending_id")
    assert not hasattr(first_operation, "retry_mutation")


def test_terminal_close_readback_failure_has_only_current_cycle_evidence() -> None:
    evidence = _unknown(cleanup=CleanupDisposition.INVALIDATED)
    assert evidence.readback is FinishReadbackDisposition.FAILED
    assert evidence.cleanup is CleanupDisposition.INVALIDATED
    assert evidence.readback_operation_id != evidence.close_operation_id


def test_unresolved_cleanup_stops_the_cycle_before_any_more_db_read() -> None:
    first = _page()
    other = ReservedClaimRef(b"\xc2" * 32, 5, 1_800_000_500)
    discovery = _Discovery(
        [ReservedClaimPage(DEPLOYMENT, first.items + (other,), None)]
    )
    error = UnknownFinishOutcome(
        _unknown(
            cleanup=None,
            readback=FinishReadbackDisposition.NOT_RUN,
            outcome="UNRESOLVED",
        )
    )
    finisher = _UnknownFinisher([error])
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=discovery,
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    report = sweep.run_cycle()
    assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
    assert report.asked == 1 and report.unknown == 1
    assert discovery.calls == 1
    assert finisher.calls == [(CLAIM_ID, 4)]
    assert report.unknown_outcomes[0].readback is FinishReadbackDisposition.NOT_RUN
    assert report.unknown_outcomes[0].close_disposition is FinishCallDisposition.UNRESOLVED


def test_initial_read_owner_unresolved_stops_before_the_next_claim_in_the_page() -> None:
    first = _page()
    other = ReservedClaimRef(b"\xc2" * 32, 5, 1_800_000_500)
    discovery = _Discovery([ReservedClaimPage(DEPLOYMENT, first.items + (other,), None)])
    call = FinishDbCallEvidence(
        uuid4(), "read", FinishCallDisposition.UNRESOLVED, None, "ManagerUnitOfWorkUnresolved"
    )
    error = _OwnerUnresolved(
        claim_id=CLAIM_ID,
        operation_id=uuid4(),
        call=call,
    )
    finisher = _MixedFinisher([error, None])
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=discovery,
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    report = sweep.run_cycle()

    assert report.stop is StopReason.OWNER_UNRESOLVED
    assert report.asked == 1 and report.failed == 1 and report.unknown == 0
    assert report.owner_unresolved_calls == (error.evidence,)
    assert report.owner_unresolved_calls[0].claim_id == CLAIM_ID
    assert finisher.calls == [(CLAIM_ID, 4)]
    assert discovery.calls == 1


@pytest.mark.parametrize(
    ("readback", "outcome", "close_cleanup"),
    [
        (FinishReadbackDisposition.REFUSED, "COMMIT_UNKNOWN", CleanupDisposition.CLEAN),
        (FinishReadbackDisposition.FAILED, "COMMIT_UNKNOWN", CleanupDisposition.CLEAN),
        (FinishReadbackDisposition.UNRESOLVED, "UNRESOLVED", CleanupDisposition.CLEAN),
        (FinishReadbackDisposition.NOT_RUN, "UNRESOLVED", None),
    ],
    ids=["readback-refused", "readback-failed", "readback-unresolved", "close-unresolved-readback-not-run"],
)
def test_non_authoritative_readback_stops_before_the_next_claim_in_the_page(
    readback: FinishReadbackDisposition,
    outcome: str,
    close_cleanup: CleanupDisposition | None,
) -> None:
    first = _page()
    other = ReservedClaimRef(b"\xc2" * 32, 5, 1_800_000_500)
    discovery = _Discovery([ReservedClaimPage(DEPLOYMENT, first.items + (other,), None)])
    error = UnknownFinishOutcome(
        _unknown(cleanup=close_cleanup, readback=readback, outcome=outcome)
    )
    finisher = _UnknownFinisher([error])
    sweep = FinishSweeper(
        config=_config(),
        deployment=DEPLOYMENT,
        discovery=discovery,
        finisher=finisher,
        clock=_Clock(),
        alarm=_Alarm(),
    )

    report = sweep.run_cycle()

    assert report.stop is StopReason.FINISH_RECONCILIATION_UNRESOLVED
    assert report.asked == 1 and report.failed == 1 and report.unknown == 1
    assert report.unknown_outcomes == (error.evidence,)
    assert report.unknown_outcomes[0].readback is readback
    assert report.unknown_outcomes[0].outcome == outcome
    assert finisher.calls == [(CLAIM_ID, 4)]
    assert discovery.calls == 1


def test_finish_tail_runs_after_relay_resume_as_a_separate_cycle() -> None:
    events: list[str] = []

    async def relay_resume() -> str:
        events.append("relay-resume")
        return "relay-result"

    async def finish_cycle() -> str:
        events.append("finish-cycle")
        return "finish-report"

    cycle = create_relay_finish_tail_cycle(
        relay_resume=relay_resume,
        run_finish_cycle=finish_cycle,
    )
    result = asyncio.run(cycle())
    assert result == ("relay-result", "finish-report")
    assert events == ["relay-resume", "finish-cycle"]
