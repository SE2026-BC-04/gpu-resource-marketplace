"""``TX-RESOLVE-DISPUTE`` on real PostgreSQL under the native ``gpm_manager_app`` login (B-DIS).

The protected verdict is an in-process fake of ``ProtectedVerdictPort``: the real capability (C-COMPARE) is not on
``main`` (see ``test_dispute_pending_dependencies.py``). The grants and guards are the ones migration ``0028_dispute_authority``
installs. Waiting is on observed lock state, never a sleep.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from dataclasses import dataclass, field
from typing import ClassVar
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from dispute_pg_support import (
    API_LOGIN,
    MANAGER_LOGIN,
    Disputable,
    blocked_on_lock,
    hold_worker,
    insert_open_dispute,
    revoke_authority_grants,
    seed_job as _seed_job,
    wait_for,
    window_closed,
)
from gpu_marketplace.disputes.comparison_ports import Comparison, DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.comparison import COMPARISON_RULE_REVISION
from gpu_marketplace.disputes.resolution_ports import EvidenceVersion, ProtectedVerdict, Resolution, ResolutionState
from gpu_marketplace.jobs.reputation_policy import ReputationCategory as C
from gpu_marketplace.disputes.filing_ports import Filed, FilingRefused, FilingRequest
from gpu_marketplace.disputes.policy import DISPUTE_WINDOW, FilingRefusal, next_retry_due
from gpu_marketplace.jobs.cancel_ports import CommitOutcomeUnknown
from gpu_marketplace.repositories.dispute_filing import PostgresDisputeFiling
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from test_manager_phase3_chain_index_resource_adapter import _owned_resources, _shutdown
from test_manager_threaded_unit_of_work import _bridge
from test_outbox_delivery_postgres import native  # noqa: F401 - fixture


@dataclass
class FakeVerdicts:
    comparison: Comparison | None = None
    expected: C | None = None
    refuse: Refusal | None = None
    entered: threading.Event = field(default_factory=threading.Event)
    gate: threading.Event | None = None
    calls: int = 0
    other_subject: bool = False  # answer about a subject that was not asked for
    rule_revision: str = COMPARISON_RULE_REVISION
    stale_receipt: bool = False  # name a receipt version that is not the persisted one
    source: ClassVar[Engine | None] = None  # the owner engine the evidence versions are attested from

    def _attest(self, subject: DisputeSubject) -> EvidenceVersion:
        assert self.source is not None
        with self.source.connect() as c:
            row = c.execute(
                text(
                    "SELECT r.evidence_version AS reference, s.evidence_version AS receipt FROM signed_results s "
                    "JOIN simulation_references r ON r.job_id = s.job_id WHERE s.result_id = :r"
                ),
                {"r": subject.result_id},
            ).one_or_none()
        if row is None:
            return EvidenceVersion(uuid4(), uuid4())
        return EvidenceVersion(row.reference, uuid4() if self.stale_receipt else row.receipt)

    def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
        self.calls += 1
        if self.other_subject:
            subject = DisputeSubject(uuid4(), uuid4(), uuid4())
        evidence = self._attest(subject)  # taken before the gate: a test changes the evidence while it is held
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(30), "the test never released the verdict"
        if self.refuse is not None:
            return Refused(subject, self.refuse)
        assert self.comparison is not None
        return ProtectedVerdict(subject, self.comparison, self.expected, evidence, self.rule_revision)


def mismatch(expected: C) -> FakeVerdicts:
    return FakeVerdicts(Comparison.MISMATCH, expected)


MATCH = FakeVerdicts(Comparison.MATCH)


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


@pytest.fixture(autouse=True)
def _attested_from_the_database(owner: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeVerdicts, "source", owner)


def seed_job(engine: Engine, **options) -> Disputable:  # type: ignore[no-untyped-def]
    """The shared seed plus the simulation reference of a Job with a receipt, so it has an evidence pair."""
    seeded = _seed_job(engine, **options)
    if seeded.result_id is not None:
        with engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, "
                    "expected_digest) VALUES (:j, 7, 'v1', 'SUCCESS', :d)"
                ),
                {"j": seeded.job_id, "d": "sha256:" + "0" * 64},
            )
    return seeded


def assume_ready(_report) -> None:  # type: ignore[no-untyped-def]
    """Stands in for the readiness inspection; the real one is in ``test_dispute_evidence_readiness_postgres.py``."""


def resolver(native, verdicts: FakeVerdicts) -> PostgresDisputeResolution:  # noqa: F811
    return PostgresDisputeResolution(
        native(MANAGER_LOGIN), verdicts, lock_timeout_ms=10_000, statement_timeout_ms=15_000, readiness=assume_ready
    )


def resolve_as_manager(native, verdicts: FakeVerdicts, dispute_id: UUID, sessions=None) -> Resolution:  # noqa: F811
    """The real resolver over per-UoW Manager admission, as one owned logical operation."""

    async def run() -> Resolution:
        resources, admission, executors = _owned_resources(lambda _completion: None)
        try:
            resolution = PostgresDisputeResolution(
                sessions or native(MANAGER_LOGIN),
                verdicts,
                lock_timeout_ms=10_000,
                statement_timeout_ms=15_000,
                readiness=assume_ready,
                wrap_unit_of_work=lambda unit: _bridge(resources, unit),
            )
            return await resources.run_threaded_operation(
                ("dispute", dispute_id), lambda _operation: resolution.resolve(dispute_id)
            )
        finally:
            await _shutdown(admission, executors)

    return asyncio.run(run())


def test_match_resolves_through_per_uow_manager_admission(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = UUID(insert_open_dispute(owner, seeded, marker=True))
    assert resolve_as_manager(native, MATCH_REJECTING(), dispute_id) == Resolution(
        ResolutionState.RESOLVED, dispute_id, decision="REJECTED"
    )


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_commit_through_admission_is_reconciled_by_a_new_resolve(
    owner: Engine, native, durable: bool  # noqa: F811
) -> None:
    seeded = seed_job(owner)
    dispute_id = UUID(insert_open_dispute(owner, seeded, marker=True))
    with pytest.raises(CommitOutcomeUnknown):
        resolve_as_manager(
            native, MATCH_REJECTING(), dispute_id, _losing_the_ack(native(MANAGER_LOGIN), durable=durable)
        )
    again = resolve_as_manager(native, MATCH_REJECTING(), dispute_id)  # reads first: never a blind second write
    assert again.state is (ResolutionState.ALREADY_RESOLVED if durable else ResolutionState.RESOLVED)
    assert again.decision == "REJECTED"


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


def retry_state(owner: Engine, dispute_id: str):  # type: ignore[no-untyped-def]
    with owner.connect() as c:
        return c.execute(
            text(
                "SELECT status, resolution_attempts, next_retry_at, "
                "next_retry_at - clock_timestamp() BETWEEN interval '14 minutes' AND interval '15 minutes' AS in_window "
                "FROM disputes WHERE id = :d"
            ),
            {"d": dispute_id},
        ).one()


def make_due(owner: Engine, dispute_id: str) -> None:
    with owner.begin() as c:
        c.execute(text("UPDATE disputes SET next_retry_at = clock_timestamp() - interval '1 second' WHERE id = :d"), {"d": dispute_id})


def test_refused_verdict_leaves_open_and_schedules_the_retry(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    verdicts = FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE)
    adapter = resolver(native, verdicts)
    for attempt in (1, 2):  # the first attempt is due immediately; the second only once its due time has passed
        assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))
        state = retry_state(owner, dispute_id)
        assert (state.status, state.resolution_attempts, state.in_window) == ("OPEN", attempt, True)
        make_due(owner, dispute_id)
    after = snapshot(owner, seeded)
    assert (after["contribution"], after["aggregate"], after["receipt"]) == (
        before["contribution"],
        before["aggregate"],
        before["receipt"],
    )


def test_a_verdict_of_another_rule_revision_is_a_refusal_and_corrects_nothing(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    verdicts = FakeVerdicts(Comparison.MISMATCH, C.WORKER_FAULT, rule_revision="c04a-2")
    adapter = resolver(native, verdicts)

    assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))

    state = retry_state(owner, dispute_id)
    assert (state.status, state.resolution_attempts, state.in_window) == ("OPEN", 1, True)
    after = snapshot(owner, seeded)
    assert (after["contribution"], after["aggregate"], after["receipt"]) == (
        before["contribution"],
        before["aggregate"],
        before["receipt"],
    )


def test_retry_schedule_equals_the_pure_grid_and_does_not_slide(owner: Engine, native) -> None:  # noqa: F811
    """R291-02 alignment with PR #287: the next due instant is the previous due instant plus whole 900 second steps."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    with owner.begin() as c:  # due 40 minutes ago: two whole steps are missed
        c.execute(text("UPDATE disputes SET next_retry_at = clock_timestamp() - interval '40 minutes' WHERE id = :d"), {"d": dispute_id})
        previous = c.execute(text("SELECT next_retry_at, clock_timestamp() FROM disputes WHERE id = :d"), {"d": dispute_id}).one()
    adapter = resolver(native, FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE))
    assert adapter.resolve(UUID(dispute_id)).state is ResolutionState.RETRY_SCHEDULED
    stored = retry_state(owner, dispute_id).next_retry_at
    earliest = next_retry_due(previous[0], previous[1])
    latest = next_retry_due(previous[0], previous[1] + timedelta(seconds=30))
    assert earliest <= stored <= latest
    assert (stored - previous[0]) % timedelta(seconds=900) == timedelta(0), "must sit on the original grid"


def _losing_the_ack(sessions: sessionmaker[Session], *, durable: bool) -> sessionmaker[Session]:
    class LostAck(Session):
        def commit(self) -> None:
            if durable:
                super().commit()
            raise OperationalError(None, None, ConnectionError("lost"))

    return sessionmaker(sessions.kw["bind"], class_=LostAck)


@pytest.mark.parametrize("durable", [True, False], ids=["committed", "lost"])
def test_an_unknown_commit_of_the_retry_schedule_is_reconciled_without_a_second_attempt(
    owner: Engine, native, durable: bool  # noqa: F811
) -> None:
    """R291-02: the acknowledgement of the scheduling COMMIT is lost. A replay is either the first scheduling (the commit
    was not durable) or NOT_DUE (it was): never a second increment and never a postponed due time."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    losing = PostgresDisputeResolution(
        _losing_the_ack(native(MANAGER_LOGIN), durable=durable),
        FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE),
        lock_timeout_ms=10_000,
        statement_timeout_ms=15_000,
        readiness=assume_ready,
    )
    with pytest.raises(CommitOutcomeUnknown):
        losing.resolve(UUID(dispute_id))
    after_unknown = retry_state(owner, dispute_id)
    assert (after_unknown.status, after_unknown.resolution_attempts) == ("OPEN", 1 if durable else 0)
    assert (after_unknown.next_retry_at is not None) is durable

    replay_verdicts = FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE)
    replay = resolver(native, replay_verdicts)
    expected = (
        [ResolutionState.NOT_DUE, ResolutionState.NOT_DUE]
        if durable
        else [ResolutionState.RETRY_SCHEDULED, ResolutionState.NOT_DUE]
    )
    assert [replay.resolve(UUID(dispute_id)).state for _ in expected] == expected
    settled = retry_state(owner, dispute_id)
    assert settled.resolution_attempts == 1, "exactly one attempt is recorded however the acknowledgement was lost"
    assert settled.in_window is True
    if durable:
        assert settled.next_retry_at == after_unknown.next_retry_at, "the durable due time must not move"
        assert replay_verdicts.calls == 0
    else:
        assert replay_verdicts.calls == 1


def test_a_dispute_that_is_not_due_is_neither_asked_nor_written(owner: Engine, native) -> None:  # noqa: F811
    """R291-02: an immediate replay after a refusal neither calls the verdict nor postpones the due time."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE)
    adapter = resolver(native, verdicts)
    assert adapter.resolve(UUID(dispute_id)).state is ResolutionState.RETRY_SCHEDULED
    scheduled = retry_state(owner, dispute_id)
    for _ in range(3):
        assert adapter.resolve(UUID(dispute_id)) == Resolution(ResolutionState.NOT_DUE, UUID(dispute_id))
    unchanged = retry_state(owner, dispute_id)
    assert (unchanged.resolution_attempts, unchanged.next_retry_at) == (1, scheduled.next_retry_at)
    assert verdicts.calls == 1


def test_a_future_due_time_blocks_even_a_resolving_verdict(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    with owner.begin() as c:
        c.execute(text("UPDATE disputes SET next_retry_at = clock_timestamp() + interval '10 minutes' WHERE id = :d"), {"d": dispute_id})
    verdicts = mismatch(C.WORKER_FAULT)
    before = snapshot(owner, seeded)
    assert resolver(native, verdicts).resolve(UUID(dispute_id)) == Resolution(ResolutionState.NOT_DUE, UUID(dispute_id))
    assert verdicts.calls == 0
    assert snapshot(owner, seeded) == before


def test_concurrent_refusals_schedule_exactly_one_retry(owner: Engine, native) -> None:  # noqa: F811
    """R291-02: simultaneous callers serialize on the Dispute lock; the second one finds it not due."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE)
    adapter = resolver(native, verdicts)
    barrier = threading.Barrier(3)

    def attempt() -> Resolution:
        barrier.wait(15)
        return adapter.resolve(UUID(dispute_id))

    with ThreadPoolExecutor(3) as pool:
        results = [future.result(60) for future in [pool.submit(attempt) for _ in range(3)]]
    assert sorted(result.state.value for result in results) == ["NOT_DUE", "NOT_DUE", "RETRY_SCHEDULED"]
    state = retry_state(owner, dispute_id)
    assert (state.resolution_attempts, state.in_window) == (1, True)
    # Option A: every caller may ask before the locks; only the first one under the locks records the retry.
    assert 1 <= verdicts.calls <= 3


def test_a_refusal_about_another_subject_schedules_nothing(owner: Engine, native) -> None:  # noqa: F811
    """R291-03: the subject is validated for a refusal as well as for a verdict."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = FakeVerdicts(refuse=Refusal.REFERENCE_UNAVAILABLE, other_subject=True)
    with pytest.raises(DependencyUnavailable):
        resolver(native, verdicts).resolve(UUID(dispute_id))
    state = retry_state(owner, dispute_id)
    assert (state.status, state.resolution_attempts, state.next_retry_at) == ("OPEN", 0, None)


def test_a_verdict_about_another_subject_decides_nothing(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.other_subject = True
    before = snapshot(owner, seeded)
    with pytest.raises(DependencyUnavailable):
        resolver(native, verdicts).resolve(UUID(dispute_id))
    assert snapshot(owner, seeded) == before


def test_a_fault_after_the_correction_rolls_the_whole_resolution_back(owner: Engine, native) -> None:  # noqa: F811
    """R291-04 atomic rollback: the aggregate would go negative, the CHECK fires after the contribution was corrected."""
    seeded = seed_job(owner, category="SUCCESS", aggregate=(0, 0))
    dispute_id = insert_open_dispute(owner, seeded, marker=True)
    before = snapshot(owner, seeded)
    with pytest.raises(DependencyUnavailable):
        resolver(native, mismatch(C.WORKER_FAULT)).resolve(UUID(dispute_id))
    assert snapshot(owner, seeded) == before
    with owner.connect() as c:
        assert c.execute(text("SELECT status FROM retention_exceptions WHERE dispute_id = :d"), {"d": dispute_id}).scalar_one() == "OPEN"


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
    assert 1 <= verdicts.calls <= 2, "a caller may hold a verdict that the locks then discard, never more"


def set_worker_hold(owner: Engine, worker_id: str) -> None:
    with owner.begin() as c:
        c.execute(text("SET LOCAL session_replication_role = replica"))
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
            {"w": worker_id},
        )
        c.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(), "
                "security_hold_version = security_hold_version + 1 WHERE id = :w"
            ),
            {"w": worker_id},
        )


def test_the_verdict_is_computed_while_no_domain_lock_is_held(owner: Engine, native) -> None:  # noqa: F811
    """DEC-P3-BDIS-COMPARE-CALL-05: while the provider runs, the exclusive Worker lock, the Dispute row lock and the
    Listing and Job row locks are all free, and no transaction of the Manager login is open."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    adapter = resolver(native, verdicts)
    with ThreadPoolExecutor(1) as pool:
        resolving = pool.submit(adapter.resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30), "the resolver never reached its verdict"
        with owner.begin() as c:
            c.execute(text("SET LOCAL lock_timeout = '1s'"))
            assert c.execute(
                text(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
                ),
                {"w": seeded.worker_id},
            ).scalar_one(), "the Worker lock must be free while the provider runs"
            for table, key in (("disputes", "id"), ("jobs", "id")):
                row = dispute_id if table == "disputes" else seeded.job_id
                assert c.execute(
                    text(f"SELECT {key} FROM {table} WHERE {key} = :r FOR UPDATE NOWAIT"), {"r": row}
                ).one_or_none() is not None, f"{table} must not be locked while the provider runs"
            assert c.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename = :u AND state <> 'idle' "
                    "AND pid <> pg_backend_pid() AND xact_start IS NOT NULL"
                ),
                {"u": MANAGER_LOGIN},
            ).scalar_one() == 0, "the resolver must hold no open transaction while the provider runs"
        verdicts.gate.set()
        assert resolving.result(30).state is ResolutionState.RESOLVED


def test_a_hold_set_while_the_verdict_is_computed_defers_the_resolution(owner: Engine, native) -> None:  # noqa: F811
    """D02 with the verdict off the locks: the hold writer is not blocked by the provider; the resolver then finds the
    hold under its own Worker lock, discards the verdict and writes nothing."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    adapter = resolver(native, verdicts)
    with ThreadPoolExecutor(1) as pool:
        resolving = pool.submit(adapter.resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30), "the resolver never reached its verdict"
        set_worker_hold(owner, seeded.worker_id)  # returns at once: nothing holds the Worker lock
        before = snapshot(owner, seeded)
        verdicts.gate.set()
        assert resolving.result(30) == Resolution(ResolutionState.DEFERRED_HELD, UUID(dispute_id))
    assert snapshot(owner, seeded) == before
    assert before["dispute"][:2] == ("OPEN", None)  # type: ignore[index]


def test_a_dispute_resolved_first_stays_immutable(owner: Engine, native) -> None:  # noqa: F811
    """Two callers hold a verdict; the faster one resolves. The slower one finds RESOLVED under the locks and writes
    nothing, whatever its own verdict says."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    slow = mismatch(C.WORKER_FAULT)
    slow.gate = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(resolver(native, slow).resolve, UUID(dispute_id))
        assert slow.entered.wait(30)
        first = resolver(native, MATCH_REJECTING()).resolve(UUID(dispute_id))
        assert first == Resolution(ResolutionState.RESOLVED, UUID(dispute_id), decision="REJECTED")
        settled = snapshot(owner, seeded)
        slow.gate.set()
        assert waiting.result(30) == Resolution(ResolutionState.ALREADY_RESOLVED, UUID(dispute_id), decision="REJECTED")
    assert snapshot(owner, seeded) == settled
    assert settled["aggregate"] == (1, 0)


def MATCH_REJECTING() -> FakeVerdicts:  # noqa: N802 - a fresh fake per caller
    return FakeVerdicts(Comparison.MATCH)


def test_a_subject_that_changed_before_the_locks_discards_the_verdict(owner: Engine, native) -> None:  # noqa: F811
    """The verdict names one signed result; under the locks the Dispute points at another. Nothing is decided."""
    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    adapter = resolver(native, verdicts)
    with ThreadPoolExecutor(1) as pool:
        resolving = pool.submit(adapter.resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30)
        with owner.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(
                text("UPDATE disputes SET signed_result_id = :other WHERE id = :d"),
                {"other": str(uuid4()), "d": dispute_id},
            )
        before = snapshot_unlinked(owner, seeded)
        verdicts.gate.set()
        with pytest.raises(DependencyUnavailable):
            resolving.result(30)
    assert snapshot_unlinked(owner, seeded) == before


def snapshot_unlinked(owner: Engine, seeded: Disputable) -> tuple[object, ...]:
    """The state the resolver could write, read without the receipt join (the Dispute no longer points at it)."""
    with owner.connect() as c:
        return (
            tuple(
                c.execute(
                    text("SELECT status, decision, next_retry_at, resolution_attempts FROM disputes WHERE job_id = :j"),
                    {"j": seeded.job_id},
                ).one()
            ),
            tuple(
                c.execute(
                    text(
                        "SELECT effective_category, correction_version FROM job_reputation_contributions WHERE job_id = :j"
                    ),
                    {"j": seeded.job_id},
                ).one()
            ),
            tuple(
                c.execute(
                    text(
                        "SELECT successful_jobs, worker_fault_jobs FROM worker_reputation_aggregates WHERE worker_id = :w"
                    ),
                    {"w": seeded.worker_id},
                ).one()
            ),
        )


def test_an_unavailable_provider_creates_no_resolution_or_correction(owner: Engine, native) -> None:  # noqa: F811
    class Down:
        def verdict(self, subject: DisputeSubject) -> ProtectedVerdict | Refused:
            raise RuntimeError("provider down")

    seeded = seed_job(owner, aggregate=(1, 0))
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    with pytest.raises(RuntimeError):
        PostgresDisputeResolution(
            native(MANAGER_LOGIN), Down(), lock_timeout_ms=10_000, statement_timeout_ms=15_000, readiness=assume_ready
        ).resolve(UUID(dispute_id))
    assert snapshot(owner, seeded) == before


def test_without_the_dispute_grants_the_resolver_fails_closed(
    migrated_database_with_teardown: Engine, native  # noqa: F811
) -> None:
    revoke_authority_grants(migrated_database_with_teardown)
    seeded = seed_job(migrated_database_with_teardown)
    dispute_id = insert_open_dispute(migrated_database_with_teardown, seeded)
    adapter = resolver(native, mismatch(C.NONE))
    with pytest.raises(DependencyUnavailable):
        adapter.resolve(UUID(dispute_id))
    assert snapshot(migrated_database_with_teardown, seeded)["dispute"][:2] == ("OPEN", None)  # type: ignore[index]


_REVERSION = "UPDATE simulation_references SET job_id = job_id WHERE job_id = :j"
_DELETION = "DELETE FROM simulation_references WHERE job_id = :j"
_REPLACEMENT = (
    "WITH gone AS (DELETE FROM simulation_references WHERE job_id = :j RETURNING *) "
    "INSERT INTO simulation_references (job_id, seed_value, algorithm_version, expected_outcome, expected_digest) "
    "SELECT job_id, seed_value, algorithm_version, expected_outcome, expected_digest FROM gone"
)


def assert_stale_verdict_wrote_nothing(owner: Engine, dispute_id: str, seeded: Disputable, before: dict) -> None:
    after = snapshot(owner, seeded)
    assert after["dispute"][:3] == ("OPEN", None, False)  # type: ignore[index]
    assert (after["contribution"], after["aggregate"], after["receipt"]) == (
        before["contribution"],
        before["aggregate"],
        before["receipt"],
    )
    scheduled = retry_state(owner, dispute_id)
    assert (scheduled.resolution_attempts, scheduled.next_retry_at is not None) == (1, True)


@pytest.mark.parametrize("comparison", ["match", "mismatch"])
@pytest.mark.parametrize("change", [_REVERSION, _DELETION, _REPLACEMENT], ids=["reversion", "deletion", "replacement"])
def test_evidence_changed_after_the_verdict_and_before_the_locks_discards_the_verdict(
    owner: Engine, native, change: str, comparison: str  # noqa: F811
) -> None:
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    verdicts = FakeVerdicts(Comparison.MATCH) if comparison == "match" else mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(resolver(native, verdicts).resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30)
        with owner.begin() as c:
            c.execute(text(change), {"j": seeded.job_id})
        verdicts.gate.set()
        outcome = running.result(30)
    assert outcome == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))
    assert_stale_verdict_wrote_nothing(owner, dispute_id, seeded, before)


@pytest.mark.parametrize("change", [_REVERSION, _DELETION], ids=["reversion", "deletion"])
def test_the_resolver_waits_for_an_uncommitted_evidence_writer_and_then_sees_its_change(
    owner: Engine, native, change: str  # noqa: F811
) -> None:
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with owner.begin() as writer:
            writer.execute(text(change), {"j": seeded.job_id})  # the row trigger holds the fence to the COMMIT
            running = pool.submit(resolver(native, mismatch(C.WORKER_FAULT)).resolve, UUID(dispute_id))
            wait_for(lambda: blocked_on_lock(owner, MANAGER_LOGIN, "advisory"), what="the resolver at the fence")
            assert not running.done()
        outcome = running.result(30)
    assert outcome == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))
    assert_stale_verdict_wrote_nothing(owner, dispute_id, seeded, before)


def test_a_verdict_of_another_receipt_version_is_stale(owner: Engine, native) -> None:  # noqa: F811
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.stale_receipt = True
    assert resolver(native, verdicts).resolve(UUID(dispute_id)).state is ResolutionState.RETRY_SCHEDULED
    assert_stale_verdict_wrote_nothing(owner, dispute_id, seeded, before)


def test_rows_restored_with_their_old_versions_cannot_reuse_a_verdict_after_the_restore_runbook(
    owner: Engine, native  # noqa: F811
) -> None:
    """B-DIS 0031 restore runbook (D3, packet test 11): a restore keeps the old versions, the re-versioning ends them."""
    seeded = seed_job(owner)
    dispute_id = insert_open_dispute(owner, seeded)
    before = snapshot(owner, seeded)
    verdicts = mismatch(C.WORKER_FAULT)
    verdicts.gate = threading.Event()
    pair = text(
        "SELECT r.evidence_version, s.evidence_version FROM simulation_references r "
        "JOIN signed_results s ON s.job_id = r.job_id WHERE r.job_id = :j"
    )

    def current() -> tuple:
        with owner.connect() as c:
            return tuple(c.execute(pair, {"j": seeded.job_id}).one())

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(resolver(native, verdicts).resolve, UUID(dispute_id))
        assert verdicts.entered.wait(30)
        captured = current()
        with owner.begin() as c:  # a restore: triggers are off, so the old versions come back with the rows
            c.execute(text("SET LOCAL session_replication_role = replica"))
            for table in ("simulation_references", "signed_results"):
                c.execute(
                    text(f"CREATE TEMP TABLE restored_{table} ON COMMIT DROP AS SELECT * FROM {table} WHERE job_id = :j"),
                    {"j": seeded.job_id},
                )
                c.execute(text(f"DELETE FROM {table} WHERE job_id = :j"), {"j": seeded.job_id})
                c.execute(text(f"INSERT INTO {table} SELECT * FROM restored_{table}"))
        assert current() == captured  # the restore alone would leave the old verdict valid
        with owner.begin() as c:  # runbook step 4: lock the Job row, then re-version the reference
            c.execute(text("SELECT 1 FROM jobs WHERE id = :j FOR UPDATE"), {"j": seeded.job_id})
            c.execute(text(_REVERSION), {"j": seeded.job_id})
        restored = current()
        assert restored[0] != captured[0] and restored[1] == captured[1]
        verdicts.gate.set()
        outcome = running.result(30)

    assert outcome == Resolution(ResolutionState.RETRY_SCHEDULED, UUID(dispute_id))
    assert_stale_verdict_wrote_nothing(owner, dispute_id, seeded, before)


def test_bacc_r06_r07_a_filing_and_the_resolution_race_across_the_cutoff_and_correct_once(
    owner: Engine, native  # noqa: F811
) -> None:
    """B-ACC R06/R07: a lawful Dispute, then its resolution and a second filing wait on one Job lock while 168h pass."""
    seeded = seed_job(owner, terminal_age=DISPUTE_WINDOW - timedelta(seconds=6))
    filing = PostgresDisputeFiling(native(API_LOGIN), lock_timeout_ms=10_000, statement_timeout_ms=15_000)
    request = FilingRequest(requester_id=UUID(seeded.client_id), job_id=UUID(seeded.job_id), reason="wrong outcome")
    opened = filing.file(request)
    assert isinstance(opened, Filed)
    adapter = resolver(native, mismatch(C.WORKER_FAULT))

    holder = owner.connect()
    try:
        holder.exec_driver_sql("BEGIN")
        holder.execute(text("SELECT id FROM jobs WHERE id = :j FOR UPDATE"), {"j": seeded.job_id})
        with ThreadPoolExecutor(2) as pool:
            resolving = pool.submit(adapter.resolve, opened.dispute_id)
            wait_for(lambda: blocked_on_lock(owner, MANAGER_LOGIN), what="the resolution to wait")
            again = pool.submit(filing.file, request)
            wait_for(lambda: blocked_on_lock(owner, API_LOGIN), what="the second filing to wait")
            wait_for(lambda: window_closed(owner, seeded.job_id), what="the window to close")
            holder.rollback()
            resolved, second = resolving.result(30), again.result(30)
    finally:
        holder.close()

    # Filed inside the window, resolved after it: the cutoff bounds filing, never adjudication.
    assert (resolved.state, resolved.decision, resolved.correction_applied) == (ResolutionState.RESOLVED, "UPHELD", True)
    assert second in (FilingRefused(FilingRefusal.ALREADY_FILED), FilingRefused(FilingRefusal.WINDOW_CLOSED))
    assert adapter.resolve(opened.dispute_id).state is ResolutionState.ALREADY_RESOLVED
    with owner.connect() as c:
        row = c.execute(
            text(
                "SELECT (SELECT count(*) FROM disputes WHERE job_id = :j) AS disputes, effective_category,"
                " correction_version, corrected_by_dispute_id FROM job_reputation_contributions WHERE job_id = :j"
            ),
            {"j": seeded.job_id},
        ).one()
        totals = c.execute(
            text("SELECT successful_jobs, worker_fault_jobs FROM worker_reputation_aggregates WHERE worker_id = :w"),
            {"w": seeded.worker_id},
        ).one()
    assert tuple(row) == (1, "WORKER_FAULT", 1, opened.dispute_id)
    assert tuple(totals) == (0, 1)
