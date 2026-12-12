"""Consumer translation checks; synthetic reports do not prove database cleanup."""

import uuid

import pytest

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.repositories.finalization import FinalizationRepository, _Batch
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown, HousekeepingExpectation, HousekeepingNoWork,
    HousekeepingRolledBack, HousekeepingSettled,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged, ClaimCleanupFault, ClaimCommitUnknown, CommitOutcomeUnknown as OutboxUnknown,
    FencedUpdated, SettlementRolledBack,
)
from gpu_marketplace.repositories.unit_of_work import Abandoned, Cleanup, Committed, CommitRolledBack, CommitUnknown
from test_outbox_delivery import _CANDIDATE, _CLAIM, _RECORDED_AT, _SUPPRESSED, _Unit, _delivery
from gpu_marketplace.repositories.outbox_delivery import IntendedWrite
from test_unit_of_work_report import _ClosedToWrappers, _OddRecordSession, _run


@pytest.mark.parametrize("cleanup", list(Cleanup))
def test_outbox_claim_and_finish_keep_commit_classification_without_retry(cleanup):
    claim = _Unit(Committed(_CLAIM, cleanup))
    assert _delivery(claim).claim_candidate(_CANDIDATE).cleanup is cleanup
    empty = _Unit(Committed(_SUPPRESSED, cleanup))
    if cleanup is Cleanup.CLEAN:
        assert _delivery(empty).claim_candidate(_CANDIDATE) == _SUPPRESSED
    else:
        with pytest.raises(ClaimCleanupFault) as caught:
            _delivery(empty).claim_candidate(_CANDIDATE)
        assert caught.value.uow_cleanup is cleanup
    unknown_claim = _Unit(CommitUnknown("40003", _CLAIM, cleanup))
    with pytest.raises(ClaimCommitUnknown) as caught:
        _delivery(unknown_claim).claim_candidate(_CANDIDATE)
    assert (caught.value.sqlstate, caught.value.uow_cleanup) == ("40003", cleanup)
    intended = IntendedWrite("ACKED", _RECORDED_AT, None)
    for result, expected in ((Committed(intended, cleanup), FencedUpdated),
                             (CommitRolledBack("40001", intended, cleanup), SettlementRolledBack),
                             (CommitUnknown("40003", intended, cleanup), OutboxUnknown)):
        unit = _Unit(result)
        outcome = _delivery(unit).settle(_CLAIM, Acknowledged())
        assert type(outcome) is expected and outcome.cleanup is cleanup
        assert unit.calls == 1
    assert (claim.calls, empty.calls, unknown_claim.calls) == (1, 1, 1)


@pytest.mark.parametrize("cleanup", list(Cleanup))
def test_finalization_housekeeping_preserves_outcome_identity_and_never_retries(cleanup):
    job, inbox = uuid.uuid4(), uuid.uuid4()
    expected = HousekeepingExpectation(job, (inbox,), "NOT_SELECTED")
    batch = _Batch(expected, False)
    for result, kind in ((Committed(batch, cleanup), HousekeepingSettled),
                         (CommitRolledBack("40001", batch, cleanup), HousekeepingRolledBack),
                         (CommitUnknown("40003", batch, cleanup), CommitOutcomeUnknown)):
        unit = _Unit(result)
        repo = FinalizationRepository(unit, max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(),
                                      acknowledgement_capacity=1)
        if kind is CommitOutcomeUnknown:
            with pytest.raises(CommitOutcomeUnknown) as caught:
                repo.settle_terminal_pending(job, limit=1)
            assert (caught.value.expected, caught.value.sqlstate, caught.value.uow_cleanup) == (expected, "40003", cleanup)
        else:
            outcome = repo.settle_terminal_pending(job, limit=1)
            assert type(outcome) is kind and outcome.cleanup is cleanup
        assert unit.calls == 1


def test_abandoned_result_does_not_replace_its_operation_report():
    job = uuid.uuid4()
    report = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())
    class ReportingUnit(_Unit):
        def write(self, work, *, report=None):
            assert report is not None
            report(test_report)
            return super().write(work, report=report)
    test_report = report
    unit = ReportingUnit(Abandoned(HousekeepingNoWork(job)))
    repo = FinalizationRepository(unit, max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(), acknowledgement_capacity=1)
    reports = []
    assert repo.settle_terminal_pending(job, limit=1, report=reports.append) == HousekeepingNoWork(job)
    assert reports == [report] and unit.calls == 1


@pytest.mark.parametrize("path", ["read", "abandon"])
def test_read_and_abandon_outcomes_do_not_attest_ownership(path):
    reports = []
    outcome = _run(_OddRecordSession(_ClosedToWrappers), path, reports)
    assert outcome == ("outcome" if path == "read" else Abandoned("noop"))
    assert reports == [UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset({CleanupEvidence.SESSION_CLOSED}))]


@pytest.mark.parametrize("consumer", ["claim", "finish", "finalization"])
def test_process_control_is_not_translated_or_retried(consumer):
    interrupt = KeyboardInterrupt()
    class InterruptedUnit(_Unit):
        def write(self, work, *, report=None):
            self.calls += 1
            raise interrupt
    unit = InterruptedUnit(None)
    with pytest.raises(KeyboardInterrupt) as caught:
        if consumer == "claim":
            _delivery(unit).claim_candidate(_CANDIDATE)
        elif consumer == "finish":
            _delivery(unit).settle(_CLAIM, Acknowledged())
        else:
            repo = FinalizationRepository(unit, max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(),
                                          acknowledgement_capacity=1)
            repo.settle_terminal_pending(uuid.uuid4(), limit=1)
    assert caught.value is interrupt and unit.calls == 1
