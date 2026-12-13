"""Outbox delivery under the Manager admission owner (TV2-P2B-11, OB-R03).

The real ``ManagerResourceAdmission.submit_db`` hands its one-shot capability to the adapter on
a ``gpm_manager_app`` login. What the owner releases or retains follows only from the report the
unit of work publishes. Nothing here proves runtime composition or engine disposal.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.manager.resource_admission import (
    ManagerResourceAdmission,
    ManagerResourceLane,
)
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    ClaimCleanupFault,
    ClaimCommitUnknown,
    ClaimIdentityMismatch,
    ClaimSkipped,
    ClaimSkipReason,
    CommitOutcomeUnknown,
    FencedClaim,
    FencedUpdated,
    StaleClaimNoop,
    reported_settlement_operation,
)
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from test_outbox_delivery_postgres import (
    T10,
    T11,
    _claim,
    _delivery,
    _fault_next_commit,
    _row,
    _seed,
    native,
    owner_engine,
    sessions,
)
from test_unit_of_work_report_admission_postgres import (
    _VECTOR,
    _assert_released,
    _assert_retained,
    _dispositions,
    _drive,
    _finish,
)

__all__ = ["native", "owner_engine", "sessions"]


class _CloseFails(Session):
    """A Session whose close raises after it has run: the release is then not clean."""

    def close(self) -> None:
        super().close()
        raise RuntimeError("injected close fault")


def _broken(sessions: sessionmaker[Session]) -> sessionmaker[Session]:
    return sessionmaker(sessions.kw["bind"], class_=_CloseFails)


async def _admit(
    admission: ManagerResourceAdmission,
    reports: list[UowCleanupReport],
    operation: Callable[..., Any],
    *args: Any,
    owner_identity: tuple[str, str] | None = None,
) -> tuple[Any, Any]:
    """``submit_db`` with the capability copied on its way to the operation.

    One admitted operation is at most one unit of work, and every unit of work it runs is the one
    its report speaks for.
    """
    begun: list[int] = []
    workers: list[int] = []
    before = len(reports)

    def begin(_connection: Any) -> None:
        begun.append(threading.get_ident())

    def recorded(capability: Callable[[UowCleanupReport], None], *forwarded: Any) -> Any:
        def publish(report: UowCleanupReport) -> None:
            reports.append(report)
            capability(report)

        workers.append(threading.get_ident())
        return operation(publish, *forwarded)

    event.listen(Engine, "begin", begin)
    try:
        handle = admission.submit_db(
            ManagerResourceLane.OUTBOX,
            _VECTOR,
            recorded,
            *args,
            on_outcome=lambda _completion: None,
            owner_identity=owner_identity,
        )
        outcome = await _finish(admission, handle)
    finally:
        event.remove(Engine, "begin", begin)
    units = sum(1 for ident in begun if ident in workers)
    assert units == len(reports) - before <= 1, f"{units} units of work under one admission"
    return outcome


def _locate_op(delivery: Any) -> Callable[..., Any]:
    """The reported discovery: one unit of work, as the managed ``locate_due`` port submits it."""
    return lambda report: delivery.locate_due(report, after=None, bound=1)


def _claim_op(delivery: Any, hint: Any) -> Callable[..., Any]:
    """The reported claim of one detached ``hint``: one unit of work."""
    return lambda report: delivery.claim_candidate(hint, report)


def _hint(sessions: sessionmaker[Session]) -> Any:
    """A detached hint, from a discovery of its own outside the claim under test."""
    [candidate] = _delivery(sessions, T10).locate_due(after=None, bound=1).candidates
    return candidate


def _claim_identity(hint: Any) -> tuple[str, str]:
    """The owner identity the managed ``claim_candidate`` port submits under."""
    return ("outbox-claim-candidate", f"{hint.event_id}:{hint.attempt_id}")


def _settle(delivery: Any, consumed: list[Any], **overrides: Any) -> Callable[..., None]:
    parts: dict[str, Any] = {"decide": lambda _claim, _status: Acknowledged()}
    parts.update(overrides)
    parts.setdefault("consume", consumed.append)
    return reported_settlement_operation(delivery, **parts)


def test_claim_and_settlement_are_native_submit_db_operations(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    consumed: list[Any] = []
    discovery: list[UowCleanupReport] = []
    claiming: list[UowCleanupReport] = []
    settlement: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(sessions, T10)
        batch, error = await _admit(admission, discovery, _locate_op(delivery))
        assert error is None
        _assert_released(admission)
        [hint] = batch.candidates
        claim, error = await _admit(
            admission, claiming, _claim_op(delivery, hint), owner_identity=_claim_identity(hint)
        )
        assert isinstance(claim, FencedClaim) and error is None
        _assert_released(admission)
        operation = _settle(_delivery(sessions, T11), consumed)
        assert await _admit(admission, settlement, operation, claim, 202) == (None, None)
        _assert_released(admission)

    _drive(scenario)
    for reports in (discovery, claiming, settlement):
        assert _dispositions(reports) == [CleanupDisposition.CLEAN]
    assert [type(outcome) for outcome in consumed] == [FencedUpdated]
    assert _row(owner_engine, seeded.event_id)["state"] == "ACKED"


def test_an_empty_discovery_releases_its_reservation(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        batch, error = await _admit(admission, reports, _locate_op(_delivery(sessions, T10)))
        assert batch.candidates == () and error is None
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]


def test_a_suppression_only_claim_releases_its_reservation(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine, job_status="FAILED")
    hint = _hint(sessions)
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _claim_op(_delivery(sessions, T10), hint)
        assert await _admit(admission, reports, operation) == (
            ClaimSkipped(ClaimSkipReason.SUPPRESSED),
            None,
        )
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
    assert _row(owner_engine, seeded.event_id)["state"] == "EXHAUSTED"


def test_a_stale_settlement_releases_its_reservation(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    claim = _claim(sessions, T10)
    delivery = _delivery(sessions, T11)
    delivery.settle(claim, Acknowledged())
    reports: list[UowCleanupReport] = []
    consumed: list[Any] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        assert await _admit(admission, reports, _settle(delivery, consumed), claim, 202) == (
            None,
            None,
        )
        _assert_released(admission)

    _drive(scenario)
    assert [type(outcome) for outcome in consumed] == [StaleClaimNoop]
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]


def test_a_mismatched_claim_releases_and_consumes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    forged = replace(claim, attempt_id=claim.event_id)
    reports: list[UowCleanupReport] = []
    consumed: list[Any] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _settle(_delivery(sessions, T11), consumed)
        _, error = await _admit(admission, reports, operation, forged, 202)
        assert type(error) is ClaimIdentityMismatch
        _assert_released(admission)

    _drive(scenario)
    assert consumed == []
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
    assert _row(owner_engine, seeded.event_id)["state"] == "CLAIMED"


def test_a_refused_outcome_does_not_undo_the_release(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    claim = _claim(sessions, T10)
    reports: list[UowCleanupReport] = []

    def refuse(_outcome: Any) -> None:
        raise RuntimeError("consumer unavailable")

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _settle(_delivery(sessions, T11), [], consume=refuse)
        _, error = await _admit(admission, reports, operation, claim, 202)
        assert isinstance(error.outbox_outcome, FencedUpdated)
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]


def test_a_failure_before_the_unit_of_work_leaves_the_owner_fail_closed(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    """No unit of work ran, so nothing attests: ``submit_db`` closes the DB admissions."""
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    reports: list[UowCleanupReport] = []
    consumed: list[Any] = []

    def undecided(_claim: Any, _status: Any) -> Any:
        raise LookupError("no policy for this observation")

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _settle(_delivery(sessions, T11), consumed, decide=undecided)
        _, error = await _admit(admission, reports, operation, claim, 202)
        assert type(error) is LookupError
        snapshot = admission.snapshot()
        assert snapshot.db_admissions_closed
        assert [owner.disposition for owner in snapshot.unresolved_db_ownership] == [None]

    _drive(scenario)
    assert reports == consumed == []
    assert _row(owner_engine, seeded.event_id)["state"] == "CLAIMED"


def test_a_suppression_with_an_unclean_release_is_retained_without_a_handle(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine, job_status="FAILED")
    hint = _hint(sessions)
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _claim_op(_delivery(_broken(sessions), T10), hint)
        value, error = await _admit(admission, reports, operation)
        assert value is None
        assert type(error) is ClaimCleanupFault and error.uow_cleanup is Cleanup.UNRESOLVED
        _assert_retained(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]
    assert _row(owner_engine, seeded.event_id)["state"] == "EXHAUSTED"


def test_a_stale_settlement_with_an_unclean_release_is_retained(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    claim = _claim(sessions, T10)
    _delivery(sessions, T11).settle(claim, Acknowledged())
    reports: list[UowCleanupReport] = []
    consumed: list[Any] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _settle(_delivery(_broken(sessions), T11), consumed)
        _, error = await _admit(admission, reports, operation, claim, 202)
        assert error is not None and error.uow_cleanup is Cleanup.UNRESOLVED
        _assert_retained(admission)

    _drive(scenario)
    assert consumed == []
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]


def test_a_durable_settlement_with_a_failed_check_in_is_retained_with_its_outcome(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = _seed(owner_engine)
    claim = _claim(sessions, T10)
    engine = sessions.kw["bind"]
    reports: list[UowCleanupReport] = []
    consumed: list[Any] = []

    def fail(*_args: object) -> None:
        raise RuntimeError("injected driver fault")

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _settle(_delivery(sessions, T11), consumed)
        event.listen(engine, "checkin", fail)
        try:
            assert await _admit(admission, reports, operation, claim, 202) == (None, None)
        finally:
            event.remove(engine, "checkin", fail)
        _assert_retained(admission)

    _drive(scenario)
    assert [type(outcome) for outcome in consumed] == [CommitOutcomeUnknown]
    assert _dispositions(reports) == [CleanupDisposition.UNRESOLVED]
    assert _row(owner_engine, seeded.event_id)["state"] == "ACKED"


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_claim_follows_its_report_and_hands_out_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session], native: Callable[..., sessionmaker[Session]], durable: bool
) -> None:
    _seed(owner_engine)
    hint = _hint(sessions)
    faulty = native()
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(faulty, T10)
        restore = _fault_next_commit(faulty, durable=durable)
        try:
            operation = _claim_op(delivery, hint)
            value, error = await _admit(admission, reports, operation)
        finally:
            restore()
        assert value is None and type(error) is ClaimCommitUnknown
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]


def test_an_unreachable_database_publishes_its_discovery_report_before_the_failure(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(sessions, T10, lock_timeout_ms=100)
        with owner_engine.connect() as blocker, blocker.begin():
            blocker.exec_driver_sql("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE")
            _, error = await _admit(admission, reports, _locate_op(delivery))
        assert type(error) is DependencyUnavailable
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
