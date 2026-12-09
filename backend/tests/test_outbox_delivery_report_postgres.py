"""Outbox delivery under the Manager admission owner (TV2-P2B-11, OB-R03).

The real ``ManagerResourceAdmission.submit_db`` hands its one-shot capability to the adapter on
a ``gpm_manager_app`` login. What the owner releases or retains follows only from the report the
unit of work publishes. Nothing here proves runtime composition or engine disposal.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from outbox_claim_helper import claimer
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
) -> tuple[Any, Any]:
    """``submit_db`` with the capability copied on its way to the operation."""

    def recorded(capability: Callable[[UowCleanupReport], None], *forwarded: Any) -> Any:
        def publish(report: UowCleanupReport) -> None:
            reports.append(report)
            capability(report)

        return operation(publish, *forwarded)

    handle = admission.submit_db(
        ManagerResourceLane.OUTBOX, _VECTOR, recorded, *args, on_outcome=lambda _completion: None
    )
    return await _finish(admission, handle)


def _claim_op(delivery: Any, hint: Any) -> Callable[..., Any]:
    """One reported claim: ``hint`` finds the candidate unreported, ``delivery`` claims it.

    With nothing due, the report is the one of the empty read. A suppression has no handle, so
    the answer is ``None`` as the single-transaction claim used to give.
    """

    def operation(report: Callable[[UowCleanupReport], None]) -> Any:
        batch = hint.locate_due(after=None, bound=1)
        if not batch.candidates:
            hint.locate_due(report, after=None, bound=1)
            return None
        result = delivery.claim_candidate(batch.candidates[0], report)
        return result if isinstance(result, FencedClaim) else None

    return operation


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

    async def scenario(admission: ManagerResourceAdmission) -> None:
        claimed = admission.submit_db(
            ManagerResourceLane.OUTBOX,
            _VECTOR,
            claimer(_delivery(sessions, T10)),
            on_outcome=lambda _completion: None,
        )
        claim, error = await _finish(admission, claimed)
        assert isinstance(claim, FencedClaim) and error is None
        _assert_released(admission)
        settled = admission.submit_db(
            ManagerResourceLane.OUTBOX,
            _VECTOR,
            _settle(_delivery(sessions, T11), consumed),
            claim,
            202,
            on_outcome=lambda _completion: None,
        )
        assert await _finish(admission, settled) == (None, None)
        _assert_released(admission)

    _drive(scenario)
    assert [type(outcome) for outcome in consumed] == [FencedUpdated]
    assert _row(owner_engine, seeded.event_id)["state"] == "ACKED"


@pytest.mark.parametrize("suppressed", [False, True], ids=["nothing-due", "suppression-only"])
def test_a_claim_with_no_handle_releases_its_reservation(
    owner_engine: Engine, sessions: sessionmaker[Session], suppressed: bool
) -> None:
    seeded = _seed(owner_engine, job_status="FAILED") if suppressed else None
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        operation = _claim_op(_delivery(sessions, T10), _delivery(sessions, T10))
        assert await _admit(admission, reports, operation) == (None, None)
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
    if seeded is not None:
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
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(_broken(sessions), T10)
        operation = _claim_op(delivery, _delivery(sessions, T10))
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
    faulty = native()
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(faulty, T10)
        restore = _fault_next_commit(faulty, durable=durable)
        try:
            operation = _claim_op(delivery, _delivery(sessions, T10))
            value, error = await _admit(admission, reports, operation)
        finally:
            restore()
        assert value is None and type(error) is ClaimCommitUnknown
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]


def test_an_unreachable_database_publishes_its_report_before_the_failure(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seed(owner_engine)
    reports: list[UowCleanupReport] = []

    async def scenario(admission: ManagerResourceAdmission) -> None:
        delivery = _delivery(sessions, T10, lock_timeout_ms=100)
        with owner_engine.connect() as blocker, blocker.begin():
            blocker.exec_driver_sql("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE")
            _, error = await _admit(admission, reports, claimer(delivery))
        assert type(error) is DependencyUnavailable
        _assert_released(admission)

    _drive(scenario)
    assert _dispositions(reports) == [CleanupDisposition.CLEAN]
