"""TV2-P2B-14: the landed dependencies of the finalizer.

TV5's canonical decision type and value mapping (``DEC-P2E-GA7-CANONICAL-TYPE-03``) and the unit of work's
one-shot cleanup report (``DEC-P2A-DB-OWNERSHIP-01``), on real PostgreSQL under the native Manager login.
"""

from __future__ import annotations

import dataclasses
import uuid
from typing import Any

import pytest

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.jobs import reputation_policy
from gpu_marketplace.repositories import finalization_contract
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    RejectionProvenanceBlocked,
    SettlementKind,
)
from test_finalization_repository_contract_postgres import (
    World,
    _LostCommitAck,
    finalize,
    name,
    world,  # noqa: F401 - pytest fixture
)
from test_finalization_repository_support import manager_engine, open_for  # noqa: F401 - pytest fixture


def test_the_contract_re_exports_the_one_canonical_decision_type() -> None:
    assert finalization_contract.FinalizationDecision is reputation_policy.FinalizationDecision


@dataclasses.dataclass(frozen=True)
class _Lookalike:
    job_status: str
    job_failure_reason: str | None
    contribution_category: str


class _Subclass(reputation_policy.FinalizationDecision):
    pass


@pytest.mark.parametrize("kind", [_Lookalike, _Subclass], ids=["lookalike", "subclass"])
def test_only_the_exact_decision_class_is_consumed(world: World, kind: type) -> None:  # noqa: F811
    job, candidate = world.seed()
    untouched = world.state(job)
    port = world.port(policy=lambda _outcome, _reason: kind("COMPLETED", None, "SUCCESS"))

    intent = open_for(port, uuid.UUID(job.job_id), candidate.receipt())

    with pytest.raises(TypeError):
        port.finalize_one(uuid.UUID(job.job_id), candidate.receipt(), intent)

    assert world.state(job) == untouched


def _dispositions(reports: list[UowCleanupReport]) -> list[CleanupDisposition]:
    return [report.disposition for report in reports]


def test_each_call_hands_its_report_sink_to_the_unit_of_work(world: World) -> None:  # noqa: F811
    job, candidate = world.seed()
    receipt = candidate.receipt()
    port, job_id = world.port(), uuid.UUID(job.job_id)
    reports: list[UowCleanupReport] = []
    intent = open_for(port, job_id, receipt)

    outcomes = [
        port.finalize_one(job_id, receipt, intent, report=reports.append),
        port.open_intent(
            job_id,
            SettlementKind.FINALIZE,
            uuid.uuid4(),
            inbox_id=receipt.inbox_id,
            result_id=receipt.result_id,
            report=reports.append,
        ),
        port.settle_terminal_pending(job_id, limit=1, report=reports.append),
    ]

    assert [name(o) for o in outcomes] == ["Finalized", "AlreadyTerminalNoop", "HousekeepingNoWork"]
    assert _dispositions(reports) == [CleanupDisposition.CLEAN] * 3


def test_a_fault_still_publishes_one_report(world: World) -> None:  # noqa: F811
    job, candidate = world.seed(candidate={"null_result_id": True})
    reports: list[UowCleanupReport] = []

    with pytest.raises(finalization_contract.SettlementInvariantBroken):
        world.port().open_intent(
            uuid.UUID(job.job_id),
            SettlementKind.FINALIZE,
            uuid.uuid4(),
            inbox_id=candidate.receipt().inbox_id,
            result_id=candidate.receipt().result_id,
            report=reports.append,
        )

    assert len(reports) == 1


def test_a_lost_commit_acknowledgement_publishes_one_report(world: World) -> None:  # noqa: F811
    job, candidate = world.seed()
    reports: list[UowCleanupReport] = []
    instance = uuid.uuid4()
    intent = open_for(world.port(owner_instance=instance), uuid.UUID(job.job_id), candidate.receipt())

    with pytest.raises(CommitOutcomeUnknown):
        world.port(session_class=_LostCommitAck, owner_instance=instance).finalize_one(
            uuid.UUID(job.job_id), candidate.receipt(), intent, report=reports.append
        )

    assert len(reports) == 1


def test_a_call_that_never_reaches_the_unit_of_work_publishes_nothing(world: World) -> None:  # noqa: F811
    """No release proof is made up: the admission owner then fails closed."""
    job, candidate = world.seed()
    port, job_id = world.port(), uuid.UUID(job.job_id)
    reports: list[UowCleanupReport] = []

    with pytest.raises(TypeError):
        port.finalize_one(job_id, object(), None, report=reports.append)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        port.settle_terminal_pending(job_id, limit=0, report=reports.append)
    with pytest.raises(RejectionProvenanceBlocked):
        port.reject_candidate(job_id, candidate.receipt())

    assert reports == []
    assert name(finalize(world, job, candidate.receipt())) == "Finalized"
