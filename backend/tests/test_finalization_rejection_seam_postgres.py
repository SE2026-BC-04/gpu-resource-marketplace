"""GA-6 seam: rejection provenance and key-identity serialization. RED tests only.

``DEC-P2B-GA6-GA7-02``, ``DEC-P2C-GA6-SEAM-DIRECTION-01``, ``DEC-P2B-GA6-SEAM-ACCEPT-03``.

Design: ``docs/development/handoffs/phase2/TV2_P2B14_GA6_REJECTION_SEAM.md`` (seam design accepted;
``DURABLE_REJECTION_HOLD``).

``reject_candidate`` has no durable implementation. Every acceptance case here is a strict expected failure on
``RejectionProvenanceBlocked``: **BLOCKED, never PASS**. The current port refuses at its first line, so what follows
that call in a blocked case has not been exercised against any implementation.

The ``test_premise_*`` cases pass today. They check the fixtures, the PostgreSQL, role and lock-order facts the design
relies on and that nothing is written now; they are not GA-6 acceptance. Cases that expect a durable ``UNKNOWN_KEY``
additionally wait for proven key-writer coverage (design note section 6).

:class:`FixtureReads` and :func:`registrar` are test stand-ins for the P2B-13 read provider and for the (not yet
existing) key writer.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from test_finalization_repository_support import (
    LIMITS,
    OTHER_DIGEST,
    Candidate,
    RunningJob,
    add_candidate,
    inbox_row,
    manager_engine,  # noqa: F401 - pytest fixture
    manager_uow,
    public_raw,
    seed_running_job,
    settle_rejected,
    signed_envelope,
    snapshot,
)
from test_worker_security_hold_postgres import SET_HOLD

from gpu_marketplace.common.uow_cleanup import CleanupDisposition, UowCleanupReport
from gpu_marketplace.repositories.finalization import FinalizationRepository
from gpu_marketplace.repositories.finalization_contract import (
    CommitOutcomeUnknown,
    RejectExpectation,
    RejectionProvenanceBlocked,
    SettlementInvariantBroken,
    SettlementKind,
)
from gpu_marketplace.repositories.trusted_verification_read import PostgresTrustedVerificationReadV1
from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable
from gpu_marketplace.result_verification import verifier_v1
from gpu_marketplace.result_verification.trusted_snapshot_v1 import (
    InboxCandidateSnapshotV1,
    RejectionAssessmentV1,
    TrustedContextSnapshotV1,
    TrustedReadUnavailableV1,
    VerificationSnapshotV1,
    assess_rejection_v1,
    read_and_verify_v1,
    verify_snapshot_v1,
)
from gpu_marketplace.result_verification.verifier_v1 import (
    KEY_ABSENT,
    EvidenceIntegrityError,
    ParserDriftError,
    RejectedV1Receipt,
    RejectionCodeV1,
    TrustedKeyError,
    TrustedWorkerKeyV1,
    VerifiedV1Receipt,
    VerifierInternalError,
    read_signed_key_id_v1,
)

BLOCKED_GA6 = pytest.mark.xfail(
    strict=True,
    raises=RejectionProvenanceBlocked,
    reason="BLOCKED: DURABLE_REJECTION_HOLD; reject_candidate is not implemented. Not a PASS.",
)
BLOCKED_GA6_ENFORCEMENT = pytest.mark.xfail(
    strict=True,
    raises=RejectionProvenanceBlocked,
    reason="BLOCKED: GA-6 and proven key-writer coverage (design note section 6); UNKNOWN_KEY stays non-durable.",
)

CODES = list(RejectionCodeV1)
ACKNOWLEDGEMENT_CAPACITY = 64  # an explicit test value, as in ``build_port``


def blocked_for(code: RejectionCodeV1, *values: object) -> Any:
    """A parameter set blocked by what its true code needs before it may ever be written."""
    mark = BLOCKED_GA6_ENFORCEMENT if code is RejectionCodeV1.UNKNOWN_KEY else BLOCKED_GA6
    return pytest.param(code, *values, marks=mark)


OTHER_PUBLIC_RAW = (
    Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"GA6 TEST ONLY other key").digest())
    .public_key()
    .public_bytes(Encoding.Raw, PublicFormat.Raw)
)

# --- stand-in for the trusted read provider (P2B-13) ----------------------------------

_READ_ROW = text(
    "SELECT i.result_id, i.envelope_sha256, i.original_envelope_raw, i.bound_job_id, i.bound_attempt_id, "
    "i.received_at, j.worker_id, j.listing_id FROM result_inbox i JOIN jobs j ON j.id = i.bound_job_id "
    "WHERE i.id = :inbox AND i.state = 'PENDING'"
)
_READ_KEY = text("SELECT key_id, worker_id, public_key_raw FROM worker_public_keys WHERE key_id = :key")


class FixtureReads:
    """One read-only unit of work on the native Manager login; the key is looked up by ``key_id`` alone.

    ``tamper`` replaces the snapshot handed over; ``after_read`` runs once the unit of work is closed, which is the
    window between assessment and the locked write.
    """

    def __init__(
        self,
        manager: Engine,
        *,
        tamper: Callable[[VerificationSnapshotV1], VerificationSnapshotV1] | None = None,
        after_read: Callable[[], None] | None = None,
    ) -> None:
        self._unit = manager_uow(manager)
        self.tamper = tamper
        self.after_read = after_read

    def read_verification_snapshot(self, inbox_id: uuid.UUID) -> VerificationSnapshotV1:
        def read(tx: Any) -> VerificationSnapshotV1:
            row = tx.execute(_READ_ROW, {"inbox": inbox_id}).one_or_none()
            if row is None:
                raise TrustedReadUnavailableV1()
            raw, sha = bytes(row.original_envelope_raw), bytes(row.envelope_sha256)
            key_id = read_signed_key_id_v1(raw, envelope_sha256=sha, **LIMITS)
            key = tx.execute(_READ_KEY, {"key": key_id}).one_or_none()
            return VerificationSnapshotV1(
                inbox=InboxCandidateSnapshotV1(
                    inbox_id, row.result_id, sha, raw, row.bound_job_id, row.bound_attempt_id, row.received_at
                ),
                context=TrustedContextSnapshotV1(
                    row.bound_job_id, row.bound_attempt_id, row.worker_id, row.listing_id
                ),
                key=KEY_ABSENT
                if key is None
                else TrustedWorkerKeyV1(key.key_id, key.worker_id, bytes(key.public_key_raw), None),
            )

        result = self._unit.read(read)
        if self.tamper is not None:
            result = self.tamper(result)
        if self.after_read is not None:
            self.after_read()
        return result


# --- world ----------------------------------------------------------------------------


class World:
    def __init__(self, owner: Engine, manager: Engine) -> None:
        self.owner = owner
        self.manager = manager

    def reads(self, **hooks: Any) -> FixtureReads:
        return FixtureReads(self.manager, **hooks)

    def port(self, reads: FixtureReads | None = None, **uow: Any) -> FinalizationRepository:
        """The proposed seam adds ``trusted_reads``. Today's constructor lacks it and today's method refuses."""
        extra: dict[str, Any] = {}
        if "trusted_reads" in inspect.signature(FinalizationRepository).parameters:
            extra["trusted_reads"] = reads or self.reads()
        return FinalizationRepository(
            manager_uow(self.manager, **uow),
            owner_instance=uuid.uuid4(),
            acknowledgement_capacity=ACKNOWLEDGEMENT_CAPACITY,
            **LIMITS,
            **extra,
        )

    def run(self, statement: str, **params: object) -> None:
        with self.owner.begin() as connection:
            connection.execute(text(statement), params)

    def state(self, job: RunningJob) -> dict[str, Any]:
        return snapshot(self.owner, job)

    def fresh(self, candidate: Candidate) -> Any:
        """What the real verifier answers now for the stored row."""
        return read_and_verify_v1(self.reads(), uuid.UUID(candidate.inbox_id), **LIMITS)


@pytest.fixture
def world(migrated_database_with_teardown: Engine, manager_engine: Engine) -> World:  # noqa: F811
    return World(migrated_database_with_teardown, manager_engine)


@dataclasses.dataclass(frozen=True)
class Case:
    job: RunningJob
    candidate: Candidate
    carrier: RejectedV1Receipt
    other: RunningJob | None = None  # owner of the foreign key


def rejectable(world: World, code: RejectionCodeV1) -> Case:
    """A stored PENDING row the real verifier rejects with exactly ``code``."""
    other = None
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
        signed_as, arguments = job, {}
        if code is RejectionCodeV1.INVALID_SIGNATURE:
            arguments["valid_signature"] = False
        elif code is RejectionCodeV1.UNKNOWN_KEY:
            signed_as = dataclasses.replace(job, key_id=str(uuid.uuid4()))
        elif code is RejectionCodeV1.KEY_WORKER_MISMATCH:
            other = seed_running_job(connection)
            signed_as = dataclasses.replace(job, key_id=other.key_id)
        else:
            signed_as = dataclasses.replace(job, listing_id=str(uuid.uuid4()))
        candidate = add_candidate(connection, signed_as, **arguments)
    carrier = world.fresh(candidate)
    assert type(carrier) is RejectedV1Receipt and carrier.rejection_code is code
    return Case(job, candidate, carrier, other)


def signed_key_id(case: Case) -> str:
    return case.candidate.payload["key_id"]


def reject(world: World, job: RunningJob, carrier: Any, reads: FixtureReads | None = None, **uow: Any) -> Any:
    return world.port(reads, **uow).reject_candidate(uuid.UUID(job.job_id), carrier)


def name(outcome: object) -> str:
    return type(outcome).__name__


def assert_rejected(world: World, case: Case, untouched: dict[str, Any], code: RejectionCodeV1) -> None:
    state = world.state(case.job)
    row = inbox_row(state, case.candidate.inbox_id)
    assert (row["state"], row["rejection_code"]) == ("REJECTED", str(code))
    assert row["processed_at"] is not None
    assert {k: v for k, v in state.items() if k != "inbox"} == {k: v for k, v in untouched.items() if k != "inbox"}


def assert_not_reproduced(world: World, case: Case, result: Any, reason: str, untouched: dict[str, Any]) -> None:
    assert name(result) == "RejectionNotReproduced"
    assert str(result.reason) == reason
    assert world.state(case.job) == untouched


# --- stand-in for the key writer ------------------------------------------------------

_WORKER_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"  # D-18, existing protocol
_WORKER_LOCK_SHARED = "SELECT pg_advisory_xact_lock_shared(hashtextextended(:name, 0))"
_WORKER_TRY_SHARED = "SELECT pg_try_advisory_xact_lock_shared(hashtextextended(:name, 0))"
# Proposed key-identity namespace: the two-integer lock space, disjoint from the D-18 single-bigint space.
_KEY_ID = "hashtext('gpm:worker-key-id'), hashtext(:key)"
_KEY_LOCK = f"SELECT pg_advisory_xact_lock({_KEY_ID})"
_KEY_TRY_SHARED = f"SELECT pg_try_advisory_xact_lock_shared({_KEY_ID})"
_INSERT_KEY = "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :w, :raw)"


def key_parameter(key_id: str) -> dict[str, str]:
    return {"key": str(uuid.UUID(key_id))}  # the canonical text the signed payload carries


def worker_parameter(worker_id: str) -> dict[str, str]:
    return {"name": f"gpm:worker-key:{uuid.UUID(worker_id)}"}


def take_worker_lock(connection: Connection, worker_id: str) -> None:
    connection.execute(text(_WORKER_LOCK), worker_parameter(worker_id))


@contextmanager
def registrar(
    owner: Engine, *, key_id: str, worker_id: str, raw: bytes | None = None, locks: bool = True
) -> Iterator[Any]:
    """An open registration: Worker lock (D-18), then key-identity lock, INSERT. The caller commits or rolls back."""
    with owner.connect() as connection:
        transaction = connection.begin()
        try:
            if locks:
                take_worker_lock(connection, worker_id)
                connection.execute(text(_KEY_LOCK), key_parameter(key_id))
            connection.execute(text(_INSERT_KEY), {"k": key_id, "w": worker_id, "raw": public_raw(key_id) if raw is None else raw})
            yield transaction
        finally:
            if transaction.is_active:
                transaction.rollback()


def register(world: World, *, key_id: str, worker_id: str, raw: bytes | None = None) -> None:
    with registrar(world.owner, key_id=key_id, worker_id=worker_id, raw=raw) as transaction:
        transaction.commit()


class Call(threading.Thread):
    """A call on another thread; :meth:`outcome` returns its value or re-raises its error."""

    def __init__(self, work: Callable[[], Any]) -> None:
        super().__init__(daemon=True)
        self._work = work
        self._value: Any = None
        self._error: BaseException | None = None
        self.start()

    def run(self) -> None:
        try:
            self._value = self._work()
        except BaseException as error:  # noqa: BLE001 - re-raised by outcome()
            self._error = error

    def outcome(self) -> Any:
        self.join(timeout=30)
        assert not self.is_alive(), "the concurrent call did not finish"
        if self._error is not None:
            raise self._error
        return self._value


def _wait_until_waiting(owner: Engine, expected: int) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with owner.connect() as connection:
            if connection.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted")).scalar_one() >= expected:
                return
        time.sleep(0.02)
    pytest.fail("the expected lock waits did not appear")


def advisory_waiter_appeared(owner: Engine, call: Call) -> bool:
    """True once some backend waits for an advisory lock; False if ``call`` finished without one."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with owner.connect() as connection:
            if connection.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            ).scalar_one():
                return True
        if not call.is_alive():
            return False
        time.sleep(0.05)
    pytest.fail("neither an advisory lock wait nor the end of the call was observed")


# --- premises: pass today, not GA-6 acceptance ----------------------------------------


@pytest.mark.parametrize("code", CODES)
def test_premise_the_landed_assessment_over_the_landed_provider_matches_the_retained_rows(
    world: World, code: RejectionCodeV1
) -> None:
    """#136 and #141 on the native Manager login: every fact the write boundary has to compare under locks."""
    case = rejectable(world, code)
    untouched = world.state(case.job)
    provider = PostgresTrustedVerificationReadV1(
        sessionmaker(world.manager), lock_timeout_ms=1_500, statement_timeout_ms=15_000, **LIMITS
    )
    published: list[UowCleanupReport] = []

    assessment = assess_rejection_v1(
        provider, uuid.UUID(case.candidate.inbox_id), report=published.append, **LIMITS
    )

    assert type(assessment) is RejectionAssessmentV1 and assessment.code is code
    assert [report.disposition for report in published] == [CleanupDisposition.CLEAN]
    with world.owner.connect() as connection:
        row = connection.execute(
            text(
                "SELECT i.original_envelope_raw, i.envelope_sha256, i.received_at, i.result_id, i.bound_job_id, "
                "i.bound_attempt_id, j.worker_id, j.listing_id FROM result_inbox AS i "
                "JOIN jobs AS j ON j.id = i.bound_job_id WHERE i.id = :inbox"
            ),
            {"inbox": assessment.inbox_id},
        ).one()
        key = connection.execute(_READ_KEY, {"key": assessment.signed_key_id}).one_or_none()
    assert assessment.envelope_raw == bytes(row.original_envelope_raw)
    assert assessment.envelope_sha256 == bytes(row.envelope_sha256)
    assert (assessment.received_at, assessment.result_id) == (row.received_at, row.result_id)
    assert (assessment.job_id, assessment.attempt_id) == (row.bound_job_id, row.bound_attempt_id)
    assert (assessment.worker_id, assessment.listing_id) == (row.worker_id, row.listing_id)
    assert str(assessment.signed_key_id) == signed_key_id(case)
    if code is RejectionCodeV1.UNKNOWN_KEY:
        assert key is None
        assert (assessment.key.present, assessment.key.owner_worker_id, assessment.key.public_key_sha256) == (
            False, None, None,
        )
    else:
        assert assessment.key.present
        assert assessment.key.owner_worker_id == key.worker_id
        assert assessment.key.public_key_sha256 == hashlib.sha256(bytes(key.public_key_raw)).digest()
    assert world.state(case.job) == untouched


@pytest.mark.parametrize("code", CODES)
def test_premise_the_real_verifier_answers_each_code_and_nothing_is_written_today(
    world: World, code: RejectionCodeV1
) -> None:
    case = rejectable(world, code)
    untouched = world.state(case.job)

    with pytest.raises(RejectionProvenanceBlocked):
        reject(world, case.job, case.carrier)

    assert world.state(case.job) == untouched


def test_premise_the_manager_login_can_take_the_key_identity_lock_without_a_new_grant(world: World) -> None:
    """Isolated key-lock premise (raw statements). The full rejection takes the Worker lock first (section 5.2)."""
    key = key_parameter(str(uuid.uuid4()))
    with world.manager.connect() as first, world.manager.connect() as second, world.owner.connect() as writer:
        assert first.execute(text(_KEY_TRY_SHARED), key).scalar_one() is True
        assert second.execute(text(_KEY_TRY_SHARED), key).scalar_one() is True  # rejecters do not exclude each other
        writer.execute(text("SET LOCAL lock_timeout = '200ms'"))
        with pytest.raises(DBAPIError) as caught:
            writer.execute(text(_KEY_LOCK), key)
        assert caught.value.orig.sqlstate == "55P03"


def test_premise_the_key_namespace_is_disjoint_from_the_worker_namespace(world: World) -> None:
    """Equal numbers in the two lock spaces do not collide, so a key lock can never stand for a Worker lock."""
    with world.owner.connect() as holder, world.manager.connect() as other:
        holder.execute(text("SELECT pg_advisory_xact_lock(CAST(0 AS int4), CAST(7 AS int4))"))
        assert other.execute(text("SELECT pg_try_advisory_xact_lock(CAST(7 AS bigint))")).scalar_one() is True
        spaces = holder.execute(
            text("SELECT objsubid FROM pg_locks WHERE locktype = 'advisory' ORDER BY objsubid")
        ).scalars()
        assert list(spaces) == [1, 2]


def test_premise_the_manager_cannot_row_lock_a_key(world: World) -> None:
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    with world.manager.connect() as connection, pytest.raises(DBAPIError) as caught:
        statement = "SELECT key_id FROM worker_public_keys WHERE key_id = :k FOR SHARE"
        connection.execute(text(statement), {"k": job.key_id})
    assert caught.value.orig.sqlstate == "42501"


def test_premise_reading_no_row_does_not_stop_a_registration(world: World) -> None:
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    key_id = str(uuid.uuid4())
    with world.manager.connect() as manager:
        assert manager.execute(_READ_KEY, {"key": key_id}).first() is None
        register(world, key_id=key_id, worker_id=job.worker_id)  # commits while the reader's transaction is open
        assert manager.execute(_READ_KEY, {"key": key_id}).first() is not None


def test_premise_a_try_lock_fails_during_a_registration_and_a_later_read_sees_it(world: World) -> None:
    """Isolated key-lock premise: the key try-lock alone, with no Worker lock taken first."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    key_id = str(uuid.uuid4())

    with world.manager.connect() as manager:
        with registrar(world.owner, key_id=key_id, worker_id=job.worker_id) as transaction:
            assert manager.execute(text(_KEY_TRY_SHARED), key_parameter(key_id)).scalar_one() is False
            transaction.commit()
        assert manager.execute(text(_KEY_TRY_SHARED), key_parameter(key_id)).scalar_one() is True
        assert manager.execute(_READ_KEY, {"key": key_id}).first() is not None


# --- writer and role audit: premises --------------------------------------------------

_WRITE_PRIVILEGES = text(
    "SELECT r.name, p.privilege FROM (VALUES ('gpm_api_rw'), ('gpm_api_app'), ('gpm_manager_rw'), "
    "('gpm_manager_app'), ('public')) AS r(name), (VALUES ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE')) "
    "AS p(privilege) WHERE has_table_privilege(r.name, 'public.worker_public_keys', p.privilege) "
    "OR (p.privilege IN ('INSERT', 'UPDATE') AND "
    "has_any_column_privilege(r.name, 'public.worker_public_keys', p.privilege))"
)


_DEFINER_WRITE_PRIVILEGES = text(
    "SELECT o.name, p.privilege FROM (VALUES ('gpm_recovery_owner'), ('gpm_admission_owner')) AS o(name), "
    "(VALUES ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE')) AS p(privilege) "
    "WHERE has_table_privilege(o.name, 'public.worker_public_keys', p.privilege) "
    "OR (p.privilege IN ('INSERT', 'UPDATE') AND "
    "has_any_column_privilege(o.name, 'public.worker_public_keys', p.privilege))"
)


def test_premise_no_runtime_role_can_write_the_key_registry(world: World) -> None:
    with world.owner.connect() as connection:
        assert connection.execute(_WRITE_PRIVILEGES).all() == []
        # No definer function can write the registry on a role's behalf. The only definers are the two recovery
        # functions of 0014 and the two admission functions of 0025, and the roles they run as hold no write
        # privilege on it. Another one fails here.
        definers = text(
            "SELECT proname, pg_get_userbyid(proowner) FROM pg_proc "
            "WHERE pronamespace = 'public'::regnamespace AND prosecdef ORDER BY proname"
        )
        assert [tuple(row) for row in connection.execute(definers)] == [
            ("fn_abort_intent", "gpm_admission_owner"),
            ("fn_admit_intent", "gpm_admission_owner"),
            ("settlement_apply", "gpm_recovery_owner"),
            ("settlement_approve", "gpm_recovery_owner"),
        ]
        assert connection.execute(_DEFINER_WRITE_PRIVILEGES).all() == []


@pytest.mark.parametrize("login", ["gpm_manager_app", "gpm_api_app"])
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO worker_public_keys (key_id, worker_id, public_key_raw) VALUES (:k, :k, :raw)",
        "UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :k",
        "DELETE FROM worker_public_keys WHERE key_id = :k",
    ],
    ids=["insert", "update", "delete"],
)
def test_premise_a_native_runtime_login_is_refused_every_key_write(
    world: World, test_database: Any, login: str, statement: str
) -> None:
    password = secrets.token_hex(16)  # restored by the wrapper inside ``manager_engine``
    world.run(f"ALTER ROLE {login} PASSWORD '{password}'")
    url = make_url(test_database.url).set(username=login, password=password)
    engine = create_engine(url.render_as_string(hide_password=False))
    try:
        with engine.connect() as connection, pytest.raises(DBAPIError) as caught:
            assert connection.execute(text("SELECT session_user")).scalar_one() == login
            key_id = uuid.uuid4()
            connection.execute(text(statement), {"k": key_id, "raw": public_raw(str(key_id))})
        assert caught.value.orig.sqlstate == "42501"
    finally:
        engine.dispose()


def test_premise_writer_coverage_is_not_proven_the_owner_writes_without_the_lock(world: World) -> None:
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    key_id = str(uuid.uuid4())
    with world.manager.connect() as rejecter:
        assert rejecter.execute(text(_KEY_TRY_SHARED), key_parameter(key_id)).scalar_one() is True
        with registrar(world.owner, key_id=key_id, worker_id=job.worker_id, locks=False) as transaction:
            transaction.commit()  # nothing made this writer wait
        assert rejecter.execute(_READ_KEY, {"key": key_id}).first() is not None


def test_premise_a_key_named_only_by_pending_evidence_can_be_deleted(world: World) -> None:
    """Only ``signed_results`` restricts key deletion, so retention of a not yet accepted receipt is procedural."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
        add_candidate(connection, job)
    world.run("DELETE FROM worker_public_keys WHERE key_id = :k", k=job.key_id)
    with world.owner.connect() as connection:
        assert connection.execute(_READ_KEY, {"key": job.key_id}).first() is None


# --- lock order: premises with raw statements ----------------------------------------

_LOCK_LISTING_ROW = text("SELECT id FROM gpu_listings WHERE id = :l FOR UPDATE")


def test_premise_the_proposed_order_lets_allocation_rotation_and_rejection_finish(world: World) -> None:
    """Allocation holds Worker (shared) and the Listing. The rejection takes the Worker lock (shared) first, then the
    key try-lock, and queues on the Listing; rotation then queues on the Worker (exclusive). Rotation never holds a
    key lock while it waits and the rejection never asks for the Worker lock after a key lock, so all three finish."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    key_id = str(uuid.uuid4())

    def reject_like() -> str:
        with world.manager.begin() as connection:
            connection.execute(text(_WORKER_LOCK_SHARED), worker_parameter(job.worker_id))
            assert connection.execute(text(_KEY_TRY_SHARED), key_parameter(key_id)).scalar_one()
            connection.execute(_LOCK_LISTING_ROW, {"l": job.listing_id})
        return "done"

    with world.owner.connect() as allocation:
        transaction = allocation.begin()
        try:
            allocation.execute(text(_WORKER_LOCK_SHARED), worker_parameter(job.worker_id))
            allocation.execute(_LOCK_LISTING_ROW, {"l": job.listing_id})
            rejection = Call(reject_like)
            _wait_until_waiting(world.owner, 1)
            rotation = Call(lambda: register(world, key_id=key_id, worker_id=job.worker_id))
            _wait_until_waiting(world.owner, 2)
        finally:
            transaction.rollback()

    assert rejection.outcome() == "done"
    rotation.outcome()


def test_premise_taking_the_worker_lock_after_the_key_lock_deadlocks(world: World) -> None:
    """Why the order forbids it: the writer holds Worker and wants the key; the offender does the reverse."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    key = key_parameter(str(uuid.uuid4()))
    worker = worker_parameter(job.worker_id)

    def writer() -> None:
        with world.owner.begin() as connection:
            connection.execute(text(_WORKER_LOCK), worker)
            connection.execute(text(_KEY_LOCK), key)

    errors: list[str] = []
    with world.owner.connect() as offender:
        transaction = offender.begin()
        try:
            offender.execute(text(_KEY_LOCK), key)
            call = Call(writer)
            _wait_until_waiting(world.owner, 1)
            try:
                offender.execute(text(_WORKER_LOCK), worker)
            except DBAPIError as error:
                errors.append(error.orig.sqlstate)
        finally:
            transaction.rollback()
    try:
        call.outcome()
    except DBAPIError as error:
        errors.append(error.orig.sqlstate)

    assert errors == ["40P01"]  # PostgreSQL aborts exactly one of the two


def test_premise_a_registration_of_the_same_worker_stops_the_rejecter_at_the_worker_lock(world: World) -> None:
    """With the Worker lock first, the key try-lock is reached only by a rejecter that holds the Worker lock shared,
    so a registration of the job's own Worker (Worker exclusive, then key exclusive) is met at the Worker lock."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
    with world.manager.connect() as manager:
        with registrar(world.owner, key_id=str(uuid.uuid4()), worker_id=job.worker_id):
            assert manager.execute(text(_WORKER_TRY_SHARED), worker_parameter(job.worker_id)).scalar_one() is False
        assert manager.execute(text(_WORKER_TRY_SHARED), worker_parameter(job.worker_id)).scalar_one() is True


def test_premise_a_registration_under_another_worker_is_met_at_the_key_try_lock(world: World) -> None:
    """The claimed key id may be registered under any Worker: that registration holds only its own Worker lock, so the
    rejecter passes the Worker lock and the key try-lock reports the registration (KEY_BUSY)."""
    with world.owner.begin() as connection:
        job, other = seed_running_job(connection), seed_running_job(connection)
    key_id = str(uuid.uuid4())
    with world.manager.connect() as manager:
        with registrar(world.owner, key_id=key_id, worker_id=other.worker_id):
            assert manager.execute(text(_WORKER_TRY_SHARED), worker_parameter(job.worker_id)).scalar_one() is True
            assert manager.execute(text(_KEY_TRY_SHARED), key_parameter(key_id)).scalar_one() is False


def test_premise_the_job_worker_is_immutable_so_the_locator_is_only_a_hint(world: World) -> None:
    """The unlocked locator can differ from the locked Job only if the Job guard is bypassed (a test does it below)."""
    with world.owner.begin() as connection:
        job, other = seed_running_job(connection), seed_running_job(connection)
    with world.owner.connect() as connection, connection.begin() as transaction:
        with pytest.raises(DBAPIError):
            connection.execute(text("UPDATE jobs SET worker_id = :w WHERE id = :j"), {"w": other.worker_id, "j": job.job_id})
        transaction.rollback()


# --- the four codes -------------------------------------------------------------------


@pytest.mark.parametrize("code", [blocked_for(code) for code in CODES])
def test_each_definitive_code_settles_only_its_row(world: World, code: RejectionCodeV1) -> None:
    case = rejectable(world, code)
    untouched = world.state(case.job)

    assert name(reject(world, case.job, case.carrier)) == "Rejected"

    assert_rejected(world, case, untouched, code)
    after = world.state(case.job)
    assert name(reject(world, case.job, case.carrier)) == "AlreadyDecidedNoop"
    assert world.state(case.job) == after


@pytest.mark.parametrize(
    ("true_code", "claimed"),
    [blocked_for(true, claimed) for true in CODES for claimed in CODES if true is not claimed],
)
def test_a_swapped_code_is_never_written(world: World, true_code: RejectionCodeV1, claimed: RejectionCodeV1) -> None:
    case = rejectable(world, true_code)
    untouched = world.state(case.job)

    result = reject(world, case.job, dataclasses.replace(case.carrier, rejection_code=claimed))

    assert_not_reproduced(world, case, result, "CODE_DIFFERS", untouched)
    assert name(reject(world, case.job, case.carrier)) == "Rejected"  # the honest verdict stays usable
    assert_rejected(world, case, untouched, true_code)


@BLOCKED_GA6
def test_a_rejection_of_a_row_that_verifies_is_not_reproduced(world: World) -> None:
    """A genuine issuer token on a carrier the stored row does not support: the verifier is asked again."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
        candidate = add_candidate(connection, job)
    as_absent = world.reads(tamper=lambda s: dataclasses.replace(s, key=KEY_ABSENT))
    carrier = read_and_verify_v1(as_absent, uuid.UUID(candidate.inbox_id), **LIMITS)
    case = Case(job, candidate, carrier)
    untouched = world.state(job)

    result = reject(world, job, carrier)

    assert_not_reproduced(world, case, result, "FRESH_VERIFIED", untouched)
    assert name(world.port().finalize_one(uuid.UUID(job.job_id), world.fresh(candidate))) == "Finalized"


@BLOCKED_GA6
def test_no_crypto_runs_while_the_manager_holds_a_transaction_or_a_lock(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    real = verifier_v1.Ed25519PublicKey
    seen: list[tuple[int, int]] = []

    class Watched:
        @staticmethod
        def from_public_bytes(raw: bytes) -> Any:
            with world.owner.connect() as connection:
                seen.append(
                    tuple(
                        connection.execute(
                            text(
                                "SELECT (SELECT count(*) FROM pg_stat_activity WHERE usename = 'gpm_manager_app' "
                                "AND xact_start IS NOT NULL), "
                                "(SELECT count(*) FROM pg_locks WHERE locktype = 'advisory')"
                            )
                        ).one()
                    )
                )
            return real.from_public_bytes(raw)

    monkeypatch.setattr(verifier_v1, "Ed25519PublicKey", Watched)

    assert name(reject(world, case.job, case.carrier)) == "Rejected"
    assert seen and set(seen) == {(0, 0)}


# --- key registration races -----------------------------------------------------------


@BLOCKED_GA6
def test_a_key_registered_after_the_assessment_blocks_unknown_key(world: World) -> None:
    """The receipt is genuine: its key arrives in the window, so the row must stay usable."""
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    untouched = world.state(case.job)
    reads = world.reads(after_read=lambda: register(world, key_id=signed_key_id(case), worker_id=case.job.worker_id))

    result = reject(world, case.job, case.carrier, reads)

    assert_not_reproduced(world, case, result, "KEY_FACTS_CHANGED", untouched)
    verified = world.fresh(case.candidate)
    assert type(verified) is VerifiedV1Receipt
    assert name(world.port().finalize_one(uuid.UUID(case.job.job_id), verified)) == "Finalized"


@BLOCKED_GA6
def test_a_key_registered_to_another_worker_in_the_window_needs_a_fresh_verdict(world: World) -> None:
    """The D-18 lock of the signing Worker would not cover this registration; the key identity lock does."""
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    with world.owner.begin() as connection:
        other = seed_running_job(connection)
    untouched = world.state(case.job)
    reads = world.reads(after_read=lambda: register(world, key_id=signed_key_id(case), worker_id=other.worker_id))

    result = reject(world, case.job, case.carrier, reads)

    assert_not_reproduced(world, case, result, "KEY_FACTS_CHANGED", untouched)
    carrier = world.fresh(case.candidate)
    assert carrier.rejection_code is RejectionCodeV1.KEY_WORKER_MISMATCH
    assert name(reject(world, case.job, carrier)) == "Rejected"
    assert_rejected(world, case, untouched, RejectionCodeV1.KEY_WORKER_MISMATCH)


@pytest.mark.parametrize(
    "ending",
    [pytest.param("commit", marks=BLOCKED_GA6), pytest.param("rollback", marks=BLOCKED_GA6_ENFORCEMENT)],
)
def test_a_registration_under_another_worker_in_flight_makes_the_rejection_give_up(world: World, ending: str) -> None:
    """The rejecter passes the Worker lock and never waits for the key lock: busy means no write now and a fresh
    assessment later. A registration of the job's own Worker is met earlier, at the Worker lock (next test)."""
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    with world.owner.begin() as connection:
        other = seed_running_job(connection)
    untouched = world.state(case.job)

    with registrar(world.owner, key_id=signed_key_id(case), worker_id=other.worker_id) as transaction:
        result = reject(world, case.job, case.carrier)
        assert_not_reproduced(world, case, result, "KEY_BUSY", untouched)
        getattr(transaction, ending)()

    retried = reject(world, case.job, case.carrier)
    if ending == "commit":
        assert_not_reproduced(world, case, retried, "CODE_DIFFERS", untouched)  # the key now belongs to another Worker
    else:
        assert name(retried) == "Rejected"
        assert_rejected(world, case, untouched, RejectionCodeV1.UNKNOWN_KEY)


@pytest.mark.parametrize(
    "ending",
    [pytest.param("commit", marks=BLOCKED_GA6), pytest.param("rollback", marks=BLOCKED_GA6_ENFORCEMENT)],
)
def test_a_registration_of_the_same_worker_in_flight_holds_the_rejection_at_the_worker_lock(
    world: World, ending: str
) -> None:
    """Worker-first: the rejection waits for the Worker lock (it is the one blocking wait), then continues from its
    own fresh facts. A committed registration of the claimed key shows up as a changed key fact; a rolled-back one
    leaves the verdict to be written."""
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    untouched = world.state(case.job)

    with registrar(world.owner, key_id=signed_key_id(case), worker_id=case.job.worker_id) as transaction:
        rejection = Call(lambda: reject(world, case.job, case.carrier))
        waited = advisory_waiter_appeared(world.owner, rejection)
        getattr(transaction, ending)()

    result = rejection.outcome()
    assert waited
    if ending == "commit":
        assert_not_reproduced(world, case, result, "KEY_FACTS_CHANGED", untouched)
    else:
        assert name(result) == "Rejected"
        assert_rejected(world, case, untouched, RejectionCodeV1.UNKNOWN_KEY)


@BLOCKED_GA6_ENFORCEMENT
def test_a_registration_waits_for_a_rejection_that_is_committing(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    untouched = world.state(case.job)
    committing, release = threading.Event(), threading.Event()

    class PausedCommit(Session):
        def commit(self) -> None:
            committing.set()
            assert release.wait(20)
            super().commit()

    rejection = Call(lambda: reject(world, case.job, case.carrier, session_class=PausedCommit))
    try:
        while not committing.wait(0.05):
            if not rejection.is_alive():
                rejection.outcome()
                pytest.fail("the rejection ended without committing")
        writer = Call(lambda: register(world, key_id=signed_key_id(case), worker_id=case.job.worker_id))
        waited = advisory_waiter_appeared(world.owner, writer)
    finally:
        release.set()

    assert name(rejection.outcome()) == "Rejected"
    writer.outcome()
    assert waited
    assert_rejected(world, case, untouched, RejectionCodeV1.UNKNOWN_KEY)


@BLOCKED_GA6_ENFORCEMENT
def test_a_writer_that_takes_no_lock_cannot_slip_under_a_rejection(world: World) -> None:
    """Needs enforcement (option B takes the lock in a trigger). Option A would replace this by a writer test."""
    case = rejectable(world, RejectionCodeV1.UNKNOWN_KEY)
    untouched = world.state(case.job)

    with registrar(world.owner, key_id=signed_key_id(case), worker_id=case.job.worker_id, locks=False):
        result = reject(world, case.job, case.carrier)

    assert_not_reproduced(world, case, result, "KEY_BUSY", untouched)


# --- rotation -------------------------------------------------------------------------


@BLOCKED_GA6
def test_a_rotation_in_the_window_does_not_change_a_verdict_on_the_old_key(world: World) -> None:
    """K2 registered and K1 retired: neither is a verification input (Phase 2C section 6.6.3)."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)

    def rotate() -> None:
        register(world, key_id=str(uuid.uuid4()), worker_id=case.job.worker_id, raw=OTHER_PUBLIC_RAW)
        world.run(
            "UPDATE worker_public_keys SET retired_at = clock_timestamp() WHERE key_id = :k", k=case.job.key_id
        )

    result = reject(world, case.job, case.carrier, world.reads(after_read=rotate))

    assert name(result) == "Rejected"
    assert_rejected(world, case, untouched, RejectionCodeV1.INVALID_SIGNATURE)


@BLOCKED_GA6
def test_a_rotation_holding_the_worker_lock_makes_the_rejection_wait_and_then_it_proceeds(world: World) -> None:
    """Worker-first (R140-02): the rejection takes the Worker lock shared, so it waits for the exclusive holder. The
    earlier version of this test expected the opposite; the accepted incident-fence contract forbids it."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)

    with world.owner.connect() as rotation, rotation.begin() as holding:
        take_worker_lock(rotation, case.job.worker_id)
        rejection = Call(lambda: reject(world, case.job, case.carrier))
        waited = advisory_waiter_appeared(world.owner, rejection)
        holding.rollback()

    result = rejection.outcome()
    assert waited
    assert name(result) == "Rejected"
    assert_rejected(world, case, untouched, RejectionCodeV1.INVALID_SIGNATURE)


# --- incident fence: the Worker-first rejection (accepted #171 contract, R140-02) ------
# A held Worker yields the typed outcome ``SecurityHeld``: no durable rejection, no business effect, no SYSTEM_FAULT,
# the row stays PENDING. Order: unlocked locator, Worker SHARED, key try-lock SHARED, domain locks, then the
# authoritative fence read and the locator recheck. All of these are strict expected failures until implemented.


def set_hold(connection: Connection, worker_id: str) -> None:
    """The setter: exclusive Worker lock, then the one set-only statement (the 0013 contract)."""
    take_worker_lock(connection, worker_id)
    assert connection.execute(text(SET_HOLD), {"w": worker_id, "expected": 0}).one_or_none()


def fence_of(world: World, worker_id: str) -> tuple[bool, int]:
    with world.owner.connect() as connection:
        row = connection.execute(
            text("SELECT security_hold, security_hold_version FROM workers WHERE id = :w"), {"w": worker_id}
        ).one()
    return bool(row.security_hold), int(row.security_hold_version)


@pytest.mark.parametrize("code", [blocked_for(code) for code in CODES])
def test_a_held_worker_yields_security_held_and_writes_nothing(world: World, code: RejectionCodeV1) -> None:
    case = rejectable(world, code)
    with world.owner.begin() as connection:
        set_hold(connection, case.job.worker_id)
    untouched = world.state(case.job)

    result = reject(world, case.job, case.carrier)

    assert name(result) == "SecurityHeld"
    assert world.state(case.job) == untouched
    assert inbox_row(world.state(case.job), case.candidate.inbox_id)["state"] == "PENDING"


@BLOCKED_GA6
def test_order_hold_first_a_rejection_queued_behind_the_setter_finds_the_committed_hold(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)
    setter = world.owner.connect()
    setting = setter.begin()
    try:
        set_hold(setter, case.job.worker_id)
        rejection = Call(lambda: reject(world, case.job, case.carrier))
        waited = advisory_waiter_appeared(world.owner, rejection)
        setting.commit()
    finally:
        if setting.is_active:
            setting.rollback()
        setter.close()

    result = rejection.outcome()
    assert waited  # the rejection stood at the Worker lock; it did not decide from an older snapshot
    assert name(result) == "SecurityHeld"
    assert world.state(case.job) == untouched
    assert fence_of(world, case.job.worker_id) == (True, 1)


@BLOCKED_GA6
def test_order_rejection_first_the_setter_waits_and_the_committed_rejection_stays(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)
    committing, release = threading.Event(), threading.Event()

    class PausedCommit(Session):
        def commit(self) -> None:
            committing.set()
            assert release.wait(20)
            super().commit()

    rejection = Call(lambda: reject(world, case.job, case.carrier, session_class=PausedCommit))
    try:
        while not committing.wait(0.05):
            if not rejection.is_alive():
                rejection.outcome()
                pytest.fail("the rejection ended without committing")

        def setting() -> None:
            with world.owner.begin() as connection:
                set_hold(connection, case.job.worker_id)

        setter = Call(setting)
        waited = advisory_waiter_appeared(world.owner, setter)
    finally:
        release.set()

    assert name(rejection.outcome()) == "Rejected"
    setter.outcome()
    assert waited  # the exclusive request queued behind the rejection's shared Worker lock
    assert_rejected(world, case, untouched, RejectionCodeV1.INVALID_SIGNATURE)  # the hold does not undo it
    assert fence_of(world, case.job.worker_id) == (True, 1)


@BLOCKED_GA6
def test_gate_b_t1_of_a_held_worker_opens_no_intent(world: World) -> None:
    """#171 section 3.5: ``T1`` takes the Worker lock shared first and reads the fence; held, it opens no intent.
    Housekeeping that writes no business row (acknowledgement, the ``ROLLED_BACK`` closure, tightening) takes no Worker
    lock and stays allowed, so it is not covered by this case."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    with world.owner.begin() as connection:
        set_hold(connection, case.job.worker_id)
    untouched = world.state(case.job)

    result = world.port().open_intent(
        uuid.UUID(case.job.job_id),
        SettlementKind.REJECT,
        uuid.uuid4(),
        inbox_id=uuid.UUID(case.candidate.inbox_id),
        result_id=uuid.UUID(case.candidate.payload["result_id"]),
    )

    assert name(result) != "IntentOpened"
    assert world.state(case.job) == untouched  # the slot is still idle: no intent, no fence write


@BLOCKED_GA6
def test_an_unreadable_fence_fails_closed_and_leaves_the_row_pending(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)
    revoke = "REVOKE SELECT (security_hold) ON workers FROM gpm_manager_rw"
    reads = world.reads(after_read=lambda: world.run(revoke))  # the schema is dropped on teardown

    with pytest.raises(DependencyUnavailable) as caught:
        reject(world, case.job, case.carrier, reads)

    assert caught.value.sqlstate == "42501"
    assert world.state(case.job) == untouched


@BLOCKED_GA6
def test_a_locator_that_differs_under_the_locks_aborts_with_no_write(world: World) -> None:
    """The Job guard keeps ``worker_id`` immutable (premise above), so this simulates a bypass: the unlocked locator
    names the first Worker, the locked Job another. The Worker lock taken would be the wrong one, so nothing is
    written."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    with world.owner.begin() as connection:
        other = seed_running_job(connection)

    def move_job() -> None:
        with world.owner.begin() as connection:
            connection.execute(text("ALTER TABLE jobs DISABLE TRIGGER trg_jobs_guard_update"))
            try:
                connection.execute(
                    text("UPDATE jobs SET worker_id = :w WHERE id = :j"), {"w": other.worker_id, "j": case.job.job_id}
                )
            finally:
                connection.execute(text("ALTER TABLE jobs ENABLE TRIGGER trg_jobs_guard_update"))

    untouched_inbox = inbox_row(world.state(case.job), case.candidate.inbox_id)

    with pytest.raises(SettlementInvariantBroken):
        reject(world, case.job, case.carrier, world.reads(after_read=move_job))

    assert inbox_row(world.state(case.job), case.candidate.inbox_id) == untouched_inbox


# --- stale evidence -------------------------------------------------------------------


def _other_bytes(case: Case) -> Callable[[VerificationSnapshotV1], VerificationSnapshotV1]:
    """Another invalid envelope for the same identities: same verdict, different bytes and hash."""
    raw = signed_envelope({**case.candidate.payload, "result_digest": OTHER_DIGEST}, valid=False)
    return lambda s: dataclasses.replace(
        s, inbox=dataclasses.replace(s.inbox, original_envelope_raw=raw, envelope_sha256=hashlib.sha256(raw).digest())
    )


@BLOCKED_GA6
def test_stale_bytes_are_never_rejected(world: World) -> None:
    """The carrier and the fresh verdict agree with each other; the locked row does not hold those bytes."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    reads = world.reads(tamper=_other_bytes(case))
    carrier = read_and_verify_v1(reads, uuid.UUID(case.candidate.inbox_id), **LIMITS)
    untouched = world.state(case.job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        reject(world, case.job, carrier, reads)

    assert caught.value.reason == "ASSESSED_EVIDENCE_DIFFERS"
    assert world.state(case.job) == untouched


@BLOCKED_GA6
def test_a_context_the_locked_job_does_not_have_is_never_rejected(world: World) -> None:
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
        candidate = add_candidate(connection, job)
    reads = world.reads(
        tamper=lambda s: dataclasses.replace(s, context=dataclasses.replace(s.context, listing_id=uuid.uuid4()))
    )
    carrier = read_and_verify_v1(reads, uuid.UUID(candidate.inbox_id), **LIMITS)
    assert carrier.rejection_code is RejectionCodeV1.CONTEXT_MISMATCH
    untouched = world.state(job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        reject(world, job, carrier, reads)

    assert caught.value.reason == "ASSESSED_CONTEXT_DIFFERS"
    assert world.state(job) == untouched


@BLOCKED_GA6
def test_key_facts_the_registry_does_not_hold_are_never_rejected(world: World) -> None:
    """A wrong key in the snapshot turns a genuine receipt into INVALID_SIGNATURE: the locked read refuses it."""
    with world.owner.begin() as connection:
        job = seed_running_job(connection)
        candidate = add_candidate(connection, job)
    reads = world.reads(
        tamper=lambda s: dataclasses.replace(s, key=dataclasses.replace(s.key, public_key_raw=OTHER_PUBLIC_RAW))
    )
    carrier = read_and_verify_v1(reads, uuid.UUID(candidate.inbox_id), **LIMITS)
    assert carrier.rejection_code is RejectionCodeV1.INVALID_SIGNATURE
    untouched = world.state(job)

    with pytest.raises(SettlementInvariantBroken) as caught:
        reject(world, job, carrier, reads)

    assert caught.value.reason == "KEY_FACTS_CONTRADICTORY"
    assert world.state(job) == untouched


@BLOCKED_GA6
def test_a_row_settled_after_the_assessment_is_already_decided(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    settled: list[dict[str, Any]] = []

    def settle() -> None:
        with world.owner.begin() as connection:
            settle_rejected(connection, case.candidate.inbox_id, "CONTEXT_MISMATCH")
        settled.append(world.state(case.job))

    result = reject(world, case.job, case.carrier, world.reads(after_read=settle))

    assert name(result) == "AlreadyDecidedNoop"
    assert world.state(case.job) == settled[0]


@BLOCKED_GA6
def test_a_terminal_job_takes_no_rejection(world: World) -> None:
    """``DEC-P2B-GATE-B-DESIGN-02`` Q11: housekeeping settles its rows. See design note section 8."""
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    world.run(
        "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = clock_timestamp() "
        "WHERE id = :j",
        j=case.job.job_id,
    )
    world.run(
        "UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j",
        j=case.job.job_id,
    )
    world.run("UPDATE gpu_listings SET allocated_gpu_count = 0 WHERE id = :l", l=case.job.listing_id)
    untouched = world.state(case.job)

    assert name(reject(world, case.job, case.carrier)) == "AlreadyTerminalNoop"
    assert world.state(case.job) == untouched


# --- faults ---------------------------------------------------------------------------


@BLOCKED_GA6
def test_a_registry_that_cannot_be_read_under_the_locks_leaves_the_row_pending(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)
    revoke = "REVOKE SELECT (key_id, worker_id, public_key_raw) ON worker_public_keys FROM gpm_manager_rw"
    reads = world.reads(after_read=lambda: world.run(revoke))  # the schema is dropped on teardown

    with pytest.raises(DependencyUnavailable) as caught:
        reject(world, case.job, case.carrier, reads)

    assert caught.value.sqlstate == "42501"
    assert world.state(case.job) == untouched


def _unavailable(_: VerificationSnapshotV1) -> VerificationSnapshotV1:
    raise TrustedReadUnavailableV1()


def _wrong_hash(s: VerificationSnapshotV1) -> VerificationSnapshotV1:
    return dataclasses.replace(s, inbox=dataclasses.replace(s.inbox, envelope_sha256=bytes(32)))


def _unparseable(s: VerificationSnapshotV1) -> VerificationSnapshotV1:
    digest = hashlib.sha256(b"{}").digest()
    inbox = dataclasses.replace(s.inbox, original_envelope_raw=b"{}", envelope_sha256=digest)
    return dataclasses.replace(s, inbox=inbox)


def _unusable_key(s: VerificationSnapshotV1) -> VerificationSnapshotV1:
    return dataclasses.replace(s, key=dataclasses.replace(s.key, public_key_raw=bytes(32)))


@BLOCKED_GA6
@pytest.mark.parametrize(
    ("tamper", "fault"),
    [
        (_unavailable, TrustedReadUnavailableV1),
        (_wrong_hash, EvidenceIntegrityError),
        (_unparseable, ParserDriftError),
        (_unusable_key, TrustedKeyError),
    ],
    ids=["read-unavailable", "evidence-integrity", "parser-drift", "unusable-key"],
)
def test_a_fault_of_the_fresh_assessment_writes_nothing(world: World, tamper: Any, fault: type[Exception]) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    # The fault fixtures really raise from the real read-and-verify path.
    with pytest.raises(fault):
        reads = world.reads(tamper=tamper)
        verify_snapshot_v1(reads.read_verification_snapshot(uuid.UUID(case.candidate.inbox_id)), **LIMITS)
    untouched = world.state(case.job)

    with pytest.raises(fault):
        reject(world, case.job, case.carrier, world.reads(tamper=tamper))

    assert world.state(case.job) == untouched


@BLOCKED_GA6
def test_a_verifier_internal_error_writes_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)

    class Broken:
        @staticmethod
        def from_public_bytes(raw: bytes) -> Any:
            raise RuntimeError("injected backend failure")

    monkeypatch.setattr(verifier_v1, "Ed25519PublicKey", Broken)

    with pytest.raises(VerifierInternalError):
        reject(world, case.job, case.carrier)

    assert world.state(case.job) == untouched


def _fail_inbox_update(world: World, *, deferred: bool) -> None:
    world.run(
        "CREATE FUNCTION public.fn_ga6_fail() RETURNS trigger LANGUAGE plpgsql "
        "AS $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '23514'; END $$"
    )
    kind = "CONSTRAINT TRIGGER" if deferred else "TRIGGER"
    timing = "BEFORE UPDATE ON public.result_inbox"
    if deferred:
        timing = "AFTER UPDATE ON public.result_inbox DEFERRABLE INITIALLY DEFERRED"
    world.run(f"CREATE {kind} trg_ga6_fail {timing} FOR EACH ROW EXECUTE FUNCTION public.fn_ga6_fail()")


@BLOCKED_GA6
def test_a_failed_write_leaves_the_row_pending(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    _fail_inbox_update(world, deferred=False)
    untouched = world.state(case.job)

    with pytest.raises(DependencyUnavailable) as caught:
        reject(world, case.job, case.carrier)

    assert caught.value.sqlstate == "23514"
    assert world.state(case.job) == untouched


@BLOCKED_GA6
def test_a_refused_commit_is_reported_rolled_back(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    _fail_inbox_update(world, deferred=True)
    untouched = world.state(case.job)

    result = reject(world, case.job, case.carrier)

    assert (name(result), result.sqlstate) == ("RejectRolledBack", "23514")
    assert str(result.expected.inbox_id) == case.candidate.inbox_id
    assert world.state(case.job) == untouched


class _LostCommitAck(Session):
    def commit(self) -> None:
        super().commit()
        raise RuntimeError("COMMIT acknowledgement lost")


@BLOCKED_GA6
def test_a_lost_commit_acknowledgement_names_the_rejection_to_reconcile(world: World) -> None:
    case = rejectable(world, RejectionCodeV1.INVALID_SIGNATURE)
    untouched = world.state(case.job)

    with pytest.raises(CommitOutcomeUnknown) as caught:
        reject(world, case.job, case.carrier, session_class=_LostCommitAck)

    assert caught.value.expected == RejectExpectation(
        uuid.UUID(case.job.job_id),
        uuid.UUID(case.job.attempt_id),
        uuid.UUID(case.candidate.inbox_id),
        uuid.UUID(case.candidate.payload["result_id"]),
        "INVALID_SIGNATURE",
    )
    assert_rejected(world, case, untouched, RejectionCodeV1.INVALID_SIGNATURE)
