"""Incident fence on the first and retry Outbox claim, and suppression (``TV3_INCIDENT_FENCE_DELTA.md`` 3.2/3.3).

``locate_due`` and ``claim_candidate`` are the split operations of ``DEC-P2A-OUTBOX-FENCE-OWNERSHIP-01``. Real
PostgreSQL, the native Manager login, the reserved provisioning login for the setter, deterministic barriers.
The Manager's loop, cursor and HTTP are not exercised.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from db_safety import TestDatabase
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.repositories.outbox_delivery import (
    Acknowledged,
    ClaimCleanupFault,
    ClaimCommitUnknown,
    ClaimSkipped,
    ClaimSkipReason,
    DueEvent,
    DueEventBatch,
    DueEventCursor,
    FencedClaim,
    FencedUpdated,
    RetryAfter,
)
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable
from phase2_pg_support import HARD_DEADLINE_AT, STARTED_AT
from test_domain_fence_allocation_postgres import hold, paused_after
from test_domain_fence_repair_postgres import worker_of
from test_ga6_provisioning_writer_postgres import (
    WORKER_HELD,
    WORKER_SHARED,
    WORKER_SHARED_WANTED,
    WORKER_WANTED,
    advisory_locks,
    backend_pid,
    wait_for_locks,
    watched,
)
from test_key_provisioning_role_postgres import provisioning_login, run
from test_outbox_delivery_postgres import (
    LEASE,
    T10,
    T11,
    Seeded,
    _delivery,
    _execution,
    _fault_next_commit,
    _row,
    _seed,
    native,
    owner_engine,
    sessions,
)
from test_outbox_delivery_report_postgres import _admit, _broken
from test_unit_of_work_report_admission_postgres import _assert_released, _drive
from test_worker_key_unique_postgres import started
from test_worker_security_hold_postgres import SET_HOLD, WORKER_LOCK
from test_worker_security_hold_writer_postgres import setter

__all__ = ["native", "owner_engine", "sessions"]

_REVOKE_FENCE = "REVOKE SELECT (security_hold) ON public.workers FROM gpm_manager_rw"
HELD = ClaimSkipped(ClaimSkipReason.SECURITY_HOLD)
NOT_DUE = ClaimSkipped(ClaimSkipReason.NOT_DUE_OR_TAKEN)
SUPPRESSED = ClaimSkipped(ClaimSkipReason.SUPPRESSED)


class Reports:
    def __init__(self) -> None:
        self.rows: list[UowCleanupReport] = []

    def __call__(self, report: UowCleanupReport) -> None:
        self.rows.append(report)

    def dispositions(self) -> list[CleanupDisposition]:
        return [row.disposition for row in self.rows]


def seed(owner: Engine, second: int = 0, **options: Any) -> Seeded:
    return _seed(owner, next_retry=STARTED_AT + timedelta(seconds=second), **options)


def locate(sessions: sessionmaker[Session], *, after: DueEventCursor | None = None, bound: int = 10, at: Any = T10) -> DueEventBatch:
    return _delivery(sessions, at).locate_due(Reports(), after=after, bound=bound)


def hint(owner: Engine, seeded: Seeded) -> DueEvent:
    """The hint ``locate_due`` would give for this row, built without asking whether it is due or held."""
    return DueEvent(
        event_id=UUID(seeded.event_id),
        attempt_id=UUID(seeded.attempt_id),
        job_id=UUID(seeded.job_id),
        worker_id=UUID(worker_of(owner, seeded)),
        next_retry_at=_row(owner, seeded.event_id)["next_retry_at"],
    )


def claim(sessions: sessionmaker[Session], candidate: DueEvent, *, at: Any = T10, **options: Any) -> Any:
    return _delivery(sessions, at, **options).claim_candidate(candidate, Reports())


def state(owner: Engine, seeded: Seeded) -> tuple[Any, ...]:
    return _row(owner, seeded.event_id), _execution(owner, seeded)


def events(batch: DueEventBatch) -> list[str]:
    return [str(candidate.event_id) for candidate in batch.candidates]


# --- locate_due: the hint ---------------------------------------------------------


def test_due_rows_are_hinted_in_due_order_with_their_binding(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    later = seed(owner_engine, 5)
    expired = seed(owner_engine, 1, state="CLAIMED", lease_owner="gone", lease_until=T10, lease_version=1)
    first = seed(owner_engine, 0)
    seed(owner_engine, 2, state="ACKED", acked_at=T10)
    seed(owner_engine, 3, state="EXHAUSTED")
    seed(owner_engine, 4, state="CLAIMED", lease_owner="busy", lease_until=T11, lease_version=1)
    seed(owner_engine, 20)  # not due at T10
    reports = Reports()

    batch = _delivery(sessions, T10).locate_due(reports, after=None, bound=10)

    assert events(batch) == [first.event_id, expired.event_id, later.event_id]
    assert batch.candidates[0] == hint(owner_engine, first)
    assert type(batch.candidates) is tuple and batch.exhausted_prefix is True
    assert batch.starting_cursor is None
    assert batch.last_inspected_cursor == DueEventCursor(STARTED_AT + timedelta(seconds=5), UUID(later.event_id))
    assert reports.dispositions() == [CleanupDisposition.CLEAN]
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_pages_advance_by_due_instant_and_event_id_without_wrapping(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    tied = sorted((seed(owner_engine, 1) for _ in range(3)), key=lambda item: UUID(item.event_id))
    last = seed(owner_engine, 2)
    wanted = [item.event_id for item in (*tied, last)]
    seen: list[str] = []
    cursor = None

    for exhausted in (False, True):
        batch = locate(sessions, after=cursor, bound=2)
        assert batch.starting_cursor == cursor and batch.exhausted_prefix is exhausted
        assert batch.cursor_after(0) == cursor
        assert batch.cursor_after(2) == batch.last_inspected_cursor
        assert batch.cursor_after(1) == DueEventCursor(batch.candidates[0].next_retry_at, batch.candidates[0].event_id)
        seen += events(batch)
        cursor = batch.cursor_after(len(batch.candidates))

    assert seen == wanted
    tail = locate(sessions, after=cursor, bound=2)
    assert (tail.candidates, tail.exhausted_prefix, tail.last_inspected_cursor) == ((), True, None)


@pytest.mark.parametrize("count", [-1, 2, True])
def test_a_cursor_position_outside_the_page_is_refused(count: Any) -> None:
    only = DueEvent(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), T10)
    batch = DueEventBatch((only,), starting_cursor=None, exhausted_prefix=True)

    with pytest.raises(ValueError):
        batch.cursor_after(count)


@pytest.mark.parametrize(
    "request_",
    [{"after": None, "bound": 0}, {"after": None, "bound": True}, {"after": (T10, uuid.uuid4()), "bound": 1}],
    ids=["zero", "bool", "raw-tuple"],
)
def test_an_invalid_hint_request_is_refused_before_any_session(
    owner_engine: Engine, sessions: sessionmaker[Session], request_: dict[str, Any]
) -> None:
    reports = Reports()

    with pytest.raises(ValueError):
        _delivery(sessions, T10).locate_due(reports, **request_)

    assert reports.rows == []


def test_held_workers_are_passed_over_before_the_bound(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = [seed(owner_engine, second) for second in range(5)]
    for item in (seeded[0], seeded[2], seeded[4]):
        hold(owner_engine, worker_of(owner_engine, item))

    page = locate(sessions, bound=1)
    rest = locate(sessions, after=page.last_inspected_cursor, bound=1)

    assert (events(page), page.exhausted_prefix) == ([seeded[1].event_id], False)
    assert (events(rest), rest.exhausted_prefix) == ([seeded[3].event_id], True)


def test_only_held_work_gives_an_exhausted_empty_page(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    hold(owner_engine, worker_of(owner_engine, seed(owner_engine)))

    batch = locate(sessions, bound=1)

    assert (batch.candidates, batch.exhausted_prefix, batch.last_inspected_cursor) == ((), True, None)


def test_a_hint_does_not_see_or_wait_for_an_uncommitted_hold(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = seed(owner_engine)
    worker_id = worker_of(owner_engine, seeded)

    with owner_engine.connect() as setting, setting.begin():
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        batch = locate(sessions)

    assert events(batch) == [seeded.event_id]


# --- claim_candidate: claim and suppression ----------------------------------------


def test_a_hinted_row_is_claimed_with_a_fenced_lease(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = seed(owner_engine)
    before, execution = state(owner_engine, seeded)
    reports = Reports()

    claimed = _delivery(sessions, T10).claim_candidate(locate(sessions).candidates[0], reports)

    assert type(claimed) is FencedClaim
    assert (str(claimed.event_id), str(claimed.attempt_id)) == (seeded.event_id, seeded.attempt_id)
    assert (claimed.owner, claimed.lease_version, claimed.delivery_attempts) == ("manager-a", 1, 0)
    assert (claimed.claimed_at, claimed.lease_until, claimed.hard_deadline_at) == (T10, T10 + LEASE, HARD_DEADLINE_AT)
    assert claimed.payload_json == before["payload"] and claimed.cleanup is Cleanup.CLEAN
    assert _row(owner_engine, seeded.event_id) == before | {
        "state": "CLAIMED", "lease_owner": "manager-a", "lease_until": T10 + LEASE, "lease_version": 1,
        "updated_at": T10,
    }
    assert _execution(owner_engine, seeded) == execution
    assert reports.dispositions() == [CleanupDisposition.CLEAN]


@pytest.mark.parametrize("terminal", ["job", "deadline"])
def test_work_that_may_no_longer_be_sent_is_suppressed(
    owner_engine: Engine, sessions: sessionmaker[Session], terminal: str
) -> None:
    seeded = seed(owner_engine, job_status="FAILED") if terminal == "job" else seed(owner_engine)
    at = T10 if terminal == "job" else HARD_DEADLINE_AT
    before, execution = state(owner_engine, seeded)

    assert claim(sessions, hint(owner_engine, seeded), at=at) == SUPPRESSED

    assert _row(owner_engine, seeded.event_id) == before | {"state": "EXHAUSTED", "updated_at": at}
    assert _execution(owner_engine, seeded) == execution


def _kind(owner: Engine, kind: str) -> tuple[Seeded, Any]:
    """A row that an unheld claim would claim or suppress."""
    if kind == "first":
        return seed(owner), T10
    if kind == "retry":
        return seed(owner, deliveries=2, lease_version=2), T10
    if kind == "takeover":
        return seed(owner, state="CLAIMED", lease_owner="gone", lease_until=T10, lease_version=1), T10
    if kind == "terminal-job":
        return seed(owner, job_status="FAILED"), T10
    return seed(owner), HARD_DEADLINE_AT


@pytest.mark.parametrize("kind", ["first", "retry", "takeover", "terminal-job", "past-deadline"])
def test_a_held_worker_gets_no_claim_and_no_suppression(
    owner_engine: Engine, sessions: sessionmaker[Session], kind: str
) -> None:
    seeded, at = _kind(owner_engine, kind)
    candidate = hint(owner_engine, seeded)
    hold(owner_engine, str(candidate.worker_id))
    before = state(owner_engine, seeded)
    reports = Reports()

    result = _delivery(sessions, at).claim_candidate(candidate, reports)

    assert result == HELD
    assert state(owner_engine, seeded) == before
    assert reports.dispositions() == [CleanupDisposition.CLEAN]
    assert sessions.kw["bind"].pool.checkedout() == 0


def test_an_unrelated_worker_still_claims(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    held, free = seed(owner_engine, 0), seed(owner_engine, 1)
    hold(owner_engine, worker_of(owner_engine, held))

    assert claim(sessions, hint(owner_engine, held)) == HELD
    assert type(claim(sessions, hint(owner_engine, free))) is FencedClaim


@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
@pytest.mark.parametrize(
    "row",
    [
        {"state": "ACKED", "acked_at": T10},
        {"state": "EXHAUSTED"},
        {"next_retry": T11},
        {"state": "CLAIMED", "lease_owner": "busy", "lease_until": T11, "lease_version": 1},
    ],
    ids=["acked", "exhausted", "not-due", "live-lease"],
)
def test_a_row_that_is_not_due_is_skipped_whether_or_not_the_worker_is_held(
    owner_engine: Engine, sessions: sessionmaker[Session], row: dict[str, Any], held: bool
) -> None:
    seeded = _seed(owner_engine, **row)
    candidate = hint(owner_engine, seeded)
    if held:
        hold(owner_engine, str(candidate.worker_id))
    before = state(owner_engine, seeded)

    assert claim(sessions, candidate) == NOT_DUE
    assert state(owner_engine, seeded) == before


def test_a_row_locked_by_someone_else_is_skipped_without_waiting(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = seed(owner_engine)
    candidate = hint(owner_engine, seeded)
    hold(owner_engine, str(candidate.worker_id))

    with owner_engine.connect() as holder, holder.begin():
        holder.execute(
            text("SELECT 1 FROM execution_outbox WHERE event_id = :id FOR UPDATE"), {"id": seeded.event_id}
        )
        assert claim(sessions, candidate, lock_timeout_ms=200) == NOT_DUE


@pytest.mark.parametrize("field", ["event_id", "attempt_id", "job_id", "worker_id"])
def test_a_hint_whose_binding_is_not_the_rows_writes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session], field: str
) -> None:
    seeded, other = seed(owner_engine, 0), seed(owner_engine, 1)
    stale = replace(hint(owner_engine, seeded), **{field: getattr(hint(owner_engine, other), field)})
    before = state(owner_engine, seeded), state(owner_engine, other)

    assert claim(sessions, stale) == NOT_DUE
    assert (state(owner_engine, seeded), state(owner_engine, other)) == before


def test_a_foreign_hint_object_is_refused_before_any_session(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    reports = Reports()

    with pytest.raises(TypeError):
        _delivery(sessions, T10).claim_candidate(object(), reports)

    assert reports.rows == []


def test_a_claim_taken_before_the_hold_is_still_settled_while_held(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    acked, retried = seed(owner_engine, 0), seed(owner_engine, 1)
    first, second = (claim(sessions, hint(owner_engine, item)) for item in (acked, retried))
    for item in (acked, retried):
        hold(owner_engine, worker_of(owner_engine, item))

    delivery = _delivery(sessions, T11)

    assert type(delivery.settle(first, Acknowledged())) is FencedUpdated
    assert type(delivery.settle(second, RetryAfter(timedelta(seconds=1)))) is FencedUpdated
    assert _row(owner_engine, acked.event_id)["state"] == "ACKED"
    assert _row(owner_engine, retried.event_id)["delivery_attempts"] == 1


# --- statement order, fail closed and COMMIT --------------------------------------


@pytest.mark.parametrize("job_status", ["RUNNING", "FAILED"], ids=["claim", "suppression"])
def test_the_worker_lock_comes_first_and_the_fence_is_read_later_before_the_write(
    owner_engine: Engine, sessions: sessionmaker[Session], job_status: str
) -> None:
    candidate = hint(owner_engine, seed(owner_engine, job_status=job_status))
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(sessions.kw["bind"], "before_cursor_execute", record)
    try:
        claim(sessions, candidate)
    finally:
        event.remove(sessions.kw["bind"], "before_cursor_execute", record)

    def first(predicate: Callable[[str], bool]) -> int:
        found = [index for index, statement in enumerate(statements) if predicate(statement)]
        assert found, statements
        return found[0]

    lock = first(lambda s: "pg_advisory_xact_lock_shared" in s)
    row_lock = first(lambda s: "FOR UPDATE" in s)
    fence = first(lambda s: "security_hold" in s)
    write = first(lambda s: s.lstrip().startswith("UPDATE"))
    assert "security_hold" not in statements[lock]
    assert lock < row_lock < fence < write


def test_an_unreadable_fence_fails_closed(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    seeded = seed(owner_engine)
    candidate = hint(owner_engine, seeded)
    run(owner_engine, _REVOKE_FENCE)
    before = state(owner_engine, seeded)

    for call in (
        lambda delivery, reports: delivery.claim_candidate(candidate, reports),
        lambda delivery, reports: delivery.locate_due(reports, after=None, bound=1),
    ):
        reports = Reports()
        with pytest.raises(DependencyUnavailable) as caught:
            call(_delivery(sessions, T10), reports)
        assert caught.value.sqlstate == "42501"
        assert len(reports.rows) == 1

    assert state(owner_engine, seeded) == before


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
@pytest.mark.parametrize("job_status", ["RUNNING", "FAILED"], ids=["claim", "suppression"])
def test_an_unknown_commit_hands_out_nothing_and_is_not_repeated(
    owner_engine: Engine, native: Callable[..., sessionmaker[Session]], job_status: str, durable: bool
) -> None:
    seeded = seed(owner_engine, job_status=job_status)
    candidate = hint(owner_engine, seeded)
    sessions = native()
    written = "CLAIMED" if job_status == "RUNNING" else "EXHAUSTED"
    restore = _fault_next_commit(sessions, durable=durable)
    try:
        with pytest.raises(ClaimCommitUnknown):
            claim(sessions, candidate)
    finally:
        restore()

    assert _row(owner_engine, seeded.event_id)["state"] == (written if durable else "PENDING")


def test_a_suppression_with_an_unclean_release_is_a_fault(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = seed(owner_engine, job_status="FAILED")

    with pytest.raises(ClaimCleanupFault):
        claim(_broken(sessions), hint(owner_engine, seeded))

    assert _row(owner_engine, seeded.event_id)["state"] == "EXHAUSTED"


# --- the hold setter ---------------------------------------------------------------


def test_a_claim_queued_behind_the_uncommitted_setter_reads_the_committed_hold(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase
) -> None:
    seeded = seed(owner_engine)
    candidate, unused_key = hint(owner_engine, seeded), uuid.uuid4()
    worker_id = str(candidate.worker_id)
    before = state(owner_engine, seeded)

    with provisioning_login(owner_engine, test_database) as login, login.connect() as setting:
        transaction = setting.begin()
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": worker_id})
        assert setting.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one()
        setter_pid = backend_pid(setting)
        assert advisory_locks(owner_engine, setter_pid, worker_id=worker_id, key_id=unused_key) == {WORKER_HELD}
        with watched(sessions.kw["bind"]) as calling:
            thread, result = started(lambda: claim(sessions, candidate, lock_timeout_ms=20_000))
            wait_for_locks(
                owner_engine, calling.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_SHARED_WANTED}, blockers={setter_pid},
            )
        assert not result
        transaction.commit()
        thread.join(20)

    assert result[0] == HELD
    assert state(owner_engine, seeded) == before


def test_a_setter_queued_behind_the_claim_commits_after_it(
    owner_engine: Engine, sessions: sessionmaker[Session], test_database: TestDatabase
) -> None:
    candidate, unused_key = hint(owner_engine, seed(owner_engine)), uuid.uuid4()
    worker_id = str(candidate.worker_id)
    engine = sessions.kw["bind"]

    with provisioning_login(owner_engine, test_database) as login:
        with paused_after(engine, "security_hold") as (holding, release, pids), watched(login) as queued:
            calling, outcome = started(lambda: claim(sessions, candidate))
            assert holding.wait(15)
            assert advisory_locks(owner_engine, pids[0], worker_id=worker_id, key_id=unused_key) == {WORKER_SHARED}
            setting, held = started(lambda: setter(login.connect).set_hold(candidate.worker_id, expected_version=0))
            wait_for_locks(
                owner_engine, queued.wait(), worker_id=worker_id, key_id=unused_key,
                locks={WORKER_WANTED}, blockers={pids[0]},
            )
            assert not held and not outcome
            release.set()
            calling.join(20)
            setting.join(20)

    assert type(outcome[0]) is FencedClaim, outcome[0]
    assert not isinstance(held[0], BaseException), held[0]


def test_a_claim_that_cannot_get_the_worker_lock_in_time_is_skipped_and_writes_nothing(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = seed(owner_engine)
    candidate = hint(owner_engine, seeded)
    before = state(owner_engine, seeded)
    reports = Reports()

    with owner_engine.connect() as setting, setting.begin():
        setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": str(candidate.worker_id)})
        result = _delivery(sessions, T10, lock_timeout_ms=200).claim_candidate(candidate, reports)

    assert result == NOT_DUE
    assert state(owner_engine, seeded) == before
    assert reports.dispositions() == [CleanupDisposition.CLEAN]


def test_a_55p03_during_outbox_update_is_not_a_worker_lock_skip(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seeded = seed(owner_engine)
    candidate = hint(owner_engine, seeded)
    before = state(owner_engine, seeded)
    lock_key = uuid.uuid4().int & 0x7FFF_FFFF_FFFF_FFFF
    suffix = uuid.uuid4().hex
    function_name = f"r201_outbox_update_lock_{suffix}"
    trigger_name = f"r201_outbox_update_lock_{suffix}"
    reports = Reports()

    with owner_engine.begin() as setup:
        setup.execute(
            text(
                f"CREATE FUNCTION public.{function_name}() RETURNS trigger "
                f"LANGUAGE plpgsql AS $trigger$ BEGIN "
                f"PERFORM pg_advisory_xact_lock({lock_key}); RETURN NEW; END $trigger$"
            )
        )
        setup.execute(
            text(
                f"CREATE TRIGGER {trigger_name} BEFORE UPDATE ON public.execution_outbox "
                f"FOR EACH ROW EXECUTE FUNCTION public.{function_name}()"
            )
        )

    try:
        with owner_engine.connect() as blocker, blocker.begin():
            blocker.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
            with pytest.raises(DependencyUnavailable) as caught:
                _delivery(sessions, T10, lock_timeout_ms=200).claim_candidate(candidate, reports)
    finally:
        with owner_engine.begin() as setup:
            setup.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name} ON public.execution_outbox"))
            setup.execute(text(f"DROP FUNCTION IF EXISTS public.{function_name}()"))

    assert caught.value.sqlstate == "55P03"
    assert caught.value.uow_cleanup is Cleanup.CLEAN
    assert reports.dispositions() == [CleanupDisposition.CLEAN]
    assert state(owner_engine, seeded) == before


@pytest.mark.parametrize("path", ["claim", "held", "suppression", "busy-lock", "hint"])
def test_a_report_its_sink_does_not_accept_gives_no_answer(
    owner_engine: Engine, sessions: sessionmaker[Session], path: str
) -> None:
    seeded = seed(owner_engine, job_status="FAILED" if path == "suppression" else "RUNNING")
    candidate = hint(owner_engine, seeded)
    if path == "held":
        hold(owner_engine, str(candidate.worker_id))
    delivery = _delivery(sessions, T10, lock_timeout_ms=200)

    def refuse(_report: UowCleanupReport) -> None:
        raise RuntimeError("injected sink fault")

    with owner_engine.connect() as setting, setting.begin():
        if path == "busy-lock":
            setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": str(candidate.worker_id)})
        with pytest.raises(ClaimCleanupFault) as caught:
            if path == "hint":
                delivery.locate_due(refuse, after=None, bound=1)
            else:
                delivery.claim_candidate(candidate, refuse)

    assert caught.value.uow_cleanup is Cleanup.UNRESOLVED
    written = {"claim": "CLAIMED", "suppression": "EXHAUSTED"}.get(path, "PENDING")
    assert _row(owner_engine, seeded.event_id)["state"] == written


def test_a_new_engine_sees_the_hold(owner_engine: Engine, sessions: sessionmaker[Session]) -> None:
    candidate = hint(owner_engine, seed(owner_engine))
    hold(owner_engine, str(candidate.worker_id))
    fresh = create_engine(sessions.kw["bind"].url)
    try:
        assert claim(sessionmaker(fresh), candidate) == HELD
    finally:
        fresh.dispose()


# --- the Manager's calling convention ---------------------------------------------


def test_both_operations_are_native_submit_db_operations(
    owner_engine: Engine, sessions: sessionmaker[Session]
) -> None:
    seed(owner_engine)
    reports: list[UowCleanupReport] = []
    delivery = _delivery(sessions, T10)

    async def scenario(admission: Any) -> None:
        batch, error = await _admit(
            admission, reports, lambda report: delivery.locate_due(report, after=None, bound=1)
        )
        assert error is None and len(batch.candidates) == 1
        _assert_released(admission)
        claimed, error = await _admit(
            admission, reports, lambda report: delivery.claim_candidate(batch.candidates[0], report)
        )
        assert error is None and type(claimed) is FencedClaim
        _assert_released(admission)

    _drive(scenario)
    assert [report.disposition for report in reports] == [CleanupDisposition.CLEAN] * 2


def test_the_skip_answer_is_what_the_consumer_recognises() -> None:
    assert (ClaimSkipped.__module__, ClaimSkipped.__name__) == (
        "gpu_marketplace.repositories.outbox_delivery", "ClaimSkipped",
    )
    assert [isinstance(reason, str) and str(reason) for reason in ClaimSkipReason] == [
        "SECURITY_HOLD", "NOT_DUE_OR_TAKEN", "SUPPRESSED",
    ]
