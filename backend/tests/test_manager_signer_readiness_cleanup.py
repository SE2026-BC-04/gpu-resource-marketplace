"""P2C-SIGN, review R02: the key snapshot is one DB operation that owns its cleanup.

``read_key_snapshot`` has the shape ``ManagerResourceAdmission.submit_db`` calls (report
sink first); ``prove`` does the HTTP part afterwards. The admission here is the real one;
the key read provider is a stand-in, so this is component evidence only (no database, no
Manager wiring).
"""

from __future__ import annotations

import asyncio
from uuid import UUID

import pytest

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import ManagerResourceAdmission, ManagerResourceLane
from gpu_marketplace.manager.signer_readiness import (
    SignerKeyReadOwnershipFault,
    SignerKeyReadV1,
    SignerNotReady,
    SignerNotReadyReason as Reason,
)
from gpu_marketplace.repositories.unit_of_work import Cleanup, DependencyUnavailable, TransactionOwnershipLost
from test_manager_resource_admission import _budget, _close, _vector
from test_manager_signer_readiness import SECRET_DETAIL, World, _assert_not_ready

CLEAN = UowCleanupReport(
    CleanupDisposition.CLEAN, frozenset({CleanupEvidence.SESSION_CLOSED, CleanupEvidence.CHECKOUT_ENDED})
)
UNRESOLVED = UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())


@pytest.fixture
def world() -> World:
    return World()


def _reporting_port(world: World, report_value=CLEAN, failure: BaseException | None = None) -> list:
    """Make the fake port accept a sink, publish ``report_value`` and optionally fail."""
    sinks: list = []
    read = world.keys.read_active_worker_keys

    def with_report(worker_id: UUID, *, report=None):
        sinks.append(report)
        if report is not None:
            report(report_value)
        if failure is not None:
            raise failure
        return read(worker_id)

    world.keys.read_active_worker_keys = with_report
    return sinks


def _unresolved(error: Exception) -> Exception:
    error.uow_cleanup = Cleanup.UNRESOLVED
    return error


def test_the_sink_is_handed_to_the_port_unchanged_and_only_when_given(world) -> None:
    sinks = _reporting_port(world)
    published: list = []
    verifier = world.verifier()

    read = verifier.read_key_snapshot(published.append, world.worker_id)

    assert type(read) is SignerKeyReadV1 and published == [CLEAN]
    assert sinks == [published.append]
    verifier.read_key_snapshot(None, world.worker_id)
    assert sinks[1] is None


def test_a_port_without_the_report_keyword_still_works_without_a_sink(world) -> None:
    assert type(world.verify()) is SignerReadiness


def test_reading_sends_nothing_and_proving_reads_nothing(world) -> None:
    verifier = world.verifier()

    read = verifier.read_key_snapshot(None, world.worker_id)
    assert world.events == ["session_open", "session_close"]
    assert "public_key" not in repr(read)

    assert type(verifier.prove(read)) is SignerReadiness
    assert world.events == ["session_open", "session_close", "http"]


def test_kl34_time_between_the_read_and_the_proof_counts_toward_the_ttl(world) -> None:
    verifier = world.verifier()
    read = verifier.read_key_snapshot(None, world.worker_id)
    world.clock.elapsed += 7.0

    _assert_not_ready(world, verifier.prove(read), Reason.PROOF_EXPIRED)
    assert "http" not in world.events


@pytest.mark.parametrize(
    "failure",
    [
        lambda: _unresolved(DependencyUnavailable()),
        lambda: _unresolved(RuntimeError(SECRET_DETAIL)),
        lambda: TransactionOwnershipLost(None),
    ],
    ids=["unresolved-release", "unresolved-other", "ownership-lost"],
)
@pytest.mark.parametrize("managed", [True, False], ids=["with-sink", "without-sink"])
def test_an_ownership_fault_is_raised_and_never_becomes_not_ready(world, failure, managed) -> None:
    _reporting_port(world, UNRESOLVED, failure())
    verifier = world.verifier()

    with pytest.raises(SignerKeyReadOwnershipFault) as raised:
        if managed:
            verifier.read_key_snapshot([].append, world.worker_id)
        else:
            verifier.verify(world.worker_id)

    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert SECRET_DETAIL not in str(raised.value) + repr(raised.value)
    assert "http" not in world.events


def test_a_port_that_cannot_take_the_sink_is_an_ownership_fault(world) -> None:
    with pytest.raises(SignerKeyReadOwnershipFault):
        world.verifier().read_key_snapshot([].append, world.worker_id)


def test_an_ordinary_read_failure_with_a_clean_release_is_not_ready(world) -> None:
    _reporting_port(world, CLEAN, DependencyUnavailable())

    outcome = world.verifier().read_key_snapshot([].append, world.worker_id)

    assert type(outcome) is SignerNotReady and outcome.reason is Reason.KEY_SNAPSHOT_UNAVAILABLE


def _submit_read(world: World):
    """Run the snapshot through the real admission; return (completion, snapshot, verifier)."""

    async def scenario():
        general, deadline = BoundedExecutor(max_workers=3, max_pending=0), BoundedExecutor(max_workers=1, max_pending=0)
        candidate = BoundedExecutor(max_workers=1, max_pending=0)
        admission = ManagerResourceAdmission(
            _budget(),
            lane_executors={
                ManagerResourceLane.SCHEDULER: general,
                ManagerResourceLane.OUTBOX: general,
                ManagerResourceLane.FINALIZATION_CANDIDATE: candidate,
                ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
            },
        )
        verifier = world.verifier()
        completions: list = []
        handle = admission.submit_db(
            ManagerResourceLane.SCHEDULER, _vector(), verifier.read_key_snapshot, world.worker_id,
            on_outcome=completions.append,
        )
        try:
            await handle.wait()
        except SignerKeyReadOwnershipFault:
            pass
        await admission.wait_for_workers_idle()
        snapshot = admission.snapshot()
        try:
            return completions[0], snapshot, verifier
        finally:
            if not snapshot.db_admissions_closed:
                await _close(admission)
            for executor in (general, candidate, deadline):
                await executor.shutdown()

    return asyncio.run(scenario())


def test_submit_db_releases_every_dimension_before_any_http(world) -> None:
    _reporting_port(world)

    completion, snapshot, verifier = _submit_read(world)

    assert completion.outcome.succeeded and not snapshot.db_admissions_closed
    assert snapshot.unresolved_db_ownership == () and snapshot.unresolved_operations == ()
    assert (snapshot.used.executor_slots, snapshot.used.database_connections) == (0, 0)
    assert "http" not in world.events
    assert type(verifier.prove(completion.outcome.value)) is SignerReadiness


def test_submit_db_with_an_unresolved_release_fails_closed(world) -> None:
    _reporting_port(world, UNRESOLVED, _unresolved(DependencyUnavailable()))

    completion, snapshot, _verifier = _submit_read(world)

    assert type(completion.outcome.error) is SignerKeyReadOwnershipFault
    assert snapshot.db_admissions_closed and "http" not in world.events
