"""Native ``gpm_api_app`` PostgreSQL proofs for the Inbox ingress provider (TV2-P2B-12).

Needs the disposable cluster of ``db_safety.py`` and the R2 grants (``0007_phase2b_r2_grants``).
The provider logs in as the native API role; the cluster owner only seeds, observes and injects
faults. ``received_at`` cannot be injected, so deadline cases move the deadline instead
(T-D2 b/c). Nothing here mounts a route or verifies a signature.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.repositories.result_ingress import PostgresResultIngress
from gpu_marketplace.result_ingress.ports import (
    Collision,
    CommitOutcomeUnknown,
    DependencyUnavailable,
    ExactDuplicate,
    Ineligible,
    IneligibleReason,
    Stored,
    UntrustedContext,
)
from phase2_pg_support import insert_attempt, seed_phase1
from role_credentials import RUNTIME_LOGIN_ROLES, restored_login_role_credentials
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from test_callback_route_handler import build, payload_dict, post
from service_token_fixtures import new_service_token

APPLICATION = "gpm-p2b12-ingress"
WAIT_SECONDS = 20.0

UNBOUND = Ineligible(IneligibleReason.UNBOUND)
NOT_RUNNING = Ineligible(IneligibleReason.NOT_RUNNING)
LATE = Ineligible(IneligibleReason.LATE)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture
def native(owner: Engine, test_database: Any) -> Iterator[dict[str, sessionmaker[Session]]]:
    """Session factories that really log in as the runtime roles (no SET ROLE)."""
    with restored_login_role_credentials(owner):
        engines: list[Engine] = []
        factories: dict[str, sessionmaker[Session]] = {}
        try:
            for role in RUNTIME_LOGIN_ROLES:
                password = secrets.token_hex(16)
                with owner.begin() as connection:
                    connection.exec_driver_sql(f"ALTER ROLE {role} PASSWORD '{password}'")
                url = make_url(test_database.url).set(username=role, password=password)
                engine = create_engine(
                    url.render_as_string(hide_password=False),
                    connect_args={"application_name": APPLICATION, "connect_timeout": 5},
                    pool_size=8,
                )
                engines.append(engine)
                factories[role] = sessionmaker(engine)
            yield factories
        finally:
            for engine in engines:
                engine.dispose()


@pytest.fixture
def api(native: dict[str, sessionmaker[Session]]) -> sessionmaker[Session]:
    return native["gpm_api_app"]


def _provider(
    sessions: Callable[[], Session], *, lock_timeout_ms: int = 15_000
) -> PostgresResultIngress:
    return PostgresResultIngress(
        sessions, lock_timeout_ms=lock_timeout_ms, statement_timeout_ms=30_000
    )


@dataclass(frozen=True)
class Case:
    """One seeded Job with an attempt (unless QUEUED) and one candidate receipt for it."""

    ctx: UntrustedContext
    listing: UUID
    raw: bytes
    deadline: datetime

    def send(self, provider: PostgresResultIngress, **changes: Any) -> Any:
        case = replace(self, **changes)
        return provider.ingest_signed_result(case.raw, case.ctx, case.listing)


def _raw(result_id: UUID) -> bytes:
    # Opaque to the provider. Whitespace and key order must survive byte for byte.
    return b'\n {"result_id" : "' + str(result_id).encode() + b'",\r\n "z":1,"a":2}  '


def _seed(
    owner: Engine,
    *,
    status: str = "RUNNING",
    deadline_in: timedelta = timedelta(hours=1),
    attempt: bool = True,
) -> Case:
    with owner.begin() as connection:
        cancelled = status == "CANCELLED"  # a cancelled Job never ran, so it has no started_at
        seed = seed_phase1(connection, status="QUEUED" if cancelled else status)
        if cancelled:
            connection.execute(
                text("UPDATE jobs SET status = 'CANCELLED', terminal_at = clock_timestamp() WHERE id = :id"),
                {"id": seed.job_id},
            )
        now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
        deadline = now + deadline_in
        attempt_id = str(uuid4())
        if attempt:
            finish = deadline - timedelta(seconds=120)
            insert_attempt(
                connection,
                seed.job_id,
                attempt_id,
                started=finish - timedelta(seconds=60),
                finish=finish,
                hard=deadline,
            )
    result_id = uuid4()
    ctx = UntrustedContext(result_id, UUID(seed.job_id), UUID(attempt_id), UUID(seed.worker_id))
    return Case(ctx, UUID(seed.listing_id), _raw(result_id), deadline)


def _inbox(owner: Engine) -> list[Any]:
    with owner.connect() as connection:
        return list(connection.execute(text("SELECT * FROM result_inbox ORDER BY received_at, id")))


def _counts(owner: Engine) -> dict[str, int]:
    tables = (
        "jobs",
        "execution_attempts",
        "allocations",
        "execution_outbox",
        "signed_results",
        "job_reputation_contributions",
        "worker_reputation_aggregates",
        "audit_events",
    )
    with owner.connect() as connection:
        return {t: connection.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


def _finish_job(owner: Engine, job_id: UUID) -> None:
    with owner.begin() as connection:
        connection.execute(
            text("UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :id"),
            {"id": job_id},
        )


def _statements(sessions: sessionmaker[Session]) -> list[str]:
    seen: list[str] = []
    event.listen(
        sessions.kw["bind"],
        "before_cursor_execute",
        lambda _c, _cur, statement, *_rest: seen.append(" ".join(statement.split())),
    )
    return seen


def _inserts(statements: list[str]) -> list[str]:
    return [s for s in statements if s.upper().startswith("INSERT INTO RESULT_INBOX")]


def _idle(sessions: sessionmaker[Session]) -> int:
    return sessions.kw["bind"].pool.checkedout()


# -- sequential outcomes --------------------------------------------------------------


def test_a_new_on_time_receipt_is_stored_with_its_original_bytes_and_database_time(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    before = _counts(owner)
    statements = _statements(api)

    outcome = case.send(_provider(api))

    (row,) = _inbox(owner)
    assert outcome == Stored(row.id, row.received_at)
    assert bytes(row.original_envelope_raw) == case.raw
    assert bytes(row.envelope_sha256) == hashlib.sha256(case.raw).digest()
    assert row.result_id == case.ctx.result_id
    assert (row.claimed_job_id, row.claimed_attempt_id) == (case.ctx.job_id, case.ctx.attempt_id)
    assert (row.bound_job_id, row.bound_attempt_id) == (case.ctx.job_id, case.ctx.attempt_id)
    assert (row.state, row.rejection_code, row.processed_at) == ("PENDING", None, None)
    assert row.received_at < case.deadline
    assert _counts(owner) == before  # ingress has no business effect
    assert _idle(api) == 0

    (insert,) = _inserts(statements)
    assert " ON CONFLICT DO NOTHING RETURNING id, received_at" in insert
    columns = re.search(r"result_inbox \((.*?)\)", insert).group(1)  # type: ignore[union-attr]
    assert columns.split(", ") == [
        "result_id",
        "claimed_job_id",
        "claimed_attempt_id",
        "bound_job_id",
        "bound_attempt_id",
        "original_envelope_raw",
        "envelope_sha256",
    ]
    reads = [s for s in statements if s.startswith("SELECT") and "result_inbox" in s]
    assert reads and not any("original_envelope_raw" in s or "*" in s for s in reads)


def test_the_listing_is_locked_before_the_job(owner: Engine, api: sessionmaker[Session]) -> None:
    case = _seed(owner)
    statements = _statements(api)

    case.send(_provider(api))

    locks = [s for s in statements if "FOR UPDATE" in s]
    assert ["gpu_listings" in locks[0], "FROM jobs" in locks[1], len(locks)] == [True, True, 2]
    probe = next(i for i, s in enumerate(statements) if "FROM result_inbox" in s)
    assert statements.index(locks[1]) < probe < statements.index(_inserts(statements)[0])


@pytest.mark.parametrize("terminal", [False, True], ids=["running", "after-terminal"])
def test_an_exact_replay_is_a_duplicate_and_changes_nothing(
    owner: Engine, api: sessionmaker[Session], terminal: bool
) -> None:
    case = _seed(owner)
    provider = _provider(api)
    assert isinstance(case.send(provider), Stored)
    if terminal:
        _finish_job(owner, case.ctx.job_id)
    (first,) = _inbox(owner)
    before = _counts(owner)
    statements = _statements(api)

    assert case.send(provider) == ExactDuplicate()

    assert _inbox(owner) == [first]
    assert _counts(owner) == before
    assert _inserts(statements) == []


def test_a_retained_duplicate_is_accepted_even_after_the_deadline(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner, deadline_in=timedelta(seconds=1.5))
    provider = _provider(api)
    assert isinstance(case.send(provider), Stored)
    _wait_for_database_time(owner, case.deadline)

    assert case.send(provider) == ExactDuplicate()
    assert case.send(provider, raw=case.raw + b" ") == Collision()


def test_other_bytes_under_a_retained_result_id_collide_and_overwrite_nothing(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    provider = _provider(api)
    case.send(provider)
    (first,) = _inbox(owner)

    assert case.send(provider, raw=case.raw + b" ") == Collision()
    _finish_job(owner, case.ctx.job_id)
    assert case.send(provider, raw=case.raw + b" ") == Collision()

    assert _inbox(owner) == [first]


@pytest.mark.parametrize("claim", ["other-job", "unknown-job", "wrong-worker", "wrong-listing", "wrong-attempt"])
def test_another_context_under_a_retained_result_id_collides(
    owner: Engine, api: sessionmaker[Session], claim: str
) -> None:
    case, other = _seed(owner), _seed(owner)
    provider = _provider(api)
    case.send(provider)
    (first,) = _inbox(owner)
    ctx, listing = case.ctx, case.listing
    if claim == "other-job":
        ctx, listing = replace(other.ctx, result_id=ctx.result_id), other.listing
    elif claim == "unknown-job":
        ctx = replace(ctx, job_id=uuid4())
    elif claim == "wrong-worker":
        ctx = replace(ctx, worker_id=uuid4())
    elif claim == "wrong-listing":
        listing = uuid4()
    else:
        ctx = replace(ctx, attempt_id=uuid4())

    assert case.send(provider, ctx=ctx, listing=listing) == Collision()

    assert _inbox(owner) == [first]


@pytest.mark.parametrize("claim", ["unknown-job", "wrong-worker", "wrong-listing", "wrong-attempt", "other-attempt"])
def test_a_claim_that_does_not_bind_is_unbound_and_stores_nothing(
    owner: Engine, api: sessionmaker[Session], claim: str
) -> None:
    case, other = _seed(owner), _seed(owner)
    ctx, listing = case.ctx, case.listing
    if claim == "unknown-job":
        ctx = replace(ctx, job_id=uuid4())
    elif claim == "wrong-worker":
        ctx = replace(ctx, worker_id=other.ctx.worker_id)
    elif claim == "wrong-listing":
        listing = other.listing
    elif claim == "wrong-attempt":
        ctx = replace(ctx, attempt_id=uuid4())
    else:
        ctx = replace(ctx, attempt_id=other.ctx.attempt_id)

    assert case.send(_provider(api), ctx=ctx, listing=listing) == UNBOUND

    assert _inbox(owner) == []


@pytest.mark.parametrize("status", ["QUEUED", "CANCELLED"])
def test_a_job_without_an_attempt_cannot_be_bound(
    owner: Engine, api: sessionmaker[Session], status: str
) -> None:
    case = _seed(owner, status=status, attempt=False)

    assert case.send(_provider(api)) == UNBOUND
    assert _inbox(owner) == []


@pytest.mark.parametrize("status", ["COMPLETED", "FAILED"])
def test_a_new_receipt_for_a_terminal_job_is_not_acceptable(
    owner: Engine, api: sessionmaker[Session], status: str
) -> None:
    case = _seed(owner, status=status)

    assert case.send(_provider(api)) == NOT_RUNNING
    assert _inbox(owner) == []


def test_a_new_receipt_after_the_deadline_is_late_and_stores_nothing(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner, deadline_in=timedelta(seconds=-1))

    assert case.send(_provider(api)) == LATE
    assert _inbox(owner) == []
    assert _idle(api) == 0


# -- locks, time and concurrency ------------------------------------------------------


def _blocked(owner: Engine) -> int:
    with owner.connect() as connection:
        return connection.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE application_name = :name AND wait_event_type = 'Lock'"
            ),
            {"name": APPLICATION},
        ).scalar_one()


def _wait_until(condition: Callable[[], bool], *futures: Future[Any]) -> None:
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        for future in futures:
            if future.done():
                raise AssertionError(f"finished before the expected state: {future.result()!r}")
        assert time.monotonic() < deadline, "the expected state was never reached"
        time.sleep(0.01)


def _wait_for_database_time(owner: Engine, instant: datetime) -> None:
    with owner.connect() as connection:
        connection.execute(
            text("SELECT pg_sleep(GREATEST(extract(epoch FROM (:t - clock_timestamp())), 0) + 0.05)"),
            {"t": instant},
        )


def _lock(connection: Connection, table: str, row_id: UUID, suffix: str = "") -> None:
    connection.execute(text(f"SELECT id FROM {table} WHERE id = :id FOR UPDATE {suffix}"), {"id": row_id})


def test_ingress_waits_on_the_listing_before_it_touches_the_job(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    with ThreadPoolExecutor(1) as pool:
        with owner.connect() as holder, holder.begin():
            _lock(holder, "gpu_listings", case.listing)
            waiting = pool.submit(case.send, _provider(api))
            _wait_until(lambda: _blocked(owner) == 1, waiting)
            _lock(holder, "jobs", case.ctx.job_id, "NOWAIT")  # not held by the waiting ingress
        assert isinstance(waiting.result(WAIT_SECONDS), Stored)


@pytest.mark.parametrize(
    ("deadline_in", "crosses"), [(timedelta(seconds=2), True), (timedelta(hours=1), False)]
)
def test_the_deadline_is_judged_with_the_time_taken_after_the_job_lock(
    owner: Engine, api: sessionmaker[Session], deadline_in: timedelta, crosses: bool
) -> None:
    case = _seed(owner, deadline_in=deadline_in)
    with ThreadPoolExecutor(1) as pool:
        with owner.connect() as holder, holder.begin():
            _lock(holder, "jobs", case.ctx.job_id)
            sent_at = holder.execute(text("SELECT clock_timestamp()")).scalar_one()
            assert sent_at < case.deadline
            waiting = pool.submit(case.send, _provider(api))
            _wait_until(lambda: _blocked(owner) == 1, waiting)
            if crosses:
                holder.execute(
                    text("SELECT pg_sleep(GREATEST(extract(epoch FROM (:t - clock_timestamp())), 0) + 0.05)"),
                    {"t": case.deadline},
                )
            released_after = holder.execute(text("SELECT clock_timestamp()")).scalar_one()
        outcome = waiting.result(WAIT_SECONDS)

    if crosses:
        assert outcome == LATE
        assert _inbox(owner) == []
    else:
        assert isinstance(outcome, Stored)
        assert released_after < outcome.received_at < case.deadline


def test_no_receipt_is_ever_acknowledged_with_a_late_stored_time(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    """P2B-DRT-17 sweep: either answer is legal; ``Stored`` at or after the deadline is not."""
    provider = _provider(api)
    for step in range(60):
        case = _seed(owner, deadline_in=timedelta(milliseconds=step))
        outcome = case.send(provider)
        rows = [row for row in _inbox(owner) if row.result_id == case.ctx.result_id]
        if isinstance(outcome, Stored):
            assert outcome.received_at < case.deadline
            assert [row.received_at for row in rows] == [outcome.received_at]
        else:
            assert outcome == LATE
            assert rows == []


@pytest.mark.parametrize("order", ["original-first", "changed-first", "identical"])
def test_two_callbacks_for_one_job_serialize_on_its_locks(
    owner: Engine, api: sessionmaker[Session], order: str
) -> None:
    case = _seed(owner)
    changed = case.raw + b"\n"
    first, second = {
        "original-first": (case.raw, changed),
        "changed-first": (changed, case.raw),
        "identical": (case.raw, case.raw),
    }[order]
    provider = _provider(api)
    with ThreadPoolExecutor(2) as pool:
        with owner.connect() as holder, holder.begin():
            _lock(holder, "jobs", case.ctx.job_id)
            one = pool.submit(case.send, provider, raw=first)
            _wait_until(lambda: _blocked(owner) == 1, one)
            two = pool.submit(case.send, provider, raw=second)
            _wait_until(lambda: _blocked(owner) == 2, one, two)
        winner, loser = one.result(WAIT_SECONDS), two.result(WAIT_SECONDS)

    (row,) = _inbox(owner)
    assert winner == Stored(row.id, row.received_at)
    assert loser == (ExactDuplicate() if order == "identical" else Collision())
    assert bytes(row.original_envelope_raw) == first
    assert _idle(api) == 0


def _with_commit(
    sessions: sessionmaker[Session], replacement: Callable[[Session, Callable[[], None]], None]
) -> Callable[[], Session]:
    """The first Session of this factory commits through ``replacement``; later ones are normal."""
    made: list[Session] = []

    def make() -> Session:
        session = sessions()
        if not made:
            real = session.commit
            session.commit = lambda: replacement(session, real)  # type: ignore[method-assign]
        made.append(session)
        return session

    return make


@pytest.mark.parametrize("first_job", [0, 1], ids=["a-then-b", "b-then-a"])
@pytest.mark.parametrize("winner_commits", [True, False], ids=["winner-commits", "winner-rolls-back"])
def test_one_result_id_for_two_jobs_is_arbitrated_by_the_unique_index(
    owner: Engine, api: sessionmaker[Session], first_job: int, winner_commits: bool
) -> None:
    cases = [_seed(owner), _seed(owner)]
    shared = cases[0].ctx.result_id
    cases[1] = replace(cases[1], ctx=replace(cases[1].ctx, result_id=shared), raw=_raw(shared) + b"b")
    winner, loser = cases[first_job], cases[1 - first_job]
    inserted, release, overtaken = threading.Event(), threading.Event(), threading.Event()

    def held_commit(session: Session, commit: Callable[[], None]) -> None:
        inserted.set()
        assert release.wait(WAIT_SECONDS)
        if winner_commits:
            commit()
        else:
            session.rollback()
            assert overtaken.wait(WAIT_SECONDS)  # reconcile only after the loser has committed
            raise ConnectionError("injected: the winner never committed")

    statements = _statements(api)
    with ThreadPoolExecutor(2) as pool:
        try:
            one = pool.submit(winner.send, _provider(_with_commit(api, held_commit)))
            assert inserted.wait(WAIT_SECONDS)
            two = pool.submit(loser.send, _provider(api))
            _wait_until(lambda: _blocked(owner) == 1, two)  # waits on the uncommitted index entry
        finally:
            release.set()
        if winner_commits:
            assert isinstance(one.result(WAIT_SECONDS), Stored)
            assert two.result(WAIT_SECONDS) == Collision()
            stored = winner
        else:
            assert isinstance(two.result(WAIT_SECONDS), Stored)
            overtaken.set()
            assert one.result(WAIT_SECONDS) == Collision()  # durable evidence is the loser's
            stored = loser

    (row,) = _inbox(owner)
    assert (row.bound_job_id, bytes(row.original_envelope_raw)) == (stored.ctx.job_id, stored.raw)
    assert len(_inserts(statements)) == 2  # one per caller, never a reinsert
    assert _idle(api) == 0


# -- identity, dependency faults and COMMIT outcomes ----------------------------------


@pytest.mark.parametrize("login", ["manager", "owner"])
def test_no_other_login_can_ingest(
    owner: Engine, native: dict[str, sessionmaker[Session]], login: str
) -> None:
    case = _seed(owner)
    sessions = native["gpm_manager_app"] if login == "manager" else sessionmaker(owner)

    with pytest.raises(DependencyUnavailable):
        case.send(_provider(sessions))

    assert _inbox(owner) == []


def test_a_lock_timeout_is_a_dependency_failure(owner: Engine, api: sessionmaker[Session]) -> None:
    case = _seed(owner)
    with owner.connect() as holder, holder.begin():
        _lock(holder, "jobs", case.ctx.job_id)
        with pytest.raises(DependencyUnavailable):
            case.send(_provider(api, lock_timeout_ms=200))

    assert _inbox(owner) == []
    assert _idle(api) == 0


def test_a_conflict_on_an_unexpected_index_is_never_acknowledged(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    """The targetless form swallows any unique conflict; the empty probe must fail closed."""
    case, other = _seed(owner), _seed(owner)
    provider = _provider(api)
    case.send(provider)
    with owner.begin() as connection:
        connection.execute(text("CREATE UNIQUE INDEX uq_injected ON result_inbox (envelope_sha256)"))

    with pytest.raises(DependencyUnavailable):
        other.send(provider, raw=case.raw)

    assert len(_inbox(owner)) == 1


def _on_commit(owner: Engine, body: str) -> None:
    """A deferred trigger on the disposable database: ``body`` runs while COMMIT is processed."""
    with owner.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION fn_injected_commit_fault() RETURNS trigger LANGUAGE plpgsql "
                f"AS $$ BEGIN {body}; RETURN NULL; END $$"
            )
        )
        connection.execute(
            text(
                "CREATE CONSTRAINT TRIGGER trg_injected_commit_fault AFTER INSERT ON result_inbox "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION fn_injected_commit_fault()"
            )
        )


def test_a_commit_that_postgresql_refuses_is_unavailable_and_not_resent(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    _on_commit(owner, "RAISE EXCEPTION USING ERRCODE = 'integrity_constraint_violation'")
    statements = _statements(api)

    with pytest.raises(DependencyUnavailable):
        case.send(_provider(api))

    assert _inbox(owner) == []
    assert len(_inserts(statements)) == 1
    assert not any("WHERE result_id" in s for s in statements[statements.index(_inserts(statements)[0]) :])
    assert _idle(api) == 0


def test_a_backend_lost_during_commit_stays_unknown_when_nothing_is_durable(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    _on_commit(owner, "PERFORM pg_terminate_backend(pg_backend_pid()); PERFORM pg_sleep(5)")
    statements = _statements(api)

    with pytest.raises(CommitOutcomeUnknown):
        case.send(_provider(api))

    assert _inbox(owner) == []
    (insert,) = _inserts(statements)
    after = statements[statements.index(insert) + 1 :]
    assert sum("WHERE result_id" in s for s in after) == 1  # reconciled by one read, nothing resent
    assert _idle(api) == 0


def test_a_lost_acknowledgement_of_a_durable_commit_is_reconciled_to_stored(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)

    def lose_the_answer(_session: Session, commit: Callable[[], None]) -> None:
        commit()
        raise ConnectionError("injected: the COMMIT answer was lost")

    statements = _statements(api)
    outcome = case.send(_provider(_with_commit(api, lose_the_answer)))

    (row,) = _inbox(owner)
    assert outcome == Stored(row.id, row.received_at)
    assert len(_inserts(statements)) == 1
    assert _idle(api) == 0


@pytest.mark.parametrize(("suffix", "expected"), [(b"", ExactDuplicate()), (b"!", Collision())])
def test_an_unknown_commit_that_finds_another_row_reports_that_row_honestly(
    owner: Engine, api: sessionmaker[Session], suffix: bytes, expected: object
) -> None:
    """Ours never landed; the sender's other delivery did. Never ``Stored`` from intent."""
    case = _seed(owner)

    def overtaken(session: Session, _commit: Callable[[], None]) -> None:
        session.rollback()
        assert isinstance(case.send(_provider(api), raw=case.raw + suffix), Stored)
        raise ConnectionError("injected: outcome unknown")

    assert case.send(_provider(_with_commit(api, overtaken))) == expected
    (row,) = _inbox(owner)
    assert bytes(row.original_envelope_raw) == case.raw + suffix


def test_a_close_fault_after_a_real_commit_keeps_the_stored_answer(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    held: list[Session] = []

    def commit_then_break_close(session: Session, commit: Callable[[], None]) -> None:
        commit()
        real_close = session.close

        def close() -> None:
            real_close()
            raise RuntimeError("injected close fault")

        session.close = close  # type: ignore[method-assign]
        held.append(session)

    outcome = case.send(_provider(_with_commit(api, commit_then_break_close)))

    (row,) = _inbox(owner)
    assert outcome == Stored(row.id, row.received_at)
    assert held and _idle(api) == 0


# -- authoritative cleanup reports on the native login ---------------------------------


def _reported(provider: PostgresResultIngress, case: Case) -> tuple[Any, list[str], list[str]]:
    """The outcome or port error, and what the write sink and the reconciliation sink received."""
    write: list[UowCleanupReport] = []
    reconcile: list[UowCleanupReport] = []
    try:
        answer: Any = provider.ingest_signed_result(
            case.raw, case.ctx, case.listing, report=write.append, reconcile_report=lambda: reconcile.append
        )
    except CommitOutcomeUnknown as error:
        answer = type(error)
    return answer, [r.disposition for r in write], [r.disposition for r in reconcile]


def test_a_clean_commit_and_a_clean_rollback_report_the_write_only(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)

    stored, write, reconcile = _reported(_provider(api), case)
    assert isinstance(stored, Stored)
    assert (write, reconcile) == ([CleanupDisposition.CLEAN], [])

    assert _reported(_provider(api), case) == (ExactDuplicate(), [CleanupDisposition.CLEAN], [])
    assert _idle(api) == 0


def test_a_lost_acknowledgement_reports_the_write_and_the_reconciliation_separately(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)

    def lose_the_answer(_session: Session, commit: Callable[[], None]) -> None:
        commit()
        raise ConnectionError("injected: the COMMIT answer was lost")

    outcome, write, reconcile = _reported(_provider(_with_commit(api, lose_the_answer)), case)

    (row,) = _inbox(owner)
    assert outcome == Stored(row.id, row.received_at)
    assert len(write) == 1
    assert reconcile == [CleanupDisposition.CLEAN]
    assert _idle(api) == 0


def test_a_backend_lost_during_commit_reports_a_discarded_write_and_a_clean_read(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    _on_commit(owner, "PERFORM pg_terminate_backend(pg_backend_pid()); PERFORM pg_sleep(5)")

    outcome, write, reconcile = _reported(_provider(api), case)

    assert outcome is CommitOutcomeUnknown
    assert write == [CleanupDisposition.INVALIDATED]
    assert reconcile == [CleanupDisposition.CLEAN]
    assert _inbox(owner) == [] and _idle(api) == 0


def test_a_close_fault_after_a_real_commit_is_not_reported_clean(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)

    def commit_then_break_close(session: Session, commit: Callable[[], None]) -> None:
        commit()
        real_close = session.close

        def close() -> None:
            real_close()
            raise RuntimeError("injected close fault")

        session.close = close  # type: ignore[method-assign]

    outcome, write, reconcile = _reported(_provider(_with_commit(api, commit_then_break_close)), case)

    (row,) = _inbox(owner)
    assert outcome == Stored(row.id, row.received_at)
    assert len(write) == 1 and write != [CleanupDisposition.CLEAN]
    assert reconcile == []


# -- through the (unmounted) callback handler ------------------------------------------


def test_the_callback_handler_answers_202_only_for_durable_rows(
    owner: Engine, api: sessionmaker[Session]
) -> None:
    case = _seed(owner)
    payload = payload_dict() | {
        "result_id": str(case.ctx.result_id),
        "job_id": str(case.ctx.job_id),
        "attempt_id": str(case.ctx.attempt_id),
        "worker_id": str(case.ctx.worker_id),
        "listing_id": str(case.listing),
    }
    envelope = {"payload": payload, "signature": "A" * 86, "signature_encoding": "base64url-no-padding"}
    raw = json.dumps(envelope, indent=1).encode()
    token = new_service_token()
    client = build(_provider(api), token)  # type: ignore[arg-type]

    answers = [post(client, token, body) for body in (raw, raw, raw + b" ")]

    assert [(a.status_code, a.json().get("receipt_status")) for a in answers] == [
        (202, "STORED"),
        (202, "DUPLICATE"),
        (409, None),
    ]
    (row,) = _inbox(owner)
    assert bytes(row.original_envelope_raw) == raw
