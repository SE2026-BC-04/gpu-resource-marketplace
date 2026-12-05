"""TV2-P2B-14 contract tests for ``finalize_one`` (``B-IF-05``, ``B-IF-07``, ``DEC-P2B-GATE-A-SCOPED-01``).

Every case runs against real PostgreSQL with the R2 grants under the native ``gpm_manager_app`` login. The
canonical scoring classifier is tested against the locked evidence; parser limits are test values.

**GA-6 is open:** ``reject_candidate`` has no production implementation. Its acceptance cases still execute and
are strict expected failures on ``RejectionProvenanceBlocked``. An xfail there means BLOCKED, never PASS.

Not here: ``deadline_fallback`` and ``reconcile_settlement`` (TV2-P2B-15), discovery and trusted reads
(TV2-P2B-13), ingress (TV2-P2B-12). Terminal graphs and housekeeping have their own modules.
"""

from __future__ import annotations

import dataclasses
import hashlib
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence
from gpu_marketplace.jobs.reputation_policy import (
    FinalizationDecision as CanonicalFinalizationDecision,
)
from gpu_marketplace.repositories import finalization as finalization_module
from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    FinalizationDecision,
    FinalizeExpectation,
    FenceIntent,
    FinalizeRolledBack,
    RejectionProvenanceBlocked,
    SettlementInvariantBroken,
    SettlementKind,
)
from gpu_marketplace.repositories.unit_of_work import Abandoned, Cleanup, DependencyUnavailable
from gpu_marketplace.result_verification.verifier_v1 import RejectionCodeV1
from gpu_marketplace.result_verification.wire_v1 import extract_signed_parts_v1
from test_finalization_repository_support import (
    LIMITS,
    OTHER_DIGEST,
    Candidate,
    RunningJob,
    add_candidate,
    build_port,
    inbox_row,
    manager_engine,  # noqa: F401 - pytest fixture
    manager_uow,
    open_for,
    payload_for,
    signed_envelope,
    seed_running_job,
    settle,
    settle_rejected,
    snapshot,
    verify,
)

BLOCKED_GA6 = pytest.mark.xfail(
    strict=True,
    raises=RejectionProvenanceBlocked,
    reason="BLOCKED: GA-6 rejection provenance is undecided; reject_candidate is not implemented. Not a PASS.",
)


class World:
    """One migrated disposable database, its owner and a port on the native Manager login."""

    def __init__(self, owner: Engine, manager: Engine) -> None:
        self.owner = owner
        self.manager = manager

    def port(self, *, owner_instance: uuid.UUID | None = None, **uow: Any) -> Any:
        return build_port(manager_uow(self.manager, **uow), owner_instance=owner_instance)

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
    return settle(world.port(), uuid.UUID(job.job_id), receipt)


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


def assert_mismatch(result: Any) -> None:
    assert name(result) == "RejectedCandidate"
    assert str(result.reason) == "BINDING_MISMATCH"


def assert_invariant_fault(world: World, job: RunningJob, receipt: Any, reason: str) -> None:
    untouched = world.state(job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        finalize(world, job, receipt)

    assert (str(caught.value.job_id), caught.value.reason) == (job.job_id, reason)
    assert world.state(job) == untouched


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


def test_finalization_contract_decision_is_the_canonical_policy_type() -> None:
    assert FinalizationDecision is CanonicalFinalizationDecision


def test_finalizer_requires_the_exact_canonical_decision_class(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(finalization_module, "classify_verified_values", lambda *_: SimpleNamespace())
    port = FinalizationRepository(object(), max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(), acknowledgement_capacity=1)

    with pytest.raises(TypeError, match="canonical classifier must return a FinalizationDecision"):
        port._decide("SUCCESS", None)


def test_finalize_one_forwards_the_operation_cleanup_sink() -> None:
    ids = {name: str(uuid.uuid4()) for name in ("job_id", "attempt_id", "worker_id", "listing_id", "key_id")}
    payload = payload_for(**ids)
    raw, inbox_id = signed_envelope(payload), str(uuid.uuid4())
    verified = verify(raw, inbox_id, payload)
    job_id = uuid.UUID(payload["job_id"])
    report = object()
    intent = FenceIntent(
        job_id, uuid.uuid4(), uuid.uuid4(), SettlementKind.FINALIZE, verified.inbox_id, verified.result_id, None, 1
    )
    unit = Mock()
    unit.write.return_value = Abandoned(marker := object())
    port = FinalizationRepository(unit, max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(), acknowledgement_capacity=1)

    result = port.finalize_one(job_id, verified, intent, report=report)

    assert result is marker
    assert unit.write.call_args.kwargs["report"] is report


def test_terminal_housekeeping_forwards_the_operation_cleanup_sink() -> None:
    job_id = uuid.uuid4()
    report = object()
    no_work = object()
    unit = Mock()
    unit.write.return_value = Abandoned(no_work)
    port = FinalizationRepository(unit, max_bytes=1, max_depth=1, owner_instance=uuid.uuid4(), acknowledgement_capacity=1)

    result = port.settle_terminal_pending(job_id, limit=1, report=report)

    assert result is no_work
    assert unit.write.call_args.kwargs["report"] is report


def test_native_finalization_forwards_checkout_cleanup_report(world: World) -> None:
    job, candidate = world.seed()
    reports = []
    port, receipt = world.port(), candidate.receipt()
    intent = open_for(port, uuid.UUID(job.job_id), receipt)

    result = port.finalize_one(uuid.UUID(job.job_id), receipt, intent, report=reports.append)

    assert name(result) == "Finalized"
    assert len(reports) == 1
    assert reports[0].disposition is CleanupDisposition.CLEAN
    assert reports[0].evidence == frozenset(
        {CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED}
    )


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

    assert_mismatch(result)  # IF-4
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


_FAIL_BY_FALLBACK = (
    "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = clock_timestamp() "
    "WHERE id = :j"
)
_RELEASE = "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"


def test_a_job_already_failed_by_fallback_is_left_alone(world: World) -> None:
    job, candidate = world.seed()
    world.run(_FAIL_BY_FALLBACK, j=job.job_id)
    world.run(_RELEASE, j=job.job_id)
    world.run("UPDATE gpu_listings SET allocated_gpu_count = 0 WHERE id = :l", l=job.listing_id)
    untouched = world.state(job)

    assert name(finalize(world, job, candidate.receipt())) == "AlreadyTerminalNoop"
    assert world.state(job) == untouched


def test_a_terminal_job_that_still_holds_its_allocation_is_a_fault(world: World) -> None:
    job, candidate = world.seed()
    world.run(_FAIL_BY_FALLBACK, j=job.job_id)

    assert_invariant_fault(world, job, candidate.receipt(), "TERMINAL_GRAPH_INVALID")


def test_a_running_job_with_a_contribution_is_a_fault(world: World) -> None:
    """IF-6: a contradictory graph, never a silent no-op."""
    job, candidate = world.seed()
    world.run(
        "INSERT INTO job_reputation_contributions (job_id, worker_id, initial_category, effective_category, "
        "applied_at, updated_at) VALUES (:j, :w, 'NONE', 'NONE', clock_timestamp(), clock_timestamp())",
        j=job.job_id,
        w=job.worker_id,
    )

    assert_invariant_fault(world, job, candidate.receipt(), "RUNNING_GRAPH_INVALID")


@pytest.mark.parametrize(
    "damage", [_RELEASE, "DELETE FROM allocations WHERE job_id = :j"], ids=["released", "missing"]
)
def test_a_running_job_without_an_active_allocation_is_a_fault(world: World, damage: str) -> None:
    job, candidate = world.seed()
    world.run(damage, j=job.job_id)

    assert_invariant_fault(world, job, candidate.receipt(), "RUNNING_GRAPH_INVALID")


def test_a_rejected_row_on_a_running_job_is_already_decided(world: World) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    with world.owner.begin() as owner:
        settle_rejected(owner, candidate.inbox_id)
    untouched = world.state(job)

    assert name(finalize(world, job, receipt)) == "AlreadyDecidedNoop"  # IF-3
    assert world.state(job) == untouched


@pytest.mark.parametrize("code", ["NOT_SELECTED", "ALREADY_TERMINAL"])
def test_a_housekeeping_row_on_a_running_job_is_a_fault(world: World, code: str) -> None:
    job, candidate = world.seed()
    receipt = candidate.receipt()
    with world.owner.begin() as owner:
        settle_rejected(owner, candidate.inbox_id, code)

    assert_invariant_fault(world, job, receipt, "SETTLED_ROW_INVALID")


def test_two_concurrent_finalizers_commit_one_effect(world: World) -> None:
    """P2B-DRT-07: two result_ids of one attempt; both callers are queued behind an owner-held Listing lock."""
    job, first = world.seed(candidate={"before_deadline": timedelta(seconds=40)})
    second = world.add(job, before_deadline=timedelta(seconds=20))
    results = _race(world, job.listing_id, [(job, first), (job, second)])

    assert set(results) <= {"Finalized", "AlreadyTerminalNoop", "PrecedingPending", "FenceHeld"}
    # The fence refuses a caller that meets another's open intent; that caller comes back later.
    results.append(name(finalize(world, job, first.receipt())))
    assert results.count("Finalized") == 1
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
            results[index] = name(settle(port, *receipts[index]))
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
    """P2B-DRT-20 with one invalid and one valid candidate; the owner settles the invalid one (GA-6)."""
    job, invalid = world.seed(candidate={"valid_signature": False, "before_deadline": timedelta(seconds=40)})
    valid = world.add(job, before_deadline=timedelta(seconds=20))
    untouched = world.state(job)

    blocked = finalize(world, job, valid.receipt())

    assert name(blocked) == "PrecedingPending"
    received_at, inbox_id = blocked.first_pending_cursor
    assert (received_at, str(inbox_id)) == (invalid.received_at, invalid.inbox_id)
    assert world.state(job) == untouched
    with world.owner.begin() as owner:
        settle_rejected(owner, invalid.inbox_id)
    assert name(finalize(world, job, valid.receipt())) == "Finalized"
    state = world.state(job)
    assert inbox_row(state, invalid.inbox_id)["state"] == "REJECTED"
    assert inbox_row(state, valid.inbox_id)["state"] == "ACCEPTED"
    assert len(state["signed"]) == len(state["contribution"]) == 1


@pytest.mark.parametrize("swap", [None, RejectionCodeV1.UNKNOWN_KEY], ids=["honest", "swapped-code"])
def test_while_ga6_is_open_no_rejection_is_written(world: World, swap: RejectionCodeV1 | None) -> None:
    """A carrier-supplied code is never accepted: the port refuses and writes nothing."""
    job, candidate = world.seed(candidate={"valid_signature": False})
    receipt = candidate.receipt()
    if swap is not None:
        receipt = dataclasses.replace(receipt, rejection_code=swap)
    untouched = world.state(job)

    with pytest.raises(RejectionProvenanceBlocked):
        reject(world, job, receipt)

    assert world.state(job) == untouched


@BLOCKED_GA6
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


@BLOCKED_GA6
def test_a_rejection_is_allowed_on_a_terminal_job(world: World) -> None:
    job, winner = world.seed(candidate={"before_deadline": timedelta(seconds=40)})
    late_invalid = world.add(job, valid_signature=False, before_deadline=timedelta(seconds=20))
    assert name(finalize(world, job, winner.receipt())) == "Finalized"

    assert name(reject(world, job, late_invalid.receipt())) == "Rejected"
    assert len(world.state(job)["signed"]) == 1


@BLOCKED_GA6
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


@BLOCKED_GA6
def test_a_swapped_definitive_code_is_not_written(world: World) -> None:
    """P2B-DRT-57 (5)."""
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

    assert_mismatch(result)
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
    world: World, signed: tuple[str, str | None], changes: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """GA-1/2, P2B-DRT-57 (5): refused, and the canonical mapper sees no carrier value."""
    job, candidate = world.seed(candidate={"outcome": signed[0], "failure_reason": signed[1]})
    untouched = world.state(job)
    asked: list[tuple[str, str | None]] = []
    canonical = finalization_module.classify_verified_values

    def recording(outcome: str, reason: str | None) -> Any:
        asked.append((outcome, reason))
        return canonical(outcome, reason)

    monkeypatch.setattr(finalization_module, "classify_verified_values", recording)
    port = world.port()

    result = settle(port, uuid.UUID(job.job_id), dataclasses.replace(candidate.receipt(), **changes))

    assert_mismatch(result)
    assert asked == []
    assert world.state(job) == untouched
    # A contradiction after the intent holds the slot: the honest receipt does not clear it.
    assert name(settle(port, uuid.UUID(job.job_id), candidate.receipt())) == "FenceHeld"
    assert world.state(job) == untouched
    other, honest = world.seed(candidate={"outcome": signed[0], "failure_reason": signed[1]})
    assert name(settle(port, uuid.UUID(other.job_id), honest.receipt())) == "Finalized"
    assert asked == [signed]


def test_a_pending_row_without_result_id_is_never_settled(world: World) -> None:
    """P2B-DRT-55, IF-5: an invariant break; the row stays PENDING."""
    job, candidate = world.seed(candidate={"null_result_id": True})

    assert_invariant_fault(world, job, candidate.receipt(), "PENDING_ROW_WITHOUT_RESULT_ID")


def test_stored_bytes_that_no_longer_parse_are_a_fault_with_their_category(world: World) -> None:
    """GA-4: never a verdict; the row stays PENDING and keeps blocking fallback."""
    job, candidate = world.seed()
    drifted, digest = b"{}", hashlib.sha256(b"{}").digest()
    inbox_id, result_id = uuid.uuid4(), uuid.uuid4()
    world.run(
        "INSERT INTO result_inbox (id, result_id, claimed_job_id, claimed_attempt_id, bound_job_id, "
        "bound_attempt_id, original_envelope_raw, envelope_sha256, received_at) "
        "VALUES (:i, :r, :j, :a, :j, :a, :raw, :sha, :t)",
        i=inbox_id,
        r=result_id,
        j=job.job_id,
        a=job.attempt_id,
        raw=drifted,
        sha=digest,
        t=candidate.received_at,
    )
    receipt = dataclasses.replace(candidate.receipt(), inbox_id=inbox_id, result_id=result_id, envelope_sha256=digest)

    assert_invariant_fault(world, job, receipt, "SIGNED_EVIDENCE_ENVELOPE_SHAPE")


@pytest.mark.parametrize("kind", ["lookalike", "rejected"])
def test_only_the_verifier_receipt_type_is_accepted(world: World, kind: str) -> None:
    """GA-5 boundary: a lookalike or a rejection carrier is refused."""
    job, candidate = world.seed(candidate={"valid_signature": kind == "lookalike"})
    receipt = candidate.receipt()
    port = world.port()
    opened = port.open_intent(
        uuid.UUID(job.job_id),
        SettlementKind.FINALIZE,
        uuid.uuid4(),
        inbox_id=uuid.UUID(candidate.inbox_id),
        result_id=uuid.UUID(candidate.payload["result_id"]),
    )
    if kind == "lookalike":
        receipt = SimpleNamespace(**{f.name: getattr(receipt, f.name) for f in dataclasses.fields(receipt)})
    untouched = world.state(job)

    with pytest.raises(TypeError):
        port.finalize_one(uuid.UUID(job.job_id), receipt, opened.intent)

    assert world.state(job) == untouched


@pytest.mark.parametrize("missing", ["max_bytes", "max_depth", "owner_instance", "acknowledgement_capacity"])
def test_parser_limits_have_no_default(missing: str) -> None:
    arguments: dict[str, Any] = {
        "max_bytes": 1, "max_depth": 1, "owner_instance": uuid.uuid4(), "acknowledgement_capacity": 1,
    }
    del arguments[missing]

    with pytest.raises(TypeError):
        FinalizationRepository(object(), **arguments)  # type: ignore[arg-type]


def test_every_timestamp_of_the_commit_is_one_database_instant(world: World) -> None:
    """GA-8/9."""
    job, candidate = world.seed()

    assert name(finalize(world, job, candidate.receipt())) == "Finalized"

    state = world.state(job)
    instant = state["signed"][0]["accepted_at"]
    assert [
        state["signed"][0]["verified_at"],
        state["job"][0]["terminal_at"],
        state["allocation"][0]["released_at"],
        inbox_row(state, candidate.inbox_id)["processed_at"],
        state["contribution"][0]["applied_at"],
        state["contribution"][0]["updated_at"],
        state["aggregate"][0]["updated_at"],
    ] == [instant] * 7
    assert candidate.received_at < instant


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
    intent = open_for(port, uuid.UUID(job.job_id), receipt)

    with pytest.raises(DependencyUnavailable) as caught:
        port.finalize_one(uuid.UUID(job.job_id), receipt, intent)

    assert caught.value.sqlstate == "P0001"
    assert world.state(job) == untouched


def test_a_commit_postgresql_refuses_is_reported_rolled_back(world: World) -> None:
    job, candidate = world.seed()
    world.run(
        "CREATE FUNCTION public.fn_p2b14_defer() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '23514'; END $$"
    )
    world.run(
        "CREATE CONSTRAINT TRIGGER trg_p2b14_defer AFTER INSERT ON public.signed_results "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.fn_p2b14_defer()"
    )
    untouched = world.state(job)

    result = finalize(world, job, candidate.receipt())

    assert type(result) is FinalizeRolledBack
    assert (result.sqlstate, str(result.expected.inbox_id)) == ("23514", candidate.inbox_id)
    assert world.state(job) == untouched


class _LostCommitAck(Session):
    def commit(self) -> None:
        super().commit()
        raise RuntimeError("COMMIT acknowledgement lost")


def test_a_lost_commit_acknowledgement_raises_and_is_not_resent(world: World) -> None:
    """D-20: ``CommitOutcomeUnknown`` is raised after the Session closed; reconciliation is TV2-P2B-15."""
    job, candidate = world.seed()
    instance = uuid.uuid4()
    port = world.port(session_class=_LostCommitAck, owner_instance=instance)
    receipt = candidate.receipt()
    intent = open_for(world.port(owner_instance=instance), uuid.UUID(job.job_id), receipt)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        port.finalize_one(uuid.UUID(job.job_id), receipt, intent)

    assert type(caught.value.expected) is FinalizeExpectation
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
