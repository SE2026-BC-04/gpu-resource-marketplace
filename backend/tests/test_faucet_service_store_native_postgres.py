"""``ClaimFinisher`` (#318) over the real ``PostgresFaucetStore`` (#293) on a disposable PostgreSQL at ``0030``.

The schema is the repository head built by the store tests' own ``database`` fixture. Actions are quarantined and closed
by the real ``PostgresRelayStore`` as the relay login, with every trigger on. The finalized block, event and checkpoint
that the close proof needs are written by the owner, not by an Indexer, and the proof itself is built here: no case is
relay-loop, Indexer or chain integration. Skipped with the shared NOT_RUN reason when no disposable cluster is set.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest
from gpu_marketplace.chain_accounts.ports import ClaimStatus, FinishResult
from gpu_marketplace.chain_relay.ports import ClosedState, CloseResult, PreconditionCode
from gpu_marketplace.faucet.finish import (
    ClaimFinisher,
    FinishReadbackDisposition,
    FinishRefusal,
    UnknownFinishOutcome,
)
from gpu_marketplace.faucet.service import FaucetUnavailable
from gpu_marketplace.repositories.unit_of_work import PostgresUnitOfWork
from sqlalchemy import text
from sqlalchemy.engine import Engine
from test_chain_relay_postgres import engines, index, make_relay, proof, relay, w  # noqa: F401 - fixtures
from test_faucet_store_postgres import (  # noqa: F401 - fixtures
    _FailsAfterTheBody,
    _LostAfterCommit,
    _LostWithRollback,
    call,
    database,
    make_finisher,
    make_store,
    new_account,
    refused,
    reserve,
    store,
    wait_until_blocked,
)
from test_rollout_readiness_postgres import logins, owner, rolled_out, script  # noqa: F401 - fixtures

CLOSES = [("SUCCEEDED", FinishResult.MINTED), ("NOT_APPLICABLE", FinishResult.RELEASED)]


def reserved(store, database: Engine):
    made = call(new_account(database))
    reserve(store, made)
    return made


def action_row(database: Engine, claim: bytes):
    with database.connect() as c:
        return c.execute(
            text("SELECT id, state, version, quarantine_reason FROM chain_actions WHERE action_id = :c"), {"c": claim}
        ).one()


def claim_row(database: Engine, claim: bytes) -> tuple:
    """Every column plus ``xmin``: any write of the row, even of equal values, changes it."""
    with database.connect() as c:
        return tuple(c.execute(text("SELECT xmin::text, * FROM faucet_claims WHERE claim_id = :c"), {"c": claim}).one())


def state_of(database: Engine, claim: bytes) -> tuple[str, int]:
    with database.connect() as c:
        row = c.execute(text("SELECT state, version FROM faucet_claims WHERE claim_id = :c"), {"c": claim}).one()
    return row.state, row.version


def assert_unknown_without_manager_evidence(error: UnknownFinishOutcome, claim: bytes) -> None:
    evidence = error.evidence
    assert evidence.claim_id == claim
    assert evidence.outcome == "COMMIT_UNKNOWN"
    assert evidence.close_operation_id is None
    assert evidence.close_outcome_type == "evidence_missing"
    assert evidence.readback is FinishReadbackDisposition.NOT_RUN
    assert evidence.readback_operation_id is None
    assert evidence.readback_outcome == "cleanup_or_ownership_unresolved"
    assert claim.hex() not in repr(evidence)


def close(relay, database: Engine, made, state: str, *, quarantine: bool = False) -> None:
    """The relay store's own calls, in order. ``quarantine`` is recorded while the action is still PENDING."""
    action = made.action
    ref = action_row(database, action.action_id).id
    if state == "SUCCEEDED":
        index(database, action)
        evidence = proof(action, event=(w(900), 0))
    else:
        index(database)
        evidence = proof(action, digest=bytes(32), precondition_code=PreconditionCode.CLAIM_EXPIRED)
    if quarantine:
        relay.quarantine_action(ref, "OPERATOR_STOP")
    version = action_row(database, action.action_id).version
    assert relay.close_action(ref, ClosedState(state), evidence, version) is CloseResult.CLOSED


class Counted:
    """The real store, counting the finisher's calls; ``after_first_read`` holds two finishers at the same point."""

    def __init__(self, inner, after_first_read: Callable[[], object] | None = None) -> None:
        self.inner, self.reads, self.finishes, self._after = inner, [], 0, after_first_read

    def read_claim_by_id(self, claim_id: bytes):
        claim = self.inner.read_claim_by_id(claim_id)
        self.reads.append(None if claim is None else (claim.state.value, claim.version))
        if self._after is not None and len(self.reads) == 1:
            self._after()
        return claim

    def finish_claim(self, claim_id: bytes, expected_version: int) -> FinishResult:
        self.finishes += 1
        return self.inner.finish_claim(claim_id, expected_version)


def recording(updates: list[str], base: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> type[PostgresUnitOfWork]:
    """``base`` that notes every UPDATE of ``faucet_claims`` its transactions execute."""

    class Recording(base):  # type: ignore[valid-type, misc]
        def write(self, work, *, report=None):
            def observed(tx):
                execute = tx.execute

                def noting(statement, parameters=None):
                    if str(statement).lstrip().startswith("UPDATE faucet_claims"):
                        updates.append(str(statement))
                    return execute(statement, parameters)

                tx.execute = noting
                return work(tx)

            return super().write(observed, report=report)

    return Recording


# --- (1) both finisher outcomes and the versions around them ---------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_1_versions_before_and_after(store, make_finisher, database, relay, action_state, expected) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    watched = Counted(make_finisher())
    finisher = ClaimFinisher(watched)
    assert finisher.finish(claim, 1) is FinishResult.STILL_OPEN  # action still PENDING
    close(relay, database, made, action_state)
    assert finisher.finish(claim, 2) is FinishRefusal.STALE_VERSION
    assert state_of(database, claim) == ("RESERVED", 1)
    assert finisher.finish(claim, 1) is expected
    assert state_of(database, claim) == (expected.value, 2)


def test_1_unknown_claim_is_not_found(make_finisher, database) -> None:
    assert ClaimFinisher(make_finisher()).finish(b"\x09" * 32, 1) is FinishRefusal.NOT_FOUND


# --- (2) terminal replay ----------------------------------------------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_2_a_terminal_claim_replays_without_any_write(
    store, make_finisher, database, relay, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    updates: list[str] = []
    finisher = ClaimFinisher(make_finisher(recording(updates)))
    assert finisher.finish(claim, 1) is expected
    before, action_before = claim_row(database, claim), tuple(action_row(database, claim))
    for version in (1, 2, 7):
        assert finisher.finish(claim, version) is expected
    assert (claim_row(database, claim), tuple(action_row(database, claim))) == (before, action_before)
    assert len(updates) == 1


# --- (3) two concurrent finishes ----------------------------------------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_3_two_concurrent_finishes_write_once(store, make_finisher, database, relay, action_state, expected) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    updates: list[str] = []
    both_read = threading.Barrier(2, timeout=30)
    gate = threading.Event()

    def after_read() -> None:
        both_read.wait()
        assert gate.wait(30)

    watched = [Counted(make_finisher(recording(updates)), after_read) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        with database.begin() as blocker:
            blocker.execute(text("LOCK TABLE faucet_claims IN SHARE MODE"))  # reads pass, the UPDATE waits
            attempts = [pool.submit(ClaimFinisher(w_).finish, claim, 1) for w_ in watched]
            deadline = time.monotonic() + 20
            while any(not w_.reads for w_ in watched):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            gate.set()
            wait_until_blocked(database, 2)  # two connections: one at the UPDATE, one behind the claim lock
            assert not any(a.done() for a in attempts)
        results = [a.result(timeout=60) for a in attempts]
    assert results == [expected, expected]
    assert [w_.reads for w_ in watched] == [[("RESERVED", 1)]] * 2
    assert [w_.finishes for w_ in watched] == [1, 1]
    assert len(updates) == 1
    assert state_of(database, claim) == (expected.value, 2)


# --- (4) unknown COMMIT --------------------------------------------------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
@pytest.mark.parametrize("committed", [True, False])
def test_4_unknown_commit_without_manager_evidence_stays_unresolved(
    store, make_finisher, database, relay, action_state, expected, committed
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    updates: list[str] = []
    base = _LostAfterCommit if committed else _LostWithRollback
    watched = Counted(make_finisher(recording(updates, base)))
    with pytest.raises(UnknownFinishOutcome) as caught:
        ClaimFinisher(watched).finish(claim, 1)
    after = (expected.value, 2) if committed else ("RESERVED", 1)
    assert_unknown_without_manager_evidence(caught.value, claim)
    assert (watched.finishes, watched.reads, len(updates)) == (1, [("RESERVED", 1)], 1)
    assert state_of(database, claim) == after


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_4_unknown_commit_on_terminal_replay_without_manager_evidence_stays_unresolved(
    store, make_finisher, database, relay, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    assert ClaimFinisher(make_finisher()).finish(claim, 1) is expected
    before = claim_row(database, claim)
    updates: list[str] = []
    watched = Counted(make_finisher(recording(updates, _LostAfterCommit)))
    with pytest.raises(UnknownFinishOutcome) as caught:
        ClaimFinisher(watched).finish(claim, 1)
    assert_unknown_without_manager_evidence(caught.value, claim)
    assert (watched.finishes, watched.reads, updates) == (1, [(expected.value, 2)], [])
    assert claim_row(database, claim) == before


# --- (5) rollback ----------------------------------------------------------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_5_a_failure_after_the_update_leaves_nothing(
    store, make_finisher, database, relay, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    before = claim_row(database, claim)
    updates: list[str] = []
    watched = Counted(make_finisher(recording(updates, _FailsAfterTheBody)))
    with pytest.raises(FaucetUnavailable):
        ClaimFinisher(watched).finish(claim, 1)
    assert (watched.finishes, len(watched.reads), len(updates)) == (1, 1, 1)  # it did reach the UPDATE
    assert claim_row(database, claim) == before
    assert ClaimFinisher(make_finisher()).finish(claim, 1) is expected  # no lock or half state is left


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_5_a_killed_backend_in_the_middle_of_the_close_leaves_nothing(
    store, make_finisher, database, relay, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    before = claim_row(database, claim)
    with ThreadPoolExecutor(max_workers=1) as pool, database.begin() as blocker:
        blocker.execute(text("LOCK TABLE faucet_claims IN SHARE MODE"))
        attempt = pool.submit(ClaimFinisher(make_finisher()).finish, claim, 1)
        wait_until_blocked(database, 1)
        killed = (
            blocker.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE wait_event_type = 'Lock' AND query LIKE 'UPDATE faucet_claims%'"
                )
            )
            .scalars()
            .all()
        )
        assert killed == [True]
        with pytest.raises(FaucetUnavailable):
            attempt.result(timeout=60)
    assert claim_row(database, claim) == before
    assert ClaimFinisher(make_finisher()).finish(claim, 1) is expected


# --- (6) quarantine ----------------------------------------------------------------------------


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_6a_a_closed_action_cannot_be_quarantined(
    store, make_finisher, database, relay, engines, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state)
    before = tuple(action_row(database, claim))
    relay.quarantine_action(before[0], "OPERATOR_STOP")  # returns without error and matches no row
    assert tuple(action_row(database, claim)) == before
    error = refused(
        engines["relay"],
        "UPDATE chain_actions SET quarantine_reason = 'OPERATOR_STOP', version = version + 1 WHERE id = :id",
        id=before[0],
    )
    assert error.orig.diag.constraint_name == "trg_chain_actions_guard"
    assert ClaimFinisher(make_finisher()).finish(claim, 1) is expected


@pytest.mark.parametrize(("action_state", "expected"), CLOSES)
def test_6b_quarantined_action_keeps_reservation_when_close_unknown_without_evidence(
    store, make_finisher, database, relay, action_state, expected
) -> None:
    made = reserved(store, database)
    claim = made.action.action_id
    close(relay, database, made, action_state, quarantine=True)
    action = action_row(database, claim)
    assert (action.state, action.quarantine_reason) == (action_state, "OPERATOR_STOP")
    before = claim_row(database, claim)
    updates: list[str] = []
    finisher = ClaimFinisher(make_finisher(recording(updates)))
    assert finisher.finish(claim, 1) is FinishResult.STILL_OPEN
    assert finisher.finish(claim, 1) is FinishResult.STILL_OPEN
    lost_store = Counted(make_finisher(recording(updates, _LostAfterCommit)))
    lost = ClaimFinisher(lost_store)
    with pytest.raises(UnknownFinishOutcome) as caught:
        lost.finish(claim, 1)
    assert_unknown_without_manager_evidence(caught.value, claim)
    assert (lost_store.finishes, lost_store.reads) == (1, [("RESERVED", 1)])
    assert updates == []
    assert claim_row(database, claim) == before
    assert state_of(database, claim) == (ClaimStatus.RESERVED.value, 1)
