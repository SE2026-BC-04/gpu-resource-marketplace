"""``TX-RESOLVE-DISPUTE`` on real PostgreSQL under the native ``gpm_manager_app`` login (B-DIS).

The protected verdict is an in-process fake of ``ProtectedVerdictPort``: the real capability (C-COMPARE) is not on
``main`` (see ``test_dispute_pending_dependencies.py``). The candidate grants of ``dispute_pg_support`` are applied by the
owner inside the disposable database. Waiting is on observed lock state, never a sleep.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from dispute_pg_support import (
    MANAGER_LOGIN,
    Disputable,
    apply_candidate_grants,
    blocked_on_lock,
    hold_worker,
    insert_open_dispute,
    seed_job,
    wait_for,
)
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import ProtectedVerdict, Resolution, ResolutionState
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@dataclass
class FakeVerdicts:
    comparison: Comparison | None = None
    expected: C | None = None
    refuse: Refusal | None = None
    entered: threading.Event = field(default_factory=threading.Event)
    gate: threading.Event | None = None
    calls: int = 0

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        self.calls += 1
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(30), "the test never released the verdict"
        if self.refuse is not None:
            return Refused(subject, self.refuse)
        assert self.comparison is not None
        return ProtectedVerdict(subject, self.comparison, self.expected)


def mismatch(expected: C) -> FakeVerdicts:
    return FakeVerdicts(Comparison.MISMATCH, expected)


MATCH = FakeVerdicts(Comparison.MATCH)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    apply_candidate_grants(migrated_database_with_teardown)
    return migrated_database_with_teardown


def resolver(native, verdicts: FakeVerdicts) -> PostgresDisputeResolution:  # noqa: F811
    return PostgresDisputeResolution(
        native(MANAGER_LOGIN), verdicts, lock_timeout_ms=10_000, statement_timeout_ms=15_000
    )


def snapshot(owner: Engine, seeded: Disputable) -> dict[str, object]:
    with owner.connect() as c:
        dispute = c.execute(
            text(
                "SELECT status, decision, resolved_at IS NOT NULL AS resolved, next_retry_at, resolution_attempts, "
                "decision_reason FROM disputes WHERE job_id = :j"
            ),
            {"j": seeded.job_id},
        ).one()
        contribution = c.execute(
            text(
                "SELECT initial_category, effective_category, correction_version, corrected_by_dispute_id::text "
                "FROM job_reputation_contributions WHERE job_id = :j"
            ),
            {"j": seeded.job_id},
        ).one()
        aggregate = c.execute(
            text("SELECT successful_jobs, worker_fault_jobs FROM worker_reputation_aggregates WHERE worker_id = :w"),
            {"w": seeded.worker_id},
        ).one()
        receipt = c.execute(
            text("SELECT md5(payload_jcs_raw || signature_raw || original_envelope_raw) FROM signed_results "
                 "WHERE job_id = :j"),
            {"j": seeded.job_id},
        ).scalar_one()
    return {
        "dispute": tuple(dispute),
        "contribution": tuple(contribution),
        "aggregate": tuple(aggregate),
        "receipt": receipt,
    }


def test_match_rejects_and_touches_no_reputation(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    outcome = resolver(native, MATCH).resolve(UUID(dispute_id))
    assert outcome == Resolution(ResolutionState.RESOLVED, UUID(dispute_id), decision="REJECTED")
    after = snapshot(owner, seeded)
    assert after["dispute"][:3] == ("RESOLVED", "REJECTED", True)  # type: ignore[index]
    assert (after["contribution"], after["aggregate"], after["receipt"]) == (
        before["contribution"],
        before["aggregate"],
        before["receipt"],
    )
    with owner.connect() as c:
        marker = c.execute(
            text("SELECT status, closed_at IS NOT NULL FROM retention_exceptions WHERE dispute_id = :d"),
            {"d": dispute_id},
        ).one()
    assert tuple(marker) == ("CLOSED", True)


@pytest.mark.parametrize(
    ("signed", "expected", "aggregate_before", "aggregate_after"),
    [
        (C.SUCCESS, C.WORKER_FAULT, (1, 0), (0, 1)),
        (C.SUCCESS, C.NONE, (1, 0), (0, 0)),
        (C.WORKER_FAULT, C.SUCCESS, (0, 1), (1, 0)),
        (C.NONE, C.WORKER_FAULT, (0, 0), (0, 1)),
        (C.SUCCESS, C.SUCCESS, (1, 0), (1, 0)),  # UPHELD with a zero net delta
    ],
)
def test_mismatch_upholds_and_corrects_once(
    owner: Engine, native, signed: C, expected: C, aggregate_before: tuple[int, int], aggregate_after: tuple[int, int]  # noqa: F811
) -> None:
    seeded = seed_job(owner, category=signed.value, aggregate=aggregate_before)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    outcome = resolver(native, mismatch(expected)).resolve(UUID(dispute_id))
    assert outcome == Resolution(
        ResolutionState.RESOLVED, UUID(dispute_id), decision="UPHELD", correction_applied=True
    )
    after = snapshot(owner, seeded)
    assert after["dispute"][:3] == ("RESOLVED", "UPHELD", True)  # type: ignore[index]
    assert after["contribution"] == (signed.value, expected.value, 1, dispute_id)
    assert after["aggregate"] == aggregate_after
    assert after["receipt"] == before["receipt"], "the original signed evidence must not change"


def test_replay_is_a_noop(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    adapter = resolver(native, verdicts)
    first = adapter.resolve(UUID(dispute_id))
    settled = snapshot(owner, seeded)
    second = adapter.resolve(UUID(dispute_id))
    assert first.state is ResolutionState.RESOLVED
    assert second == Resolution(ResolutionState.ALREADY_RESOLVED, UUID(dispute_id), decision="UPHELD")
    assert snapshot(owner, seeded) == settled
    assert verdicts.calls == 1, "a resolved Dispute must not ask for a verdict again"


def test_unknown_dispute_is_not_found(owner: Engine, native) -> None:  # noqa: F811
    verdicts = mismatch(C.NONE)
    unknown = UUID("00000000-0000-4000-8000-000000000002")
    assert resolver(native, verdicts).resolve(unknown) == Resolution(ResolutionState.NOT_FOUND, unknown)
    assert verdicts.calls == 0


def test_refused_verdict_leaves_open_and_schedules_the_retry(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    adapter = resolver(native, FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE))
    for attempt in (1, 2):
        assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))
        with owner.connect() as c:
            row = c.execute(
                text(
                    "SELECT status, resolution_attempts, "
                    "next_retry_at - clock_timestamp() BETWEEN interval '14 minutes' AND interval '15 minutes' "
                    "FROM disputes WHERE id = :d"
                ),
                {"d": dispute_id},
            ).one()
        assert tuple(row) == ("OPEN", attempt, True)
    after = snapshot(owner, seeded)
    assert (after["contribution"], after["aggregate"], after["receipt"]) == (
        before["contribution"],
        before["aggregate"],
        before["receipt"],
    )


def test_held_worker_defers_without_a_verdict_or_a_write(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    hold_worker(owner, seeded.worker_id)
    before = snapshot(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    assert resolver(native, verdicts).resolve(UUID(dispute_id)) == Resolution(
        ResolutionState.DEFERRED_HELD, UUID(dispute_id)
    )
    assert verdicts.calls == 0
    assert snapshot(owner, seeded) == before


def test_simultaneous_resolutions_apply_the_correction_once(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    adapter = resolver(native, verdicts)
    barrier = threading.Barrier(2)

    def attempt() -> Resolution:
        barrier.wait(15)
        return adapter.resolve(UUID(dispute_id))

    with ThreadPoolExecutor(2) as pool:
        results = [future.result(60) for future in [pool.submit(attempt), pool.submit(attempt)]]
    assert sorted(result.state.value for result in results) == ["ALREADY_RESOLVED", "RESOLVED"]
    after = snapshot(owner, seeded)
    assert after["aggregate"] == (0, 1), "the net delta must be applied exactly once"
    assert after["contribution"] == ("SUCCESS", "WORKER_FAULT", 1, dispute_id)
    assert verdicts.calls == 1


def test_hold_set_after_the_resolver_took_its_lock_waits_for_the_commit(owner: Engine, native) -> None:  # noqa: F811
    """D02, the commit order where resolution wins: the hold writer needs the exclusive Worker lock the resolver
    holds shared, so the hold lands after the resolution and cannot change it."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    adapter = resolver(native, verdicts)

    def set_hold() -> None:
        with owner.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
                {"w": seeded.worker_id},
            )
            c.execute(
                text(
                    "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(), "
                    "security_hold_version = security_hold_version + 1 WHERE id = :w"
                ),
                {"w": seeded.worker_id},
            )

    with ThreadPoolExecutor(2) as pool:
        resolving = pool.submit(adapter.resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30), "the resolver never reached its verdict"
        holding = pool.submit(set_hold)
        wait_for(
            lambda: blocked_on_lock(owner, owner.url.username, "advisory"),
            what="the hold writer to wait for the Worker lock",
        )
        with owner.connect() as c:
            assert c.execute(text("SELECT status FROM disputes WHERE id = :d"), {"d": dispute_id}).scalar_one() == "OPEN"
        verdicts.gate.set()
        outcome = resolving.result(30)
        holding.result(30)
    assert outcome.state is ResolutionState.RESOLVED
    after = snapshot(owner, seeded)
    assert after["dispute"][:2] == ("RESOLVED", "UPHELD")  # type: ignore[index]
    assert after["aggregate"] == (0, 1)
    with owner.connect() as c:
        assert c.execute(text("SELECT security_hold FROM workers WHERE id = :w"), {"w": seeded.worker_id}).scalar_one()


def test_without_the_dispute_grants_the_resolver_fails_closed(
    migrated_database_with_teardown: Engine, native  # noqa: F811
) -> None:
    seeded = seed_job(migrated_database_with_teardown)
    dispute_id = insert_open_dispute(migrated_database_with_teardown, seeded)
    adapter = resolver(native, mismatch(C.NONE))
    with pytest.raises(DependencyUnavailable):
        adapter.resolve(UUID(dispute_id))
    assert snapshot(migrated_database_with_teardown, seeded)["dispute"][:2] == ("OPEN", None)  # type: ignore[index]
