"""TV2-P2B-14 RED contract tests for ``finalize_one`` and ``reject_candidate`` (``B-IF-05``, ``B-IF-07``).

**BLOCKED.** ``finalize_one`` may not be coded before the lead records Gate A (signed-content provenance of every
persisted or scored carrier value), so ``gpu_marketplace.repositories.finalization`` does not exist. While it is
absent the whole module is skipped as BLOCKED; a skip is never a PASS. Set ``GPU_MARKETPLACE_P2B14_RED=1`` to run
it anyway and observe the RED result.

Every case runs against real PostgreSQL with the R2 grants under the native ``gpm_manager_app`` login. Module,
class and method names are proposed (see ``build_port``). Outcome types are matched by the names ``B-IF-07`` uses.
Where the contract does not fix an outcome, the case asserts only zero effect and says so.

Not here: ``deadline_fallback`` and ``reconcile_settlement`` (TV2-P2B-15), discovery and trusted reads
(TV2-P2B-13), ingress (TV2-P2B-12).
"""

from __future__ import annotations

import dataclasses
import importlib.util
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from gpu_marketplace.result_verification.verifier_v1 import RejectionCodeV1
from gpu_marketplace.result_verification.wire_v1 import extract_signed_parts_v1
from test_finalization_repository_support import (
    LIMITS,
    OTHER_DIGEST,
    PORT_MODULE,
    Candidate,
    RunningJob,
    add_candidate,
    build_port,
    inbox_row,
    manager_engine,  # noqa: F401 - pytest fixture
    manager_uow,
    seed_running_job,
    settle_rejected,
    snapshot,
)

RED_FLAG = "GPU_MARKETPLACE_P2B14_RED"

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec(PORT_MODULE) is None and os.environ.get(RED_FLAG) != "1",
    reason=f"BLOCKED: TV2-P2B-14 Gate A is open and {PORT_MODULE} does not exist. This is not a PASS.",
)


class World:
    """One migrated disposable database, its owner and a port on the native Manager login."""

    def __init__(self, owner: Engine, manager: Engine) -> None:
        self.owner = owner
        self.manager = manager

    def port(self, **uow: Any) -> Any:
        return build_port(manager_uow(self.manager, **uow))

    def seed(self, *, candidate: dict[str, Any] | None = None, **job: Any) -> tuple[RunningJob, Candidate]:
        with self.owner.begin() as connection:
            running = seed_running_job(connection, **job)
            return running, add_candidate(connection, running, **(candidate or {}))

    def add(self, job: RunningJob, **candidate: Any) -> Candidate:
        with self.owner.begin() as connection:
            return add_candidate(connection, job, **candidate)

    def run(self, statement: str, **params: object) -> None:
        with self.owner.begin() as connection:
            connection.execute(text(statement), params)

    def state(self, job: RunningJob) -> dict[str, Any]:
        return snapshot(self.owner, job)


@pytest.fixture
def world(migrated_database_with_teardown: Engine, manager_engine: Engine) -> World:  # noqa: F811
    return World(migrated_database_with_teardown, manager_engine)


def name(outcome: object) -> str:
    return type(outcome).__name__


def finalize(world: World, job: RunningJob, receipt: Any) -> Any:
    return world.port().finalize_one(uuid.UUID(job.job_id), receipt)


def reject(world: World, job: RunningJob, receipt: Any) -> Any:
    return world.port().reject_candidate(uuid.UUID(job.job_id), receipt)


def assert_finalized(
    world: World, job: RunningJob, candidate: Candidate, *, job_status: str, category: str
) -> dict[str, Any]:
    """The complete graph of one commit (``B-IF-07``)."""
    state = world.state(job)
    payload = candidate.payload
    assert state["job"][0]["status"] == job_status
    assert state["job"][0]["failure_reason"] == payload["failure_reason"]
    assert state["job"][0]["terminal_at"] is not None
    assert state["allocation"][0]["state"] == "RELEASED"
    assert state["allocation"][0]["released_at"] is not None
    assert state["listing"][0]["allocated_gpu_count"] == 0
    accepted = inbox_row(state, candidate.inbox_id)
    assert (accepted["state"], accepted["rejection_code"]) == ("ACCEPTED", None)
    assert accepted["processed_at"] is not None

    (signed,) = state["signed"]
    for column in ("result_id", "job_id", "attempt_id", "worker_id", "listing_id", "key_id"):
        assert str(signed[column]) == payload[column]
    for column in ("schema_version", "outcome", "failure_reason", "result_digest"):
        assert signed[column] == payload[column]
    assert signed["finished_at_wire"] == payload["finished_at"]
    jcs, signature = extract_signed_parts_v1(candidate.raw, **LIMITS)
    assert bytes(signed["payload_jcs_raw"]) == jcs
    assert bytes(signed["signature_raw"]) == signature
    assert bytes(signed["original_envelope_raw"]) == candidate.raw
    assert signed["verified_at"] == signed["accepted_at"]  # TV3 N2: one database instant

    (contribution,) = state["contribution"]
    assert (contribution["initial_category"], contribution["effective_category"]) == (category, category)
    assert (contribution["correction_version"], contribution["corrected_by_dispute_id"]) == (0, None)
    return state


def counters(state: dict[str, Any]) -> list[tuple[int, int]]:
    return [(row["successful_jobs"], row["worker_fault_jobs"]) for row in state["aggregate"]]


# --- one committed effect per classification ------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "reason", "job_status", "category", "expected"),
    [
        ("SUCCESS", None, "COMPLETED", "SUCCESS", [(1, 0)]),
        ("FAILED", "WORKER_FAULT", "FAILED", "WORKER_FAULT", [(0, 1)]),
        ("FAILED", "JOB_FAULT", "FAILED", "NONE", []),
    ],
    ids=["success", "worker-fault", "job-fault"],
)
def test_one_commit_writes_the_whole_finalization(
    world: World, outcome: str, reason: str | None, job_status: str, category: str, expected: list
) -> None:
    job, candidate = world.seed(candidate={"outcome": outcome, "failure_reason": reason})

    result = finalize(world, job, candidate.receipt())

    assert name(result) == "Finalized"
    assert str(result.job_id) == job.job_id
    state = assert_finalized(world, job, candidate, job_status=job_status, category=category)
    assert counters(state) == expected


@pytest.mark.parametrize(
    ("outcome", "reason", "delta"),
    [("SUCCESS", None, (1, 0)), ("FAILED", "WORKER_FAULT", (0, 1)), ("FAILED", "JOB_FAULT", None)],
    ids=["success", "worker-fault", "job-fault"],
)
def test_an_existing_aggregate_moves_only_for_a_scored_category(
    world: World, outcome: str, reason: str | None, delta: tuple[int, int] | None
) -> None:
    job, candidate = world.seed(candidate={"outcome": outcome, "failure_reason": reason})
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    world.run(
        "INSERT INTO worker_reputation_aggregates (worker_id, successful_jobs, worker_fault_jobs, updated_at) "
        "VALUES (:w, 5, 2, :t)",
        w=job.worker_id,
        t=old,
    )

    assert name(finalize(world, job, candidate.receipt())) == "Finalized"

    (row,) = world.state(job)["aggregate"]
    if delta is None:
        assert (row["successful_jobs"], row["worker_fault_jobs"], row["updated_at"]) == (5, 2, old)
    else:
        assert (row["successful_jobs"], row["worker_fault_jobs"]) == (5 + delta[0], 2 + delta[1])
        assert row["updated_at"] > old


@pytest.mark.parametrize("deadline_in", [timedelta(seconds=-3600), timedelta(seconds=3600)], ids=["passed", "open"])
def test_only_the_stored_received_at_is_tested_against_the_deadline(world: World, deadline_in: timedelta) -> None:
    job, candidate = world.seed(deadline_in=deadline_in)

    assert name(finalize(world, job, candidate.receipt())) == "Finalized"


@pytest.mark.parametrize("before", [timedelta(0), timedelta(microseconds=-1)], ids=["equal", "after"])
def test_a_row_stored_at_or_after_the_deadline_is_never_finalized(world: World, before: timedelta) -> None:
    job, candidate = world.seed(candidate={"before_deadline": before})
    untouched = world.state(job)

    result = finalize(world, job, candidate.receipt())

    assert name(result) != "Finalized"  # outcome type not fixed for a late row (open question)
    assert world.state(job) == untouched


def test_a_paused_listing_does_not_block_a_running_job(world: World) -> None:
    job, candidate = world.seed()
    world.run("UPDATE gpu_listings SET status = 'PAUSED' WHERE id = :l", l=job.listing_id)

    assert name(finalize(world, job, candidate.receipt())) == "Finalized"


def test_a_retired_key_still_finalizes_its_receipt(world: World) -> None:
    job, candidate = world.seed()
    world.run("UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :k", k=job.key_id)

    assert name(finalize(world, job, candidate.receipt())) == "Finalized"


# --- exactly once ---------------------------------------------------------------------


def test_a_replay_is_a_noop(world: World) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    assert name(finalize(world, job, receipt)) == "Finalized"
    after = world.state(job)

    assert name(finalize(world, job, receipt)) == "AlreadyTerminalNoop"
    assert world.state(job) == after


def test_a_job_already_failed_by_fallback_is_left_alone(world: World) -> None:
    job, candidate = world.seed()
    world.run(
        "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = clock_timestamp() "
        "WHERE id = :j",
        j=job.job_id,
    )
    untouched = world.state(job)

    assert name(finalize(world, job, candidate.receipt())) == "AlreadyTerminalNoop"
    assert world.state(job) == untouched


def test_an_existing_contribution_blocks_a_second_effect(world: World) -> None:
    job, candidate = world.seed()
    world.run(
        "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
        "applied_at, updated_at) VALUES (:j, :w, 'NONE', 'NONE', clock_timestamp(), clock_timestamp())",
        j=job.job_id,
        w=job.worker_id,
    )
    untouched = world.state(job)

    assert name(finalize(world, job, candidate.receipt())) == "AlreadyTerminalNoop"
    assert world.state(job) == untouched


def test_a_row_already_settled_on_a_running_job_is_a_noop(world: World) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    with world.owner.begin() as owner:
        settle_rejected(owner, candidate.inbox_id)
    untouched = world.state(job)

    result = finalize(world, job, receipt)

    assert name(result) in {"AlreadyTerminalNoop", "AlreadyDecidedNoop"}  # B-IF-07 names both (open question)
    assert world.state(job) == untouched


def test_two_concurrent_finalizers_commit_one_effect(world: World) -> None:
    """P2B-DRT-07: two result_ids of one attempt; both callers are queued behind an owner-held Listing lock."""
    job, first = world.seed(candidate={"before_deadline": timedelta(seconds=40)})
    second = world.add(job, before_deadline=timedelta(seconds=20))
    results = _race(world, job.listing_id, [(job, first), (job, second)])

    assert sorted(results).count("Finalized") == 1
    assert set(results) <= {"Finalized", "AlreadyTerminalNoop", "PrecedingPending"}
    state = world.state(job)
    assert len(state["signed"]) == len(state["contribution"]) == 1
    assert state["listing"][0]["allocated_gpu_count"] == 0
    assert counters(state) == [(1, 0)]
    assert inbox_row(state, first.inbox_id)["state"] == "ACCEPTED"  # earliest eligible wins


def test_two_jobs_of_one_worker_both_reach_the_aggregate(world: World) -> None:
    """P2B-DRT-19: the first contributing finalization upserts; the second adds to it."""
    job, candidate = world.seed()
    with world.owner.begin() as owner:
        other = seed_running_job(owner, same_worker_as=job)
        other_candidate = add_candidate(owner, other, outcome="FAILED", failure_reason="WORKER_FAULT")

    results = _race(world, job.listing_id, [(job, candidate), (other, other_candidate)])

    assert results == ["Finalized", "Finalized"]
    state = world.state(job)
    assert counters(state) == [(1, 1)]
    assert state["listing"][0]["allocated_gpu_count"] == 0


def _race(world: World, listing_id: str, calls: list[tuple[RunningJob, Candidate]]) -> list[str]:
    port = world.port(lock_timeout_ms=20_000)
    receipts = [(uuid.UUID(job.job_id), candidate.receipt()) for job, candidate in calls]
    results: list[str] = [""] * len(calls)

    def call(index: int) -> None:
        try:
            results[index] = name(port.finalize_one(*receipts[index]))
        except Exception as error:  # reported through the result list
            results[index] = f"raised {name(error)}"

    threads = [threading.Thread(target=call, args=(index,)) for index in range(len(calls))]
    with world.owner.connect() as holder:
        transaction = holder.begin()
        try:
            holder.execute(text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE"), {"l": listing_id})
            for thread in threads:
                thread.start()
            _wait_for_blocked(world.owner, len(calls))
        finally:
            transaction.rollback()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive()
    return results


def _wait_for_blocked(owner: Engine, expected: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with owner.connect() as connection:
            blocked = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE usename = 'gpm_manager_app' AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if blocked >= expected:
            return
        time.sleep(0.05)
    pytest.fail("the concurrent finalizers did not queue on the Listing lock")


# --- earliest winner and rejection ----------------------------------------------------


def test_an_earlier_pending_row_must_be_settled_first(world: World) -> None:
    """P2B-DRT-20 with one invalid and one valid candidate."""
    job, invalid = world.seed(candidate={"valid_signature": False, "before_deadline": timedelta(seconds=40)})
    valid = world.add(job, before_deadline=timedelta(seconds=20))
    untouched = world.state(job)

    blocked = finalize(world, job, valid.receipt())

    assert name(blocked) == "PrecedingPending"
    received_at, inbox_id = blocked.first_pending_cursor  # the B-IF-05 cursor tuple (open question)
    assert (received_at, str(inbox_id)) == (invalid.received_at, invalid.inbox_id)
    assert world.state(job) == untouched
    assert name(reject(world, job, invalid.receipt())) == "Rejected"
    assert name(finalize(world, job, valid.receipt())) == "Finalized"
    state = world.state(job)
    assert inbox_row(state, invalid.inbox_id)["state"] == "REJECTED"
    assert inbox_row(state, valid.inbox_id)["state"] == "ACCEPTED"
    assert len(state["signed"]) == len(state["contribution"]) == 1


def test_a_definitive_rejection_settles_only_its_row(world: World) -> None:
    job, candidate = world.seed(candidate={"valid_signature": False})
    untouched = world.state(job)

    assert name(reject(world, job, candidate.receipt())) == "Rejected"

    state = world.state(job)
    row = inbox_row(state, candidate.inbox_id)
    assert (row["state"], row["rejection_code"]) == ("REJECTED", "INVALID_SIGNATURE")
    assert row["processed_at"] is not None
    assert {k: v for k, v in state.items() if k != "inbox"} == {k: v for k, v in untouched.items() if k != "inbox"}
    assert name(reject(world, job, candidate.receipt())) == "AlreadyDecidedNoop"
    assert world.state(job) == state


def test_a_rejection_is_allowed_on_a_terminal_job(world: World) -> None:
    job, winner = world.seed(candidate={"before_deadline": timedelta(seconds=40)})
    late_invalid = world.add(job, valid_signature=False, before_deadline=timedelta(seconds=20))
    assert name(finalize(world, job, winner.receipt())) == "Finalized"

    assert name(reject(world, job, late_invalid.receipt())) == "Rejected"
    assert len(world.state(job)["signed"]) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("inbox_id", uuid.uuid4()),
        ("result_id", uuid.uuid4()),
        ("envelope_sha256", bytes(32)),
        ("job_id", uuid.uuid4()),
        ("attempt_id", uuid.uuid4()),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_a_mismatched_rejection_carrier_changes_nothing(world: World, field: str, value: object) -> None:
    job, candidate = world.seed(candidate={"valid_signature": False})
    untouched = world.state(job)

    result = reject(world, job, dataclasses.replace(candidate.receipt(), **{field: value}))

    assert name(result) == "BindingMismatchNoop"
    assert world.state(job) == untouched


def test_a_swapped_definitive_code_is_not_written(world: World) -> None:
    """P2B-DRT-57 (5). How the port reproduces the code is a Gate A question; only zero effect is fixed."""
    job, candidate = world.seed(candidate={"valid_signature": False})
    untouched = world.state(job)

    result = reject(world, job, dataclasses.replace(candidate.receipt(), rejection_code=RejectionCodeV1.UNKNOWN_KEY))

    assert name(result) != "Rejected"
    assert world.state(job) == untouched
    assert name(reject(world, job, candidate.receipt())) == "Rejected"  # the honest verdict is still usable


# --- modified carriers: zero effect ---------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("inbox_id", uuid.uuid4()),
        ("result_id", uuid.uuid4()),
        ("envelope_sha256", bytes(32)),
        ("job_id", uuid.uuid4()),
        ("attempt_id", uuid.uuid4()),
        ("worker_id", uuid.uuid4()),
        ("listing_id", uuid.uuid4()),
        ("key_id", uuid.uuid4()),
        ("payload_jcs_raw", b"{}"),
        ("signature_raw", bytes(64)),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_a_carrier_that_differs_from_the_locked_rows_changes_nothing(
    world: World, field: str, value: object
) -> None:
    """P2B-DRT-21 / -23."""
    job, candidate = world.seed()
    untouched = world.state(job)

    result = finalize(world, job, dataclasses.replace(candidate.receipt(), **{field: value}))

    assert name(result) == "RejectedCandidate"
    assert str(result.reason) == "BINDING_MISMATCH"
    assert world.state(job) == untouched


@pytest.mark.parametrize(
    ("signed", "changes"),
    [
        (("SUCCESS", None), {"outcome": "FAILED", "failure_reason": "WORKER_FAULT"}),
        (("FAILED", "WORKER_FAULT"), {"outcome": "SUCCESS", "failure_reason": None}),
        (("FAILED", "JOB_FAULT"), {"failure_reason": "WORKER_FAULT"}),
        (("SUCCESS", None), {"result_digest": OTHER_DIGEST}),
        (("SUCCESS", None), {"finished_at_wire": "2031-01-01T00:00:00.000000Z"}),
        (("SUCCESS", None), {"schema_version": "2"}),
    ],
    ids=["outcome-to-failed", "outcome-to-success", "failure-reason", "result-digest", "finished-at", "schema-version"],
)
def test_gate_a_a_modified_signed_value_has_zero_business_effect(
    world: World, signed: tuple[str, str | None], changes: dict[str, object]
) -> None:
    """Gate A / P2B-DRT-57 (5). Check-and-refuse or re-derive is undecided, so no outcome type is asserted."""
    job, candidate = world.seed(candidate={"outcome": signed[0], "failure_reason": signed[1]})
    untouched = world.state(job)

    result = finalize(world, job, dataclasses.replace(candidate.receipt(), **changes))

    assert name(result) != "Finalized"
    assert world.state(job) == untouched
    assert name(finalize(world, job, candidate.receipt())) == "Finalized"  # the honest receipt is still usable


def test_a_pending_row_without_result_id_is_never_settled(world: World) -> None:
    """P2B-DRT-55: an invariant break. Returned or raised is not fixed; the row must stay PENDING."""
    job, candidate = world.seed(candidate={"null_result_id": True})
    port = world.port()
    untouched = world.state(job)

    try:
        result: object = port.finalize_one(uuid.UUID(job.job_id), candidate.receipt())
    except Exception as fault:  # an alerting fault is as acceptable as a typed no-op
        result = fault

    assert name(result) != "Finalized"
    assert world.state(job) == untouched


# --- atomicity and COMMIT -------------------------------------------------------------


@pytest.mark.parametrize(
    "table", ["signed_results", "job_reputation_contributions", "worker_reputation_aggregates", "result_inbox"]
)
def test_a_failure_at_any_write_leaves_nothing_behind(world: World, table: str) -> None:
    """P2B-DRT-10: an owner-installed trigger fails one write of the transaction."""
    job, candidate = world.seed()
    world.run(
        "CREATE FUNCTION public.fn_p2b14_fail() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = 'P0001'; END $$"
    )
    event = "UPDATE" if table == "result_inbox" else "INSERT"
    world.run(f"CREATE TRIGGER trg_p2b14_fail BEFORE {event} ON public.{table} "
              "FOR EACH ROW EXECUTE FUNCTION public.fn_p2b14_fail()")
    untouched = world.state(job)
    port = world.port()
    receipt = candidate.receipt()

    with pytest.raises(DependencyUnavailable) as caught:
        port.finalize_one(uuid.UUID(job.job_id), receipt)

    assert caught.value.sqlstate == "P0001"
    assert world.state(job) == untouched


class _LostCommitAck(Session):
    def commit(self) -> None:
        super().commit()
        raise RuntimeError("COMMIT acknowledgement lost")


def test_a_lost_commit_acknowledgement_raises_and_is_not_resent(world: World) -> None:
    """D-20: ``CommitOutcomeUnknown`` is raised after the Session closed; reconciliation is TV2-P2B-15."""
    job, candidate = world.seed()
    port = world.port(session_class=_LostCommitAck)
    receipt = candidate.receipt()

    with pytest.raises(Exception) as caught:
        port.finalize_one(uuid.UUID(job.job_id), receipt)

    assert name(caught.value) == "CommitOutcomeUnknown"
    assert caught.value.__suppress_context__
    expected = caught.value.expected  # B-IF-07A section 4: the FINALIZE identity to reconcile
    assert [str(v) for v in (expected.job_id, expected.attempt_id, expected.inbox_id, expected.result_id)] == [
        job.job_id,
        job.attempt_id,
        candidate.inbox_id,
        candidate.payload["result_id"],
    ]
    assert_finalized(world, job, candidate, job_status="COMPLETED", category="SUCCESS")
    assert world.manager.pool.checkedout() == 0
