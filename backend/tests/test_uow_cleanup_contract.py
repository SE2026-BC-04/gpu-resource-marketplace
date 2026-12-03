"""Shared UoW attestation contract rejects contradictory evidence."""

import pytest

from gpu_marketplace.common.uow_cleanup import (
    CleanupDisposition as D,
    CleanupEvidence as E,
    UowCleanupReport,
    UowCleanupReportSink,
)


@pytest.mark.parametrize("disposition,evidence", [
    (D.CLEAN, {E.SESSION_CLOSED, E.CHECKOUT_ENDED, E.PHYSICAL_DISCARD}),
    (D.INVALIDATED, {E.SESSION_CLOSED, E.CHECKOUT_ENDED, E.PHYSICAL_DISCARD, E.NO_ACQUISITION}),
    (D.NO_OWNERSHIP_ACQUIRED, {E.NO_ACQUISITION, E.SESSION_CLOSED}),
    (D.UNRESOLVED, {E.NO_ACQUISITION}),
])
def test_contradictory_evidence_rejected(disposition, evidence):
    with pytest.raises(ValueError):
        UowCleanupReport(disposition, frozenset(evidence))


def test_shared_sink_is_typed():
    assert hasattr(UowCleanupReportSink, "__call__")
