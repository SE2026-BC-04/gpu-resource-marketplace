import asyncio
from datetime import UTC, datetime
from threading import Event, Thread
from uuid import uuid4

import pytest

from gpu_marketplace.api.callback_cleanup_owner import CallbackCleanupOwner
from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition,
    CleanupEvidence,
    UowCleanupReport,
)
from gpu_marketplace.result_ingress.ports import (
    CommitOutcomeUnknown,
    DependencyUnavailable,
    Ineligible,
    IneligibleReason,
    Stored,
    UntrustedContext,
)


def _report(disposition: CleanupDisposition) -> UowCleanupReport:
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
        CleanupDisposition.UNRESOLVED: frozenset(),
        CleanupDisposition.NO_OWNERSHIP_ACQUIRED: frozenset(
            {CleanupEvidence.NO_ACQUISITION}
        ),
    }[disposition]
    return UowCleanupReport(disposition, evidence)


def _context() -> UntrustedContext:
    return UntrustedContext(uuid4(), uuid4(), uuid4(), uuid4())


def test_stored_result_requires_and_records_actual_cleanup_report() -> None:
    clean = _report(CleanupDisposition.CLEAN)

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            report(clean)
            return Stored(uuid4(), datetime.now(UTC))

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    result = owner.ingest_signed_result(b"immutable", _context(), uuid4())
    assert type(result) is Stored
    assert owner.is_ready()
    assert owner.snapshot()["in_flight"] == 0


def test_unknown_commit_is_preserved_after_read_only_reconciliation_cleanup() -> None:
    reports = (_report(CleanupDisposition.CLEAN), _report(CleanupDisposition.INVALIDATED))

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            report(reports[0])
            reconcile_report()(reports[1])
            raise CommitOutcomeUnknown()

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    with pytest.raises(CommitOutcomeUnknown):
        owner.ingest_signed_result(b"immutable", _context(), uuid4())
    assert owner.is_ready()
    assert owner.snapshot()["in_flight"] == 0


def test_non_success_may_report_no_database_ownership() -> None:
    no_ownership = _report(CleanupDisposition.NO_OWNERSHIP_ACQUIRED)

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            report(no_ownership)
            return Ineligible(IneligibleReason.UNBOUND)

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    assert type(owner.ingest_signed_result(b"immutable", _context(), uuid4())) is Ineligible
    assert owner.is_ready()


@pytest.mark.parametrize(
    "emit_report",
    [
        lambda report: report(_report(CleanupDisposition.UNRESOLVED)),
        lambda report: None,
        lambda report: (report(_report(CleanupDisposition.CLEAN)), report(_report(CleanupDisposition.CLEAN))),
    ],
)
def test_unresolved_report_or_delivery_fault_is_retained_and_fails_closed(emit_report) -> None:
    clean_result = Stored(uuid4(), datetime.now(UTC))

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            emit_report(report)
            return clean_result

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"immutable", _context(), uuid4())
    snapshot = owner.snapshot()
    unresolved_ids = snapshot["unresolved_operation_ids"]
    assert len(unresolved_ids) == 1
    unresolved = owner._unresolved[unresolved_ids[0]]
    assert unresolved.operation_id == unresolved_ids[0]
    assert unresolved.outcome is clean_result
    assert not owner.is_ready()
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"must not retry", _context(), uuid4())
    assert asyncio.run(owner.close_and_drain(0.1)) is False


def test_profile_rejects_non_finite_shutdown_deadline() -> None:
    owner = CallbackCleanupOwner(object(), max_in_flight=1)
    with pytest.raises(ValueError):
        asyncio.run(owner.close_and_drain(float("inf")))


def test_invalid_provider_outcome_preserves_cleanup_evidence_and_fails_closed() -> None:
    clean = _report(CleanupDisposition.CLEAN)

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            report(clean)
            return object()

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"immutable", _context(), uuid4())
    unresolved_id = owner.snapshot()["unresolved_operation_ids"][0]
    unresolved = owner._unresolved[unresolved_id]
    assert unresolved.reports == (clean,)
    assert type(unresolved.outcome) is object
    assert not owner.is_ready()
    assert asyncio.run(owner.close_and_drain(0.1)) is False


def test_cancelled_waiter_keeps_capacity_and_owner_until_worker_cleanup_finishes() -> None:
    clean = _report(CleanupDisposition.CLEAN)
    entered, release = Event(), Event()
    result = Stored(uuid4(), datetime.now(UTC))

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            entered.set()
            assert release.wait(2)
            report(clean)
            return result

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)

    async def exercise() -> None:
        request = asyncio.create_task(
            asyncio.to_thread(owner.ingest_signed_result, b"immutable", _context(), uuid4())
        )
        assert await asyncio.to_thread(entered.wait, 1)
        assert owner.snapshot()["in_flight"] == 1
        with pytest.raises(DependencyUnavailable):
            owner.ingest_signed_result(b"must not enter", _context(), uuid4())

        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert owner.snapshot()["in_flight"] == 1
        assert await owner.close_and_drain(0.01) is False

        release.set()
        assert await owner.close_and_drain(1) is True
        assert owner.snapshot()["in_flight"] == 0

    asyncio.run(exercise())


def test_cleanup_report_from_another_thread_is_not_terminal_delivery() -> None:
    clean = _report(CleanupDisposition.CLEAN)
    result = Stored(uuid4(), datetime.now(UTC))

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            worker = Thread(target=report, args=(clean,))
            worker.start()
            worker.join(timeout=1)
            assert not worker.is_alive()
            return result

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"immutable", _context(), uuid4())

    operation_id = owner.snapshot()["unresolved_operation_ids"][0]
    unresolved = owner._unresolved[operation_id]
    assert unresolved.operation_id == operation_id
    assert unresolved.outcome is result
    assert unresolved.reports == ()
    assert unresolved.late_reports == (clean,)
    assert not owner.is_ready()


def test_late_report_after_missing_terminal_report_is_retained_without_reopening_owner() -> None:
    clean = _report(CleanupDisposition.CLEAN)
    result = Stored(uuid4(), datetime.now(UTC))
    sinks = []

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            sinks.append(report)
            return result

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"immutable", _context(), uuid4())
    operation_id = owner.snapshot()["unresolved_operation_ids"][0]

    for _ in range(100):
        sinks[0](clean)

    unresolved = owner._unresolved[operation_id]
    assert unresolved.operation_id == operation_id
    assert unresolved.outcome is result
    assert unresolved.reports == ()
    assert unresolved.late_reports == (clean,)
    assert not owner.is_ready()
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"blind retry", _context(), uuid4())


def test_duplicate_report_after_success_fails_closed_and_retains_exact_owner() -> None:
    clean = _report(CleanupDisposition.CLEAN)
    result = Stored(uuid4(), datetime.now(UTC))
    sinks = []

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            sinks.append(report)
            report(clean)
            return result

    owner = CallbackCleanupOwner(Provider(), max_in_flight=1)
    assert owner.ingest_signed_result(b"immutable", _context(), uuid4()) is result
    assert owner.is_ready()

    sinks[0](clean)

    assert not owner.is_ready()
    operation_id = owner.snapshot()["unresolved_operation_ids"][0]
    unresolved = owner._unresolved[operation_id]
    assert unresolved.operation_id == operation_id
    assert unresolved.outcome is result
    assert unresolved.reports == (clean,)
    assert unresolved.late_reports == (clean,)
    with pytest.raises(DependencyUnavailable):
        owner.ingest_signed_result(b"blind retry", _context(), uuid4())


@pytest.mark.parametrize("failure_mode", ["unresolved", "timeout"])
def test_api_shutdown_fails_closed_on_unresolved_or_in_flight_callback_owner(
    failure_mode: str, monkeypatch
) -> None:
    from pydantic import SecretStr
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from gpu_marketplace.api import app as api_app
    from gpu_marketplace.api.disposable_callback_profile import DisposableCallbackProfile
    from gpu_marketplace.common.config import Settings

    clean = _report(CleanupDisposition.CLEAN)
    result = Stored(uuid4(), datetime.now(UTC))
    entered, release = Event(), Event()

    class Provider:
        def ingest_signed_result(self, raw, ctx, listing, *, report, reconcile_report):
            entered.set()
            if failure_mode == "timeout":
                assert release.wait(2)
                report(clean)
            return result

    provider = Provider()
    monkeypatch.setattr(api_app, "PostgresResultIngress", lambda *args, **kwargs: provider)
    engine = create_engine("sqlite://")
    settings = Settings(
        _env_file=None,
        jwt_secret=SecretStr("j" * 32),
        listing_cursor_secret=SecretStr("l" * 32),
        jobs_cursor_secret=SecretStr("o" * 32),
        simulator_callback_token=SecretStr("A" * 42 + "Q"),
    )
    app = api_app.create_app(
        settings,
        database_probe=lambda: True,
        auth_schema_probe=lambda: True,
        account_sessions=sessionmaker(bind=engine),
        disposable_callback_profile=DisposableCallbackProfile(
            max_bytes=16384,
            max_depth=8,
            lock_timeout_ms=1000,
            statement_timeout_ms=5000,
            max_in_flight=1,
            shutdown_timeout_seconds=0.02,
        ),
    )
    owner = app.state.callback_cleanup_owner

    async def exercise() -> None:
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        request = asyncio.create_task(
            asyncio.to_thread(owner.ingest_signed_result, b"immutable", _context(), uuid4())
        )
        assert await asyncio.to_thread(entered.wait, 1)
        if failure_mode == "unresolved":
            with pytest.raises(DependencyUnavailable):
                await request
        with pytest.raises(RuntimeError, match="callback cleanup ownership is unresolved"):
            await lifespan.__aexit__(None, None, None)
        assert not owner.is_ready()
        if failure_mode == "timeout":
            assert owner.snapshot()["in_flight"] == 1
            release.set()
            assert await request is result
            assert owner.snapshot()["in_flight"] == 0
        else:
            assert owner.snapshot()["unresolved_operation_ids"]

    try:
        asyncio.run(exercise())
    finally:
        release.set()
        engine.dispose()
