import asyncio
from datetime import UTC, datetime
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
