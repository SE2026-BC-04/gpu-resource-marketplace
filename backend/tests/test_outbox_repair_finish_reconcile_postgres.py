"""Native PostgreSQL proofs for D-19 unknown finish COMMIT reconciliation (D03).

``DEC-P2-D19-CLOSEOUT-01`` (PR #111 comment 7408659144). The reconciliation is one fresh
read-only observation: it never retries the finish, writes nothing and grants no resend.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

import test_outbox_repair_postgres as repair
from gpu_marketplace.common.uow_cleanup import CleanupDisposition
from gpu_marketplace.repositories.outbox_repair import (
    RepairCleanupReportDeliveryError,
    RepairClaimed,
    RepairFinishCommitUnknown,
    RepairFinished,
    RepairFinishExpectation,
    RepairFinishObservation,
    RepairFinishReconciled,
)
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_outbox_delivery_postgres import native, owner_engine, sessions  # noqa: F401 - fixtures
from test_outbox_repair_postgres import _database_aligned_fixed_clock  # noqa: F401 - autouse fixture


def _claimed(owner_engine: Engine, sessions: sessionmaker[Session]) -> tuple[Any, Any, RepairClaimed]:
    seeded = repair._acked(owner_engine)
    provider = repair._provider(sessions, repair.LATE_PROBE)
    claim = provider.claim_repair_resend(seeded.job_id, report=repair._Reports())
    assert isinstance(claim, RepairClaimed)
    return seeded, provider, claim


def _finish(provider: Any, claim: RepairClaimed, next_at: datetime | None, report: Any = None) -> Any:
    return provider.finish_repair_resend(
        claim.event_id, claim.repair_version, claim.owner, next_at,
        report=repair._Reports() if report is None else report,
    )


def _observe(owner_engine: Engine, provider: Any, seeded: Any, expected: RepairFinishExpectation) -> RepairFinishReconciled:
    """Reconcile once and prove it wrote nothing and reported one clean release."""
    before = repair._row(owner_engine, seeded.event_id)
    reports = repair._Reports()
    result = provider.reconcile_repair_finish(expected, report=reports)
    assert result.expected == expected
    assert [row.disposition for row in reports.rows] == [CleanupDisposition.CLEAN]
    assert repair._row(owner_engine, seeded.event_id) == before
    return result


def _next_values() -> list[Any]:
    return [lambda: None, lambda: repair.LATE_PROBE + timedelta(seconds=4)]


def test_expectation_is_the_detached_identity_of_a_claim_and_its_intended_next_instant(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    _seeded, _provider, claim = _claimed(owner_engine, sessions)
    next_at = repair.LATE_PROBE + timedelta(seconds=2)
    expected = RepairFinishExpectation.from_claim(claim, next_at)
    assert expected == RepairFinishExpectation(
        claim.event_id, claim.attempt_id, claim.owner, claim.repair_version, claim.repair_count, next_at
    )
    assert not hasattr(expected, "payload_json")


@pytest.mark.parametrize(
    "change",
    [
        {"event_id": "not-a-uuid"}, {"attempt_id": None}, {"owner": ""}, {"owner": "x" * 129},
        {"repair_version": 0}, {"repair_version": True}, {"repair_count": 0},
        {"next_repair_at": datetime(2030, 1, 1)}, {"next_repair_at": "2030-01-01T00:00:00Z"},
    ],
)
def test_a_malformed_expectation_cannot_be_built(change: dict[str, Any]) -> None:
    valid = RepairFinishExpectation(uuid.uuid4(), uuid.uuid4(), "repair-a", 1, 1, None)
    with pytest.raises(ValueError):
        replace(valid, **change)


def test_reconciliation_requires_an_expectation_and_a_report_sink_before_any_session() -> None:
    def sessions() -> Session:
        raise AssertionError("no Session may be opened")

    provider = repair._provider(sessions, None)
    expected = RepairFinishExpectation(uuid.uuid4(), uuid.uuid4(), "repair-a", 1, 1, None)
    with pytest.raises(TypeError, match="cleanup report sink"):
        provider.reconcile_repair_finish(expected, report=None)  # type: ignore[arg-type]
    reports = repair._Reports()
    unknown = RepairFinishCommitUnknown(expected.event_id, 1, "08006")
    with pytest.raises(TypeError, match="RepairFinishExpectation"):
        provider.reconcile_repair_finish(unknown, report=reports)  # type: ignore[arg-type]
    assert reports.rows == []


@pytest.mark.parametrize("next_at", _next_values(), ids=["no-next", "next-set"])
@pytest.mark.parametrize("durable", [True, False], ids=["lost-response", "lost-commit"])
def test_unknown_finish_commit_is_reconciled_from_state_without_a_retry(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool, next_at: Any
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, next_at())
    restore = repair._fault_next_commit(sessions, durable=durable)
    try:
        assert isinstance(_finish(provider, claim, expected.next_repair_at), RepairFinishCommitUnknown)
    finally:
        restore()
    statements: list[str] = []

    def trace(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement.lstrip().upper())

    event.listen(sessions.kw["bind"], "before_cursor_execute", trace)
    try:
        result = _observe(owner_engine, provider, seeded, expected)
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", trace)
    assert result.observation is (
        RepairFinishObservation.OBSERVED_FINISHED if durable else RepairFinishObservation.NOT_CONFIRMED
    )
    assert result.sqlstate is None
    assert statements and not any(sql.startswith(("UPDATE", "INSERT", "DELETE")) for sql in statements)
    assert not any("FOR UPDATE" in sql for sql in statements)


def test_a_rolled_back_finish_is_not_confirmed(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    with owner_engine.connect() as holder, holder.begin():
        holder.execute(text("SELECT id FROM gpu_listings WHERE id = :id FOR UPDATE"), {"id": seeded.listing_id}).one()
        with pytest.raises(DependencyUnavailable):
            _finish(repair._provider(sessions, repair.LATE_PROBE, lock_timeout_ms=50), claim, None)
        # The read takes no row lock, so the holder cannot delay the observation.
        assert _observe(owner_engine, provider, seeded, expected).observation is RepairFinishObservation.NOT_CONFIRMED


def test_an_uncommitted_finish_is_not_confirmed_and_is_observed_once_committed(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    with owner_engine.connect() as writer:
        transaction = writer.begin()
        writer.execute(text(
            "UPDATE execution_outbox SET repair_owner = NULL, repair_lease_until = NULL WHERE event_id = :id"
        ), {"id": seeded.event_id})
        pending = provider.reconcile_repair_finish(expected, report=repair._Reports())
        transaction.commit()
    assert pending.observation is RepairFinishObservation.NOT_CONFIRMED
    assert _observe(owner_engine, provider, seeded, expected).observation is RepairFinishObservation.OBSERVED_FINISHED


@pytest.mark.parametrize("second_finished", [False, True], ids=["newer-claim", "newer-finish"])
def test_a_newer_version_supersedes_and_is_never_overwritten(
    owner_engine: Engine, sessions: sessionmaker[Session], second_finished: bool
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    assert isinstance(_finish(provider, claim, None), RepairFinished)
    newer = repair._provider(sessions, repair.LATE_PROBE, owner="repair-b")
    second = newer.claim_repair_resend(seeded.job_id, report=repair._Reports())
    assert isinstance(second, RepairClaimed)
    if second_finished:
        assert isinstance(_finish(newer, second, None), RepairFinished)
    assert _observe(owner_engine, provider, seeded, expected).observation is RepairFinishObservation.SUPERSEDED


@pytest.mark.parametrize(
    "change",
    [
        {"event_id": uuid.UUID(int=5)},
        {"attempt_id": uuid.UUID(int=5)},
        {"owner": "repair-b"},
        {"repair_version": 2},
        {"repair_count": 2},
    ],
    ids=["missing-event", "other-attempt", "other-owner-same-version", "version-behind", "other-count"],
)
def test_an_identity_that_does_not_match_the_held_fence_is_unresolved(
    owner_engine: Engine, sessions: sessionmaker[Session], change: dict[str, Any]
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = replace(RepairFinishExpectation.from_claim(claim, None), **change)
    assert _observe(owner_engine, provider, seeded, expected).observation is RepairFinishObservation.UNRESOLVED


@pytest.mark.parametrize(
    "stored,intended",
    [(lambda: None, _next_values()[1]), (_next_values()[1], lambda: None),
     (_next_values()[1], lambda: repair.LATE_PROBE + timedelta(seconds=8))],
    ids=["missing-next", "unexpected-next", "different-next"],
)
def test_a_cleared_fence_with_another_next_instant_is_unresolved(
    owner_engine: Engine, sessions: sessionmaker[Session], stored: Any, intended: Any
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    assert isinstance(_finish(provider, claim, stored()), RepairFinished)
    expected = RepairFinishExpectation.from_claim(claim, intended())
    assert _observe(owner_engine, provider, seeded, expected).observation is RepairFinishObservation.UNRESOLVED


def test_an_unavailable_read_is_unresolved_with_its_sqlstate_and_one_report(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded, _provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    reports = repair._Reports()
    with owner_engine.connect() as holder, holder.begin():
        holder.execute(text("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE"))
        result = repair._provider(sessions, repair.LATE_PROBE, lock_timeout_ms=50).reconcile_repair_finish(
            expected, report=reports
        )
    assert result == RepairFinishReconciled(expected, RepairFinishObservation.UNRESOLVED, "55P03")
    assert len(reports.rows) == 1
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_a_session_that_is_not_the_native_manager_login_resolves_nothing(
    owner_engine: Engine, native: Any
) -> None:
    seeded, provider, claim = _claimed(owner_engine, native())
    assert isinstance(_finish(provider, claim, None), RepairFinished)
    reports = repair._Reports()
    result = repair._provider(native("gpm_api_app"), repair.LATE_PROBE).reconcile_repair_finish(
        RepairFinishExpectation.from_claim(claim, None), report=reports
    )
    assert result.observation is RepairFinishObservation.UNRESOLVED
    assert len(reports.rows) == 1


@pytest.mark.parametrize("read_fails", [False, True], ids=["read-succeeded", "read-failed"])
def test_a_report_failure_withholds_the_observation_and_keeps_identity(
    owner_engine: Engine, sessions: sessionmaker[Session], read_fails: bool
) -> None:
    seeded, _provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    sink = repair._Reports(fail=True)
    with owner_engine.connect() as holder, holder.begin():
        if read_fails:
            holder.execute(text("LOCK TABLE execution_outbox IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(RepairCleanupReportDeliveryError) as failed:
            repair._provider(sessions, repair.LATE_PROBE, lock_timeout_ms=50).reconcile_repair_finish(
                expected, report=sink
            )
    assert len(sink.rows) == 1
    assert (failed.value.event_id, failed.value.attempt_id, failed.value.repair_version) == (
        claim.event_id, claim.attempt_id, claim.repair_version
    )
    assert failed.value.sqlstate == ("55P03" if read_fails else None)


@pytest.mark.parametrize("durable", [True, False], ids=["lost-response", "lost-commit"])
def test_a_finish_whose_report_failed_can_still_be_reconciled(
    owner_engine: Engine, sessions: sessionmaker[Session], durable: bool
) -> None:
    seeded, provider, claim = _claimed(owner_engine, sessions)
    expected = RepairFinishExpectation.from_claim(claim, None)
    restore = repair._fault_next_commit(sessions, durable=durable)
    try:
        with pytest.raises(RepairCleanupReportDeliveryError):
            _finish(provider, claim, None, report=repair._Reports(fail=True))
    finally:
        restore()
    assert _observe(owner_engine, provider, seeded, expected).observation is (
        RepairFinishObservation.OBSERVED_FINISHED if durable else RepairFinishObservation.NOT_CONFIRMED
    )
