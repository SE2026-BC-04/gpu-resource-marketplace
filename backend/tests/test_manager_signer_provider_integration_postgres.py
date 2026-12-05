"""P2C-SIGN: the TV2 key snapshot provider into TV3's G1 gate, through managed admission.

Scope: provider (#170) -> ``read_key_snapshot`` -> signer readiness. Native:
``PostgresActiveWorkerKeyReadV1`` on the real Manager login, run through
``ManagerResourceAdmission.submit_db``. This does NOT prove the real ``submit_db`` wiring:
``_compose`` below is a test composition that itself imposes "prove only after clean
ownership". The Manager wiring is TV1's and is not built here, so this is component
evidence only, not acceptance. The Simulator signer is a synthetic in-process stand-in.
``verify()`` is made to fail in every test. Keys are synthetic and the budgets are explicit
test values. Without the disposable cluster every test is NOT_RUN.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.manager.bounded_executor import BoundedExecutor
from gpu_marketplace.manager.resource_admission import ManagerResourceAdmission, ManagerResourceLane
from gpu_marketplace.manager.signer_readiness import (
    SignerKeyReadOwnershipFault,
    SignerKeyReadV1,
    SignerNotReady,
    SignerNotReadyReason as Reason,
    SignerReadinessVerifier,
)
from test_active_worker_keys_postgres import INSERT, RETIRE, db_time, held, provider, worker
from test_manager_resource_admission import _budget, _close, _vector
from test_manager_signer_readiness import BUDGETS, Clock, Signer, _raw_public
from test_trusted_verification_read_postgres import native, owner  # noqa: F401  (fixtures)

TTL = timedelta(seconds=BUDGETS["proof_ttl_seconds"])


@pytest.fixture(autouse=True)
def _verify_is_forbidden(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: Any) -> None:
        raise AssertionError("verify() bypasses managed admission")

    monkeypatch.setattr(SignerReadinessVerifier, "verify", refused)


@pytest.fixture
def manager(native: dict[str, sessionmaker[Session]]) -> sessionmaker[Session]:  # noqa: F811
    return native["gpm_manager_app"]


class Gate:
    """One Worker, its synthetic signer, and the provider-backed verifier."""

    def __init__(self, engine: Engine, sessions: sessionmaker[Session]) -> None:
        self.engine, self.sessions = engine, sessions
        self.worker_id = worker(engine)
        self.events: list[str] = []
        self.clock = Clock()
        self.signer = Signer(self.events, uuid.uuid4())
        self.signer.clock = self.clock
        self.public = _raw_public(self.signer.private)
        self.snapshots: list[Any] = []
        inner = provider(sessions)
        taken = self.snapshots

        class Recording:
            def read_active_worker_keys(self, worker_id, *, report=None):
                taken.append(inner.read_active_worker_keys(worker_id, report=report))
                return taken[-1]

        self.verifier = SignerReadinessVerifier(
            keys=Recording(), transport=self.signer, monotonic=self.clock.monotonic, **BUDGETS
        )

    def register(self, key_id: uuid.UUID | None = None, raw: bytes | None = None, *, retired=False) -> None:
        values = {"key": key_id or self.signer.key_id, "worker": self.worker_id, "raw": raw or self.public}
        with self.engine.begin() as c:
            c.execute(INSERT, values)
            if retired:
                c.execute(RETIRE, {"key": values["key"]})


def _compose(gate: Gate) -> tuple[Any, Any, Any]:
    """Read through ``submit_db``; prove only on success with no retained ownership.

    Returns ``(completion, admission snapshot, proof or None when prove was not called)``.
    """

    async def scenario():
        executors = [BoundedExecutor(max_workers=n, max_pending=0) for n in (3, 1, 1)]
        general, candidate, deadline = executors
        admission = ManagerResourceAdmission(
            _budget(),
            lane_executors={
                ManagerResourceLane.SCHEDULER: general,
                ManagerResourceLane.OUTBOX: general,
                ManagerResourceLane.FINALIZATION_CANDIDATE: candidate,
                ManagerResourceLane.FINALIZATION_DEADLINE: deadline,
            },
        )
        completions: list = []
        handle = admission.submit_db(
            ManagerResourceLane.SCHEDULER, _vector(), gate.verifier.read_key_snapshot, gate.worker_id,
            on_outcome=completions.append,
        )
        try:
            await handle.wait()
        except SignerKeyReadOwnershipFault:
            pass
        await admission.wait_for_workers_idle()
        resolved = await admission.wait_for_db_ownership_resolution()
        taken = admission.snapshot()
        [completion] = completions
        proof = None
        if completion.outcome.succeeded and resolved and type(completion.outcome.value) is SignerKeyReadV1:
            assert held(gate.sessions) == 0
            assert (taken.used.executor_slots, taken.used.database_connections) == (0, 0)
            assert gate.events == []
            proof = gate.verifier.prove(completion.outcome.value)
        try:
            return completion, taken, proof
        finally:
            if not taken.db_admissions_closed:
                await _close(admission)
            for executor in executors:
                await executor.shutdown()

    return asyncio.run(scenario())


def test_the_provider_key_gets_a_proof_for_that_key_id_and_raw(owner: Engine, manager) -> None:  # noqa: F811
    gate = Gate(owner, manager)
    gate.register(uuid.uuid4(), _raw_public(Signer([], uuid.uuid4()).private), retired=True)
    gate.register()

    completion, taken, proof = _compose(gate)

    assert completion.outcome.value.key.public_key_raw == gate.public
    assert not taken.db_admissions_closed and taken.unresolved_db_ownership == ()
    assert type(proof) is SignerReadiness
    assert (proof.worker_id, proof.key_id) == (gate.worker_id, gate.signer.key_id)
    assert proof.public_key_fingerprint == hashlib.sha256(gate.public).hexdigest()
    assert gate.events == ["http"]


@pytest.mark.parametrize(
    ("active", "retired", "reason"),
    [
        (0, 0, Reason.NO_ACTIVE_KEY),
        (0, 1, Reason.NO_ACTIVE_KEY),
        (2, 0, Reason.MULTIPLE_ACTIVE_KEYS),
        (3, 0, Reason.MULTIPLE_ACTIVE_KEYS),
    ],
    ids=["no-key", "only-retired", "rotation-window", "three-active"],
)
def test_anything_but_one_active_key_is_a_typed_refusal(
    owner: Engine, manager, active: int, retired: int, reason: Reason  # noqa: F811
) -> None:
    gate = Gate(owner, manager)
    for _ in range(active + retired):
        gate.register(uuid.uuid4(), _raw_public(Signer([], uuid.uuid4()).private), retired=retired > 0)

    completion, taken, proof = _compose(gate)

    refused = completion.outcome.value
    assert type(refused) is SignerNotReady and refused.reason is reason
    assert refused.worker_id == gate.worker_id
    assert proof is None and gate.events == [] and not taken.db_admissions_closed


def test_the_expiry_is_the_database_time_of_that_snapshot_plus_the_ttl(owner: Engine, manager) -> None:  # noqa: F811
    gate = Gate(owner, manager)
    gate.register()
    gate.signer.delay = 1.5  # time on the exchange must not move the expiry
    before = db_time(owner)

    _completion, _taken, proof = _compose(gate)

    after = db_time(owner)
    [snapshot] = gate.snapshots
    assert type(proof) is SignerReadiness
    assert proof.proof_expires_at == snapshot.db_now + TTL
    assert before + TTL <= proof.proof_expires_at <= after + TTL


def _fail(*_: Any) -> None:
    raise RuntimeError("synthetic release fault")


class _CloseFails(Session):
    def close(self) -> None:
        super().close()
        raise RuntimeError("synthetic close fault")


def _assert_retained_and_unproven(gate: Gate, taken: Any, proof: Any) -> None:
    assert proof is None and gate.events == []
    assert taken.db_admissions_closed and len(taken.unresolved_db_ownership) == 1


def test_an_unproven_close_is_a_typed_fault_and_never_reaches_prove(owner: Engine, manager) -> None:  # noqa: F811
    gate = Gate(owner, sessionmaker(manager.kw["bind"], class_=_CloseFails))
    gate.register()

    completion, taken, proof = _compose(gate)

    _assert_retained_and_unproven(gate, taken, proof)
    assert type(completion.outcome.error) is SignerKeyReadOwnershipFault


def _compose_with_failed_check_in(gate: Gate) -> tuple[Any, Any, Any]:
    """The pool check-in fails, so the unit of work cannot show that it let go."""
    engine = gate.sessions.kw["bind"]
    event.listen(engine, "checkin", _fail)
    try:
        return _compose(gate)
    finally:
        event.remove(engine, "checkin", _fail)


def test_a_failed_check_in_is_retained_and_never_reaches_prove(owner: Engine, manager) -> None:  # noqa: F811
    gate = Gate(owner, manager)
    gate.register()

    _completion, taken, proof = _compose_with_failed_check_in(gate)

    _assert_retained_and_unproven(gate, taken, proof)


@pytest.mark.xfail(
    strict=True,
    reason="RED, KL-29: the owner's report is UNRESOLVED but the raised error carries "
    "INVALIDATED, so the gate answers KEY_SNAPSHOT_UNAVAILABLE. Waits for TV2's shared "
    "unit-of-work fix (TV1 D01, issue #159 comment 7437824914). Once fixed this XPASSes and "
    "fails CI on purpose: remove the marker in TV2's PR or a follow-up PR.",
)
def test_a_failed_check_in_is_a_typed_fault(owner: Engine, manager) -> None:  # noqa: F811
    gate = Gate(owner, manager)
    gate.register()

    completion, _taken, _proof = _compose_with_failed_check_in(gate)

    assert type(completion.outcome.error) is SignerKeyReadOwnershipFault
